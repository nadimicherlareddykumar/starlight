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

import io
import logging
import math
import os
import platform
import queue
import struct
import tempfile
import threading
import time
import wave

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 22050
_CHIME_CACHE = {}
_CHIME_FILE_CACHE = {}
_CHIME_DIR = os.path.join(tempfile.gettempdir(), "driveguard_chimes")
_CHIME_LOCK = threading.Lock()


def _synthesize_chime(notes, *, gain=17000, alarm=False):
    """Synthesize a smooth automotive alarm or chime WAV (pure stdlib, cached in memory)."""
    key = (tuple(notes), int(gain), bool(alarm))
    with _CHIME_LOCK:
        cached = _CHIME_CACHE.get(key)
        if cached is not None:
            return cached
        samples = []
        for freq, dur_ms, gap_ms in notes:
            n_frames = max(1, int(_SAMPLE_RATE * dur_ms / 1000.0))
            attack = max(1, int(_SAMPLE_RATE * (0.006 if alarm else 0.012)))
            release = max(1, int(_SAMPLE_RATE * (0.018 if alarm else 0.045)))
            if freq <= 0:
                samples.extend([0] * n_frames)
            else:
                for i in range(n_frames):
                    t = i / _SAMPLE_RATE
                    env = 1.0
                    if i < attack:
                        env = 0.5 * (1.0 - math.cos(math.pi * i / attack))
                    elif i > n_frames - release:
                        rem = n_frames - i
                        env = 0.5 * (1.0 - math.cos(math.pi * rem / release))
                    if alarm:
                        # Rich urgent dual-harmonic automotive alarm with slight frequency vibrato
                        f_inst = freq * (1.0 + 0.03 * math.sin(2.0 * math.pi * 12.0 * t))
                        wave_val = (
                            0.62 * math.sin(2.0 * math.pi * f_inst * t)
                            + 0.25 * math.sin(2.0 * math.pi * (f_inst * 2.0) * t)
                            + 0.13 * math.sin(2.0 * math.pi * (f_inst * 3.0) * t)
                        )
                        amp_env = env
                    else:
                        decay = math.exp(-3.2 * (t / max(0.05, dur_ms / 1000.0)))
                        wave_val = (
                            0.72 * math.sin(2.0 * math.pi * freq * t)
                            + 0.18 * math.sin(2.0 * math.pi * (freq * 2.0) * t)
                            + 0.10 * math.sin(2.0 * math.pi * (freq * 1.5) * t)
                        )
                        amp_env = env * (0.45 + 0.55 * decay)
                    amp = int(max(-32767, min(32767, gain * amp_env * wave_val)))
                    samples.append(amp)
            if gap_ms > 0:
                samples.extend([0] * int(_SAMPLE_RATE * gap_ms / 1000.0))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(_SAMPLE_RATE)
            wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
        data = buf.getvalue()
        _CHIME_CACHE[key] = data
        return data


def _get_chime_path(notes, *, gain=17000, alarm=False) -> str:
    """Return path to a cached synthesized WAV file (required by SND_FILENAME | SND_ASYNC)."""
    key = (tuple(notes), int(gain), bool(alarm))
    with _CHIME_LOCK:
        cached = _CHIME_FILE_CACHE.get(key)
        if cached and os.path.isfile(cached):
            return cached
    wav_bytes = _synthesize_chime(notes, gain=gain, alarm=alarm)
    with _CHIME_LOCK:
        os.makedirs(_CHIME_DIR, exist_ok=True)
        fname = f"chime_{abs(hash(key))}.wav"
        path = os.path.join(_CHIME_DIR, fname)
        with open(path, "wb") as f:
            f.write(wav_bytes)
        _CHIME_FILE_CACHE[key] = path
        return path


