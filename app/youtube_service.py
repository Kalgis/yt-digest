"""YouTube data fetching, Takeout CSV parsing, transcript, chapters, links, and spam filtering."""

from __future__ import annotations

import asyncio
import csv
import html
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx

try:
    from youtube_transcript_api import YouTubeTranscriptApi
except ImportError:  # pragma: no cover - handled gracefully if missing
    YouTubeTranscriptApi = None  # type: ignore[assignment]

try:
    import yt_dlp
except ImportError:  # pragma: no cover
    yt_dlp = None  # type: ignore[assignment]


YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
CHANNEL_ID_RE = re.compile(r"(UC[A-Za-z0-9_-]{22})")
_CORRUPTED_TITLE_TIME_RE = re.compile(r"^(?:\d{1,2}:)?\d{1,2}:\d{2}(?:\s*(?:now\s+playing|new|live|watched))?$", re.IGNORECASE)
_PLACEHOLDER_TITLE_RE = re.compile(r"^Film [A-Za-z0-9_-]{11}$")

MAX_TAKEOUT_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_TAKEOUT_ZIP_ENTRY_BYTES = 150 * 1024 * 1024
MAX_TAKEOUT_ZIP_TOTAL_BYTES = 200 * 1024 * 1024


def is_corrupted_ext_title(title: str | None) -> bool:
    """Detect scraped thumbnail/overlay strings instead of real YouTube video titles."""
    t = " ".join(str(title or "").split()).strip()
    if not t:
        return True
    low = t.lower()
    if low in {"live", "shorts", "premiere", "premiera", "na żywo", "watched", "now playing"}:
        return True
    if "now playing" in low:
        return True
    if low.startswith("watched") and any(ch.isdigit() for ch in low[:24]):
        return True
    if _CORRUPTED_TITLE_TIME_RE.match(t) or _PLACEHOLDER_TITLE_RE.match(t):
        return True
    return False
URL_RE = re.compile(r"https?://[^\s<>\"'\)\]]+", re.IGNORECASE)
CHAPTER_LINE_RE = re.compile(
    r"(?:^|\s)(\d{1,2}:)?(\d{1,2}):(\d{2})(?:\s*[-–—|]?\s*(.+))?$"
)

PROMO_DOMAINS = {
    "nordvpn.com",
    "surfshark.com",
    "squarespace.com",
    "skillshare.com",
    "brilliant.org",
    "betterhelp.com",
    "audible.com",
    "amzn.to",
    "patreon.com",
    "buymeacoffee.com",
    "ko-fi.com",
    "linktr.ee",
    "bit.ly",
    "tinyurl.com",
    "geni.us",
    "expressvpn.com",
    "incogni.com",
    "aura.com",
    "saily.com",
    "shopify.com",
    "hostinger.com",
    "factor75.com",
    "ag1.com",
    "drinkag1.com",
}

SOCIAL_DOMAINS = {
    "instagram.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "facebook.com",
    "discord.gg",
    "discord.com",
    "linkedin.com",
    "twitch.tv",
    "threads.net",
    "bsky.app",
    "youtube.com",
    "youtu.be",
}

SPAM_PATTERNS = [
    re.compile(r"\b(whatsapp|telegram|t\.me/|wa\.me/)\b", re.IGNORECASE),
    re.compile(r"\b(forex|crypto\s*signal|bitcoin\s*profit|binary\s*option|guaranteed\s*return)\b", re.IGNORECASE),
    re.compile(r"\b(mrbeast|giveaway|claim\s*your\s*prize|won\s*a\s*prize)\b", re.IGNORECASE),
    re.compile(r"(http[s]?://|www\.)\S+", re.IGNORECASE),
    re.compile(r"\b(invest\s*with|trading\s*coach|mentor\s*helped\s*me|earn\s*\$?\d{3,}\s*daily)\b", re.IGNORECASE),
    re.compile(r"\b(sub\s*for\s*sub|check\s*my\s*channel|visit\s*my\s*profile)\b", re.IGNORECASE),
    re.compile(r"^[0-9\W_]+$"),
]

LOW_SIGNAL_EXACT = {
    "first",
    "first!",
    "pierwszy",
    "pierwszy!",
    "super",
    "super film",
    "fajne",
    "nice",
    "great video",
    "good video",
    "love this",
    "thanks",
    "dzięki",
    "dzieki",
}

PROMO_COMMENT_RE = re.compile(
    r"\b(kod\s*rabatowy|promo\s*code|use\s*code|z\s*kodem|discount|sponsored\s*by|partner\s*odcinka|link\s*w\s*opisie)\b",
    re.IGNORECASE,
)


def format_timestamp(seconds: int | float | None) -> str:
    """Format seconds as MM:SS or H:MM:SS."""
    if seconds is None or seconds < 0:
        return "00:00"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def extract_video_id(url_or_id: str) -> str | None:
    """Extract an 11-char YouTube video ID from a URL or raw ID."""
    text = (url_or_id or "").strip()
    if not text:
        return None
    if YOUTUBE_ID_RE.match(text):
        return text

    parsed = urlparse(text)
    host = parsed.netloc.lower()
    path = parsed.path or ""

    if "youtu.be" in host:
        candidate = path.strip("/").split("/")[0]
        return candidate if YOUTUBE_ID_RE.match(candidate) else None

    if "youtube.com" in host or "youtube-nocookie.com" in host:
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"]:
            candidate = qs["v"][0].strip()
            if YOUTUBE_ID_RE.match(candidate):
                return candidate
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
            candidate = parts[1].strip()
            if YOUTUBE_ID_RE.match(candidate):
                return candidate

    return None


