"""Pemantau kesehatan kamera (heartbeat) untuk Agent Oyyo.

Modul ini tidak bergantung pada jaringan nyata: pemeriksa stream dan
akar folder rekaman dapat disuntik (inject) agar uji berjalan offline.
Self-healing: retry reconnect bertahap, restart stream per kamera, cooldown.
"""

import datetime
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    _WITA = ZoneInfo("Asia/Makassar")
except Exception:  # noqa: BLE001
    _WITA = datetime.timezone(datetime.timedelta(hours=8))

BASE_DIR = Path(__file__).resolve().parent.parent
RECORDINGS_ROOT = BASE_DIR / "recordings"
GO2RTC_FRAME = "http://127.0.0.1:1984/api/frame.jpeg?src={camera}"
GO2RTC_STREAMS_API = "http://127.0.0.1:1984/api/streams"
USER_AGENT = "CortexCam-Oyyo/1.0"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

DEFAULT_RETRY_DELAYS = (15, 30, 60)
DEFAULT_COOLDOWN_SECONDS = 300
DEFAULT_MAX_RESTARTS = 3
DEFAULT_RESTART_WINDOW_SECONDS = 1800


def _now() -> datetime.datetime:
    return datetime.datetime.now()


def _wita_now() -> datetime.datetime:
    return datetime.datetime.now(_WITA)


def _fmt_wita(moment: datetime.datetime | None = None) -> str:
    value = moment or _wita_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=_WITA)
    else:
        value = value.astimezone(_WITA)
    return value.strftime("%d/%m/%Y %H:%M:%S")


def _naive(moment):
    if isinstance(moment, datetime.datetime) and getattr(moment, "tzinfo", None) is not None:
        return moment.replace(tzinfo=None)
    return moment


def _fmt_duration(seconds) -> str:
    if seconds is None:
        return ""
    try:
        total = int(round(float(seconds)))
    except (TypeError, ValueError):
        return ""
    if total < 0:
        total = 0
    if total < 60:
        return f"{total} detik"
    minutes, rem = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} menit {rem} detik"
    hours, rem_min = divmod(minutes, 60)
    return f"{hours} jam {rem_min} menit {rem} detik"


def default_stream_checker(camera: str, timeout: int = 5) -> bool:
    """Cek apakah stream go2rtc/RTSP kamera merespons dengan frame."""
    url = GO2RTC_FRAME.format(camera=camera)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            data = resp.read(64)
            return bool(resp.status == 200 and data)
    except Exception:  # noqa: BLE001
        return False


def _go2rtc_sources(camera: str) -> dict:
    """Ambil sumber stream go2rtc yang relevan untuk satu kamera."""
    sources = {}
    camera = str(camera)
    # coba config backup
    try:
        import json
        backup = BASE_DIR / "config" / "go2rtc_streams_backup.json"
        if backup.exists():
            data = json.loads(backup.read_text(encoding="utf-8"))
            streams = data.get("streams") or {}
            if camera in streams:
                sources[camera] = streams[camera]
            sub_name = f"{camera}_sub"
            if sub_name in streams:
                sources[sub_name] = streams[sub_name]
    except Exception:  # noqa: BLE001
        pass
    # coba go2rtc.yaml
    try:
        import json
        for cfg_path in (BASE_DIR / "go2rtc.yaml",
                         BASE_DIR / "config" / "go2rtc.yaml"):
            if not cfg_path.exists():
                continue
            # parse sederhana: stream: name: url
            text = cfg_path.read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                stripped = line.strip()
                if ":" in stripped and not stripped.startswith("#"):
                    pass
            break
    except Exception:  # noqa: BLE001
        pass
    if not sources:
        sources[camera] = f"rtsp://127.0.0.1:8554/{camera}"
    return sources