# Automotive alarm + chime profiles: (freq_hz, duration_ms, pause_after_ms)
CHIME_PATTERNS = {
    # Urgent pulsing alarms (played louder with alarm=True)
    "drowsy":         [(960.0, 140, 40), (1440.0, 140, 40), (960.0, 140, 40), (1440.0, 180, 320)],
    "critical":       [(1046.5, 130, 35), (1568.0, 130, 35), (1046.5, 130, 35), (1568.0, 200, 260)],
    "emergency":      [(1046.5, 130, 35), (1568.0, 130, 35), (1046.5, 130, 35), (1568.0, 200, 260)],
    "stop_now":       [(1046.5, 130, 35), (1568.0, 130, 35), (1046.5, 130, 35), (1568.0, 200, 260)],
    "urgent":         [(960.0, 140, 40), (1440.0, 140, 40), (960.0, 140, 40), (1440.0, 180, 320)],
    # High-priority attention alarms
    "phone":          [(880.0, 110, 40), (1318.5, 120, 60), (880.0, 110, 40), (1318.5, 160, 320)],
    "driver_missing": [(587.33, 150, 50), (880.0, 170, 80), (587.33, 150, 50), (880.0, 190, 320)],
    "camera_lost":    [(493.88, 170, 60), (659.25, 200, 300)],
    # Warning chimes
    "head":           [(659.25, 130, 45), (493.88, 170, 320)],
    "gaze":           [(587.33, 120, 45), (440.00, 160, 320)],
    "warning":        [(659.25, 120, 45), (493.88, 160, 180)],
    "yawn":           [(523.25, 220, 60), (392.00, 260, 360)],
    # Soft positive chimes
    "break":          [(523.25, 140, 45), (659.25, 140, 45), (783.99, 260, 120)],
    "calibrated":     [(659.25, 110, 35), (783.99, 110, 35), (1046.50, 260, 60)],
}

ALARM_IDS = {"drowsy", "critical", "emergency", "stop_now", "urgent", "phone", "driver_missing"}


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
        self._speaking = False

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
        """Plays a smooth synthesized automotive chime melody once asynchronously."""
        if pattern_name in CHIME_PATTERNS:
            notes = CHIME_PATTERNS[pattern_name]
        else:
            tones = self.PATTERNS.get(pattern_name, [(587, 160)])
            notes = [(float(f), float(d), 40.0) for f, d in tones]

        def _runner():
            if self._is_windows:
                import winsound
                try:
                    is_alarm = pattern_name in ALARM_IDS
                    wav_path = _get_chime_path(notes, gain=26000 if is_alarm else 18000, alarm=is_alarm)
                    winsound.PlaySound(wav_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                except Exception as exc:
                    logger.warning(f"[Audio] Pattern playback error: {exc}")
            else:
                print("\a", end="", flush=True)

        threading.Thread(target=_runner, daemon=True).start()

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
                chosen_id = "warning"
                chosen_profile = DEFAULT_PROFILE
                for a_id, info in self._active_alerts.items():
                    p = info.get("priority", 1)
                    if p > highest_prio:
                        highest_prio = p
                        chosen_id = a_id
                        chosen_profile = ALERT_PROFILES.get(a_id, DEFAULT_PROFILE)

            tones = chosen_profile["tones"]
            gap = chosen_profile["gap"]

            if self._is_windows:
                notes = CHIME_PATTERNS.get(chosen_id, CHIME_PATTERNS["warning"])
                is_alarm = chosen_id in ALARM_IDS
                # Duck alarm slightly while voice guidance is speaking so both remain clear
                gain = (14000 if self._speaking else 26000) if is_alarm else (10000 if self._speaking else 18000)
                total_s = sum(d + g for _, d, g in notes) / 1000.0
                try:
                    wav_path = _get_chime_path(notes, gain=gain, alarm=is_alarm)
                    winsound.PlaySound(wav_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                    waited = 0.0
                    while waited < total_s and self._beeping:
                        time.sleep(0.04)
                        waited += 0.04
                    if not self._beeping:
                        winsound.PlaySound(None, 0)
                except Exception as exc:
                    logger.warning(f"[Audio] Alarm playback error: {exc}")
                if self._beeping:
                    time.sleep(0.25 if self._speaking else gap)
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
                self._speaking = True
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
                self._speaking = False
                self._tts_queue.task_done()

    # ── Helper for One-Shot Tones ─────────────────────────────────────────────
    def _play_tones(self, tones: list):
        notes = [(float(f), float(d), 40.0) for f, d in tones]

        def _runner():
            if self._is_windows:
                import winsound
                try:
                    wav_path = _get_chime_path(notes, gain=20000, alarm=False)
                    winsound.PlaySound(wav_path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                except Exception as exc:
                    logger.warning(f"[Audio] Tone playback error: {exc}")
            else:
                print("\a", end="", flush=True)

        threading.Thread(target=_runner, daemon=True).start()
