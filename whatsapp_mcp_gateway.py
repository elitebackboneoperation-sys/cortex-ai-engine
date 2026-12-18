import argparse
import datetime
import json
from pathlib import Path

from core.guard import BLOCKED_NEEDS_APPROVAL, DRY_RUN, decide
from core.logging_utils import write_log

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "whatsapp_mcp_rules.json"
EXTERNAL_ACTIONS_PATH = BASE_DIR / "config" / "external_actions.json"


def external_actions_enabled() -> bool:
    """Fail-closed: file hilang/rusak atau flag tidak ada dianggap nonaktif."""
    try:
        cfg = json.loads(EXTERNAL_ACTIONS_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return cfg.get("external_actions_enabled") is True


def format_message(style_cfg: dict, client_name: str, body: str) -> str:
    greeting = style_cfg.get("greeting", "Halo")
    return f"{greeting} {client_name}, {body.strip()}"


def main() -> None:
    parser = argparse.ArgumentParser(description="WhatsApp MCP Client Gateway")
    parser.add_argument(
        "--channel",
        required=True,
        choices=["agent_kerja", "klien_api_resmi", "pribadi"],
        help="Jalur nomor WhatsApp MCP",
    )
    parser.add_argument("--client", required=True, help="Nama atau ID klien")
    parser.add_argument(
        "--style",
        default="semi_formal",
        choices=["formal", "semi_formal", "kasual_teknis"],
        help="Gaya bahasa teks klien",
    )
    parser.add_argument("--message", required=True, help="Isi pesan utama")
    parser.add_argument(
        "--incoming-voice-from-client",
        action="store_true",
        help="Simulasi pesan suara masuk dari klien/pihak lain",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Mode kirim nyata (tetap tunduk pada aturan persetujuan)",
    )
    parser.add_argument(
        "--approve",
        action="store_true",
        help="Persetujuan eksplisit untuk mengirim pesan ke klien/jalur terproteksi",
    )
    args = parser.parse_args()

    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    ch_cfg = cfg["channels"][args.channel]
    style_cfg = cfg["client_styles"][args.style]

    voice_blocked = False
    if args.incoming_voice_from_client and not ch_cfg.get("allow_voice_response_to_others", False):
        voice_blocked = True

    formatted = format_message(style_cfg, args.client, args.message)
    needs_approval = bool(ch_cfg.get("requires_explicit_approval", False))
    decision = decide(args.execute, args.approve, requires_approval=needs_approval)

    if voice_blocked:
        status = "VOICE_REJECTED_NON_OWNER"
        output = (
            f"[VOICE GUARD] Pesan suara dari '{args.client}' di jalur '{args.channel}' ditolak: "
            "respons suara hanya aktif untuk pemilik utama."
        )
    elif decision.status == BLOCKED_NEEDS_APPROVAL:
        status = decision.status
        output = (
            f"[APPROVAL REQUIRED] Pengiriman ke '{args.client}' ({args.channel}) diblokir: "
            "butuh --approve eksplisit."
        )
    elif decision.status == DRY_RUN:
        status = "DRY_RUN_DRAFT_READY"
        output = (
            f"[DRY-RUN | {args.channel} | style={args.style}] Draft siap: \"{formatted}\""
        )
    elif not external_actions_enabled():
        status = "BLOCKED_EXTERNAL_DISABLED"
        output = (
            f"[BLOCKED | {args.channel}] external_actions_enabled=false di config\\external_actions.json. "
            "Tidak ada antrean dispatch dibuat."
        )
    else:
        status = "QUEUED_FOR_MCP_DISPATCH"
        output = (
            f"[MCP QUEUED | {args.channel} | style={args.style}] Antrean dispatch ke {args.client} "
            f"(belum dikirim, integrasi MCP belum aktif): \"{formatted}\""
        )

    entry = {
        "timestamp": datetime.datetime.now().isoformat(),
        "channel": args.channel,
        "client": args.client,
        "style": args.style,
        "voice_blocked": voice_blocked,
        "execute": args.execute,
        "approved": args.approve,
        "status": status,
        "formatted_message": formatted,
    }
    write_log("whatsapp_mcp", entry)
    print(output)


if __name__ == "__main__":
    main()
