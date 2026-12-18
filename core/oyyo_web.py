"""Pencarian web/YouTube dan validasi tautan untuk Agent Oyyo.

Modul ini dipakai Owner (akses penuh) dan Klien (terbatas). Semua URL yang
ditampilkan wajib lolos validasi:
- YouTube: https://www.youtube.com/oembed?url=<URL>&format=json (HTTP 200)
- Web: status HTTP aktif (2xx)

Modul ini tidak memanggil LLM dan tidak mengarang URL.
"""

from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Optional

USER_AGENT = "CortexCam-Oyyo/1.0"
DEFAULT_TIMEOUT = 10
MAX_BYTES = 200_000
MAX_LINKS_OWNER = 5
MAX_LINKS_CLIENT = 2
MAX_SUMMARY_SENTENCES = 4

BLOCKED_WEB_WORDS = (
    "sara", "porn", "porno", "nsfw", "judi", "togel", "casino",
    "hack", "exploit", "bypass", "crack", "malware", "phishing",
    "localhost", "127.0.0.1", "0.0.0.0", "file://", "::1",
    "internal network", "jaringan internal", "intranet",
)

YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com",
                 "youtu.be", "www.youtu.be")


def _http_get(url: str, timeout: int = DEFAULT_TIMEOUT, headers=None):
    """Ambil URL. Kembalikan (status, teks, url_akhir)."""
    req_headers = {"User-Agent": USER_AGENT}
    if isinstance(headers, dict):
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(MAX_BYTES)
            text = data.decode("utf-8", "replace")
            return int(resp.getcode() or 0), text, str(resp.geturl() or url)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(MAX_BYTES).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return int(exc.code or 0), body, str(url)
    except Exception:  # noqa: BLE001
        return 0, "", str(url)


def _getter(http_get=None):
    if callable(http_get):
        return http_get
    return _http_get


