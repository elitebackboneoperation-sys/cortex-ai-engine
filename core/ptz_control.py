"""Kontrol PTZ 360 derajat & mode Pause/Sleep untuk kamera CortexCam.

Mendukung protokol ONVIF SOAP dan HTTP CGI (dengan bypass proxy lokal),
serta fallback status yang aman (supported: false / unconfigured) bila
kamera belum mendukung PTZ atau kredensial belum diisi di .env.
"""
import base64
import datetime
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PTZ_CONFIG_PATH = BASE_DIR / "config" / "cameras_ptz.json"
PTZ_STATE_PATH = BASE_DIR / "logs" / "ptz_state.json"
ENV_PATH = BASE_DIR / ".env"

_LOCK = threading.Lock()
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

DIRECTIONS = {
    "up": (0.0, 1.0),
    "down": (0.0, -1.0),
    "left": (-1.0, 0.0),
    "right": (1.0, 0.0),
    "up_left": (-0.7, 0.7),
    "up_right": (0.7, 0.7),
    "down_left": (-0.7, -0.7),
    "down_right": (0.7, -0.7),
    "home": (0.0, 0.0),
}

SPEED_MAP = {
    "slow": 0.25,
    "lambat": 0.25,
    "medium": 0.55,
    "sedang": 0.55,
    "fast": 0.9,
    "cepat": 0.9,
}


def _load_env_once() -> None:
    if not ENV_PATH.exists():
        return
    try:
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            if key and key not in os.environ:
                os.environ[key] = val.strip().strip('"').strip("'")
    except OSError:
        pass


_load_env_once()


