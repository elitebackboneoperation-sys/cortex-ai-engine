"""Helper baca-saja untuk data asli Mini PC pada dashboard CCTV."""

import ctypes
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

try:
    from core import oyyo_camera_health as _camera_health_mod
except Exception:  # pragma: no cover
    _camera_health_mod = None

GO2RTC_BASE = "http://127.0.0.1:1984"
_HEALTH_CACHE = {"at": 0.0, "value": None}
_ONLINE_CACHE = {"at": 0.0, "value": {}}
_MONITOR = {"instance": None}


def _task_status(name):
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", name],
                           capture_output=True, text=True, timeout=3)
        out = (r.stdout or "") + (r.stderr or "")
        if "Running" in out:
            return "Running"
        if "Ready" in out:
            return "Ready"
        if r.returncode == 0:
            return "Registered"
    except Exception:  # noqa: BLE001
        pass
    return "Unknown"


def _port_open(host, port, timeout=0.5):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _go2rtc_stream_ok(cam_id):
    if _camera_health_mod is None:
        return False
    try:
        return bool(_camera_health_mod.default_stream_checker(str(cam_id)))
    except Exception:  # noqa: BLE001
        return False


def camera_online_status(cam_ids):
    now = time.time()
    if now - _ONLINE_CACHE["at"] < 15 and _ONLINE_CACHE["value"]:
        return _ONLINE_CACHE["value"]
    out = {}
    for cam_id in cam_ids:
        out[str(cam_id)] = _go2rtc_stream_ok(cam_id)
    _ONLINE_CACHE["at"] = now
    _ONLINE_CACHE["value"] = out
    return out


def _camera_health_monitor(cam_ids):
    if _MONITOR["instance"] is not None:
        return _MONITOR["instance"]
    if _camera_health_mod is None:
        return None
    try:
        _MONITOR["instance"] = _camera_health_mod.CameraHealthMonitor(
            cameras=[str(x) for x in cam_ids],
            stream_checker=_camera_health_mod.default_stream_checker,
            stream_reloader=lambda camera: {"ok": False, "reason": "READ_ONLY"},
            sleep_fn=lambda _x: None,
        )
    except Exception:  # noqa: BLE001
        _MONITOR["instance"] = None
    return _MONITOR["instance"]


def camera_health_summary(cam_ids):
    monitor = _camera_health_monitor(cam_ids)
    if monitor is None:
        return {}
    now = time.time()
    if _HEALTH_CACHE["value"] is not None and now - _HEALTH_CACHE["at"] < 30:
        return _HEALTH_CACHE["value"]
    try:
        summary = monitor.check_once()
    except Exception:  # noqa: BLE001
        summary = {"cameras": {}}
    out = {}
    for cam_id, status in (summary.get("cameras") or {}).items():
        state = monitor._ensure_state(str(cam_id))
        out[str(cam_id)] = {
            "healthy": bool(status.get("healthy")),
            "rtsp_ok": bool(status.get("rtsp_ok")),
            "recording_ok": bool(status.get("recording_ok")),
            "reason": str(status.get("reason") or ""),
            "retry_attempts": int(state.get("retry_attempts") or 0),
            "retry_results": list(state.get("retry_results") or []),
            "recovery_attempted": bool(state.get("recovery_attempted")),
            "last_healthy": (state.get("last_healthy").isoformat()
                             if hasattr(state.get("last_healthy"), "isoformat")
                             else state.get("last_healthy")),
            "failing_since": (state.get("failing_since").isoformat()
                              if hasattr(state.get("failing_since"), "isoformat")
                              else state.get("failing_since")),
            "last_restart_at": (state.get("last_restart_at").isoformat()
                                if hasattr(state.get("last_restart_at"), "isoformat")
                                else state.get("last_restart_at")),
        }
    _HEALTH_CACHE["at"] = now
    _HEALTH_CACHE["value"] = out
    return out


def _cpu_percent():
    if os.name != "nt":
        return 0.0
    try:
        class _FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

        def _ft_to_int(ft):
            return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(
                ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return 0.0
        cur = (_ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user))
        prev = getattr(_cpu_percent, "_prev", None)
        _cpu_percent._prev = cur
        if prev is None:
            return 0.0
        d_idle = cur[0] - prev[0]
        d_total = (cur[1] - prev[1]) + (cur[2] - prev[2])
        if d_total <= 0:
            return 0.0
        return round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 1)
    except Exception:  # noqa: BLE001
        return 0.0


def _ram_info():
    if os.name != "nt":
        return {"percent": 0.0, "total_gb": 0.0, "used_gb": 0.0}
    try:
        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return {"percent": 0.0, "total_gb": 0.0, "used_gb": 0.0}
        total = stat.ullTotalPhys / (1024 ** 3)
        avail = stat.ullAvailPhys / (1024 ** 3)
        return {"percent": round(stat.dwMemoryLoad, 1), "total_gb": round(total, 1),
                "used_gb": round(total - avail, 1)}
    except Exception:  # noqa: BLE001
        return {"percent": 0.0, "total_gb": 0.0, "used_gb": 0.0}


def _uptime_seconds():
    if os.name != "nt":
        return 0
    try:
        return int(ctypes.windll.kernel32.GetTickCount64() / 1000)
    except Exception:  # noqa: BLE001
        return 0


def system_metrics(recordings_root, root):
    base = recordings_root if (recordings_root is not None and recordings_root.exists()) else root
    try:
        usage = __import__("shutil").disk_usage(base)
        disk_free_gb = round(usage.free / (1024 ** 3), 1)
        disk_total_gb = round(usage.total / (1024 ** 3), 1)
        disk_used_gb = round((usage.total - usage.free) / (1024 ** 3), 1)
        disk_pct = round((usage.total - usage.free) / usage.total * 100, 1) if usage.total else 0.0
    except Exception:  # noqa: BLE001
        disk_free_gb = disk_total_gb = disk_used_gb = 0.0
        disk_pct = 0.0
    return {
        "cpu_percent": _cpu_percent(),
        "ram": _ram_info(),
        "disk": {"free_gb": disk_free_gb, "total_gb": disk_total_gb,
                 "used_gb": disk_used_gb, "used_percent": disk_pct},
        "uptime_seconds": _uptime_seconds(),
    }


def service_status():
    return {
        "oyyo_telegram": _task_status("CortexCam-OyyoTelegram"),
        "command_hub": _task_status("CortexCam-CommandHub"),
        "archive_recorder": _task_status("CortexCam-ArchiveRecorder"),
        "go2rtc": "Online" if _port_open("127.0.0.1", 1984) else "Offline",
        "ingest_receiver": "Online" if _port_open("127.0.0.1", 8787) else "Offline",
    }
