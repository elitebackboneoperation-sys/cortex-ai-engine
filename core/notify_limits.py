"""Batas laju & idempotensi untuk rencana notify_owner. Lokal, di memori. TANPA pengiriman.

Aturan (docs/EXTERNAL_ACTIONS_SPEC.md bagian 4 butir 7-8):
- Batas laju per kamera: per_camera_minutes (default config 10). Kamera yang sama tidak boleh
  dikirimi lagi sebelum jendela itu lewat.
- Batas laju per hari: per_day (default config 20), dihitung dalam jendela 24 jam bergulir.
- Idempotensi: event_id yang sudah tercatat terkirim tidak pernah dikirim ulang.
- Konfigurasi rate_limit tidak valid -> fail-closed (RATE_CONFIG_INVALID).

Waktu (now) diterima sebagai argumen. Modul ini tidak membaca jam sistem, tidak membaca berkas,
dan tidak melakukan jaringan. check() tidak mengubah ledger. record() hanya dipanggil oleh
pengirim sungguhan kelak (belum ada).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from core.external_config import ExternalConfig
from core.notify_payload import NotifyPlan, plan_notify_owner

DAY = timedelta(hours=24)

R_ALREADY_SENT = "ALREADY_SENT"
R_CAMERA = "RATE_LIMITED_CAMERA"
R_DAY = "RATE_LIMITED_DAY"
R_CONFIG = "RATE_CONFIG_INVALID"


@dataclass(frozen=True)
class RateConfig:
    per_camera: timedelta
    per_day: int


@dataclass(frozen=True)
class LimitCheck:
    ok: bool
    reason: str = ""


def _pos_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def parse_rate_config(config: object) -> RateConfig | None:
    """None jika rate_limit hilang atau tidak valid (fail-closed)."""
    rl = config.get("rate_limit") if isinstance(config, dict) else None
    if not isinstance(rl, dict):
        return None
    minutes = rl.get("per_camera_minutes")
    per_day = rl.get("per_day")
    if not (_pos_int(minutes) and _pos_int(per_day)):
        return None
    return RateConfig(timedelta(minutes=minutes), per_day)


@dataclass
class NotifyLedger:
    sent_ids: set = field(default_factory=set)
    sent: list = field(default_factory=list)  # daftar (waktu, camera_id) pengiriman yang tercatat

    def check(self, event_id: str, camera_id: str, now: datetime, rate: RateConfig) -> LimitCheck:
        """Hanya membaca. Urutan: idempotensi, lalu batas kamera, lalu batas harian."""
        if event_id in self.sent_ids:
            return LimitCheck(False, R_ALREADY_SENT)
        for t, cam in self.sent:
            if cam == camera_id and now - t < rate.per_camera:
                return LimitCheck(False, R_CAMERA)
        in_day = sum(1 for t, _ in self.sent if now - t < DAY)
        if in_day >= rate.per_day:
            return LimitCheck(False, R_DAY)
        return LimitCheck(True)

    def record(self, event_id: str, camera_id: str, now: datetime) -> None:
        """Dipanggil pengirim setelah pengiriman berhasil. Menolak event_id ganda (fail-closed)."""
        if event_id in self.sent_ids:
            raise ValueError("event_id sudah tercatat")
        self.sent_ids.add(event_id)
        self.sent.append((now, camera_id))


def plan_notify_owner_limited(payload: object, config: dict, cfg: ExternalConfig,
                              ledger: NotifyLedger, now: datetime) -> NotifyPlan:
    """Rencana lengkap: payload -> penerima -> kill switch -> konfigurasi laju -> laju & idempotensi.

    Tidak mencatat apa pun ke ledger dan tidak memanggil handler.
    """
    plan = plan_notify_owner(payload, config, cfg)
    if plan.status != "PLAN_READY_NO_HANDLER":
        return plan
    rate = parse_rate_config(config)
    if rate is None:
        return NotifyPlan(R_CONFIG, ())
    lc = ledger.check(payload["event_id"], payload["camera_id"], now, rate)
    if not lc.ok:
        status = "ALREADY_SENT" if lc.reason == R_ALREADY_SENT else "RATE_LIMITED"
        return NotifyPlan(status, (lc.reason,))
    return NotifyPlan("PLAN_READY_NO_HANDLER", ())
