"""
emergency/emergency_alert.py  — v5 (cooldown bug fixed)
=========================================================
BUG FIX:
  Pehle problem: cooldown 10 minutes tha lekin main loop har frame
  pe check_and_alert() call karta tha. Pehli baar bhi cooldown mein
  tha isliye alert kabhi fire nahi hua.

  Fix: _last_sent = 0.0 se start — matlab pehla alert HAMESHA fire hoga.
  Uske baad cooldown_minutes ka wait hoga.

Gmail + Telegram alerts with IP location + Google Maps link.
"""

import time
import logging
import threading
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime

logger = logging.getLogger(__name__)


def get_ip_location() -> dict:
    """ip-api.com se current location fetch karo. Free, no key needed."""
    try:
        import requests
        resp = requests.get(
            "http://ip-api.com/json/",
            timeout=5,
            params={"fields": "city,regionName,country,lat,lon,isp,query"},
        )
        if resp.status_code == 200:
            d    = resp.json()
            lat  = d.get("lat", 0)
            lon  = d.get("lon", 0)
            return {
                "city":      d.get("city", "Unknown"),
                "region":    d.get("regionName", ""),
                "country":   d.get("country", ""),
                "lat":       lat,
                "lon":       lon,
                "maps_link": f"https://www.google.com/maps?q={lat},{lon}",
                "ip":        d.get("query", ""),
                "display":   f"{d.get('city','')}, {d.get('regionName','')}, {d.get('country','')}",
            }
    except Exception as e:
        logger.warning(f"[Location] {e}")
    return {
        "city": "Unknown", "region": "", "country": "",
        "lat": 0, "lon": 0,
        "maps_link": "Location unavailable",
        "display": "Location unavailable",
    }


