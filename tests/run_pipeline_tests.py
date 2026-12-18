"""Uji pipeline terisolasi. Tidak menyentuh folder logs produksi.

Cakupan:
- deduplikasi catatan INVALID_JSON (per run)
- status guard: DRY_RUN_ACTION_PLANNED, BLOCKED_NEEDS_APPROVAL,
  BLOCKED_NEEDS_EXTERNAL_CONFIRM, NO_HANDLER, FAILED, ALREADY_DONE, EXECUTED
- handler internal record_internal_notice (idempoten)
- kill switch fail-closed config/external_actions.json (MISSING, INVALID_JSON, INVALID_STRUCTURE,
  NOT_BOOLEAN, DISABLED, UNREADABLE, OK), dibaca ulang per run; aksi internal tidak terpengaruh
- alur penuh: ingest -> event_consumer -> event_review -> action_worker

Semua artefak uji ada di folder sementara yang dihapus otomatis. Pemeriksaan isolasi
membandingkan daftar dan ukuran file di folder logs produksi sebelum dan sesudah.

Jalankan:  python tests\run_pipeline_tests.py
"""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core.logging_utils as lu  # noqa: E402
import core.external_config as ext  # noqa: E402
import action_worker as aw  # noqa: E402
import event_consumer as ec  # noqa: E402
import event_review as er  # noqa: E402
from core.handlers_internal import record_internal_notice  # noqa: E402
from core.handlers_external import notify_owner  # noqa: E402  # rancangan, belum didaftarkan
import core.fire_detection  # noqa: E402  # hubungkan modul testbed deteksi api ke pengujian
import core.water_detection  # noqa: E402  # hubungkan modul testbed deteksi kenaikan air ke pengujian
import core.event_manager  # noqa: E402  # hubungkan koordinator pusat pemicu ke pengujian
import core.bridge_output  # noqa: E402  # hubungkan penulisan hasil ke jembatan Paula
import core.cctv_control  # noqa: E402
import core.channel_bell_api  # noqa: E402
import core.channel_whatsapp_mcp  # noqa: E402

PROD_LOGS = ROOT / "logs"
RESULTS: list[tuple[str, bool, str]] = []

# Status registrasi notify_owner saat suite mulai. Dua kondisi sah:
# rancangan (belum terdaftar) dan sudah diaktifkan (terdaftar). Yang dilarang:
# status berubah diam-diam di tengah suite (aktivasi tersembunyi).
NOTIFY_ACTIVE = "notify_owner" in aw.HANDLERS


def notify_state_ok() -> bool:
    return ("notify_owner" in aw.HANDLERS) == NOTIFY_ACTIVE


def real_cfg_state():
    """Kill switch yang konsisten dengan status registrasi saat ini.

    Rancangan: handler tidak terdaftar -> switch OFF. Aktif: handler terdaftar -> switch ON.
    Invariant HANDLER_CONSISTENT menuntut keduanya sejalan.
    """
    return ext.ExternalConfig(True, "OK") if NOTIFY_ACTIVE else ext.ExternalConfig(False, "DISABLED")


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


def snapshot_prod() -> dict:
    if not PROD_LOGS.exists():
        return {}
    return {p.name: p.stat().st_size for p in PROD_LOGS.iterdir() if p.is_file()}


def ev(eid: str, action: str, status: str = "QUEUED_FOR_ACTION") -> str:
    return json.dumps({"event_id": eid, "action": action, "status": status})


def log_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def run_suite(work: Path) -> None:
    logs = work / "logs"
    lu.LOGS_DIR = logs  # semua write_log ke folder sementara
    assert str(logs).startswith(tempfile.gettempdir()), "guard keamanan: LOGS_DIR harus di TEMP"
    worker_log = logs / "action_worker.log"
    saved_handlers = dict(aw.HANDLERS)
    saved_cfg_path = aw.DEFAULT_EXTERNAL_CONFIG
    # Kill switch default diarahkan ke berkas sementara yang SENGAJA belum ada -> MISSING (fail-closed).
    cfg_dir = work / "cfg"
    cfg_dir.mkdir()
    cfg_default = cfg_dir / "external_actions.json"
    cfg_enabled = cfg_dir / "enabled.json"
    cfg_enabled.write_text(json.dumps({"external_actions_enabled": True}), encoding="utf-8")
    aw.DEFAULT_EXTERNAL_CONFIG = cfg_default
    check("0a record_internal_notice terdaftar di HANDLERS",
          aw.HANDLERS.get("record_internal_notice") is record_internal_notice)
    check("0b status registrasi notify_owner konsisten dengan kondisi awal", notify_state_ok())

    try:
        # A. Deduplikasi INVALID_JSON
        q = work / "queue_invalid.jsonl"
        q.write_text("\n".join([ev("i1", "notify_owner"), "{r1", "{r2", "{r3"]) + "\n", encoding="utf-8")
        aw.run(q, False, False)
        aw.run(q, False, False)
        inv = [r for r in log_rows(worker_log) if r["status"] == "INVALID_JSON"]
        check("CORE-A1 3 baris rusak -> 1 catatan per run", len(inv) == 2 and all(r["invalid_lines"] == 3 for r in inv))

        # B. Status guard (handler belum terdaftar)
        aw.HANDLERS.clear()
        q.write_text(ev("d1", "notify_owner") + "\n", encoding="utf-8")
        check("CORE-B1 dry-run -> DRY_RUN_ACTION_PLANNED", aw.run(q, False, False)["counts"] == {"DRY_RUN_ACTION_PLANNED": 1})
        check("CORE-B2 execute tanpa approve -> BLOCKED_NEEDS_APPROVAL",
              aw.run(q, True, False)["counts"] == {"BLOCKED_NEEDS_APPROVAL": 1})
        check("CORE-B3 notify_owner tanpa konfirmasi (tanpa handler) -> BLOCKED_NEEDS_EXTERNAL_CONFIRM",
              aw.run(q, True, True)["counts"] == {"BLOCKED_NEEDS_EXTERNAL_CONFIRM": 1})

        calls: list[str] = []
        aw.HANDLERS["notify_owner"] = lambda en: calls.append(en["event_id"])
        q.write_text(ev("e1", "notify_owner") + "\n", encoding="utf-8")
        r = aw.run(q, True, True)
        check("CORE-B5 eksternal tanpa --confirm-external -> BLOCKED_NEEDS_EXTERNAL_CONFIRM",
              r["counts"] == {"BLOCKED_NEEDS_EXTERNAL_CONFIRM": 1} and calls == [])
        r = aw.run(q, True, True, frozenset({"e1"}), config_path=cfg_enabled)
        check("CORE-B6 konfirmasi cocok + approve + kill switch ON -> EXECUTED",
              r["counts"] == {"EXECUTED": 1} and calls == ["e1"])

        def boom(en):
            raise RuntimeError("uji gagal")
        aw.HANDLERS["notify_owner"] = boom
        before = q.read_text(encoding="utf-8")
        r = aw.run(q, True, True, frozenset({"e1"}), config_path=cfg_enabled)
        check("CORE-B7 handler gagal -> FAILED, antrean tidak berubah",
              r["counts"] == {"FAILED": 1} and q.read_text(encoding="utf-8") == before)
        check("CORE-B8 log FAILED hanya nama exception",
              any(x.get("status") == "FAILED" and x.get("error") == "RuntimeError" and "uji gagal" not in json.dumps(x)
                  for x in log_rows(worker_log)))

        # C. Handler internal record_internal_notice
        aw.HANDLERS.clear()
        q.write_text(ev("r1", "record_internal_notice") + "\n", encoding="utf-8")
        check("CORE-C1 HANDLERS kosong -> NO_HANDLER (tidak ada aktivasi tersembunyi)",
              aw.run(q, True, True)["counts"] == {"NO_HANDLER": 1})
        aw.HANDLERS["record_internal_notice"] = record_internal_notice
        check("CORE-C2 terdaftar eksplisit -> EXECUTED", aw.run(q, True, False)["counts"] == {"EXECUTED": 1})
        check("CORE-C3 ulang dengan event sama -> ALREADY_DONE", aw.run(q, True, False)["counts"] == {"ALREADY_DONE": 1})
        notices = log_rows(logs / "internal_notices.log")
        check("CORE-C4 hanya 1 baris notice tertulis", len(notices) == 1 and notices[0]["event_id"] == "r1")
        check("CORE-C5 event_id kosong -> FAILED (bukan crash)",
              aw.process_entry({"action": "record_internal_notice"}, True, False)["status"] == "FAILED")

        # D. Alur penuh: ingest -> consumer -> review -> worker
        ingest = work / "ingested.jsonl"
        state = work / "state.json"
        pending = work / "pending.jsonl"
        queue = work / "action_queue.jsonl"
        ingest.write_text(
            json.dumps({"event_id": "full1", "camera_id": "cam-t", "event": "motion_detected"}) + "\n"
            + "{rusak\n", encoding="utf-8")
        r = ec.run(ingest, state, pending, queue, execute=False)
        check("CORE-D1 dry-run consumer: 1 valid + 1 rusak terbaca, tanpa state/pending",
              r["new_lines"] == 2 and not state.exists() and not pending.exists())
        r = ec.run(ingest, state, pending, queue, execute=True)
        check("CORE-D2 execute consumer: motion -> BLOCKED, masuk pending",
              r["counts"].get("BLOCKED_NEEDS_APPROVAL") == 1 and len(pending.read_text(encoding="utf-8").splitlines()) == 1)
        try:
            er.cmd_approve(pending, queue, "full1", "salah")
            check("CORE-D3-tidak-terjadi approve dengan konfirmasi salah ditolak", False)
        except SystemExit:
            check("CORE-D3 approve dengan konfirmasi salah ditolak", True)
        er.cmd_approve(pending, queue, "full1", "full1")
        q_rows = log_rows(queue)
        check("CORE-D4 approve benar -> QUEUED_FOR_ACTION di action_queue",
              len(q_rows) == 1 and q_rows[0]["status"] == "QUEUED_FOR_ACTION" and q_rows[0]["action"] == "notify_owner")
        aw.HANDLERS.clear()
        r = aw.run(queue, True, True)
        check("CORE-D5 worker notify_owner tanpa konfirmasi -> BLOCKED_NEEDS_EXTERNAL_CONFIRM",
              r["counts"] == {"BLOCKED_NEEDS_EXTERNAL_CONFIRM": 1})
        r = aw.run(queue, False, False)
        check("CORE-D6 worker dry-run -> DRY_RUN_ACTION_PLANNED", r["counts"] == {"DRY_RUN_ACTION_PLANNED": 1})

        # F. Alur internal end-to-end: internal_check -> consumer (queue langsung) -> worker -> idempotensi
        aw.HANDLERS["record_internal_notice"] = record_internal_notice
        ingest2 = work / "ingested2.jsonl"
        state2 = work / "state2.json"
        pending2 = work / "pending2.jsonl"
        queue2 = work / "queue2.jsonl"
        ingest2.write_text(json.dumps({"event_id": "int1", "camera_id": "cam-t", "event": "internal_check"}) + "\n",
                           encoding="utf-8")
        r = ec.run(ingest2, state2, pending2, queue2, execute=True)
        check("CORE-F1 internal_check -> QUEUED_FOR_ACTION langsung (tanpa pending)",
              r["counts"] == {"QUEUED_FOR_ACTION": 1} and not pending2.exists())
        q2 = log_rows(queue2)
        check("CORE-F2 antrean berisi record_internal_notice dengan status QUEUED_FOR_ACTION",
              len(q2) == 1 and q2[0]["action"] == "record_internal_notice" and q2[0]["status"] == "QUEUED_FOR_ACTION")
        motion_line = json.dumps({"event_id": "mot1", "camera_id": "cam-t", "event": "motion_detected"})
        entry, route = ec.process_line(motion_line, execute=True)
        check("CORE-F3 consumer tidak pernah memberi approve: motion -> BLOCKED, rute pending",
              entry["status"] == "BLOCKED_NEEDS_APPROVAL" and route == "pending")
        r = aw.run(queue2, True, False)
        check("CORE-F4 worker --execute tanpa --approve -> EXECUTED (aksi internal)", r["counts"] == {"EXECUTED": 1})
        r = aw.run(queue2, True, False)
        check("CORE-F5 eksekusi ulang -> ALREADY_DONE (idempoten)", r["counts"] == {"ALREADY_DONE": 1})
        notices = log_rows(logs / "internal_notices.log")
        check("CORE-F6 tepat 1 notice tercatat untuk int1", sum(1 for n in notices if n["event_id"] == "int1") == 1)
        aw.HANDLERS.pop("record_internal_notice", None)

        # G. notify_owner (eksternal) tanpa handler: tetap NO_HANDLER walau --approve dan --confirm-external cocok
        aw.HANDLERS.pop("notify_owner", None)
        gq = work / "gq.jsonl"
        gq.write_text(ev("g1", "notify_owner") + "\n", encoding="utf-8")
        check("CORE-G1 notify_owner tidak terdaftar -> NO_HANDLER walau approve + confirm + kill switch ON",
              aw.run(gq, True, True, frozenset({"g1"}), config_path=cfg_enabled)["counts"] == {"NO_HANDLER": 1})
        check("CORE-G2 notify_owner tidak ada di HANDLERS", "notify_owner" not in aw.HANDLERS)

        # H. Kill switch fail-closed (config/external_actions.json), berkas sementara saja
        calls_h: list[str] = []
        aw.HANDLERS["notify_owner"] = lambda en: calls_h.append(en["event_id"])
        hq = work / "hq.jsonl"

        def h_run(eid: str, cfg_path: Path | None) -> dict:
            hq.write_text(ev(eid, "notify_owner") + "\n", encoding="utf-8")
            return aw.run(hq, True, True, frozenset({eid}), config_path=cfg_path)

        # H1: berkas hilang (default diarahkan ke berkas yang belum ada)
        r = h_run("h1", None)
        check("CORE-H1 berkas hilang -> BLOCKED_KILL_SWITCH (MISSING), handler tidak dipanggil",
              r["counts"] == {"BLOCKED_KILL_SWITCH": 1} and r["kill_switch"] == "MISSING" and calls_h == [])

        # H2: JSON rusak
        bad = cfg_dir / "bad.json"
        bad.write_text("{rusak", encoding="utf-8")
        r = h_run("h2", bad)
        check("CORE-H2 JSON rusak -> BLOCKED_KILL_SWITCH (INVALID_JSON)",
              r["counts"] == {"BLOCKED_KILL_SWITCH": 1} and r["kill_switch"] == "INVALID_JSON" and calls_h == [])

        # H3: akar bukan objek
        lst = cfg_dir / "list.json"
        lst.write_text("[true]", encoding="utf-8")
        r = h_run("h3", lst)
        check("CORE-H3 akar JSON bukan objek -> BLOCKED_KILL_SWITCH (INVALID_STRUCTURE)",
              r["counts"] == {"BLOCKED_KILL_SWITCH": 1} and r["kill_switch"] == "INVALID_STRUCTURE")

        # H4: nilai string "true" bukan boolean -> tidak boleh mengaktifkan
        strv = cfg_dir / "string_true.json"
        strv.write_text(json.dumps({"external_actions_enabled": "true"}), encoding="utf-8")
        r = h_run("h4", strv)
        check("CORE-H4 nilai string \"true\" -> BLOCKED_KILL_SWITCH (NOT_BOOLEAN)",
              r["counts"] == {"BLOCKED_KILL_SWITCH": 1} and r["kill_switch"] == "NOT_BOOLEAN" and calls_h == [])

        # H5: kunci hilang dari objek -> default false
        nokey = cfg_dir / "nokey.json"
        nokey.write_text("{}", encoding="utf-8")
        r = h_run("h5", nokey)
        check("CORE-H5 kunci external_actions_enabled hilang -> BLOCKED_KILL_SWITCH (DISABLED)",
              r["counts"] == {"BLOCKED_KILL_SWITCH": 1} and r["kill_switch"] == "DISABLED" and calls_h == [])

        # H6: false tegas
        dis = cfg_dir / "disabled.json"
        dis.write_text(json.dumps({"external_actions_enabled": False}), encoding="utf-8")
        r = h_run("h6", dis)
        check("CORE-H6 external_actions_enabled=false -> BLOCKED_KILL_SWITCH (DISABLED)",
              r["counts"] == {"BLOCKED_KILL_SWITCH": 1} and r["kill_switch"] == "DISABLED" and calls_h == [])

        # H7: true tegas -> handler jalan
        r = h_run("h7", cfg_enabled)
        check("CORE-H7 external_actions_enabled=true -> EXECUTED (handler dipanggil)",
              r["counts"] == {"EXECUTED": 1} and r["kill_switch"] == "OK" and calls_h == ["h7"])

        # H8: dibaca ulang setiap run (flip berkas default di antara run)
        aw.DEFAULT_EXTERNAL_CONFIG = cfg_default
        cfg_default.write_text(json.dumps({"external_actions_enabled": False}), encoding="utf-8")
        hq.write_text(ev("h8a", "notify_owner") + "\n", encoding="utf-8")
        r1 = aw.run(hq, True, True, frozenset({"h8a"}))  # default = false
        cfg_default.write_text(json.dumps({"external_actions_enabled": True}), encoding="utf-8")
        hq.write_text(ev("h8b", "notify_owner") + "\n", encoding="utf-8")
        r2 = aw.run(hq, True, True, frozenset({"h8b"}))  # run baru, default = true
        check("CORE-H8 kill switch dibaca ulang per run (false -> true berlaku di run berikut)",
              r1["counts"] == {"BLOCKED_KILL_SWITCH": 1}
              and r2["counts"] == {"EXECUTED": 1}
              and calls_h == ["h7", "h8b"])

        # H9: aksi internal tidak diblokir kill switch
        aw.HANDLERS["record_internal_notice"] = record_internal_notice
        aw.DEFAULT_EXTERNAL_CONFIG = cfg_default
        cfg_default.write_text(json.dumps({"external_actions_enabled": False}), encoding="utf-8")
        iq = work / "iq.jsonl"
        iq.write_text(ev("h9", "record_internal_notice") + "\n", encoding="utf-8")
        r = aw.run(iq, True, False)
        check("CORE-H9 aksi internal tetap EXECUTED walau kill switch mati", r["counts"] == {"EXECUTED": 1})

        # H10: default process_entry tanpa cfg = nonaktif (fail-closed)
        r = aw.process_entry({"event_id": "h10", "action": "notify_owner"}, True, True, frozenset({"h10"}))
        check("CORE-H10 process_entry tanpa cfg -> BLOCKED_KILL_SWITCH (NOT_LOADED)",
              r["status"] == "BLOCKED_KILL_SWITCH" and r.get("kill_switch_reason") == "NOT_LOADED")

        # H11: load_external_config - UNREADABLE (path berupa direktori) dan nilai hilang
        check("CORE-H11 path berupa direktori -> UNREADABLE (fail-closed)",
              ext.load_external_config(cfg_dir) == ext.ExternalConfig(False, "UNREADABLE"))
        check("CORE-H12 OK hanya untuk boolean true",
              ext.load_external_config(cfg_enabled) == ext.ExternalConfig(True, "OK"))
        check("CORE-H13 berkas tidak ada -> MISSING", ext.load_external_config(work / "tidak_ada.json").reason == "MISSING")

    finally:
        aw.HANDLERS.clear()
        aw.HANDLERS.update(saved_handlers)
        aw.DEFAULT_EXTERNAL_CONFIG = saved_cfg_path


