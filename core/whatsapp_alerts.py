"""Helper dry-run-safe untuk rute alert CortexCam ke WhatsApp Router 3 nomor.

Semua panggilan aman: jika variabel nomor/aktifasi WhatsApp belum diisi di .env,
router mengembalikan CHANNEL_DISABLED / queued, tanpa mengirim apa pun.
Tidak pernah mencetak nomor telepon atau token.
"""
import os
from pathlib import Path

from core.whatsapp_router import WhatsAppRouter, load_router


def get_router() -> WhatsAppRouter:
    try:
        return load_router()
    except Exception:
        return WhatsAppRouter()


def route_alert(text: str, channel_id: str = "owner_personal", meta=None) -> dict:
    """Rutekan pesan alert ke channel tertentu. Dry-run safe."""
    router = get_router()
    meta = dict(meta or {})
    try:
        return router.send(channel_id, text=text, meta=meta, action_request=False, external_api=False)
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__, "channel": channel_id}


def route_camera_motion(camera_id: str) -> dict:
    text = "Gerakan terdeteksi di kamera {}.".format(camera_id)
    return route_alert(text, channel_id="owner_personal", meta={"camera_id": camera_id})


def channel_status_summary(router=None) -> list:
    """Ringkasan status channel tanpa secret."""
    r = router if router is not None else get_router()
    out = []
    for cid in r.channel_ids():
        ch = r.channel(cid) or {}
        env_map = ch.get("env") or {}
        enabled_var = env_map.get("enabled")
        enabled = None
        if enabled_var:
            try:
                enabled = r.env_get(enabled_var).lower() == "true"
            except Exception:
                enabled = None
        out.append({
            "id": cid,
            "agent": ch.get("agent"),
            "label": ch.get("label"),
            "text_only": bool(ch.get("text_only", False)),
            "internal": bool(ch.get("internal", False)),
            "media_allowed": bool(ch.get("media_allowed", False)),
            "enabled": enabled,
            "env_configured": bool(env_map),
        })
    return out


def pending_summary(router=None, limit: int = 50) -> list:
    """Daftar antrean approval dengan redaksi aman (tanpa nomor/token)."""
    r = router if router is not None else get_router()
    items = r.list_pending()[:limit]
    safe = []
    for it in items:
        safe.append({
            "id": it.get("id"),
            "ts": it.get("ts"),
            "agent": it.get("agent"),
            "channel": it.get("channel"),
            "status": it.get("status"),
            "text": (str(it.get("text") or "")[:120]),
        })
    return safe