def parse_takeout_csv(content_bytes: bytes) -> list[dict[str, str]]:
    """Parse Google Takeout subscriptions CSV (EN or PL headers, with optional UTF-8 BOM)."""
    text = content_bytes.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return []

    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        return []

    header = [h.strip().lower() for h in rows[0]]
    id_idx, url_idx, title_idx = 0, 1, 2
    start_row = 0

    header_joined = "|".join(header)
    if any(
        token in header_joined
        for token in ("channel id", "identyfikator kanału", "channel url", "adres url", "tytuł kanału", "channel title")
    ):
        start_row = 1
        for i, col in enumerate(header):
            if col in ("channel id", "identyfikator kanału", "id"):
                id_idx = i
            elif col in ("channel url", "adres url kanału", "url"):
                url_idx = i
            elif col in ("channel title", "tytuł kanału", "title", "nazwa"):
                title_idx = i

    channels: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows[start_row:]:
        if len(row) <= id_idx:
            continue
        cid = row[id_idx].strip()
        if not cid or cid in seen:
            continue
        curl = row[url_idx].strip() if len(row) > url_idx else f"https://www.youtube.com/channel/{cid}"
        ctitle = row[title_idx].strip() if len(row) > title_idx else cid
        if not cid.startswith("UC") and curl:
            m = CHANNEL_ID_RE.search(curl)
            if m:
                cid = m.group(1)
        if not cid or cid in seen:
            continue
        seen.add(cid)
        channels.append(
            {
                "channel_id": cid,
                "url": curl or f"https://www.youtube.com/channel/{cid}",
                "title": ctitle or cid,
            }
        )
    return channels