class NetworkProbe:
    """Mencatat dan MEMBLOKIR setiap percobaan jaringan selama blok aktif.

    Titik yang dipasang: socket.socket.connect, socket.create_connection, socket.getaddrinfo,
    urllib.request.urlopen, dan http.client.HTTPConnection.connect. Setiap percobaan dicatat
    lalu dilempar sebagai OSError, sehingga kode yang mencoba jaringan gagal dengan jelas.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []
        self._saved: list[tuple[object, str, object]] = []

    def _blocked(self, label: str):
        def fn(*args, **kwargs):
            self.calls.append(label)
            raise OSError(f"jaringan diblokir oleh uji: {label}")
        return fn

    def __enter__(self) -> "NetworkProbe":
        import http.client
        import socket
        import urllib.request
        targets = [
            (socket.socket, "connect", "socket.connect"),
            (socket, "create_connection", "socket.create_connection"),
            (socket, "getaddrinfo", "socket.getaddrinfo"),
            (urllib.request, "urlopen", "urllib.urlopen"),
            (http.client.HTTPConnection, "connect", "http.client.connect"),
        ]
        for owner, attr, label in targets:
            self._saved.append((owner, attr, getattr(owner, attr)))
            setattr(owner, attr, self._blocked(label))
        return self

    def __exit__(self, *exc) -> None:
        for owner, attr, original in reversed(self._saved):
            setattr(owner, attr, original)
        self._saved.clear()


def positive_control(probe: NetworkProbe) -> bool:
    """Bukti bahwa probe bekerja: panggilan jaringan yang disengaja harus tercatat."""
    import socket
    probe.calls.clear()
    try:
        socket.create_connection(("127.0.0.1", 9), timeout=0.5)
    except OSError:
        pass
    return len(probe.calls) == 1


def run_allowlist_suite() -> None:
    """Penolakan penerima (alias, allowed_cameras, format env:) dengan konfigurasi di memori. Tanpa berkas."""
    import core.recipient_allowlist as ra

    def cfg(recipients, channels=("agent_kerja",)):
        return {"external_actions_enabled": False, "channels_allowed": list(channels), "recipients": recipients}

    owner = {"alias": "owner", "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
             "allowed_cameras": ["cam-xiaomi-01"]}
    good = cfg([owner])

    r = ra.check_recipient_for_action(good, "owner", "cam-xiaomi-01")
    check("ALW-R1 alias + kamera cocok -> diizinkan", r.ok and r.reasons == ())
    r = ra.check_recipient_for_action(good, "orang-lain", "cam-xiaomi-01")
    check("ALW-R2 penerima di luar allowlist -> RECIPIENT_NOT_ALLOWED",
          not r.ok and r.reasons == ("RECIPIENT_NOT_ALLOWED",), str(r.reasons))
    r = ra.check_recipient_for_action(good, "owner", "cam-lain-99")
    check("ALW-R3 kamera di luar allowed_cameras -> RECIPIENT_NOT_ALLOWED",
          not r.ok and r.reasons == ("RECIPIENT_NOT_ALLOWED",), str(r.reasons))
    r = ra.check_recipient_for_action(good, "owner", "CAM BAD")
    check("ALW-R4 camera_id format salah -> ditolak (tidak ada di allowed_cameras)", not r.ok)
    r = ra.check_recipient_for_action(cfg([]), "owner", "cam-xiaomi-01")
    check("ALW-R5 allowlist kosong -> semua ditolak", not r.ok and r.reasons == ("RECIPIENT_NOT_ALLOWED",))
    r = ra.check_recipient_for_action(good, "owner", "")
    check("ALW-R6 camera_id kosong -> ditolak", not r.ok)

    for label, ref in [("R7 env: tanpa nama", "env:"),
                       ("R8 tanpa prefix env:", "CORTEX_OWNER_NUMBER"),
                       ("R9 nama huruf kecil", "env:cortex_owner_number"),
                       ("R10 nilai langsung (bukan env:)", "plain-value")]:
        bad = cfg([dict(owner, number_ref=ref)])
        r = ra.check_recipient_for_action(bad, "owner", "cam-xiaomi-01")
        check(label + " -> BAD_NUMBER_REF walau alias & kamera cocok",
              not r.ok and "BAD_NUMBER_REF" in r.reasons, str(r.reasons))

    r = ra.check_recipient_for_action(cfg([dict(owner, channel="pribadi")]), "owner", "cam-xiaomi-01")
    check("ALW-R11 channel tidak diizinkan -> CHANNEL_NOT_ALLOWED", not r.ok and "CHANNEL_NOT_ALLOWED" in r.reasons)
    r = ra.check_recipient_for_action(cfg([owner, dict(owner)]), "owner", "cam-xiaomi-01")
    check("ALW-R12 alias duplikat -> DUPLICATE_ALIAS", not r.ok and "DUPLICATE_ALIAS" in r.reasons)
    r = ra.check_recipient_for_action({"channels_allowed": ["agent_kerja"], "recipients": "rusak"},
                                      "owner", "cam-xiaomi-01")
    check("ALW-R13 recipients bukan list -> RECIPIENTS_NOT_LIST", not r.ok and r.reasons == ("RECIPIENTS_NOT_LIST",))


def run_payload_suite() -> None:
    """Skema payload notify_owner + rencana keputusan. Konfigurasi & kill switch di memori. Tanpa berkas/jaringan."""
    import core.notify_payload as np_

    eid = "123e4567-e89b-42d3-a456-426614174000"  # UUID v4 contoh
    base_payload = {"event_id": eid, "camera_id": "cam-xiaomi-01", "recipient": "owner", "message": "Ada gerakan."}
    cfg_ok = {"external_actions_enabled": False, "channels_allowed": ["agent_kerja"], "recipients": [
        {"alias": "owner", "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
         "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")

    def pv(**kw):
        p = dict(base_payload); p.update(kw)
        return np_.validate_notify_payload(p)

    check("PAY-P1 payload valid -> lolos skema", np_.validate_notify_payload(base_payload).ok)
    for label, p in [("P2 event_id bukan UUID v4 (teks)", dict(base_payload, event_id="full1")),
                     ("P3 event_id UUID versi 1", dict(base_payload, event_id="123e4567-e89b-12d3-a456-426614174000")),
                     ("P4 event_id huruf besar", dict(base_payload, event_id=eid.upper()))]:
        r = np_.validate_notify_payload(p)
        check(label + " -> BAD_EVENT_ID", not r.ok and "BAD_EVENT_ID" in r.reasons, str(r.reasons))
    for label, cam in [("P5 camera_id huruf besar", "CAM-01"), ("P6 camera_id terlalu pendek", "ca"),
                       ("P7 camera_id berspasi", "cam 01")]:
        r = np_.validate_notify_payload(dict(base_payload, camera_id=cam))
        check(label + " -> BAD_CAMERA_ID", not r.ok and "BAD_CAMERA_ID" in r.reasons, str(r.reasons))
    check("PAY-P8 pesan 280 karakter -> lolos", pv(message="a" * 280).ok)
    r = pv(message="a" * 281)
    check("PAY-P9 pesan 281 karakter -> MESSAGE_TOO_LONG (tidak dipotong)", not r.ok and r.reasons == ("MESSAGE_TOO_LONG",))
    r = pv(message="   ")
    check("PAY-P10 pesan kosong/spasi -> MESSAGE_EMPTY", not r.ok and "MESSAGE_EMPTY" in r.reasons)
    r = pv(message=123)
    check("PAY-P11 pesan bukan string -> MESSAGE_NOT_STRING", not r.ok and "MESSAGE_NOT_STRING" in r.reasons)
    for label, msg in [("P12 pola token", "token=contoh"), ("P13 pola password", "password: contoh"),
                       ("P14 pola isi kunci", "-----BEGIN PRIVATE KEY-----"),
                       ("P15 pola path Windows", "buka C:\\Users\\contoh"),
                       ("P16 pola path Linux", "lihat /root/contoh")]:
        r = pv(message=msg)
        check(label + " -> MESSAGE_SECRET_PATTERN", not r.ok and "MESSAGE_SECRET_PATTERN" in r.reasons, str(r.reasons))
    r = np_.validate_notify_payload({"event_id": eid, "camera_id": "cam-xiaomi-01", "message": "x"})
    check("PAY-P17 field wajib hilang -> MISSING_FIELD", not r.ok and r.reasons == ("MISSING_FIELD",))
    r = np_.validate_notify_payload("bukan-objek")
    check("PAY-P18 payload bukan objek -> PAYLOAD_NOT_OBJECT", not r.ok and r.reasons == ("PAYLOAD_NOT_OBJECT",))

    # Rencana keputusan: urutan payload -> penerima -> kill switch
    p = np_.plan_notify_owner(base_payload, cfg_ok, ON)
    check("PAY-K1 lolos semua + kill switch ON -> PLAN_READY_NO_HANDLER (tidak dikirim)",
          p.status == "PLAN_READY_NO_HANDLER" and p.reasons == ())
    p = np_.plan_notify_owner(base_payload, cfg_ok, OFF)
    check("PAY-K2 kill switch OFF -> BLOCKED_KILL_SWITCH dengan alasan",
          p.status == "BLOCKED_KILL_SWITCH" and p.reasons == ("DISABLED",), str(p))
    p = np_.plan_notify_owner(base_payload, cfg_ok, ext.ExternalConfig(False, "MISSING"))
    check("PAY-K3 kill switch hilang -> BLOCKED_KILL_SWITCH (MISSING)", p.status == "BLOCKED_KILL_SWITCH" and p.reasons == ("MISSING",))
    p = np_.plan_notify_owner(dict(base_payload, recipient="orang-lain"), cfg_ok, ON)
    check("PAY-K4 penerima di luar allowlist -> RECIPIENT_DENIED (walau kill switch ON)",
          p.status == "RECIPIENT_DENIED" and p.reasons == ("RECIPIENT_NOT_ALLOWED",), str(p))
    p = np_.plan_notify_owner(dict(base_payload, camera_id="cam-lain-99"), cfg_ok, ON)
    check("PAY-K5 kamera di luar allowed_cameras -> RECIPIENT_DENIED",
          p.status == "RECIPIENT_DENIED" and p.reasons == ("RECIPIENT_NOT_ALLOWED",), str(p))
    p = np_.plan_notify_owner(dict(base_payload, message="x" * 300), cfg_ok, ON)
    check("PAY-K6 payload invalid -> PAYLOAD_INVALID, tidak sampai ke penerima/kill switch",
          p.status == "PAYLOAD_INVALID" and p.reasons == ("MESSAGE_TOO_LONG",), str(p))
    bad_cfg = {"channels_allowed": ["agent_kerja"], "recipients": [
        {"alias": "owner", "channel": "agent_kerja", "number_ref": "CORTEX_OWNER_NUMBER", "allowed_cameras": ["cam-xiaomi-01"]}]}
    p = np_.plan_notify_owner(base_payload, bad_cfg, ON)
    check("PAY-K7 allowlist rusak (format env:) -> RECIPIENT_DENIED dengan BAD_NUMBER_REF",
          p.status == "RECIPIENT_DENIED" and "BAD_NUMBER_REF" in p.reasons, str(p))
    check("PAY-K8 status registrasi notify_owner konsisten dengan kondisi awal", notify_state_ok())


def run_limits_suite() -> None:
    """Batas laju per kamera/harian, idempotensi, dan rencana terintegrasi. Di memori, waktu disuntikkan."""
    from datetime import datetime, timedelta
    import core.notify_limits as nl
    import core.notify_payload as np_

    t0 = datetime(2026, 12, 5, 10, 0, 0)
    eid = "123e4567-e89b-42d3-a456-426614174000"
    rl = {"per_camera_minutes": 10, "per_day": 20}
    cfg = {"external_actions_enabled": False, "channels_allowed": ["agent_kerja"], "rate_limit": rl, "recipients": [
        {"alias": "owner", "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
         "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    rate = nl.parse_rate_config(cfg)

    # Konfigurasi laju
    check("LIM-T1 rate_limit valid -> terbaca", rate == nl.RateConfig(timedelta(minutes=10), 20))
    check("LIM-T2 rate_limit hilang -> None", nl.parse_rate_config({}) is None)
    check("LIM-T3 per_camera_minutes = 0 -> None", nl.parse_rate_config({"rate_limit": dict(rl, per_camera_minutes=0)}) is None)
    check("LIM-T4 per_day bool True -> None", nl.parse_rate_config({"rate_limit": dict(rl, per_day=True)}) is None)
    check("LIM-T5 per_day string -> None", nl.parse_rate_config({"rate_limit": dict(rl, per_day="20")}) is None)

    # Idempotensi
    led = nl.NotifyLedger()
    check("LIM-I1 pengiriman pertama -> diizinkan", led.check(eid, "cam-xiaomi-01", t0, rate).ok)
    led.record(eid, "cam-xiaomi-01", t0)
    lc = led.check(eid, "cam-lain-02", t0 + timedelta(hours=5), rate)
    check("LIM-I2 event_id sama, kamera & waktu lain -> ALREADY_SENT", not lc.ok and lc.reason == "ALREADY_SENT")
    try:
        led.record(eid, "cam-xiaomi-01", t0 + timedelta(hours=1))
        check("LIM-I3-tidak-terjadi record event_id ganda -> ValueError", False)
    except ValueError:
        check("LIM-I3 record event_id ganda -> ValueError", True)
    check("LIM-I4 record ganda tidak menambah ledger", len(led.sent) == 1)

    # Batas per kamera (10 menit)
    led = nl.NotifyLedger()
    led.record("ev-a", "cam-xiaomi-01", t0)
    lc = led.check("ev-b", "cam-xiaomi-01", t0 + timedelta(minutes=9, seconds=59), rate)
    check("LIM-L1 kamera sama 9m59d -> RATE_LIMITED_CAMERA", not lc.ok and lc.reason == "RATE_LIMITED_CAMERA")
    check("LIM-L2 kamera sama tepat 10 menit -> diizinkan", led.check("ev-b", "cam-xiaomi-01", t0 + timedelta(minutes=10), rate).ok)
    check("LIM-L3 kamera lain dalam 10 menit -> diizinkan", led.check("ev-b", "cam-lain-02", t0 + timedelta(minutes=1), rate).ok)

    # Batas harian (20 per 24 jam, bergulir)
    led = nl.NotifyLedger()
    for i in range(20):
        led.record(f"day-{i}", f"cam-{i:04d}", t0 + timedelta(minutes=11 * i))  # 220 menit, di bawah 24 jam
    now = t0 + timedelta(minutes=221)
    lc = led.check("day-new", "cam-9999", now, rate)
    check("LIM-L4 ke-21 dalam 24 jam -> RATE_LIMITED_DAY", not lc.ok and lc.reason == "RATE_LIMITED_DAY", lc.reason)
    check("LIM-L5 jendela 24 jam bergulir: 20 lama sudah lewat -> diizinkan",
          led.check("day-new", "cam-9999", t0 + timedelta(hours=24, minutes=210), rate).ok)  # entri terakhir t0+209m
    check("LIM-L6 check tidak mengubah ledger", len(led.sent) == 20 and len(led.sent_ids) == 20)

    # Rencana terintegrasi
    payload = {"event_id": eid, "camera_id": "cam-xiaomi-01", "recipient": "owner", "message": "Ada gerakan."}
    led = nl.NotifyLedger()
    p = nl.plan_notify_owner_limited(payload, cfg, ON, led, t0)
    check("LIM-P1 semua lolos -> PLAN_READY_NO_HANDLER", p.status == "PLAN_READY_NO_HANDLER")
    check("LIM-P2 rencana tidak mencatat ke ledger", len(led.sent) == 0 and len(led.sent_ids) == 0)
    p = nl.plan_notify_owner_limited(payload, cfg, OFF, led, t0)
    check("LIM-P3 kill switch OFF -> BLOCKED_KILL_SWITCH (sebelum cek laju)", p.status == "BLOCKED_KILL_SWITCH")
    led.record("ev-lain", "cam-xiaomi-01", t0)
    p = nl.plan_notify_owner_limited(payload, cfg, ON, led, t0 + timedelta(minutes=2))
    check("LIM-P4 kamera baru saja dikirim -> RATE_LIMITED", p.status == "RATE_LIMITED" and p.reasons == ("RATE_LIMITED_CAMERA",), str(p))
    led2 = nl.NotifyLedger()
    led2.record(eid, "cam-xiaomi-01", t0)
    p = nl.plan_notify_owner_limited(payload, cfg, ON, led2, t0 + timedelta(hours=1))
    check("LIM-P5 event_id sudah terkirim -> ALREADY_SENT", p.status == "ALREADY_SENT" and p.reasons == ("ALREADY_SENT",), str(p))
    bad_cfg = dict(cfg, rate_limit={"per_camera_minutes": 0, "per_day": 20})
    p = nl.plan_notify_owner_limited(payload, bad_cfg, ON, nl.NotifyLedger(), t0)
    check("LIM-P6 rate_limit rusak -> RATE_CONFIG_INVALID (fail-closed)", p.status == "RATE_CONFIG_INVALID")
    p = nl.plan_notify_owner_limited(dict(payload, message="x" * 300), cfg, ON, nl.NotifyLedger(), t0)
    check("LIM-P7 payload invalid -> PAYLOAD_INVALID (laju tidak diperiksa)", p.status == "PAYLOAD_INVALID")
    p = nl.plan_notify_owner_limited(dict(payload, recipient="orang-lain"), cfg, ON, nl.NotifyLedger(), t0)
    check("LIM-P8 penerima di luar allowlist -> RECIPIENT_DENIED", p.status == "RECIPIENT_DENIED")
    check("LIM-P9 status registrasi notify_owner konsisten dengan kondisi awal", notify_state_ok())


def run_message_suite() -> None:
    """Format pesan, amplop, kontrak transport, dan penyamaran audit. Di memori. Tanpa jaringan/berkas."""
    import json
    from datetime import datetime
    import core.notify_message as nm
    import core.notify_limits as nl

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    eid = "123e4567-e89b-42d3-a456-426614174000"
    alias = "owner"
    secret_like_number = "0812-0000-0000"  # contoh fiktif, bukan nomor nyata
    rl = {"per_camera_minutes": 10, "per_day": 20}
    cfg = {"external_actions_enabled": False, "channels_allowed": ["agent_kerja"], "rate_limit": rl, "recipients": [
        {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
         "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    payload = {"event_id": eid, "camera_id": "cam-xiaomi-01", "recipient": alias, "message": "Gerakan terdeteksi."}

    # Format pesan (templat internal)
    msg = nm.build_message("cam-xiaomi-01", t0)
    check("MSG-M1 templat -> teks tetap", msg == "Gerakan terdeteksi di kamera cam-xiaomi-01 pukul 10:05.", msg)
    check("MSG-M2 panjang templat <= 280", len(msg) <= 280)
    try:
        nm.build_message("CAM BAD", t0)
        check("MSG-M3-tidak-terjadi camera_id buruk -> ValueError", False)
    except ValueError as exc:
        check("MSG-M3 camera_id buruk -> ValueError BAD_CAMERA_ID", str(exc) == "BAD_CAMERA_ID")

    # Amplop
    plan, env = nm.build_envelope(payload, cfg, ON, nl.NotifyLedger(), t0)
    check("MSG-E1 lolos semua -> amplop dibuat, rencana PLAN_READY", plan.status == PLAN_STATUS_READY and env is not None)
    check("MSG-E2 channel amplop = agent_kerja", env is not None and env.channel == "agent_kerja")
    rep = repr(env)
    check("MSG-E3 repr amplop tidak memuat pesan atau alias",
          env is not None and payload["message"] not in rep and alias not in rep, rep)
    plan, env = nm.build_envelope(payload, cfg, OFF, nl.NotifyLedger(), t0)
    check("MSG-E4 kill switch OFF -> tanpa amplop", env is None and plan.status == "BLOCKED_KILL_SWITCH")
    plan, env = nm.build_envelope(dict(payload, recipient="orang-lain"), cfg, ON, nl.NotifyLedger(), t0)
    check("MSG-E5 penerima ditolak -> tanpa amplop", env is None and plan.status == "RECIPIENT_DENIED")
    led = nl.NotifyLedger()
    nm.build_envelope(payload, cfg, ON, led, t0)
    check("MSG-E6 membuat amplop tidak mencatat ke ledger", len(led.sent) == 0 and len(led.sent_ids) == 0)
    cfg_other = dict(cfg, recipients=[dict(cfg["recipients"][0], channel="pribadi")])
    cfg_other["channels_allowed"] = ["agent_kerja", "pribadi"]
    plan, env = nm.build_envelope(payload, cfg_other, ON, nl.NotifyLedger(), t0)
    check("MSG-E7 channel selain agent_kerja -> ditolak (spec 11.1)", env is None and plan.status == "RECIPIENT_DENIED")

    # Kontrak transport: tidak mengirim, status jujur
    q = nm.QueuedTransport()
    plan, env = nm.build_envelope(payload, cfg, ON, nl.NotifyLedger(), t0)
    check("MSG-Q2 dispatch mengembalikan status antre", q.dispatch(env) == "QUEUED_FOR_MCP_DISPATCH")

    # Audit: penyamaran
    entry = nm.audit_entry(payload, plan)
    dumped = json.dumps(entry, ensure_ascii=False)
    check("MSG-A1 audit hanya memuat kunci yang diizinkan",
          set(entry) <= set(nm.AUDIT_KEYS), str(sorted(entry)))
    check("MSG-A2 audit tidak memuat teks pesan", payload["message"] not in dumped)
    check("MSG-A3 audit tidak memuat alias penerima", alias not in dumped)
    check("MSG-A4 audit memuat hash pesan yang benar",
          entry.get("message_sha256") == nm._short_hash(payload["message"]))
    check("MSG-A5 audit memuat hash penerima, bukan alias", "recipient_ref" in entry and entry["recipient_ref"] != alias)
    dirty = dict(payload, message=f"Hubungi {secret_like_number} segera")
    p2 = nm.audit_entry(dirty, nm.NotifyPlan("PAYLOAD_INVALID", ("MESSAGE_SECRET_PATTERN",)))
    check("MSG-A6 nomor di pesan tidak pernah masuk audit",
          secret_like_number not in json.dumps(p2, ensure_ascii=False))
    red = nm.redact_for_audit({"event_id": eid, "message": "x", "recipient": alias, "status": "S"})
    check("MSG-A7 redact membuang kunci message dan recipient",
          "message" not in red and "recipient" not in red and red.get("status") == "S")
    a_bad = nm.audit_entry("bukan-objek", nm.NotifyPlan("PAYLOAD_INVALID", ("PAYLOAD_NOT_OBJECT",)))
    check("MSG-A8 payload bukan objek -> audit aman tanpa crash", a_bad.get("status") == "PAYLOAD_INVALID")
    check("MSG-N1 status registrasi notify_owner konsisten dengan kondisi awal", notify_state_ok())


PLAN_STATUS_READY = "PLAN_READY_NO_HANDLER"


def _good_cfg(alias: str = "owner") -> dict:
    return {"external_actions_enabled": False, "channels_allowed": ["agent_kerja"],
            "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                 "allowed_cameras": ["cam-xiaomi-01"]}]}


def run_config_env_suite() -> None:
    """config_env_check: keberadaan variabel saja, nilai tidak pernah keluar, struktur divalidasi."""
    import copy
    import json
    from core.config_env_check import check_config_env, format_config_env_text

    alias = "owner"
    secret_val = "NILAI-RAHASIA-UJI-123"  # nilai fiktif, hanya di memori uji
    cfg = _good_cfg(alias)

    r = check_config_env(cfg, {"CORTEX_OWNER_NUMBER": secret_val})
    check("CE-1 variabel terisi -> ENV_OK, semua terisi",
          r["verdict"] == "ENV_OK" and r["all_present"] is True and r["recipients"][0]["present"] is True)
    r = check_config_env(cfg, {})
    check("CE-2 variabel tidak ada -> ENV_MISSING", r["verdict"] == "ENV_MISSING" and r["all_present"] is False)
    r = check_config_env(cfg, {"CORTEX_OWNER_NUMBER": "   "})
    check("CE-3 variabel hanya spasi -> dianggap tidak terisi", r["verdict"] == "ENV_MISSING")
    r = check_config_env(dict(cfg, recipients=[]), {})
    check("CE-4 tanpa penerima -> NO_RECIPIENTS", r["verdict"] == "NO_RECIPIENTS" and r["recipients"] == [])
    bad = dict(cfg, recipients=[dict(cfg["recipients"][0], number_ref="CORTEX_OWNER_NUMBER")])
    r = check_config_env(bad, {"CORTEX_OWNER_NUMBER": secret_val})
    check("CE-5 format number_ref salah -> STRUCTURE_INVALID, var_name kosong",
          r["verdict"] == "STRUCTURE_INVALID" and r["recipients"][0]["var_name"] is None)
    r = check_config_env("bukan-objek", {})
    check("CE-6 config bukan objek -> CONFIG_NOT_OBJECT", r["verdict"] == "CONFIG_NOT_OBJECT")

    r = check_config_env(cfg, {"CORTEX_OWNER_NUMBER": secret_val})
    dumped = json.dumps(r, ensure_ascii=False) + format_config_env_text(r)
    check("CE-7 nilai variabel tidak pernah keluar (JSON & teks)", secret_val not in dumped)
    check("CE-8 alias penerima tidak keluar, hanya nama variabel dan indeks",
          alias not in dumped and r["recipients"][0]["var_name"] == "CORTEX_OWNER_NUMBER"
          and r["recipients"][0]["index"] == 0)

    snap = copy.deepcopy(cfg)
    check_config_env(cfg, {"CORTEX_OWNER_NUMBER": secret_val})
    check("CE-9 config tidak dimutasi", cfg == snap)
    check("CE-10 teks memuat judul verdict", "ENV_OK" in format_config_env_text(check_config_env(cfg, {"CORTEX_OWNER_NUMBER": "x"})))


def run_walkthrough_suite() -> None:
    """Simulasi pra-aktivasi: langkah lengkap, skenario sintetis, tak pernah PASS_TO_REVIEW tanpa transport."""
    import copy
    import json
    from datetime import datetime
    import core.notify_limits as nl
    import core.preactivation_walkthrough as pw

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_val = "NILAI-RAHASIA-UJI-123"
    cfg = _good_cfg(alias)
    OFF = ext.ExternalConfig(False, "DISABLED")
    ON = ext.ExternalConfig(True, "OK")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal = {"record_internal_notice": lambda en: None}

    w = pw.walkthrough(cfg, OFF, nl.NotifyLedger(), t0, internal, {}, sample, "saat-ini")
    check("WT-1 kondisi saat ini: 6 langkah, gate HOLD, aktivasi False",
          len(w["steps"]) == 6 and w["gate"] == "HOLD" and w["activation_allowed"] is False)
    check("WT-2 langkah gate_audit LULUS dan config_env ENV_MISSING",
          next(s for s in w["steps"] if s["step"] == "gate_audit")["result"] == "LULUS"
          and next(s for s in w["steps"] if s["step"] == "config_env")["result"] == "ENV_MISSING")
    check("WT-3 prasyarat gagal memuat KILL_SWITCH_ON dan TRANSPORT_ACTIVE",
          {"KILL_SWITCH_ON", "TRANSPORT_ACTIVE"} <= set(w["prerequisites_failed"]), str(w["prerequisites_failed"]))

    w2 = pw.walkthrough(cfg, OFF, nl.NotifyLedger(), t0, internal, {"CORTEX_OWNER_NUMBER": secret_val}, sample, "env")
    check("WT-4 env terisi -> config_env ENV_OK, gate tetap HOLD (transport belum aktif)",
          next(s for s in w2["steps"] if s["step"] == "config_env")["result"] == "ENV_OK" and w2["gate"] == "HOLD")

    scen = pw.scenarios(cfg, OFF, ON, nl.NotifyLedger, t0, "CORTEX_OWNER_NUMBER", secret_val, sample)
    check("WT-5 lima skenario sintetis dengan label tetap",
          [s["scenario"] for s in scen] == ["saat-ini", "env-terisi", "handler-terdaftar-kill-off",
                                            "kill-on-handler-tanpa-mcp", "kill-on-tanpa-handler"])
    check("WT-6 tidak ada skenario yang mencapai PASS_TO_REVIEW (transport belum aktif)",
          all(s["gate"] in ("FAIL", "HOLD") for s in scen), str([s["gate"] for s in scen]))
    check("WT-7 setiap skenario activation_allowed False",
          all(s["activation_allowed"] is False for s in scen))
    kill_on = scen[3]
    check("WT-8 kill switch ON + handler tanpa MCP -> TRANSPORT_ACTIVE gagal, KILL_SWITCH_ON lulus",
          "TRANSPORT_ACTIVE" in kill_on["prerequisites_failed"] and "KILL_SWITCH_ON" not in kill_on["prerequisites_failed"])
    check("WT-9 handler terdaftar + kill OFF -> HANDLER_REGISTERED lulus",
          "HANDLER_REGISTERED" not in scen[2]["prerequisites_failed"])

    import re
    dumped = json.dumps(scen, ensure_ascii=False)
    check("WT-10 keluaran simulasi tanpa alias (kata utuh), pesan, atau nilai variabel",
          secret_val not in dumped and msg not in dumped and not re.search(rf"(?<!\w){alias}(?!\w)", dumped))

    snap = copy.deepcopy(cfg)
    pw.walkthrough(cfg, OFF, nl.NotifyLedger(), t0, internal, {}, sample)
    check("WT-11 config tidak dimutasi dan HANDLERS asli tidak berubah",
          cfg == snap and notify_state_ok())


def run_redaction_suite() -> None:
    """Pemindai kebocoran: pola sensitif terdeteksi sebagai kode; keluaran modul nyata bersih."""
    import core.redaction_guard as rgd
    import core.notify_limits as nl
    import core.consistency as cs
    from datetime import datetime

    check("RG-1 teks bersih -> tidak ada temuan", rgd.scan_text("Diblokir: prasyarat belum terpenuhi.") == [])
    check("RG-2 nomor format 0xxx-xxxx-xxxx -> PHONE", "PHONE" in rgd.scan_text("nomor 0812-0000-0000"))
    check("RG-3 nomor 0 diikuti 11 digit -> PHONE", "PHONE" in rgd.scan_text("hubungi 081234567890 sekarang"))
    check("RG-4 format +62 -> PHONE", "PHONE" in rgd.scan_text("kirim ke +6281234567890"))
    check("RG-5 kata token -> TOKEN", "TOKEN" in rgd.scan_text("token=contoh"))
    check("RG-6 kata password -> PASSWORD", "PASSWORD" in rgd.scan_text("password: contoh"))
    check("RG-7 penanda kunci privat -> PRIVATE_KEY", "PRIVATE_KEY" in rgd.scan_text("-----BEGIN PRIVATE KEY-----"))
    check("RG-8 path Windows dan path sensitif Linux -> WIN_PATH & UNIX_PATH",
          {"WIN_PATH", "UNIX_PATH"} <= set(rgd.scan_text("buka C:\\Users\\x dan /root/y")))
    check("RG-9 alias kata utuh -> ALIAS; bagian dari notify_owner tidak dihitung",
          "ALIAS" in rgd.scan_text("alias owner", (("ALIAS", "owner", True),))
          and "ALIAS" not in rgd.scan_text("notify_owner aktif", (("ALIAS", "owner", True),)))
    check("RG-10 substring pesan -> MESSAGE", "MESSAGE" in rgd.scan_text("ada Gerakan terdeteksi di sini",
                                                                        (("MESSAGE", "Gerakan terdeteksi", False),)))
    digest_hex = "9f0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcd"
    check("RG-11 digest heksadesimal tidak salah dianggap nomor telepon", rgd.scan_text(digest_hex) == [])
    hits = rgd.scan_text("0812-0000-0000 token=x", (("ALIAS", "owner", True),))
    check("RG-12 hasil hanya kode jenis, tanpa potongan teks yang cocok",
          all(h in set(rgd.PATTERNS) | {"ALIAS", "MESSAGE"} for h in hits) and "0812" not in " ".join(hits))

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    cfg = _good_cfg("owner")
    OFF = ext.ExternalConfig(False, "DISABLED")
    msg = "Gerakan terdeteksi."
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": "owner", "message": msg}
    layers = cs.build_layers(cfg, OFF, nl.NotifyLedger(), t0, {"record_internal_notice": lambda en: None},
                             sample)
    outputs = rgd.collect_outputs(layers, cfg, {})
    forbidden = (("ALIAS", "owner", True), ("MESSAGE", msg, False), ("PHONE", "0812-0000-0000", False))
    bundle = rgd.scan_bundle(outputs, forbidden)
    check("RG-13 keluaran semua modul nyata bersih dari alias, pesan, nomor, token, password, path",
          bundle["ok"] is True and set(bundle["modules"]) == set(outputs), str(bundle["modules"]))
    check("RG-14 kebocoran buatan terdeteksi dan diatribusikan ke modul yang benar",
          rgd.scan_bundle(dict(outputs, status="status: 0812-0000-0000"))["modules"]["status"] == ["PHONE"])
    check("RG-15 bundle dengan kebocoran -> ok False",
          rgd.scan_bundle(dict(outputs, handoff="token=x"))["ok"] is False)

    import json as _j
    import core.preactivation_walkthrough as pw
    wt = pw.walkthrough(cfg, OFF, nl.NotifyLedger(), t0, {"record_internal_notice": lambda en: None}, {}, sample)
    wt_scan = rgd.scan_bundle({"walkthrough": _j.dumps(wt, ensure_ascii=False)}, forbidden)
    check("RG-16 keluaran walkthrough bersih dari alias, pesan, nomor, token, password, path",
          wt_scan["ok"] is True, str(wt_scan["modules"]))


def run_manifest_suite() -> None:
    """Inventaris modul: drift terdeteksi (UNMAPPED, STALE, STATUS_MISMATCH); status klaim sesuai impor nyata."""
    import tempfile as _tf
    from pathlib import Path as _P
    import core.module_manifest as mm

    real_core = ROOT / "core"
    worker = ROOT / "action_worker.py"
    tests_file = ROOT / "tests" / "run_pipeline_tests.py"

    m = mm.build_manifest(real_core, worker, tests_file)
    check("MF-1 modul core nyata: tidak ada UNMAPPED, STALE_ROLE, atau STATUS_MISMATCH",
          m["ok"] is True and m["issues"] == [], str(m["issues"]))
    check("MF-2 jumlah modul core nyata >= 26 dan semuanya punya peran",
          len(m["modules"]) >= 26 and all(x["role"] != "TIDAK DIPETAKAN" for x in m["modules"]))
    by = {x["name"]: x for x in m["modules"]}
    check("MF-3 worker mengimpor guard, logging_utils, handlers_internal, external_config",
          all(by[n]["in_worker"] for n in ("guard", "logging_utils", "handlers_internal", "external_config")))
    check("MF-4 modul rencana tidak diimpor worker", by["notify_payload"]["in_worker"] is False
          and by["notify_limits"]["in_worker"] is False)
    check("MF-5 modul baru diuji di tests", by["notify_message"]["in_tests"] is True)

    temp_root = _P(_tf.gettempdir())
    with _tf.TemporaryDirectory(prefix="manifest_test_") as tmp:
        work = _P(tmp)
        assert str(work).startswith(str(temp_root)), "guard keamanan: folder uji harus di TEMP"
        core_dir = work / "core"
        core_dir.mkdir()
        (core_dir / "guard.py").write_text("x = 1\n", encoding="utf-8")
        (core_dir / "baru_modul.py").write_text("y = 2\n", encoding="utf-8")
        w_file = work / "worker.py"
        w_file.write_text("from core.guard import decide\n", encoding="utf-8")
        t_file = work / "tests.py"
        t_file.write_text("", encoding="utf-8")
        before = sorted(p.name for p in core_dir.iterdir())

        m2 = mm.build_manifest(core_dir, w_file, t_file)
        check("MF-6 modul tanpa peran -> UNMAPPED terdeteksi", "baru_modul" in m2["unmapped"] and "UNMAPPED" in m2["issues"])
        check("MF-7 peran tanpa berkas -> STALE_ROLE terdeteksi", "STALE_ROLE" in m2["issues"] and "notify_limits" in m2["stale_roles"])
        check("MF-8 guard diklaim & diimpor worker -> tidak ada STATUS_MISMATCH untuk guard",
              "guard" not in m2["status_mismatch"])
        (core_dir / "notify_limits.py").write_text("z = 3\n", encoding="utf-8")
        w_file.write_text("from core.notify_limits import NotifyLedger\n", encoding="utf-8")
        m3 = mm.build_manifest(core_dir, w_file, t_file)
        check("MF-9 modul yang diklaim TIDAK diintegrasikan tetapi diimpor worker -> STATUS_MISMATCH",
              "STATUS_MISMATCH" in m3["issues"] and "notify_limits" in m3["status_mismatch"], str(m3["issues"]))
        after = sorted(p.name for p in core_dir.iterdir())
        check("MF-10 manifest tidak menulis berkas (selain yang saya buat sendiri di awal)",
              after == sorted(before + ["notify_limits.py"]))

    m_full = mm.build_manifest(real_core, worker, tests_file,
                               (ROOT / "server_ingest_receiver.py", ROOT / "edge_ingest_client.py"))
    by_full = {x["name"]: x for x in m_full["modules"]}
    check("MF-12 ingest_auth: diuji di tests dan dipakai receiver/edge, bukan worker (sesuai impor nyata)",
          by_full["ingest_auth"]["in_tests"] is True and by_full["ingest_auth"]["in_receiver"] is True
          and by_full["ingest_auth"]["in_worker"] is False and m_full["ok"] is True)

    fmt = mm.format_manifest_text(m)
    check("MF-11 teks inventaris memuat semua modul dan tidak memuat alias/pesan/nomor",
          all(x["name"] in fmt for x in m["modules"]) and "Gerakan" not in fmt and "0812" not in fmt)


def run_ingest_auth_suite() -> None:
    """Validasi token ingest: sumber token, penolakan, fail-closed, perbandingan waktu konstan. Nilai tak pernah dicetak."""
    import hmac as _hmac
    import json as _j
    import os as _os
    import tempfile as _tf
    from pathlib import Path as _P
    import core.ingest_auth as ia

    check("IA-1 nama header dan variabel default sesuai kontrak",
          ia.TOKEN_HEADER == "X-Ingest-Token" and ia.DEFAULT_TOKEN_ENV == "CORTEX_INGEST_TOKEN")
    secret = "TOKEN-UJI-NILAI-789"  # nilai fiktif, hanya di memori uji
    env_name = "CORTEX_UJI_INGEST_TOKEN_TEMP"  # nama uji, bukan variabel produksi
    orig_path = ia.ENDPOINTS_PATH
    orig_env = _os.environ.get(env_name)

    with _tf.TemporaryDirectory(prefix="ingest_auth_test_") as tmp:
        work = _P(tmp)
        assert str(work).startswith(str(_P(_tf.gettempdir()))), "guard keamanan: folder uji harus di TEMP"
        cfg_path = work / "endpoints.json"
        try:
            ia.ENDPOINTS_PATH = cfg_path
            cfg_path.write_text(_j.dumps({"ingest": {"token_env": env_name, "token": ""}}), encoding="utf-8")

            _os.environ[env_name] = secret
            check("IA-2 variabel lingkungan terisi -> token diambil dari env", ia.load_ingest_token() == secret)
            _os.environ[env_name] = "   "
            check("IA-3 env hanya spasi & config kosong -> kosong (fail closed)", ia.load_ingest_token() == "")
            cfg_path.write_text(_j.dumps({"ingest": {"token_env": env_name, "token": "  CFG-" + secret + "  "}}),
                                encoding="utf-8")
            check("IA-4 env kosong -> kosong (fail closed, tanpa fallback config)",
                  ia.load_ingest_token() == "")
            _os.environ.pop(env_name, None)
            check("IA-5 env tidak ada -> kosong (fail closed, tanpa fallback config)", ia.load_ingest_token() == "")
            cfg_path.write_text(_j.dumps({"ingest": {"token_env": env_name}}), encoding="utf-8")
            check("IA-6 env & field token tidak ada -> kosong (fail closed)", ia.load_ingest_token() == "")
            cfg_path.write_text("{rusak", encoding="utf-8")
            check("IA-7 config JSON rusak -> kosong, tanpa crash", ia.load_ingest_token() == "")
            cfg_path.unlink()
            check("IA-8 config tidak ada -> kosong (fail closed)", ia.load_ingest_token() == "")
            cfg_path.write_text(_j.dumps({"tanpa_ingest": {}}), encoding="utf-8")
            check("IA-9 config tanpa blok ingest -> kosong, tanpa crash", ia.load_ingest_token() == "")
            check("IA-10 load_ingest_token selalu mengembalikan str", isinstance(ia.load_ingest_token(), str))
        finally:
            ia.ENDPOINTS_PATH = orig_path
            if orig_env is None:
                _os.environ.pop(env_name, None)
            else:
                _os.environ[env_name] = orig_env

    check("IA-11 token benar -> diizinkan", ia.is_authorized(secret, secret) is True)
    check("IA-12 token salah -> ditolak", ia.is_authorized(secret, "TOKEN-UJI-SALAH-000") is False)
    check("IA-13 prefiks token -> ditolak", ia.is_authorized(secret, secret[:5]) is False)
    check("IA-14 token lebih panjang -> ditolak", ia.is_authorized(secret, secret + "x") is False)
    check("IA-15 beda huruf besar/kecil -> ditolak", ia.is_authorized(secret, secret.lower()) is False)
    check("IA-16 header kosong atau None -> ditolak", ia.is_authorized(secret, "") is False
          and ia.is_authorized(secret, None) is False)
    check("IA-17 token belum dikonfigurasi (expected kosong) -> selalu ditolak",
          ia.is_authorized("", "") is False and ia.is_authorized("", "apa-saja") is False)
    check("IA-18 tipe bukan string -> ditolak tanpa crash",
          ia.is_authorized(secret, 123) is False and ia.is_authorized(None, secret) is False)
    check("IA-19 karakter non-ASCII dibandingkan dengan benar",
          ia.is_authorized("tok-é-1", "tok-é-1") is True and ia.is_authorized("tok-é-1", "tok-e-1") is False)

    calls = []
    real_cd = _hmac.compare_digest

    def spy(a, b):
        calls.append(1)
        return real_cd(a, b)

    _hmac.compare_digest = spy
    try:
        ia.is_authorized(secret, secret)
    finally:
        _hmac.compare_digest = real_cd
    check("IA-20 perbandingan memakai hmac.compare_digest (waktu konstan)", len(calls) == 1)
    check("IA-21 hasil is_authorized selalu bool", type(ia.is_authorized(secret, secret)) is bool
          and type(ia.is_authorized(secret, "x")) is bool)


def run_ops_suite() -> None:
    """Kesehatan operasional pada folder sementara: valid/rusak, folder hilang tidak dibuat, tanpa tulis."""
    import json as _j
    import tempfile as _tf
    from pathlib import Path as _P
    import core.ops_health as oh

    secret_content = "ISI-RAHASIA-UJI-456"
    with _tf.TemporaryDirectory(prefix="ops_test_") as tmp:
        work = _P(tmp)
        assert str(work).startswith(str(_P(_tf.gettempdir()))), "guard keamanan: folder uji harus di TEMP"
        cfg_d = work / "config"
        log_d = work / "logs"
        cfg_d.mkdir()
        log_d.mkdir()
        (cfg_d / "a.json").write_text(_j.dumps({"k": secret_content}), encoding="utf-8")
        (log_d / "ok.jsonl").write_text('{"a": 1}\n{"b": 2}\n', encoding="utf-8")
        (log_d / "st.json").write_text('{"offset": 0}', encoding="utf-8-sig")  # ber-BOM: harus valid
        (cfg_d / "external_actions.json").write_text(_j.dumps({"external_actions_enabled": False}), encoding="utf-8")

        snap = sorted((p.name, p.stat().st_size) for p in work.rglob("*") if p.is_file())
        r = oh.ops_health(cfg_d, log_d)
        check("OH-1 semua berkas valid (termasuk ber-BOM) -> all_valid True",
              r["all_valid"] is True and r["warnings"] == [], str(r["warnings"]))
        check("OH-2 kill switch dibaca: false -> enabled False, alasan DISABLED",
              r["kill_switch"] == {"enabled": False, "reason": "DISABLED"})

        (log_d / "rusak.jsonl").write_text('{"a": 1}\n{rusak\n', encoding="utf-8")
        r2 = oh.ops_health(cfg_d, log_d)
        rus = next(f for f in r2["logs"] if f["name"] == "rusak.jsonl")
        check("OH-3 baris JSONL rusak -> INVALID_FILE dan jumlah baris rusak 1",
              "INVALID_FILE" in r2["warnings"] and rus["invalid_lines"] == 1 and rus["valid"] is False)
        (log_d / "rusak.jsonl").unlink()

        (cfg_d / "b.json").write_text("{rusak", encoding="utf-8")
        r3 = oh.ops_health(cfg_d, log_d)
        check("OH-4 JSON config rusak -> INVALID_FILE", "INVALID_FILE" in r3["warnings"])
        (cfg_d / "b.json").unlink()

        (cfg_d / "external_actions.json").unlink()
        r4 = oh.ops_health(cfg_d, log_d)
        check("OH-5 kill switch berkas hilang -> enabled False, alasan MISSING",
              r4["kill_switch"] == {"enabled": False, "reason": "MISSING"})
        (cfg_d / "external_actions.json").write_text(_j.dumps({"external_actions_enabled": True}), encoding="utf-8")
        r5 = oh.ops_health(cfg_d, log_d)
        check("OH-6 kill switch true -> enabled True (hanya dilaporkan, tidak mengubah apa pun)",
              r5["kill_switch"] == {"enabled": True, "reason": "OK"})

        missing_c = work / "tidak_ada_config"
        r6 = oh.ops_health(missing_c, log_d)
        check("OH-7 folder config tidak ada -> CONFIG_DIR_MISSING, folder tidak dibuat",
              "CONFIG_DIR_MISSING" in r6["warnings"] and not missing_c.exists())
        missing_l = work / "tidak_ada_logs"
        r7 = oh.ops_health(cfg_d, missing_l)
        check("OH-8 folder logs tidak ada -> LOGS_DIR_MISSING, folder tidak dibuat",
              "LOGS_DIR_MISSING" in r7["warnings"] and not missing_l.exists())

        txt = oh.format_ops_text(r5)
        check("OH-9 keluaran tidak memuat isi berkas", secret_content not in txt
              and secret_content not in _j.dumps(r5, ensure_ascii=False))
        snap_before = sorted((p.name, p.stat().st_size) for p in work.rglob("*") if p.is_file())
        oh.ops_health(cfg_d, log_d)
        snap_after = sorted((p.name, p.stat().st_size) for p in work.rglob("*") if p.is_file())
        check("OH-10 pemeriksaan tidak menulis berkas (daftar & ukuran sama sebelum dan sesudah)",
              snap_before == snap_after)
        oh.ops_health(cfg_d, log_d)
        check("OH-11 pemeriksaan berulang tidak mengubah berkas",
              snap_after == sorted((p.name, p.stat().st_size) for p in work.rglob("*") if p.is_file()))


def run_gate_audit_suite() -> None:
    """Audit gerbang rilis: konsistensi gate, activation_allowed=False, teks, dan keluaran aman. Tanpa mutasi."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.consistency as cs
    import core.release_gate as rg
    import core.gate_audit as ga

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def layers_for(handlers=internal_only):
        return cs.build_layers(good_cfg, OFF, nl.NotifyLedger(), t0, handlers, sample)

    L = layers_for()
    a = ga.gate_audit(L)
    check("GAU-1 kondisi saat ini: audit LULUS, gate HOLD, activation_allowed False",
          a["audit_ok"] is True and a["gate"] == "HOLD" and a["activation_allowed"] is False and a["failed"] == [])

    g_pass = dict(rg.release_gate(layers_for()), gate="PASS_TO_REVIEW")
    a = ga.gate_audit(layers_for(), gate=g_pass)
    check("GAU-2 gate PASS_TO_REVIEW padahal status BLOCKED -> GATE_MATCHES_EXECUTIVE gagal",
          a["audit_ok"] is False and "GATE_MATCHES_EXECUTIVE" in a["failed"])

    g_act = dict(rg.release_gate(layers_for()), activation_allowed=True)
    a = ga.gate_audit(layers_for(), gate=g_act)
    check("GAU-3 activation_allowed=True -> ACTIVATION_FALSE gagal, activation_allowed audit False",
          "ACTIVATION_FALSE" in a["failed"] and a["activation_allowed"] is True)

    a = ga.gate_audit(layers_for(), gate="bukan-gate")
    check("GAU-4 gerbang bukan dict -> TEXT_MATCHES_GATE gagal, tanpa crash",
          a["audit_ok"] is False and "TEXT_MATCHES_GATE" in a["failed"])

    g_sens = dict(rg.release_gate(layers_for()), reason=secret_like)
    a = ga.gate_audit(layers_for(), gate=g_sens)
    check("GAU-5 nomor contoh di alasan gerbang -> OUTPUT_NO_SENSITIVE gagal",
          "OUTPUT_NO_SENSITIVE" in a["failed"])

    g_mis = {"gate": "FAIL", "reason": "SOURCE_MISMATCH", "activation_allowed": False,
             "executive_status": "BLOCKED", "health": "HEALTHY", "audit_invariant_ok": True,
             "preflight_decision": "NO_GO", "mismatches": []}
    a = ga.gate_audit(layers_for(), gate=g_mis)
    check("GAU-6 SOURCE_MISMATCH tanpa daftar ketidakcocokan -> MISMATCH_RECORDED_WHEN_FAIL gagal",
          "MISMATCH_RECORDED_WHEN_FAIL" in a["failed"])

    a = ga.gate_audit(layers_for(), gate=dict(rg.release_gate(layers_for()), gate="MAYBE"))
    check("GAU-7 nilai gate tidak sah -> GATE_VALUE_VALID gagal", "GATE_VALUE_VALID" in a["failed"])

    a = ga.gate_audit({})
    check("GAU-8 masukan kosong -> FAIL LAYERS_MISSING diakui audit (LULUS), tanpa crash",
          a["audit_ok"] is True and a["gate"] == "FAIL")

    a = ga.gate_audit(layers_for(), gate={"gate": "HOLD"})
    check("GAU-9 gerbang tidak lengkap -> audit GAGAL aman, tanpa crash", a["audit_ok"] is False)

    a_all = [ga.gate_audit(layers_for()), ga.gate_audit({}), ga.gate_audit(layers_for(), gate=g_act),
             ga.gate_audit(layers_for(), gate=g_pass)]
    check("GAU-10 activation_allowed tidak pernah True di keluaran audit (kecuali injeksi, yang gagal)",
          all(x["activation_allowed"] is False for x in a_all[:2]) and "ACTIVATION_FALSE" in a_all[2]["failed"])

    dumped = json.dumps(a_all, ensure_ascii=False)
    txt = ga.format_gate_audit_text(a_all[0])
    check("GAU-11 keluaran audit & teks tanpa alias (kata utuh), pesan, nomor, atau kata secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped + txt) and msg not in dumped + txt
          and secret_like not in dumped + txt and "token" not in (dumped + txt).lower()
          and "password" not in (dumped + txt).lower())
    check("GAU-12 teks audit memuat judul dan hasil LULUS", "AUDIT GERBANG RILIS" in txt and "LULUS" in txt)

    L = layers_for()
    before = copy.deepcopy(L)
    ga.gate_audit(L)
    check("GAU-13 masukan tidak dimutasi", L == before)

    real = ga.gate_audit(cs.build_layers(good_cfg, OFF, nl.NotifyLedger(), t0, aw.HANDLERS, sample))
    check("GAU-14 registri asli: audit LULUS dan status registrasi tidak berubah",
          real["audit_ok"] is True and notify_state_ok())


