"""
main.py — DMS Driver Safety System
==================================
Industrial-grade, multi-modal Driver Monitoring System (DMS).
Features:
- Drowsiness detection via Eye Aspect Ratio (EAR) with auto-calibrated baselines.
- Yawn detection via Mouth Aspect Ratio (MAR) with talking-rejection filters.
- Head distraction tracking via solvePnP 3D pose estimation with resting baseline offsets.
- Gaze tracking via iris landmarks with baseline pupil ratio calibration.
- Cell phone detection via YOLOv8 with temporal leaky-integrator persistence.
- Continuous multi-tone acoustic alert pulses with asynchronous Windows SAPI voice notes.
- Real-time Flask telemetry dashboard with Server-Sent Events (SSE).
"""

import argparse
import io
import logging
import os
import sys
import time
import webbrowser
from datetime import timedelta

import cv2
import mediapipe as mp
import yaml

from alerts import AlertManager
from detectors import (EARDetector, MARDetector, HeadPoseDetector,
                       PhoneDetector, FatigueScoreCalculator, NightEnhancer,
                       GazeDetector, DriverCalibrator,
                       TemporalTransformerDetector, PerclosTracker)
from ui import HUDRenderer
from reports import SessionReporter
from emergency import EmergencyAlertSystem
from safety import CriticalStateMonitor, BreakAdvisor
from safety.incident_recorder import IncidentClipRecorder
from detectors.face_detectors import LEFT_EYE, RIGHT_EYE

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        logging.StreamHandler(
            io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
        ),
        logging.FileHandler("driver_safety.log", encoding='utf-8'),
    ],
)
logger = logging.getLogger("main")
MOUTH_LANDMARKS = [78, 308, 13, 14, 82, 87, 312, 317]