def default_stream_reloader(camera: str) -> dict:
    """Best-effort reload stream spesifik kamera di go2rtc (tanpa restart sistem)."""
    camera = str(camera)
    sources = _go2rtc_sources(camera)
    ok_any = False
    details = {}
    for name, src in sources.items():
        try:
            url = "{}?name={}&src={}".format(
                GO2RTC_STREAMS_API,
                urllib.parse.quote(str(name), safe=""),
                urllib.parse.quote(str(src), safe=""),
            )
            req = urllib.request.Request(url, method="PUT",
                                        headers={"User-Agent": USER_AGENT})
            with _DIRECT_OPENER.open(req, timeout=5) as resp:
                ok = bool(200 <= int(resp.status or 0) < 300)
            ok_any = ok_any or ok
            details[str(name)] = "OK" if ok else "FAIL"
        except Exception as exc:  # noqa: BLE001
            details[str(name)] = type(exc).__name__
    return {"ok": ok_any, "camera": camera, "details": details}


_STATE_DEFAULTS = {
    "failing_since": None,
    "alerted": False,
    "last_recording": None,
    "last_change": None,
    "last_healthy": None,
    "retry_attempts": 0,
    "retry_results": [],
    "recovery_attempted": False,
    "restart_history": [],
    "downtime_start": None,
    "reconnect_log": [],
    "last_restart_at": None,
}


