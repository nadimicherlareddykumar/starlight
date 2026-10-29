"""
detectors/phone_detector.py
============================
High-sensitivity, low-flicker YOLO-based cell phone detector.
Supports portrait and landscape orientation, hand-held phones,
and temporal persistence with leaky-integrator smoothing.
"""

import logging
from dataclasses import dataclass, field
import cv2

logger = logging.getLogger(__name__)


@dataclass
class PhoneDetector:
    """
    Detects cell phones using YOLOv8.
    Runs every `skip_frames` frames with temporal confirmation.
    """
    model_path:          str   = "yolov8n.pt"
    skip_frames:         int   = 2
    phone_conf:          float = 0.30     # Sensitive enough for webcam handheld phones
    phone_max_area:      float = 0.50     # Allows phones held closer to camera
    min_aspect:          float = 0.25     # Allows landscape phones (e.g. 1:4)
    max_aspect:          float = 4.00     # Allows portrait phones (e.g. 4:1)
    confirmation_frames: int   = 2        # Consecutive hits to confirm

    detected:    bool = field(default=False, init=False)
    _model:      object = field(default=None, init=False, repr=False)
    _frame_cnt:  int  = field(default=0, init=False)
    _boxes:      list = field(default_factory=list, init=False)
    _hits:       int  = field(default=0, init=False)
    _max_hits:   int  = field(default=5, init=False)

    def __post_init__(self):
        try:
            from ultralytics import YOLO
            self._model = YOLO(self.model_path)
            logger.info(f"[PhoneDetector] YOLO model loaded: {self.model_path}")
        except Exception as exc:
            self._model = None
            logger.warning(f"[PhoneDetector] Disabled: {exc}")

    def update(self, frame, inference_frame=None) -> bool:
        """
        Call on each video frame. Returns True if phone is currently detected.
        Draws bounding box annotations on frame.
        """
        self._frame_cnt += 1
        if self._model is None:
            self.detected = False
            self._boxes = []
            return False

        # On skipped frames, maintain current detection state and re-draw bounding boxes
        if self._frame_cnt % max(1, self.skip_frames) != 0:
            self._draw_boxes(frame)
            return self.detected

        model_frame = inference_frame if inference_frame is not None else frame
        H, W = model_frame.shape[:2]
        frame_area = max(1, H * W)
        candidate_boxes = []

        try:
            results = self._model(model_frame, verbose=False)
            for result in results:
                for box in result.boxes:
                    cls_id = int(box.cls[0])
                    name = self._model.names.get(cls_id, "")
                    conf = float(box.conf[0])

                    # Accept "cell phone" or "remote" (common COCO mislabel for phone backs)
                    is_phone_class = (name == "cell phone")
                    is_remote_class = (name == "remote" and conf >= 0.40)

                    if not (is_phone_class or is_remote_class):
                        continue

                    if conf < self.phone_conf:
                        continue

                    x1, y1, x2, y2 = map(int, box.xyxy[0])
                    bw = max(1, x2 - x1)
                    bh = max(1, y2 - y1)
                    box_area = bw * bh

                    # Rejection filters
                    if (box_area / frame_area) > self.phone_max_area:
                        continue

                    aspect = bh / bw
                    if aspect < self.min_aspect or aspect > self.max_aspect:
                        continue

                    candidate_boxes.append((x1, y1, x2, y2, conf))

        except Exception as err:
            logger.warning(f"[PhoneDetector] Inference error: {err}")

        # Leaky-integrator temporal filtering:
        # Avoids single-frame drops caused by motion blur or temporary angle change
        if candidate_boxes:
            self._hits = min(self._max_hits, self._hits + 1)
            self._boxes = candidate_boxes
        else:
            self._hits = max(0, self._hits - 1)
            if self._hits == 0:
                self._boxes = []

        self.detected = (self._hits >= max(1, self.confirmation_frames))
        self._draw_boxes(frame)
        return self.detected

    def reset(self):
        """Reset internal state."""
        self._hits = 0
        self.detected = False
        self._boxes = []

    def _draw_boxes(self, frame):
        """Draw bounding boxes and confidence on frame."""
        if not self.detected:
            return
        for x1, y1, x2, y2, conf in self._boxes:
            # High-visibility pulsing red box
            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 0, 220), 2)
            label = f"PHONE {conf:.0%}"
            (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.60, 2)
            cv2.rectangle(frame, (x1, max(0, y1 - th - 8)), (x1 + tw + 6, y1), (0, 0, 220), -1)
            cv2.putText(
                frame, label,
                (x1 + 3, max(th, y1 - 4)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.60, (255, 255, 255), 2,
            )
