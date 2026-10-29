"""
detectors/night_enhancer.py
============================
Adaptive illumination engine:
Detects DAY, DUSK, and NIGHT ambient lighting conditions.
Applies fast, structure-preserving gamma enhancement for MediaPipe and YOLO.
"""

import logging
import cv2
import numpy as np

logger = logging.getLogger(__name__)


class NightEnhancer:

    DAY_THRESHOLD  = 100
    DUSK_THRESHOLD = 60

    def __init__(self):
        self.current_mode       = "DAY"
        self.current_brightness = 255.0
        self._frame_cnt         = 0
        self._lut_cache         = {}

        self.ear_threshold = 0.24
        self.mar_threshold = 0.45

    def enhance(self, frame: np.ndarray):
        """
        General enhancement.
        Returns: (enhanced_frame, mode, brightness)
        """
        self._frame_cnt += 1

        if self._frame_cnt % 15 == 0:
            self.current_brightness = self._brightness(frame)
            new_mode = self._mode(self.current_brightness)
            if new_mode != self.current_mode:
                self.current_mode = new_mode
                self._update_thresholds()
                logger.info(
                    f"[Night] Mode: {self.current_mode} "
                    f"brightness={self.current_brightness:.0f}"
                )

        if self.current_mode == "DAY":
            return frame, "DAY", self.current_brightness

        gamma = 1.8 if self.current_mode == "NIGHT" else 1.3
        enhanced = self._gamma(frame, gamma)
        return enhanced, self.current_mode, self.current_brightness

    def enhance_for_yolo(self, frame: np.ndarray) -> np.ndarray:
        """Lightweight enhancement for YOLO inference without washing out details."""
        if self.current_mode == "DAY":
            return frame
        gamma = 1.5 if self.current_mode == "NIGHT" else 1.2
        return self._gamma(frame, gamma)

    def enhance_for_mediapipe(self, frame: np.ndarray) -> np.ndarray:
        """Lightweight enhancement for MediaPipe landmark mesh."""
        if self.current_mode == "DAY":
            return frame
        gamma = 1.6 if self.current_mode == "NIGHT" else 1.3
        return self._gamma(frame, gamma)

    def draw_mode_indicator(self, frame: np.ndarray):
        H, W = frame.shape[:2]
        colors = {
            "DAY":   (0, 210, 60),
            "DUSK":  (0, 165, 255),
            "NIGHT": (255, 120, 50),
        }
        color = colors.get(self.current_mode, (200, 200, 200))
        bx    = W - 165

        cv2.rectangle(frame, (bx, 90), (W-5, 138), (15, 15, 15), -1)
        cv2.rectangle(frame, (bx, 90), (W-5, 138), color, 1)
        cv2.putText(frame, self.current_mode,
                    (bx+8, 112),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.52, color, 2)
        cv2.putText(frame, f"BRT:{self.current_brightness:.0f}",
                    (bx+8, 128),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.36, (150, 150, 150), 1)

    def _gamma(self, frame: np.ndarray, gamma: float) -> np.ndarray:
        key = round(gamma, 1)
        if key not in self._lut_cache:
            inv   = 1.0 / max(0.1, gamma)
            table = np.array([
                min(255, int(((i / 255.0) ** inv) * 255))
                for i in range(256)
            ], dtype=np.uint8)
            self._lut_cache[key] = table
        return cv2.LUT(frame, self._lut_cache[key])

    @staticmethod
    def _brightness(frame: np.ndarray) -> float:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        return float(np.mean(gray))

    def _mode(self, b: float) -> str:
        if b >= self.DAY_THRESHOLD:  return "DAY"
        if b >= self.DUSK_THRESHOLD: return "DUSK"
        return "NIGHT"

    def _update_thresholds(self):
        if self.current_mode == "NIGHT":
            self.ear_threshold = 0.21
            self.mar_threshold = 0.45
        elif self.current_mode == "DUSK":
            self.ear_threshold = 0.22
            self.mar_threshold = 0.45
        else:
            self.ear_threshold = 0.24
            self.mar_threshold = 0.45