WATCHED_PREFIX_RE = re.compile(r"^(?:watched\s+|obejrzano:?\s+)", re.IGNORECASE)
HANDLE_RE = re.compile(r"(?:^|[\s/\"'>])@([A-Za-z0-9_.-]{3,30})\b")
WATCH_HTML_LINK_RE = re.compile(
    r'<a\s+href="(https?://(?:www\.)?youtube\.com/watch\?[^"]*)"[^>]*>([^<]+)</a>',
    re.IGNORECASE,
)
WATCH_HTML_CHANNEL_RE = re.compile(
    r'<a\s+href="https?://(?:www\.)?youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"[^>]*>([^<]+)</a>',
    re.IGNORECASE,
)
WATCH_HTML_DATE_RE = re.compile(
    r"(\d{1,2})\s+([A-Za-ząćęłńóśźżĄĆĘŁŃÓŚŹŻ]{3,4})\.?\s+(\d{4}),\s+(\d{1,2}):(\d{2}):(\d{2})"
)
MONTH_MAP = {
    "sty": 1, "lut": 2, "mar": 3, "kwi": 4, "maj": 5, "cze": 6,
    "lip": 7, "sie": 8, "wrz": 9, "paź": 10, "paz": 10, "lis": 11, "gru": 12,
    "jan": 1, "feb": 2, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


SHORT_HASHTAG_RE = re.compile(r"#shorts?\b", re.IGNORECASE)


def is_short_entry(
    url: str | None = None,
    title: str | None = None,
    duration_sec: int | None = None,
) -> bool:
    """Return True if a YouTube item looks like a Short (URL, hashtag, or <= 90s duration)."""
    if url and "/shorts/" in url.lower():
        return True
    if title and SHORT_HASHTAG_RE.search(title):
        return True
    if duration_sec is not None and 0 < duration_sec <= 90:
        return True
    return False


def parse_watch_history_json(content_bytes: bytes, max_items: int = 300) -> list[dict[str, Any]]:
    """Parse Google Takeout watch-history.json into deduplicated video entries."""
    text = content_bytes.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in data:
        if not isinstance(entry, dict):
            continue
        title_url = str(entry.get("titleUrl") or "").strip()
        vid = extract_video_id(title_url)
        if not vid or vid in seen:
            continue
        seen.add(vid)

        raw_title = str(entry.get("title") or "").strip()
        clean_title = WATCHED_PREFIX_RE.sub("", raw_title).strip() or f"Film {vid}"
        if is_short_entry(title_url, clean_title):
            continue

        channel_id: str | None = None
        channel_title: str | None = None
        subtitles = entry.get("subtitles")
        if isinstance(subtitles, list) and subtitles and isinstance(subtitles[0], dict):
            channel_title = (subtitles[0].get("name") or "").strip() or None
            ch_url = str(subtitles[0].get("url") or "")
            m = CHANNEL_ID_RE.search(ch_url)
            if m:
                channel_id = m.group(1)

        items.append(
            {
                "video_id": vid,
                "title": clean_title,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "channel_id": channel_id,
                "channel_title": channel_title,
                "watched_at": entry.get("time"),
            }
        )
        if len(items) >= max_items:
            break
    return items


def _parse_takeout_html_date(snippet: str) -> str | None:
    m = WATCH_HTML_DATE_RE.search(snippet)
    if not m:
        return None
    day, mon_str, year, hour, minute, second = m.groups()
    month = MONTH_MAP.get(mon_str.lower())
    if not month:
        return None
    try:
        dt = datetime(int(year), month, int(day), int(hour), int(minute), int(second), tzinfo=timezone.utc)
        return dt.isoformat()
    except ValueError:
        return None


def parse_watch_history_html(content_bytes: bytes, max_items: int = 300) -> list[dict[str, Any]]:
    """Fallback parser for Google Takeout watch-history.html."""
    text = content_bytes.decode("utf-8-sig", errors="replace")
    if not text:
        return []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in WATCH_HTML_LINK_RE.finditer(text):
        raw_url, raw_title = match.group(1), match.group(2)
        vid = extract_video_id(html.unescape(raw_url))
        if not vid or vid in seen:
            continue
        seen.add(vid)

        clean_title = html.unescape(raw_title).strip() or f"Film {vid}"
        if is_short_entry(html.unescape(raw_url), clean_title):
            continue
        snippet = text[match.end() : match.end() + 450]
        div_end = snippet.find("</div>")
        if div_end != -1:
            snippet = snippet[:div_end]

        channel_id: str | None = None
        channel_title: str | None = None
        ch_match = WATCH_HTML_CHANNEL_RE.search(snippet)
        if ch_match:
            channel_id = ch_match.group(1)
            channel_title = html.unescape(ch_match.group(2)).strip() or None
        else:
            cm = CHANNEL_ID_RE.search(snippet)
            if cm:
                channel_id = cm.group(1)

        watched_at = _parse_takeout_html_date(snippet)

        items.append(
            {
                "video_id": vid,
                "title": clean_title,
                "url": f"https://www.youtube.com/watch?v={vid}",
                "channel_id": channel_id,
                "channel_title": channel_title,
                "watched_at": watched_at,
            }
        )
        if len(items) >= max_items:
            break
    return items


def parse_takeout_upload(content_bytes: bytes, filename: str = "") -> dict[str, Any]:
    """Parse an uploaded Google Takeout .zip, .csv, .json, or .html file."""
    if len(content_bytes) > MAX_TAKEOUT_UPLOAD_BYTES:
        raise ValueError("Plik Takeout przekracza bezpieczny limit rozmiaru (50 MB).")
    channels: list[dict[str, str]] = []
    watch_history: list[dict[str, Any]] = []
    files_detected: list[str] = []
    is_empty_takeout_archive = False

    lower_name = (filename or "").lower()
    is_zip = lower_name.endswith(".zip") or zipfile.is_zipfile(io.BytesIO(content_bytes))

    if is_zip:
        has_archive_browser = False
        history_html_candidates: list[str] = []
        total_uncompressed = 0
        with zipfile.ZipFile(io.BytesIO(content_bytes)) as zf:
            names = zf.namelist()
            for name in names:
                info = zf.getinfo(name)
                if info.file_size > MAX_TAKEOUT_ZIP_ENTRY_BYTES:
                    raise ValueError(f"Wpis archiwum '{name}' przekracza bezpieczny limit rozpakowania.")
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_TAKEOUT_ZIP_TOTAL_BYTES:
                    raise ValueError("Łączny rozmiar archiwum Takeout po rozpakowaniu przekracza limit 200 MB.")
                low = name.lower()
                if low.endswith("/"):
                    continue
                if "archive_browser.html" in low:
                    has_archive_browser = True
                    continue
                is_search_hist = any(tok in low for tok in ("wyszukiwan", "search-history", "search_history"))
                if low.endswith(".csv") and ("subscrip" in low or "subskrypcj" in low):
                    parsed_ch = parse_takeout_csv(zf.read(name))
                    if parsed_ch:
                        files_detected.append(name)
                        channels.extend(parsed_ch)
                elif not is_search_hist and low.endswith(".json") and ("watch-history" in low or "historia" in low):
                    parsed_hist = parse_watch_history_json(zf.read(name))
                    if parsed_hist:
                        files_detected.append(name)
                        watch_history.extend(parsed_hist)
                elif not is_search_hist and (low.endswith(".html") or low.endswith(".htm")) and ("watch-history" in low or "historia" in low):
                    history_html_candidates.append(name)

            if not watch_history and history_html_candidates:
                for name in history_html_candidates:
                    parsed_hist = parse_watch_history_html(zf.read(name))
                    if parsed_hist:
                        files_detected.append(name)
                        watch_history.extend(parsed_hist)

        # Deduplicate channels and watch_history across multiple files if any
        dedup_channels: dict[str, dict[str, str]] = {}
        for ch in channels:
            dedup_channels.setdefault(ch["channel_id"], ch)
        channels = list(dedup_channels.values())

        dedup_hist: dict[str, dict[str, Any]] = {}
        for h in watch_history:
            dedup_hist.setdefault(h["video_id"], h)
        watch_history = list(dedup_hist.values())

        if not channels and not watch_history and has_archive_browser:
            is_empty_takeout_archive = True
    elif lower_name.endswith(".json"):
        watch_history = parse_watch_history_json(content_bytes)
        if watch_history and filename:
            files_detected.append(filename)
    elif lower_name.endswith(".html") or lower_name.endswith(".htm"):
        watch_history = parse_watch_history_html(content_bytes)
        if watch_history and filename:
            files_detected.append(filename)
    else:
        channels = parse_takeout_csv(content_bytes)
        if channels and filename:
            files_detected.append(filename)

    return {
        "channels": channels,
        "watch_history": watch_history,
        "files_detected": files_detected,
        "is_empty_takeout_archive": is_empty_takeout_archive,
    }


def parse_channels_bulk_text(raw_text: str) -> list[dict[str, str]]:
    """Extract unique channel IDs (UC...) and @handles from pasted URLs, handles, or HTML source."""
    text = raw_text or ""
    results: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    seen_handles: set[str] = set()

    for m in CHANNEL_ID_RE.finditer(text):
        cid = m.group(1)
        if cid not in seen_ids:
            seen_ids.add(cid)
            results.append(
                {
                    "channel_id": cid,
                    "url_or_id": f"https://www.youtube.com/channel/{cid}",
                    "handle": "",
                }
            )

    for m in HANDLE_RE.finditer(text):
        handle_body = m.group(1)
        # Skip common non-channel handles/CSS/JS tokens if any
        low = handle_body.lower()
        if low in ("media", "keyframes", "import", "charset", "font-face", "supports"):
            continue
        handle = f"@{handle_body}"
        if low not in seen_handles:
            seen_handles.add(low)
            results.append(
                {
                    "channel_id": "",
                    "url_or_id": f"https://www.youtube.com/{handle}",
                    "handle": handle,
                }
            )

    return results


def resolve_channel_from_url(url_or_id: str) -> dict[str, Any]:
    """Resolve channel_id, title, handle, and canonical URL from a YouTube channel or video URL."""
    raw = (url_or_id or "").strip()
    if not raw:
        raise ValueError("Podaj URL kanału lub identyfikator UC...")

    m = CHANNEL_ID_RE.search(raw)
    if m and ("/channel/" in raw or raw.startswith("UC")):
        cid = m.group(1)
        return {
            "channel_id": cid,
            "title": cid,
            "handle": None,
            "url": f"https://www.youtube.com/channel/{cid}",
        }

    if yt_dlp is None:
        raise RuntimeError("Brak biblioteki yt-dlp do rozpoznania kanału.")

    target = raw
    if raw.startswith("@"):
        target = f"https://www.youtube.com/{raw}"

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": 1,
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(target, download=False)

    if not info:
        raise ValueError(f"Nie udało się odczytać danych kanału z: {raw}")

    cid = info.get("channel_id") or info.get("uploader_id") or info.get("id")
    if cid and not str(cid).startswith("UC") and info.get("channel_url"):
        m2 = CHANNEL_ID_RE.search(info["channel_url"])
        if m2:
            cid = m2.group(1)

    if not cid or not str(cid).startswith("UC"):
        # Sometimes flat playlist puts channel_id inside first entry
        entries = info.get("entries") or []
        if entries and isinstance(entries[0], dict):
            cid = entries[0].get("channel_id") or cid

    if not cid or not str(cid).startswith("UC"):
        raise ValueError(f"Nie znaleziono stabilnego channel_id (UC...) dla: {raw}")

    title = info.get("channel") or info.get("uploader") or info.get("title") or str(cid)
    handle = info.get("uploader_id") if str(info.get("uploader_id") or "").startswith("@") else None
    canon_url = info.get("channel_url") or f"https://www.youtube.com/channel/{cid}"
    return {
        "channel_id": str(cid),
        "title": str(title).replace(" - Videos", "").strip(),
        "handle": handle,
        "url": canon_url,
    }


def _parse_atom_feed(xml_text: str, channel_id: str, days_lookback: int) -> list[dict[str, Any]]:
    """Parse YouTube Atom XML feed entries within the lookback window."""
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    root = ET.fromstring(xml_text)
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, days_lookback))
    channel_title_el = root.find("atom:title", ns)
    feed_channel_title = channel_title_el.text.strip() if channel_title_el is not None and channel_title_el.text else None

    videos: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", ns):
        vid_el = entry.find("yt:videoId", ns)
        title_el = entry.find("atom:title", ns)
        pub_el = entry.find("atom:published", ns)
        if vid_el is None or not vid_el.text:
            continue
        video_id = vid_el.text.strip()
        published_at = pub_el.text.strip() if pub_el is not None and pub_el.text else None
        if published_at:
            try:
                pub_dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
                if pub_dt < cutoff:
                    continue
            except ValueError:
                pass

        link_el = entry.find("atom:link", ns)
        url = (
            link_el.attrib.get("href")
            if link_el is not None and link_el.attrib.get("href")
            else f"https://www.youtube.com/watch?v={video_id}"
        )

        # Skip Shorts URLs or #shorts titles in feed
        if is_short_entry(url, title_el.text if title_el is not None else ""):
            continue

        author_el = entry.find("atom:author/atom:name", ns)
        author_name = (
            author_el.text.strip()
            if author_el is not None and author_el.text
            else feed_channel_title or channel_id
        )

        media_group = entry.find("media:group", ns)
        desc = ""
        thumb = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
        if media_group is not None:
            desc_el = media_group.find("media:description", ns)
            if desc_el is not None and desc_el.text:
                desc = desc_el.text.strip()
            thumb_el = media_group.find("media:thumbnail", ns)
            if thumb_el is not None and thumb_el.attrib.get("url"):
                thumb = thumb_el.attrib["url"]

        videos.append(
            {
                "video_id": video_id,
                "channel_id": channel_id,
                "channel_title": author_name,
                "title": title_el.text.strip() if title_el is not None and title_el.text else video_id,
                "url": url,
                "published_at": published_at,
                "description": desc,
                "thumbnail_url": thumb,
            }
        )
    return videos


