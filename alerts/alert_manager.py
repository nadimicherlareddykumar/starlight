"""
alerts/alert_manager.py
======================
High-reliability automotive safety alerting system.
Features:
- Continuous active beeping while ANY danger/violation is detected.
- Asynchronous Windows SAPI TTS voice notes that speak on trigger and repeat during sustained violations.
- Priority-based acoustic profiles (Urgent / Phone / Warning).
- Immediate silence when all violations clear.
- Backwards compatible with single-shot triggers and one-off chimes.
"""

import logging
import platform
import queue
import threading
import time

logger = logging.getLogger(__name__)


# ── Alert Profiles ────────────────────────────────────────────────────────────
# priority: 3=URGENT (drowsy, emergency), 2=HIGH (phone, driver missing), 1=WARNING (head, gaze, yawn)
ALERT_PROFILES = {
    "drowsy":         {"priority": 3, "tones": [(2000, 110), (2400, 110)], "gap": 0.06},
    "critical":       {"priority": 3, "tones": [(2200, 120), (2600, 120)], "gap": 0.05},
    "emergency":      {"priority": 3, "tones": [(2200, 120), (2600, 120)], "gap": 0.05},
    "stop_now":       {"priority": 3, "tones": [(2200, 120), (2600, 120)], "gap": 0.05},
    "phone":          {"priority": 2, "tones": [(1600, 130), (1900, 130)], "gap": 0.08},
    "driver_missing": {"priority": 2, "tones": [(1500, 140), (1800, 140)], "gap": 0.09},
    "camera_lost":    {"priority": 2, "tones": [(1400, 150), (1700, 150)], "gap": 0.10},
    "head":           {"priority": 1, "tones": [(1200, 140)],               "gap": 0.11},
    "gaze":           {"priority": 1, "tones": [(1100, 140)],               "gap": 0.12},
    "yawn":           {"priority": 1, "tones": [(1000, 150)],               "gap": 0.14},
}

DEFAULT_PROFILE = {"priority": 1, "tones": [(1200, 140)], "gap": 0.10}


