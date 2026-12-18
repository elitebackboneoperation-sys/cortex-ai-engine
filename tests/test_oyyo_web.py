"""Uji offline modul pencarian & validasi link web/YouTube."""

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core.logging_utils as lu
import core.oyyo_web as web
from tests.test_oyyo_telegram import make_access, make_handler, FakeClient, FakeChat

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


def run_suite():
    tmp_root = Path(tempfile.mkdtemp(prefix="oyyo_web_"))
    lu.LOGS_DIR = tmp_root / "logs"
    try:
        (ROOT / "logs" / "offtopic_quota.json").unlink()
    except OSError:
        pass

    # --- 1. validasi YouTube aktif via oEmbed ---
    def fake_get_ok(url, timeout=10):
        if "oembed" in url:
            return 200, json.dumps({"title": "Video Aktif"}), url
        return 200, "<html></html>", url

    web._http_get = fake_get_ok
    r = web.validate_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    check("WEB-1 YouTube aktif lolos oEmbed", r.get("ok") is True and r.get("title") == "Video Aktif")

    def fake_get_dead(url, timeout=10):
        if "oembed" in url:
            return 404, "", url
        return 404, "", url

    web._http_get = fake_get_dead
    r = web.validate_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    check("WEB-2 YouTube mati ditolak", r.get("ok") is False)

    web._http_get = fake_get_ok
    r = web.validate_youtube_url("https://example.com/bukan-youtube")
    check("WEB-3 URL karangan/non-YouTube ditolak", r.get("ok") is False)

    # --- 2. validasi URL web ---
    web._http_get = lambda url, timeout=10: (200, "<html><title>OK</title></html>", url)
    r = web.validate_url("https://example.com/halaman")
    check("WEB-4 URL web aktif lolos", r.get("ok") is True)
    web._http_get = lambda url, timeout=10: (404, "", url)
    r = web.validate_url("https://example.com/mati")
    check("WEB-5 URL web mati ditolak", r.get("ok") is False)
    check("WEB-6 localhost ditolak", web.is_safe_url("http://localhost/x") is False)

    # --- 3. pencarian YouTube terverifikasi ---
    def fake_search_get(url, timeout=10):
        if "youtube.com/results" in url:
            return 200, '<html>"videoId": "dQw4w9WgXcQ"</html>', url
        if "oembed" in url:
            return 200, json.dumps({"title": "Video Hasil"}), url
        return 200, "", url

    web._http_get = fake_search_get
    results = web.search_youtube("belajar", limit=2)
    check("WEB-7 search YouTube mengembalikan link terverifikasi",
          len(results) == 1 and results[0].get("verified") is True
          and "youtube.com/watch" in results[0].get("url", ""))
    check("WEB-8 query terlarang mengembalikan kosong",
          web.search_youtube("judi online", limit=2) == [])

    # --- 4. baca/ringkas tautan ---
    def fake_read_get(url, timeout=10):
        if "oembed" in url:
            return 200, json.dumps({"title": "Video Baca"}), url
        return 200, "<html><head><title>Tautan</title><meta name='description' content='Ringkasan singkat tautan.'></head></html>", url

    web._http_get = fake_read_get
    info = web.read_link("https://example.com/baca")
    check("WEB-9 read_link mengembalikan ringkasan", info.get("ok") is True
          and "Ringkasan singkat" in str(info.get("summary")))
    info2 = web.read_link("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    check("WEB-10 read_link YouTube memakai oEmbed", info2.get("ok") is True
          and info2.get("title") == "Video Baca")

    # --- 5. handler: owner vs klien ---
    import oyyo_telegram_handler as handler_mod
    handler_mod.oyyo_web = web

    def fake_yt_search(query, limit=3):
        return [{"title": "Video %d" % i, "url": "https://youtube.com/watch?v=abcdefgh%d" % i,
                 "uploader": "Channel %d" % i, "verified": True} for i in range(5)]

    def fake_web_search(query, limit=5):
        return [{"title": "Web %d" % i, "url": "https://example.com/%d" % i, "verified": True}
                for i in range(5)]

    web.search_youtube = fake_yt_search
    web.search_web = fake_web_search
    web.read_link = lambda url, *a, **k: {"ok": True, "title": "T", "url": url,
                                          "summary": "Ringkasan. Kedua. Ketiga.", "verified": True}
    web.is_blocked_query = lambda text, urls=None: "judi" in str(text).lower()
    web.extract_urls = web.extract_urls
    web.is_web_request = lambda text: True

    # owner full: LLM dipanggil, turn_limit 20, extra_context berisi link
    chat = FakeChat(reply="Ini jawaban LLM dengan link.")
    client = FakeClient()
    access = make_access(tmp_root)
    bot = make_handler(tmp_root, client, access, chat)
    res = bot.handle_text("999", "Ok Sekarang kasih link negoro angin youtube")
    check("WEB-11 owner memanggil LLM (bukan template)",
          res.get("kind") == "web_search" and res.get("reply") == "Ini jawaban LLM dengan link.")
    call = chat.calls[-1]
    check("WEB-11a owner turn_limit 20", call.get("turn_limit") == 20)
    check("WEB-11b owner extra_context berisi link",
          "Video 0" in str(call.get("extra_context")) and "Video 4" in str(call.get("extra_context")))

    # klien: maks 2 link di extra_context
    chat2 = FakeChat(reply="Ringkas dari LLM.")
    client2 = FakeClient()
    access2 = make_access(tmp_root)
    bot2 = make_handler(tmp_root, client2, access2, chat2)
    res2 = bot2.handle_text("555", "cari video youtube belajar")
    check("WEB-12 klien memanggil LLM", res2.get("kind") == "web_search"
          and res2.get("reply") == "Ringkas dari LLM.")
    call2 = chat2.calls[-1]
    check("WEB-12a klien turn_limit 20", call2.get("turn_limit") == 20)
    ctx2 = str(call2.get("extra_context"))
    check("WEB-12b klien maks 2 link di konteks", "Video 0" in ctx2 and "Video 1" in ctx2
          and "Video 2" not in ctx2)

    # klien blocked keyword
    res3 = bot2.handle_text("555", "cari video judi")
    check("WEB-13 klien blokir konten terlarang", res3.get("status") == "BLOCKED_CONTENT")

    # klien quota exhausted
    quota_obj = bot2.quota
    for _ in range(8):
        quota_obj.note("555")
    res4 = bot2.handle_text("555", "cari video youtube belajar")
    check("WEB-14 klien kuota habis diblokir", res4.get("kind") == "quota_block")

    # owner baca tautan
    chat3 = FakeChat(reply="Ringkasan LLM.")
    bot3 = make_handler(tmp_root, FakeClient(), make_access(tmp_root), chat3)
    res5 = bot3.handle_text("999", "https://example.com/baca")
    check("WEB-15 owner baca tautan memanggil LLM",
          res5.get("kind") == "web_read" and res5.get("reply") == "Ringkasan LLM.")
    check("WEB-15a extra_context berisi tautan", "example.com/baca" in str(chat3.calls[-1].get("extra_context")))

    # ekstraksi query
    check("WEB-16 ekstraksi query bersih",
          web.extract_search_query("Ok Sekarang kasih link negoro angin youtube") == "Negoro Angin")
    ctx_turns = [{"role": "user", "text": "lagu negoro angin"}]
    check("WEB-17 ekstraksi query dengan konteks live",
          web.extract_search_query("carikan versi live-nya", ctx_turns) == "Negoro Angin Live")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"\nRINGKASAN: {passed}/{len(RESULTS)} lulus")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(run_suite())