async def fetch_rss_for_channel(
    channel_id: str,
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    days_lookback: int = 14,
) -> tuple[str, list[dict[str, Any]], str | None]:
    """Fetch and parse RSS feed for a single YouTube channel (preferring UULF long-form playlist)."""
    fallback_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    candidate_urls = [fallback_url]
    if channel_id.startswith("UC") and len(channel_id) == 24:
        uulf_id = "UULF" + channel_id[2:]
        candidate_urls.insert(0, f"https://www.youtube.com/feeds/videos.xml?playlist_id={uulf_id}")

    async with semaphore:
        last_err: str | None = None
        for feed_url in candidate_urls:
            try:
                resp = await client.get(feed_url, timeout=15.0)
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                items = _parse_atom_feed(resp.text, channel_id, days_lookback)
                return channel_id, items, None
            except Exception as exc:
                last_err = str(exc)
        return channel_id, [], last_err or "RSS error"


async def sync_core_rss_feeds(
    channel_ids: list[str],
    days_lookback: int = 14,
) -> dict[str, Any]:
    """Concurrently fetch RSS feeds for all core channels."""
    if not channel_ids:
        return {"items": [], "errors": {}, "channels_checked": 0}

    semaphore = asyncio.Semaphore(10)
    headers = {"User-Agent": "YT-Digest-Local/1.0"}
    async with httpx.AsyncClient(headers=headers, follow_redirects=True) as client:
        tasks = [
            fetch_rss_for_channel(cid, client, semaphore, days_lookback=days_lookback)
            for cid in channel_ids
        ]
        results = await asyncio.gather(*tasks)

    all_items: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for cid, items, err in results:
        if err:
            errors[cid] = err
        else:
            all_items.extend(items)
    return {
        "items": all_items,
        "errors": errors,
        "channels_checked": len(channel_ids),
    }