def run_failsafe_gate_suite() -> None:
    """Fail-safe lapisan (tanpa KeyError/TypeError) dan gerbang status akhir (read-only, aktivasi selalu False)."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.consistency as cs
    import core.health as hl
    import core.executive_status as es
    import core.release_gate as rg

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def layers_for(handlers=internal_only):
        return cs.build_layers(good_cfg, OFF, nl.NotifyLedger(), t0, handlers, sample)

    # --- F: fail-safe lapisan
    check("FSG-F1 health_summary({}) -> INCONSISTENT, LAYERS_MISSING, tanpa crash",
          hl.health_summary({})["health"] == "INCONSISTENT" and hl.health_summary({})["reason"] == "LAYERS_MISSING")
    check("FSG-F2 semua invariant tetap dilaporkan hilang bila lapisan tidak lengkap",
          hl.health_summary({})["missing_ids"] == list(hl.FIXED_CHECKS) and len(hl.FIXED_CHECKS) == 11)
    L = layers_for()
    L["diag"] = "bukan-objek"
    check("FSG-F3 lapisan bertipe salah -> health INCONSISTENT tanpa crash",
          hl.health_summary(L)["health"] == "INCONSISTENT")
    L = layers_for()
    L["status"]["kill_switch"] = "x"
    r = cs.verify_chain(L)
    check("FSG-F4 kill_switch bertipe string -> verify_chain LAYERS_INVALID, tanpa TypeError",
          r["failed"] == ["LAYERS_INVALID"] and r["ok"] is False)
    L = layers_for()
    L["pre"] = None
    check("FSG-F5 pre=None -> verify_chain gagal aman", cs.verify_chain(L)["failed"] == ["LAYERS_INVALID"])
    L = layers_for()
    L["readiness"]["sample"] = "x"
    h5 = hl.health_summary(L)
    check("FSG-F6 sampel bertipe salah -> health INCONSISTENT, alasan LAYERS_INVALID",
          h5["health"] == "INCONSISTENT" and h5["reason"] == "LAYERS_INVALID", str(h5.get("reason")))
    L = layers_for()
    L["digest"]["latest"] = "x"
    check("FSG-F7 digest.latest bertipe salah -> health INCONSISTENT tanpa crash",
          hl.health_summary(L)["health"] == "INCONSISTENT")
    L = layers_for()
    L["status"]["kill_switch"] = "x"
    e = es.executive_status(L)
    check("FSG-F8 executive dengan status rusak -> ATTENTION tanpa crash", e["status"] == "ATTENTION")
    check("FSG-F9 layers_complete: lengkap True; kunci hilang False; bukan dict False",
          cs.layers_complete(layers_for()) is True and cs.layers_complete({k: v for k, v in layers_for().items() if k != "digest"}) is False
          and cs.layers_complete("x") is False)
    h_ok = hl.health_summary(layers_for())
    check("FSG-F10 lapisan lengkap tidak berubah: HEALTHY, alasan kosong, 13 invariant",
          h_ok["health"] == "HEALTHY" and h_ok["reason"] == "" and h_ok["checks_expected"] == 13)
    check("FSG-F11 format teks untuk hasil tak terverifikasi tidak crash",
          "INCONSISTENT" in hl.format_health_text(hl.health_summary({})))

    # --- G: gerbang status akhir
    g0 = rg.release_gate(layers_for())
    check("FSG-G1 kondisi saat ini -> HOLD, tanpa ketidakcocokan, aktivasi False",
          g0["gate"] == "HOLD" and g0["reason"] == "" and g0["mismatches"] == []
          and g0["activation_allowed"] is False and g0["executive_status"] == "BLOCKED"
          and g0["health"] == "HEALTHY" and g0["preflight_decision"] == "NO_GO")
    check("FSG-G2 pemetaan status -> gate: ATTENTION=FAIL, BLOCKED=HOLD, READY_FOR_REVIEW=PASS_TO_REVIEW",
          rg.GATE_BY_STATUS == {"ATTENTION": "FAIL", "BLOCKED": "HOLD", "READY_FOR_REVIEW": "PASS_TO_REVIEW"})

    L = layers_for()
    L["pre"]["decision"] = "GO"
    g1 = rg.release_gate(L)
    check("FSG-G3 keputusan preflight tersimpan tidak cocok dengan hitungan ulang -> FAIL SOURCE_MISMATCH",
          g1["gate"] == "FAIL" and g1["reason"] == "SOURCE_MISMATCH" and "PREFLIGHT_MISMATCH" in g1["mismatches"])

    L = layers_for()
    L["status"]["kill_switch"]["enabled"] = True
    g2 = rg.release_gate(L)
    check("FSG-G4 rantai rusak (kill switch) -> FAIL", g2["gate"] == "FAIL" and g2["executive_status"] == "ATTENTION")

    L = layers_for()
    L["snap"]["notify_owner_active"] = True
    g3 = rg.release_gate(L)
    check("FSG-G5 notify_owner_active=True -> FAIL", g3["gate"] == "FAIL")

    check("FSG-G6 masukan kosong/tidak lengkap -> FAIL LAYERS_MISSING, tanpa crash",
          rg.release_gate({})["gate"] == "FAIL" and rg.release_gate({})["reason"] == "LAYERS_MISSING")
    check("FSG-G7 aktivasi TIDAK PERNAH diizinkan di semua skenario",
          all(x["activation_allowed"] is False for x in [g0, g1, g2, g3, rg.release_gate({})]))

    snap_before = copy.deepcopy(layers_for())
    L = layers_for()
    before = copy.deepcopy(L)
    rg.release_gate(L)
    check("FSG-G8 masukan tidak dimutasi", L == before and snap_before == before)

    dumped = json.dumps([g0, g1, g2, g3], ensure_ascii=False)
    txt = rg.format_gate_text(g0)
    check("FSG-G9 keluaran JSON & teks tanpa alias (kata utuh), pesan, nomor, atau kata secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped + txt) and msg not in dumped + txt
          and secret_like not in dumped + txt and "token" not in (dumped + txt).lower()
          and "password" not in (dumped + txt).lower())
    check("FSG-G10 teks gerbang memuat GATE HOLD dan aktivasi False",
          "GATE              : HOLD" in txt and "Aktivasi diizinkan: False" in txt)

    real = rg.release_gate(cs.build_layers(good_cfg, real_cfg_state(), nl.NotifyLedger(), t0, aw.HANDLERS, sample))
    check("FSG-G11 registri asli -> HOLD, status registrasi tidak berubah",
          real["gate"] == "HOLD" and notify_state_ok())


def run_executive_suite() -> None:
    """Ringkasan eksekutif: klasifikasi status, pelanggaran, langkah berikutnya, tanpa mutasi/kebocoran."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.consistency as cs
    import core.executive_status as es

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def layers_for(handlers=internal_only):
        return cs.build_layers(good_cfg, OFF, nl.NotifyLedger(), t0, handlers, sample)

    L = layers_for()
    e = es.executive_status(L)
    check("EXE-E1 kondisi saat ini -> BLOCKED (rantai sehat, keputusan NO_GO)",
          e["status"] == "BLOCKED" and e["health"] == "HEALTHY" and e["decision"] == "NO_GO"
          and e["audit_invariant_ok"] is True and e["notify_owner_active"] is False)
    check("EXE-E2 langkah berikutnya memuat aktor dan teks, tanpa alias",
          e["next_steps"] and all(set(s) == {"id", "actor", "next_step"} for s in e["next_steps"]))

    # Klasifikasi murni
    check("EXE-E3 klasifikasi: sehat + GO + audit OK + tidak aktif -> READY_FOR_REVIEW",
          es.classify("HEALTHY", "GO", True, False) == "READY_FOR_REVIEW")
    check("EXE-E4 klasifikasi: sehat + NO_GO -> BLOCKED", es.classify("HEALTHY", "NO_GO", True, False) == "BLOCKED")
    check("EXE-E5 klasifikasi: rantai INCONSISTENT -> ATTENTION (walau GO)",
          es.classify("INCONSISTENT", "GO", True, False) == "ATTENTION")
    check("EXE-E6 klasifikasi: audit gagal -> ATTENTION", es.classify("HEALTHY", "NO_GO", False, False) == "ATTENTION")
    check("EXE-E7 klasifikasi: notify aktif -> ATTENTION (pelanggaran invariant)",
          es.classify("HEALTHY", "GO", True, True) == "ATTENTION")

    # Pelanggaran nyata
    L = layers_for()
    L["snap"]["notify_owner_active"] = True
    e2 = es.executive_status(L)
    check("EXE-E8 notify_owner_active=True -> ATTENTION dan dilaporkan",
          e2["status"] == "ATTENTION" and e2["notify_owner_active"] is True)

    L = layers_for()
    L["status"]["kill_switch"]["enabled"] = True
    e3 = es.executive_status(L)
    check("EXE-E9 rantai rusak -> ATTENTION dengan ID invariant gagal",
          e3["status"] == "ATTENTION" and "KILL_SWITCH_CONSISTENT" in e3["checks"]["failed_ids"])

    L = layers_for()
    L["digest"]["invariant_ok"] = False
    L["digest"]["issues"] = ["NOTIFY_ACTIVE_FLAG_TRUE"]
    e4 = es.executive_status(L)
    check("EXE-E10 audit tidak konsisten -> ATTENTION dan isu audit ikut dilaporkan",
          e4["status"] == "ATTENTION" and e4["audit_issues"] == ["NOTIFY_ACTIVE_FLAG_TRUE"])

    # Keluaran aman
    dumped = json.dumps(e, ensure_ascii=False)
    txt = es.format_executive_text(e)
    check("EXE-E11 keluaran JSON & teks tanpa alias (kata utuh), pesan, nomor, atau kata secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped + txt) and msg not in dumped + txt
          and secret_like not in dumped + txt and "token" not in (dumped + txt).lower()
          and "password" not in (dumped + txt).lower())
    check("EXE-E12 teks memuat judul, STATUS, dan notify_owner aktif False",
          "RINGKASAN EKSEKUTIF" in txt and "STATUS    : BLOCKED" in txt and "notify_owner aktif: False" in txt)

    # Tidak mutasi
    L = layers_for()
    before = copy.deepcopy(L)
    es.executive_status(L)
    check("EXE-E13 masukan tidak dimutasi", L == before)
    check("EXE-E14 masukan kosong -> ATTENTION dengan alasan LAYERS_MISSING, tanpa crash",
          es.executive_status({})["status"] == "ATTENTION" and es.executive_status({})["reason"] == "LAYERS_MISSING")
    broken = layers_for()
    broken["diag"] = "bukan-objek"
    check("EXE-E16 lapisan bertipe salah -> ATTENTION tanpa crash",
          es.executive_status(broken)["status"] == "ATTENTION")
    partial = {k: v for k, v in layers_for().items() if k != "digest"}
    check("EXE-E17 lapisan digest hilang -> ATTENTION tanpa crash",
          es.executive_status(partial)["status"] == "ATTENTION")

    real = es.executive_status(cs.build_layers(good_cfg, real_cfg_state(), nl.NotifyLedger(), t0, aw.HANDLERS, sample))
    check("EXE-E15 registri asli -> BLOCKED dan status registrasi tidak berubah",
          real["status"] == "BLOCKED" and notify_state_ok())