class EmergencyAlertSystem:
    """
    Fatigue score critical hone pe Email + Telegram alert.
    BUG FIX: _last_sent starts at 0 so first alert always fires.
    """

    def __init__(self, cfg: dict):
        self.enabled   = cfg.get("enabled", False)
        self.threshold = cfg.get("critical_fatigue_threshold", 75)
        self.cooldown  = cfg.get("cooldown_minutes", 10) * 60

        # BUG FIX: was some positive value before — now 0.0 so first alert fires
        self._last_sent = 0.0

        self.gmail_cfg        = cfg.get("gmail", {})
        self.gmail_enabled    = self.gmail_cfg.get("enabled", False)
        self.telegram_cfg     = cfg.get("telegram", {})
        self.telegram_enabled = self.telegram_cfg.get("enabled", False)

        # Cache location so we don't fetch on every call
        self._cached_location: dict = {}
        self._location_fetched: bool = False
        self.send_report_on_exit: bool = bool(cfg.get("send_session_report", True))

        if self.enabled:
            self._verify_setup()
            # Fetch location on startup
            threading.Thread(
                target=self._prefetch_location,
                daemon=True,
            ).start()

    # ------------------------------------------------------------------
    def _prefetch_location(self):
        """Startup pe location fetch karo taaki alert delay na ho."""
        logger.info("[Emergency] Pre-fetching location...")
        self._cached_location  = get_ip_location()
        self._location_fetched = True
        logger.info(f"[Emergency] Location ready: {self._cached_location.get('display')}")

    def _verify_setup(self):
        if self.gmail_enabled:
            missing = [k for k in ["sender_email","app_password","receiver_email"]
                       if not self.gmail_cfg.get(k)]
            if missing:
                logger.warning(f"[Email] Missing config: {missing}")
                self.gmail_enabled = False
            else:
                logger.info("[Email] Gmail ready - OK")

        if self.telegram_enabled:
            missing = [k for k in ["bot_token","chat_id"]
                       if not self.telegram_cfg.get(k)]
            if missing:
                logger.warning(f"[Telegram] Missing config: {missing}")
                self.telegram_enabled = False
            else:
                logger.info("[Telegram] Telegram ready - OK")

    # ------------------------------------------------------------------
    def check_and_alert(self, fatigue_score: float):
        """
        Main loop se call karo.
        FIXED: _last_sent=0 ensures first alert always fires.
        """
        if not self.enabled:
            return
        if fatigue_score < self.threshold:
            return

        now = time.time()
        if (now - self._last_sent) < self.cooldown:
            remaining = int(self.cooldown - (now - self._last_sent))
            logger.debug(f"[Emergency] Cooldown: {remaining}s remaining")
            return

        self._last_sent = now
        logger.warning(f"[Emergency] FIRING alert! Score={fatigue_score:.1f}")
        print(f"\n[EMERGENCY] Alert firing! Fatigue={fatigue_score:.1f}/100")

        threading.Thread(
            target=self._send_all,
            args=(fatigue_score,),
            daemon=True,
        ).start()

    # ------------------------------------------------------------------
    def _send_all(self, fatigue_score: float):
        # Use cached location if available, else fetch now
        if self._location_fetched and self._cached_location:
            loc = self._cached_location
        else:
            loc = get_ip_location()
            self._cached_location = loc

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[EMERGENCY] Location: {loc['display']}")

        if self.gmail_enabled:
            self._send_email(fatigue_score, loc, now_str)
        if self.telegram_enabled:
            self._send_telegram(fatigue_score, loc, now_str)

    # ── Gmail ──────────────────────────────────────────────────────────
    def _send_email(self, fatigue_score: float, loc: dict, now_str: str):
        try:
            g       = self.gmail_cfg
            subject = f"🚨 DRIVER SAFETY ALERT — Fatigue {fatigue_score:.0f}/100"
            body    = (
                f"DRIVER SAFETY ALERT\n{'='*45}\n"
                f"Time          : {now_str}\n"
                f"Fatigue Score : {fatigue_score:.0f}/100  ⚠️ CRITICAL\n"
                f"{'='*45}\n\n"
                f"📍 APPROXIMATE LOCATION:\n"
                f"   {loc['display']}\n"
                f"   Coords: {loc['lat']}, {loc['lon']}\n\n"
                f"🗺️ GOOGLE MAPS: {loc['maps_link']}\n\n"
                f"{'='*45}\n"
                f"Driver ka fatigue score critical hai.\n"
                f"Kripya turant contact karein!\n\n"
                f"NOTE: Location IP-based — ~1-5km accurate\n"
                f"— Driver Safety System"
            )
            msg = MIMEMultipart()
            msg["From"]    = g["sender_email"]
            msg["To"]      = g["receiver_email"]
            msg["Subject"] = subject
            msg.attach(MIMEText(body, "plain"))

            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as srv:
                srv.login(g["sender_email"], g["app_password"])
                srv.sendmail(g["sender_email"], g["receiver_email"], msg.as_string())

            logger.info(f"[Email] Sent to {g['receiver_email']} ✅")
            print(f"[EMERGENCY] Email sent ✅")

        except smtplib.SMTPAuthenticationError:
            print("[EMERGENCY EMAIL ERROR] Wrong App Password — check config.yaml")
        except Exception as e:
            logger.error(f"[Email] {e}")
            print(f"[EMERGENCY EMAIL ERROR] {e}")

    # ── Telegram ───────────────────────────────────────────────────────
    def _send_telegram(self, fatigue_score: float, loc: dict, now_str: str):
        try:
            import requests
            t       = self.telegram_cfg
            message = (
                f"🚨 *DRIVER SAFETY ALERT* 🚨\n\n"
                f"⏰ *Time:* {now_str}\n"
                f"😴 *Fatigue:* `{fatigue_score:.0f}/100` CRITICAL\n\n"
                f"📍 *Location:*\n"
                f"🏙️ {loc['display']}\n"
                f"🌐 `{loc['lat']}, {loc['lon']}`\n\n"
                f"🗺️ [Open in Google Maps]({loc['maps_link']})\n\n"
                f"⚠️ Driver se turant contact karein!\n"
                f"_Location IP-based, ~1-5km accurate_"
            )
            url  = f"https://api.telegram.org/bot{t['bot_token']}/sendMessage"
            resp = requests.post(url, data={
                "chat_id":    str(t["chat_id"]),
                "text":       message,
                "parse_mode": "Markdown",
            }, timeout=10)

            if resp.status_code == 200:
                print("[EMERGENCY] Telegram sent ✅")
            else:
                print(f"[EMERGENCY TELEGRAM ERROR] {resp.text}")

        except Exception as e:
            logger.error(f"[Telegram] {e}")
            print(f"[EMERGENCY TELEGRAM ERROR] {e}")

    def send_session_report(self, summary_csv_path: str, extra: dict = None) -> bool:
        """Send final session report summary + HTML scorecard to Telegram on exit."""
        if not self.enabled or not self.telegram_enabled or not self.send_report_on_exit:
            return False
        try:
            import csv
            import os
            import requests

            if not summary_csv_path or not os.path.isfile(summary_csv_path):
                return False

            with open(summary_csv_path, newline="", encoding="utf-8") as f:
                row = next(csv.DictReader(f), None)
            if not row:
                return False

            t = self.telegram_cfg
            token = t.get("bot_token")
            chat_id = str(t.get("chat_id", ""))
            if not token or not chat_id:
                return False

            extra = extra or {}
            strikes = extra.get("drowsy_strikes", 0)
            latched = "YES" if extra.get("pull_over_latched") else "No"
            loc_display = self._cached_location.get("display", "")

            text = (
                f"📋 *DRIVEGUARD SESSION REPORT*\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🗓 *Date:* `{row.get('session_date', '')}`\n"
                f"⏱ *Duration:* `{row.get('duration_seconds', '0')}s`  |  *Frames:* `{row.get('total_frames', '0')}`\n"
                f"🛡 *Safety Grade:* *{row.get('safety_grade', 'N/A')}* (`{row.get('safety_score', 'N/A')}/100`)\n"
                f"⚠ *Risk Level:* `{row.get('risk_level', 'UNKNOWN')}`\n\n"
                f"👁 *Blinks:* `{row.get('blink_count', '0')}`  |  *Drowsy:* `{row.get('drowsy_percent', '0')}%`\n"
                f"🥱 *Yawns:* `{row.get('yawn_count', '0')}`  |  *Head Alerts:* `{row.get('head_alert_count', '0')}`\n"
                f"👀 *Distracted:* `{row.get('distracted_percent', '0')}%`  |  *Phone Frames:* `{row.get('phone_frames', '0')}`\n"
                f"😴 *Fatigue Avg / Max:* `{row.get('avg_fatigue_score', '0')} / {row.get('max_fatigue_score', '0')}`\n"
                f"🚨 *Drowsy Strikes:* `{strikes}`  |  *Pull-Over Latched:* `{latched}`\n"
            )
            if loc_display and loc_display != "Location unavailable":
                text += f"📍 *Location:* {loc_display}\n"
            text += "\n_DriveGuard Driver Safety System_"

            base_url = f"https://api.telegram.org/bot{token}"
            resp = requests.post(
                f"{base_url}/sendMessage",
                data={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
                timeout=10,
            )
            sent_ok = resp.status_code == 200
            if sent_ok:
                logger.info("[Telegram] Session report summary sent [OK]")
                print("[TELEGRAM] Session report summary sent [OK]", flush=True)
            else:
                logger.error(f"[Telegram] Session report failed: {resp.text}")
                print(f"[TELEGRAM ERROR] {resp.text}", flush=True)

            # Attach the standalone HTML scorecard if generated
            scorecard_path = summary_csv_path.replace("_summary.csv", "_scorecard.html")
            if os.path.isfile(scorecard_path):
                with open(scorecard_path, "rb") as doc:
                    doc_resp = requests.post(
                        f"{base_url}/sendDocument",
                        data={"chat_id": chat_id, "caption": f"Safety Scorecard ({row.get('session_id', '')})"},
                        files={"document": (os.path.basename(scorecard_path), doc, "text/html")},
                        timeout=15,
                    )
                if doc_resp.status_code == 200:
                    logger.info("[Telegram] HTML scorecard attached [OK]")
                    print("[TELEGRAM] HTML scorecard sent [OK]", flush=True)
                else:
                    logger.warning(f"[Telegram] Scorecard upload failed: {doc_resp.text}")
            return sent_ok
        except Exception as e:
            logger.error(f"[Telegram] Session report error: {e}")
            print(f"[TELEGRAM ERROR] Session report failed: {e}", flush=True)
            return False












# """
# emergency/emergency_alert.py  — v5 (cooldown bug fixed)
# =========================================================
# BUG FIX:
#   Pehle problem: cooldown 10 minutes tha lekin main loop har frame
#   pe check_and_alert() call karta tha. Pehli baar bhi cooldown mein
#   tha isliye alert kabhi fire nahi hua.

#   Fix: _last_sent = 0.0 se start — matlab pehla alert HAMESHA fire hoga.
#   Uske baad cooldown_minutes ka wait hoga.

# Gmail + Telegram alerts with IP location + Google Maps link.
# """

# import time
# import logging
# import threading
# import smtplib
# from email.mime.text import MIMEText
# from email.mime.multipart import MIMEMultipart
# from datetime import datetime

# logger = logging.getLogger(__name__)


# def get_ip_location() -> dict:
#     """ip-api.com se current location fetch karo. Free, no key needed."""
#     try:
#         import requests
#         resp = requests.get(
#             "http://ip-api.com/json/",
#             timeout=5,
#             params={"fields": "city,regionName,country,lat,lon,isp,query"},
#         )
#         if resp.status_code == 200:
#             d    = resp.json()
#             lat  = d.get("lat", 0)
#             lon  = d.get("lon", 0)
#             return {
#                 "city":      d.get("city", "Unknown"),
#                 "region":    d.get("regionName", ""),
#                 "country":   d.get("country", ""),
#                 "lat":       lat,
#                 "lon":       lon,
#                 "maps_link": f"https://www.google.com/maps?q={lat},{lon}",
#                 "ip":        d.get("query", ""),
#                 "display":   f"{d.get('city','')}, {d.get('regionName','')}, {d.get('country','')}",
#             }
#     except Exception as e:
#         logger.warning(f"[Location] {e}")
#     return {
#         "city": "Unknown", "region": "", "country": "",
#         "lat": 0, "lon": 0,
#         "maps_link": "Location unavailable",
#         "display": "Location unavailable",
#     }


# class EmergencyAlertSystem:
#     """
#     Fatigue score critical hone pe Email + Telegram alert.
#     BUG FIX: _last_sent starts at 0 so first alert always fires.
#     """

#     def __init__(self, cfg: dict):
#         self.enabled   = cfg.get("enabled", False)
#         self.threshold = cfg.get("critical_fatigue_threshold", 75)
#         self.cooldown  = cfg.get("cooldown_minutes", 10) * 60

#         # BUG FIX: was some positive value before — now 0.0 so first alert fires
#         self._last_sent = 0.0

#         self.gmail_cfg        = cfg.get("gmail", {})
#         self.gmail_enabled    = self.gmail_cfg.get("enabled", False)
#         self.telegram_cfg     = cfg.get("telegram", {})
#         self.telegram_enabled = self.telegram_cfg.get("enabled", False)

#         # Cache location so we don't fetch on every call
#         self._cached_location: dict = {}
#         self._location_fetched: bool = False

#         if self.enabled:
#             self._verify_setup()
#             # Fetch location on startup
#             threading.Thread(
#                 target=self._prefetch_location,
#                 daemon=True,
#             ).start()

#     # ------------------------------------------------------------------
#     def _prefetch_location(self):
#         """Startup pe location fetch karo taaki alert delay na ho."""
#         logger.info("[Emergency] Pre-fetching location...")
#         self._cached_location  = get_ip_location()
#         self._location_fetched = True
#         logger.info(f"[Emergency] Location ready: {self._cached_location.get('display')}")

#     def _verify_setup(self):
#         if self.gmail_enabled:
#             missing = [k for k in ["sender_email","app_password","receiver_email"]
#                        if not self.gmail_cfg.get(k)]
#             if missing:
#                 logger.warning(f"[Email] Missing config: {missing}")
#                 self.gmail_enabled = False
#             else:
#                 logger.info("[Email] Gmail ready ✅")

#         if self.telegram_enabled:
#             missing = [k for k in ["bot_token","chat_id"]
#                        if not self.telegram_cfg.get(k)]
#             if missing:
#                 logger.warning(f"[Telegram] Missing config: {missing}")
#                 self.telegram_enabled = False
#             else:
#                 logger.info("[Telegram] Telegram ready ✅")

#     # ------------------------------------------------------------------
#     def check_and_alert(self, fatigue_score: float):
#         """
#         Main loop se call karo.
#         FIXED: _last_sent=0 ensures first alert always fires.
#         """
#         if not self.enabled:
#             return
#         if fatigue_score < self.threshold:
#             return

#         now = time.time()
#         if (now - self._last_sent) < self.cooldown:
#             remaining = int(self.cooldown - (now - self._last_sent))
#             logger.debug(f"[Emergency] Cooldown: {remaining}s remaining")
#             return

#         self._last_sent = now
#         logger.warning(f"[Emergency] FIRING alert! Score={fatigue_score:.1f}")
#         print(f"\n[EMERGENCY] Alert firing! Fatigue={fatigue_score:.1f}/100")

#         threading.Thread(
#             target=self._send_all,
#             args=(fatigue_score,),
#             daemon=True,
#         ).start()

#     # ------------------------------------------------------------------
#     def _send_all(self, fatigue_score: float):
#         # Use cached location if available, else fetch now
#         if self._location_fetched and self._cached_location:
#             loc = self._cached_location
#         else:
#             loc = get_ip_location()
#             self._cached_location = loc

#         now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
#         print(f"[EMERGENCY] Location: {loc['display']}")

#         if self.gmail_enabled:
#             self._send_email(fatigue_score, loc, now_str)
#         if self.telegram_enabled:
#             self._send_telegram(fatigue_score, loc, now_str)

#     # ── Gmail ──────────────────────────────────────────────────────────
#     def _send_email(self, fatigue_score: float, loc: dict, now_str: str):
#         try:
#             g       = self.gmail_cfg
#             subject = f"🚨 DRIVER SAFETY ALERT — Fatigue {fatigue_score:.0f}/100"
#             body    = (
#                 f"DRIVER SAFETY ALERT\n{'='*45}\n"
#                 f"Time          : {now_str}\n"
#                 f"Fatigue Score : {fatigue_score:.0f}/100  ⚠️ CRITICAL\n"
#                 f"{'='*45}\n\n"
#                 f"📍 APPROXIMATE LOCATION:\n"
#                 f"   {loc['display']}\n"
#                 f"   Coords: {loc['lat']}, {loc['lon']}\n\n"
#                 f"🗺️ GOOGLE MAPS: {loc['maps_link']}\n\n"
#                 f"{'='*45}\n"
#                 f"Driver ka fatigue score critical hai.\n"
#                 f"Kripya turant contact karein!\n\n"
#                 f"NOTE: Location IP-based — ~1-5km accurate\n"
#                 f"— Driver Safety System"
#             )
#             msg = MIMEMultipart()
#             msg["From"]    = g["sender_email"]
#             msg["To"]      = g["receiver_email"]
#             msg["Subject"] = subject
#             msg.attach(MIMEText(body, "plain"))

#             with smtplib.SMTP_SSL("smtp.gmail.com", 465) as srv:
#                 srv.login(g["sender_email"], g["app_password"])
#                 srv.sendmail(g["sender_email"], g["receiver_email"], msg.as_string())

#             logger.info(f"[Email] Sent to {g['receiver_email']} ✅")
#             print(f"[EMERGENCY] Email sent ✅")

#         except smtplib.SMTPAuthenticationError:
#             print("[EMERGENCY EMAIL ERROR] Wrong App Password — check config.yaml")
#         except Exception as e:
#             logger.error(f"[Email] {e}")
#             print(f"[EMERGENCY EMAIL ERROR] {e}")

#     # ── Telegram ───────────────────────────────────────────────────────
#     def _send_telegram(self, fatigue_score: float, loc: dict, now_str: str):
#         try:
#             import requests
#             t       = self.telegram_cfg
#             message = (
#                 f"🚨 *DRIVER SAFETY ALERT* 🚨\n\n"
#                 f"⏰ *Time:* {now_str}\n"
#                 f"😴 *Fatigue:* `{fatigue_score:.0f}/100` CRITICAL\n\n"
#                 f"📍 *Location:*\n"
#                 f"🏙️ {loc['display']}\n"
#                 f"🌐 `{loc['lat']}, {loc['lon']}`\n\n"
#                 f"🗺️ [Open in Google Maps]({loc['maps_link']})\n\n"
#                 f"⚠️ Driver se turant contact karein!\n"
#                 f"_Location IP-based, ~1-5km accurate_"
#             )
#             url  = f"https://api.telegram.org/bot{t['bot_token']}/sendMessage"
#             resp = requests.post(url, data={
#                 "chat_id":    str(t["chat_id"]),
#                 "text":       message,
#                 "parse_mode": "Markdown",
#             }, timeout=10)

#             if resp.status_code == 200:
#                 print("[EMERGENCY] Telegram sent ✅")
#             else:
#                 print(f"[EMERGENCY TELEGRAM ERROR] {resp.text}")

#         except Exception as e:
#             logger.error(f"[Telegram] {e}")
#             print(f"[EMERGENCY TELEGRAM ERROR] {e}")