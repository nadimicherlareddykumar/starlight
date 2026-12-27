# DriveGuard — AI-Powered Driver Safety & Monitoring System (DMS)

> Real-time multi-modal Driver Monitoring System detecting drowsiness, yawning, head distraction, gaze deviation, phone usage, and driver absence — enhanced with adaptive baseline calibration, a lightweight **Temporal Sequence Transformer**, synthesized automotive chimes, emergency alerts, and a live Flask web dashboard.

---

## Features

- **Core Detection:**
  - **Drowsiness (EAR):** MediaPipe FaceMesh (478 landmarks) with EMA smoothing and 5-second auto-calibrated threshold.
  - **Yawning (MAR):** Sustained mouth-opening detection with talking-rejection threshold (`0.45` default).
  - **Head Pose Distraction:** OpenCV `solvePnP` Euler angles (`pitch`, `yaw`, `roll`) relative to calibrated resting posture.
  - **Gaze Tracking:** Iris landmark tracking (`FORWARD` / `LEFT` / `RIGHT` / `LOOKING DOWN`) with calibrated baseline.
  - **Phone Detection:** YOLOv8n (`yolov8n.pt`, every 2nd frame) with leaky-integrator persistence.
  - **Driver Presence & Camera Loss:** Alerts after 3s without a face or 2s without camera frames.
- **Temporal Sequence Transformer (`detectors/temporal_transformer.py`):**
  - Lightweight 2-layer PyTorch Transformer Encoder (`d_model=64`, `4` heads, sinusoidal positional encoding, learned attention pooling).
  - Processes a rolling 30-frame window of 9 features (`ear`, `mar`, `pitch/45`, `yaw/45`, `roll/45`, `gaze_h`, `gaze_v`, `phone`, `face_detected`) into `ALERT` / `DROWSY` / `YAWN` / `DISTRACTED` (~`1.4 ms`/frame on CPU).
  - Graceful fallback when untrained (`TX: NO MODEL`). Supports optional `fusion: true` in config to dampen brief false alarms.
- **Adaptive Night / Low-Light Mode (`detectors/night_enhancer.py`):**
  - Auto-switches `DAY` / `DUSK` / `NIGHT` with gamma LUT enhancement and small EAR/phone sensitivity offsets.
- **Multi-Channel Non-Blocking Alerts:**
  - Priority-tiered **synthesized automotive WAV chimes** (22.05 kHz harmonic chords, zero external audio files).
  - Asynchronous **Windows SAPI TTS** voice guidance (`pywin32`, `pyttsx3` fallback).
  - Optional **Telegram** & **Gmail SMTP** emergency alerts with IP-based location and nearby OpenStreetMap rest stops.
- **Live Web Dashboard & Reporting:**
  - Flask SSE + MJPEG live stream at `http://127.0.0.1:5000`, session history & Matplotlib graphs at `/history`.
  - Per-frame CSV logs, session summary CSV, and styled HTML Safety Scorecards (`A+` to `F`).
  - Offline history viewer via `web_only.py` / `view_history.bat`.

---

## Project Structure

```text
DriveGuard-Driver-Safety-System/
├── main.py                              # Live monitoring entry point
├── web_only.py                          # Standalone history & report viewer
├── config.example.yaml                  # Safe configuration template (no secrets)
├── requirements.txt                     # Python dependencies
├── run.bat / view_history.bat           # Windows launchers
├── detectors/
│   ├── face_detectors.py                # EAR, MAR, HeadPose (solvePnP)
│   ├── gaze_detector.py                 # Iris gaze direction tracking
│   ├── phone_detector.py                # YOLOv8n phone detector
│   ├── calibrator.py                    # 5s baseline driver calibration
│   ├── night_enhancer.py                # DAY/DUSK/NIGHT adaptive enhancement
│   ├── fatigue_score.py                 # Weighted 0–100 composite fatigue score
│   └── temporal_transformer.py          # PyTorch Temporal Sequence Transformer
├── training/
│   ├── prepare_labeled_csv.py           # Draft label exporter from session CSVs
│   └── train_temporal_transformer.py    # Session-grouped training + plots + ONNX export
├── alerts/alert_manager.py              # Synthesized chimes + async SAPI TTS
├── safety/                              # CriticalStateMonitor, BreakAdvisor, IncidentRecorder
├── emergency/emergency_alert.py         # Telegram + Gmail alerts with IP location
├── reports/                             # Streaming CSVs + HTML Safety Scorecards
├── ui/hud.py                            # OpenCV HUD renderer
└── web/                                 # Flask server, live dashboard & history templates
```