class AlertManager:
    """
    Manages audio alerts, continuous pulse beepers, and spoken voice guidance.
    """

    PATTERNS = {
        "urgent":     [(1800, 130), (2400, 150), (1800, 130), (2400, 170)],
        "warning":    [(1200, 120), (1600, 140)],
        "phone":      [(1500, 130), (1900, 130), (1500, 130), (1900, 180)],
        "break":      [(900, 140), (1200, 140), (1500, 220)],
        "calibrated": [(600, 90), (900, 110), (1400, 160)],
    }

    def __init__(self, cooldown: float = 4.0, tts_rate: int = 150, voice_repeat: float = 5.0):
        self.cooldown = float(cooldown)
        self.voice_repeat_interval = float(voice_repeat)
        self.tts_enabled = (tts_rate > 0)
        self._is_windows = platform.system() == "Windows"

        # Lock for thread-safe state modification
        self._lock = threading.Lock()

        # Dictionary of active alerts: alert_id -> {"speech": str, "priority": int, "last_spoken": float}
        self._active_alerts = {}

        # Last trigger timestamps for single-shot / rate-limited triggers
        self._last_alert_time = {}

        # Continuous beeper state
        self._beeping = False
        self._beeper_thread = None

        # Dedicated TTS worker
        self._tts_queue = queue.Queue()
        self._tts_thread = threading.Thread(target=self._tts_worker, daemon=True)
        self._tts_thread.start()

    # ── Continuous State API ──────────────────────────────────────────────────
    def set_alert(
        self,
        alert_id: str,
        active: bool,
        speech: str = "",
        priority: int = None,
    ):
        """
        Sets an alert state to active or inactive.
        When active=True:
            - Starts continuous beeping in background.
            - Speaks the voice note immediately, and repeats it periodically while active.
        When active=False:
            - Deactivates this alert. If no active alerts remain, stops beeping immediately.
        """
        now = time.time()
        profile = ALERT_PROFILES.get(alert_id, DEFAULT_PROFILE)
        prio = priority if priority is not None else profile["priority"]

        with self._lock:
            if active:
                if alert_id not in self._active_alerts:
                    # New alert activation
                    self._active_alerts[alert_id] = {
                        "speech": speech,
                        "priority": prio,
                        "last_spoken": now,
                    }
                    logger.info(f"[Alert Activated] {alert_id} (prio {prio}): {speech}")
                    if speech and self.tts_enabled:
                        self._speak_async(speech)
                else:
                    # Already active — update speech if changed, check repeat timer
                    entry = self._active_alerts[alert_id]
                    if speech:
                        entry["speech"] = speech
                    entry["priority"] = prio
                    if speech and self.tts_enabled and (now - entry["last_spoken"]) >= self.voice_repeat_interval:
                        entry["last_spoken"] = now
                        self._speak_async(speech)

                # Ensure continuous beeper is running
                if not self._beeping:
                    self._beeping = True
                    self._beeper_thread = threading.Thread(target=self._beeper_loop, daemon=True)
                    self._beeper_thread.start()

            else:
                # Deactivate
                if alert_id in self._active_alerts:
                    del self._active_alerts[alert_id]
                    logger.info(f"[Alert Cleared] {alert_id}")

                if not self._active_alerts:
                    self._beeping = False

    def is_active(self, alert_id: str = None) -> bool:
        """Returns True if any alert (or specific alert_id) is currently active."""
        with self._lock:
            if alert_id is None:
                return len(self._active_alerts) > 0
            return alert_id in self._active_alerts

    # ── Backwards Compatible Single-Shot Trigger ─────────────────────────────
    def trigger(
        self,
        alert_id: str,
        beep_freq: int = 1000,
        beep_dur: int = 600,
        speech: str = "",
        force: bool = False,
    ) -> bool:
        """
        Legacy / one-shot trigger with cooldown.
        Plays pattern and queues speech once.
        """
        now = time.time()
        with self._lock:
            last = self._last_alert_time.get(alert_id, 0.0)
            if not force and (now - last) < self.cooldown:
                return False
            self._last_alert_time[alert_id] = now

        # Play appropriate pattern or tone
        if alert_id in self.PATTERNS:
            self.play_pattern(alert_id)
        elif alert_id in ("drowsy", "critical", "emergency", "stop_now"):
            self.play_pattern("urgent")
        elif alert_id == "phone":
            self.play_pattern("phone")
        elif alert_id in ("head", "gaze", "yawn", "driver_missing", "camera_lost"):
            self.play_pattern("warning")
        else:
            self._play_tones([(beep_freq, beep_dur)])

        if speech and self.tts_enabled:
            self._speak_async(speech)

        logger.info(f"[Alert Trigger] {alert_id}: {speech}")
        return True

    def reset_cooldown(self, alert_id: str):
        """Clears single-shot cooldown history for alert_id."""
        with self._lock:
            self._last_alert_time.pop(alert_id, None)

    def play_pattern(self, pattern_name: str):
        """Plays a multi-tone acoustic melody once asynchronously."""
        tones = self.PATTERNS.get(pattern_name, [(1000, 250)])
        self._play_tones(tones)

    # ── Continuous Beeper Thread ──────────────────────────────────────────────
    def _beeper_loop(self):
        """
        Background loop: continually emits pulsed alarm tones while self._beeping is True.
        Dynamically adapts tones to highest priority active alert.
        """
        if self._is_windows:
            import winsound

        while True:
            with self._lock:
                if not self._beeping or not self._active_alerts:
                    self._beeping = False
                    break

                # Find highest priority alert profile
                highest_prio = -1
                chosen_profile = DEFAULT_PROFILE
                for a_id, info in self._active_alerts.items():
                    p = info.get("priority", 1)
                    if p > highest_prio:
                        highest_prio = p
                        chosen_profile = ALERT_PROFILES.get(a_id, DEFAULT_PROFILE)

            tones = chosen_profile["tones"]
            gap = chosen_profile["gap"]

            if self._is_windows:
                for freq, dur in tones:
                    if not self._beeping:
                        break
                    try:
                        winsound.Beep(int(freq), int(dur))
                    except Exception:
                        pass
                time.sleep(gap)
            else:
                print("\a", end="", flush=True)
                time.sleep(0.20)

    # ── TTS Worker ────────────────────────────────────────────────────────────
    def _speak_async(self, text: str):
        if not self.tts_enabled or not text:
            return
        # Avoid backing up dozens of messages
        if self._tts_queue.qsize() < 2:
            self._tts_queue.put(text)

    def _tts_worker(self):
        """
        Dedicated background worker for SAPI TTS voice notes.
        Uses win32com SAPI with SVSFlagsAsync for zero video lag.
        """
        speaker = None
        use_sapi = False

        if self._is_windows:
            try:
                import win32com.client
                speaker = win32com.client.Dispatch("SAPI.SpVoice")
                speaker.Rate = 1       # -10 to 10; 1 = clear, crisp alert pace
                speaker.Volume = 100   # maximum clear volume
                use_sapi = True
                logger.info("[TTS] Windows SAPI SpVoice initialized successfully.")
            except Exception as e:
                logger.warning(f"[TTS] win32com SAPI failed: {e}. Trying pyttsx3 fallback.")
                speaker = None

        if not use_sapi:
            try:
                import pyttsx3
                speaker = pyttsx3.init()
                speaker.setProperty("rate", 160)
            except Exception as e:
                logger.warning(f"[TTS] pyttsx3 failed: {e}")
                speaker = None

        while True:
            text = self._tts_queue.get()
            if text is None:
                break
            try:
                if use_sapi and speaker is not None:
                    # Flag 0 = Synchronous on this worker thread (worker blocks, but main loop does not)
                    speaker.Speak(text, 0)
                elif speaker is not None:
                    speaker.say(text)
                    speaker.runAndWait()
                else:
                    print(f"[VOICE ALERT] {text}")
            except Exception as e:
                logger.warning(f"[TTS] Voice playback error: {e}")
                print(f"[VOICE ALERT] {text}")
            finally:
                self._tts_queue.task_done()

    # ── Helper for One-Shot Tones ─────────────────────────────────────────────
    def _play_tones(self, tones: list):
        def _runner():
            if self._is_windows:
                import winsound
                for freq, dur in tones:
                    try:
                        winsound.Beep(max(37, min(32767, int(freq))), max(10, int(dur)))
                    except Exception:
                        pass
            else:
                print("\a", end="", flush=True)

        threading.Thread(target=_runner, daemon=True).start()