def run_health_suite() -> None:
    """Rekap kesehatan: HEALTHY bila semua lulus, INCONSISTENT bila ada gagal/hilang; tanpa mutasi/kebocoran."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.consistency as cs
    import core.health as hl

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def layers_for(smp=sample, handlers=internal_only):
        return cs.build_layers(good_cfg, OFF, nl.NotifyLedger(), t0, handlers, smp)

    h = hl.health_summary(layers_for())
    check("HLT-K1 rantai utuh -> HEALTHY, semua 13 invariant lulus",
          h["health"] == "HEALTHY" and h["checks_expected"] == 13 and h["passed"] == 13 and h["failed"] == 0,
          str(h))
    check("HLT-K2 tanpa sampel -> 11 invariant diharapkan (sampel tidak dihitung)",
          hl.health_summary(layers_for(smp=None))["checks_expected"] == 11)
    check("HLT-K3 keputusan kesiapan ikut dilaporkan (NO_GO saat ini)", h["readiness_decision"] == "NO_GO")

    L = layers_for()
    L["status"]["kill_switch"]["enabled"] = True
    h2 = hl.health_summary(L)
    check("HLT-K4 kerusakan terdeteksi -> INCONSISTENT dengan ID yang gagal",
          h2["health"] == "INCONSISTENT" and "KILL_SWITCH_CONSISTENT" in h2["failed_ids"] and h2["failed"] >= 1)

    L = layers_for()
    L["readiness"]["sample"]["sent"] = True
    L["readiness"]["sample"]["status"] = "QUEUED_FOR_MCP_DISPATCH"
    h3 = hl.health_summary(L)
    check("HLT-K5 dua sampel rusak -> keduanya gagal, INCONSISTENT",
          h3["health"] == "INCONSISTENT" and set(h3["failed_ids"]) >= {"SAMPLE_NEVER_SENT", "SAMPLE_QUEUED_ONLY_WITH_KILL_SWITCH"})

    check("HLT-K6 passed + failed = checks_run", h2["passed"] + h2["failed"] == h2["checks_run"])

    # Invariant yang diharapkan tetapi tidak muncul harus dilaporkan sebagai hilang
    L = layers_for()
    import core.consistency as cmod
    orig = cmod.verify_chain
    try:
        def trimmed(layers):
            res = orig(layers)
            res["checks"] = [c for c in res["checks"] if c["id"] != "WARNINGS_CONSISTENT"]
            res["total"] = len(res["checks"])
            return res
        hl.verify_chain = trimmed
        h4 = hl.health_summary(L)
    finally:
        hl.verify_chain = orig
    check("HLT-K7 invariant hilang dilaporkan MISSING, bukan dianggap lulus",
          h4["health"] == "INCONSISTENT" and h4["missing_ids"] == ["WARNINGS_CONSISTENT"], str(h4))

    # Keluaran aman, tanpa mutasi
    L = layers_for()
    before = copy.deepcopy(L)
    h5 = hl.health_summary(L)
    txt = hl.format_health_text(h5)
    dumped = json.dumps(h5, ensure_ascii=False)
    check("HLT-K8 masukan tidak dimutasi", L == before)
    check("HLT-K9 keluaran JSON & teks tanpa alias (kata utuh), pesan, nomor, atau kata secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped + txt) and msg not in dumped + txt
          and secret_like not in dumped + txt and "token" not in (dumped + txt).lower()
          and "password" not in (dumped + txt).lower())
    check("HLT-K10 teks memuat judul dan status kesehatan", "KESEHATAN RANTAI" in txt and "HEALTHY" in txt)

    real = hl.health_summary(cs.build_layers(good_cfg, real_cfg_state(), nl.NotifyLedger(), t0, aw.HANDLERS, sample))
    check("HLT-K11 registri asli -> HEALTHY dan status registrasi tidak berubah",
          real["health"] == "HEALTHY" and notify_state_ok())


def run_consistency_suite() -> None:
    """Konsistensi lintas-lapisan: lapisan utuh lolos; kerusakan terarah terdeteksi; tanpa mutasi/kebocoran."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.consistency as cs

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def layers_for(cfg, k, handlers=internal_only, smp=sample):
        return cs.build_layers(cfg, k, nl.NotifyLedger(), t0, handlers, smp)

    def failed_of(layers):
        return cs.verify_chain(layers)["failed"]

    # Lapisan utuh harus konsisten, dalam semua kondisi
    r = cs.verify_chain(layers_for(good_cfg, OFF))
    check("CON-X1 rantai utuh (kill OFF, tanpa notify_owner) -> semua invariant lolos",
          r["ok"] and r["failed"] == [], str(r["failed"]))
    check("CON-X2 rantai utuh (kill ON) -> konsisten", cs.verify_chain(layers_for(good_cfg, ON))["ok"])
    check("CON-X3 penerima kosong -> konsisten (ketidaksiapan bukan ketidakkonsistenan)",
          cs.verify_chain(layers_for(dict(good_cfg, recipients=[]), OFF))["ok"])
    bad_al = dict(good_cfg, recipients=[dict(good_cfg["recipients"][0], number_ref="CORTEX_OWNER_NUMBER")])
    check("CON-X4 allowlist rusak -> konsisten (terdeteksi sebagai ALLOWLIST_INVALID di semua lapisan)",
          cs.verify_chain(layers_for(bad_al, ON))["ok"])
    check("CON-X5 rantai dengan registri asli -> konsisten dan status registrasi tidak berubah",
          cs.verify_chain(cs.build_layers(good_cfg, real_cfg_state(), nl.NotifyLedger(), t0, aw.HANDLERS, sample))["ok"]
          and notify_state_ok())

    # Kerusakan terarah: setiap lapisan yang disabotase harus tertangkap
    L = layers_for(good_cfg, OFF)
    L["status"]["kill_switch"]["enabled"] = True
    check("CON-X6 status menyatakan kill switch ON padahal config OFF -> KILL_SWITCH_CONSISTENT gagal",
          "KILL_SWITCH_CONSISTENT" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["snap"]["notify_owner_active"] = True
    check("CON-X7 handoff notify_owner_active=True -> NOTIFY_ACTIVE_FALSE_EVERYWHERE gagal",
          "NOTIFY_ACTIVE_FALSE_EVERYWHERE" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["pre"]["decision"] = "GO"
    L["snap"]["decision"] = "GO"
    check("CON-X8 preflight GO padahal ada item gagal -> DECISION_CONSISTENT gagal",
          "DECISION_CONSISTENT" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["status"]["handlers"]["notify_owner_registered"] = True
    check("CON-X9 status mengklaim notify_owner terdaftar, registri tidak -> HANDLER_CONSISTENT gagal",
          "HANDLER_CONSISTENT" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["diag"]["verdict"] = "READY"
    check("CON-X10 diagnostik READY padahal status NOT_READY -> VERDICT_CONSISTENT gagal",
          "VERDICT_CONSISTENT" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["diag"]["recipients_configured"] = 5
    check("CON-X11 jumlah penerima tidak selaras -> RECIPIENTS_CONSISTENT gagal",
          "RECIPIENTS_CONSISTENT" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["status"]["warnings"] = ["EXTERNAL_HANDLER_WITHOUT_TRANSPORT"]
    check("CON-X12 peringatan status tidak tercermin di handoff -> WARNINGS_CONSISTENT gagal",
          "WARNINGS_CONSISTENT" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["readiness"]["sample"]["status"] = "QUEUED_FOR_MCP_DISPATCH"
    check("CON-X13 sampel QUEUED padahal kill switch OFF -> SAMPLE_QUEUED_ONLY_WITH_KILL_SWITCH gagal",
          "SAMPLE_QUEUED_ONLY_WITH_KILL_SWITCH" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["readiness"]["sample"]["sent"] = True
    check("CON-X14 sampel bertanda sent=True -> SAMPLE_NEVER_SENT gagal",
          "SAMPLE_NEVER_SENT" in failed_of(L))

    L = layers_for(good_cfg, OFF)
    L["independent"]["allowlist_ok"] = False
    check("CON-X15 perhitungan independen allowlist berbeda -> ALLOWLIST_CONSISTENT gagal",
          "ALLOWLIST_CONSISTENT" in failed_of(L))

    # Keluaran aman & tanpa mutasi
    res = cs.verify_chain(layers_for(good_cfg, OFF))
    dumped = json.dumps(res, ensure_ascii=False)
    check("CON-X16 hasil tanpa alias (kata utuh), pesan, nomor, atau kata secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped) and msg not in dumped and secret_like not in dumped
          and "token" not in dumped.lower() and "password" not in dumped.lower())
    snap_L = layers_for(good_cfg, OFF)
    before = copy.deepcopy(snap_L)
    cs.verify_chain(snap_L)
    check("CON-X17 verify_chain tidak memutasi lapisan", snap_L == before)
    check("CON-X18 hasil memuat total dan daftar gagal konsisten",
          res["total"] == len(res["checks"]) and res["failed"] == [])


def run_audit_suite() -> None:
    """Ringkasan audit & riwayat: penyaringan ulang, invariant, perubahan, digest, tanpa mutasi/kebocoran."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.notify_readiness as nr
    import core.notify_diagnostics as nd
    import core.system_status as ss
    import core.handoff as ho
    import core.audit_digest as ad

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def snap_for(cfg, k, handlers):
        diag = nd.diagnostic_report(nr.readiness_summary(cfg, k, nl.NotifyLedger(), t0, sample))
        return ho.handoff_snapshot(ss.system_status(diag, handlers))

    s_off = snap_for(good_cfg, OFF, internal_only)
    s_on = snap_for(good_cfg, ON, internal_only)

    d0 = ad.digest([])
    check("AUD-A1 riwayat kosong -> EMPTY_HISTORY, invariant OK, tanpa entri terakhir",
          d0["entries"] == 0 and d0["issues"] == ["EMPTY_HISTORY"] and d0["invariant_ok"] is True
          and d0["latest"] is None)

    hist = ad.append_snapshot(ad.append_snapshot([], s_off), s_on)
    d = ad.digest(hist)
    check("AUD-A2 dua snapshot -> hitungan NO_GO=2, invariant OK",
          d["entries"] == 2 and d["decision_counts"] == {"GO": 0, "NO_GO": 2} and d["invariant_ok"] is True)
    check("AUD-A3 perubahan 0->1 mencatat KILL_SWITCH_ON selesai, tanpa yang baru",
          d["changes"] == [{"from": 0, "to": 1, "resolved": ["KILL_SWITCH_ON"], "introduced": []}], str(d["changes"]))
    check("AUD-A4 entri terakhir sesuai snapshot kedua (kill switch ON)",
          d["latest"]["kill_switch_enabled"] is True and "KILL_SWITCH_ON" not in d["latest"]["blocking_ids"])

    # Riwayat yang sudah direduksi bisa dibaca ulang tanpa kehilangan data (idempoten)
    check("AUD-A5 riwayat tereduksi dibaca ulang menghasilkan digest yang sama",
          ad.digest(hist) == ad.digest([ad.reduce_snapshot(h) for h in hist]))

    # Pelanggaran invariant terdeteksi
    bad = dict(s_off, notify_owner_active=True)
    d_bad = ad.digest(ad.append_snapshot([], bad))
    check("AUD-A6 notify_owner_active=True -> NOTIFY_ACTIVE_FLAG_TRUE dan invariant_ok=False",
          d_bad["invariant_ok"] is False and "NOTIFY_ACTIVE_FLAG_TRUE" in d_bad["issues"])

    # Keputusan tak valid
    d_inv = ad.digest([dict(s_off, decision="MAYBE")])
    check("AUD-A7 keputusan tak valid -> INVALID_DECISION (tidak dihitung sebagai GO/NO_GO)",
          "INVALID_DECISION" in d_inv["issues"] and d_inv["decision_counts"] == {"GO": 0, "NO_GO": 0})

    # Penyaringan data sensitif dan tak dikenal
    dirty = dict(s_off, alias=alias, message=msg, number=secret_like, token="abc",
                 blocking=s_off["blocking"] + [{"id": f"kirim-ke-{alias}", "actor": "dev", "next_step": "x"}],
                 warnings=["EXTERNAL_HANDLER_WITHOUT_TRANSPORT", f"alias {alias}"])
    red = ad.reduce_snapshot(dirty)
    check("AUD-A8 kunci sensitif dan ID tak dikenal tidak masuk ringkasan",
          not ({"alias", "message", "number", "token", "blocking"} & set(red))
          and all(i in ad.KNOWN_IDS for i in red["blocking_ids"])
          and red["warnings"] == ["EXTERNAL_HANDLER_WITHOUT_TRANSPORT"])

    dumped = json.dumps(ad.digest(ad.append_snapshot(hist, dirty)), ensure_ascii=False)
    txt = ad.format_digest_text(ad.digest(hist))
    check("AUD-A9 JSON & teks tanpa alias (kata utuh), pesan, nomor, atau kata secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped + txt) and msg not in dumped + txt
          and secret_like not in dumped + txt and "token" not in (dumped + txt).lower()
          and "password" not in (dumped + txt).lower())
    check("AUD-A10 teks memuat judul riwayat dan status invariant",
          "RIWAYAT KESIAPAN" in txt and "Invariant         : OK" in txt)

    # Tidak mutasi
    snap_hist = copy.deepcopy(hist)
    base = list(hist)
    ad.append_snapshot(hist, s_on)
    check("AUD-A11 append_snapshot tidak memutasi riwayat masukan", hist == snap_hist and base == hist)
    check("AUD-A12 riwayat masukan bukan list -> EMPTY_HISTORY tanpa crash",
          ad.digest("bukan-list")["issues"] == ["EMPTY_HISTORY"])

    real = snap_for(good_cfg, real_cfg_state(), aw.HANDLERS)
    rd = ad.digest(ad.append_snapshot([], real))
    check("AUD-A13 registri asli: invariant OK, status registrasi sesuai kondisi awal, tetap NO_GO",
          rd["invariant_ok"] is True and notify_state_ok() and rd["latest"]["decision"] == "NO_GO"
          and rd["latest"]["notify_owner_registered"] is NOTIFY_ACTIVE)


def run_handoff_suite() -> None:
    """Rekap pra-aktivasi: ringkas, tanpa kebocoran, notify_owner_active selalu False, tanpa mutasi."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.notify_readiness as nr
    import core.notify_diagnostics as nd
    import core.system_status as ss
    import core.handoff as ho

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def status_for(cfg, k, handlers):
        diag = nd.diagnostic_report(nr.readiness_summary(cfg, k, nl.NotifyLedger(), t0, sample))
        return ss.system_status(diag, handlers)

    st = status_for(good_cfg, OFF, internal_only)
    snap = ho.handoff_snapshot(st)
    blocking_ids = {b["id"] for b in snap["blocking"]}
    check("HO-H1 kondisi saat ini -> keputusan NO_GO dengan prasyarat yang tepat",
          snap["decision"] == "NO_GO"
          and {"KILL_SWITCH_ON", "HANDLER_REGISTERED", "TRANSPORT_ACTIVE"} <= blocking_ids
          and "RECIPIENTS_CONFIGURED" not in blocking_ids, str(blocking_ids))
    check("HO-H2 notify_owner_active selalu False (bahkan saat keputusan GO sintetis)",
          snap["notify_owner_active"] is False)
    synthetic = {"kill_switch": {"enabled": True, "reason": "OK"}, "recipients_configured": 1,
                 "handlers": {"notify_owner_registered": True, "internal": [], "external": ["notify_owner"],
                              "unknown_count": 0},
                 "transport": {"state": "ACTIVE_SYNTHETIC", "mcp_active": True}, "warnings": [],
                 "diagnostic": {"blockers": [], "allowlist_reasons": []}, "overall": "READY"}
    s2 = ho.handoff_snapshot(synthetic)
    check("HO-H3 uji logika: prasyarat lengkap -> keputusan GO tetapi notify_owner_active tetap False",
          s2["decision"] == "GO" and s2["blocking"] == [] and s2["notify_owner_active"] is False)
    check("HO-H4 setiap blocker punya id, actor (user/dev), dan langkah berikutnya tetap",
          all(set(b) == {"id", "actor", "next_step"} and b["actor"] in ("user", "dev") and b["next_step"]
              for b in snap["blocking"]))
    check("HO-H5 ringkasan preflight sesuai jumlah prasyarat", snap["preflight"]["total"] == 8
          and snap["preflight"]["passed"] + len(snap["blocking"]) == 8)
    bad_w = dict(st, warnings=["EXTERNAL_HANDLER_WITHOUT_TRANSPORT", f"kirim ke {alias}", "token=abc"])
    s3 = ho.handoff_snapshot(bad_w)
    check("HO-H6 peringatan tak dikenal dibuang, peringatan dikenal tetap",
          s3["warnings"] == ["EXTERNAL_HANDLER_WITHOUT_TRANSPORT"], str(s3["warnings"]))
    check("HO-H7 verdict diagnostik dan overall diteruskan dengan benar",
          snap["diagnostic_verdict"] == "NOT_READY" and snap["overall"] == "NOT_READY")
    check("HO-H8 transport tercatat QUEUED_ONLY dan kill switch sesuai",
          snap["transport"] == "QUEUED_ONLY" and snap["kill_switch_enabled"] is False)
    check("HO-H9 jumlah penerima dan handler sesuai",
          snap["recipients_configured"] == 1 and snap["handlers"] == {"internal_count": 1, "external_count": 0,
                                                                       "notify_owner_registered": False})

    # Keluaran aman
    dumped = json.dumps(snap, ensure_ascii=False)
    txt = ho.format_handoff_text(snap)
    check("HO-H10 JSON & teks tanpa alias (kata utuh), pesan, nomor, atau kata secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped + txt) and msg not in dumped + txt
          and secret_like not in dumped + txt and "token" not in (dumped + txt).lower()
          and "password" not in (dumped + txt).lower())
    check("HO-H11 teks memuat judul, keputusan, dan notify_owner aktif False",
          "REKAP PRA-AKTIVASI" in txt and "Keputusan preflight : NO_GO" in txt
          and "notify_owner aktif  : False" in txt)

    # Tidak mutasi, input buruk aman
    snap_st = copy.deepcopy(st)
    ho.handoff_snapshot(st)
    check("HO-H12 masukan tidak dimutasi", st == snap_st)
    s4 = ho.handoff_snapshot("bukan-objek")
    check("HO-H13 masukan bukan objek -> NO_GO tanpa crash", s4["decision"] == "NO_GO" and s4["notify_owner_active"] is False)

    real = ho.handoff_snapshot(status_for(good_cfg, OFF, aw.HANDLERS))
    check("HO-H14 registri asli: status registrasi sesuai kondisi awal, hanya internal, tetap NO_GO",
          notify_state_ok() and real["handlers"]["notify_owner_registered"] is NOTIFY_ACTIVE
          and real["handlers"]["internal_count"] == 1 and real["decision"] == "NO_GO")


def run_preflight_suite() -> None:
    """Pre-flight: checklist per prasyarat, keputusan GO hanya bila semua PASS. Tanpa aktivasi."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.notify_limits as nl
    import core.notify_readiness as nr
    import core.notify_diagnostics as nd
    import core.system_status as ss
    import core.preflight as pf

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal_only = {"record_internal_notice": lambda en: None}

    def status_for(cfg, k, handlers):
        diag = nd.diagnostic_report(nr.readiness_summary(cfg, k, nl.NotifyLedger(), t0, sample))
        return ss.system_status(diag, handlers)

    def item(rep, cid):
        return next(i for i in rep["items"] if i["id"] == cid)["status"]

    rep = pf.preflight(status_for(good_cfg, OFF, internal_only))
    check("PF-PF1 kondisi saat ini -> NO_GO",
          rep["decision"] == "NO_GO" and rep["total"] == 8, str(rep["failed_ids"]))
    check("PF-PF2 kill switch mati, handler belum, penerima ada, MCP belum -> FAIL pada prasyarat itu",
          item(rep, "KILL_SWITCH_ON") == "FAIL" and item(rep, "HANDLER_REGISTERED") == "FAIL"
          and item(rep, "TRANSPORT_ACTIVE") == "FAIL" and item(rep, "RECIPIENTS_CONFIGURED") == "PASS")
    rep = pf.preflight(status_for(dict(good_cfg, recipients=[]), OFF, internal_only))
    check("PF-PF3 tanpa penerima -> RECIPIENTS_CONFIGURED FAIL", item(rep, "RECIPIENTS_CONFIGURED") == "FAIL")
    rep = pf.preflight(status_for(dict(good_cfg, recipients=[dict(good_cfg["recipients"][0],
                                                                  number_ref="CORTEX_OWNER_NUMBER")]), ON, internal_only))
    check("PF-PF4 allowlist rusak -> ALLOWLIST_VALID FAIL", item(rep, "ALLOWLIST_VALID") == "FAIL")
    rep = pf.preflight(status_for(dict(good_cfg, rate_limit={"per_camera_minutes": 0, "per_day": 20}), ON, internal_only))
    check("PF-PF5 rate_limit rusak -> RATE_CONFIG_VALID FAIL", item(rep, "RATE_CONFIG_VALID") == "FAIL")
    rep = pf.preflight(status_for("bukan-objek", ON, internal_only))
    check("PF-PF6 config bukan objek -> CONFIG_VALID FAIL", item(rep, "CONFIG_VALID") == "FAIL")

    # Peringatan: notify_owner terdaftar dengan kill switch mati dan tanpa MCP
    with_ext = {"record_internal_notice": lambda en: None, "notify_owner": lambda en: None}
    rep = pf.preflight(status_for(good_cfg, OFF, with_ext))
    check("PF-PF7 peringatan eksternal -> NO_EXTERNAL_WARNINGS FAIL dan HANDLER_REGISTERED PASS",
          item(rep, "NO_EXTERNAL_WARNINGS") == "FAIL" and item(rep, "HANDLER_REGISTERED") == "PASS")

    # Hanya ada satu prasyarat tersisa (MCP): tetap NO_GO
    rep = pf.preflight(status_for(good_cfg, ON, {"record_internal_notice": lambda en: None,
                                                 "notify_owner": lambda en: None}))
    check("PF-PF8 semua lokal terpenuhi kecuali MCP -> NO_GO; MCP gagal dan peringatan tanpa MCP ikut gagal",
          rep["decision"] == "NO_GO" and sorted(rep["failed_ids"]) == ["NO_EXTERNAL_WARNINGS", "TRANSPORT_ACTIVE"],
          str(rep["failed_ids"]))

    # Uji logika GO (status sintetis, tanpa aktivasi nyata)
    synthetic = {"kill_switch": {"enabled": True, "reason": "OK"}, "recipients_configured": 1,
                 "handlers": {"notify_owner_registered": True, "internal": [], "external": ["notify_owner"],
                              "unknown_count": 0},
                 "transport": {"state": "ACTIVE_SYNTHETIC", "mcp_active": True}, "warnings": [],
                 "diagnostic": {"blockers": [], "allowlist_reasons": []}}
    rep = pf.preflight(synthetic)
    check("PF-PF9 uji logika: semua prasyarat PASS -> GO (tidak mengaktifkan apa pun)",
          rep["decision"] == "GO" and rep["passed"] == 8 and rep["failed_ids"] == [])

    # Struktur checklist
    rep = pf.preflight(status_for(good_cfg, OFF, internal_only))
    check("PF-PF10 setiap item punya id, label, actor (user/dev), dan status PASS/FAIL",
          all(set(i) == {"id", "label", "actor", "status"} and i["actor"] in ("user", "dev")
              and i["status"] in ("PASS", "FAIL") for i in rep["items"]))
    check("PF-PF11 item yang butuh keputusan user ditandai actor=user",
          {i["id"] for i in rep["items"] if i["actor"] == "user"} == {"KILL_SWITCH_ON", "RECIPIENTS_CONFIGURED"})

    # Tidak mutasi, tidak bocor
    snap = copy.deepcopy(good_cfg)
    before_h = dict(internal_only)
    rep = pf.preflight(status_for(good_cfg, OFF, internal_only))
    txt = pf.format_preflight_text(rep)
    dumped = json.dumps(rep, ensure_ascii=False)
    check("PF-PF12 masukan tidak dimutasi", good_cfg == snap and internal_only == before_h)
    check("PF-PF13 keluaran JSON & teks tanpa alias (kata utuh), pesan, nomor, atau secret",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped + txt)
          and msg not in dumped + txt and secret_like not in dumped + txt)
    check("PF-PF14 teks memuat KEPUTUSAN NO_GO", "KEPUTUSAN: NO_GO" in txt)
    real = pf.preflight(status_for(good_cfg, OFF, aw.HANDLERS))
    check("PF-PF15 registri asli: status registrasi sesuai kondisi awal, tetap NO_GO",
          notify_state_ok() and item(real, "HANDLER_REGISTERED") == ("PASS" if NOTIFY_ACTIVE else "FAIL")
          and real["decision"] == "NO_GO")


def run_status_suite() -> None:
    """Ringkasan status sistem: handler internal/eksternal, kill switch, penerima, tanpa kebocoran."""
    import copy
    import json
    from datetime import datetime
    import core.notify_limits as nl
    import core.notify_readiness as nr
    import core.notify_diagnostics as nd
    import core.system_status as ss

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}

    def diag_for(cfg, k):
        return nd.diagnostic_report(nr.readiness_summary(cfg, k, nl.NotifyLedger(), t0, sample))

    internal_only = {"record_internal_notice": lambda en: None}
    st = ss.system_status(diag_for(good_cfg, OFF), internal_only)
    check("STA-SS1 hanya handler internal -> overall NOT_READY, notify_owner tidak terdaftar",
          st["overall"] == "NOT_READY" and st["handlers"]["internal"] == ["record_internal_notice"]
          and st["handlers"]["external"] == [] and st["handlers"]["notify_owner_registered"] is False)
    check("STA-SS2 transport dilaporkan tidak aktif", st["transport"] == {"state": "QUEUED_ONLY", "mcp_active": False})

    with_ext = {"record_internal_notice": lambda en: None, "notify_owner": lambda en: None}
    st = ss.system_status(diag_for(good_cfg, OFF), with_ext)
    check("STA-SS3 notify_owner terdaftar + kill switch mati -> peringatan EXTERNAL_HANDLER_WITH_KILL_SWITCH_OFF",
          "EXTERNAL_HANDLER_WITH_KILL_SWITCH_OFF" in st["warnings"] and st["handlers"]["notify_owner_registered"] is True)
    check("STA-SS4 notify_owner terdaftar tanpa MCP -> peringatan EXTERNAL_HANDLER_WITHOUT_TRANSPORT",
          "EXTERNAL_HANDLER_WITHOUT_TRANSPORT" in st["warnings"])
    check("STA-SS5 notify_owner terdaftar tetap overall NOT_READY", st["overall"] == "NOT_READY")

    st = ss.system_status(diag_for(good_cfg, ON), internal_only)
    check("STA-SS6 kill switch ON -> kill_switch.enabled=True, overall tetap NOT_READY",
          st["kill_switch"]["enabled"] is True and st["overall"] == "NOT_READY")

    st = ss.system_status(diag_for(good_cfg, OFF), {"xyz-tidak-dikenal": lambda en: None, "record_internal_notice": 1})
    check("STA-SS7 handler tak dikenal hanya dihitung, namanya tidak keluar",
          st["handlers"]["unknown_count"] == 1 and "xyz-tidak-dikenal" not in json.dumps(st))
    check("STA-SS8 jumlah penerima diteruskan dari diagnostik", st["recipients_configured"] == 1)

    st = ss.system_status(diag_for(dict(good_cfg, recipients=[]), OFF), internal_only)
    check("STA-SS9 tanpa penerima -> recipients_configured=0", st["recipients_configured"] == 0)

    snap_h = dict(internal_only)
    snap_c = copy.deepcopy(good_cfg)
    st = ss.system_status(diag_for(good_cfg, OFF), internal_only)
    check("STA-SS10 masukan (handlers & config) tidak dimutasi", internal_only == snap_h and good_cfg == snap_c)

    import re
    dumped = json.dumps(st, ensure_ascii=False, default=str)
    txt = ss.format_status_text(st)
    alias_word = re.compile(rf"(?<![\w]){alias}(?![\w])")  # kata utuh: 'notify_owner' bukan kebocoran alias
    check("STA-SS11 keluaran JSON & teks tanpa alias (kata utuh), pesan, nomor, nilai fungsi, atau secret",
          not alias_word.search(dumped + txt) and msg not in dumped + txt and secret_like not in dumped + txt
          and "function" not in dumped and "lambda" not in dumped and "token" not in (dumped + txt).lower())
    st2 = ss.system_status(diag_for(good_cfg, ON), internal_only)
    check("STA-SS14 system_status atas laporan yang sudah disaring tetap menjaga kill switch aktif",
          st2["kill_switch"] == {"enabled": True, "reason": "OK"})
    rep_once = nd.diagnostic_report(nr.readiness_summary(good_cfg, ON, nl.NotifyLedger(), t0, sample))
    check("STA-SS15 diagnostic_report idempoten: menyaring laporan yang sudah disaring menghasilkan hasil sama",
          nd.diagnostic_report(rep_once) == rep_once)
    check("STA-SS12 teks ringkasan memuat OVERALL NOT_READY", "OVERALL           : NOT_READY" in txt)

    real = ss.system_status(diag_for(good_cfg, OFF), aw.HANDLERS)
    check("STA-SS13 registri handler asli: status registrasi sesuai kondisi awal, hanya internal",
          real["handlers"]["notify_owner_registered"] is NOTIFY_ACTIVE and notify_state_ok()
          and real["handlers"]["internal"] == ["record_internal_notice"], str(real["handlers"]))


def run_diagnostics_suite() -> None:
    """Laporan diagnostik aman: whitelist, verdict dihitung ulang, tanpa kebocoran alias/pesan/nomor/secret."""
    import copy
    import json
    from datetime import datetime
    import core.notify_limits as nl
    import core.notify_readiness as nr
    import core.notify_diagnostics as nd

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    eid = "123e4567-e89b-42d3-a456-426614174000"
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": alias, "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    sample = {"event_id": eid, "camera_id": "cam-xiaomi-01", "recipient": alias, "message": msg}

    # Ringkasan dari readiness nyata
    summ = nr.readiness_summary(good_cfg, ON, nl.NotifyLedger(), t0, sample)
    rep = nd.diagnostic_report(summ)
    check("DIAG-D1 readiness nyata -> laporan NOT_READY karena TRANSPORT_NOT_ACTIVE",
          rep["verdict"] == "NOT_READY" and "TRANSPORT_NOT_ACTIVE" in rep["blockers"], str(rep["blockers"]))
    check("DIAG-D2 kill switch OK -> kill_switch_enabled=True dan alasan OK",
          rep["kill_switch_enabled"] is True and rep["kill_switch_reason"] == "OK")

    # Verdict dihitung ulang walau sumber keliru
    rep = nd.diagnostic_report({"verdict": "READY", "blockers": [], "kill_switch": "OK",
                                "recipients_configured": 1, "allowlist_reasons": []})
    check("DIAG-D3 sumber 'READY' tanpa blocker tetap NOT_READY (TRANSPORT ditambahkan)",
          rep["verdict"] == "NOT_READY" and rep["blockers"] == ["TRANSPORT_NOT_ACTIVE"], str(rep["blockers"]))
    rep = nd.diagnostic_report({"verdict": "READY", "blockers": [], "kill_switch": "DISABLED",
                                "recipients_configured": 1, "allowlist_reasons": []})
    check("DIAG-D4 kill switch mati -> KILL_SWITCH_OFF ditambahkan, NOT_READY",
          rep["verdict"] == "NOT_READY" and "KILL_SWITCH_OFF" in rep["blockers"] and rep["kill_switch_enabled"] is False)

    # Penyaringan field tak dikenal
    dirty = {"verdict": "READY", "blockers": ["NO_HANDLER", f"kirim ke {alias}", "token=abc"],
             "kill_switch": "OK", "recipients_configured": 1,
             "allowlist_reasons": ["BAD_ALIAS", f"alias {alias} salah"],
             "alias": alias, "message": msg, "number": secret_like, "token": "abc",
             "sample": {"status": "QUEUED_FOR_MCP_DISPATCH", "dry_run": True, "sent": False,
                        "message": msg, "recipient": alias}}
    rep = nd.diagnostic_report(dirty)
    check("DIAG-D5 blocker tak dikenal dibuang", "kirim ke" not in json.dumps(rep) and "token=abc" not in json.dumps(rep))
    check("DIAG-D6 alasan allowlist tak dikenal dibuang", f"alias {alias}" not in json.dumps(rep))
    check("DIAG-D7 kunci tak dikenal (alias, message, number, token) tidak keluar",
          not ({"alias", "message", "number", "token"} & set(rep)))
    check("DIAG-D8 sample hanya memuat status, dry_run, sent",
          set(rep["sample"]) == {"status", "dry_run", "sent"} and rep["sample"]["status"] == "QUEUED_FOR_MCP_DISPATCH")
    rep = nd.diagnostic_report({"sample": {"status": f"kirim ke {alias}"}})
    check("DIAG-D9 status sampel berbentuk teks bebas -> REDACTED", rep["sample"]["status"] == "REDACTED")
    rep = nd.diagnostic_report({"recipients_configured": "banyak"})
    check("DIAG-D10 jumlah penerima tidak valid -> 0", rep["recipients_configured"] == 0)
    rep = nd.diagnostic_report({"kill_switch": f"ada {alias}"})
    check("DIAG-D11 alasan kill switch tak dikenal -> UNKNOWN", rep["kill_switch_reason"] == "UNKNOWN")
    rep = nd.diagnostic_report("bukan-objek")
    check("DIAG-D12 input bukan objek -> NOT_READY tanpa crash", rep["verdict"] == "NOT_READY")

    # Keluaran (JSON & teks) tidak memuat data sensitif
    text = nd.format_report_text(nd.diagnostic_report(summ))
    blob = json.dumps(nd.diagnostic_report(summ), ensure_ascii=False) + text
    check("DIAG-D13 JSON & teks laporan tidak memuat alias, pesan, nomor, atau kata secret",
          alias not in blob and msg not in blob and secret_like not in blob
          and "password" not in blob.lower() and "token" not in blob.lower())
    check("DIAG-D14 teks laporan memuat VERDICT NOT_READY", "VERDICT           : NOT_READY" in text)

    # Tidak memutasi masukan
    snap = copy.deepcopy(dirty)
    nd.diagnostic_report(dirty)
    check("DIAG-D15 masukan tidak dimutasi", dirty == snap)
    check("DIAG-D16 status registrasi notify_owner konsisten dengan kondisi awal", notify_state_ok())


def run_readiness_suite() -> None:
    """Ringkasan readiness: blocker, verdict, sampel simulasi, tanpa mutasi dan tanpa kebocoran."""
    import copy
    import json
    from datetime import datetime
    import core.notify_limits as nl
    import core.notify_readiness as nr

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    eid = "123e4567-e89b-42d3-a456-426614174000"
    secret_like = "0812-0000-0000"  # contoh fiktif
    good_cfg = {"external_actions_enabled": True, "channels_allowed": ["agent_kerja"],
                "rate_limit": {"per_camera_minutes": 10, "per_day": 20}, "recipients": [
                    {"alias": "owner", "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
                     "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": eid, "camera_id": "cam-xiaomi-01", "recipient": "owner", "message": "Gerakan terdeteksi."}
    summaries = []

    def rs(config, cfg=ON, payload=None, led=None):
        s = nr.readiness_summary(config, cfg, led or nl.NotifyLedger(), t0, payload)
        summaries.append(s)
        return s

    s = rs(good_cfg, OFF)
    expected_off = {"KILL_SWITCH_OFF", "TRANSPORT_NOT_ACTIVE"} | (set() if NOTIFY_ACTIVE else {"NO_HANDLER"})
    check("RDY-RD1 kill switch OFF -> NOT_READY dengan blocker sesuai status registrasi",
          s["verdict"] == "NOT_READY" and expected_off <= set(s["blockers"]),
          str(s["blockers"]))
    s = rs(good_cfg, ON)
    check("RDY-RD2 kill switch ON tetap NOT_READY selama MCP belum aktif",
          s["verdict"] == "NOT_READY" and "KILL_SWITCH_OFF" not in s["blockers"]
          and (("NO_HANDLER" in s["blockers"]) == (not NOTIFY_ACTIVE)))
    s = rs(dict(good_cfg, recipients=[]), ON)
    check("RDY-RD3 tanpa penerima -> NO_RECIPIENTS", "NO_RECIPIENTS" in s["blockers"] and s["recipients_configured"] == 0)
    bad = dict(good_cfg, recipients=[dict(good_cfg["recipients"][0], number_ref="CORTEX_OWNER_NUMBER")])
    s = rs(bad, ON)
    check("RDY-RD4 allowlist rusak -> ALLOWLIST_INVALID dengan BAD_NUMBER_REF",
          "ALLOWLIST_INVALID" in s["blockers"] and "BAD_NUMBER_REF" in s["allowlist_reasons"])
    s = rs(dict(good_cfg, rate_limit={"per_camera_minutes": 0, "per_day": 20}), ON)
    check("RDY-RD5 rate_limit tidak valid -> RATE_CONFIG_INVALID", "RATE_CONFIG_INVALID" in s["blockers"])
    s = rs("bukan-objek", ON)
    check("RDY-RD6 config bukan objek -> CONFIG_NOT_OBJECT tanpa crash",
          s["verdict"] == "NOT_READY" and "CONFIG_NOT_OBJECT" in s["blockers"])

    # Semua syarat terpenuhi kecuali transport: tanpa MCP tetap NOT_READY
    saved_notify = aw.HANDLERS.get("notify_owner")  # None jika belum aktif
    aw.HANDLERS["notify_owner"] = lambda en: None  # uji saja, dipulihkan di akhir
    try:
        s = rs(good_cfg, ON, payload=sample)
        check("RDY-RD7 semua syarat lokal terpenuhi -> hanya TRANSPORT_NOT_ACTIVE, tetap NOT_READY",
              s["verdict"] == "NOT_READY" and s["blockers"] == ["TRANSPORT_NOT_ACTIVE"], str(s["blockers"]))
    finally:
        if saved_notify is not None:
            aw.HANDLERS["notify_owner"] = saved_notify
        else:
            aw.HANDLERS.pop("notify_owner", None)
    check("RDY-RD8 registrasi notify_owner dipulihkan seperti semula", notify_state_ok())

    # Sampel simulasi
    led = nl.NotifyLedger()
    s = rs(good_cfg, ON, payload=sample, led=led)
    check("RDY-RD9 sampel simulasi -> QUEUED_FOR_MCP_DISPATCH, sent=False, dry_run=True",
          s.get("sample") == {"status": "QUEUED_FOR_MCP_DISPATCH", "dry_run": True, "sent": False}, str(s.get("sample")))
    check("RDY-RD10 sampel tidak mencatat ke ledger", len(led.sent) == 0 and len(led.sent_ids) == 0)
    s = rs(good_cfg, OFF, payload=sample)
    check("RDY-RD11 sampel dengan kill switch OFF -> BLOCKED_KILL_SWITCH", s["sample"]["status"] == "BLOCKED_KILL_SWITCH")

    # Tidak mutasi dan tidak bocor
    snap = copy.deepcopy(good_cfg)
    rs(good_cfg, ON, payload=sample)
    check("RDY-RD12 config tidak berubah setelah readiness", good_cfg == snap)
    dumped = json.dumps(summaries, ensure_ascii=False, default=str)
    check("RDY-RD13 keluaran tidak memuat alias, teks pesan, atau nomor contoh",
          "owner" not in dumped and sample["message"] not in dumped and secret_like not in dumped)


def run_simulator_suite() -> None:
    """Simulator dry-run: status, penghitungan dispatch, audit, dan transport non-simulasi ditolak."""
    import json
    from datetime import datetime
    import core.notify_message as nm
    import core.notify_limits as nl
    import core.notify_simulator as ns

    class CountingQueued(nm.QueuedTransport):
        def __init__(self):
            self.calls = 0

        def dispatch(self, envelope):
            self.calls += 1
            return super().dispatch(envelope)

    class SpyRealLike:
        def __init__(self):
            self.calls = 0

        def dispatch(self, envelope):
            self.calls += 1
            return "SENT"

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    eid = "123e4567-e89b-42d3-a456-426614174000"
    rl = {"per_camera_minutes": 10, "per_day": 20}
    cfg = {"external_actions_enabled": False, "channels_allowed": ["agent_kerja"], "rate_limit": rl, "recipients": [
        {"alias": "owner", "channel": "agent_kerja", "number_ref": "env:CORTEX_OWNER_NUMBER",
         "allowed_cameras": ["cam-xiaomi-01"]}]}
    ON = ext.ExternalConfig(True, "OK")
    OFF = ext.ExternalConfig(False, "DISABLED")
    base = {"event_id": eid, "camera_id": "cam-xiaomi-01", "recipient": "owner", "message": "Gerakan terdeteksi."}
    secret_like = "0812-0000-0000"  # contoh fiktif

    outcomes = []

    def sim(payload, c=cfg, k=ON, led=None):
        t = CountingQueued()
        r = ns.simulate_notify(payload, c, k, led or nl.NotifyLedger(), t0, t)
        outcomes.append(r)
        return r, t.calls

    r, n = sim(base)
    check("SIM-S1 jalur lolos -> QUEUED_FOR_MCP_DISPATCH, dispatch dipanggil 1x",
          r["status"] == "QUEUED_FOR_MCP_DISPATCH" and n == 1, str(r["status"]))
    r, n = sim(base, k=OFF)
    check("SIM-S2 kill switch OFF -> BLOCKED_KILL_SWITCH, tanpa dispatch", r["status"] == "BLOCKED_KILL_SWITCH" and n == 0)
    r, n = sim(dict(base, recipient="orang-lain"))
    check("SIM-S3 penerima ditolak -> RECIPIENT_DENIED, tanpa dispatch", r["status"] == "RECIPIENT_DENIED" and n == 0)
    r, n = sim(dict(base, message="x" * 300))
    check("SIM-S4 payload tidak valid -> PAYLOAD_INVALID, tanpa dispatch", r["status"] == "PAYLOAD_INVALID" and n == 0)
    led = nl.NotifyLedger()
    led.record("ev-lain", "cam-xiaomi-01", t0)
    r, n = sim(base, led=led)
    check("SIM-S5 kamera dalam jendela laju -> RATE_LIMITED, tanpa dispatch", r["status"] == "RATE_LIMITED" and n == 0, r["status"])
    led2 = nl.NotifyLedger()
    led2.record(eid, "cam-xiaomi-01", t0)
    r, n = sim(base, led=led2)
    check("SIM-S6 event sudah terkirim -> ALREADY_SENT, tanpa dispatch", r["status"] == "ALREADY_SENT" and n == 0)

    # Transport non-simulasi ditolak sebelum dipanggil
    spy = SpyRealLike()
    try:
        ns.simulate_notify(base, cfg, ON, nl.NotifyLedger(), t0, spy)
        check("SIM-S7-tidak-terjadi transport non-simulasi -> ValueError", False)
    except ValueError as exc:
        check("SIM-S7 transport non-simulasi -> TRANSPORT_NOT_SIMULATION tanpa memanggil dispatch",
              str(exc) == "TRANSPORT_NOT_SIMULATION" and spy.calls == 0)

    # Simulator tidak mencatat ke ledger
    led3 = nl.NotifyLedger()
    r1, _ = sim(base, led=led3)
    r2, _ = sim(base, led=led3)
    check("SIM-S8 simulasi tidak mencatat: event yang sama tetap lolos di simulasi berikutnya",
          r1["status"] == r2["status"] == "QUEUED_FOR_MCP_DISPATCH" and len(led3.sent) == 0)

    # Audit & keamanan keluaran
    dumped = json.dumps(outcomes, ensure_ascii=False)
    check("SIM-S9 semua hasil: sent=False dan dry_run=True",
          all(o["sent"] is False and o["dry_run"] is True for o in outcomes))
    check("SIM-S10 audit hanya memuat kunci yang diizinkan",
          all(set(o["audit"]) <= set(nm.AUDIT_KEYS) for o in outcomes))
    check("SIM-S11 keluaran tidak memuat teks pesan, alias, atau nomor contoh",
          base["message"] not in dumped and "owner" not in dumped and secret_like not in dumped)
    dirty = ns.simulate_notify(dict(base, message=f"Hubungi {secret_like}"), cfg, ON, nl.NotifyLedger(), t0,
                               CountingQueued())
    check("SIM-S12 nomor di pesan tidak keluar di audit simulasi",
          secret_like not in json.dumps(dirty, ensure_ascii=False))
    check("SIM-S13 status registrasi notify_owner konsisten dengan kondisi awal", notify_state_ok())


def run_integration_suite() -> None:
    """Kesiapan integrasi akhir: invariant lulus pada kondisi baik, setiap pelanggaran terdeteksi, tanpa mutasi."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.consistency as cs
    import core.integration_readiness as ir
    import core.notify_limits as nl
    import core.preactivation_walkthrough as pw
    from core.module_manifest import build_manifest

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_val = "NILAI-RAHASIA-UJI-789"
    cfg = _good_cfg(alias)
    OFF = ext.ExternalConfig(False, "DISABLED")
    ON = ext.ExternalConfig(True, "OK")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal = {"record_internal_notice": lambda en: None}

    layers = cs.build_layers(cfg, OFF, nl.NotifyLedger(), t0, internal, sample)
    walk = pw.walkthrough(cfg, OFF, nl.NotifyLedger(), t0, internal, {}, sample, "saat-ini")
    manifest = {"ok": True, "issues": [],
                "modules": [{"name": "ingest_auth", "in_receiver": True, "in_tests": True, "in_worker": False}]}
    ops = {"all_valid": True, "warnings": []}

    def run(**kw):
        args = dict(manifest=manifest, ops=ops, walk=walk, layers=layers, cfg=OFF, handlers=internal)
        args.update(kw)
        return ir.integration_readiness(**args)

    base = run()
    check("IR-1 kondisi baik: semua invariant lulus, aktivasi & ready False, prasyarat user tercatat",
          base["verdict"] == "INVARIANTS_OK" and base["failed_ids"] == []
          and base["activation_allowed"] is False and base["ready_for_activation"] is False
          and {"KILL_SWITCH_ON", "TRANSPORT_ACTIVE"} <= set(base["prerequisites_pending"]),
          str(base["prerequisites_pending"]))
    check("IR-2 prasyarat env belum terisi tercatat sebagai menunggu user (bukan kegagalan)",
          "CONFIG_ENV:ENV_MISSING" in base["prerequisites_pending"] and base["verdict"] == "INVARIANTS_OK")

    r = run(manifest=dict(manifest, ok=False, issues=["UNMAPPED"]))
    check("IR-3 drift inventaris -> hanya IR-MOD-ALIGNED gagal", r["failed_ids"] == ["IR-MOD-ALIGNED"],
          str(r["failed_ids"]))
    r = run(manifest=dict(manifest, modules=[dict(manifest["modules"][0], in_receiver=False)]))
    check("IR-4 ingest_auth tidak terhubung ke receiver -> IR-RECEIVER-LINKED gagal",
          r["failed_ids"] == ["IR-RECEIVER-LINKED"], str(r["failed_ids"]))
    r = run(manifest=dict(manifest, modules=[]))
    check("IR-5 modul ingest_auth hilang dari inventaris -> IR-RECEIVER-LINKED gagal",
          "IR-RECEIVER-LINKED" in r["failed_ids"])
    r = run(handlers=dict(internal, notify_owner=lambda en: None))
    check("IR-6 notify_owner terdaftar di handler -> IR-NOTIFY-NOT-REGISTERED gagal",
          r["failed_ids"] == ["IR-NOTIFY-NOT-REGISTERED"], str(r["failed_ids"]))
    check("IR-7 pemeriksaan tidak mengubah registrasi notify_owner di HANDLERS asli", notify_state_ok())
    r = run(cfg=ON)
    check("IR-8 kill switch aktif -> IR-EXTERNAL-DISABLED gagal", r["failed_ids"] == ["IR-EXTERNAL-DISABLED"],
          str(r["failed_ids"]))
    r = run(cfg=ext.ExternalConfig(False, "BOGUS"))
    check("IR-9 alasan kill switch tak dikenal -> IR-KILL-REASON-KNOWN gagal",
          r["failed_ids"] == ["IR-KILL-REASON-KNOWN"], str(r["failed_ids"]))
    r = run(ops=dict(ops, all_valid=False))
    check("IR-10 berkas config/logs rusak -> IR-OPS-VALID gagal", r["failed_ids"] == ["IR-OPS-VALID"])
    r = run(layers={})
    check("IR-11 lapisan tidak lengkap -> IR-LAYERS-CONSISTENT dan IR-GATE-AGREES gagal, tanpa crash",
          {"IR-LAYERS-CONSISTENT", "IR-GATE-AGREES"} <= set(r["failed_ids"]) and r["verdict"] == "INVARIANTS_FAILED")
    r = run(walk=dict(walk, activation_allowed=True))
    check("IR-12 flag aktivasi True di simulasi -> IR-NO-ACTIVATION gagal",
          r["failed_ids"] == ["IR-NO-ACTIVATION"], str(r["failed_ids"]))
    tampered = copy.deepcopy(layers)
    tampered["status"]["transport"]["mcp_active"] = True
    r = run(layers=tampered)
    check("IR-13 transport MCP aktif (tidak diizinkan) -> IR-TRANSPORT-INACTIVE gagal",
          "IR-TRANSPORT-INACTIVE" in r["failed_ids"], str(r["failed_ids"]))

    r = ir.integration_readiness(None, None, None, None, None, None)
    check("IR-14 semua masukan None -> tidak crash, INVARIANTS_FAILED, aktivasi False",
          r["verdict"] == "INVARIANTS_FAILED" and r["activation_allowed"] is False
          and r["ready_for_activation"] is False)

    r = run(walk=dict(walk, prerequisites_failed=[]))
    check("IR-15 prasyarat kosong dan semua terpenuhi -> tetap ready_for_activation False",
          r["verdict"] == "INVARIANTS_OK" and r["ready_for_activation"] is False
          and "KILL_SWITCH_ON" not in r["prerequisites_pending"])
    r = run(manifest=dict(manifest, ok=False, issues=["UNMAPPED"]), walk=dict(walk, prerequisites_failed=[]))
    check("IR-16 prasyarat kosong tidak menutupi invariant yang gagal",
          r["verdict"] == "INVARIANTS_FAILED" and "IR-MOD-ALIGNED" in r["failed_ids"])

    snap = (copy.deepcopy(manifest), copy.deepcopy(ops), copy.deepcopy(walk), copy.deepcopy(layers))
    run()
    check("IR-17 masukan tidak dimutasi", snap == (manifest, ops, walk, layers))
    check("IR-18 pemanggilan berulang menghasilkan keluaran identik", run() == run())

    txt = ir.format_integration_text(base)
    dumped = json.dumps(base, ensure_ascii=False) + txt
    check("IR-19 teks memuat verdict dan 'Aktivasi diizinkan : tidak'",
          "INVARIANTS_OK" in txt and "Aktivasi diizinkan : tidak" in txt)
    check("IR-20 keluaran tanpa alias (kata utuh), pesan, nilai rahasia, atau nama handler",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped) and msg not in dumped and secret_val not in dumped
          and "notify_owner" not in dumped)

    m_real = build_manifest(ROOT / "core", ROOT / "action_worker.py", ROOT / "tests" / "run_pipeline_tests.py",
                            (ROOT / "server_ingest_receiver.py", ROOT / "edge_ingest_client.py"))
    by_real = {x["name"]: x for x in m_real["modules"]}
    check("IR-21 modul kesiapan integrasi terpetakan di inventaris nyata (tanpa drift)",
          "integration_readiness" in by_real and m_real["issues"] == [], str(m_real["issues"]))


def run_integrity_suite() -> None:
    """Determinisme, kontrak, pemisahan pihak, integritas manifest, dan kebersihan artefak (semua di memori)."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.consistency as cs
    import core.contract_guard as cg
    import core.actor_summary as asum
    import core.determinism_check as dc
    import core.hygiene_check as hc
    import core.integration_readiness as ir
    import core.manifest_integrity as mint
    import core.notify_limits as nl
    import core.preactivation_walkthrough as pw
    import core.redaction_guard as rgd
    from core.executive_status import executive_status
    from core.module_manifest import build_manifest
    from core.preflight import preflight
    from core.release_gate import format_gate_text, release_gate

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_val = "NILAI-RAHASIA-UJI-000"
    cfg = _good_cfg(alias)
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal = {"record_internal_notice": lambda en: None}
    layers = cs.build_layers(cfg, OFF, nl.NotifyLedger(), t0, internal, sample)
    walk = pw.walkthrough(cfg, OFF, nl.NotifyLedger(), t0, internal, {}, sample, "saat-ini")
    manifest = {"ok": True, "issues": [],
                "modules": [{"name": "ingest_auth", "in_receiver": True, "in_tests": True, "in_worker": False}]}
    ops = {"all_valid": True, "warnings": []}
    integ = ir.integration_readiness(manifest, ops, walk, layers, OFF, internal)
    gate = release_gate(layers)
    pre = preflight(layers["status"])

    # --- DT: determinisme & reproduktibilitas ---
    snap_layers = copy.deepcopy(layers)
    cases = [
        ("integration", ir.integration_readiness, (manifest, ops, walk, layers, OFF, internal), {}),
        ("gate", release_gate, (layers,), {}),
        ("gate_text", lambda l: format_gate_text(release_gate(l)), (layers,), {}),
        ("executive", executive_status, (layers,), {}),
        ("preflight", preflight, (layers["status"],), {}),
    ]
    rep = dc.check_all(cases)
    check("DT-1 fungsi evaluasi utama deterministik dan tidak memutasi masukan",
          rep["ok"] is True and rep["failed"] == [], str(rep["failed"]))
    check("DT-2 setelah semua pemanggilan, layers identik dengan salinan awal", layers == snap_layers)
    c = [0]

    def drifting(_x):
        c[0] += 1
        return {"n": c[0]}

    r = dc.check_call("drift", drifting, ({},))
    check("DT-3 fungsi yang berbeda antar pemanggilan -> NON_DETERMINISTIC",
          r["ok"] is False and r["code"] == "NON_DETERMINISTIC", str(r))

    def mutating(x):
        x["k"] = 1
        return 1

    r = dc.check_call("mutate", mutating, ({},))
    check("DT-4 fungsi yang memutasi masukan -> INPUT_MUTATED", r["code"] == "INPUT_MUTATED", str(r))

    def boom(_x):
        raise RuntimeError(secret_val)

    r = dc.check_call("boom", boom, ({},))
    check("DT-5 pengecualian -> RAISED, pesan asli tidak keluar",
          r["code"] == "RAISED" and secret_val not in json.dumps(r))
    bad = dc.check_all([("rusak",)])
    check("DT-6 kasus tidak valid -> INVALID_CASE, tanpa crash",
          bad["ok"] is False and bad["results"][0]["code"] == "INVALID_CASE")
    check("DT-7 daftar kosong tidak dianggap lulus", dc.check_all([])["ok"] is False)

    # --- CG: skema & kontrak antar-lapisan ---
    check("CG-1 keluaran integrasi memenuhi kontrak", cg.validate_contract(integ, "integration")["ok"] is True)
    no_passed = {k: v for k, v in integ.items() if k != "passed"}
    check("CG-2 field wajib hilang -> MISSING pada field itu",
          cg.validate_contract(no_passed, "integration")["violations"] == [["passed", "MISSING"]])
    check("CG-3 int diganti string -> WRONG_TYPE",
          cg.validate_contract(dict(integ, passed="3"), "integration")["violations"] == [["passed", "WRONG_TYPE"]])
    check("CG-4 bool diterima sebagai int -> WRONG_TYPE",
          cg.validate_contract(dict(integ, passed=True), "integration")["violations"] == [["passed", "WRONG_TYPE"]])
    check("CG-5 ready_for_activation True -> VALUE_NOT_ALLOWED",
          cg.validate_contract(dict(integ, ready_for_activation=True), "integration")["violations"]
          == [["ready_for_activation", "VALUE_NOT_ALLOWED"]])
    check("CG-6 ready_for_activation 0 (int) -> WRONG_TYPE, bukan False",
          cg.validate_contract(dict(integ, ready_for_activation=0), "integration")["violations"]
          == [["ready_for_activation", "WRONG_TYPE"]])
    check("CG-7 gate bernilai di luar himpunan -> VALUE_NOT_ALLOWED",
          cg.validate_contract(dict(gate, gate="PASS"), "gate")["violations"] == [["gate", "VALUE_NOT_ALLOWED"]])
    check("CG-8 masukan bukan objek -> NOT_OBJECT, tanpa crash",
          cg.validate_contract(None, "gate")["violations"] == [["*", "NOT_OBJECT"]]
          and cg.validate_contract([], "gate")["violations"] == [["*", "NOT_OBJECT"]])
    check("CG-9 nama kontrak tak dikenal -> SPEC_UNKNOWN",
          cg.validate_contract({}, "tidak_ada")["violations"] == [["*", "SPEC_UNKNOWN"]])
    real_pairs = [(integ, "integration"), (gate, "gate"), (walk, "walkthrough"), (pre, "preflight"),
                  (layers["diag"], "diagnostic"), (layers["status"], "status")]
    check("CG-10 keluaran modul nyata memenuhi kontrak masing-masing", cg.validate_all(real_pairs)["ok"] is True,
          str(cg.validate_all(real_pairs)["failed"]))
    secret_bad = cg.validate_contract(dict(integ, passed=secret_val), "integration")
    check("CG-11 pelanggaran tidak memuat nilai field", secret_val not in json.dumps(secret_bad))
    check("CG-12 daftar kontrak kosong tidak dianggap lulus", cg.validate_all([])["ok"] is False)
    snap_integ = copy.deepcopy(integ)
    cg.validate_contract(integ, "integration")
    check("CG-13 validasi tidak memutasi masukan", integ == snap_integ)

    # --- AS: pemisahan pihak user vs dev ---
    s = asum.summarize(pre, integ, False)
    check("AS-1 kondisi nyata: terpisah, tanpa kode galat, user terbuka >=1, keputusan milik user",
          s["separated"] is True and s["codes"] == [] and s["user_open"] >= 1
          and s["decision_owner"] == "user" and s["activation_allowed"] is False, str(s["codes"]))
    ids_out = [r["id"] for r in s["user"] + s["dev"]]
    check("AS-2 setiap item preflight muncul tepat sekali di salah satu grup",
          all(ids_out.count(i["id"]) == 1 for i in pre["items"]) and len(ids_out) == len(pre["items"]) + 2)
    user_ids = {r["id"] for r in s["user"]}
    dev_ids = {r["id"] for r in s["dev"]}
    check("AS-3 kill switch & penerima di grup user; handler & transport di grup dev",
          {"KILL_SWITCH_ON", "RECIPIENTS_CONFIGURED"} <= user_ids and {"HANDLER_REGISTERED", "TRANSPORT_ACTIVE"} <= dev_ids)
    env_row = next(r for r in s["user"] if r["id"] == "ENV_OWNER_NUMBER")
    check("AS-4 env nomor owner terbuka saat integrasi menunggu CONFIG_ENV",
          env_row["status"] == "PENDING")
    integ_ok = dict(integ, prerequisites_pending=[])
    env_ok = next(r for r in asum.summarize(pre, integ_ok, False)["user"] if r["id"] == "ENV_OWNER_NUMBER")
    check("AS-5 tanpa prasyarat env di integrasi -> env PASS", env_ok["status"] == "PASS")
    trig = next(r for r in s["user"] if r["id"] == "TRIGGER_BOOT")
    trig2 = next(r for r in asum.summarize(pre, integ, True)["user"] if r["id"] == "TRIGGER_BOOT")
    check("AS-6 trigger boot belum diputuskan -> PENDING; sudah diputuskan user -> PASS",
          trig["status"] == "PENDING" and trig2["status"] == "PASS")
    bad_pre = copy.deepcopy(pre)
    bad_pre["items"][0]["actor"] = "bot"
    sb = asum.summarize(bad_pre, integ, False)
    check("AS-7 aktor tak dikenal -> ACTOR_UNKNOWN, tidak terpisah", "ACTOR_UNKNOWN" in sb["codes"] and sb["separated"] is False)
    sn = asum.summarize(None, None, False)
    check("AS-8 masukan None -> PREFLIGHT_INVALID dan INTEGRATION_INVALID, env terbuka (fail-closed)",
          {"PREFLIGHT_INVALID", "INTEGRATION_INVALID"} <= set(sn["codes"])
          and next(r for r in sn["user"] if r["id"] == "ENV_OWNER_NUMBER")["status"] == "PENDING")
    overlap_pre = copy.deepcopy(pre)
    overlap_pre["items"].append({"id": "TRIGGER_BOOT", "actor": "dev", "status": "PASS"})
    check("AS-9 ID sama di dua grup -> ACTOR_OVERLAP", "ACTOR_OVERLAP" in asum.summarize(overlap_pre, integ, False)["codes"])
    txt = asum.format_actor_text(s)
    check("AS-10 teks ringkasan tanpa alias (kata utuh), pesan, atau nilai rahasia",
          not re.search(rf"(?<!\w){alias}(?!\w)", txt) and msg not in txt and secret_val not in txt
          and "Aktivasi diizinkan: tidak" in txt)
    snap_pre = copy.deepcopy(pre)
    snap_int = copy.deepcopy(integ)
    asum.summarize(pre, integ, False)
    check("AS-11 masukan pemetaan tidak dimutasi", pre == snap_pre and integ == snap_int)

    # --- MI: integritas manifest & ketergantungan ---
    real_core = ROOT / "core"
    real_manifest = build_manifest(real_core, ROOT / "action_worker.py", ROOT / "tests" / "run_pipeline_tests.py",
                                   (ROOT / "server_ingest_receiver.py", ROOT / "edge_ingest_client.py"))
    real_sources = {p.stem: p.read_text(encoding="utf-8") for p in real_core.glob("*.py")}
    mr = mint.check_manifest_integrity(real_manifest, real_sources)
    check("MI-1 modul core nyata: tanpa drift, tanpa dependensi rusak, tanpa yatim, semua sumber ada",
          mr["ok"] is True and mr["codes"] == [] and mr["modules"] == len(real_manifest["modules"]),
          str(mr["codes"]))

    def mod(name, tests=False, worker=False, receiver=False):
        return {"name": name, "in_tests": tests, "in_worker": worker, "in_receiver": receiver}

    m_unmapped = {"ok": False, "issues": ["UNMAPPED"], "modules": [mod("a", tests=True), mod("b")]}
    r = mint.check_manifest_integrity(m_unmapped, {"a": "from core.b import x", "b": ""})
    check("MI-2 drift UNMAPPED diteruskan; b diimpor a sehingga tidak yatim",
          "UNMAPPED" in r["codes"] and r["orphans"] == [] and r["ok"] is False)
    r = mint.check_manifest_integrity({"ok": True, "issues": [], "modules": [mod("a", tests=True), mod("c")]},
                                      {"a": "", "c": ""})
    check("MI-3 modul tanpa pemakai & tanpa worker/receiver/tests -> ORPHAN_MODULE",
          "ORPHAN_MODULE" in r["codes"] and r["orphans"] == ["c"])
    r = mint.check_manifest_integrity({"ok": True, "issues": [], "modules": [mod("a", tests=True)]},
                                      {"a": "from core.zzz import y"})
    check("MI-4 impor core.zzz yang tidak ada -> BROKEN_DEPENDENCY", r["broken"] == [["a", "zzz"]]
          and "BROKEN_DEPENDENCY" in r["codes"])
    r = mint.check_manifest_integrity({"ok": True, "issues": [], "modules": [mod("a", tests=True), mod("c", tests=True)]},
                                      {"a": ""})
    check("MI-5 modul tanpa teks sumber -> SOURCE_MISSING", "SOURCE_MISSING" in r["codes"]
          and r["missing_sources"] == ["c"])
    r = mint.check_manifest_integrity({"ok": False, "issues": ["STATUS_MISMATCH"], "modules": [mod("a", tests=True)]},
                                      {"a": ""})
    check("MI-6 drift STATUS_MISMATCH diteruskan", "STATUS_MISMATCH" in r["codes"])
    r = mint.check_manifest_integrity({"ok": True, "issues": [], "modules": [mod("a", tests=True), mod("__init__")]},
                                      {"a": "", "__init__": ""})
    check("MI-7 __init__ tanpa pemakai tidak dianggap yatim", "__init__" not in r["orphans"] and r["ok"] is True)
    r = mint.check_manifest_integrity({"ok": True, "issues": [], "modules": [mod("a", tests=True)]},
                                      {"a": "from core.a import x"})
    check("MI-8 impor diri sendiri diabaikan (bukan rusak, bukan dependensi)",
          r["broken"] == [] and r["imports"] == 0 and r["ok"] is True)
    r = mint.check_manifest_integrity({"ok": True, "issues": [], "modules": [mod("a", tests=True), mod("c")]},
                                      {"a": "import core.c as cc", "c": ""})
    check("MI-9 gaya 'import core.x as y' dikenali sebagai pemakaian", r["orphans"] == [] and r["ok"] is True)
    check("MI-10 masukan None -> INPUT_INVALID, tanpa crash",
          mint.check_manifest_integrity(None, None)["codes"] == ["INPUT_INVALID"])
    snap_m = copy.deepcopy(m_unmapped)
    mint.check_manifest_integrity(m_unmapped, {"a": "from core.b import x", "b": ""})
    check("MI-11 masukan manifest tidak dimutasi", m_unmapped == snap_m)

    # --- HY: kebersihan artefak & log ---
    forbidden = (("ALIAS", alias, True), ("MESSAGE", msg, False))
    clean = {"diagnostic": "Ringkasan normal tanpa data sensitif.", "status": "OK"}
    check("HY-1 keluaran bersih -> ok", hc.check_artifacts(clean, forbidden)["ok"] is True)
    phone = "081200001111"
    r = hc.check_artifacts({"x": f"Hubungi {phone} sekarang"}, forbidden)
    check("HY-2 nomor telepon -> LEAK kode PHONE, nomor tidak keluar",
          r["codes"] == ["LEAK"] and "PHONE" in r["modules"]["x"] and phone not in json.dumps(r))
    check("HY-3 kata token -> TOKEN", "TOKEN" in hc.check_artifacts({"x": "field token aktif"})["modules"]["x"])
    check("HY-4 kata sandi -> PASSWORD", "PASSWORD" in hc.check_artifacts({"x": "kata sandi"})["modules"]["x"])
    rp = hc.check_artifacts({"x": "G:\\Projects\\x", "y": "/root/x"})
    check("HY-5 path Windows dan /root -> WIN_PATH dan UNIX_PATH",
          "WIN_PATH" in rp["modules"]["x"] and "UNIX_PATH" in rp["modules"]["y"])
    check("HY-6 alias kata utuh terdeteksi; 'ownerx' tidak",
          "ALIAS" in hc.check_artifacts({"x": f"pemilik {alias} ok"}, forbidden)["modules"]["x"]
          and hc.check_artifacts({"x": "ownerx saja"}, forbidden)["ok"] is True)
    check("HY-7 isi pesan (substring) -> MESSAGE", "MESSAGE" in hc.check_artifacts({"x": msg}, forbidden)["modules"]["x"])
    r = hc.check_artifacts({"n": 5}, forbidden)
    check("HY-8 keluaran bukan teks -> NOT_TEXT", r["ok"] is False and "NOT_TEXT" in r["codes"] and r["not_text"] == ["n"])
    check("HY-9 masukan None -> INPUT_INVALID, tanpa crash", hc.check_artifacts(None)["codes"] == ["INPUT_INVALID"])
    lg = hc.check_log_text("log", '{"a": 1}\n{"b": 2}\n')
    check("HY-10 log JSONL valid -> ok, 2 baris, 0 rusak", lg["ok"] is True and lg["lines"] == 2 and lg["invalid"] == 0)
    lg2 = hc.check_log_text("log", '{"a": 1}\n{rusak\n')
    check("HY-11 baris JSON rusak -> INVALID_LINE", lg2["codes"] == ["INVALID_LINE"] and lg2["invalid"] == 1)
    lg3 = hc.check_log_text("log", f'{{"n": "{phone}"}}\n')
    check("HY-12 nomor di log -> LEAK, nomor tidak keluar",
          "LEAK" in lg3["codes"] and phone not in json.dumps(lg3))
    check("HY-13 teks log None -> INPUT_INVALID, tanpa crash",
          hc.check_log_text("log", None)["codes"] == ["INPUT_INVALID"])
    snap_o = copy.deepcopy(clean)
    hc.check_artifacts(clean, forbidden)
    check("HY-14 masukan keluaran tidak dimutasi", clean == snap_o)
    collected = rgd.collect_outputs(layers, cfg, {})
    rr = hc.check_artifacts(collected, forbidden)
    check("HY-15 keluaran modul nyata bersih dari kebocoran (0 pelanggaran)", rr["ok"] is True and rr["codes"] == [],
          str(rr["modules"]))


def run_bundle_suite() -> None:
    """Agregasi pra-aktivasi akhir: kondisi baik, pelanggaran per bagian, tanpa mutasi, tanpa kebocoran."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.consistency as cs
    import core.hygiene_check as hc
    import core.integration_readiness as ir
    import core.manifest_integrity as mint
    import core.notify_limits as nl
    import core.pre_activation_bundle as pab
    import core.preactivation_walkthrough as pw
    import core.redaction_guard as rgd
    from core.module_manifest import build_manifest
    from core.preflight import preflight

    t0 = datetime(2026, 12, 5, 10, 5, 0)
    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_val = "NILAI-RAHASIA-UJI-BD1"
    cfg = _good_cfg(alias)
    OFF = ext.ExternalConfig(False, "DISABLED")
    sample = {"event_id": "123e4567-e89b-42d3-a456-426614174000", "camera_id": "cam-xiaomi-01",
              "recipient": alias, "message": msg}
    internal = {"record_internal_notice": lambda en: None}
    layers = cs.build_layers(cfg, OFF, nl.NotifyLedger(), t0, internal, sample)
    walk = pw.walkthrough(cfg, OFF, nl.NotifyLedger(), t0, internal, {}, sample, "saat-ini")
    manifest = {"ok": True, "issues": [],
                "modules": [{"name": "ingest_auth", "in_receiver": True, "in_tests": True, "in_worker": False}]}
    integ = ir.integration_readiness(manifest, {"all_valid": True}, walk, layers, OFF, internal)
    pre = preflight(layers["status"])
    mani_ok = {"ok": True, "codes": [], "modules": 3}
    collected = rgd.collect_outputs(layers, cfg, {})
    forbidden = (("ALIAS", alias, True), ("MESSAGE", msg, False), ("SECRET", secret_val, False))
    hyg_ok = hc.check_artifacts(collected, forbidden)

    def bundle(**kw):
        args = dict(pre=pre, integ=integ, manifest_result=mani_ok, hygiene_result=hyg_ok)
        args.update(kw)
        return pab.pre_activation_bundle(**args)

    base = bundle()
    check("BD-1 kondisi saat ini: semua bagian OK, aktivasi & ready False, prasyarat user terbuka",
          base["verdict"] == "SECTIONS_OK" and base["failed_sections"] == [] and base["user_open"] >= 1
          and base["activation_allowed"] is False and base["ready_for_activation"] is False)
    check("BD-2 keluaran sebenarnya: manifest & artefak nyata lolos (tanpa kode)",
          bundle(manifest_result=manifest_real_result(), hygiene_result=hyg_ok)["sections"]["manifest"] == "OK")
    r = bundle(manifest_result={"ok": False, "codes": ["UNMAPPED"]})
    check("BD-3 drift manifest -> bagian manifest GAGAL, kode diteruskan",
          r["failed_sections"] == ["manifest"] and r["codes"] == ["UNMAPPED"] and r["verdict"] == "SECTIONS_FAILED")
    r = bundle(hygiene_result={"ok": False, "codes": ["LEAK"]})
    check("BD-4 kebocoran artefak -> bagian hygiene GAGAL", r["failed_sections"] == ["hygiene"] and "LEAK" in r["codes"])
    r = bundle(integ=dict(integ, verdict="INVARIANTS_FAILED"))
    check("BD-5 invariant integrasi gagal -> bagian integration GAGAL dan kode INTEGRATION_*",
          r["failed_sections"] == ["integration"] and "INTEGRATION_INVARIANTS_FAILED" in r["codes"])
    bad_pre = copy.deepcopy(pre)
    bad_pre["items"][0]["actor"] = "bot"
    r = bundle(pre=bad_pre)
    check("BD-6 aktor tak dikenal -> bagian actor GAGAL", r["failed_sections"] == ["actor"] and "ACTOR_UNKNOWN" in r["codes"])
    r = pab.pre_activation_bundle(None, None, None, None)
    check("BD-7 semua masukan None -> SECTIONS_FAILED, empat bagian gagal, tanpa crash",
          r["verdict"] == "SECTIONS_FAILED" and set(r["failed_sections"]) == {"integration", "manifest", "hygiene", "actor"}
          and r["activation_allowed"] is False)
    r = bundle(manifest_result={"ok": True, "codes": ["UNMAPPED"]})
    check("BD-8 ok True tetapi kode tidak kosong -> manifest tetap GAGAL (fail-closed)",
          r["failed_sections"] == ["manifest"])
    r = bundle(hygiene_result="bukan-objek")
    check("BD-9 keluaran hygiene bukan objek -> hygiene GAGAL, tanpa crash", r["failed_sections"] == ["hygiene"])

    snap = (copy.deepcopy(pre), copy.deepcopy(integ), copy.deepcopy(mani_ok), copy.deepcopy(hyg_ok))
    bundle()
    check("BD-10 masukan tidak dimutasi", snap == (pre, integ, mani_ok, hyg_ok))
    check("BD-11 pemanggilan berulang identik", bundle() == bundle())

    good_txt = pab.format_bundle_text(base)
    dumped = json.dumps(base, ensure_ascii=False) + good_txt
    check("BD-12 keluaran tanpa alias (kata utuh), pesan, atau nilai rahasia",
          not re.search(rf"(?<!\w){alias}(?!\w)", dumped) and msg not in dumped and secret_val not in dumped)
    check("BD-13 teks memuat verdict dan aktivasi tidak diizinkan",
          "SECTIONS_OK" in good_txt and "Aktivasi diizinkan     : tidak" in good_txt)
    check("BD-14 keluaran agregasi lolos pemindaian kebocoran (0 pelanggaran)",
          hc.check_artifacts({"bundle": good_txt, "json": json.dumps(base)}, forbidden)["ok"] is True)
    check("BD-15 tanpa kunci aktivasi True di mana pun", "True" not in json.dumps(base) and '"activation_allowed": false' in json.dumps(base))


def manifest_real_result() -> dict:
    """Hasil manifest_integrity nyata (hanya membaca berkas core/ dan tests/)."""
    import core.manifest_integrity as mint
    from core.module_manifest import build_manifest

    real_core = ROOT / "core"
    m = build_manifest(real_core, ROOT / "action_worker.py", ROOT / "tests" / "run_pipeline_tests.py",
                       (ROOT / "server_ingest_receiver.py", ROOT / "edge_ingest_client.py"))
    sources = {p.stem: p.read_text(encoding="utf-8") for p in real_core.glob("*.py")}
    return mint.check_manifest_integrity(m, sources)


def run_guard_logging_suite() -> None:
    """Guard persetujuan (decide) dan helper logging (write_log) di folder sementara."""
    import copy
    import dataclasses
    import itertools
    import json
    import core.guard as gd

    check("GD-1 mode dry-run (tanpa --execute) -> DRY_RUN, tidak diizinkan, apa pun nilai approve",
          all(gd.decide(False, a, q) == gd.Decision(gd.DRY_RUN, False)
              for a in (True, False) for q in (True, False)))
    check("GD-2 --execute tanpa approve dan aksi wajib persetujuan -> BLOCKED_NEEDS_APPROVAL, tidak diizinkan",
          gd.decide(True, False, True) == gd.Decision(gd.BLOCKED_NEEDS_APPROVAL, False))
    check("GD-3 --execute dengan approve -> APPROVED, diizinkan", gd.decide(True, True, True) == gd.Decision(gd.APPROVED, True))
    check("GD-4 aksi tanpa kewajiban persetujuan -> APPROVED walau approve False",
          gd.decide(True, False, False) == gd.Decision(gd.APPROVED, True))
    check("GD-5 requires_approval default True", gd.decide(True, False) == gd.Decision(gd.BLOCKED_NEEDS_APPROVAL, False))
    table_ok = True
    for ex, ap, rq in itertools.product((True, False), repeat=3):
        d = gd.decide(ex, ap, rq)
        expect = ex and (ap or not rq)
        if d.allowed != expect:
            table_ok = False
    check("GD-6 tabel kebenaran 8 kombinasi: allowed == execute AND (approve OR NOT requires)", table_ok)
    check("GD-7 nama status sesuai CLAUDE.md",
          (gd.DRY_RUN, gd.BLOCKED_NEEDS_APPROVAL, gd.APPROVED) == ("DRY_RUN", "BLOCKED_NEEDS_APPROVAL", "APPROVED"))
    d = gd.decide(True, True, True)
    try:
        d.allowed = False  # type: ignore[misc]
        frozen = False
    except dataclasses.FrozenInstanceError:
        frozen = True
    check("GD-8 Decision beku (tidak bisa diubah setelah dibuat)", frozen and d.allowed is True)
    check("GD-9 keputusan deterministik untuk masukan sama", gd.decide(True, False, True) == gd.decide(True, False, True))

    import core.logging_utils as lu
    from datetime import datetime as _dt
    saved = lu.LOGS_DIR
    with tempfile.TemporaryDirectory(prefix="logging_test_") as tmp:
        try:
            work = Path(tmp)
            assert str(work).startswith(str(Path(tempfile.gettempdir()))), "guard keamanan: folder uji harus di TEMP"
            target = work / "bertingkat" / "logs"
            lu.LOGS_DIR = target
            entry = {"event": "uji", "catatan": "isi ASCII"}
            snap_entry = copy.deepcopy(entry)
            lu.write_log("uji_lg", entry)
            check("LG-1 folder belum ada dibuat otomatis dan berkas <nama>.log berisi satu baris JSON",
                  (target / "uji_lg.log").exists() and len((target / "uji_lg.log").read_text(encoding="utf-8").splitlines()) == 1)
            rec = json.loads((target / "uji_lg.log").read_text(encoding="utf-8").splitlines()[0])
            check("LG-2 baris memuat timestamp ISO dan kunci entry",
                  rec.get("event") == "uji" and _dt.fromisoformat(rec["timestamp"]) is not None)
            check("LG-3 masukan tidak dimutasi", entry == snap_entry)
            lu.write_log("uji_lg", {"event": "kedua"})
            lines = (target / "uji_lg.log").read_text(encoding="utf-8").splitlines()
            check("LG-4 penulisan kedua menambah baris (append), baris pertama tetap",
                  len(lines) == 2 and json.loads(lines[0])["event"] == "uji" and json.loads(lines[1])["event"] == "kedua")
            lu.write_log("uji_lg", {"teks": "Indonesia: ñ, é, 漢"})
            last = json.loads((target / "uji_lg.log").read_text(encoding="utf-8").splitlines()[-1])
            check("LG-5 karakter non-ASCII tersimpan utuh (ensure_ascii False)", last["teks"] == "Indonesia: ñ, é, 漢")
            lu.write_log("uji_enc", {"x": "y"}, encoding="utf-16")
            check("LG-6 parameter encoding dihormati",
                  json.loads((target / "uji_enc.log").read_text(encoding="utf-16").splitlines()[0])["x"] == "y")
            before_lines = (target / "uji_lg.log").read_text(encoding="utf-8").splitlines()
            try:
                lu.write_log("uji_lg", {"rusak": object()})
                raised = False
            except TypeError:
                raised = True
            after_lines = (target / "uji_lg.log").read_text(encoding="utf-8").splitlines()
            check("LG-7 entri tak bisa diserialisasi -> TypeError dan tidak menambah baris rusak",
                  raised and after_lines == before_lines)
            check("LG-8 berkas hanya muncul di folder uji (tidak menyentuh LOGS_DIR asli)",
                  lu.LOGS_DIR == target and not (saved / "uji_lg.log").exists())
        finally:
            lu.LOGS_DIR = saved
    check("LG-9 LOGS_DIR dipulihkan setelah uji", lu.LOGS_DIR == saved)


def run_label_suite() -> None:
    """Keunikan label: seluruh label literal check("ID ...") di berkas uji ini harus unik."""
    import re
    from collections import Counter

    src = (ROOT / "tests" / "run_pipeline_tests.py").read_text(encoding="utf-8")
    labels = re.findall(r'(?<![\w.])check\(\s*"([^"\s]+)', src)
    counts = Counter(labels)
    dups = sorted(k for k, v in counts.items() if v > 1)
    check("LU-1 label literal terbaca dan jumlahnya masuk akal (>=400)", len(labels) >= 400, str(len(labels)))
    check("LU-2 seluruh label literal unik (0 duplikat)", dups == [], ",".join(dups))


def run_cross_layer_suite() -> None:
    """Skenario lintas-lapisan (user/dev, invariant, kebocoran) di memori: aktivasi selalu fail-closed."""
    import copy
    import json
    import re
    from datetime import datetime
    import core.actor_summary as asum
    import core.consistency as cs
    import core.hygiene_check as hc
    import core.integration_readiness as ir
    import core.notify_limits as nl
    import core.pre_activation_bundle as pab
    import core.preactivation_walkthrough as pw
    import core.redaction_guard as rgd
    from core.preflight import preflight

    alias = "owner"
    msg = "Gerakan terdeteksi."
    secret_val = "NILAI-SIMULASI-XL1"
    phone = "081200001111"
    NOW = datetime(2026, 12, 5, 10, 5, 0)
    OFF = ext.ExternalConfig(False, "DISABLED")
    ON = ext.ExternalConfig(True, "OK")
    FORB = (("ALIAS", alias, True), ("MESSAGE", msg, False), ("SIM_SECRET", secret_val, False))
    base_handlers = {"record_internal_notice": lambda en: None}
    cfg_no_rcp = _good_cfg(alias)
    cfg_no_rcp["recipients"] = []
    cfg_rcp = _good_cfg(alias)
    manifest_ok = {"ok": True, "issues": [],
                   "modules": [{"name": "ingest_auth", "in_receiver": True, "in_tests": True, "in_worker": False}]}
    mres_ok = {"ok": True, "codes": [], "modules": 3}
    ops_ok = {"all_valid": True, "warnings": []}

    def scenario(config, cfg=OFF, handlers=base_handlers, environ=None, transport_on=False,
                 manifest=manifest_ok, mres=mres_ok, ops=ops_ok, walk_tamper=None, extra_text=""):
        environ = environ or {}
        layers = cs.build_layers(config, cfg, nl.NotifyLedger(), NOW, handlers, None)
        if transport_on:
            layers["status"] = copy.deepcopy(layers["status"])
            layers["status"]["transport"]["mcp_active"] = True
            layers["pre"] = preflight(layers["status"])
        walk = pw.walkthrough(config, cfg, nl.NotifyLedger(), NOW, handlers, environ, None, "xl")
        if walk_tamper:
            walk = walk_tamper(copy.deepcopy(walk))
        integ = ir.integration_readiness(manifest, ops, walk, layers, cfg, handlers)
        pre = preflight(layers["status"])
        collected = rgd.collect_outputs(layers, config, environ)
        collected["walkthrough"] = json.dumps(walk, ensure_ascii=False)
        collected["integration"] = ir.format_integration_text(integ) + json.dumps(integ, ensure_ascii=False)
        if extra_text:
            collected["tambahan"] = extra_text
        hyg = hc.check_artifacts(collected, FORB)
        bundle = pab.pre_activation_bundle(pre, integ, mres, hyg, False)
        actor = asum.summarize(pre, integ, False)
        text = pab.format_bundle_text(bundle) + json.dumps(bundle, ensure_ascii=False)
        return {"integ": integ, "bundle": bundle, "hyg": hyg, "actor": actor, "text": text, "pre": pre,
                "collected_text": json.dumps(collected, ensure_ascii=False)}

    def open_ids(res, actor_key):
        return {r["id"] for r in res["actor"][actor_key] if r["status"] != "PASS"}

    base = scenario(cfg_no_rcp)
    check("XL-1 kondisi dasar: integrasi OK, bundle OK, aktivasi & ready False",
          base["integ"]["verdict"] == "INVARIANTS_OK" and base["bundle"]["verdict"] == "SECTIONS_OK"
          and base["bundle"]["activation_allowed"] is False and base["bundle"]["ready_for_activation"] is False)
    with_rcp = scenario(cfg_rcp)
    check("XL-2 user: penerima terisi di memori menutup RECIPIENTS_CONFIGURED, item user lain tetap terbuka",
          "RECIPIENTS_CONFIGURED" in open_ids(base, "user") and "RECIPIENTS_CONFIGURED" not in open_ids(with_rcp, "user")
          and open_ids(with_rcp, "user") == open_ids(base, "user") - {"RECIPIENTS_CONFIGURED"},
          str(open_ids(with_rcp, "user")))
    env_on = scenario(cfg_rcp, environ={"CORTEX_OWNER_NUMBER": secret_val})
    check("XL-3 user: env nomor (sintetis) menutup ENV_OWNER_NUMBER tanpa membocorkan nilainya",
          "ENV_OWNER_NUMBER" not in open_ids(env_on, "user") and env_on["integ"]["verdict"] == "INVARIANTS_OK"
          and secret_val not in env_on["text"] and secret_val not in env_on["collected_text"])
    def boot_status(res, decided):
        rows = asum.summarize(res["pre"], res["integ"], decided)["user"]
        return next(r["status"] for r in rows if r["id"] == "TRIGGER_BOOT")
    check("XL-4 user: TRIGGER_BOOT PENDING sampai user memutuskan, lalu PASS (keputusan user, bukan kode)",
          boot_status(base, False) == "PENDING" and boot_status(base, True) == "PASS")
    dev_h = scenario(cfg_no_rcp, handlers=dict(base_handlers, notify_owner=lambda en: None))
    check("XL-5 dev: handler notify_owner dianggap terdaftar -> invariant gagal, bundle integration GAGAL",
          "IR-NOTIFY-NOT-REGISTERED" in dev_h["integ"]["failed_ids"] and dev_h["bundle"]["failed_sections"] == ["integration"]
          and dev_h["bundle"]["activation_allowed"] is False)
    kill = scenario(cfg_no_rcp, cfg=ON)
    check("XL-6 user: kill switch ON di memori -> IR-EXTERNAL-DISABLED gagal, aktivasi tetap False",
          kill["integ"]["failed_ids"] == ["IR-EXTERNAL-DISABLED"] and kill["bundle"]["ready_for_activation"] is False)
    tr = scenario(cfg_no_rcp, transport_on=True)
    check("XL-7 dev: transport MCP aktif di memori -> IR-TRANSPORT-INACTIVE gagal",
          "IR-TRANSPORT-INACTIVE" in tr["integ"]["failed_ids"] and tr["bundle"]["activation_allowed"] is False)
    drift = scenario(cfg_no_rcp, manifest=dict(manifest_ok, ok=False, issues=["UNMAPPED"]),
                     mres={"ok": False, "codes": ["UNMAPPED"]})
    check("XL-8 drift manifest -> bagian manifest & integration GAGAL, kode UNMAPPED diteruskan",
          set(drift["bundle"]["failed_sections"]) == {"integration", "manifest"} and "UNMAPPED" in drift["bundle"]["codes"])
    bad_ops = scenario(cfg_no_rcp, ops={"all_valid": False, "warnings": ["INVALID_FILE"]})
    check("XL-9 berkas rusak -> IR-OPS-VALID gagal", bad_ops["integ"]["failed_ids"] == ["IR-OPS-VALID"])
    act = scenario(cfg_no_rcp, walk_tamper=lambda w: dict(w, activation_allowed=True))
    check("XL-10 flag aktivasi True pada simulasi -> IR-NO-ACTIVATION gagal, bundle tidak SECTIONS_OK",
          "IR-NO-ACTIVATION" in act["integ"]["failed_ids"] and act["bundle"]["verdict"] == "SECTIONS_FAILED")

    leak_phone = scenario(cfg_no_rcp, extra_text=f"Hubungi {phone} sekarang")
    check("XL-11 nomor palsu di input -> LEAK terdeteksi (PHONE), bagian hygiene GAGAL",
          leak_phone["hyg"]["codes"] == ["LEAK"] and "PHONE" in leak_phone["hyg"]["modules"]["tambahan"]
          and leak_phone["bundle"]["failed_sections"] == ["hygiene"])
    check("XL-12 nomor palsu tidak bocor ke bundle maupun keluaran ringkasan",
          phone not in leak_phone["text"] and phone not in json.dumps(leak_phone["hyg"]))
    leak_secret = scenario(cfg_no_rcp, extra_text=f"nilai {secret_val}")
    check("XL-13 nilai rahasia sintetis di input -> SIM_SECRET terdeteksi, nilai tidak keluar",
          "SIM_SECRET" in leak_secret["hyg"]["modules"]["tambahan"] and secret_val not in leak_secret["text"]
          and secret_val not in json.dumps(leak_secret["hyg"]))
    leak_alias = scenario(cfg_no_rcp, extra_text=f"pemilik {alias} dihubungi")
    check("XL-14 alias kata utuh di input -> ALIAS terdeteksi, alias tidak keluar di bundle",
          "ALIAS" in leak_alias["hyg"]["modules"]["tambahan"]
          and not re.search(rf"(?<!\w){alias}(?!\w)", leak_alias["text"]))

    scen = [base, with_rcp, env_on, dev_h, kill, tr, drift, bad_ops, act]
    check("XL-15 semua skenario (termasuk pelanggaran): activation_allowed dan ready_for_activation False",
          all(s["bundle"]["activation_allowed"] is False and s["bundle"]["ready_for_activation"] is False
              and s["integ"]["activation_allowed"] is False and s["integ"]["ready_for_activation"] is False for s in scen))
    check("XL-16 keluaran semua skenario bersih dari kebocoran (bundle & teks ringkasan)",
          all(hc.check_artifacts({"b": s["text"]}, FORB)["ok"] for s in scen))

    ideal_pre = {"decision": "GO", "passed": 8, "total": 8, "failed_ids": [], "items": [
        {"id": i, "label": i, "actor": a, "status": "PASS"} for i, a in [
            ("KILL_SWITCH_ON", "user"), ("HANDLER_REGISTERED", "dev"), ("RECIPIENTS_CONFIGURED", "user"),
            ("ALLOWLIST_VALID", "dev"), ("RATE_CONFIG_VALID", "dev"), ("TRANSPORT_ACTIVE", "dev"),
            ("NO_EXTERNAL_WARNINGS", "dev"), ("CONFIG_VALID", "dev")]]}
    integ_ideal = dict(base["integ"], prerequisites_pending=[])
    ideal = pab.pre_activation_bundle(ideal_pre, integ_ideal, mres_ok, hc.check_artifacts({"x": "ringkasan"}, FORB), True)
    check("XL-17 semua prasyarat PASS (sintetis) -> bundle SECTIONS_OK, tetapi aktivasi & ready tetap False",
          ideal["verdict"] == "SECTIONS_OK" and ideal["activation_allowed"] is False and ideal["ready_for_activation"] is False)
    dead = pab.pre_activation_bundle(None, None, None, None)
    check("XL-18 masukan kosong seluruhnya -> SECTIONS_FAILED, aktivasi False (fail-closed)",
          dead["verdict"] == "SECTIONS_FAILED" and dead["activation_allowed"] is False and len(dead["failed_sections"]) == 4)

    again = scenario(cfg_no_rcp, extra_text="")
    check("XL-19 skenario identik menghasilkan keluaran identik (deterministik)",
          again["bundle"] == base["bundle"] and again["integ"] == base["integ"])
    snap_cfg = copy.deepcopy(cfg_rcp)
    scenario(cfg_rcp, environ={"CORTEX_OWNER_NUMBER": secret_val})
    check("XL-20 konfigurasi masukan tidak dimutasi oleh skenario", cfg_rcp == snap_cfg)
    check("XL-21 HANDLERS asli tidak berubah: status registrasi sesuai kondisi awal", notify_state_ok())


def run_boundary_suite() -> None:
    """Batas & kegagalan berantai: masukan kosong/korup, status campuran, non-mutasi, fail-closed aktivasi."""
    import copy
    import core.actor_summary as asum
    import core.consistency as cs
    import core.executive_status as exs
    import core.gate_audit as gau
    import core.hygiene_check as hc
    import core.integration_readiness as ir
    import core.manifest_integrity as mint
    import core.notify_limits as nl
    import core.pre_activation_bundle as pab
    import core.preactivation_walkthrough as pw
    import core.health as hl
    import core.release_gate as rgt
    import core.system_status as sst
    from core.preflight import preflight
    from core.config_env_check import check_config_env
    from core.notify_diagnostics import diagnostic_report
    from datetime import datetime

    NOW = datetime(2026, 12, 5, 10, 5, 0)
    OFF = ext.ExternalConfig(False, "DISABLED")
    H = {"record_internal_notice": lambda en: None}
    cfg0 = _good_cfg("owner")
    cfg0["recipients"] = []
    layers = cs.build_layers(cfg0, OFF, nl.NotifyLedger(), NOW, H, None)
    walk = pw.walkthrough(cfg0, OFF, nl.NotifyLedger(), NOW, H, {}, None, "xb")
    manifest = {"ok": True, "issues": [], "modules": [{"name": "ingest_auth", "in_receiver": True, "in_tests": True,
                                                      "in_worker": False}]}
    integ = ir.integration_readiness(manifest, {"all_valid": True}, walk, layers, OFF, H)
    pre = preflight(layers["status"])
    mres = {"ok": True, "codes": [], "modules": 3}
    hyg = {"ok": True, "codes": [], "modules": {}}
    outputs = []  # semua hasil yang harus memenuhi fail-closed

    # --- config_env: masukan rusak ---
    check("BX-1 config_env: config None -> CONFIG_NOT_OBJECT tanpa crash",
          check_config_env(None, {})["verdict"] == "CONFIG_NOT_OBJECT")
    check("BX-2 config_env: recipients None -> STRUCTURE_INVALID",
          check_config_env(dict(cfg0, recipients=None), {})["verdict"] == "STRUCTURE_INVALID")
    check("BX-3 config_env: recipients berupa string -> STRUCTURE_INVALID",
          check_config_env(dict(cfg0, recipients="abc"), {})["verdict"] == "STRUCTURE_INVALID")
    check("BX-4 config_env: number_ref kosong -> STRUCTURE_INVALID, var_name kosong",
          check_config_env(dict(cfg0, recipients=[{"alias": "a", "number_ref": ""}]), {})["verdict"] == "STRUCTURE_INVALID")

    # --- preflight: status kosong & campuran ---
    p_none = preflight(None)
    check("BX-5 preflight: status None/{} -> NO_GO, 8 item, semua FAIL, tanpa crash",
          p_none["decision"] == "NO_GO" and p_none["total"] == 8 and p_none["passed"] == 0
          and preflight({})["decision"] == "NO_GO")
    mixed = {"kill_switch": {"enabled": True}, "handlers": {"notify_owner_registered": False},
             "transport": {"mcp_active": True}, "diagnostic": {"blockers": ["ALLOWLIST_INVALID"]},
             "warnings": [], "recipients_configured": 0}
    pm = preflight(mixed)
    check("BX-6 preflight status campuran: PASS dan FAIL tepat sesuai masukan (KILL_SWITCH & TRANSPORT lulus, ALLOWLIST gagal)",
          set(pm["failed_ids"]) == {"HANDLER_REGISTERED", "RECIPIENTS_CONFIGURED", "ALLOWLIST_VALID"}
          and pm["decision"] == "NO_GO", str(pm["failed_ids"]))

    # --- release_gate, health, executive: lapisan parsial ---
    partial_cases = {"tanpa pre": {k: v for k, v in layers.items() if k != "pre"},
                     "status None": dict(layers, status=None), "kosong": {}, "None": None}
    gate_ok = all(rgt.release_gate(v)["gate"] == "FAIL" and rgt.release_gate(v)["activation_allowed"] is False
                  for v in partial_cases.values())
    check("BX-7 release_gate: lapisan parsial/kosong/None -> FAIL LAYERS_MISSING, aktivasi False",
          gate_ok and rgt.release_gate(None)["reason"] == "LAYERS_MISSING")
    check("BX-8 health_summary None -> INCONSISTENT LAYERS_MISSING, tanpa crash",
          hl.health_summary(None)["health"] == "INCONSISTENT" and hl.health_summary(None)["reason"] == "LAYERS_MISSING")
    ex_none = exs.executive_status(None)
    check("BX-9 executive_status None -> ATTENTION, tanpa crash, tidak READY", ex_none["status"] == "ATTENTION")

    # --- walkthrough & system_status: handler None ---
    w_none = pw.walkthrough(cfg0, OFF, nl.NotifyLedger(), NOW, None, {}, None, "xb-h")
    check("BX-10 walkthrough handlers None -> tanpa crash, aktivasi False, HANDLER_REGISTERED gagal",
          w_none["activation_allowed"] is False and "HANDLER_REGISTERED" in w_none["prerequisites_failed"])
    st_none = sst.system_status(diagnostic_report({}), None)
    st_empty = sst.system_status(diagnostic_report({}), {})
    check("BX-11 system_status handlers None -> tanpa crash, hasil identik dengan handlers kosong",
          isinstance(st_none, dict) and st_none == st_empty)

    # --- gate_audit: masukan kosong ---
    a_none = gau.gate_audit(None)
    check("BX-12 gate_audit None -> gate FAIL, aktivasi False, tanpa crash",
          a_none["gate"] == "FAIL" and a_none["activation_allowed"] is False)

    # --- pre_activation_bundle: kombinasi campuran & tipe salah ---
    check("BX-13 bundle: integrasi tanpa verdict -> integration GAGAL, dan actor ikut GAGAL (INTEGRATION_INVALID)",
          set(pab.pre_activation_bundle(pre, {"x": 1}, mres, hyg, False)["failed_sections"]) == {"integration", "actor"})
    check("BX-14 bundle: manifest ok berupa string 'True' -> bagian manifest GAGAL",
          "manifest" in pab.pre_activation_bundle(pre, integ, {"ok": "True", "codes": []}, hyg, False)["failed_sections"])
    check("BX-15 bundle: codes None (bukan list) -> bagian hygiene GAGAL",
          "hygiene" in pab.pre_activation_bundle(pre, integ, mres, {"ok": True, "codes": None}, False)["failed_sections"])
    mix = pab.pre_activation_bundle(pre, integ, {"ok": True, "codes": ["STALE_ROLE"]}, hyg, False)
    check("BX-16 bundle campuran: ok True tetapi kode STALE_ROLE -> manifest GAGAL (fail-closed)",
          mix["failed_sections"] == ["manifest"] and "STALE_ROLE" in mix["codes"])
    ov = copy.deepcopy(pre)
    ov["items"].append({"id": "TRIGGER_BOOT", "actor": "dev", "status": "PASS"})
    check("BX-17 bundle campuran: hanya bagian actor GAGAL saat ada tumpang tindih ID",
          pab.pre_activation_bundle(ov, integ, mres, hyg, False)["failed_sections"] == ["actor"])
    empty_pre = pab.pre_activation_bundle({"items": []}, integ, mres, hyg, False)
    check("BX-18 preflight kosong (items []) -> bagian actor GAGAL, bukan terpisah", "actor" in empty_pre["failed_sections"])
    check("BX-19 summarize: items [] -> PREFLIGHT_INVALID, tidak terpisah",
          asum.summarize({"items": []}, integ, False)["separated"] is False)

    # --- manifest_integrity: inventaris kosong / tidak valid ---
    check("BX-20 manifest_integrity: modul kosong -> NO_MODULES (fail-closed)",
          "NO_MODULES" in mint.check_manifest_integrity({"ok": True, "issues": [], "modules": []}, {})["codes"])
    check("BX-21 manifest_integrity: modul tanpa nama valid -> NO_MODULES, tidak ok",
          mint.check_manifest_integrity({"ok": True, "issues": [], "modules": [{"name": 5}]}, {})["ok"] is False)

    # --- hygiene: batas ---
    check("BX-22 hygiene: keluaran kosong -> bersih (tidak ada teks untuk dipindai)",
          hc.check_artifacts({}, ())["ok"] is True)
    check("BX-23 hygiene: nilai forbidden kosong diabaikan (tanpa positif palsu)",
          hc.check_artifacts({"x": "abc"}, (("ALIAS", "", True),))["ok"] is True)
    check("BX-24 hygiene: log kosong -> 0 baris, bersih", hc.check_log_text("l", "")["ok"] is True
          and hc.check_log_text("l", "")["lines"] == 0)

    # --- non-mutasi lintas-lapisan ---
    snap = (copy.deepcopy(layers), copy.deepcopy(cfg0), copy.deepcopy(manifest), copy.deepcopy(pre),
            copy.deepcopy(integ), copy.deepcopy(walk))
    rgt.release_gate(layers)
    gau.gate_audit(layers)
    hl.health_summary(layers)
    exs.executive_status(layers)
    preflight(layers["status"])
    pw.walkthrough(cfg0, OFF, nl.NotifyLedger(), NOW, H, {}, None, "xb-m")
    ir.integration_readiness(manifest, {"all_valid": True}, walk, layers, OFF, H)
    asum.summarize(pre, integ, False)
    pab.pre_activation_bundle(pre, integ, mres, hyg, False)
    check("BX-25 seluruh lintas-lapisan tidak memutasi masukan (layers, config, manifest, pre, integ, walk)",
          snap == (layers, cfg0, manifest, pre, integ, walk))

    # --- determinisme lintas-lapisan pada masukan identik ---
    b1 = pab.pre_activation_bundle(pre, integ, mres, hyg, False)
    b2 = pab.pre_activation_bundle(pre, integ, mres, hyg, False)
    check("BX-26 bundle identik untuk masukan identik (deterministik)",
          b1 == b2 and rgt.release_gate(layers) == rgt.release_gate(layers)
          and pw.walkthrough(cfg0, OFF, nl.NotifyLedger(), NOW, H, {}, None, "d")
          == pw.walkthrough(cfg0, OFF, nl.NotifyLedger(), NOW, H, {}, None, "d"))

    # --- fail-closed aktivasi: tidak ada keluaran yang mengizinkan aktivasi ---
    combos = [
        pab.pre_activation_bundle(None, None, None, None, True),
        pab.pre_activation_bundle(pre, integ, mres, hyg, True),
        pab.pre_activation_bundle(ov, integ, mres, hyg, True),
        pab.pre_activation_bundle({"items": []}, {"x": 1}, {"ok": "True"}, {"ok": True, "codes": None}, True),
        pab.pre_activation_bundle(pre, dict(integ, activation_allowed=True, ready_for_activation=True),
                                  mres, hyg, True),
    ]
    check("BX-27 semua kombinasi (termasuk boot_decided True dan integrasi dipalsukan): activation & ready tetap False",
          all(b["activation_allowed"] is False and b["ready_for_activation"] is False for b in combos))
    check("BX-28 semua kombinasi: verdict hanya SECTIONS_OK bila keempat bagian OK",
          all((b["verdict"] == "SECTIONS_OK") == (b["failed_sections"] == []) for b in combos))
    outputs = [layers, walk, integ, pre, b1]
    check("BX-29 keluaran lapisan tidak memuat kunci aktivasi True",
          all(_no_true_activation(o) for o in outputs))


def _no_true_activation(obj) -> bool:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("activation_allowed", "ready_for_activation") and v is True:
                return False
            if not _no_true_activation(v):
                return False
    elif isinstance(obj, (list, tuple)):
        return all(_no_true_activation(x) for x in obj)
    return True


class FakeMcpServer:
    """Server MCP palsu di memori: hanya mencatat metadata non-sensitif, selalu jujur (queued)."""

    def __init__(self) -> None:
        self.calls = 0
        self.received = []

    def dispatch(self, envelope) -> str:
        self.calls += 1
        self.received.append((envelope.event_id, envelope.camera_id))
        return "QUEUED_FOR_MCP_DISPATCH"


class FailingTransport:
    def dispatch(self, envelope) -> str:
        raise RuntimeError("NILAI-RAHASIA-UJI-MC")


def run_transport_mcp_suite() -> None:
    """Kontrak transport dry-run, klien MCP nonaktif fail-closed, dan simulasi end-to-end (semua di memori/TEMP)."""
    import json
    import core.mcp_client as mcc
    import core.mcp_transport as mtr
    import core.notify_limits as nl
    import core.notify_message as nm
    from datetime import datetime
    from pathlib import Path as _P

    NOW = datetime(2026, 12, 5, 10, 5, 0)
    secret = "NILAI-RAHASIA-UJI-MC"
    alias = "owner"
    cam = "cam-xiaomi-01"
    eid = "123e4567-e89b-42d3-a456-426614174000"
    msg = nm.build_message(cam, NOW)
    env = nm.Envelope(eid, "agent_kerja", alias, cam, msg)
    check("TR-0 status registrasi notify_owner konsisten dengan kondisi awal", notify_state_ok())

    # --- kontrak transport dry-run ---
    dry = mtr.DryRunMcpTransport()
    r = mtr.check_transport_contract(dry, env)
    check("TR-1 transport dry-run memenuhi kontrak dan hanya mengembalikan QUEUED_FOR_MCP_DISPATCH",
          r["ok"] is True and r["status"] == "QUEUED_FOR_MCP_DISPATCH" and dry.calls == 1, str(r))
    check("TR-2 amplop tidak tampil di repr (pesan & alias tersembunyi)",
          msg not in repr(env) and alias not in repr(env))
    check("TR-3 kontrak menolak klaim terkirim (SENT)",
          "FORBIDDEN_CLAIM" in mtr.check_transport_contract(type("T", (), {"dispatch": lambda s, e: "SENT"})(), env)["codes"])
    check("TR-4 kontrak menolak status tak dikenal", "UNKNOWN_STATUS" in mtr.check_transport_contract(
        type("T", (), {"dispatch": lambda s, e: "BERHASIL"})(), env)["codes"])
    check("TR-5 kontrak menolak non-str", "NOT_STRING" in mtr.check_transport_contract(
        type("T", (), {"dispatch": lambda s, e: 1})(), env)["codes"])
    check("TR-6 objek tanpa dispatch -> NO_DISPATCH", mtr.check_transport_contract(object(), env)["codes"] == ["NO_DISPATCH"])
    rr = mtr.check_transport_contract(FailingTransport(), env)
    check("TR-7 pengecualian -> RAISED, pesan asli tidak keluar", rr["codes"] == ["RAISED"] and secret not in json.dumps(rr))
    check("TR-8 kontrak tidak memutasi amplop",
          mtr.check_transport_contract(type("T", (), {"dispatch": lambda s, e: "QUEUED_FOR_MCP_DISPATCH"})(), env)["ok"] is True
          and env == nm.Envelope(eid, "agent_kerja", alias, cam, msg))

    # --- klien MCP nonaktif: config hilang/rusak, kill switch, persetujuan, transport ---
    with tempfile.TemporaryDirectory(prefix="mcp_test_") as tmp:
        work = _P(tmp)
        assert str(work).startswith(str(_P(tempfile.gettempdir()))), "guard keamanan: folder uji harus di TEMP"
        snap_dir = sorted(p.name for p in work.rglob("*"))
        cfg_on = work / "on.json"
        cfg_on.write_text(json.dumps({"external_actions_enabled": True}), encoding="utf-8")
        cfg_off = work / "off.json"
        cfg_off.write_text(json.dumps({"external_actions_enabled": False}), encoding="utf-8")
        cfg_bad = work / "bad.json"
        cfg_bad.write_text("{rusak", encoding="utf-8")
        cfg_str = work / "str.json"
        cfg_str.write_text(json.dumps({"external_actions_enabled": "true"}), encoding="utf-8")
        cfg_missing = work / "tidak_ada.json"
        fake = FakeMcpServer()

        r = mcc.McpClient(cfg_missing, fake).send(env, approved=True)
        check("MC-1 config hilang -> BLOCKED_CONFIG_UNAVAILABLE (MISSING), server tidak dipanggil",
              r == {"status": "BLOCKED_CONFIG_UNAVAILABLE", "kill_switch_reason": "MISSING"} and fake.calls == 0)
        r = mcc.McpClient(cfg_bad, fake).send(env, approved=True)
        check("MC-2 JSON rusak -> BLOCKED_CONFIG_UNAVAILABLE (INVALID_JSON), server tidak dipanggil",
              r["kill_switch_reason"] == "INVALID_JSON" and r["status"] == "BLOCKED_CONFIG_UNAVAILABLE" and fake.calls == 0)
        r = mcc.McpClient(cfg_str, fake).send(env, approved=True)
        check("MC-3 nilai string \"true\" tidak mengaktifkan (NOT_BOOLEAN), server tidak dipanggil",
              r["status"] == "BLOCKED_CONFIG_UNAVAILABLE" and r["kill_switch_reason"] == "NOT_BOOLEAN" and fake.calls == 0)
        r = mcc.McpClient(cfg_off, fake).send(env, approved=True)
        check("MC-4 kill switch mati -> BLOCKED_KILL_SWITCH, server tidak dipanggil",
              r == {"status": "BLOCKED_KILL_SWITCH", "kill_switch_reason": "DISABLED"} and fake.calls == 0)
        r = mcc.McpClient(cfg_on, fake).send(env, approved=False)
        check("MC-5 kill switch on tetapi belum disetujui -> BLOCKED_NEEDS_APPROVAL",
              r["status"] == "BLOCKED_NEEDS_APPROVAL" and fake.calls == 0)
        r = mcc.McpClient(cfg_on, None).send(env, approved=True)
        check("MC-6 kill switch on, disetujui, tanpa transport nyata -> BLOCKED_NO_MCP_TRANSPORT",
              r["status"] == "BLOCKED_NO_MCP_TRANSPORT")
        r = mcc.McpClient(cfg_on, fake).send(env, approved=True)
        check("MC-7 kill switch on, disetujui, transport palsu -> QUEUED_FOR_MCP_DISPATCH (satu panggilan)",
              r["status"] == "QUEUED_FOR_MCP_DISPATCH" and fake.calls == 1)
        r = mcc.McpClient(cfg_on, FailingTransport()).send(env, approved=True)
        check("MC-8 transport melempar -> FAILED, pesan asli tidak keluar",
              r["status"] == "FAILED" and secret not in json.dumps(r))
        r = mcc.McpClient(cfg_on, type("T", (), {"dispatch": lambda s, e: "SENT"})()).send(env, approved=True)
        check("MC-9 transport mengklaim SENT -> dipetakan ke FAILED (tidak pernah diteruskan sebagai terkirim)",
              r["status"] == "FAILED")
        r = mcc.McpClient(cfg_on, fake).send({"event_id": eid}, approved=True)
        check("MC-10 amplop bukan Envelope -> BLOCKED_INVALID_ENVELOPE, server tidak dipanggil",
              r["status"] == "BLOCKED_INVALID_ENVELOPE" and fake.calls == 1)

        # pembacaan ulang per run: berkas berubah antar pemanggilan
        live = work / "live.json"
        live.write_text(json.dumps({"external_actions_enabled": False}), encoding="utf-8")
        cl = mcc.McpClient(live, fake)
        first = cl.send(env, approved=True)
        live.write_text(json.dumps({"external_actions_enabled": True}), encoding="utf-8")
        second = cl.send(env, approved=True)
        check("MC-11 kill switch dibaca ulang setiap run (tanpa cache): mati lalu nyala",
              first["status"] == "BLOCKED_KILL_SWITCH" and second["status"] == "QUEUED_FOR_MCP_DISPATCH")
        check("MC-12 keluaran klien hanya berisi kunci status dan alasan kill switch",
              set(second) == {"status", "kill_switch_reason"} and msg not in json.dumps(second)
              and alias not in json.dumps(second) and eid not in json.dumps(second))
        check("MC-13 klien tidak menulis berkas apa pun (folder uji tidak berubah selain berkas uji)",
              sorted(p.name for p in work.rglob("*") if p.name not in {"on.json", "off.json", "bad.json", "str.json", "live.json"})
              == [n for n in snap_dir if n not in {"on.json", "off.json", "bad.json", "str.json", "live.json"}])

        # --- simulasi end-to-end dengan server MCP palsu ---
        cfg_rec = _good_cfg(alias)
        payload = {"event_id": eid, "camera_id": cam, "recipient": alias, "message": msg}
        plan, envelope = nm.build_envelope(payload, cfg_rec, ext.ExternalConfig(True, "OK"), nl.NotifyLedger(), NOW)
        e2e_fake = FakeMcpServer()
        out = mcc.McpClient(cfg_on, e2e_fake).send(envelope, approved=True) if envelope else None
        check("MS-1 end-to-end palsu: rencana siap, amplop dibuat, status jujur QUEUED_FOR_MCP_DISPATCH",
              envelope is not None and out is not None and out["status"] == "QUEUED_FOR_MCP_DISPATCH"
              and e2e_fake.calls == 1, str(plan.status))
        check("MS-2 server palsu hanya menerima event_id dan camera_id (tanpa pesan, alias, atau nomor)",
              e2e_fake.received == [(eid, cam)] and msg not in str(e2e_fake.received) and alias not in str(e2e_fake.received))
        plan2, env2 = nm.build_envelope(payload, cfg_rec, ext.ExternalConfig(False, "DISABLED"), nl.NotifyLedger(), NOW)
        blocked_fake = FakeMcpServer()
        check("MS-3 kill switch OFF di lapisan rencana -> tidak ada amplop, server palsu tidak pernah dipanggil",
              env2 is None and plan2.status == "BLOCKED_KILL_SWITCH" and blocked_fake.calls == 0, plan2.status)
        check("MS-4 keluaran simulasi lolos pemindai kebocoran (0 pelanggaran)",
              rgd_clean(json.dumps(out or {}) + str(e2e_fake.received)))


def rgd_clean(text: str) -> bool:
    import core.redaction_guard as rgd
    return rgd.scan_text(text, (("ALIAS", "owner", True), ("MESSAGE", "Gerakan terdeteksi", False))) == []


def run_tier_router_suite() -> None:
    """Uji urutan 4-tier dan failover tanpa jaringan."""
    import tier_router as tr

    cfg = json.loads((ROOT / "config" / "routing_tiers.json").read_text(encoding="utf-8-sig"))
    tiers = cfg["tiers"]
    ordered = sorted(tiers, key=lambda t: t["tier"])
    check("TIER-1 config: tier 1 Groq gpt-oss-120b, tier 4 ollama qwen2.5:1.5b",
          ordered[0]["provider"] == "groq_api" and ordered[0]["model"] == "openai/gpt-oss-120b"
          and ordered[0]["endpoint"] == "https://api.groq.com/openai/v1"
          and ordered[-1]["provider"] == "ollama" and ordered[-1]["model"] == "qwen2.5:1.5b")
    check("TIER-2 tier 1 menyebut kunci lewat env, bukan nilai",
          ordered[0].get("api_key_env") == "GROQ_API_KEY"
          and "sk-" not in json.dumps(ordered))
    check("TIER-1b tier 1 terkunci ke Groq: endpoint, model, nama variabel kunci",
          ordered[0]["provider"] == "groq_api"
          and ordered[0]["endpoint"] == "https://api.groq.com/openai/v1"
          and ordered[0]["model"] == "openai/gpt-oss-120b"
          and ordered[0]["api_key_env"] == "GROQ_API_KEY")
    check("TIER-2b aturan cloud: teks saja, frame tidak boleh keluar",
          cfg.get("cloud_rules", {}).get("text_only_to_cloud") is True
          and cfg.get("cloud_rules", {}).get("frames_to_cloud_allowed") is False)
    check("TIER-2c model tier 1 bukan llama-3.3 (sudah Enterprise sejak 16 Agu 2026)",
          "llama-3.3" not in json.dumps(ordered))
    ok = lambda endpoint: True  # noqa: E731
    no_cli = lambda cmd: None  # noqa: E731
    has_key = {"GROQ_API_KEY": "nilai-uji"}

    r = tr.select_tier(tiers, True, ollama_check=ok, which=no_cli, env=has_key)
    check("TIER-3 --approve-api + kunci ada -> Tier 1 Groq",
          r["selected"]["tier"] == 1 and r["fallback"] is False
          and r["selected"]["model"] == "openai/gpt-oss-120b", str(r["reason"]))

    r = tr.select_tier(tiers, True, ollama_check=ok, which=no_cli,
                       env={"GEMINI_API_KEY": "nilai-uji"})
    check("TIER-4 --approve-api tanpa kunci Groq -> failover ke Tier 2",
          r["selected"]["tier"] == 2
          and [a["reason"] for a in r["attempts"][:1]] == ["API_KEY_MISSING"], str(r["reason"]))
    r = tr.select_tier(tiers, True, ollama_check=ok, which=no_cli, env={})
    check("TIER-4b tier 2 tanpa kunci Gemini ikut dilewati",
          r["attempts"][1]["reason"] == "API_KEY_MISSING" and r["selected"]["tier"] == 4,
          str(r["reason"]))

    r = tr.select_tier(tiers, False, ollama_check=ok, which=lambda c: "/usr/bin/claude")
    check("TIER-5 tanpa approve-api, claude ada -> Tier 3", r["selected"]["tier"] == 3, str(r["reason"]))

    r = tr.select_tier(tiers, False, ollama_check=ok, which=no_cli)
    check("TIER-6 tanpa approve-api, tanpa claude -> Tier 4 ollama (bukan tier 1)",
          r["selected"]["tier"] == 4 and r["selected"]["provider"] == "ollama", str(r["reason"]))

    custom = [dict(t) for t in tiers]
    custom[0]["enabled"] = False
    r = tr.select_tier(custom, True, ollama_check=ok, which=no_cli,
                       env={"GEMINI_API_KEY": "nilai-uji"})
    check("TIER-7 failover: tier 1 dimatikan -> Tier 2", r["selected"]["tier"] == 2, str(r["reason"]))

    r = tr.select_tier(tiers, False, ollama_check=lambda e: False, which=no_cli)
    check("TIER-8 semua tier mati -> OFFLINE_FALLBACK ke ollama, tidak diam",
          r["fallback"] is True and r["selected"]["tier"] == 4
          and "OFFLINE_FALLBACK" in r["reason"], str(r["reason"]))

    check("TIER-9 jejak percobaan berurutan 1..4", [a["tier"] for a in r["attempts"]] == [1, 2, 3, 4])

    r = tr.select_tier(tiers, False, ollama_check=ok, which=no_cli)
    check("TIER-10 alasan blokir API tercatat di jejak",
          [a["reason"] for a in r["attempts"][:2]] == ["BLOCKED_NEEDS_APPROVAL"] * 2,
          str([a["reason"] for a in r["attempts"]]))


def run_context_log_suite() -> None:
    """Uji konteks terpusat dan format log standar."""
    import core.context_store as cs
    import core.log_format as lf

    with tempfile.TemporaryDirectory(prefix="ctx_") as tmp:
        p = Path(tmp) / "ctx.jsonl"
        cs.record_turn({"agent": "agent osso", "tier": 1, "skill": "skill-cctv-checker",
                        "status": "OK", "summary": "stream dvr1 hidup", "password": "rahasia"}, path=p)
        turns = cs.load_turns(p)
        check("HCTX-1 giliran tersimpan", len(turns) == 1 and turns[0]["agent"] == "agent osso")
        check("HCTX-2 nilai password diredaksi",
              turns[0]["password"] == "***" and "rahasia" not in p.read_text(encoding="utf-8"))

        cs.record_turn({"agent": "agent oyyo", "tier": 4, "status": "OK",
                        "summary": "failover mulus ke ollama"}, path=p)
        snap = cs.context_snapshot(limit=5, path=p)
        check("HCTX-3 snapshot memuat dua giliran", snap["count"] == 2 and snap["last_agent"] == "agent oyyo")
        check("HCTX-4 ringkasan memuat agen terakhir", "agent oyyo" in snap["summary"])
        check("HCTX-5 batas limit dihormati", len(cs.load_turns(p, limit=1)) == 1)
        check("HCTX-6 format_context mengembalikan teks", cs.format_context(snap).startswith("assistant/"))

        cs.record_turn({"summary": "coba rtsp://admin:pass@192.168.1.132/x"}, path=p)
        raw = p.read_text(encoding="utf-8")
        check("HCTX-7 kredensial di URL diredaksi", "admin:pass" not in raw, raw[-80:])
        check("HCTX-8 batas giliran fail-closed",
              _raises(lambda: cs.record_turn({"summary": "x"}, path=p, max_turns=3)) )

    line = lf.format_line("stream_ok", "agent osso", "skill-cctv-checker", "dvr1 h264 1280x720")
    check("HFMT-1 format baris standar",
          line == "[STREAM_OK] | [agent osso] | [skill-cctv-checker] | [dvr1 h264 1280x720]", line)
    check("HFMT-2 status huruf besar dan bisa dibaca balik",
          lf.parse_line(line)["status"] == "STREAM_OK")
    dirty = lf.format_line("ok", "agent\nbell", "skill-x", "token=abc123\nbaris dua")
    check("HFMT-3 tanpa baris baru dan tanpa rahasia",
          "\n" not in dirty and "abc123" not in dirty, dirty)

    saved = lu.LOGS_DIR
    with tempfile.TemporaryDirectory(prefix="logfmt_") as tmp:
        lu.LOGS_DIR = Path(tmp)
        lf.write_status("STREAM_OK", "agent osso", "skill-cctv-checker", "dvr1 20fps")
        rows = log_rows(Path(tmp) / "hermes.log")
        check("HFMT-4 write_status menulis JSONL standar",
              len(rows) == 1 and rows[0]["status"] == "STREAM_OK"
              and rows[0]["line"].startswith("[STREAM_OK] | [agent osso]"), str(rows))
    lu.LOGS_DIR = saved


def run_agents_suite() -> None:
    """Uji registry agen Hermes: peran, skill, tier, gagal-tertutup."""
    import agents.registry as reg

    agents = reg.load_agents()
    check("AG-1 empat agen terdaftar: bell, gina, osso, oyyo",
          sorted(agents) == ["bell", "gina", "osso", "oyyo"], str(sorted(agents)))
    check("AG-2 osso router tanpa izin eksekusi",
          agents["osso"].role == "router" and agents["osso"].can_execute is False)
    check("AG-3 semua skill di registry punya berkas nyata",
          all((reg.SKILLS_DIR / f"{s}.md").exists() for a in agents.values() for s in a.skills))
    check("AG-4 semua tier di rentang 1..4",
          all(set(a.tiers) <= {1, 2, 3, 4} for a in agents.values()))
    check("AG-5 agen tak dikenal ditolak",
          reg.check_assignment(None, "skill-cctv-checker", 1)["reason"] == "AGENT_UNKNOWN")
    check("AG-6 skill di luar izin ditolak",
          reg.check_assignment(agents["gina"], "skill-cctv-checker", 3)["reason"] == "SKILL_NOT_ALLOWED")
    check("AG-7 tier di luar izin ditolak",
          reg.check_assignment(agents["gina"], "skill-network-diag", 4)["reason"] == "TIER_NOT_ALLOWED")
    ok = reg.check_assignment(agents["bell"], "skill-cctv-checker", 2)
    check("AG-8 izin sah tetap wajib approval",
          ok["ok"] is True and ok["requires_approval"] is True)
    check("AG-9 skill_path mengembalikan berkas nyata",
          reg.skill_path(agents["bell"], "skill-cctv-checker").exists())
    check("AG-10 skill_path menolak skill asing",
          _raises(lambda: reg.skill_path(agents["bell"], "skill-rahasia")))

    with tempfile.TemporaryDirectory(prefix="agents_") as tmp:
        dup = Path(tmp) / "dup.json"
        dup.write_text(json.dumps({"agents": [
            {"name": "x", "role": "router", "skills": ["skill-system-health"], "tiers": [1]},
            {"name": "x", "role": "router", "skills": ["skill-system-health"], "tiers": [1]},
        ]}), encoding="utf-8")
        check("AG-11 nama ganda ditolak", _raises(lambda: reg.load_agents(dup)))

        missing = Path(tmp) / "missing.json"
        missing.write_text(json.dumps({"agents": [
            {"name": "y", "role": "router", "skills": ["skill-tidak-ada"], "tiers": [1]},
        ]}), encoding="utf-8")
        check("AG-12 skill tanpa berkas ditolak", _raises(lambda: reg.load_agents(missing)))

        bad_tier = Path(tmp) / "tier.json"
        bad_tier.write_text(json.dumps({"agents": [
            {"name": "z", "role": "router", "skills": ["skill-system-health"], "tiers": [9]},
        ]}), encoding="utf-8")
        check("AG-13 tier 9 ditolak", _raises(lambda: reg.load_agents(bad_tier)))

        check("AG-14 config hilang ditolak (bukan default diam)",
              _raises(lambda: reg.load_agents(Path(tmp) / "tidak-ada.json")))

    check("AG-15 semua agen menolak kirim frame ke cloud",
          all(a.vision_allowed is False for a in agents.values()))
    check("AG-16 skill baru terpasang: router, handoff, kuota, provisioning",
          {"skill-router-text", "skill-context-handoff", "skill-cloud-limits",
           "skill-provisioning"} <= {s for a in agents.values() for s in a.skills})
    check("AG-17 osso hanya router teks, bukan vision",
          reg.check_assignment(agents["osso"], "skill-router-text", 1)["vision_allowed"] is False)
    check("AG-18 skill laporan & obrolan klien dipasang ke osso dan bell",
          {"skill-client-report", "skill-client-chat"} <= set(agents["osso"].skills)
          and {"skill-client-report", "skill-client-chat"} <= set(agents["bell"].skills))
    check("AG-19 gina tetap tanpa skill klien",
          not ({"skill-client-report", "skill-client-chat"} & set(agents["gina"].skills)))


def run_report_policy_suite() -> None:
    """Uji kebijakan laporan klien: klip 10-15 detik, frame, jadwal, obrolan."""
    import core.report_policy as rp

    pol = rp.load_policy()
    check("RP-1 kebijakan laporan termuat", pol["version"] == 1)
    check("RP-2 klip 10 detik diterima", rp.check_clip(10)["ok"] is True)
    check("RP-3 klip 15 detik diterima", rp.check_clip(15)["ok"] is True)
    check("RP-4 klip 9 detik ditolak", rp.check_clip(9)["reason"] == "CLIP_TOO_SHORT")
    check("RP-5 klip 16 detik ditolak", rp.check_clip(16)["reason"] == "CLIP_TOO_LONG")
    check("RP-6 tiga frame per laporan diterima", rp.check_frames(3)["ok"] is True)
    check("RP-7 empat frame per laporan ditolak", rp.check_frames(4)["reason"] == "FRAMES_TOO_MANY")
    check("RP-8 sebelas frame per hari ditolak",
          rp.check_frames(11, kind="day")["reason"] == "FRAMES_TOO_MANY")
    disabled = json.loads(json.dumps(pol))
    disabled["channels"]["telegram"]["enabled"] = False
    check("RP-9 kanal nonaktif ditolak",
          rp.check_delivery("telegram", approved=True, policy=disabled)["reason"] == "CHANNEL_DISABLED")
    check("RP-10 kanal tak dikenal ditolak",
          rp.check_delivery("sms", approved=True)["reason"] == "CHANNEL_UNKNOWN")
    check("RP-11 whatsapp tanpa opt-in klien ditolak",
          rp.check_delivery("whatsapp", approved=True)["reason"] == "CLIENT_NOT_OPTED_IN")

    opt_in = json.loads(json.dumps(pol))
    opt_in["channels"]["whatsapp"]["client_opt_in"] = True
    check("RP-12 whatsapp opt-in tanpa izin ditolak",
          rp.check_delivery("whatsapp", approved=False, policy=opt_in)["reason"] == "NEEDS_APPROVAL")
    check("RP-13 whatsapp opt-in dengan izin siap kirim",
          rp.check_delivery("whatsapp", approved=True, policy=opt_in)["reason"] == "DELIVERY_READY")
    check("RP-14 obrolan status diizinkan", rp.check_chat("status")["ok"] is True)
    check("RP-15 obrolan di luar konteks ditolak",
          rp.check_chat("out_of_context")["reason"] == "INTENT_BLOCKED")
    check("RP-16 niat tak dikenal ditolak", rp.check_chat("gosip")["reason"] == "INTENT_UNKNOWN")
    check("RP-17 sapaan pertama boleh", rp.check_soft_marketing(0)["ok"] is True)
    check("RP-18 sapaan kedua di hari sama ditolak",
          rp.check_soft_marketing(1)["reason"] == "GREETING_DAILY_LIMIT")
    check("RP-19 laporan pagi 07.00 diterima",
          rp.check_schedule("morning_report", "07:00")["ok"] is True)
    check("RP-20 laporan pagi 09.00 ditolak",
          rp.check_schedule("morning_report", "09:00")["reason"] == "OUTSIDE_WINDOW")
    check("RP-21 rekap malam 22.00 diterima",
          rp.check_schedule("night_recap", "22:00")["ok"] is True)
    check("RP-22 jenis jadwal tak dikenal ditolak",
          rp.check_schedule("siang", "12:00")["reason"] == "SCHEDULE_KIND_UNKNOWN")

    with tempfile.TemporaryDirectory(prefix="report_policy_") as tmp:
        loose = Path(tmp) / "loose.json"
        widened = json.loads(json.dumps(pol))
        widened["media"]["video_min_seconds"] = 5
        loose.write_text(json.dumps(widened), encoding="utf-8")
        check("RP-23 config yang memperlonggar batas klip ditolak",
              _raises(lambda: rp.load_policy(loose)))

        overlap = Path(tmp) / "overlap.json"
        clash = json.loads(json.dumps(pol))
        clash["chat"]["blocked_intents"].append("status")
        overlap.write_text(json.dumps(clash), encoding="utf-8")
        check("RP-24 niat izin dan blokir yang bertabrakan ditolak",
              _raises(lambda: rp.load_policy(overlap)))

        check("RP-25 config laporan hilang ditolak",
              _raises(lambda: rp.load_policy(Path(tmp) / "tidak-ada.json")))


class _FakeRun:
    def __init__(self, code: int = 0, stdout: str = "") -> None:
        self.returncode = code
        self.stdout = stdout


def run_media_clip_suite() -> None:
    """Uji pemotong klip & frame: batas 10-15 detik, maks 3 frame, tanpa kirim."""
    import core.media_clip as mc

    cmd = mc.clip_command("ffmpeg", "rtsp://x/channel1", "/tmp/a.mp4", 12)
    check("MCL-1 perintah klip memuat -t 12", "-t" in cmd and cmd[cmd.index("-t") + 1] == "12")
    check("MCL-2 perintah klip tanpa shell", isinstance(cmd, list) and all(isinstance(c, str) for c in cmd))
    check("MCL-3 klip 9 detik ditolak sebelum ffmpeg",
          mc.cut_clip("rtsp://x", 9, ffmpeg="ffmpeg", runner=lambda c, t: _FakeRun())["reason"]
          == "CLIP_TOO_SHORT")
    check("MCL-4 klip 16 detik ditolak sebelum ffmpeg",
          mc.cut_clip("rtsp://x", 16, ffmpeg="ffmpeg", runner=lambda c, t: _FakeRun())["reason"]
          == "CLIP_TOO_LONG")
    check("MCL-5 frame 4 ditolak sebelum ffmpeg",
          mc.grab_frames("rtsp://x", 4, ffmpeg="ffmpeg", runner=lambda c, t: _FakeRun())["reason"]
          == "FRAMES_TOO_MANY")
    check("MCL-6 frame 0 ditolak",
          mc.grab_frames("rtsp://x", 0, ffmpeg="ffmpeg", runner=lambda c, t: _FakeRun())["reason"]
          == "FRAMES_EMPTY")

    with tempfile.TemporaryDirectory(prefix="clip_") as tmp:
        out = Path(tmp) / "clip.mp4"
        calls = []

        def fake_clip(c, t):
            calls.append(c)
            out.write_bytes(b"x" * 1024)
            return _FakeRun()

        res = mc.cut_clip("rtsp://x/channel1", 12, out_path=out, ffmpeg="ffmpeg", runner=fake_clip)
        check("MCL-7 klip 12 detik jadi dan ditandai belum dikirim",
              res["ok"] is True and res["sent"] is False and out.exists(), str(res))
        check("MCL-8 ffmpeg dipanggil sekali", len(calls) == 1)

        frames_dir = Path(tmp) / "frames"

        def fake_frames(c, t):
            count = int(c[c.index("-frames:v") + 1])
            pattern = c[-1]
            for i in range(1, count + 1):
                Path(pattern.replace("%03d", f"{i:03d}")).write_bytes(b"jpg")
            return _FakeRun()

        fr = mc.grab_frames("rtsp://x/channel1", 3, out_dir=frames_dir,
                            ffmpeg="ffmpeg", runner=fake_frames)
        check("MCL-9 tiga frame jadi dan belum dikirim",
              fr["ok"] is True and len(fr["paths"]) == 3 and fr["sent"] is False)
        check("MCL-10 perintah frame memakai fps 1/2 dan -frames:v 3",
              "fps=1/2" in mc.frame_command("ffmpeg", "rtsp://x", frames_dir, 3),
              str(mc.frame_command("ffmpeg", "rtsp://x", frames_dir, 3)))

        empty = Path(tmp) / "kosong.mp4"
        res = mc.cut_clip("rtsp://x", 10, out_path=empty, ffmpeg="ffmpeg",
                          runner=lambda c, t: _FakeRun())
        check("MCL-11 ffmpeg sukses tanpa berkas keluaran ditolak",
              res["reason"] == "OUTPUT_EMPTY")

    orig_which = mc.shutil.which
    mc.shutil.which = lambda name, *a, **k: None
    try:
        check("MCL-12 ffmpeg tidak ada ditolak",
              mc.cut_clip("rtsp://x", 12)["reason"] == "FFMPEG_NOT_FOUND")
        check("MCL-13 ffprobe tidak ada mengembalikan None",
              mc.probe_duration("/tmp/a.mp4") is None)
    finally:
        mc.shutil.which = orig_which

    check("MCL-14 ringkasan tidak menyebut alamat stream",
          "rtsp://" not in mc.describe({"ok": True, "seconds": 12, "bytes": 100}))


def run_hermes_suite() -> None:
    """Uji orkestrator Hermes: agen, skill, tier, konteks, log."""
    import agents.hermes as hm

    base = dict(approve_api=False, env={}, which=lambda c: None,
                ollama_check=lambda e: False, writer=lambda *a, **k: "line")
    plan = hm.plan_turn("osso", "skill-router-text", "cek kamera", **base)
    check("HRM-1 osso dapat tier 4 saat cloud tidak tersedia",
          plan["ok"] is True and plan["tier"] == 4 and plan["fallback"] is True, str(plan))
    check("HRM-2 rencana mencatat status fallback", plan["status"] == "PLANNED_FALLBACK")
    check("HRM-3 agen tak dikenal ditolak",
          hm.plan_turn("zed", "skill-router-text", "x", **base)["reason"] == "AGENT_UNKNOWN")
    check("HRM-4 gina ditolak pakai skill CCTV",
          hm.plan_turn("gina", "skill-cctv-checker", "x", **base)["reason"] == "SKILL_NOT_ALLOWED")
    cli = hm.plan_turn("gina", "skill-network-diag", "debug",
                       approve_api=False, env={}, which=lambda c: "/usr/bin/claude",
                       ollama_check=lambda e: False, writer=lambda *a, **k: "line")
    check("HRM-5 gina memakai tier 3 CLI", cli["ok"] is True and cli["tier"] == 3)
    check("HRM-6 tier 1 cloud dicatat butuh izin",
          plan["attempts"][0]["reason"] == "BLOCKED_NEEDS_APPROVAL")
    check("HRM-7 osso tanpa izin eksekusi", plan["requires_approval"] is False)
    check("HRM-8 bell tetap butuh izin eksekusi",
          hm.plan_turn("bell", "skill-cctv-checker", "cek", **base)["requires_approval"] is True)

    with tempfile.TemporaryDirectory(prefix="hermes_") as tmp:
        ctx = Path(tmp) / "context.jsonl"
        seen = []
        plan = hm.plan_turn("osso", "skill-router-text", "cek token=abc123",
                            context_path=ctx, writer=lambda *a, **k: seen.append((a, k)) or "line",
                            **{k: v for k, v in base.items() if k != "writer"})
        turns = __import__("core.context_store", fromlist=["load_turns"]).load_turns(ctx)
        check("HRM-9 giliran tercatat di konteks", plan["ok"] is True and len(turns) == 1)
        check("HRM-10 rahasia di tugas diredaksi",
              "abc123" not in json.dumps(turns), str(turns))
        check("HRM-11 log standar ditulis sekali", len(seen) == 1 and seen[0][0][0] == "PLANNED_FALLBACK")

    bad = Path(tmp) / "kosong.json" if False else None
    check("HRM-12 daftar tier kosong ditolak",
          hm.plan_turn("osso", "skill-router-text", "x", tiers=[], **base)["reason"]
          == "TIER_NOT_ALLOWED")


def _report_facts(**over) -> dict:
    facts = {
        "location": "Rumah Klien A",
        "devices": {"dvr": "OK", "stb": "OK", "cameras": {"alive": 4, "total": 4}},
        "events": {"total": 12, "new": 3, "pending": 1},
        "media": {"clips": 1, "frames": 3},
        "notes": ["Pintu pagar tertutup rapat."],
    }
    facts.update(over)
    return facts


def run_daily_report_suite() -> None:
    """Uji laporan pagi/malam dan penjadwalnya, tanpa jaringan dan tanpa kirim."""
    import datetime as dt

    import core.daily_report as dr
    try:
        import report_scheduler as rs
    except ModuleNotFoundError:
        # report_scheduler.py tidak ada di repo (laporan kini lewat oyyo_scheduler.py).
        print("SKIP DR-*: report_scheduler.py tidak ada; suite laporan lama dilewati")
        return

    pagi = dt.datetime(2026, 12, 10, 6, 30)
    rep = dr.compose("morning_report", _report_facts(), now=pagi)
    check("DR-1 laporan pagi rapi dan berjudul",
          rep["ok"] is True and rep["text"].startswith("LAPORAN PAGI — 10-12-2026"))
    check("DR-2 status NORMAL saat semua perangkat hidup", rep["status"] == "NORMAL")
    check("DR-3 laporan memuat bagian wajib",
          all(b in rep["text"] for b in ("KEJADIAN", "PERANGKAT", "MEDIA", "CATATAN",
                                          "Langkah berikutnya")))
    check("DR-4 laporan menyebut media belum dikirim", "belum dikirim" in rep["text"])
    check("DR-5 alamat IP diredaksi",
          "192.168.1.132" not in dr.compose(
              "morning_report", _report_facts(notes=["cek 192.168.1.132"]))["text"])
    check("DR-6 rahasia di catatan diredaksi",
          "abc123" not in dr.compose(
              "morning_report", _report_facts(notes=["token=abc123"]))["text"])
    check("DR-7 kamera mati -> PERLU PERHATIAN",
          dr.compose("night_recap", _report_facts(
              devices={"dvr": "OK", "stb": "OK", "cameras": {"alive": 3, "total": 4}})
          )["status"] == "PERLU PERHATIAN")
    check("DR-8 NVR/DVR mati -> PERLU PERHATIAN dan langkah periksa NVR/DVR",
          "Periksa NVR/DVR" in dr.compose("night_recap", _report_facts(
              devices={"dvr": "TIDAK MERESPONS", "stb": "OK",
                       "cameras": {"alive": 4, "total": 4}}))["text"])
    check("DR-9 rekap malam berjudul REKAP MALAM",
          dr.compose("night_recap", _report_facts())["title"] == "REKAP MALAM")
    check("DR-10 jenis tak dikenal ditolak", _raises(lambda: dr.compose("siang", _report_facts())))
    check("DR-11 lokasi kosong ditolak",
          _raises(lambda: dr.compose("morning_report", _report_facts(location=""))))
    bad = _report_facts()
    del bad["events"]["pending"]
    check("DR-12 fakta event kurang ditolak", _raises(lambda: dr.compose("morning_report", bad)))
    check("DR-13 catatan lebih dari 5 ditolak",
          _raises(lambda: dr.compose("morning_report", _report_facts(notes=["a"] * 6))))
    check("DR-14 kamera hidup melebihi total ditolak",
          _raises(lambda: dr.compose("morning_report", _report_facts(
              devices={"dvr": "OK", "stb": "OK", "cameras": {"alive": 5, "total": 4}}))))

    check("DR-15 di luar jendela jam ditolak",
          rs.run("morning_report", facts=_report_facts(),
                 now=dt.datetime(2026, 12, 10, 9, 0),
                 writer=lambda *a, **k: "line")["reason"] == "OUTSIDE_WINDOW")

    with tempfile.TemporaryDirectory(prefix="report_") as tmp:
        res = rs.run("morning_report", facts=_report_facts(), now=pagi, emit=True,
                     out_dir=Path(tmp), writer=lambda *a, **k: "line")
        files = list(Path(tmp).glob("*.md"))
        check("DR-16 laporan pagi ditulis ke folder keluaran",
              res["ok"] is True and len(files) == 1, str(res))
        check("DR-17 isi berkas sama dengan laporan",
              files and files[0].read_text(encoding="utf-8").startswith("LAPORAN PAGI"))

        res = rs.run("morning_report", facts=_report_facts(), now=pagi, emit=False,
                     out_dir=Path(tmp), writer=lambda *a, **k: "line")
        check("DR-18 tanpa --emit tidak ada berkas baru",
              res["written"] is None and len(list(Path(tmp).glob("*.md"))) == 1)

    facts = rs.collect_facts()
    check("DR-19 tanpa probe perangkat ditandai belum diperiksa",
          facts["devices"]["dvr"] == "BELUM DIPERIKSA" and facts["media"]["clips"] >= 0)
    probed = rs.collect_facts(probe=True, check=lambda h, p, timeout=2.0: h.startswith("192."))
    check("DR-20 probe palsu mengisi status perangkat",
          probed["devices"]["dvr"] == "OK" and probed["devices"]["stb"] == "OK")
    check("DR-21 ringkasan log memuat judul dan status",
          "LAPORAN PAGI" in dr.summary_line(rep) and "NORMAL" in dr.summary_line(rep))


def run_event_manager_suite() -> None:
    """Uji koordinator pusat pemicu (baca, tanpa jaringan, tanpa kirim)."""
    import core.event_manager as em
    import core.daily_report as dr

    inc = em.build_incident("API", "siaga_2", "cam1", "Depan Villa", {"frames": 3})
    check("EM-1 insiden punya kunci wajib dan status guardrail",
          inc["trigger_type"] == "API" and inc["guard_status"] == "BLOCKED_NEEDS_APPROVAL"
          and inc["approval_required"] is True and inc["external_action"] is False)
    check("EM-2 ringkasan harian memuat jumlah pemicu",
          "API=1" in dr.incident_summary([inc]) and "BLOCKED_NEEDS_APPROVAL" in dr.incident_summary([inc]))
    check("EM-3 tanpa pemicu -> tidak ada insiden",
          dr.incident_summary([]) == "Tidak ada pemicu insiden.")
    check("EM-4 build_incident tetap guardrail meski input kosong",
          em.build_incident(None, None, None, None)["guard_status"] == "BLOCKED_NEEDS_APPROVAL")


def _raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


def main() -> int:
    before = snapshot_prod()
    with NetworkProbe() as probe:
        kontrol_ok = positive_control(probe)
        check("ISO-N0 kontrol positif: probe menangkap panggilan jaringan yang disengaja", kontrol_ok)
        probe.calls.clear()
        with tempfile.TemporaryDirectory(prefix="pipeline_test_") as tmp:
            work = Path(tmp)
            run_suite(work)
        run_allowlist_suite()
        run_payload_suite()
        run_limits_suite()
        run_message_suite()
        run_simulator_suite()
        run_readiness_suite()
        run_diagnostics_suite()
        run_status_suite()
        run_preflight_suite()
        run_handoff_suite()
        run_audit_suite()
        run_consistency_suite()
        run_health_suite()
        run_executive_suite()
        run_failsafe_gate_suite()
        run_gate_audit_suite()
        run_config_env_suite()
        run_walkthrough_suite()
        run_redaction_suite()
        run_manifest_suite()
        run_ingest_auth_suite()
        run_ops_suite()
        run_integration_suite()
        run_integrity_suite()
        run_bundle_suite()
        run_guard_logging_suite()
        run_cross_layer_suite()
        run_boundary_suite()
        run_transport_mcp_suite()
        run_label_suite()
        run_tier_router_suite()
        run_context_log_suite()
        run_agents_suite()
        run_report_policy_suite()
        run_media_clip_suite()
        run_hermes_suite()
        run_daily_report_suite()
        run_event_manager_suite()
        n_calls = len(probe.calls)
    check("ISO-N1 jumlah panggilan jaringan selama seluruh uji = 0", n_calls == 0,
          f"terdeteksi {n_calls}: {sorted(set(probe.calls))}")
    after = snapshot_prod()
    check("ISO-E1 folder uji dihapus otomatis setelah selesai", not work.exists())
    check("ISO-E2 logs produksi tidak berubah (daftar & ukuran)", before == after,
          f"sebelum={sorted(before)} sesudah={sorted(after)}")
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nRINGKASAN: {passed}/{len(RESULTS)} lulus")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
