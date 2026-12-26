"""Lightweight Temporal Sequence Transformer for DriveGuard.

Classifies rolling windows of numeric driver signals (EAR, MAR, head pose,
gaze ratios, phone flag, face-detected flag) into:
    ALERT, DROWSY, YAWN, DISTRACTED

Honesty guarantee:
- If no trained checkpoint exists at `model_path`, the detector marks itself
  unavailable (`available=False`, `state="UNAVAILABLE"`) and never produces
  random or fabricated predictions.
- Designed for fast CPU inference (< 2 ms per step on typical laptops).
"""

from __future__ import annotations

from collections import deque
import logging
import math
from pathlib import Path
from typing import Optional

import numpy as np

logger = logging.getLogger(__name__)

FEATURE_NAMES: tuple[str, ...] = (
    "ear",
    "mar",
    "pitch_norm",
    "yaw_norm",
    "roll_norm",
    "gaze_h",
    "gaze_v",
    "phone",
    "face_detected",
)

CLASSES: tuple[str, ...] = ("ALERT", "DROWSY", "YAWN", "DISTRACTED")


def extract_features(
    ear: float,
    mar: float,
    pitch: float,
    yaw: float,
    roll: float,
    gaze_h: float = 0.5,
    gaze_v: float = 0.5,
    phone_detected: bool = False,
    face_detected: bool = True,
) -> list[float]:
    """Convert raw per-frame signals into the fixed 9-element feature vector."""
    def _clean(val: float, default: float = 0.0) -> float:
        try:
            f = float(val)
        except (TypeError, ValueError):
            return default
        return f if math.isfinite(f) else default

    return [
        _clean(ear, 0.0),
        _clean(mar, 0.0),
        _clean(pitch, 0.0) / 45.0,
        _clean(yaw, 0.0) / 45.0,
        _clean(roll, 0.0) / 45.0,
        _clean(gaze_h, 0.5),
        _clean(gaze_v, 0.5),
        1.0 if phone_detected else 0.0,
        1.0 if face_detected else 0.0,
    ]