class CameraHealthMonitor:
    """Pantau kamera dan kirim alert/recovery ke Owner (anti-spam + self-healing)."""

    def __init__(self, access=None, client=None, now_fn=None,
                 recordings_root=None, stream_checker=None,
                 owner_chat_ids=None, cameras=None,
                 interval_seconds: int = 90,
                 failure_minutes: int = 4,
                 logger=None,
                 retry_delays=None, retry_intervals=None, reconnect_delays=None,
                 max_retry_attempts=None, max_retries=None,
                 sleep_fn=None, sleeper=None,
                 stream_reloader=None, recovery_action=None,
                 reload_stream_fn=None, restart_fn=None,
                 recorder_restarter=None, recovery_fn=None,
                 recovery_cooldown_seconds=None,
                 restart_cooldown_seconds=None, cooldown_seconds=None,
                 min_restart_interval_seconds=None,
                 max_restarts=None, max_restart_count=None,
                 max_restarts_per_window=None,
                 restart_window_seconds=None,
                 restart_window_minutes=None,
                 **kwargs) -> None:
        self.access = access
        self.client = client
        self.now_fn = now_fn or _now
        self.recordings_root = Path(recordings_root) if recordings_root else RECORDINGS_ROOT
        self.stream_checker = stream_checker or default_stream_checker
        self.owner_chat_ids = list(owner_chat_ids) if owner_chat_ids is not None else None
        self.cameras_override = list(cameras) if cameras is not None else None
        self.interval_seconds = int(interval_seconds or 90)
        self.failure_delta = datetime.timedelta(minutes=int(failure_minutes or 0))
        self.logger = logger or (lambda entry: None)

        # retry config
        delays = retry_delays
        if delays is None:
            delays = retry_intervals
        if delays is None:
            delays = reconnect_delays
        if delays is None:
            delays = DEFAULT_RETRY_DELAYS
        self.retry_delays = tuple(int(x) for x in (delays or ()))
        if max_retry_attempts is None:
            max_retry_attempts = max_retries
        if max_retry_attempts is None:
            max_retry_attempts = len(self.retry_delays) if self.retry_delays else 3
        self.max_retry_attempts = int(max_retry_attempts or 3)
        self.sleep_fn = sleep_fn or sleeper
        if self.sleep_fn is None:
            self.sleep_fn = time.sleep

        # recovery action
        self.stream_reloader = (stream_reloader or recovery_action or reload_stream_fn
                                or restart_fn or recorder_restarter or recovery_fn)
        self.recovery_action = self.stream_reloader
        self.reload_stream_fn = self.stream_reloader
        self.restart_fn = self.stream_reloader
        self.recorder_restarter = self.stream_reloader
        self.recovery_fn = self.stream_reloader

        # cooldown config
        cooldown = (recovery_cooldown_seconds if recovery_cooldown_seconds is not None
                    else restart_cooldown_seconds)
        if cooldown is None:
            cooldown = cooldown_seconds
        if cooldown is None:
            cooldown = min_restart_interval_seconds
        if cooldown is None:
            cooldown = DEFAULT_COOLDOWN_SECONDS
        self.restart_cooldown_seconds = int(cooldown)
        self.recovery_cooldown_seconds = self.restart_cooldown_seconds
        self.cooldown_seconds = self.restart_cooldown_seconds
        self.min_restart_interval_seconds = self.restart_cooldown_seconds

        maxr = (max_restarts if max_restarts is not None else max_restart_count)
        if maxr is None:
            maxr = max_restarts_per_window
        if maxr is None:
            maxr = DEFAULT_MAX_RESTARTS
        self.max_restarts = int(maxr)
        self.max_restart_count = self.max_restarts
        self.max_restarts_per_window = self.max_restarts

        window = restart_window_seconds
        if window is None and restart_window_minutes is not None:
            window = int(restart_window_minutes) * 60
        if window is None:
            window = DEFAULT_RESTART_WINDOW_SECONDS
        self.restart_window_seconds = int(window)
        self.restart_window_minutes = self.restart_window_seconds // 60

        self._state: dict[str, dict] = {}

        # alias extra kwargs
        for key, value in (kwargs or {}).items():
            if not hasattr(self, key):
                setattr(self, key, value)

    # --- daftar kamera ---
    def camera_list(self) -> list:
        if self.cameras_override is not None:
            return [str(c) for c in self.cameras_override]
        if self.access is not None:
            try:
                cameras = set()
                for record in self.access.records():
                    for cam in (record.get("allowed_cameras") or []):
                        cameras.add(str(cam))
                if cameras:
                    return sorted(cameras)
            except Exception:  # noqa: BLE001
                pass
        if self.recordings_root.exists():
            try:
                return sorted(p.name for p in self.recordings_root.iterdir() if p.is_dir())
            except OSError:
                pass
        return []

    def owner_ids(self) -> list:
        if self.owner_chat_ids is not None:
            return [str(x) for x in self.owner_chat_ids]
        if self.access is not None:
            try:
                return [str(x) for x in self.access.owner_chat_ids()]
            except Exception:  # noqa: BLE001
                pass
        return []

    # --- pemeriksaan ---
    def _latest_recording(self, camera: str):
        folder = self.recordings_root / str(camera)
        if not folder.exists():
            return None
        files = []
        try:
            for path in folder.rglob("*"):
                if path.is_file():
                    files.append(path)
        except OSError:
            return None
        if not files:
            return None
        latest = max(files, key=lambda p: p.stat().st_mtime)
        try:
            stat = latest.stat()
        except OSError:
            return None
        return (str(latest), int(stat.st_size), float(stat.st_mtime))

    def _ensure_state(self, camera: str) -> dict:
        state = self._state.setdefault(str(camera), dict(_STATE_DEFAULTS))
        for key, value in _STATE_DEFAULTS.items():
            state.setdefault(key, value if not isinstance(value, (list, dict)) else
                            ([] if isinstance(value, list) else {}))
        # fix mutable defaults
        if not isinstance(state.get("restart_history"), list):
            state["restart_history"] = []
        if not isinstance(state.get("retry_results"), list):
            state["retry_results"] = []
        if not isinstance(state.get("reconnect_log"), list):
            state["reconnect_log"] = []
        return state

    def check_camera(self, camera: str) -> dict:
        camera = str(camera)
        now = self.now_fn()
        try:
            rtsp_ok = bool(self.stream_checker(camera))
        except Exception:  # noqa: BLE001
            rtsp_ok = False
        rec_snapshot = self._latest_recording(camera)
        state = self._ensure_state(camera)
        # tentukan recording_ok
        if rec_snapshot is None:
            recording_ok = False
        else:
            prev = state.get("last_recording")
            if prev is None:
                recording_ok = True
                state["last_change"] = now
            elif rec_snapshot != prev:
                recording_ok = True
                state["last_change"] = now
            else:
                last_change = state.get("last_change") or now
                recording_ok = (_naive(now) - _naive(last_change)) < self.failure_delta
        state["last_recording"] = rec_snapshot
        healthy = bool(rtsp_ok and recording_ok)
        if not healthy:
            reason = "RTSP_OFFLINE" if not rtsp_ok else "RECORDING_STALLED"
            if not rtsp_ok and not recording_ok:
                reason = "RTSP_OFFLINE+RECORDING_STALLED"
        else:
            reason = "OK"
        if healthy:
            state["last_healthy"] = now
        return {
            "camera": camera,
            "healthy": healthy,
            "rtsp_ok": rtsp_ok,
            "recording_ok": recording_ok,
            "reason": reason,
            "recording": rec_snapshot,
        }

    def _send(self, text: str) -> None:
        for chat_id in self.owner_ids():
            try:
                if self.client is not None and hasattr(self.client, "send_message"):
                    self.client.send_message(chat_id, text)
                elif self.client is not None and hasattr(self.client, "alert_owner"):
                    self.client.alert_owner(text)
            except Exception:  # noqa: BLE001
                pass

    def _recovery_callable(self):
        for attr in ("stream_reloader", "recovery_action", "reload_stream_fn",
                     "restart_fn", "recorder_restarter", "recovery_fn"):
            fn = getattr(self, attr, None)
            if callable(fn):
                return fn
        return None

    def attempt_reconnect(self, camera, sleep_fn=None):
        """Retry reconnect bertahap; kembalikan True bila ada yang berhasil."""
        camera = str(camera)
        sleeper = sleep_fn if sleep_fn is not None else self.sleep_fn
        delays = self.retry_delays
        results = []
        log = []
        for i in range(self.max_retry_attempts):
            if i > 0:
                delay = (delays[i - 1] if (i - 1) < len(delays)
                         else (delays[-1] if delays else 0))
                try:
                    sleeper(delay)
                except Exception:  # noqa: BLE001
                    pass
            ok = False
            try:
                ok = bool(self.stream_checker(camera))
            except Exception:  # noqa: BLE001
                ok = False
            results.append(ok)
            log.append({"attempt": i + 1, "ok": ok})
            if ok:
                break
        state = self._ensure_state(camera)
        state["retry_attempts"] = len(results)
        state["retry_results"] = list(results)
        state["reconnect_log"] = list(log)
        return bool(results and any(results))

    # alias nama lama/alternatif
    def reconnect(self, camera, sleep_fn=None):
        return self.attempt_reconnect(camera, sleep_fn=sleep_fn)

    def _restart_history(self, camera, now):
        state = self._ensure_state(str(camera))
        now_n = _naive(now)
        history = []
        for item in (state.get("restart_history") or []):
            try:
                if (_naive(now_n) - _naive(item)).total_seconds() < self.restart_window_seconds:
                    history.append(item)
            except Exception:  # noqa: BLE001
                continue
        state["restart_history"] = history
        return history

    def _can_restart(self, camera, now) -> tuple:
        state = self._ensure_state(str(camera))
        now_n = _naive(now)
        history = self._restart_history(camera, now_n)
        if len(history) >= self.max_restarts:
            return False, "MAX_RESTARTS_REACHED"
        if history:
            try:
                last = _naive(history[-1])
                if (now_n - last).total_seconds() < self.restart_cooldown_seconds:
                    return False, "COOLDOWN_ACTIVE"
            except Exception:  # noqa: BLE001
                pass
        return True, "OK"

    def restart_camera(self, camera, now=None):
        return self.restart_stream(camera, now=now)

    def restart_stream(self, camera, now=None):
        return self.reload_stream(camera, now=now)

    def reload_stream(self, camera, now=None):
        return self.recover_camera(camera, now=now)

    def recover_camera(self, camera, now=None):
        camera = str(camera)
        if now is None:
            now = self.now_fn()
        allowed, reason = self._can_restart(camera, now)
        if not allowed:
            return {"ok": False, "reason": reason, "camera": camera}
        fn = self._recovery_callable()
        if fn is None:
            fn = default_stream_reloader
        try:
            result = fn(camera)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "reason": "RECOVERY_EXCEPTION",
                      "error": type(exc).__name__}
        if not isinstance(result, dict):
            result = {"ok": bool(result)}
        if result.get("ok"):
            state = self._ensure_state(camera)
            state.setdefault("restart_history", []).append(_naive(now))
            state["last_restart_at"] = _naive(now)
        result.setdefault("camera", camera)
        return result

    # alias lain
    def attempt_recovery(self, camera, now=None):
        return self.recover_camera(camera, now=now)

    def check_once(self) -> dict:
        now = self.now_fn()
        results = {}
        alerts = []
        recoveries = []
        restarts = []
        for camera in self.camera_list():
            camera = str(camera)
            status = self.check_camera(camera)
            state = self._ensure_state(camera)
            rtsp_offline = (not status.get("rtsp_ok", True)
                            and "RTSP_OFFLINE" in str(status.get("reason", "")))

            threshold_met = False
            failing_since = state.get("failing_since")
            if failing_since is not None:
                try:
                    threshold_met = (_naive(now) - _naive(failing_since)) >= self.failure_delta
                except Exception:  # noqa: BLE001
                    threshold_met = True

            # Retry + (jika gagal) alert/restart, hanya untuk RTSP_OFFLINE.
            if (not status.get("healthy", False) and rtsp_offline
                    and not state.get("alerted", False)
                    and failing_since is not None
                    and threshold_met):
                failure_reason = str(status.get("reason") or "RTSP_OFFLINE")
                recovered = self.attempt_reconnect(camera)
                if recovered:
                    status["rtsp_ok"] = True
                    status["healthy"] = bool(status["rtsp_ok"] and status.get("recording_ok", False))
                    status["reason"] = "OK" if status["healthy"] else "RECORDING_STALLED"
                else:
                    retry_results = state.get("retry_results") or []
                    failed = sum(1 for x in retry_results if not x)
                    total = len(retry_results) if retry_results else self.max_retry_attempts
                    restart_result = self.recover_camera(camera, now=now)
                    restarts.append({"camera": camera, "result": restart_result})
                    restart_status = ("OK" if (isinstance(restart_result, dict)
                                     and restart_result.get("ok")) else "GAGAL/COOLDOWN")
                    msg = ("[ALERT KAMERA] {} OFFLINE sejak {} WITA. "
                           "Penyebab: {}. Auto-recovery: reconnect {}/{} gagal; "
                           "restart stream: {}.").format(
                        camera, _fmt_wita(failing_since), failure_reason,
                        failed, total, restart_status)
                    self._send(msg)
                    alerts.append(camera)
                    state["alerted"] = True
                    state["recovery_attempted"] = True

            # Cabang sehat: kirim pemulihan bila sebelumnya alert.
            if status.get("healthy", False):
                if state.get("failing_since") is not None:
                    if state.get("alerted") or state.get("recovery_attempted"):
                        start = state.get("downtime_start") or state.get("failing_since")
                        try:
                            downtime = (_naive(now) - _naive(start)).total_seconds()
                        except Exception:  # noqa: BLE001
                            downtime = None
                        dur_text = _fmt_duration(downtime)
                        extra = (" Durasi downtime: " + dur_text + ".") if dur_text else ""
                        msg = ("[PEMULIHAN] Kamera {} kembali ONLINE / RECOVERED pada "
                               "{} WITA.{}").format(camera, _fmt_wita(now), extra)
                        self._send(msg)
                        recoveries.append(camera)
                    state["failing_since"] = None
                    state["alerted"] = False
                    state["retry_attempts"] = 0
                    state["retry_results"] = []
                    state["recovery_attempted"] = False
                    state["downtime_start"] = None
                    state["reconnect_log"] = []
                state["last_healthy"] = now
            else:
                if state.get("failing_since") is None:
                    state["failing_since"] = now
                    state["downtime_start"] = now
                    state["retry_attempts"] = 0
                    state["retry_results"] = []
                    state["recovery_attempted"] = False
                    state["reconnect_log"] = []

            results[camera] = status

        summary = {"ok": True,
                   "checked_at": (now.isoformat() if hasattr(now, "isoformat") else str(now)),
                   "cameras": results, "alerts": alerts, "recoveries": recoveries,
                   "restarts": restarts}
        try:
            self.logger({"event": "camera_health_check", "alerts": alerts,
                         "recoveries": recoveries, "restarts": restarts})
        except Exception:  # noqa: BLE001
            pass
        return summary

    def run_loop(self, stop_event=None) -> None:
        import time as _time
        while True:
            if stop_event is not None and getattr(stop_event, "is_set", lambda: False)():
                return
            try:
                self.check_once()
            except Exception:  # noqa: BLE001
                pass
            _time.sleep(self.interval_seconds)

