"""Train the lightweight Temporal Sequence Transformer on labelled CSV sessions.

Expected CSV columns:
  Required: ear, mar, pitch, yaw, roll, label
  Optional: gaze_h, gaze_v, phone, face_detected, driver_id, session_id

`label` accepts:
  0 or ALERT, 1 or DROWSY, 2 or YAWN, 3 or DISTRACTED

Splitting is grouped by `driver_id` (if present) or source CSV filename so
overlapping sliding windows NEVER leak between training and validation sets.

Example:
  python training/train_temporal_transformer.py --data datasets/labeled_sessions --epochs 25
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import random
import sys
from collections import Counter

import numpy as np

# Allow running directly as `python training/train_temporal_transformer.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from detectors.temporal_transformer import (
    CLASSES,
    FEATURE_NAMES,
    build_transformer_model,
    extract_features,
)

LABEL_MAP = {name: idx for idx, name in enumerate(CLASSES)}
LABEL_MAP.update({str(idx): idx for idx in range(len(CLASSES))})
LABEL_MAP.update({
    "NORMAL": 0,
    "OK": 0,
    "EYE_CLOSURE": 1,
    "SLEEPY": 1,
    "YAWNING": 2,
    "HEAD": 3,
    "GAZE": 3,
    "PHONE": 3,
    "DISTRACTION": 3,
})


def _parse_label(raw: str) -> int | None:
    if raw is None:
        return None
    key = str(raw).strip().upper()
    return LABEL_MAP.get(key)


def _to_float(val, default: float) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def load_sessions(data_path: Path) -> list[tuple[str, np.ndarray, np.ndarray]]:
    """Return list of (group_id, features[T,9], labels[T])."""
    if data_path.is_file():
        files = [data_path]
    elif data_path.is_dir():
        files = sorted(data_path.rglob("*.csv"))
    else:
        raise FileNotFoundError(f"Data path not found: {data_path}")

    sessions: list[tuple[str, np.ndarray, np.ndarray]] = []
    for path in files:
        feats: list[list[float]] = []
        labels: list[int] = []
        group = path.stem
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames or "label" not in reader.fieldnames:
                continue
            for row in reader:
                lbl = _parse_label(row.get("label"))
                if lbl is None:
                    continue
                if row.get("driver_id"):
                    group = str(row["driver_id"]).strip()
                ear = _to_float(row.get("ear"), 0.0)
                mar = _to_float(row.get("mar"), 0.0)
                pitch = _to_float(row.get("pitch"), 0.0)
                yaw = _to_float(row.get("yaw"), 0.0)
                roll = _to_float(row.get("roll"), 0.0)
                gaze_h = _to_float(row.get("gaze_h"), 0.5)
                gaze_v = _to_float(row.get("gaze_v"), 0.5)
                phone = str(row.get("phone", "0")).strip().lower() in ("1", "true", "yes")
                face_raw = row.get("face_detected")
                face_ok = (ear > 0.0) if face_raw is None else str(face_raw).strip().lower() in ("1", "true", "yes")
                feats.append(extract_features(ear, mar, pitch, yaw, roll, gaze_h, gaze_v, phone, face_ok))
                labels.append(lbl)
        if feats:
            sessions.append((group, np.asarray(feats, dtype=np.float32), np.asarray(labels, dtype=np.int64)))

    if not sessions:
        raise ValueError(f"No labelled CSV rows found in {data_path}")
    return sessions


def make_windows(
    sessions: list[tuple[str, np.ndarray, np.ndarray]],
    window_size: int,
    stride: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Create sliding windows labeled by the window's final frame."""
    xs, ys = [], []
    for _group, feats, labels in sessions:
        if len(feats) < window_size:
            continue
        for end in range(window_size, len(feats) + 1, stride):
            xs.append(feats[end - window_size : end])
            ys.append(int(labels[end - 1]))
    if not xs:
        raise ValueError(f"Not enough rows to form windows of length {window_size}")
    return np.asarray(xs, dtype=np.float32), np.asarray(ys, dtype=np.int64)


def compute_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> dict:
    """Compute honest accuracy, per-class precision/recall/F1, and macro-F1."""
    per_class = {}
    f1s = []
    for c_idx, cls in enumerate(CLASSES):
        tp = int(np.sum((y_true == c_idx) & (y_pred == c_idx)))
        fp = int(np.sum((y_true != c_idx) & (y_pred == c_idx)))
        fn = int(np.sum((y_true == c_idx) & (y_pred != c_idx)))
        support = int(np.sum(y_true == c_idx))
        prec = tp / (tp + fp) if (tp + fp) > 0 else None
        rec = tp / (tp + fn) if (tp + fn) > 0 else None
        f1 = (2 * prec * rec / (prec + rec)) if (prec is not None and rec is not None and (prec + rec) > 0) else (0.0 if support > 0 else None)
        per_class[cls] = {"support": support, "precision": prec, "recall": rec, "f1": f1}
        if f1 is not None:
            f1s.append(f1)
    acc = float(np.mean(y_true == y_pred)) if len(y_true) else 0.0
    macro_f1 = float(np.mean(f1s)) if f1s else 0.0
    return {"accuracy": acc, "macro_f1": macro_f1, "per_class": per_class}


