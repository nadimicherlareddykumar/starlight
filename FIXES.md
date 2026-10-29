# DMS Fix Log

## Calibration and live-feed UI

- Fixed calibration so it receives the measured EAR and raw head-pose values **after** face landmarks are processed. Previously it received zeros, collected no valid samples, and could remain in calibration indefinitely.
- Applied the calibrated neutral head pose to head-distraction detection. A driver who is looking forward with a camera mounted slightly off-centre is now measured relative to their own baseline.
- Reset transient detector counters after calibration, preventing an alert accumulated during setup from firing immediately afterwards.
- Hid gaze, yawn, drowsiness, and head-distraction alerts while calibration is running.
- Fixed the dashboard calibration banner's conflicting inline `display` styles. It is hidden by default, appears only while calibration is active, and is explicitly cleared when a session ends.
- Exported the dashboard session-ending function so the main application can correctly change the web UI from live to ended.

## Detection reliability

- Preserved sub-pixel eye landmarks for steadier EAR values and made the drowsiness frame threshold inclusive.
- Corrected the default MAR/yawn threshold from `0.65` to `0.35`, including the fatigue-score calculation, matching the MAR values produced by the current MediaPipe landmark formula.
- Kept configured thresholds intact and only applies small, explicit low-light adjustments instead of overwriting them with unrelated hard-coded defaults.
- Added two-pass confirmation for YOLO phone detections to reduce single-frame false positives.
- Tuned phone detection for webcam feeds: it runs more frequently at lower confidence, including in dusk/night conditions, while retaining two-pass confirmation. Confirmed detections now use a distinctive four-tone beep and the voice message “Phone detected. Please stop using your phone while driving.”
- Draws confirmed phone boxes on the visible camera feed rather than only on the hidden enhanced inference frame.
- Makes phone detection fail safely when the YOLO model cannot load, allowing all face-safety features to continue.
- Added a sustained driver-presence alarm: if no face is visible for two seconds, the video HUD, dashboard, beep, and voice alert report that the driver is not detected. If the camera stops producing frames for two seconds, a separate camera-feed-lost alert is sent.

## Robust Alerting, Continuous Beeping & False-Positive Elimination (Latest Update)

- **Continuous Beeping with Voice Notes**: Redesigned `AlertManager` with continuous background pulse beeping as long as any danger/violation persists. Tones dynamically match threat priority (Urgent siren for Drowsy/Emergency, distinctive alarm for Phone, warning pulse for Head/Gaze). Voice guidance speaks immediately upon detection and repeats periodically every 5 seconds until the violation is resolved, silencing immediately once cleared.
- **Phone Detection Overhaul**: Fixed phone detection failures by lowering base confidence to 0.30, allowing both portrait and landscape aspect ratios (0.25 to 4.0), raising max bounding area to 50%, and introducing leaky-integrator temporal persistence to eliminate single-frame dropouts.
- **False Positive Elimination**:
  - **MAR / Yawn**: Raised threshold from 0.35 to 0.45 and required 22 sustained frames, preventing normal speaking, laughing, and smiling from triggering yawn alerts.
  - **Head Pose**: Raised roll tolerance to 35° (eliminating false alerts from natural head tilt) and broadened pitch/yaw bounds to ±25° and ±35° with EMA smoothing.
  - **Gaze Tracking**: Added baseline pupil vertical/horizontal calibration to `DriverCalibrator` and `GazeDetector`, preventing false "LOOKING DOWN" alerts on laptop webcams. Raised sustained requirement to 40 frames (~1.3s).
  - **Driver Presence**: Extended grace period to 3.0 seconds to eliminate false alarms during rapid shoulder checks.
- **Codebase Cleanup**: Removed ~820 lines of dead duplicate commented code in `main.py` and ~380 dead lines in `night_enhancer.py`. Fixed `end_web_session` scoping and synced `FatigueScoreCalculator` with calibrated baselines.

## Verification completed

- Ran `python -m compileall -q DriveGuard-Driver-Safety-System` successfully after the changes.
- Ran a focused session-report test; it verified that 31 logged frames produce exactly 31 CSV rows.
- The current workspace Python environment does not have the project's NumPy, OpenCV, or Flask dependencies installed, so camera and dashboard runtime checks require installing the project dependencies first:

  ```powershell
  cd DriveGuard-Driver-Safety-System
  python -m pip install -r requirements.txt
  python main.py
  ```