def build_transformer_model(
    num_features: int = len(FEATURE_NAMES),
    num_classes: int = len(CLASSES),
    d_model: int = 64,
    nhead: int = 4,
    num_layers: int = 2,
    dim_feedforward: int = 128,
    dropout: float = 0.1,
    max_len: int = 120,
):
    """Build the PyTorch Temporal Sequence Transformer Encoder."""
    import torch
    import torch.nn as nn

    class SinusoidalPositionalEncoding(nn.Module):
        def __init__(self, dim: int, max_positions: int):
            super().__init__()
            pos = torch.arange(0, max_positions, dtype=torch.float32).unsqueeze(1)
            div = torch.exp(torch.arange(0, dim, 2, dtype=torch.float32) * (-math.log(10000.0) / dim))
            pe = torch.zeros(1, max_positions, dim, dtype=torch.float32)
            pe[0, :, 0::2] = torch.sin(pos * div)
            pe[0, :, 1::2] = torch.cos(pos * div)
            self.register_buffer("pe", pe)

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return x + self.pe[:, : x.size(1), :]

    class TemporalTransformerNet(nn.Module):
        def __init__(self):
            super().__init__()
            self.input_proj = nn.Linear(num_features, d_model)
            self.pos_enc = SinusoidalPositionalEncoding(d_model, max_len)
            encoder_layer = nn.TransformerEncoderLayer(
                d_model=d_model,
                nhead=nhead,
                dim_feedforward=dim_feedforward,
                dropout=dropout,
                activation="gelu",
                batch_first=True,
                norm_first=True,
            )
            self.encoder = nn.TransformerEncoder(
                encoder_layer, num_layers=num_layers, enable_nested_tensor=False
            )
            self.norm = nn.LayerNorm(d_model)
            # Attention pooling emphasizes salient moments (microsleep, yawn peak, phone raise)
            self.attn_pool = nn.Linear(d_model, 1)
            self.classifier = nn.Sequential(
                nn.Linear(d_model, d_model // 2),
                nn.GELU(),
                nn.Dropout(dropout),
                nn.Linear(d_model // 2, num_classes),
            )

        def forward(self, x: torch.Tensor) -> torch.Tensor:
            h = self.pos_enc(self.input_proj(x))
            h = self.norm(self.encoder(h))
            weights = torch.softmax(self.attn_pool(h), dim=1)
            pooled = torch.sum(h * weights, dim=1)
            return self.classifier(pooled)

    return TemporalTransformerNet()


class TemporalTransformerDetector:
    """Real-time rolling-window inference wrapper with safe untrained fallback."""

    def __init__(
        self,
        enabled: bool = True,
        model_path: str = "models/temporal_transformer.pt",
        window_size: int = 30,
        min_frames: int = 15,
        confidence_threshold: float = 0.60,
        device: str = "cpu",
    ):
        self.enabled = bool(enabled)
        self.model_path = str(model_path)
        self.window_size = max(5, int(window_size))
        self.min_frames = max(1, min(self.window_size, int(min_frames)))
        self.confidence_threshold = float(confidence_threshold)
        self.device_name = str(device)

        self._buffer: deque[list[float]] = deque(maxlen=self.window_size)
        self._model = None
        self._torch = None
        self._device = None
        self._mean: Optional[np.ndarray] = None
        self._std: Optional[np.ndarray] = None
        self.classes: tuple[str, ...] = CLASSES
        self.available: bool = False
        self.reason: str = ""
        self.last_result: dict = self._unavailable_result("Not initialized")

        if not self.enabled:
            self.reason = "Disabled in config"
            self.last_result = self._unavailable_result(self.reason)
            return

        self._load_model()

    def _unavailable_result(self, reason: str) -> dict:
        return {
            "available": False,
            "ready": False,
            "state": "UNAVAILABLE",
            "confidence": None,
            "probs": None,
            "buffer_pct": round(100.0 * len(self._buffer) / self.window_size, 1),
            "reason": reason,
        }

    def _load_model(self):
        ckpt_path = Path(self.model_path)
        if not ckpt_path.is_file():
            self.reason = f"No trained checkpoint at {self.model_path}"
            logger.info("[TemporalTX] %s — running geometric detectors only.", self.reason)
            self.last_result = self._unavailable_result(self.reason)
            return

        try:
            import torch

            self._torch = torch
            use_cuda = self.device_name.startswith("cuda") and torch.cuda.is_available()
            self._device = torch.device("cuda" if use_cuda else "cpu")
            ckpt = torch.load(str(ckpt_path), map_location=self._device, weights_only=True)

            cfg = ckpt.get("config", {})
            self.classes = tuple(ckpt.get("classes", CLASSES))
            self.window_size = int(cfg.get("window_size", self.window_size))
            self._buffer = deque(maxlen=self.window_size)

            model = build_transformer_model(
                num_features=int(cfg.get("num_features", len(FEATURE_NAMES))),
                num_classes=len(self.classes),
                d_model=int(cfg.get("d_model", 64)),
                nhead=int(cfg.get("nhead", 4)),
                num_layers=int(cfg.get("num_layers", 2)),
                dim_feedforward=int(cfg.get("dim_feedforward", 128)),
                dropout=float(cfg.get("dropout", 0.1)),
                max_len=max(120, self.window_size),
            )
            model.load_state_dict(ckpt["model_state"])
            model.to(self._device)
            model.eval()
            self._model = model

            self._mean = np.asarray(ckpt["feature_mean"], dtype=np.float32)
            self._std = np.maximum(np.asarray(ckpt["feature_std"], dtype=np.float32), 1e-6)
            self.available = True
            self.reason = "Loaded"
            val_f1 = ckpt.get("val_metrics", {}).get("macro_f1")
            logger.info(
                "[TemporalTX] Loaded %s on %s (window=%d, val_macro_f1=%s)",
                self.model_path,
                self._device,
                self.window_size,
                f"{val_f1:.3f}" if isinstance(val_f1, (int, float)) else "N/A",
            )
        except Exception as exc:
            self.available = False
            self.reason = f"Load failed: {type(exc).__name__}"
            logger.warning("[TemporalTX] Could not load %s: %s", self.model_path, exc)
            self.last_result = self._unavailable_result(self.reason)

    def update(
        self,
        ear: float,
        mar: float,
        pitch: float,
        yaw: float,
        roll: float,
        gaze_h: float = 0.5,
        gaze_v: float = 0.5,
        phone_detected: bool = False,
        face_detected: bool = True,
    ) -> dict:
        """Append current frame signals and run sequence classification when warmed up."""
        feats = extract_features(ear, mar, pitch, yaw, roll, gaze_h, gaze_v, phone_detected, face_detected)
        self._buffer.append(feats)
        fill_pct = round(100.0 * len(self._buffer) / self.window_size, 1)

        if not self.available or self._model is None or self._torch is None:
            self.last_result = self._unavailable_result(self.reason)
            return self.last_result

        if len(self._buffer) < self.min_frames:
            self.last_result = {
                "available": True,
                "ready": False,
                "state": "WARMING_UP",
                "confidence": None,
                "probs": None,
                "buffer_pct": fill_pct,
                "reason": f"Collecting sequence ({len(self._buffer)}/{self.min_frames})",
            }
            return self.last_result

        arr = np.asarray(self._buffer, dtype=np.float32)
        arr = (arr - self._mean) / self._std

        torch = self._torch
        with torch.no_grad():
            tensor = torch.from_numpy(arr).unsqueeze(0).to(self._device)
            logits = self._model(tensor)
            probs = torch.softmax(logits, dim=-1).squeeze(0).cpu().numpy()

        best_idx = int(np.argmax(probs))
        best_prob = float(probs[best_idx])
        best_label = self.classes[best_idx]
        state = best_label if best_prob >= self.confidence_threshold else "UNCERTAIN"
        self.last_result = {
            "available": True,
            "ready": True,
            "state": state,
            "confidence": round(best_prob, 3),
            "probs": {cls: round(float(p), 3) for cls, p in zip(self.classes, probs)},
            "buffer_pct": fill_pct,
            "reason": "",
        }
        return self.last_result

    def reset(self):
        """Clear the rolling sequence buffer."""
        self._buffer.clear()
        if self.available:
            self.last_result = {
                "available": True,
                "ready": False,
                "state": "WARMING_UP",
                "confidence": None,
                "probs": None,
                "buffer_pct": 0.0,
                "reason": "Buffer reset",
            }
        else:
            self.last_result = self._unavailable_result(self.reason)