def _load_ptz_config() -> dict:
    try:
        data = json.loads(PTZ_CONFIG_PATH.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_ptz_config(cfg: dict) -> None:
    PTZ_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    PTZ_CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_all_states() -> dict:
    try:
        data = json.loads(PTZ_STATE_PATH.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_all_states(states: dict) -> None:
    PTZ_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    PTZ_STATE_PATH.write_text(json.dumps(states, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _default_cam_state(cam_cfg: dict) -> dict:
    home = cam_cfg.get("home_position") or {}
    return {
        "pan": float(home.get("pan", 180)),
        "tilt": float(home.get("tilt", 10)),
        "zoom_level": 1.0,
        "sleeping": False,
        "ai_paused": False,
        "auto_patrol": False,
        "moving": False,
        "speed": str(cam_cfg.get("default_speed", "medium")),
        "last_action": "idle",
        "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }


def _cam_profile(cam_id: str) -> tuple[dict | None, dict]:
    cfg = _load_ptz_config()
    cams = cfg.get("cameras") if isinstance(cfg.get("cameras"), dict) else {}
    return cams.get(cam_id), cfg


def _go2rtc_candidates() -> list[Path]:
    candidates: list[Path] = []
    env_p = os.environ.get("GO2RTC_CONFIG_PATH", "").strip()
    if env_p:
        candidates.append(Path(env_p))
    candidates.extend([
        BASE_DIR / "go2rtc.yaml",
        BASE_DIR / "config" / "go2rtc.yaml",
        BASE_DIR.parent / "go2rtc" / "go2rtc.yaml",
        Path.home() / "go2rtc" / "go2rtc.yaml",
    ])
    return candidates


def _find_go2rtc_host(cam_id: str, stream_name: str = "") -> str:
    target_keys = {k for k in (stream_name, cam_id) if k}
    if not target_keys:
        return ""
    url_re = re.compile(r"(?:rtsp|rtsps|http|https|onvif|tcp)://[^\s'\"#]+", re.IGNORECASE)
    for cfg_path in _go2rtc_candidates():
        if not cfg_path.is_file():
            continue
        try:
            lines = cfg_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        in_streams = False
        active_key = ""
        for raw in lines:
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(raw) - len(raw.lstrip(" \t"))
            if indent == 0:
                in_streams = stripped.startswith("streams:")
                active_key = ""
                continue
            if not in_streams:
                continue
            m_key = re.match(r"^([A-Za-z0-9_.\-]+)\s*:\s*(.*)$", stripped)
            if m_key and not stripped.startswith("-"):
                active_key = m_key.group(1)
                rest = m_key.group(2)
                if active_key in target_keys:
                    for url in url_re.findall(rest):
                        host = urllib.parse.urlparse(url).hostname or ""
                        if host:
                            return host
            elif active_key in target_keys:
                for url in url_re.findall(stripped):
                    host = urllib.parse.urlparse(url).hostname or ""
                    if host:
                        return host
    return ""


def resolve_camera_host(cam_cfg: dict, cam_id: str = "") -> str:
    host = str(cam_cfg.get("host") or "").strip()
    if host:
        return host
    cid = str(cam_id or cam_cfg.get("id") or "").strip()
    stream_name = str(cam_cfg.get("go2rtc_stream") or cid).strip()
    return _find_go2rtc_host(cid, stream_name)


def _credentials(cam_cfg: dict) -> tuple[str, str, bool]:
    host = resolve_camera_host(cam_cfg)
    proto = str(cam_cfg.get("protocol") or "onvif").lower()
    if proto == "miio":
        token_env = str(cam_cfg.get("token_env") or "").strip()
        token = os.environ.get(token_env, "").strip() if token_env else ""
        configured = bool(host and token)
        return token, "", configured
    user_env = str(cam_cfg.get("user_env") or "").strip()
    pass_env = str(cam_cfg.get("pass_env") or "").strip()
    user = os.environ.get(user_env, "").strip() if user_env else ""
    pw = os.environ.get(pass_env, "").strip() if pass_env else ""
    configured = bool(host and user and pw)
    return user, pw, configured


def _wsse_header(user: str, password: str) -> str:
    nonce = secrets.token_bytes(16)
    created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = hashlib.sha1(nonce + created.encode("utf-8") + password.encode("utf-8")).digest()
    nonce_b64 = base64.b64encode(nonce).decode("ascii")
    digest_b64 = base64.b64encode(digest).decode("ascii")
    return (
        "<s:Header><Security s:mustUnderstand=\"1\" "
        "xmlns=\"http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd\">"
        "<UsernameToken>"
        f"<Username>{user}</Username>"
        f"<Password Type=\"http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest\">{digest_b64}</Password>"
        f"<Nonce EncodingType=\"http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary\">{nonce_b64}</Nonce>"
        f"<Created xmlns=\"http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd\">{created}</Created>"
        "</UsernameToken></Security></s:Header>"
    )


def _send_onvif(cam_cfg: dict, body_xml: str, user: str, password: str) -> tuple[bool, str]:
    host = resolve_camera_host(cam_cfg)
    port = int(cam_cfg.get("port") or 80)
    path = str(cam_cfg.get("onvif_path") or "/onvif/ptz_service")
    url = f"http://{host}:{port}{path}"
    envelope = (
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<s:Envelope xmlns:s=\"http://www.w3.org/2003/05/soap-envelope\" "
        "xmlns:tptz=\"http://www.onvif.org/ver20/ptz/wsdl\" "
        "xmlns:tt=\"http://www.onvif.org/ver10/schema\">"
        f"{_wsse_header(user, password)}"
        f"<s:Body>{body_xml}</s:Body></s:Envelope>"
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=envelope,
        headers={"Content-Type": "application/soap+xml; charset=utf-8"},
        method="POST",
    )
    try:
        with _DIRECT_OPENER.open(req, timeout=3.5) as r:
            return r.status < 400, f"HTTP {r.status}"
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def _send_http_cgi(cam_cfg: dict, query: str, user: str, password: str) -> tuple[bool, str]:
    host = resolve_camera_host(cam_cfg)
    port = int(cam_cfg.get("port") or 80)
    url = f"http://{host}:{port}/cgi-bin/ptz.cgi?{query}"
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {token}"})
    try:
        with _DIRECT_OPENER.open(req, timeout=3.5) as r:
            return r.status < 400, f"HTTP {r.status}"
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def _dispatch_hw(cam_cfg: dict, op: str, **kw) -> tuple[bool, bool, str]:
    """Return (configured, dispatched_ok, detail)."""
    user, pw, configured = _credentials(cam_cfg)
    if not configured:
        return False, False, "unconfigured"
    proto = str(cam_cfg.get("protocol") or "onvif").lower()
    token = str(cam_cfg.get("profile_token") or "Profile_1")
    if proto == "miio":
        host = resolve_camera_host(cam_cfg)
        miio_token = user
        ChuangmiCamera = None
        Direction = None
        try:
            import miio as _miio  # type: ignore
        except Exception:
            return True, False, "miio_module_missing"
        for _modpath in ("miio.integrations.chuangmi.camera.chuangmi_camera",
                        "miio.chuangmi_camera"):
            try:
                _m = __import__(_modpath, fromlist=["ChuangmiCamera", "Direction"])
                ChuangmiCamera = getattr(_m, "ChuangmiCamera", None)
                Direction = getattr(_m, "Direction", None)
                if ChuangmiCamera is not None:
                    break
            except Exception:
                continue
        if ChuangmiCamera is None:
            try:
                import miio as _miio2  # type: ignore
                ChuangmiCamera = getattr(_miio2, "ChuangmiCamera", None)
                Direction = getattr(_miio2, "Direction", None)
            except Exception:
                pass
        if ChuangmiCamera is None:
            return True, False, "miio_no_chuangmi_class"
        try:
            dev = ChuangmiCamera(host, miio_token)
        except Exception as exc:  # noqa: BLE001
            return True, False, "miio_connect:" + type(exc).__name__

        def _miio_rotate(op_code):
            try:
                if hasattr(dev, "send"):
                    dev.send("set_motor", {"operation": op_code})
                    return True
                if hasattr(dev, "rotate") and Direction is not None:
                    for member in Direction:
                        if member.value == op_code:
                            dev.rotate(member)
                            return True
                return False
            except Exception:
                return False

        def _miio_stop():
            try:
                if hasattr(dev, "send"):
                    dev.send("set_motor", {"operation": 0})
            except Exception:
                pass

        def _miio_move_for(op_code: int, duration_sec: float):
            if duration_sec <= 0.05:
                return
            _miio_rotate(op_code)
            time.sleep(duration_sec)
            _miio_stop()

        MIIO_OP = {"left": 1, "right": 2, "up": 3, "down": 4}
        try:
            if op == "move":
                vx = float(kw.get("vx", 0.0))
                vy = float(kw.get("vy", 0.0))
                horiz = "left" if vx < 0 else ("right" if vx > 0 else None)
                vert = "up" if vy > 0 else ("down" if vy < 0 else None)
                if horiz is None and vert is None:
                    return True, True, "miio_ok"
                if vert is not None:
                    _miio_rotate(MIIO_OP[vert])
                if horiz is not None:
                    _miio_rotate(MIIO_OP[horiz])
            elif op == "stop":
                _miio_stop()
            elif op == "home":
                ok = False
                try:
                    if hasattr(dev, "send"):
                        dev.send("set_motor", {"operation": 0})
                        ok = True
                except Exception:
                    ok = False
                if not ok:
                    return True, False, "miio_home_unsupported"
            elif op == "zoom":
                return True, False, "miio_zoom_unsupported"
            elif op == "save_preset":
                return True, True, "miio_preset_stored_local"
            elif op == "goto_preset":
                home = cam_cfg.get("home_position") or {}
                home_pan = float(home.get("pan", 180))
                home_tilt = float(home.get("tilt", 10))
                cur_pan = float(kw.get("cur_pan", home_pan))
                cur_tilt = float(kw.get("cur_tilt", home_tilt))
                target_pan = float(kw.get("target_pan", home_pan))
                target_tilt = float(kw.get("target_tilt", home_tilt))
                pan_rate = max(5.0, float(cam_cfg.get("miio_pan_deg_per_sec") or 36.0))
                tilt_rate = max(5.0, float(cam_cfg.get("miio_tilt_deg_per_sec") or 20.0))
                max_dur = max(1.0, float(cam_cfg.get("miio_max_step_sec") or 6.0))

                # Calibrate back to home point first when away from home
                d_home_pan = ((home_pan - cur_pan + 180.0) % 360.0) - 180.0
                d_home_tilt = home_tilt - cur_tilt
                if abs(d_home_pan) >= 2.0:
                    _miio_move_for(
                        MIIO_OP["right"] if d_home_pan > 0 else MIIO_OP["left"],
                        min(max_dur, abs(d_home_pan) / pan_rate),
                    )
                if abs(d_home_tilt) >= 2.0:
                    _miio_move_for(
                        MIIO_OP["up"] if d_home_tilt > 0 else MIIO_OP["down"],
                        min(max_dur, abs(d_home_tilt) / tilt_rate),
                    )
                if abs(d_home_pan) >= 2.0 or abs(d_home_tilt) >= 2.0:
                    time.sleep(0.15)

                # Move from home point to target preset based on calibrated duration
                d_pan = ((target_pan - home_pan + 180.0) % 360.0) - 180.0
                d_tilt = target_tilt - home_tilt
                if abs(d_pan) >= 2.0:
                    _miio_move_for(
                        MIIO_OP["right"] if d_pan > 0 else MIIO_OP["left"],
                        min(max_dur, abs(d_pan) / pan_rate),
                    )
                if abs(d_tilt) >= 2.0:
                    _miio_move_for(
                        MIIO_OP["up"] if d_tilt > 0 else MIIO_OP["down"],
                        min(max_dur, abs(d_tilt) / tilt_rate),
                    )
                _miio_stop()
                return True, True, f"miio_preset_calibrated:pan={d_pan:+.1f},tilt={d_tilt:+.1f}"
            else:
                return True, False, "unsupported_op"
            return True, True, "miio_ok"
        except Exception as exc:  # noqa: BLE001
            return True, False, "miio_error:" + type(exc).__name__


    if proto == "http_cgi":
        ok, info = _send_http_cgi(cam_cfg, "op=" + str(op) + "&" + str(kw.get("cgi_params", "")), user, pw)
        return True, ok, info
    if op == "move":
        vx, vy = kw.get("vx", 0.0), kw.get("vy", 0.0)
        body = (
            f"<tptz:ContinuousMove><tptz:ProfileToken>{token}</tptz:ProfileToken>"
            f"<tptz:Velocity><tt:PanTilt x=\"{vx:.2f}\" y=\"{vy:.2f}\"/></tptz:Velocity>"
            "</tptz:ContinuousMove>"
        )
    elif op == "stop":
        body = f"<tptz:Stop><tptz:ProfileToken>{token}</tptz:ProfileToken><tptz:PanTilt>true</tptz:PanTilt><tptz:Zoom>true</tptz:Zoom></tptz:Stop>"
    elif op == "home":
        body = f"<tptz:GotoHomePosition><tptz:ProfileToken>{token}</tptz:ProfileToken></tptz:GotoHomePosition>"
    elif op == "zoom":
        vz = kw.get("vz", 0.0)
        body = (
            f"<tptz:ContinuousMove><tptz:ProfileToken>{token}</tptz:ProfileToken>"
            f"<tptz:Velocity><tt:Zoom x=\"{vz:.2f}\"/></tptz:Velocity></tptz:ContinuousMove>"
        )
    elif op == "goto_preset":
        pid = kw.get("preset_id", "1")
        body = f"<tptz:GotoPreset><tptz:ProfileToken>{token}</tptz:ProfileToken><tptz:PresetToken>{pid}</tptz:PresetToken></tptz:GotoPreset>"
    elif op == "save_preset":
        pid = kw.get("preset_id", "1")
        lbl = kw.get("label", f"Preset {pid}")
        body = f"<tptz:SetPreset><tptz:ProfileToken>{token}</tptz:ProfileToken><tptz:PresetName>{lbl}</tptz:PresetName><tptz:PresetToken>{pid}</tptz:PresetToken></tptz:SetPreset>"
    else:
        return True, False, "unsupported_op"
    ok, info = _send_onvif(cam_cfg, body, user, pw)
    return True, ok, info


def _unsupported_message(hw_info: str) -> str:
    messages = {
        "miio_zoom_unsupported": "Optical zoom tidak didukung oleh kamera Xiaomi Mi 360° (MiIO).",
        "miio_home_unsupported": "Reset posisi home hardware tidak didukung oleh kamera MiIO.",
        "miio_preset_goto_unsupported": "Preset hardware tidak didukung oleh kamera MiIO.",
        "unsupported_op": "Perintah PTZ ini tidak didukung oleh protokol kamera.",
    }
    return messages.get(hw_info, "Fitur PTZ ini tidak didukung oleh perangkat kamera.")


def _with_hw_meta(resp: dict, hw_info: str) -> dict:
    resp["hardware_info"] = hw_info
    if "unsupported" in str(hw_info or "").lower():
        resp["unsupported"] = True
        resp["info_message"] = _unsupported_message(str(hw_info))
    return resp


def _parse_speed(speed) -> tuple[str, float]:
    if isinstance(speed, (int, float)):
        val = max(0.1, min(1.0, float(speed)))
        lbl = "slow" if val < 0.4 else ("fast" if val > 0.75 else "medium")
        return lbl, val
    key = str(speed or "medium").strip().lower()
    return key, SPEED_MAP.get(key, 0.55)


def is_sleeping(cam_id: str) -> bool:
    with _LOCK:
        st = _load_all_states().get(cam_id) or {}
        return bool(st.get("sleeping", False))


def get_status(cam_id: str) -> dict:
    cam_cfg, _ = _cam_profile(cam_id)
    if not cam_cfg:
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "unknown_camera"}
    if not cam_cfg.get("enabled", True):
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "ptz_disabled"}
    _, _, configured = _credentials(cam_cfg)
    with _LOCK:
        states = _load_all_states()
        st = states.get(cam_id) or _default_cam_state(cam_cfg)
    return {
        "ok": True,
        "cam_id": cam_id,
        "name": cam_cfg.get("name", cam_id),
        "supported": True,
        "configured": configured,
        "unconfigured": not configured,
        "protocol": cam_cfg.get("protocol", "onvif"),
        "capabilities": {
            "pan_360": bool(cam_cfg.get("pan_360", True)),
            "tilt": bool(cam_cfg.get("tilt", True)),
            "zoom": bool(cam_cfg.get("zoom", True)),
        },
        "presets": cam_cfg.get("presets") or {},
        "state": st,
    }


def move_ptz(cam_id: str, direction: str, speed="medium", action: str = "start") -> dict:
    cam_cfg, _ = _cam_profile(cam_id)
    if not cam_cfg or not cam_cfg.get("enabled", True):
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "ptz_not_supported"}
    d = str(direction or "").strip().lower()
    act = str(action or "start").strip().lower()
    if d not in DIRECTIONS:
        return {"ok": False, "cam_id": cam_id, "reason": "invalid_direction"}
    speed_lbl, speed_val = _parse_speed(speed)

    with _LOCK:
        states = _load_all_states()
        st = states.get(cam_id) or _default_cam_state(cam_cfg)
        if st.get("sleeping") and act == "start":
            return {"ok": False, "cam_id": cam_id, "supported": True, "reason": "sleep_mode_active", "state": st}
        if d == "home":
            home = cam_cfg.get("home_position") or {}
            st["pan"] = float(home.get("pan", 180))
            st["tilt"] = float(home.get("tilt", 10))
            st["moving"] = False
            st["last_action"] = "home"
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "home")
        elif act == "stop":
            st["moving"] = False
            st["last_action"] = f"stop:{d}"
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "stop")
        else:
            dx, dy = DIRECTIONS[d]
            step_pan = dx * speed_val * 22.0
            step_tilt = dy * speed_val * 12.0
            st["pan"] = round((float(st.get("pan", 180)) + step_pan) % 360.0, 1)
            st["tilt"] = round(max(-15.0, min(90.0, float(st.get("tilt", 10)) + step_tilt)), 1)
            st["moving"] = True
            st["speed"] = speed_lbl
            st["auto_patrol"] = False
            st["last_action"] = f"move:{d}"
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "move", vx=dx * speed_val, vy=dy * speed_val)
        st["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        states[cam_id] = st
        _save_all_states(states)

    return _with_hw_meta({
        "ok": True,
        "cam_id": cam_id,
        "supported": True,
        "unconfigured": not configured,
        "hardware_dispatched": hw_ok,
        "state": st,
    }, hw_info)


def zoom_ptz(cam_id: str, direction: str = "in", action: str = "start") -> dict:
    cam_cfg, _ = _cam_profile(cam_id)
    if not cam_cfg or not cam_cfg.get("enabled", True) or not cam_cfg.get("zoom", True):
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "zoom_not_supported"}
    d = str(direction or "in").strip().lower()
    act = str(action or "start").strip().lower()
    if d not in ("in", "out"):
        return {"ok": False, "cam_id": cam_id, "reason": "invalid_zoom_direction"}

    with _LOCK:
        states = _load_all_states()
        st = states.get(cam_id) or _default_cam_state(cam_cfg)
        if st.get("sleeping") and act == "start":
            return {"ok": False, "cam_id": cam_id, "supported": True, "reason": "sleep_mode_active", "state": st}
        if act == "stop":
            st["moving"] = False
            st["last_action"] = f"zoom_stop:{d}"
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "stop")
        elif str(cam_cfg.get("protocol") or "").lower() == "miio":
            _, _, configured = _credentials(cam_cfg)
            hw_ok, hw_info = False, "miio_zoom_unsupported"
            st["moving"] = False
            st["last_action"] = "zoom:unsupported"
        else:
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "zoom", vz=0.5 if d == "in" else -0.5)
            if "unsupported" in str(hw_info).lower():
                st["moving"] = False
                st["last_action"] = "zoom:unsupported"
            else:
                delta = 0.25 if d == "in" else -0.25
                st["zoom_level"] = round(max(1.0, min(4.0, float(st.get("zoom_level", 1.0)) + delta)), 2)
                st["moving"] = True
                st["last_action"] = f"zoom:{d}"
        st["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        states[cam_id] = st
        _save_all_states(states)

    return _with_hw_meta({
        "ok": True,
        "cam_id": cam_id,
        "supported": True,
        "unconfigured": not configured,
        "hardware_dispatched": hw_ok,
        "state": st,
    }, hw_info)


def goto_preset(cam_id: str, preset_id) -> dict:
    cam_cfg, _ = _cam_profile(cam_id)
    if not cam_cfg or not cam_cfg.get("enabled", True):
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "ptz_not_supported"}
    pid = str(preset_id).strip()
    presets = cam_cfg.get("presets") or {}
    if pid not in presets:
        return {"ok": False, "cam_id": cam_id, "reason": "preset_not_found"}

    with _LOCK:
        states = _load_all_states()
        st = states.get(cam_id) or _default_cam_state(cam_cfg)
        if st.get("sleeping"):
            return {"ok": False, "cam_id": cam_id, "supported": True, "reason": "sleep_mode_active", "state": st}
        p = presets[pid]
        prev_pan = float(st.get("pan", 180))
        prev_tilt = float(st.get("tilt", 10))
        target_pan = float(p.get("pan", prev_pan))
        target_tilt = float(p.get("tilt", prev_tilt))
        st["pan"] = target_pan
        st["tilt"] = target_tilt
        st["moving"] = False
        st["auto_patrol"] = False
        st["last_action"] = f"goto_preset:{pid}"
        st["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        states[cam_id] = st
        _save_all_states(states)

    configured, hw_ok, hw_info = _dispatch_hw(
        cam_cfg,
        "goto_preset",
        preset_id=pid,
        cur_pan=prev_pan,
        cur_tilt=prev_tilt,
        target_pan=target_pan,
        target_tilt=target_tilt,
    )

    return _with_hw_meta({
        "ok": True,
        "cam_id": cam_id,
        "preset_id": pid,
        "supported": True,
        "unconfigured": not configured,
        "hardware_dispatched": hw_ok,
        "state": st,
    }, hw_info)


def save_preset(cam_id: str, preset_id, label: str = "") -> dict:
    cam_cfg, full_cfg = _cam_profile(cam_id)
    if not cam_cfg or not cam_cfg.get("enabled", True):
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "ptz_not_supported"}
    pid = str(preset_id).strip()
    if pid not in ("1", "2", "3"):
        return {"ok": False, "cam_id": cam_id, "reason": "preset_id_1_to_3"}

    with _LOCK:
        states = _load_all_states()
        st = states.get(cam_id) or _default_cam_state(cam_cfg)
        presets = cam_cfg.setdefault("presets", {})
        old_lbl = (presets.get(pid) or {}).get("label") or f"Preset {pid}"
        new_lbl = str(label or "").strip() or old_lbl
        presets[pid] = {
            "label": new_lbl,
            "pan": float(st.get("pan", 180)),
            "tilt": float(st.get("tilt", 10)),
        }
        full_cfg["cameras"][cam_id] = cam_cfg
        _save_ptz_config(full_cfg)
        st["last_action"] = f"save_preset:{pid}"
        st["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        states[cam_id] = st
        _save_all_states(states)
        configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "save_preset", preset_id=pid, label=new_lbl)

    return _with_hw_meta({
        "ok": True,
        "cam_id": cam_id,
        "preset_id": pid,
        "presets": presets,
        "supported": True,
        "unconfigured": not configured,
        "hardware_dispatched": hw_ok,
        "state": st,
    }, hw_info)