def parse_chapters(
    yt_dlp_chapters: list[dict[str, Any]] | None,
    description: str | None,
    duration_sec: int | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized chapter markers from yt-dlp metadata or video description."""
    chapters: list[dict[str, Any]] = []
    if yt_dlp_chapters:
        for ch in yt_dlp_chapters:
            start = int(ch.get("start_time") or 0)
            title = str(ch.get("title") or "").strip()
            if title:
                chapters.append(
                    {
                        "start_sec": start,
                        "timestamp": format_timestamp(start),
                        "title": title,
                    }
                )
        if chapters:
            return chapters

    if not description:
        return []

    seen_secs: set[int] = set()
    for line in description.splitlines():
        clean = line.strip()
        if not clean:
            continue
        m = re.match(r"^(?:[-•*]\s*)?(\d{1,2}:)?(\d{1,2}):(\d{2})\s*[-–—|:]?\s*(.+)$", clean)
        if not m:
            # Also try timestamp at end: "Intro - 00:00"
            m_end = re.match(r"^(.+?)\s*[-–—|:]\s*(\d{1,2}:)?(\d{1,2}):(\d{2})$", clean)
            if not m_end:
                continue
            title_part = m_end.group(1).strip()
            h_part, m_part, s_part = m_end.group(2), m_end.group(3), m_end.group(4)
        else:
            h_part, m_part, s_part = m.group(1), m.group(2), m.group(3)
            title_part = m.group(4).strip()

        hours = int(h_part[:-1]) if h_part else 0
        mins = int(m_part)
        secs = int(s_part)
        if mins >= 60 or secs >= 60:
            continue
        total_sec = hours * 3600 + mins * 60 + secs
        if duration_sec and total_sec > duration_sec:
            continue
        if total_sec in seen_secs or not title_part:
            continue
        seen_secs.add(total_sec)
        chapters.append(
            {
                "start_sec": total_sec,
                "timestamp": format_timestamp(total_sec),
                "title": title_part[:140],
            }
        )

    chapters.sort(key=lambda c: c["start_sec"])
    return chapters if len(chapters) >= 2 else []


def extract_and_classify_links(description: str | None) -> list[dict[str, str]]:
    """Extract unique URLs from description and classify them into knowledge, promo, or social."""
    if not description:
        return []
    raw_urls = URL_RE.findall(description)
    seen: set[str] = set()
    links: list[dict[str, str]] = []

    for raw in raw_urls:
        url = raw.rstrip(".,;:!?)")
        if url in seen:
            continue
        seen.add(url)
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        if domain.startswith("www."):
            domain = domain[4:]
        query_lower = (parsed.query or "").lower()

        is_promo = (
            any(domain == p or domain.endswith("." + p) for p in PROMO_DOMAINS)
            or any(tok in query_lower for tok in ("utm_", "ref=", "aff=", "sponsor", "coupon", "promo"))
            or any(tok in parsed.path.lower() for tok in ("/sponsor", "/partner", "/offer", "/discount"))
        )
        is_social = any(domain == s or domain.endswith("." + s) for s in SOCIAL_DOMAINS)

        if is_promo:
            category = "promo"
        elif is_social:
            category = "social"
        else:
            category = "knowledge"

        links.append({"url": url, "domain": domain, "category": category})

    return links


def filter_comments(
    raw_comments: list[dict[str, Any]],
    channel_author: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Filter out crypto/bot spam, promos, and zero-substance noise; keep top substantive comments."""
    cleaned: list[dict[str, Any]] = []
    seen_texts: set[str] = set()
    author_norm = (channel_author or "").strip().lower()

    for item in raw_comments:
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        author = str(item.get("author") or "Widz").strip()
        likes = int(item.get("likes") or 0)
        norm = re.sub(r"\s+", " ", text.lower()).strip()

        if len(norm) < 15 or norm in LOW_SIGNAL_EXACT:
            continue
        if norm in seen_texts:
            continue
        if any(pat.search(text) for pat in SPAM_PATTERNS):
            continue
        if author_norm and author.lower() == author_norm and PROMO_COMMENT_RE.search(text):
            continue

        seen_texts.add(norm)
        cleaned.append(
            {
                "author": author[:60],
                "text": text[:900],
                "likes": likes,
            }
        )

    cleaned.sort(key=lambda c: c["likes"], reverse=True)
    return cleaned[:limit]


def _format_transcript_segments(segments: list[Any]) -> str:
    """Join transcript snippets with periodic [MM:SS] markers roughly every 60 seconds."""
    lines: list[str] = []
    last_marker_sec = -60
    bucket: list[str] = []

    for seg in segments:
        if isinstance(seg, dict):
            start = float(seg.get("start") or 0.0)
            txt = str(seg.get("text") or "").replace("\n", " ").strip()
        else:
            start = float(getattr(seg, "start", 0.0) or 0.0)
            txt = str(getattr(seg, "text", "") or "").replace("\n", " ").strip()
        if not txt:
            continue

        if start - last_marker_sec >= 60:
            if bucket:
                lines.append(" ".join(bucket))
                bucket = []
            lines.append(f"[{format_timestamp(start)}]")
            last_marker_sec = int(start)
        bucket.append(txt)

    if bucket:
        lines.append(" ".join(bucket))
    return "\n".join(lines).strip()


def fetch_transcript(video_id: str) -> tuple[str | None, str | None]:
    """Fetch YouTube transcript supporting both youtube-transcript-api >=1.0 and <1.0."""
    if YouTubeTranscriptApi is None:
        return None, None

    preferred_langs = ["pl", "en", "en-US", "en-GB"]
    try:
        transcript_obj = None
        if hasattr(YouTubeTranscriptApi, "list_transcripts"):
            transcript_list = YouTubeTranscriptApi.list_transcripts(video_id)
            try:
                transcript_obj = transcript_list.find_transcript(preferred_langs)
            except Exception:
                available = list(transcript_list)
                if available:
                    transcript_obj = available[0]
        else:
            api = YouTubeTranscriptApi()
            transcript_list = api.list(video_id)
            try:
                transcript_obj = transcript_list.find_transcript(preferred_langs)
            except Exception:
                available = list(transcript_list)
                if available:
                    transcript_obj = available[0]

        if transcript_obj is None:
            return None, None

        fetched = transcript_obj.fetch()
        raw_segments = list(fetched)
        text = _format_transcript_segments(raw_segments)
        lang = getattr(transcript_obj, "language_code", None)
        return (text or None), lang
    except Exception:
        return None, None


def _fetch_comments_via_yt_api(video_id: str, api_key: str, max_results: int = 40) -> list[dict[str, Any]]:
    url = "https://www.googleapis.com/youtube/v3/commentThreads"
    params = {
        "part": "snippet",
        "videoId": video_id,
        "order": "relevance",
        "maxResults": max_results,
        "textFormat": "plainText",
        "key": api_key,
    }
    with httpx.Client(timeout=15.0) as client:
        resp = client.get(url, params=params)
        resp.raise_for_status()
        data = resp.json()

    raw: list[dict[str, Any]] = []
    for item in data.get("items", []):
        snip = ((item.get("snippet") or {}).get("topLevelComment") or {}).get("snippet") or {}
        raw.append(
            {
                "author": snip.get("authorDisplayName") or "Widz",
                "text": snip.get("textDisplay") or "",
                "likes": int(snip.get("likeCount") or 0),
            }
        )
    return raw


def parse_watch_live_metadata(html_text: str) -> dict[str, Any]:
    """Parse upcoming/live broadcast status, scheduled start timestamp, and length from YouTube watch HTML."""
    text = html_text or ""
    if not text:
        return {}

    m_upcoming = re.search(r'"isUpcoming"\s*:\s*(true|false)', text)
    m_live_now = re.search(r'"isLiveNow"\s*:\s*(true|false)', text)
    m_live_content = re.search(r'"isLiveContent"\s*:\s*(true|false)', text)
    m_start_ts = re.search(r'"startTimestamp"\s*:\s*"([^"]+)"', text)
    m_sched_epoch = re.search(r'"scheduledStartTime"\s*:\s*"(\d+)"', text)
    m_play_status = re.search(r'"status"\s*:\s*"(LIVE_STREAM_OFFLINE|OK|UNPLAYABLE)"', text)
    m_len = re.search(r'"lengthSeconds"\s*:\s*"(\d+)"', text)
    m_pub_date = re.search(r'"publishDate"\s*:\s*"([^"]+)"', text)
    m_up_date = re.search(r'"uploadDate"\s*:\s*"([^"]+)"', text)

    is_upcoming = bool(m_upcoming and m_upcoming.group(1) == "true")
    is_live_now = bool(m_live_now and m_live_now.group(1) == "true")
    is_live_content = bool(m_live_content and m_live_content.group(1) == "true")
    play_status = m_play_status.group(1) if m_play_status else ""

    published_at: str | None = None
    for m_dt in (m_pub_date, m_up_date):
        if m_dt and not published_at:
            raw_d = m_dt.group(1).strip()
            if len(raw_d) == 10 and raw_d[4] == "-" and raw_d[7] == "-":
                published_at = f"{raw_d}T00:00:00+00:00"
            else:
                try:
                    dt = datetime.fromisoformat(raw_d.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    published_at = dt.astimezone(timezone.utc).isoformat()
                except ValueError:
                    pass

    scheduled_start_at: str | None = None
    if m_start_ts:
        raw_ts = m_start_ts.group(1).strip()
        try:
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            scheduled_start_at = dt.astimezone(timezone.utc).isoformat()
        except ValueError:
            scheduled_start_at = raw_ts or None
    if not scheduled_start_at and m_sched_epoch:
        try:
            epoch_val = int(m_sched_epoch.group(1))
            if epoch_val > 0:
                scheduled_start_at = datetime.fromtimestamp(epoch_val, tz=timezone.utc).isoformat()
        except (ValueError, OSError):
            pass

    if is_upcoming or play_status == "LIVE_STREAM_OFFLINE":
        live_status = "upcoming"
    elif is_live_now:
        live_status = "live"
    elif is_live_content:
        live_status = "was_live"
    else:
        live_status = "none"

    duration_sec: int | None = None
    if m_len and live_status not in ("upcoming", "live"):
        try:
            secs = int(m_len.group(1))
            if secs > 0:
                duration_sec = secs
        except ValueError:
            pass

    return {
        "live_status": live_status,
        "scheduled_start_at": scheduled_start_at if live_status in ("upcoming", "live") else None,
        "duration_sec": duration_sec,
        "published_at": published_at,
    }


def fetch_watch_live_metadata(video_id: str, timeout: float = 8.0) -> dict[str, Any]:
    """Synchronously fetch YouTube watch page and extract live/upcoming schedule metadata."""
    if not video_id:
        return {}
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
            resp = client.get(f"https://www.youtube.com/watch?v={video_id}")
            if resp.status_code != 200:
                return {}
            return parse_watch_live_metadata(resp.text)
    except Exception:
        return {}


async def probe_live_statuses_async(
    video_ids: list[str],
    concurrency: int = 8,
    timeout: float = 8.0,
) -> dict[str, dict[str, Any]]:
    """Concurrently probe YouTube watch pages for upcoming/live broadcast status."""
    clean_ids = [vid for vid in dict.fromkeys(video_ids) if vid]
    if not clean_ids:
        return {}
    sem = asyncio.Semaphore(max(1, concurrency))
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    out: dict[str, dict[str, Any]] = {}

    async def _one(client: httpx.AsyncClient, vid: str) -> None:
        async with sem:
            try:
                resp = await client.get(f"https://www.youtube.com/watch?v={vid}")
                if resp.status_code == 200:
                    meta = parse_watch_live_metadata(resp.text)
                    if meta:
                        out[vid] = meta
            except Exception:
                return

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, headers=headers) as client:
        await asyncio.gather(*[_one(client, vid) for vid in clean_ids])
    return out


def fetch_video_enrichment(
    video_id: str,
    youtube_api_key: str = "",
    fetch_comments: bool = True,
) -> dict[str, Any]:
    """Fetch full metadata, chapters, classified links, filtered comments, and transcript."""
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    live_meta = fetch_watch_live_metadata(video_id)
    if live_meta.get("live_status") == "upcoming":
        return {
            "video_id": video_id,
            "title": None,
            "channel_id": None,
            "channel_title": None,
            "published_at": live_meta.get("published_at"),
            "duration_sec": None,
            "description": None,
            "thumbnail_url": None,
            "chapters": [],
            "links": [],
            "comments": [],
            "transcript_text": None,
            "transcript_lang": None,
            "live_status": "upcoming",
            "scheduled_start_at": live_meta.get("scheduled_start_at"),
        }

    meta: dict[str, Any] = {}
    raw_comments: list[dict[str, Any]] = []

    if yt_dlp is not None:
        try:
            want_ytdlp_comments = bool(fetch_comments and not youtube_api_key.strip())
            ydl_opts: dict[str, Any] = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "getcomments": want_ytdlp_comments,
            }
            if want_ytdlp_comments:
                ydl_opts["extractor_args"] = {
                    "youtube": {
                        "max_comments": ["35,all,0,0"],
                        "comment_sort": ["top"],
                    }
                }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(video_url, download=False) or {}
            meta = info
            if want_ytdlp_comments and info.get("comments"):
                for c in info["comments"]:
                    raw_comments.append(
                        {
                            "author": c.get("author") or "Widz",
                            "text": c.get("text") or "",
                            "likes": int(c.get("like_count") or 0),
                        }
                    )
        except Exception:
            meta = {}

    if fetch_comments and youtube_api_key.strip():
        try:
            raw_comments = _fetch_comments_via_yt_api(video_id, youtube_api_key.strip())
        except Exception:
            pass

    description = meta.get("description") or ""
    duration_sec = int(meta["duration"]) if meta.get("duration") else live_meta.get("duration_sec")
    chapters = parse_chapters(meta.get("chapters"), description, duration_sec)
    links = extract_and_classify_links(description)
    channel_title = meta.get("channel") or meta.get("uploader")
    comments = filter_comments(raw_comments, channel_author=channel_title, limit=20)

    transcript_text, transcript_lang = fetch_transcript(video_id)

    published_at = live_meta.get("published_at")
    if not published_at and meta.get("upload_date") and len(str(meta["upload_date"])) == 8:
        d = str(meta["upload_date"])
        published_at = f"{d[:4]}-{d[4:6]}-{d[6:8]}T00:00:00+00:00"

    return {
        "video_id": video_id,
        "title": meta.get("title"),
        "channel_id": meta.get("channel_id"),
        "channel_title": channel_title,
        "published_at": published_at,
        "duration_sec": duration_sec,
        "description": description or None,
        "thumbnail_url": meta.get("thumbnail") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "chapters": chapters,
        "links": links,
        "comments": comments,
        "transcript_text": transcript_text,
        "transcript_lang": transcript_lang,
        "live_status": live_meta.get("live_status"),
        "scheduled_start_at": live_meta.get("scheduled_start_at"),
    }