def train(
    data_path: Path,
    output_path: Path,
    *,
    window_size: int = 30,
    stride: int = 3,
    epochs: int = 25,
    batch_size: int = 64,
    lr: float = 1e-3,
    d_model: int = 64,
    nhead: int = 4,
    num_layers: int = 2,
    dim_feedforward: int = 128,
    dropout: float = 0.1,
    val_ratio: float = 0.2,
    seed: int = 42,
    export_onnx: bool = False,
) -> dict:
    import torch
    import torch.nn as nn
    from torch.utils.data import DataLoader, TensorDataset

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)

    sessions = load_sessions(data_path)
    groups = sorted({g for g, _, _ in sessions})
    if len(groups) < 2:
        raise ValueError(
            "Need at least 2 distinct sessions/drivers (CSV files or driver_id values) "
            "to split train and validation without window leakage."
        )
    rng = random.Random(seed)
    rng.shuffle(groups)
    n_val = max(1, int(round(len(groups) * val_ratio)))
    val_groups = set(groups[:n_val])
    train_sessions = [s for s in sessions if s[0] not in val_groups]
    val_sessions = [s for s in sessions if s[0] in val_groups]

    x_train, y_train = make_windows(train_sessions, window_size, stride)
    x_val, y_val = make_windows(val_sessions, window_size, stride)

    # Fit scaler strictly on training split
    mean = x_train.reshape(-1, x_train.shape[-1]).mean(axis=0)
    std = np.maximum(x_train.reshape(-1, x_train.shape[-1]).std(axis=0), 1e-6)
    x_train_n = (x_train - mean) / std
    x_val_n = (x_val - mean) / std

    counts = Counter(int(y) for y in y_train)
    weights = np.array(
        [len(y_train) / (len(CLASSES) * max(1, counts.get(i, 0))) for i in range(len(CLASSES))],
        dtype=np.float32,
    )
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = build_transformer_model(
        num_features=len(FEATURE_NAMES),
        num_classes=len(CLASSES),
        d_model=d_model,
        nhead=nhead,
        num_layers=num_layers,
        dim_feedforward=dim_feedforward,
        dropout=dropout,
        max_len=max(120, window_size),
    ).to(device)

    train_loader = DataLoader(
        TensorDataset(torch.from_numpy(x_train_n), torch.from_numpy(y_train)),
        batch_size=batch_size,
        shuffle=True,
    )
    val_x_t = torch.from_numpy(x_val_n).to(device)
    criterion = nn.CrossEntropyLoss(weight=torch.from_numpy(weights).to(device))
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-2)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, epochs))

    best_f1 = -1.0
    best_state = None
    best_metrics = None
    best_preds = None
    history = {"loss": [], "val_acc": [], "val_macro_f1": []}
    for epoch in range(1, epochs + 1):
        model.train()
        total_loss = 0.0
        for bx, by in train_loader:
            bx, by = bx.to(device), by.to(device)
            optimizer.zero_grad()
            loss = criterion(model(bx), by)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            total_loss += float(loss.item()) * len(bx)
        scheduler.step()

        model.eval()
        with torch.no_grad():
            preds = model(val_x_t).argmax(dim=-1).cpu().numpy()
        metrics = compute_metrics(y_val, preds)
        avg_loss = total_loss / max(1, len(x_train_n))
        history["loss"].append(round(avg_loss, 5))
        history["val_acc"].append(round(metrics["accuracy"], 4))
        history["val_macro_f1"].append(round(metrics["macro_f1"], 4))
        if metrics["macro_f1"] >= best_f1:
            best_f1 = metrics["macro_f1"]
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}
            best_metrics = metrics
            best_preds = preds.copy()
        if epoch == 1 or epoch % 5 == 0 or epoch == epochs:
            print(f"Epoch {epoch:02d}/{epochs} | loss={avg_loss:.4f} | val_acc={metrics['accuracy']:.3f} | val_macro_f1={metrics['macro_f1']:.3f}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    checkpoint = {
        "model_state": best_state,
        "feature_names": list(FEATURE_NAMES),
        "classes": list(CLASSES),
        "feature_mean": mean.tolist(),
        "feature_std": std.tolist(),
        "config": {
            "num_features": len(FEATURE_NAMES),
            "window_size": window_size,
            "d_model": d_model,
            "nhead": nhead,
            "num_layers": num_layers,
            "dim_feedforward": dim_feedforward,
            "dropout": dropout,
        },
        "train_windows": int(len(x_train_n)),
        "val_windows": int(len(x_val_n)),
        "val_groups": sorted(val_groups),
        "val_metrics": best_metrics,
    }
    torch.save(checkpoint, str(output_path))
    print(f"\nSaved checkpoint: {output_path}")
    print(json.dumps(best_metrics, indent=2))

    # Save honest evaluation artifacts (JSON + confusion matrix + training curves)
    eval_dir = Path("reports/transformer_eval")
    eval_dir.mkdir(parents=True, exist_ok=True)
    eval_payload = {
        "train_windows": int(len(x_train_n)),
        "val_windows": int(len(x_val_n)),
        "val_groups": sorted(val_groups),
        "val_metrics": best_metrics,
        "history": history,
        "note": "Draft heuristic labels from local sessions; NOT independent human-annotated multi-driver ground truth.",
    }
    (eval_dir / "metrics.json").write_text(json.dumps(eval_payload, indent=2), encoding="utf-8")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        cm = np.zeros((len(CLASSES), len(CLASSES)), dtype=int)
        for t_idx, p_idx in zip(y_val, best_preds):
            cm[int(t_idx), int(p_idx)] += 1

        fig, ax = plt.subplots(figsize=(6, 5))
        ax.imshow(cm, cmap="Blues")
        ax.set_xticks(range(len(CLASSES)))
        ax.set_yticks(range(len(CLASSES)))
        ax.set_xticklabels(CLASSES, rotation=20)
        ax.set_yticklabels(CLASSES)
        ax.set_xlabel("Predicted")
        ax.set_ylabel("Draft Label")
        ax.set_title("Temporal Transformer — Held-Out Session Confusion Matrix")
        thresh = max(1, cm.max() / 2)
        for i in range(len(CLASSES)):
            for j in range(len(CLASSES)):
                ax.text(j, i, str(cm[i, j]), ha="center", va="center",
                        color="white" if cm[i, j] > thresh else "black", fontsize=11, fontweight="bold")
        fig.tight_layout()
        fig.savefig(eval_dir / "confusion_matrix.png", dpi=130)
        plt.close(fig)

        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 3.8))
        ep_range = range(1, len(history["loss"]) + 1)
        ax1.plot(ep_range, history["loss"], marker="o", markersize=3, color="#4f46e5")
        ax1.set(title="Training Loss", xlabel="Epoch", ylabel="Cross-Entropy Loss")
        ax1.grid(True, alpha=0.3)
        ax2.plot(ep_range, history["val_acc"], marker="o", markersize=3, color="#059669", label="Val Accuracy")
        ax2.plot(ep_range, history["val_macro_f1"], marker="s", markersize=3, color="#d97706", label="Val Macro-F1")
        ax2.set(title="Held-Out Session Metrics", xlabel="Epoch", ylabel="Score", ylim=(0, 1.05))
        ax2.legend()
        ax2.grid(True, alpha=0.3)
        fig.tight_layout()
        fig.savefig(eval_dir / "training_curves.png", dpi=130)
        plt.close(fig)
        print(f"Saved evaluation charts in: {eval_dir}")
    except ImportError:
        print("matplotlib unavailable; skipped evaluation charts.")

    if export_onnx:
        try:
            model.load_state_dict(best_state)
            model.to("cpu").eval()
            onnx_path = output_path.with_suffix(".onnx")
            dummy = torch.zeros(1, window_size, len(FEATURE_NAMES), dtype=torch.float32)
            torch.onnx.export(
                model,
                dummy,
                str(onnx_path),
                input_names=["sequence"],
                output_names=["logits"],
                dynamic_axes={"sequence": {0: "batch"}, "logits": {0: "batch"}},
                opset_version=17,
            )
            print(f"Exported ONNX: {onnx_path}")
        except Exception as exc:
            print(f"ONNX export skipped ({type(exc).__name__}): {exc}")

    return checkpoint


def main() -> int:
    parser = argparse.ArgumentParser(description="Train DriveGuard Temporal Sequence Transformer")
    parser.add_argument("--data", required=True, help="Directory of labelled CSV files")
    parser.add_argument("--output", default="models/temporal_transformer.pt")
    parser.add_argument("--window-size", type=int, default=30)
    parser.add_argument("--stride", type=int, default=3)
    parser.add_argument("--epochs", type=int, default=25)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--lr", type=float, default=1e-3)
    parser.add_argument("--d-model", type=int, default=64)
    parser.add_argument("--nhead", type=int, default=4)
    parser.add_argument("--layers", type=int, default=2)
    parser.add_argument("--val-ratio", type=float, default=0.2)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--export-onnx", action="store_true")
    args = parser.parse_args()

    train(
        Path(args.data),
        Path(args.output),
        window_size=args.window_size,
        stride=args.stride,
        epochs=args.epochs,
        batch_size=args.batch_size,
        lr=args.lr,
        d_model=args.d_model,
        nhead=args.nhead,
        num_layers=args.layers,
        val_ratio=args.val_ratio,
        seed=args.seed,
        export_onnx=args.export_onnx,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
