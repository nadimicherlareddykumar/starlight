"""Convert DriveGuard session *_frames.csv files into draft labelled CSVs.

WARNING: Pre-filled labels come from existing heuristic flags and MUST be
manually reviewed/corrected before training. Training solely on heuristic
outputs only teaches the Transformer to imitate the old thresholds.

Usage:
  python training/prepare_labeled_csv.py --input reports/sessions --output datasets/draft_labels
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path


def _draft_label(row: dict) -> str:
    if str(row.get("drowsy", "0")) in ("1", "True", "true"):
        return "DROWSY"
    if str(row.get("yawning", "0")) in ("1", "True", "true"):
        return "YAWN"
    if str(row.get("distracted", "0")) in ("1", "True", "true") or str(row.get("phone", "0")) in ("1", "True", "true"):
        return "DISTRACTED"
    return "ALERT"


def main() -> int:
    parser = argparse.ArgumentParser(description="Create draft labelled CSVs for manual review")
    parser.add_argument("--input", default="reports/sessions")
    parser.add_argument("--output", default="datasets/draft_labels")
    args = parser.parse_args()

    in_dir = Path(args.input)
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(in_dir.glob("*_frames.csv"))
    if not files:
        print(f"No *_frames.csv files found in {in_dir}")
        return 1

    count = 0
    for src in files:
        dst = out_dir / src.name.replace("_frames.csv", "_labeled.csv")
        with src.open(newline="", encoding="utf-8-sig") as fin:
            reader = csv.DictReader(fin)
            if not reader.fieldnames or "ear" not in reader.fieldnames:
                continue
            rows = list(reader)
        if not rows:
            continue
        fields = ["time_sec", "ear", "mar", "pitch", "yaw", "roll", "phone", "face_detected", "label"]
        with dst.open("w", newline="", encoding="utf-8") as fout:
            writer = csv.DictWriter(fout, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                ear_val = r.get("ear", "")
                try:
                    face_ok = "1" if float(ear_val) > 0 else "0"
                except (TypeError, ValueError):
                    face_ok = "0"
                writer.writerow({
                    "time_sec": r.get("time_sec", ""),
                    "ear": ear_val,
                    "mar": r.get("mar", ""),
                    "pitch": r.get("pitch", ""),
                    "yaw": r.get("yaw", ""),
                    "roll": r.get("roll", ""),
                    "phone": r.get("phone", "0"),
                    "face_detected": face_ok,
                    "label": _draft_label(r),
                })
        count += 1

    print(f"Created {count} draft CSV files in {out_dir}")
    print("IMPORTANT: Manually review and correct the 'label' column before training!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