YT_SEARCH_SP: dict[str, str] = {
    "week": "EgIIAw%3D%3D",
    "month": "EgIIBA%3D%3D",
    "year": "EgIIBQ%3D%3D",
}


def search_youtube_videos(
    query: str,
    max_results: int = 10,
    exclude_channel_id: str | None = None,
    time_filter: str = "all",
    min_duration_sec: int = 0,
) -> list[dict[str, Any]]:
    """Search YouTube via yt-dlp without API quota, with optional time & duration filters."""
    clean_query = (query or "").strip()
    if not clean_query or yt_dlp is None:
        return []

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": max_results,
        "skip_download": True,
        "extractor_args": {"youtube": {"lang": ["pl"]}},
    }
    sp = YT_SEARCH_SP.get((time_filter or "all").lower())
    if sp:
        target = f"https://www.youtube.com/results?search_query={quote_plus(clean_query)}&sp={sp}"
    else:
        target = f"ytsearch{max_results}:{clean_query}"

    results: list[dict[str, Any]] = []
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(target, download=False) or {}

    for entry in info.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        vid = entry.get("id")
        if not vid or not YOUTUBE_ID_RE.match(str(vid)):
            continue
        cid = entry.get("channel_id") or entry.get("uploader_id")
        if exclude_channel_id and cid == exclude_channel_id:
            continue
        duration_sec = int(entry["duration"]) if entry.get("duration") else None
        if min_duration_sec > 0 and duration_sec is not None and duration_sec < min_duration_sec:
            continue
        results.append(
            {
                "video_id": str(vid),
                "title": entry.get("title") or str(vid),
                "url": f"https://www.youtube.com/watch?v={vid}",
                "channel_id": cid if cid and str(cid).startswith("UC") else None,
                "channel_title": entry.get("channel") or entry.get("uploader") or "",
                "duration_sec": duration_sec,
                "view_count": int(entry["view_count"]) if entry.get("view_count") else None,
                "thumbnail_url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            }
        )
    return results


def _is_native_collab_for(hit_channel_low: str, aliases_lower: list[str]) -> bool:
    """Return True if a multi-creator channel string (e.g. 'Host i Guest') includes a tracked alias."""
    if not hit_channel_low:
        return False
    parts = [p.strip() for p in re.split(r"\s+(?:i|and|&)\s+", hit_channel_low) if p.strip()]
    if len(parts) < 2:
        return False
    return any(alias == part or alias in part for alias in aliases_lower for part in parts)


def find_channel_collabs(
    channel_id: str,
    channel_title: str,
    collab_query: str | None = None,
    max_results: int = 10,
    time_filter: str = "month",
) -> list[dict[str, Any]]:
    """Find both native YouTube Collaborator videos and guest appearances on other channels."""
    aliases: list[str] = []
    seen_alias: set[str] = set()
    raw_parts = [p.strip() for p in (collab_query or "").split(",") if p.strip()]
    if channel_title and channel_title.strip():
        raw_parts.append(channel_title.strip())
    for part in raw_parts:
        low = part.lower()
        if low not in seen_alias:
            seen_alias.add(low)
            aliases.append(part)
    aliases = aliases[:3]
    if not aliases:
        return []

    aliases_lower = [a.lower() for a in aliases]
    ch_title_low = (channel_title or "").strip().lower()

    seen_vids: set[str] = set()
    collected: list[dict[str, Any]] = []

    for alias in aliases[:2]:
        queries = [
            (f'"{alias}"', max(15, max_results * 2)),
            (
                f'"{alias}" (podcast OR wywiad OR rozmowa OR gość OR interview OR feat OR collab)',
                max(10, max_results),
            ),
        ]
        for q_text, limit in queries:
            raw_hits = search_youtube_videos(
                q_text,
                max_results=limit,
                exclude_channel_id=channel_id,
                time_filter=time_filter,
                min_duration_sec=90,
            )
            for hit in raw_hits:
                vid = hit["video_id"]
                if vid in seen_vids:
                    continue
                if hit.get("channel_id") == channel_id:
                    continue
                hit_ch_low = (hit.get("channel_title") or "").strip().lower()
                if ch_title_low and hit_ch_low == ch_title_low:
                    continue
                if ch_title_low and any(
                    hit_ch_low.startswith(f"{ch_title_low}{sep}") for sep in (" i ", " and ", " & ")
                ):
                    continue

                is_native = _is_native_collab_for(hit_ch_low, aliases_lower)
                title_low = (hit.get("title") or "").strip().lower()
                if not is_native and not any(a in title_low or a in hit_ch_low for a in aliases_lower):
                    continue

                seen_vids.add(vid)
                hit["collab_kind"] = "native" if is_native else "guest"
                collected.append(hit)

    collected.sort(key=lambda h: 0 if h.get("collab_kind") == "native" else 1)
    return collected[:max_results]
