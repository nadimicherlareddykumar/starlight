"""
detectors/fatigue_score.py
===========================
Multi-modal composite fatigue score calculator (0 to 100).
Integrates EAR, MAR, Head Pose, and Phone Detection into a holistic risk index.
"""


class FatigueScoreCalculator:
    """
    Weighted formula:
      - EAR low        → eyes closing     → +0-30 pts
      - Sustained Drowsy → closed eyes    → +0-25 pts
      - MAR high       → yawning          → +0-20 pts
      - Head off-road  → distracted       → +0-15 pts
      - Phone detected → phone in hand    → +0-10 pts

    Risk Scale:
      0-24   = LOW
      25-49  = MODERATE
      50-74  = HIGH
      75-100 = CRITICAL
    """

    def __init__(
        self,
        ear_threshold: float = 0.24,
        mar_threshold: float = 0.45,
    ):
        self.ear_th = ear_threshold
        self.mar_th = mar_threshold

    def set_thresholds(self, ear_th: float, mar_th: float = None):
        """Sync thresholds with calibrator results."""
        self.ear_th = float(ear_th)
        if mar_th is not None:
            self.mar_th = float(mar_th)

    def calculate(
        self,
        ear:            float,
        mar:            float,
        is_drowsy:      bool,
        is_yawning:     bool,
        is_distracted:  bool,
        phone_detected: bool,
        eye_frames:     int,
        drowsy_frames:  int,
    ) -> float:
        score = 0.0

        # EAR component (0-30 points)
        if ear > 0 and self.ear_th > 0:
            ear_ratio = max(0.0, (self.ear_th - ear) / self.ear_th)
            score += ear_ratio * 30.0

        # Sustained drowsiness (0-25 points)
        if is_drowsy:
            score += 25.0
        elif eye_frames > 0 and drowsy_frames > 0:
            score += min(15.0, (eye_frames / drowsy_frames) * 15.0)

        # Yawning (0-20 points)
        if is_yawning:
            score += 20.0
        elif mar > self.mar_th:
            score += 10.0

        # Head distraction (0-15 points)
        if is_distracted:
            score += 15.0

        # Phone use (0-10 points)
        if phone_detected:
            score += 10.0

        return min(100.0, round(score, 1))

    @staticmethod
    def level(score: float) -> str:
        if score < 25:  return "LOW"
        if score < 50:  return "MODERATE"
        if score < 75:  return "HIGH"
        return "CRITICAL"

    @staticmethod
    def color(score: float):
        """Returns BGR color for HUD display."""
        if score < 25:  return (0, 200, 0)       # green
        if score < 50:  return (0, 200, 255)     # yellow
        if score < 75:  return (0, 140, 255)     # orange
        return (0, 0, 220)                       # red