def set_auto_patrol(cam_id: str, enabled: bool) -> dict:
    cam_cfg, _ = _cam_profile(cam_id)
    if not cam_cfg or not cam_cfg.get("enabled", True):
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "ptz_not_supported"}
    en = bool(enabled)
    with _LOCK:
        states = _load_all_states()
        st = states.get(cam_id) or _default_cam_state(cam_cfg)
        if st.get("sleeping") and en:
            return {"ok": False, "cam_id": cam_id, "supported": True, "reason": "sleep_mode_active", "state": st}
        st["auto_patrol"] = en
        st["moving"] = en
        st["last_action"] = f"patrol:{'on' if en else 'off'}"
        st["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        states[cam_id] = st
        _save_all_states(states)
        if en:
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "move", vx=0.25, vy=0.0)
        else:
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "stop")

    return _with_hw_meta({
        "ok": True,
        "cam_id": cam_id,
        "supported": True,
        "unconfigured": not configured,
        "hardware_dispatched": hw_ok,
        "state": st,
    }, hw_info)


def set_sleep_mode(cam_id: str, sleeping: bool) -> dict:
    cam_cfg, _ = _cam_profile(cam_id)
    if not cam_cfg:
        return {"ok": False, "cam_id": cam_id, "supported": False, "reason": "unknown_camera"}
    sl = bool(sleeping)
    with _LOCK:
        states = _load_all_states()
        st = states.get(cam_id) or _default_cam_state(cam_cfg)
        st["sleeping"] = sl
        st["ai_paused"] = sl
        if sl:
            sleep_pos = cam_cfg.get("sleep_position") or {"pan": 0, "tilt": -15}
            st["auto_patrol"] = False
            st["moving"] = False
            st["pan"] = float(sleep_pos.get("pan", 0))
            st["tilt"] = float(sleep_pos.get("tilt", -15))
            st["last_action"] = "sleep_parked"
            _dispatch_hw(cam_cfg, "stop")
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "move", vx=-0.5, vy=-0.5)
        else:
            home = cam_cfg.get("home_position") or {"pan": 180, "tilt": 10}
            st["pan"] = float(home.get("pan", 180))
            st["tilt"] = float(home.get("tilt", 10))
            st["moving"] = False
            st["last_action"] = "wake_home"
            configured, hw_ok, hw_info = _dispatch_hw(cam_cfg, "home")
        st["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        states[cam_id] = st
        _save_all_states(states)

    return _with_hw_meta({
        "ok": True,
        "cam_id": cam_id,
        "sleeping": sl,
        "ai_paused": sl,
        "supported": True,
        "unconfigured": not configured,
        "hardware_dispatched": hw_ok,
        "state": st,
    }, hw_info)