---

## Setup & Configuration (Windows)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy config.example.yaml config.yaml
```

### Credentials via Environment Variables (Recommended)
Keep secrets out of `config.yaml`:

```powershell
setx DRIVEGUARD_TELEGRAM_TOKEN "your_bot_token"
setx DRIVEGUARD_TELEGRAM_CHAT_ID "your_chat_id"
setx DRIVEGUARD_GMAIL_SENDER "you@gmail.com"
setx DRIVEGUARD_GMAIL_APP_PASSWORD "your_app_password"
setx DRIVEGUARD_GMAIL_RECEIVER "contact@gmail.com"
```

Environment variables automatically override values in `config.yaml` at startup.

---

## Usage

```powershell
# Live webcam + web dashboard (or double-click run.bat)
.\.venv\Scripts\python.exe main.py

# Options
.\.venv\Scripts\python.exe main.py --camera 1
.\.venv\Scripts\python.exe main.py --no-tts
.\.venv\Scripts\python.exe main.py --no-web
.\.venv\Scripts\python.exe main.py --evaluate my_drive.mp4

# History & reports viewer (no webcam)
.\.venv\Scripts\python.exe web_only.py
```

**Keyboard controls (OpenCV window):** `ESC` = quit · `R` = reset counters & Transformer buffer · `C` = recalibrate baseline.

---

## Training the Temporal Sequence Transformer

```powershell
# 1. Generate draft labelled CSVs from session logs (then manually verify/fix labels!)
.\.venv\Scripts\python.exe training\prepare_labeled_csv.py --input reports\sessions --output datasets\labeled_sessions

# 2. Train with session-grouped split (generates models\temporal_transformer.pt + reports\transformer_eval\ charts)
.\.venv\Scripts\python.exe training\train_temporal_transformer.py --data datasets\labeled_sessions --epochs 25 --window-size 30 --stride 4 --output models\temporal_transformer.pt --export-onnx
```

---

## Tech Stack

| Library | Purpose |
|---|---|
| OpenCV | Video capture, `solvePnP`, gamma LUT, HUD |
| MediaPipe `0.10.14` | 478-landmark FaceMesh & iris tracking |
| Ultralytics YOLOv8n | Real-time cell phone detection |
| PyTorch (CPU) | Lightweight Temporal Sequence Transformer |
| NumPy / SciPy | Landmark geometry & signal math |
| Flask | Live dashboard (SSE + MJPEG) & history UI |
| Matplotlib | Metric & Transformer evaluation graphs |
| `pywin32` / `pyttsx3` | Offline speech synthesis |
| `winsound` + stdlib `wave` | Synthesized modern automotive chimes |
| PyYAML / Requests / `smtplib` | Config, IP location, Telegram, OSM Overpass, Gmail |

---

## Honest Limitations

- Experimental prototype — **not** certified to automotive safety standards (ISO 26262 / Euro NCAP DMS).
- Local Transformer training uses draft heuristic labels from a single driver; multi-driver human-annotated datasets (e.g., NTHU-DDD, UTA-RLDD, YawDD, State Farm) are required before claiming generalizable real-world accuracy.
- Standard RGB webcams cannot monitor reliably in pitch-black darkness (requires NIR/IR camera hardware); dark sunglasses block eye/iris landmarks.
- Frame-count triggers vary slightly with processing FPS (~`14–15 FPS` on CPU-only laptops).