def load_config(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        logger.info(f"Config loaded: {path}")
    except FileNotFoundError:
        logger.warning(f"Config not found: {path}. Default values will be used.")
        cfg = {}

    # Environment-variable overrides keep sensitive credentials out of config.yaml
    env_map = {
        "DRIVEGUARD_TELEGRAM_TOKEN": ("telegram", "bot_token"),
        "DRIVEGUARD_TELEGRAM_CHAT_ID": ("telegram", "chat_id"),
        "DRIVEGUARD_GMAIL_SENDER": ("gmail", "sender_email"),
        "DRIVEGUARD_GMAIL_APP_PASSWORD": ("gmail", "app_password"),
        "DRIVEGUARD_GMAIL_RECEIVER": ("gmail", "receiver_email"),
    }
    for env_key, (section, field) in env_map.items():
        val = os.getenv(env_key)
        if val:
            cfg.setdefault("emergency", {}).setdefault(section, {})[field] = val
            logger.info(f"Loaded emergency.{section}.{field} from env var {env_key}")
    return cfg


class FPSCounter:
    def __init__(self, window=30):
        self._times = []
        self._window = window

    def tick(self) -> float:
        now = time.time()
        self._times.append(now)
        if len(self._times) > self._window:
            self._times.pop(0)
        if len(self._times) < 2:
            return 0.0
        return (len(self._times) - 1) / (self._times[-1] - self._times[0])


def draw_fatigue_score(frame, score: float):
    from detectors.fatigue_score import FatigueScoreCalculator as FSC
    color = FSC.color(score)
    level = FSC.level(score)
    H, W = frame.shape[:2]
    cv2.rectangle(frame, (W - 210, 0), (W, 85), (15, 15, 15), -1)
    cv2.putText(frame, "FATIGUE SCORE", (W - 205, 18),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, (100, 100, 100), 1)
    cv2.putText(frame, f"{score:.0f}/100", (W - 205, 50),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 2)
    cv2.putText(frame, level, (W - 205, 68),
                cv2.FONT_HERSHEY_SIMPLEX, 0.42, color, 1)
    bar_w = int(190 * score / 100)
    cv2.rectangle(frame, (W - 205, 72), (W - 15, 80), (45, 45, 45), -1)
    cv2.rectangle(frame, (W - 205, 72), (W - 205 + bar_w, 80), color, -1)


def format_time(seconds: float) -> str:
    td = timedelta(seconds=int(seconds))
    m, s = divmod(td.seconds, 60)
    return f"{m:02d}:{s:02d}"


def run(cfg, camera_index=0, no_tts=False, no_web=False, evaluate_path=None):

    c_ear = cfg.get("ear", {})
    c_mar = cfg.get("mar", {})
    c_hp = cfg.get("head_pose", {})
    c_yolo = cfg.get("yolo", {})
    c_al = cfg.get("alerts", {})
    c_em = cfg.get("emergency", {})
    c_presence = cfg.get("driver_presence", {})

    missing_face_seconds = float(c_presence.get("missing_face_seconds", 3.0))
    camera_loss_seconds = float(c_presence.get("camera_loss_seconds", 2.0))

    # Initialize Detectors
    ear_d = EARDetector(
        threshold=float(c_ear.get("threshold", 0.24)),
        blink_min_frames=int(c_ear.get("blink_min_frames", 3)),
        drowsy_frames=int(c_ear.get("drowsy_frames", 20)),
    )
    mar_d = MARDetector(
        threshold=float(c_mar.get("threshold", 0.45)),
        yawn_min_frames=int(c_mar.get("yawn_min_frames", 22)),
    )
    hp_d = HeadPoseDetector(
        pitch_low=float(c_hp.get("pitch_low", -25.0)),
        pitch_high=float(c_hp.get("pitch_high", 25.0)),
        yaw_limit=float(c_hp.get("yaw_limit", 35.0)),
        roll_limit=float(c_hp.get("roll_limit", 35.0)),
        alert_frames=int(c_hp.get("alert_frames", 35)),
    )
    phone_d = PhoneDetector(
        model_path=c_yolo.get("model", "yolov8n.pt"),
        skip_frames=int(c_yolo.get("skip_frames", 2)),
        phone_conf=float(c_yolo.get("phone_conf", 0.30)),
        phone_max_area=float(c_yolo.get("phone_max_area", 0.50)),
        confirmation_frames=int(c_yolo.get("confirmation_frames", 2)),
    )
    base_phone_conf = phone_d.phone_conf
    base_mar_threshold = mar_d.threshold

    fatigue_calc = FatigueScoreCalculator(
        ear_threshold=ear_d.threshold,
        mar_threshold=mar_d.threshold,
    )

    alert_m = AlertManager(
        cooldown=float(c_al.get("cooldown_seconds", 4.0)),
        tts_rate=0 if no_tts else int(c_al.get("tts_rate", 150)),
        voice_repeat=float(c_al.get("voice_repeat_seconds", 5.0)),
    )

    hud = HUDRenderer()
    reporter = SessionReporter()
    emergency = EmergencyAlertSystem(c_em)

    critical_monitor = CriticalStateMonitor(
        alert_manager=alert_m,
        emergency_system=emergency,
        rest_cooldown=120.0,
    )

    fps_ctr = FPSCounter()
    night_enh = NightEnhancer()
    gaze_d = GazeDetector()
    start_time = time.time()

    # Optional Temporal Sequence Transformer (requires trained checkpoint)
    c_tx = cfg.get("temporal_transformer", {})
    tx_fusion = bool(c_tx.get("fusion", False))
    tx_d = TemporalTransformerDetector(
        enabled=bool(c_tx.get("enabled", True)),
        model_path=str(c_tx.get("model_path", "models/temporal_transformer.pt")),
        window_size=int(c_tx.get("window_size", 30)),
        min_frames=int(c_tx.get("min_frames", 15)),
        confidence_threshold=float(c_tx.get("confidence_threshold", 0.60)),
        device=str(c_tx.get("device", "cpu")),
    )

    # Calibration & Break Advisor
    c_cal = cfg.get("calibration", {})
    calibrator = DriverCalibrator(duration_sec=float(c_cal.get("duration_seconds", 5.0)))
    calibrator.calibrated_ear_threshold = ear_d.threshold
    if not c_cal.get("auto_start", True):
        calibrator.is_calibrating = False

    c_brk = cfg.get("break_advisor", {})
    break_adv = BreakAdvisor(
        max_drive_minutes=float(c_brk.get("max_drive_minutes", 120.0)),
        warning_minutes=float(c_brk.get("warning_minutes", 90.0)),
        repeat_interval_minutes=float(c_brk.get("repeat_interval_minutes", 15.0)),
    )

    max_drowsy_strikes = max(1, int(c_al.get("max_drowsy_strikes", 3)))
    drowsy_strike_gap = float(c_al.get("drowsy_strike_gap_seconds", 3.0))

    perclos_t = PerclosTracker(window_seconds=60.0, min_valid_seconds=10.0)
    c_rec = cfg.get("incident_recording", {})
    rec_enabled = bool(c_rec.get("enabled", True)) and not evaluate_path
    incident_rec = (
        IncidentClipRecorder(
            output_dir=str(c_rec.get("output_dir", "reports/incidents")),
            buffer_seconds=float(c_rec.get("buffer_seconds", 5.0)),
            post_trigger_seconds=float(c_rec.get("post_trigger_seconds", 5.0)),
            fps=15.0,
            cooldown_seconds=float(c_rec.get("cooldown_seconds", 15.0)),
        )
        if rec_enabled else None
    )

    # Web Dashboard Server
    update_state = None
    update_frame = None
    end_web_session = None

    if not no_web:
        try:
            from web import (start_server, update_state as _upd,
                             update_frame as _upd_frame, end_session as _end_session)
            update_state = _upd
            update_frame = _upd_frame
            end_web_session = _end_session
            start_server(keep_alive=False)

            import threading as _th
            def _open():
                time.sleep(1.5)
                webbrowser.open("http://127.0.0.1:5000")
            _th.Thread(target=_open, daemon=True).start()
        except Exception as e:
            logger.warning(f"[Web] Dashboard server failed to start: {e}")

    # MediaPipe Face Mesh
    c_mp = cfg.get("mediapipe", {})
    face_mesh = mp.solutions.face_mesh.FaceMesh(
        max_num_faces=int(c_mp.get("max_num_faces", 1)),
        refine_landmarks=True,
        min_detection_confidence=float(c_mp.get("min_detection_confidence", 0.5)),
        min_tracking_confidence=float(c_mp.get("min_tracking_confidence", 0.5)),
    )

    # Video Source
    src = evaluate_path if evaluate_path else camera_index
    if isinstance(src, int) and sys.platform.startswith("win"):
        cap = cv2.VideoCapture(src, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap = cv2.VideoCapture(src)
    else:
        cap = cv2.VideoCapture(src)

    if isinstance(src, int):
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

    if not cap.isOpened():
        logger.error(f"Camera {src} could not be opened. Check device index or permissions.")
        sys.exit(1)

    print(f"\n[INFO] DMS Driver Safety System running on camera {src}...")
    print("[INFO] ESC = quit | R = reset counters | C = recalibrate\n")

    window_name = "DMS - Driver Safety System"
    cv2.namedWindow(window_name, cv2.WINDOW_AUTOSIZE)
    try:
        cv2.setWindowProperty(window_name, cv2.WND_PROP_TOPMOST, 1)
    except Exception:
        pass

    fatigue_score = 0.0
    frame_count = 0
    gaze_dir = "CENTER"
    face_missing_since = None
    camera_lost_since = None
    drowsy_episode_count = 0
    was_drowsy = False
    last_drowsy_end = 0.0
    pull_over_latched = False

    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                if evaluate_path:
                    break
                if camera_lost_since is None:
                    camera_lost_since = time.time()
                lost_for = time.time() - camera_lost_since
                if lost_for >= camera_loss_seconds:
                    message = "CAMERA FEED LOST - CHECK CAMERA"
                    alert_m.set_alert(
                        "camera_lost", True,
                        speech="Camera feed lost. Please check the driver camera.",
                        priority=2,
                    )
                    if update_state:
                        update_state(
                            face_detected=False,
                            camera_connected=False,
                            alert_msg=message,
                        )
                if (cv2.waitKey(1) & 0xFF) == 27:
                    break
                time.sleep(0.10)
                continue

            # Frame read succeeded
            camera_lost_since = None
            alert_m.set_alert("camera_lost", False)
            frame_count += 1

            H, W = frame.shape[:2]
            fps = fps_ctr.tick()
            session_time = format_time(time.time() - start_time)
            alert_msg = ""

            # ── Break Advisor ─────────────────────────────────────────
            break_msg = break_adv.update()
            if break_msg:
                alert_m.play_pattern("break")
                if alert_m.trigger("break_rest", speech=break_msg, force=True):
                    alert_msg = break_msg
            break_status = break_adv.get_status()

            # ── Adaptive Night Enhancement ────────────────────────────
            enhanced_frame, light_mode, brightness = night_enh.enhance(frame)
            yolo_frame = night_enh.enhance_for_yolo(frame)

            # ── Phone Detection ───────────────────────────────────────
            if light_mode == "NIGHT":
                phone_d.phone_conf = max(0.24, base_phone_conf - 0.06)
            elif light_mode == "DUSK":
                phone_d.phone_conf = max(0.26, base_phone_conf - 0.04)
            else:
                phone_d.phone_conf = base_phone_conf

            phone_detected = phone_d.update(frame, inference_frame=yolo_frame)

            if phone_detected:
                hud.draw_alert(frame, "PHONE DETECTED!", H - 130, (0, 0, 220))
                alert_m.set_alert(
                    "phone", True,
                    speech="Phone detected. Please stop using your phone while driving.",
                    priority=2,
                )
                alert_msg = "PHONE DETECTED"
            else:
                alert_m.set_alert("phone", False)

            # ── Face Mesh Tracking ────────────────────────────────────
            mp_frame = night_enh.enhance_for_mediapipe(frame)
            rgb = cv2.cvtColor(mp_frame, cv2.COLOR_BGR2RGB)
            res = face_mesh.process(rgb)
            ear_val = mar_val = pitch = yaw = roll = 0.0
            h_ratio = v_ratio = 0.5

            if res.multi_face_landmarks:
                face_missing_since = None
                alert_m.set_alert("driver_missing", False)
                lm = res.multi_face_landmarks[0].landmark

                hud.draw_eye_landmarks(frame, lm, W, H, LEFT_EYE, RIGHT_EYE)

                # ── Gaze / Iris Tracking ──────────────────────────────
                gaze_dir, h_ratio, v_ratio = gaze_d.update(lm, W, H)
                if gaze_d.is_looking_down and not calibrator.is_calibrating and not hp_d.is_distracted:
                    hud.draw_alert(frame, "EYES OFF ROAD (LOOKING DOWN)!", 240, (0, 140, 255))
                    alert_m.set_alert(
                        "gaze", True,
                        speech="Please keep your eyes on the road.",
                        priority=1,
                    )
                    alert_msg = "GAZE DOWN ALERT"
                else:
                    alert_m.set_alert("gaze", False)

                cv2.putText(
                    frame, f"GAZE: {gaze_dir}", (W - 205, 105),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    (0, 0, 255) if gaze_d.is_looking_down else (0, 255, 255), 1,
                )

                # ── Adaptive Thresholds ───────────────────────────────
                if light_mode == "NIGHT":
                    ear_d.threshold = max(0.18, calibrator.calibrated_ear_threshold - 0.02)
                elif light_mode == "DUSK":
                    ear_d.threshold = max(0.18, calibrator.calibrated_ear_threshold - 0.01)
                else:
                    ear_d.threshold = calibrator.calibrated_ear_threshold

                mar_d.threshold = base_mar_threshold

                ear_val = ear_d.update(lm, W, H)
                mar_val = mar_d.update(lm, W, H)
                pitch, yaw, roll = hp_d.update(lm, W, H)

                # ── Calibration ───────────────────────────────────────
                if calibrator.is_calibrating:
                    # Mute normal alerts during calibration
                    for a_id in ("drowsy", "yawn", "head", "gaze", "phone", "driver_missing"):
                        alert_m.set_alert(a_id, False)

                    done_cal = calibrator.update(
                        ear=ear_val,
                        pitch=hp_d.raw_pitch,
                        yaw=hp_d.raw_yaw,
                        roll=hp_d.raw_roll,
                        face_detected=True,
                        h_ratio=h_ratio,
                        v_ratio=v_ratio,
                    )
                    if done_cal:
                        ear_d.threshold = calibrator.calibrated_ear_threshold
                        fatigue_calc.set_thresholds(calibrator.calibrated_ear_threshold, mar_d.threshold)
                        hp_d.set_baseline(
                            calibrator.resting_pitch,
                            calibrator.resting_yaw,
                            calibrator.resting_roll,
                        )
                        gaze_d.set_baseline(
                            calibrator.resting_h_ratio,
                            calibrator.resting_v_ratio,
                        )
                        ear_d.reset()
                        mar_d.reset()
                        alert_m.play_pattern("calibrated")
                        alert_m.trigger("calibrated", speech="Driver baseline calibrated. Have a safe drive!", force=True)

                # ── Drowsiness (EAR) ──────────────────────────────────
                now_d = time.time()
                drowsy_now = bool(ear_d.is_drowsy and not calibrator.is_calibrating)
                if drowsy_now:
                    if not was_drowsy and (now_d - last_drowsy_end) >= drowsy_strike_gap:
                        drowsy_episode_count += 1
                        logger.warning(f"[Drowsy Strike] {drowsy_episode_count}/{max_drowsy_strikes}")
                        if drowsy_episode_count >= max_drowsy_strikes and not pull_over_latched:
                            pull_over_latched = True
                            critical_monitor._show_rest_until = now_d + 60.0
                            logger.warning("[Drowsy Latch] PULL OVER & TAKE REST latched until reset (R)!")
                            emergency.check_and_alert(100.0)
                    hud.draw_alert(frame, "DROWSY ALERT!", 90)
                    if not pull_over_latched:
                        alert_m.set_alert(
                            "drowsy", True,
                            speech="Warning! You are drowsy. Please take a break.",
                            priority=3,
                        )
                        alert_msg = "DROWSY ALERT"
                else:
                    if was_drowsy:
                        last_drowsy_end = now_d
                    alert_m.set_alert("drowsy", False)
                was_drowsy = drowsy_now

                hud.draw_bar(frame, ear_d.eye_frames, ear_d.drowsy_frames,
                             270, 22, 170, 14, "Drowsy")

                # ── Yawning (MAR) ─────────────────────────────────────
                hud.draw_mouth_landmarks(frame, lm, W, H, MOUTH_LANDMARKS)
                if mar_d.is_yawning and not calibrator.is_calibrating:
                    hud.draw_alert(frame, "YAWNING DETECTED!", 140, (0, 140, 255))
                    alert_m.set_alert(
                        "yawn", True,
                        speech="You are yawning. Stay alert.",
                        priority=1,
                    )
                    alert_msg = "YAWNING DETECTED"
                else:
                    alert_m.set_alert("yawn", False)

                hud.draw_bar(frame, mar_d.yawn_frames, mar_d.yawn_min_frames,
                             270, 50, 170, 14, "Yawn")

                # ── Head Pose Distraction ─────────────────────────────
                if hp_d.is_distracted and not calibrator.is_calibrating:
                    hud.draw_alert(frame, "HEAD DISTRACTED!", 190, (0, 100, 255))
                    alert_m.set_alert(
                        "head", True,
                        speech="Please keep your eyes on the road.",
                        priority=1,
                    )
                    alert_msg = "HEAD DISTRACTED"
                else:
                    alert_m.set_alert("head", False)

                hud.draw_bar(frame, hp_d.head_frames, hp_d.alert_frames,
                             270, 78, 170, 14, "Head")
                hud.draw_nose_arrow(frame, lm, W, H, yaw, pitch)

            else:
                # Face not in view
                if face_missing_since is None:
                    face_missing_since = time.time()
                missing_for = time.time() - face_missing_since

                if missing_for >= missing_face_seconds:
                    message = "DRIVER NOT DETECTED - CHECK CAMERA"
                    hud.draw_alert(frame, message, 115, (0, 0, 255))
                    alert_m.set_alert(
                        "driver_missing", True,
                        speech="Driver not detected. Please check the camera.",
                        priority=2,
                    )
                    alert_msg = message
                else:
                    alert_m.set_alert("driver_missing", False)
                    seconds_left = max(0.0, missing_face_seconds - missing_for)
                    cv2.putText(
                        frame, f"Face not detected ({seconds_left:.1f}s)", (270, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 165, 255), 2,
                    )

                # Reset detector active counters when driver is completely away
                ear_d.eye_frames = mar_d.yawn_frames = hp_d.head_frames = 0
                ear_d.is_drowsy = mar_d.is_yawning = hp_d.is_distracted = False
                gaze_d.reset()
                gaze_dir = "NO FACE"
                alert_m.set_alert("drowsy", False)
                alert_m.set_alert("yawn", False)
                alert_m.set_alert("head", False)
                alert_m.set_alert("gaze", False)

            # ── PERCLOS (60s rolling eye-closure %) ───────────────────
            if res.multi_face_landmarks and not calibrator.is_calibrating:
                perclos_val, perclos_ok = perclos_t.update(ear_val < ear_d.threshold)
            else:
                perclos_val, perclos_ok = perclos_t.update(None)

            # ── Rolling Dashcam Incident Clip Recorder ────────────────
            if incident_rec is not None:
                incident_rec.push_frame(frame)
                if pull_over_latched:
                    incident_rec.trigger("PULL_OVER_LATCHED")
                elif ear_d.is_drowsy and not calibrator.is_calibrating:
                    incident_rec.trigger("DROWSY")
                elif phone_detected:
                    incident_rec.trigger("PHONE")

            # ── Temporal Sequence Transformer (optional trained model) ─
            tx_res = tx_d.update(
                ear=ear_val, mar=mar_val,
                pitch=pitch, yaw=yaw, roll=roll,
                gaze_h=h_ratio, gaze_v=v_ratio,
                phone_detected=phone_detected,
                face_detected=(res.multi_face_landmarks is not None),
            )

            # Optional fusion mode: suppress single-spike drowsy/yawn alerts when Transformer
            # is warmed up and confidently predicts ALERT. Off by default (fusion: false).
            if tx_fusion and tx_res["available"] and tx_res["ready"] and tx_res["state"] == "ALERT" and (tx_res["confidence"] or 0.0) >= 0.85:
                if ear_d.is_drowsy and not ear_d.eye_frames >= int(ear_d.drowsy_frames * 1.5):
                    alert_m.set_alert("drowsy", False)
                if mar_d.is_yawning:
                    alert_m.set_alert("yawn", False)

            # ── Composite Fatigue Score ───────────────────────────────
            fatigue_score = fatigue_calc.calculate(
                ear=ear_val, mar=mar_val,
                is_drowsy=ear_d.is_drowsy,
                is_yawning=mar_d.is_yawning,
                is_distracted=hp_d.is_distracted,
                phone_detected=phone_detected,
                eye_frames=ear_d.eye_frames,
                drowsy_frames=ear_d.drowsy_frames,
            )
            draw_fatigue_score(frame, fatigue_score)

            # ── Critical State Monitor ────────────────────────────────
            loc = critical_monitor._location
            stop_alert = critical_monitor.update(
                fatigue_score=fatigue_score,
                is_drowsy=ear_d.is_drowsy,
                is_distracted=hp_d.is_distracted,
                location=loc,
            )
            if pull_over_latched:
                alert_msg = "PULL OVER & TAKE REST! (Press R to Reset)"
                alert_m.set_alert(
                    "stop_now", True,
                    speech="Warning! Repeated drowsiness detected. Please pull over safely and take a rest.",
                    priority=3,
                )
                overlay = frame.copy()
                cv2.rectangle(overlay, (0, H - 96), (W, H - 56), (0, 0, 220), -1)
                cv2.addWeighted(overlay, 0.85, frame, 0.15, 0, frame)
                cv2.putText(
                    frame, "PULL OVER & TAKE REST! (Press R to Reset)", (14, H - 70),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2,
                )
            elif stop_alert:
                alert_msg = stop_alert
                alert_m.set_alert(
                    "stop_now", True,
                    speech="Danger! Critical condition. Please stop the vehicle immediately.",
                    priority=3,
                )
            else:
                alert_m.set_alert("stop_now", False)

            critical_monitor.draw_on_frame(frame)
            elapsed = critical_monitor.get_elapsed()

            if fatigue_score >= 75:
                emergency.check_and_alert(fatigue_score)

            # ── Logging ───────────────────────────────────────────────
            reporter.log_frame(
                ear=ear_val, mar=mar_val,
                pitch=pitch, yaw=yaw, roll=roll,
                is_drowsy=ear_d.is_drowsy,
                is_yawning=mar_d.is_yawning,
                is_distracted=hp_d.is_distracted,
                phone_detected=phone_detected,
                fatigue_score=fatigue_score,
            )

            # ── Web Telemetry Broadcast ───────────────────────────────
            if update_state:
                from detectors.fatigue_score import FatigueScoreCalculator as FSC
                update_state(
                    ear=round(ear_val, 3), mar=round(mar_val, 3),
                    pitch=round(pitch, 2), yaw=round(yaw, 2), roll=round(roll, 2),
                    fatigue_score=round(fatigue_score, 1),
                    fatigue_level=FSC.level(fatigue_score),
                    is_drowsy=ear_d.is_drowsy,
                    is_yawning=mar_d.is_yawning,
                    is_distracted=hp_d.is_distracted,
                    phone_detected=phone_detected,
                    blink_count=ear_d.blink_count,
                    yawn_count=mar_d.yawn_count,
                    head_alerts=hp_d.alert_count,
                    fps=round(fps, 1),
                    face_detected=(res.multi_face_landmarks is not None),
                    camera_connected=True,
                    alert_msg=alert_msg,
                    session_time=session_time,
                    critical_elapsed=round(elapsed, 1),
                    light_mode=light_mode,
                    brightness=round(brightness, 1),
                    gaze_direction=gaze_dir,
                    is_looking_down=gaze_d.is_looking_down,
                    is_calibrating=calibrator.is_calibrating,
                    calibrated=calibrator.is_calibrated,
                    calibration_pct=round(calibrator.get_progress(), 1),
                    calibrated_threshold=calibrator.calibrated_ear_threshold,
                    ear_threshold=round(ear_d.threshold, 3),
                    mar_threshold=round(mar_d.threshold, 3),
                    driving_time=break_status["elapsed_str"],
                    break_due=break_status["break_due"],
                    break_remaining=break_status["remaining_str"],
                    drowsy_strikes=drowsy_episode_count,
                    max_drowsy_strikes=max_drowsy_strikes,
                    pull_over_latched=pull_over_latched,
                    perclos=perclos_val,
                    perclos_valid=perclos_ok,
                    incident_recording_enabled=bool(incident_rec is not None),
                    transformer_available=tx_res["available"],
                    transformer_ready=tx_res["ready"],
                    transformer_state=tx_res["state"],
                    transformer_confidence=tx_res["confidence"],
                    transformer_probs=tx_res["probs"],
                    transformer_buffer_pct=tx_res["buffer_pct"],
                )

            # ── HUD Drawing ───────────────────────────────────────────
            hud.draw_panel(
                frame, ear_val, mar_val, pitch, yaw, roll,
                ear_d.blink_count, mar_d.yawn_count, hp_d.alert_count,
                ear_d.threshold, mar_d.threshold,
                hp_d.pitch_low, hp_d.pitch_high,
                hp_d.yaw_limit, hp_d.roll_limit,
            )
            hud.draw_fps(frame, fps)
            night_enh.draw_mode_indicator(frame)

            if calibrator.is_calibrating:
                hud.draw_calibration(
                    frame, calibrator.get_progress(),
                    calibrator.get_time_left(),
                    calibrator.summary_text,
                )
            hud.draw_break_status(frame, break_status["elapsed_str"], break_status["break_due"])
            if tx_res["available"] and tx_res["ready"]:
                tx_label = f"TX: {tx_res['state']} ({tx_res['confidence']:.0%})"
                tx_color = (0, 200, 0) if tx_res["state"] == "ALERT" else (0, 140, 255) if tx_res["state"] != "DROWSY" else (0, 0, 220)
            elif tx_res["available"]:
                tx_label = f"TX: WARMING ({tx_res['buffer_pct']:.0f}%)"
                tx_color = (0, 200, 255)
            else:
                tx_label = "TX: NO MODEL"
                tx_color = (140, 140, 140)
            cv2.putText(frame, tx_label, (W - 220, H - 40), cv2.FONT_HERSHEY_SIMPLEX, 0.45, tx_color, 1)
            strike_col = (0, 0, 220) if pull_over_latched else (0, 165, 255) if drowsy_episode_count >= max_drowsy_strikes - 1 and drowsy_episode_count > 0 else (180, 180, 180)
            strike_txt = f"STRIKES: {drowsy_episode_count}/{max_drowsy_strikes}" + (" [LATCHED]" if pull_over_latched else "")
            cv2.putText(frame, strike_txt, (W - 220, H - 58), cv2.FONT_HERSHEY_SIMPLEX, 0.45, strike_col, 1 if not pull_over_latched else 2)
            pc_txt = f"PERCLOS: {perclos_val:.1f}%" if perclos_ok and perclos_val is not None else "PERCLOS: --"
            pc_col = (0, 0, 220) if (perclos_val or 0) >= 30 else (0, 165, 255) if (perclos_val or 0) >= 15 else (0, 200, 0) if perclos_ok else (140, 140, 140)
            cv2.putText(frame, pc_txt, (W - 220, H - 76), cv2.FONT_HERSHEY_SIMPLEX, 0.45, pc_col, 1)

            if update_frame:
                update_frame(frame)

            cv2.imshow(window_name, frame)
            if cv2.getWindowProperty(window_name, cv2.WND_PROP_VISIBLE) < 1:
                break

            key = cv2.waitKey(1) & 0xFF
            if key == 27:
                break
            elif key in (ord("c"), ord("C")):
                calibrator.start_calibration()
                alert_m.play_pattern("warning")
                print("[INFO] Re-starting driver calibration...")
            elif key in (ord("r"), ord("R")):
                ear_d.reset()
                mar_d.reset()
                hp_d.reset()
                gaze_d.reset()
                phone_d.reset()
                tx_d.reset()
                perclos_t.reset()
                break_adv.reset()
                drowsy_episode_count = 0
                was_drowsy = False
                last_drowsy_end = 0.0
                pull_over_latched = False
                critical_monitor._show_rest_until = 0.0
                for a_id in ("drowsy", "yawn", "head", "gaze", "phone", "driver_missing", "stop_now"):
                    alert_m.set_alert(a_id, False)
                print("[INFO] Reset all counters and cleared pull-over alarm.")

    finally:
        # Immediate cleanup: silence beeper and alerts
        for a_id in ("drowsy", "yawn", "head", "gaze", "phone", "driver_missing", "camera_lost", "stop_now"):
            alert_m.set_alert(a_id, False)

        if end_web_session:
            end_web_session()
        cap.release()
        cv2.destroyAllWindows()

        summary = reporter.finalize(
            blink_count=ear_d.blink_count,
            yawn_count=mar_d.yawn_count,
            head_alert_count=hp_d.alert_count,
        )
        print(f"\n[REPORT] Summary saved: {summary}")
        print(f"[REPORT] Frames CSV:    {reporter.frames_path}")

        emergency.send_session_report(
            summary,
            extra={
                "drowsy_strikes": drowsy_episode_count,
                "pull_over_latched": pull_over_latched,
            },
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DMS Driver Safety System")
    parser.add_argument("--config",   default="config.yaml")
    parser.add_argument("--camera",   type=int, default=0)
    parser.add_argument("--no-tts",   action="store_true")
    parser.add_argument("--no-web",   action="store_true")
    parser.add_argument("--evaluate", default=None)
    args = parser.parse_args()

    cfg = load_config(args.config)
    try:
        run(
            cfg,
            camera_index=args.camera,
            no_tts=args.no_tts,
            no_web=args.no_web,
            evaluate_path=args.evaluate,
        )
    except KeyboardInterrupt:
        print("\n[INFO] DMS session ended by user.")
