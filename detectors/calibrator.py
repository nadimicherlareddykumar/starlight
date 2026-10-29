"""
detectors/calibrator.py
=======================
Driver Baseline Auto-Calibration.
Measures driver's natural open-eye EAR, resting head posture, and gaze angles
during the first 5 seconds of driving (or upon pressing 'C').
Dynamically adapts EAR thresholds, resting head-pose offsets, and gaze baselines
to eliminate false positives caused by different facial morphologies and webcam angles.
"""

import time
import logging
import numpy as np

logger = logging.getLogger(__name__)


class DriverCalibrator:
    """
    Calibrates personalized driver thresholds:
      - Baseline open-eye EAR (filters out blinks)
      - Personalized drowsy threshold = baseline_ear * 0.72 (clamped to [0.18, 0.28])
      - Resting head pose offsets (pitch, yaw, roll)
      - Resting gaze ratios (horizontal, vertical)
    """

    def __init__(self, duration_sec: float = 5.0, min_samples: int = 40):
        self.duration_sec = duration_sec
        self.min_samples = min_samples

        self.is_calibrating: bool = True
        self.is_calibrated: bool = False
        self.start_time: float = time.time()

        self._ear_samples = []
        self._pitch_samples = []
        self._yaw_samples = []
        self._roll_samples = []
        self._h_samples = []
        self._v_samples = []

        # Results
        self.baseline_ear: float = 0.28
        self.calibrated_ear_threshold: float = 0.22
        self.resting_pitch: float = 0.0
        self.resting_yaw: float = 0.0
        self.resting_roll: float = 0.0
        self.resting_h_ratio: float = 0.50
        self.resting_v_ratio: float = 0.55
        self.summary_text: str = ""

    def start_calibration(self):
        """Trigger or reset calibration."""
        self.is_calibrating = True
        self.is_calibrated = False
        self.start_time = time.time()
        self._ear_samples.clear()
        self._pitch_samples.clear()
        self._yaw_samples.clear()
        self._roll_samples.clear()
        self._h_samples.clear()
        self._v_samples.clear()
        self.summary_text = "Calibrating... Look forward naturally"
        logger.info("[Calibrator] Started baseline calibration...")

    def update(
        self,
        ear: float,
        pitch: float,
        yaw: float,
        roll: float,
        face_detected: bool,
        h_ratio: float = 0.5,
        v_ratio: float = 0.5,
    ) -> bool:
        """
        Feed current frame metrics.
        Returns True when calibration just finished on this frame.
        """
        if not self.is_calibrating:
            return False

        if not face_detected:
            self.summary_text = "Waiting for a clear face in the camera"
            return False

        self.summary_text = "Hold a natural forward-facing pose"
        # Only collect open-eye samples (ignore blinks <= 0.16)
        if ear > 0.16:
            self._ear_samples.append(ear)
            self._pitch_samples.append(pitch)
            self._yaw_samples.append(yaw)
            self._roll_samples.append(roll)
            self._h_samples.append(h_ratio)
            self._v_samples.append(v_ratio)

        elapsed = time.time() - self.start_time
        if elapsed >= self.duration_sec and len(self._ear_samples) >= self.min_samples:
            self._finalize()
            return True

        return False

    def get_progress(self) -> float:
        """Returns calibration progress percentage (0 to 100)."""
        if not self.is_calibrating:
            return 100.0 if self.is_calibrated else 0.0
        elapsed = time.time() - self.start_time
        time_progress = elapsed / max(0.1, self.duration_sec)
        sample_progress = len(self._ear_samples) / max(1, self.min_samples)
        return min(99.0, max(0.0, min(time_progress, sample_progress) * 100.0))

    def get_time_left(self) -> float:
        """Remaining calibration seconds."""
        if not self.is_calibrating:
            return 0.0
        elapsed = time.time() - self.start_time
        return max(0.0, self.duration_sec - elapsed)

    def _finalize(self):
        self.is_calibrating = False
        self.is_calibrated = True

        if self._ear_samples:
            # 65th percentile represents natural open-eye state without micro-closures
            self.baseline_ear = float(np.percentile(self._ear_samples, 65))
            # 72% of baseline is robust drowsy threshold
            raw_threshold = self.baseline_ear * 0.72
            # Clamp between 0.18 and 0.28 to prevent false positives from naturally wide eyes
            self.calibrated_ear_threshold = round(float(np.clip(raw_threshold, 0.18, 0.28)), 3)

        if self._pitch_samples:
            self.resting_pitch = round(float(np.median(self._pitch_samples)), 1)
            self.resting_yaw = round(float(np.median(self._yaw_samples)), 1)
            self.resting_roll = round(float(np.median(self._roll_samples)), 1)

        if self._v_samples:
            self.resting_h_ratio = round(float(np.median(self._h_samples)), 2)
            self.resting_v_ratio = round(float(np.median(self._v_samples)), 2)

        self.summary_text = (
            f"CALIBRATED: EAR {self.calibrated_ear_threshold:.3f} "
            f"(Base: {self.baseline_ear:.3f})"
        )
        logger.info(
            f"[Calibrator] Done! Baseline EAR={self.baseline_ear:.3f}, "
            f"Threshold={self.calibrated_ear_threshold:.3f}, "
            f"Resting Head=(P:{self.resting_pitch}, Y:{self.resting_yaw}, R:{self.resting_roll}), "
            f"Resting Gaze=(H:{self.resting_h_ratio}, V:{self.resting_v_ratio})"
        )