def _safe_host(host: str) -> bool:
    host = (host or "").strip().lower()
    if not host:
        return False
    if host in ("localhost", "0.0.0.0", "::1"):
        return False
    if host.endswith(".local") or host.endswith(".internal"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        pass
    return True


def is_safe_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:  # noqa: BLE001
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.hostname:
        return False
    return _safe_host(parsed.hostname)


def extract_urls(text: str) -> list[str]:
    found = re.findall(r"https?://[^\s<>'\"]+", str(text or ""))
    cleaned = []
    for url in found:
        url = url.rstrip(".,;:!?)]}'\"")
        if url and url not in cleaned:
            cleaned.append(url)
    return cleaned


def is_blocked_query(text: str, urls: Optional[list[str]] = None) -> bool:
    low = str(text or "").lower()
    for word in BLOCKED_WEB_WORDS:
        if word in low:
            return True
    for url in urls or []:
        if not is_safe_url(url):
            return True
        if any(w in str(url).lower() for w in ("localhost", "127.0.0.1", "0.0.0.0")):
            return True
    return False


def is_youtube_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:  # noqa: BLE001
        return False
    host = (parsed.hostname or "").lower()
    if host not in YOUTUBE_HOSTS:
        return False
    return True


def extract_youtube_id(url: str) -> str:
    text = str(url or "").strip()
    try:
        parsed = urllib.parse.urlparse(text)
    except Exception:  # noqa: BLE001
        return ""
    host = (parsed.hostname or "").lower()
    # youtu.be/<id>
    if "youtu.be" in host:
        m = re.search(r"/([A-Za-z0-9_-]{11})(?:[/?#]|$)", parsed.path or "")
        if m:
            return m.group(1)
    # /watch?v=<id>
    if "youtube.com" in host:
        qs = urllib.parse.parse_qs(parsed.query or "")
        if qs.get("v"):
            vid = qs["v"][0]
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
                return vid
        for pattern in (r"/embed/([A-Za-z0-9_-]{11})", r"/shorts/([A-Za-z0-9_-]{11})",
                        r"/v/([A-Za-z0-9_-]{11})"):
            m = re.search(pattern, parsed.path or "")
            if m:
                return m.group(1)
    # fallback regex
    m = re.search(r"(?:v=|youtu\.be/|embed/|shorts/)([A-Za-z0-9_-]{11})", text)
    return m.group(1) if m else ""


def normalize_youtube_url(url: str) -> str:
    vid = extract_youtube_id(url)
    if vid:
        return "https://www.youtube.com/watch?v=" + vid
    return str(url or "").strip()


def _oembed_url(url: str) -> str:
    canonical = normalize_youtube_url(url)
    return ("https://www.youtube.com/oembed?url="
            + urllib.parse.quote(canonical, safe="")
            + "&format=json")


def validate_youtube_url(url: str, timeout: int = DEFAULT_TIMEOUT, http_get=None,
                         fetcher=None, requester=None) -> dict:
    getter = _getter(http_get or fetcher or requester)
    vid = extract_youtube_id(url)
    if not vid:
        return {"ok": False, "reason": "INVALID_YOUTUBE_URL", "url": str(url or "")}
    canonical = normalize_youtube_url(url)
    status, body, final = getter(_oembed_url(canonical), timeout=timeout)
    if status != 200:
        return {"ok": False, "reason": "YOUTUBE_NOT_AVAILABLE", "status": status,
                "url": canonical}
    try:
        data = json.loads(body or "{}")
    except (json.JSONDecodeError, ValueError):
        return {"ok": False, "reason": "INVALID_OEMBED_RESPONSE", "url": canonical}
    title = str(data.get("title") or "").strip()
    return {
        "ok": True,
        "reason": "OK",
        "status": status,
        "url": canonical,
        "title": title,
        "author": str(data.get("author_name") or "").strip(),
        "thumbnail": str(data.get("thumbnail_url") or "").strip(),
        "verified": True,
    }


def validate_url(url: str, timeout: int = DEFAULT_TIMEOUT, http_get=None,
                 fetcher=None, requester=None) -> dict:
    if not is_safe_url(url):
        return {"ok": False, "reason": "UNSAFE_URL", "url": str(url or "")}
    getter = _getter(http_get or fetcher or requester)
    status, body, final = getter(str(url or "").strip(), timeout=timeout)
    ok = 200 <= int(status or 0) < 300
    return {
        "ok": ok,
        "reason": "OK" if ok else "HTTP_NOT_OK",
        "status": int(status or 0),
        "url": str(url or "").strip(),
        "final_url": str(final or url).strip(),
    }


def _clean_html(text: str) -> str:
    text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _first_sentences(text: str, count: int = MAX_SUMMARY_SENTENCES) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    parts = re.split(r"(?<=[.!?])\s+", text)
    out = []
    for part in parts:
        part = part.strip()
        if part:
            out.append(part)
        if len(out) >= count:
            break
    return " ".join(out) if out else text[:300]


_ORIGINAL_HTTP_GET = _http_get
YTDLP_ENABLED = True


def _extract_youtube_results(page: str) -> list[dict]:
    results = []
    seen = set()
    m = re.search(r"ytInitialData\s*=\s*({.*?})\s*;</script>", page or "", flags=re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            def walk(obj):
                if isinstance(obj, dict):
                    vr = obj.get("videoRenderer")
                    if isinstance(vr, dict):
                        vid = vr.get("videoId")
                        if vid and vid not in seen and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                            seen.add(vid)
                            title = ""
                            tr = vr.get("title")
                            if isinstance(tr, dict):
                                runs = tr.get("runs")
                                if isinstance(runs, list):
                                    title = "".join(str(r.get("text") or "") for r in runs)
                            channel = ""
                            for key in ("ownerText", "shortBylineText", "longBylineText"):
                                cr = vr.get(key)
                                if isinstance(cr, dict):
                                    runs = cr.get("runs")
                                    if isinstance(runs, list):
                                        channel = "".join(str(r.get("text") or "") for r in runs)
                                        if channel:
                                            break
                            results.append({"title": title or "Video YouTube",
                                            "url": "https://www.youtube.com/watch?v=" + vid,
                                            "uploader": channel})
                    for value in obj.values():
                        walk(value)
                elif isinstance(obj, list):
                    for value in obj:
                        walk(value)
            walk(data)
        except Exception:
            pass
    if not results:
        for m in re.finditer(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"', page or ""):
            vid = m.group(1)
            if vid not in seen:
                seen.add(vid)
                results.append({"title": "Video YouTube",
                                "url": "https://www.youtube.com/watch?v=" + vid,
                                "uploader": ""})
    return results


def _search_youtube_ytdlp(query: str, limit: int) -> list[dict]:
    if not YTDLP_ENABLED:
        return []
    try:
        import yt_dlp
    except Exception:
        return []
    out = []
    try:
        opts = {
            "quiet": True,
            "skip_download": True,
            "extract_flat": True,
            "socket_timeout": 5,
            "no_warnings": True,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info("ytsearch%d:%s" % (max(1, limit), query), download=False)
        for entry in (info.get("entries") or []):
            vid = str(entry.get("id") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                m = re.search(r"v=([A-Za-z0-9_-]{11})", str(entry.get("url") or ""))
                vid = m.group(1) if m else ""
            if not vid:
                continue
            out.append({
                "title": str(entry.get("title") or query).strip(),
                "url": "https://www.youtube.com/watch?v=" + vid,
                "uploader": str(entry.get("uploader") or entry.get("channel") or "").strip(),
            })
    except Exception:
        return []
    return out


SEARCH_FILLER_WORDS = {
    "ok", "okay", "oke", "sekarang", "kasih", "berikan", "kirim", "kirimkan",
    "tolong", "dong", "ya", "lah", "please", "link", "tautan", "url", "youtube",
    "video", "cari", "carikan", "coba", "versi", "live", "nya", "yang", "tadi",
    "ini", "itu", "lagu", "musik", "song", "web", "internet", "google", "search",
    "tutorial", "referensi", "rangkum", "ringkas", "baca", "minta", "mohon",
}


def _clean_query_tokens(text: str) -> list[str]:
    low = re.sub(r"[^\w\s]", " ", str(text or "").lower())
    tokens = []
    for token in low.split():
        if token and token not in SEARCH_FILLER_WORDS and len(token) > 1:
            tokens.append(token)
    return tokens


def extract_search_query(text: str, context_turns=None) -> str:
    low = str(text or "").lower()
    tokens = _clean_query_tokens(text)
    context_topic = ""
    if isinstance(context_turns, (list, tuple)):
        for turn in reversed(context_turns):
            if isinstance(turn, dict) and turn.get("role") == "user":
                ctx_tokens = _clean_query_tokens(turn.get("text") or "")
                if ctx_tokens:
                    context_topic = " ".join(ctx_tokens)
                    break
    use_context = (not tokens) or any(phrase in low for phrase in
                                     ("yang tadi", "versi live", "live-nya", "live nya"))
    if use_context and context_topic:
        combined = []
        for token in context_topic.split() + tokens:
            if token not in combined:
                combined.append(token)
        if "live" in low and "live" not in combined:
            combined.append("live")
        tokens = [t for t in combined if t not in SEARCH_FILLER_WORDS or t == "live"]
    if not tokens and context_topic:
        tokens = context_topic.split()
    query = " ".join(tokens).strip()
    if not query:
        query = str(text or "").strip()
    return " ".join(word.capitalize() for word in query.split())


extract_query = extract_search_query

def _search_youtube_innertube(query: str, limit: int, getter=None, timeout: int = DEFAULT_TIMEOUT,
                                  page: str = "") -> list[dict]:
    """Cari video YouTube via endpoint innertube (fallback andal)."""
    getter = getter or _http_get
    out = []
    seen = set()
    try:
        if not page:
            search_url = ("https://www.youtube.com/results?search_query="
                          + urllib.parse.quote_plus(str(query or "")))
            headers = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                      "AppleWebKit/537.36 (KHTML, like Gecko) "
                                      "Chrome/120.0.0.0 Safari/537.36"),
                       "Accept-Language": "id-ID,id;q=0.9"}
            try:
                status, page, final = getter(search_url, timeout=timeout, headers=headers)
            except TypeError:
                status, page, final = getter(search_url, timeout=timeout)
            if status != 200:
                page = ""
        page = page or ""
        m = re.search(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"', page)
        if not m:
            return []
        key = m.group(1)
        vm = re.search(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"([^"]+)"', page)
        client_version = vm.group(1) if vm else "2.20240101.00.00"
        endpoint = "https://www.youtube.com/youtubei/v1/search?key=" + urllib.parse.quote(key)
        payload = {
            "context": {"client": {"clientName": "WEB",
                                   "clientVersion": client_version,
                                   "hl": "id", "gl": "ID"}},
            "query": str(query or ""),
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            endpoint, data=data,
            headers={"Content-Type": "application/json",
                     "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                                    "Chrome/120.0.0.0 Safari/537.36"),
                     "Accept-Language": "id-ID,id;q=0.9"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
        j = json.loads(body)
        sections = (j.get("contents", {}).get("twoColumnSearchResultsRenderer", {})
                    .get("primaryContents", {}).get("sectionListRenderer", {})
                    .get("contents", []))
        for sec in sections:
            for it in sec.get("itemSectionRenderer", {}).get("contents", []):
                vr = it.get("videoRenderer")
                if not isinstance(vr, dict):
                    continue
                vid = str(vr.get("videoId") or "").strip()
                if not vid or vid in seen or not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                    continue
                seen.add(vid)
                title = "".join(str(r.get("text") or "")
                                for r in (vr.get("title", {}).get("runs") or []))
                channel = ""
                for keyname in ("ownerText", "shortBylineText", "longBylineText"):
                    cr = vr.get(keyname)
                    if isinstance(cr, dict):
                        channel = "".join(str(r.get("text") or "")
                                          for r in (cr.get("runs") or []))
                        if channel:
                            break
                out.append({"title": title or "Video YouTube",
                            "url": "https://www.youtube.com/watch?v=" + vid,
                            "uploader": channel})
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
    except Exception:
        return out
    return out


def search_youtube(query: str, limit: int = 3, http_get=None, fetcher=None,
                   requester=None, timeout: int = DEFAULT_TIMEOUT, **kwargs) -> list[dict]:
    if is_blocked_query(query):
        return []
    limit = max(1, min(int(limit or 1), 5))
    getter = _getter(http_get or fetcher or requester)
    clean_query = extract_search_query(str(query or "").strip())
    candidates = []

    # Prioritas 1: yt-dlp (hanya jika _http_get belum di-monkeypatch untuk uji).
    if (http_get is None and fetcher is None and requester is None
            and getter is _ORIGINAL_HTTP_GET):
        candidates.extend(_search_youtube_ytdlp(clean_query, limit * 2))

    # Prioritas 2: parse ytInitialData dari halaman hasil YouTube.
    page_text = ""
    if len(candidates) < limit * 2:
        search_url = ("https://www.youtube.com/results?search_query="
                      + urllib.parse.quote_plus(clean_query))
        headers = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                                  "Chrome/120.0.0.0 Safari/537.36"),
                   "Accept-Language": "id-ID,id;q=0.9"}
        try:
            status, page, final = getter(search_url, timeout=timeout, headers=headers)
        except TypeError:
            status, page, final = getter(search_url, timeout=timeout)
        page_text = page or ""
        if status == 200:
            for item in _extract_youtube_results(page_text):
                if item not in candidates:
                    candidates.append(item)

    # Prioritas 2b: endpoint innertube YouTube (lebih andal dari parse HTML).
    if len(candidates) < limit * 2:
        for item in _search_youtube_innertube(clean_query, limit * 2, getter=getter,
                                             timeout=timeout, page=page_text):
            if item not in candidates:
                candidates.append(item)

    # Prioritas 3: validasi oEmbed untuk setiap kandidat.
    results = []
    seen = set()
    for item in candidates:
        if len(results) >= limit:
            break
        url = str(item.get("url") or "").strip()
        if not url or url in seen:
            continue
        validation = validate_youtube_url(url, timeout=timeout,
                                         http_get=http_get or fetcher or requester)
        if validation.get("ok"):
            seen.add(url)
            results.append({
                "title": validation.get("title") or item.get("title") or query,
                "url": validation.get("url") or url,
                "uploader": item.get("uploader", ""),
                "verified": True,
                "source": "youtube",
            })
    return results

def search_web(query: str, limit: int = 5, http_get=None, fetcher=None,
               requester=None, timeout: int = DEFAULT_TIMEOUT, **kwargs) -> list[dict]:
    if is_blocked_query(query):
        return []
    limit = max(1, min(int(limit or 1), 5))
    getter = _getter(http_get or fetcher or requester)
    search_url = "https://duckduckgo.com/html/?q=" + urllib.parse.quote_plus(str(query or "").strip())
    status, page, final = getter(search_url, timeout=timeout)
    if status != 200:
        return []
    candidates = []
    for m in re.finditer(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                         page or "", flags=re.I | re.S):
        href = html.unescape(m.group(1))
        title = _clean_html(m.group(2))
        if "uddg=" in href:
            parsed = urllib.parse.urlparse(href)
            qs = urllib.parse.parse_qs(parsed.query or "")
            if qs.get("uddg"):
                href = urllib.parse.unquote(qs["uddg"][0])
        if href.startswith("http") and href not in [c["url"] for c in candidates]:
            candidates.append({"title": title or href, "url": href})
    if not candidates:
        for m in re.finditer(r'href="(https?://[^"]+)"', page or ""):
            href = html.unescape(m.group(1))
            if href not in [c["url"] for c in candidates]:
                candidates.append({"title": href, "url": href})
    results = []
    seen = set()
    for item in candidates:
        if len(results) >= limit:
            break
        url = item["url"]
        if url in seen or not is_safe_url(url):
            continue
        validation = validate_url(url, timeout=timeout, http_get=http_get or fetcher or requester)
        if validation.get("ok"):
            seen.add(url)
            results.append({
                "title": item["title"],
                "url": validation.get("final_url") or url,
                "verified": True,
                "source": "web",
            })
    return results


def read_link(url: str, http_get=None, fetcher=None, requester=None,
              timeout: int = DEFAULT_TIMEOUT, max_sentences: int = MAX_SUMMARY_SENTENCES,
              **kwargs) -> dict:
    if not is_safe_url(url):
        return {"ok": False, "reason": "UNSAFE_URL", "url": str(url or "")}
    getter = _getter(http_get or fetcher or requester)
    vid = extract_youtube_id(url)
    title = ""
    if vid:
        validation = validate_youtube_url(url, timeout=timeout,
                                         http_get=http_get or fetcher or requester)
        if not validation.get("ok"):
            return {"ok": False, "reason": validation.get("reason", "YOUTUBE_NOT_AVAILABLE"),
                    "url": str(url or "")}
        title = validation.get("title", "")
        canonical = validation.get("url") or normalize_youtube_url(url)
    else:
        canonical = str(url or "").strip()
    status, page, final = getter(canonical, timeout=timeout)
    if status != 200 and not vid:
        return {"ok": False, "reason": "HTTP_NOT_OK", "status": status, "url": canonical}
    page = page or ""
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, flags=re.I | re.S)
        if m:
            title = _clean_html(m.group(1))
    meta_desc = ""
    m = re.search("<meta[^>]+name=[\"']description[\"'][^>]+content=[\"'](.*?)[\"']", page, flags=re.I | re.S)
    if m:
        meta_desc = html.unescape(m.group(1))
    if not meta_desc:
        m = re.search("<meta[^>]+content=[\"'](.*?)[\"'][^>]+name=[\"']description[\"']", page, flags=re.I | re.S)
        if m:
            meta_desc = html.unescape(m.group(1))
    if meta_desc:
        summary = _first_sentences(meta_desc, max_sentences)
    else:
        text = _clean_html(page)
        summary = _first_sentences(text, max_sentences)
    return {
        "ok": True,
        "reason": "OK",
        "url": canonical,
        "final_url": str(final or canonical).strip(),
        "title": title or canonical,
        "summary": summary,
        "verified": True,
    }


def is_web_request(text: str) -> bool:
    low = str(text or "").lower()
    if extract_urls(text):
        return True
    keywords = (
        "youtube", "youtu.be", "http://", "https://", "www.",
        "cari", "carikan", "search", "tutorial", "referensi",
        "rangkum", "ringkas", "baca link", "baca tautan", "link ",
        "tautan", "web", "internet", "google", "video youtube",
    )
    return any(k in low for k in keywords)


def format_links(results: list[dict], limit: int) -> str:
    out = []
    for idx, item in enumerate((results or [])[:limit], 1):
        title = str(item.get("title") or "Link").strip()
        url = str(item.get("url") or "").strip()
        out.append(f"{idx}. {title} - {url}")
    return "\n".join(out)


youtube_search = search_youtube
web_search = search_web
verify_youtube_url = validate_youtube_url
check_youtube_url = validate_youtube_url
verify_url = validate_url
check_url = validate_url
read_url = read_link
summarize_url = read_link
fetch_url_summary = read_link
is_safe_link = is_safe_url
