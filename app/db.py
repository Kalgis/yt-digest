"""SQLite database layer for YT Digest."""

from __future__ import annotations

import array
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "yt_digest.db"

DEFAULT_TASTE_PROFILE = (
    "Preferuję konkretne, merytoryczne materiały z wyraźnymi rozdziałami, przykładami z praktyki, "
    "benchmarkami lub głęboką analizą problemu. Cenię zwięzłość i gęstość wiedzy. "
    "Odrzucam clickbait, rozwlekłe 'gadające głowy' bez nowych danych, powtarzanie oczywistych newsów "
    "oraz treści o charakterze ukrytej reklamy lub lania wody."
)

DEFAULT_SETTINGS: dict[str, str] = {
    "llm_provider": "ollama",
    "ollama_base_url": "http://localhost:11434",
    "ollama_model": "gemma4:12b",
    "ollama_num_ctx": "32768",
    "ollama_temperature": "0.15",
    "ollama_think": "0",
    "ollama_embed_model": "bge-m3",
    "synthesis_provider": "same",
    "synthesis_ollama_model": "",
    "semantic_search_enabled": "1",
    "gemini_api_key": "",
    "gemini_model": "gemini-2.5-flash",
    "youtube_api_key": "",
    "taste_profile": DEFAULT_TASTE_PROFILE,
    "discovery_interests": "",
    "taste_profile_updated_at": "",
    "rss_days_lookback": "14",
    "auto_sync_on_startup": "1",
    "auto_collab_scan_daily": "1",
    "last_collab_scan_at": "",
    "auto_daily_digest": "1",
    "last_daily_digest_date": "",
    "daily_digest_max_analyze": "10",
    "auto_prune_days": "30",
    "hide_shorts": "1",
    "ui_language": "pl",
    "ui_theme": "yt-dark",
    "digest_include_watched": "1",
    "allowed_extension_id": "",
}

VALID_TIERS = ("core", "watchlist", "adhoc", "muted")
VALID_STATUSES = ("new", "to_watch", "watched", "summary_read", "skipped")
VALID_RATINGS = ("1", "2", "3", "4", "5")
LEGACY_RATING_MAP = {"up": "5", "neutral": "3", "down": "1"}
VALID_PRIORITY_TAGS = ("key", "for_fun", "when_time", "later")


def normalize_rating(value: str | int | None) -> str | None:
    """Normalize 1-5 or legacy up/neutral/down rating into '1'..'5' or None."""
    if value is None:
        return None
    raw = str(value).strip().lower()
    if not raw:
        return None
    if raw in LEGACY_RATING_MAP:
        return LEGACY_RATING_MAP[raw]
    if raw in VALID_RATINGS:
        return raw
    return None


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_db_path() -> Path:
    """Resolve the active SQLite database path."""
    env_path = os.environ.get("YT_DIGEST_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


@contextmanager
def get_connection(db_path: Path | str | None = None) -> Iterator[sqlite3.Connection]:
    """Open a configured SQLite connection with WAL mode and foreign keys enabled."""
    path = Path(db_path) if db_path else get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | str | None = None) -> None:
    """Create tables, indexes, and default settings if missing."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS channels (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                handle TEXT,
                url TEXT,
                tier TEXT NOT NULL DEFAULT 'core',
                folder TEXT,
                track_collabs INTEGER NOT NULL DEFAULT 0,
                collab_query TEXT,
                filter_include_keywords TEXT,
                filter_exclude_keywords TEXT,
                filter_min_duration_min INTEGER,
                filter_max_duration_min INTEGER,
                last_rss_sync TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS videos (
                id TEXT PRIMARY KEY,
                channel_id TEXT REFERENCES channels(id) ON DELETE SET NULL,
                channel_title TEXT,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                published_at TEXT,
                duration_sec INTEGER,
                description TEXT,
                thumbnail_url TEXT,
                source TEXT NOT NULL DEFAULT 'rss',
                collab_for_channel_id TEXT,
                chapters_json TEXT,
                links_json TEXT,
                transcript_text TEXT,
                transcript_lang TEXT,
                comments_json TEXT,
                ai_analysis_json TEXT,
                ai_provider_used TEXT,
                ai_analyzed_at TEXT,
                status TEXT NOT NULL DEFAULT 'new',
                user_rating TEXT,
                user_note TEXT,
                rated_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                description TEXT,
                keywords TEXT,
                comparison_md TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS topic_videos (
                topic_id INTEGER REFERENCES topics(id) ON DELETE CASCADE,
                video_id TEXT REFERENCES videos(id) ON DELETE CASCADE,
                added_at TEXT NOT NULL,
                PRIMARY KEY (topic_id, video_id)
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS video_embeddings (
                video_id TEXT PRIMARY KEY REFERENCES videos(id) ON DELETE CASCADE,
                model TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vector_blob BLOB NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS daily_digests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                digest_date TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                summary_md TEXT NOT NULL,
                top_videos_json TEXT NOT NULL,
                clusters_json TEXT NOT NULL,
                notebooklm_urls TEXT NOT NULL,
                videos_analyzed INTEGER NOT NULL DEFAULT 0,
                provider_used TEXT,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
            CREATE INDEX IF NOT EXISTS idx_videos_channel ON videos(channel_id);
            CREATE INDEX IF NOT EXISTS idx_videos_published ON videos(published_at);
            CREATE INDEX IF NOT EXISTS idx_videos_rating ON videos(user_rating);
            CREATE INDEX IF NOT EXISTS idx_channels_tier ON channels(tier);
            CREATE INDEX IF NOT EXISTS idx_video_embeddings_model ON video_embeddings(model);
            """
        )
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(videos)").fetchall()}
        if "priority_tag" not in cols:
            conn.execute("ALTER TABLE videos ADD COLUMN priority_tag TEXT")
        for col_name, col_type in (
            ("video_folder", "TEXT"),
            ("series_name", "TEXT"),
            ("content_format", "TEXT"),
            ("seen_impressions", "INTEGER NOT NULL DEFAULT 0"),
            ("last_seen_in_feed_at", "TEXT"),
            ("live_status", "TEXT"),
            ("scheduled_start_at", "TEXT"),
        ):
            if col_name not in cols:
                conn.execute(f"ALTER TABLE videos ADD COLUMN {col_name} {col_type}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_priority_tag ON videos(priority_tag)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_video_folder ON videos(video_folder)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_content_format ON videos(content_format)")

        ch_cols = {row["name"] for row in conn.execute("PRAGMA table_info(channels)").fetchall()}
        for col_name, col_type in (
            ("folder", "TEXT"),
            ("filter_include_keywords", "TEXT"),
            ("filter_exclude_keywords", "TEXT"),
            ("filter_min_duration_min", "INTEGER"),
            ("filter_max_duration_min", "INTEGER"),
            ("is_mega_channel", "INTEGER NOT NULL DEFAULT 0"),
            ("filter_exclude_live", "INTEGER NOT NULL DEFAULT 0"),
            ("trial_started_at", "TEXT"),
            ("is_priority_channel", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col_name not in ch_cols:
                conn.execute(f"ALTER TABLE channels ADD COLUMN {col_name} {col_type}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_channels_folder ON channels(folder)")

        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS seen_discoveries (
                video_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                query TEXT,
                seen_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_seen_discoveries_status ON seen_discoveries(status, seen_at);
            """
        )
        conn.execute("UPDATE videos SET user_rating = '5' WHERE user_rating = 'up'")
        conn.execute("UPDATE videos SET user_rating = '3' WHERE user_rating = 'neutral'")
        conn.execute("UPDATE videos SET user_rating = '1' WHERE user_rating = 'down'")
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def _json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


def deserialize_video(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Convert a database video row into a rich dictionary with parsed JSON fields."""
    data = dict(row)
    data["chapters"] = _json_loads(data.get("chapters_json"), [])
    data["links"] = _json_loads(data.get("links_json"), [])
    data["comments"] = _json_loads(data.get("comments_json"), [])
    data["ai_analysis"] = _json_loads(data.get("ai_analysis_json"), None)
    data["has_transcript"] = bool(data.get("transcript_text"))
    data["transcript_length"] = len(data.get("transcript_text") or "")
    data["is_upcoming"] = data.get("live_status") == "upcoming"
    return data


# ---------------------------------------------------------------------------
# Settings CRUD
# ---------------------------------------------------------------------------


def get_settings(conn: sqlite3.Connection) -> dict[str, str]:
    """Return all application settings merged with defaults."""
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    result = dict(DEFAULT_SETTINGS)
    for row in rows:
        result[row["key"]] = row["value"]
    return result


def update_settings(conn: sqlite3.Connection, updates: dict[str, str]) -> dict[str, str]:
    """Upsert provided settings keys and return updated settings map."""
    for key, value in updates.items():
        if value is None:
            continue
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, str(value)),
        )
    return get_settings(conn)


# ---------------------------------------------------------------------------
# Channels CRUD & stats
# ---------------------------------------------------------------------------


def upsert_channel(
    conn: sqlite3.Connection,
    *,
    channel_id: str,
    title: str,
    handle: str | None = None,
    url: str | None = None,
    tier: str = "core",
    track_collabs: int = 0,
    collab_query: str | None = None,
    upgrade_tier_if_core: bool = False,
) -> dict[str, Any]:
    """Insert a channel or update metadata if already present."""
    if tier not in VALID_TIERS:
        tier = "core"
    now = utc_now_iso()
    existing = conn.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO channels (id, title, handle, url, tier, track_collabs, collab_query, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                channel_id,
                title.strip() or channel_id,
                handle,
                url or f"https://www.youtube.com/channel/{channel_id}",
                tier,
                int(bool(track_collabs)),
                collab_query,
                now,
            ),
        )
    else:
        new_tier = existing["tier"]
        if upgrade_tier_if_core and tier == "core" and existing["tier"] not in ("core", "muted"):
            new_tier = "core"
        conn.execute(
            """
            UPDATE channels
            SET title = COALESCE(NULLIF(?, ''), title),
                handle = COALESCE(?, handle),
                url = COALESCE(?, url),
                tier = ?
            WHERE id = ?
            """,
            (title.strip(), handle, url, new_tier, channel_id),
        )
    row = conn.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return dict(row)


def get_channel(conn: sqlite3.Connection, channel_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
    return dict(row) if row else None


def list_channels(conn: sqlite3.Connection, tier: str | None = None) -> list[dict[str, Any]]:
    if tier:
        rows = conn.execute(
            "SELECT * FROM channels WHERE tier = ? ORDER BY title COLLATE NOCASE ASC",
            (tier,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM channels ORDER BY CASE tier WHEN 'core' THEN 0 WHEN 'watchlist' THEN 1 WHEN 'adhoc' THEN 2 WHEN 'muted' THEN 3 ELSE 4 END, title COLLATE NOCASE ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def list_custom_folders(conn: sqlite3.Connection) -> list[str]:
    """Return distinct non-empty folder names currently assigned to channels."""
    rows = conn.execute(
        "SELECT DISTINCT folder FROM channels WHERE folder IS NOT NULL AND TRIM(folder) != '' ORDER BY folder COLLATE NOCASE ASC"
    ).fetchall()
    return [str(r["folder"]).strip() for r in rows]


_UNSET = object()


def update_channel(
    conn: sqlite3.Connection,
    channel_id: str,
    *,
    tier: str | None = None,
    track_collabs: bool | None = None,
    collab_query: Any = _UNSET,
    title: str | None = None,
    folder: Any = _UNSET,
    clear_folder: bool = False,
    filter_include_keywords: Any = _UNSET,
    filter_exclude_keywords: Any = _UNSET,
    filter_min_duration_min: Any = _UNSET,
    filter_max_duration_min: Any = _UNSET,
    is_mega_channel: bool | None = None,
    filter_exclude_live: bool | None = None,
    is_priority_channel: bool | None = None,
    clear_rules: bool = False,
) -> dict[str, Any] | None:
    existing = get_channel(conn, channel_id)
    if not existing:
        return None
    new_tier = tier if tier in VALID_TIERS else existing["tier"]
    new_track = (
        int(track_collabs)
        if track_collabs is not None
        else (0 if new_tier == "muted" else existing["track_collabs"])
    )
    new_query = existing["collab_query"] if collab_query is _UNSET else collab_query
    new_title = title.strip() if title and title.strip() else existing["title"]

    new_folder = existing.get("folder")
    if clear_folder:
        new_folder = None
    elif folder is not _UNSET:
        cleaned = str(folder).strip() if folder is not None else ""
        new_folder = cleaned or None

    new_mega = int(bool(is_mega_channel)) if is_mega_channel is not None else int(existing.get("is_mega_channel") or 0)

    if clear_rules:
        new_inc = None
        new_exc = None
        new_min = None
        new_max = None
        new_exc_live = 0
    else:
        if filter_include_keywords is _UNSET:
            new_inc = existing.get("filter_include_keywords")
        else:
            cleaned_inc = str(filter_include_keywords).strip() if filter_include_keywords is not None else ""
            new_inc = cleaned_inc or None

        if filter_exclude_keywords is _UNSET:
            new_exc = existing.get("filter_exclude_keywords")
        else:
            cleaned_exc = str(filter_exclude_keywords).strip() if filter_exclude_keywords is not None else ""
            new_exc = cleaned_exc or None

        if filter_min_duration_min is _UNSET:
            new_min = existing.get("filter_min_duration_min")
        else:
            new_min = int(filter_min_duration_min) if filter_min_duration_min is not None else None

        if filter_max_duration_min is _UNSET:
            new_max = existing.get("filter_max_duration_min")
        else:
            new_max = int(filter_max_duration_min) if filter_max_duration_min is not None else None

        new_exc_live = (
            int(bool(filter_exclude_live))
            if filter_exclude_live is not None
            else int(existing.get("filter_exclude_live") or 0)
        )

    new_priority_ch = (
        int(bool(is_priority_channel))
        if is_priority_channel is not None
        else int(existing.get("is_priority_channel") or 0)
    )
    if new_tier == "muted":
        new_priority_ch = 0

    new_trial_started = existing.get("trial_started_at")
    if new_tier == "watchlist":
        if existing.get("tier") != "watchlist":
            new_trial_started = utc_now_iso()
        elif not new_trial_started:
            new_trial_started = existing.get("created_at") or utc_now_iso()
    else:
        new_trial_started = None

    conn.execute(
        """
        UPDATE channels
        SET tier = ?, track_collabs = ?, collab_query = ?, title = ?, folder = ?,
            filter_include_keywords = ?, filter_exclude_keywords = ?,
            filter_min_duration_min = ?, filter_max_duration_min = ?,
            is_mega_channel = ?, filter_exclude_live = ?, trial_started_at = ?,
            is_priority_channel = ?
        WHERE id = ?
        """,
        (
            new_tier,
            new_track,
            new_query,
            new_title,
            new_folder,
            new_inc,
            new_exc,
            new_min,
            new_max,
            new_mega,
            new_exc_live,
            new_trial_started,
            new_priority_ch,
            channel_id,
        ),
    )
    if new_tier == "muted":
        conn.execute(
            "UPDATE videos SET status = 'skipped' WHERE channel_id = ? AND status IN ('new', 'to_watch')",
            (channel_id,),
        )
    return get_channel(conn, channel_id)


def delete_channel(conn: sqlite3.Connection, channel_id: str) -> bool:
    cur = conn.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
    return cur.rowcount > 0


def mark_channel_rss_synced(conn: sqlite3.Connection, channel_id: str) -> None:
    conn.execute(
        "UPDATE channels SET last_rss_sync = ? WHERE id = ?",
        (utc_now_iso(), channel_id),
    )


def get_channel_video_stats(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Aggregate video counts, ratings, and statuses per channel."""
    rows = conn.execute(
        """
        SELECT
            channel_id,
            COUNT(*) AS total_videos,
            SUM(CASE WHEN user_rating IS NOT NULL THEN 1 ELSE 0 END) AS rated_count,
            SUM(CASE WHEN user_rating IN ('4', '5', 'up') THEN 1 ELSE 0 END) AS up_count,
            SUM(CASE WHEN user_rating IN ('3', 'neutral') THEN 1 ELSE 0 END) AS neutral_count,
            SUM(CASE WHEN user_rating IN ('1', '2', 'down') THEN 1 ELSE 0 END) AS down_count,
            SUM(CASE WHEN status = 'watched' THEN 1 ELSE 0 END) AS watched_count,
            SUM(CASE WHEN status = 'summary_read' THEN 1 ELSE 0 END) AS summary_read_count,
            SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count
        FROM videos
        WHERE channel_id IS NOT NULL
        GROUP BY channel_id
        """
    ).fetchall()
    return {row["channel_id"]: dict(row) for row in rows}


# ---------------------------------------------------------------------------
# Videos CRUD
# ---------------------------------------------------------------------------


def upsert_video(
    conn: sqlite3.Connection,
    *,
    video_id: str,
    title: str,
    url: str,
    channel_id: str | None = None,
    channel_title: str | None = None,
    published_at: str | None = None,
    duration_sec: int | None = None,
    description: str | None = None,
    thumbnail_url: str | None = None,
    source: str = "rss",
    collab_for_channel_id: str | None = None,
    initial_status: str = "new",
    initial_rating: str | None = None,
    initial_priority_tag: str | None = None,
    initial_note: str | None = None,
    video_folder: str | None = None,
    series_name: str | None = None,
    content_format: str | None = None,
    live_status: str | None = None,
    scheduled_start_at: str | None = None,
) -> dict[str, Any]:
    """Insert a video or refresh missing metadata if it already exists."""
    now = utc_now_iso()
    thumb = thumbnail_url or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
    valid_status = initial_status if initial_status in VALID_STATUSES else "new"
    valid_rating = normalize_rating(initial_rating)
    valid_priority = initial_priority_tag if initial_priority_tag in VALID_PRIORITY_TAGS else None
    rated_at = now if valid_rating is not None else None
    existing = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO videos (
                id, channel_id, channel_title, title, url, published_at,
                duration_sec, description, thumbnail_url, source,
                collab_for_channel_id, status, user_rating, priority_tag, user_note, rated_at,
                video_folder, series_name, content_format, live_status, scheduled_start_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                video_id,
                channel_id,
                channel_title,
                title,
                url,
                published_at,
                duration_sec,
                description,
                thumb,
                source,
                collab_for_channel_id,
                valid_status,
                valid_rating,
                valid_priority,
                initial_note,
                rated_at,
                video_folder,
                series_name,
                content_format,
                live_status,
                scheduled_start_at,
                now,
            ),
        )
    else:
        conn.execute(
            """
            UPDATE videos
            SET channel_id = COALESCE(?, channel_id),
                channel_title = COALESCE(NULLIF(?, ''), channel_title),
                title = COALESCE(NULLIF(?, ''), title),
                published_at = COALESCE(?, published_at),
                duration_sec = COALESCE(?, duration_sec),
                description = COALESCE(NULLIF(?, ''), description),
                thumbnail_url = COALESCE(?, thumbnail_url),
                collab_for_channel_id = COALESCE(?, collab_for_channel_id),
                video_folder = COALESCE(?, video_folder),
                series_name = COALESCE(?, series_name),
                content_format = COALESCE(?, content_format),
                live_status = COALESCE(?, live_status),
                scheduled_start_at = COALESCE(?, scheduled_start_at)
            WHERE id = ?
            """,
            (
                channel_id,
                channel_title or "",
                title or "",
                published_at,
                duration_sec,
                description or "",
                thumb,
                collab_for_channel_id,
                video_folder,
                series_name,
                content_format,
                live_status,
                scheduled_start_at,
                video_id,
            ),
        )
    return get_video(conn, video_id)


def update_video_classification(
    conn: sqlite3.Connection,
    video_id: str,
    *,
    series_name: str | None = None,
    content_format: str | None = None,
    video_folder: Any = _UNSET,
) -> None:
    """Persist detected series_name, content_format, and optional mega-channel video_folder."""
    if video_folder is _UNSET:
        conn.execute(
            """
            UPDATE videos
            SET series_name = COALESCE(?, series_name),
                content_format = COALESCE(?, content_format)
            WHERE id = ?
            """,
            (series_name, content_format, video_id),
        )
    else:
        conn.execute(
            """
            UPDATE videos
            SET series_name = ?,
                content_format = ?,
                video_folder = ?
            WHERE id = ?
            """,
            (series_name, content_format, video_folder, video_id),
        )


def mark_video_watched_if_unseen(conn: sqlite3.Connection, video_id: str) -> bool:
    """Mark an existing video as watched only if it is currently unseen (new or to_watch)."""
    cur = conn.execute(
        "UPDATE videos SET status = 'watched' WHERE id = ? AND status IN ('new', 'to_watch')",
        (video_id,),
    )
    return cur.rowcount > 0  # type: ignore[return-value]


def get_video(conn: sqlite3.Connection, video_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT v.*, c.tier AS channel_tier, c.folder AS channel_folder,
               COALESCE(NULLIF(v.video_folder, ''), c.folder) AS effective_folder,
               COALESCE(c.is_mega_channel, 0) AS channel_is_mega,
               COALESCE(c.is_priority_channel, 0) AS channel_is_priority,
               cf.title AS collab_for_channel_title
        FROM videos v
        LEFT JOIN channels c ON v.channel_id = c.id
        LEFT JOIN channels cf ON v.collab_for_channel_id = cf.id
        WHERE v.id = ?
        """,
        (video_id,),
    ).fetchone()
    if not row:
        return None
    video = deserialize_video(row)
    topic_rows = conn.execute(
        """
        SELECT t.id, t.name
        FROM topics t
        JOIN topic_videos tv ON tv.topic_id = t.id
        WHERE tv.video_id = ?
        ORDER BY t.name COLLATE NOCASE ASC
        """,
        (video_id,),
    ).fetchall()
    video["topics"] = [dict(tr) for tr in topic_rows]
    return video


def list_videos(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    verdict: str | None = None,
    tier: str | None = None,
    folder: str | None = None,
    channel_id: str | None = None,
    topic_id: int | None = None,
    tag: str | None = None,
    source: str | None = None,
    priority_tag: str | None = None,
    rating_filter: str | None = None,
    duration_filter: str | None = None,
    content_format: str | None = None,
    series: str | None = None,
    q: str | None = None,
    sort: str = "newest",
    limit: int = 200,
    include_muted: bool = False,
    hide_shorts: bool = True,
) -> list[dict[str, Any]]:
    """Query videos with optional filters, returning deserialized records."""
    where_clauses: list[str] = []
    params: list[Any] = []

    if status and status != "all":
        if status == "active":
            where_clauses.append("v.status IN ('new', 'to_watch')")
        elif status == "not_skipped":
            where_clauses.append("v.status != 'skipped'")
        elif status == "watched_unrated":
            where_clauses.append("v.status = 'watched' AND v.user_rating IS NULL")
        else:
            where_clauses.append("v.status = ?")
            params.append(status)

    if tier and tier != "all":
        if tier == "explore":
            where_clauses.append("COALESCE(c.tier, 'adhoc') IN ('adhoc', 'watchlist')")
        elif tier == "priority":
            where_clauses.append("COALESCE(c.is_priority_channel, 0) = 1 AND COALESCE(c.tier, 'adhoc') != 'muted'")
        else:
            where_clauses.append("COALESCE(c.tier, 'adhoc') = ?")
            params.append(tier)
    elif not include_muted and not channel_id and topic_id is None:
        where_clauses.append("COALESCE(c.tier, 'adhoc') != 'muted'")

    if folder and folder != "all":
        if folder == "none":
            where_clauses.append(
                "(COALESCE(NULLIF(v.video_folder, ''), c.folder) IS NULL OR COALESCE(NULLIF(v.video_folder, ''), c.folder) = '')"
            )
        else:
            where_clauses.append("COALESCE(NULLIF(v.video_folder, ''), c.folder) = ?")
            params.append(folder)

    if content_format and content_format != "all":
        if content_format == "not_live":
            where_clauses.append("COALESCE(v.content_format, 'vod') != 'live'")
        elif content_format in ("live", "podcast", "vod", "short_vod"):
            where_clauses.append("COALESCE(v.content_format, 'vod') = ?")
            params.append(content_format)

    if series and series.strip():
        where_clauses.append("LOWER(COALESCE(v.series_name, '')) LIKE ?")
        params.append(f"%{series.strip().lower()}%")

    if channel_id:
        where_clauses.append("v.channel_id = ?")
        params.append(channel_id)

    if source and source != "all":
        if source == "collab":
            where_clauses.append("(v.source = 'collab' OR v.collab_for_channel_id IS NOT NULL)")
        else:
            where_clauses.append("v.source = ?")
            params.append(source)

    if topic_id is not None:
        where_clauses.append(
            "EXISTS (SELECT 1 FROM topic_videos tv WHERE tv.video_id = v.id AND tv.topic_id = ?)"
        )
        params.append(topic_id)

    if priority_tag and priority_tag != "all":
        if priority_tag == "none":
            where_clauses.append("v.priority_tag IS NULL")
        elif priority_tag in VALID_PRIORITY_TAGS:
            where_clauses.append("v.priority_tag = ?")
            params.append(priority_tag)

    if rating_filter and rating_filter != "all":
        if rating_filter == "high":
            where_clauses.append("v.user_rating IN ('4', '5')")
        elif rating_filter == "low":
            where_clauses.append("v.user_rating IN ('1', '2')")
        elif rating_filter == "unrated":
            where_clauses.append("v.user_rating IS NULL")
        elif rating_filter in VALID_RATINGS:
            where_clauses.append("v.user_rating = ?")
            params.append(rating_filter)

    if duration_filter and duration_filter != "all":
        if duration_filter == "le5":
            where_clauses.append("v.duration_sec IS NOT NULL AND v.duration_sec <= 300")
        elif duration_filter == "le15":
            where_clauses.append("v.duration_sec IS NOT NULL AND v.duration_sec <= 900")
        elif duration_filter == "le30":
            where_clauses.append("v.duration_sec IS NOT NULL AND v.duration_sec <= 1800")
        elif duration_filter == "le60":
            where_clauses.append("v.duration_sec IS NOT NULL AND v.duration_sec <= 3600")
        elif duration_filter == "gt60":
            where_clauses.append("v.duration_sec IS NOT NULL AND v.duration_sec > 3600")

    if hide_shorts and topic_id is None:
        where_clauses.append(
            "NOT (lower(v.url) LIKE '%/shorts/%' OR lower(v.title) LIKE '%#shorts%' "
            "OR lower(v.title) LIKE '%#short %' OR (v.duration_sec IS NOT NULL AND v.duration_sec > 0 AND v.duration_sec <= 90))"
        )

    if q:
        like_q = f"%{q.strip()}%"
        where_clauses.append(
            "(v.title LIKE ? OR COALESCE(v.channel_title, '') LIKE ? OR COALESCE(v.description, '') LIKE ? OR COALESCE(v.ai_analysis_json, '') LIKE ? OR COALESCE(v.transcript_text, '') LIKE ?)"
        )
        params.extend([like_q, like_q, like_q, like_q, like_q])

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    order_sql = "ORDER BY COALESCE(v.published_at, v.created_at) DESC"
    if sort == "oldest":
        order_sql = "ORDER BY COALESCE(v.published_at, v.created_at) ASC"
    elif sort == "priority_desc":
        order_sql = "ORDER BY COALESCE(c.is_priority_channel, 0) DESC, COALESCE(v.published_at, v.created_at) DESC"

    sql = f"""
        SELECT v.*, COALESCE(c.tier, 'adhoc') AS channel_tier, c.folder AS channel_folder,
               COALESCE(NULLIF(v.video_folder, ''), c.folder) AS effective_folder,
               COALESCE(c.is_mega_channel, 0) AS channel_is_mega,
               COALESCE(c.is_priority_channel, 0) AS channel_is_priority,
               cf.title AS collab_for_channel_title
        FROM videos v
        LEFT JOIN channels c ON v.channel_id = c.id
        LEFT JOIN channels cf ON v.collab_for_channel_id = cf.id
        {where_sql}
        {order_sql}
        LIMIT ?
    """
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()

    # Fetch topic memberships in one query
    topic_map: dict[str, list[dict[str, Any]]] = {}
    tv_rows = conn.execute(
        """
        SELECT tv.video_id, t.id, t.name
        FROM topic_videos tv
        JOIN topics t ON t.id = tv.topic_id
        """
    ).fetchall()
    for tr in tv_rows:
        topic_map.setdefault(tr["video_id"], []).append({"id": tr["id"], "name": tr["name"]})

    results: list[dict[str, Any]] = []
    for row in rows:
        item = deserialize_video(row)
        item["topics"] = topic_map.get(item["id"], [])
        analysis = item.get("ai_analysis") or {}
        if verdict and verdict != "all":
            if verdict == "unanalyzed":
                if analysis:
                    continue
            elif analysis.get("verdict") != verdict:
                continue
        if tag:
            tags = [str(t).lower() for t in (analysis.get("topics_tags") or [])]
            if tag.lower() not in tags:
                continue
        results.append(item)

    if sort == "fit_desc":
        results.sort(
            key=lambda x: (
                (x.get("ai_analysis") or {}).get("fit_score") or 0,
                x.get("published_at") or x.get("created_at") or "",
            ),
            reverse=True,
        )
    elif sort == "density_desc":
        results.sort(
            key=lambda x: (
                (x.get("ai_analysis") or {}).get("value_density") or 0,
                x.get("published_at") or x.get("created_at") or "",
            ),
            reverse=True,
        )

    return results


def save_video_enrichment(
    conn: sqlite3.Connection,
    video_id: str,
    *,
    title: str | None = None,
    channel_id: str | None = None,
    channel_title: str | None = None,
    published_at: str | None = None,
    duration_sec: int | None = None,
    description: str | None = None,
    thumbnail_url: str | None = None,
    chapters: list[dict[str, Any]] | None = None,
    links: list[dict[str, Any]] | None = None,
    transcript_text: str | None = None,
    transcript_lang: str | None = None,
    comments: list[dict[str, Any]] | None = None,
    live_status: Any = _UNSET,
    scheduled_start_at: Any = _UNSET,
) -> dict[str, Any] | None:
    """Persist fetched metadata, transcript, chapters, links, and filtered comments."""
    existing = conn.execute("SELECT id, live_status, scheduled_start_at FROM videos WHERE id = ?", (video_id,)).fetchone()
    if not existing:
        return None
    new_live_status = existing["live_status"] if live_status is _UNSET else live_status
    new_scheduled_at = existing["scheduled_start_at"] if scheduled_start_at is _UNSET else scheduled_start_at
    conn.execute(
        """
        UPDATE videos
        SET title = COALESCE(NULLIF(?, ''), title),
            channel_id = COALESCE(?, channel_id),
            channel_title = COALESCE(NULLIF(?, ''), channel_title),
            published_at = COALESCE(?, published_at),
            duration_sec = COALESCE(?, duration_sec),
            description = COALESCE(?, description),
            thumbnail_url = COALESCE(?, thumbnail_url),
            chapters_json = COALESCE(?, chapters_json),
            links_json = COALESCE(?, links_json),
            transcript_text = COALESCE(?, transcript_text),
            transcript_lang = COALESCE(?, transcript_lang),
            comments_json = COALESCE(?, comments_json),
            live_status = ?,
            scheduled_start_at = ?
        WHERE id = ?
        """,
        (
            title or "",
            channel_id,
            channel_title or "",
            published_at,
            duration_sec,
            description,
            thumbnail_url,
            json.dumps(chapters, ensure_ascii=False) if chapters is not None else None,
            json.dumps(links, ensure_ascii=False) if links is not None else None,
            transcript_text,
            transcript_lang,
            json.dumps(comments, ensure_ascii=False) if comments is not None else None,
            new_live_status,
            new_scheduled_at,
            video_id,
        ),
    )
    return get_video(conn, video_id)


def update_video_live_metadata(
    conn: sqlite3.Connection,
    video_id: str,
    *,
    live_status: str | None,
    scheduled_start_at: str | None = None,
    duration_sec: int | None = None,
    content_format: str | None = None,
    published_at: str | None = None,
) -> None:
    """Update live/upcoming status, scheduled start time, and fallback duration/format/published_at."""
    conn.execute(
        """
        UPDATE videos
        SET live_status = ?,
            scheduled_start_at = ?,
            duration_sec = COALESCE(?, duration_sec),
            content_format = COALESCE(?, content_format),
            published_at = COALESCE(NULLIF(published_at, ''), NULLIF(?, ''))
        WHERE id = ?
        """,
        (live_status, scheduled_start_at, duration_sec, content_format, published_at or "", video_id),
    )


def save_video_analysis(
    conn: sqlite3.Connection,
    video_id: str,
    analysis: dict[str, Any],
    provider_used: str,
) -> dict[str, Any] | None:
    """Persist AI analysis JSON for a video."""
    cur = conn.execute(
        """
        UPDATE videos
        SET ai_analysis_json = ?, ai_provider_used = ?, ai_analyzed_at = ?
        WHERE id = ?
        """,
        (json.dumps(analysis, ensure_ascii=False), provider_used, utc_now_iso(), video_id),
    )
    if cur.rowcount == 0:
        return None
    return get_video(conn, video_id)


def update_video_feedback(
    conn: sqlite3.Connection,
    video_id: str,
    *,
    status: str | None = None,
    user_rating: str | None = None,
    clear_rating: bool = False,
    priority_tag: str | None = None,
    clear_priority_tag: bool = False,
    user_note: str | None = None,
) -> dict[str, Any] | None:
    """Update user status, 1-5 rating, priority tag, and note on a video."""
    existing = conn.execute("SELECT * FROM videos WHERE id = ?", (video_id,)).fetchone()
    if not existing:
        return None

    new_status = existing["status"]
    if status is not None and status in VALID_STATUSES:
        new_status = status

    new_rating = existing["user_rating"]
    new_rated_at = existing["rated_at"]
    normalized_rating = normalize_rating(user_rating)
    if clear_rating:
        new_rating = None
        new_rated_at = None
    elif normalized_rating is not None:
        new_rating = normalized_rating
        new_rated_at = utc_now_iso()

    new_priority = existing["priority_tag"] if "priority_tag" in existing.keys() else None
    if clear_priority_tag:
        new_priority = None
    elif priority_tag is not None and priority_tag in VALID_PRIORITY_TAGS:
        new_priority = priority_tag

    new_note = existing["user_note"] if user_note is None else user_note

    conn.execute(
        """
        UPDATE videos
        SET status = ?, user_rating = ?, priority_tag = ?, user_note = ?, rated_at = ?
        WHERE id = ?
        """,
        (new_status, new_rating, new_priority, new_note, new_rated_at, video_id),
    )
    return get_video(conn, video_id)


def prune_old_unrated_videos(conn: sqlite3.Connection, max_age_days: int = 30) -> int:
    """Delete unrated new/skipped videos older than max_age_days, preserving rated & topic videos."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, max_age_days))).replace(microsecond=0).isoformat()
    cur = conn.execute(
        """
        DELETE FROM videos
        WHERE COALESCE(published_at, created_at) < ?
          AND user_rating IS NULL
          AND status IN ('new', 'skipped')
          AND id NOT IN (SELECT video_id FROM topic_videos)
        """,
        (cutoff,),
    )
    return int(cur.rowcount)


def get_ratings_since(conn: sqlite3.Connection, since_iso: str | None) -> int:
    """Count rated videos created/updated strictly after since_iso (or all if empty)."""
    if not since_iso:
        row = conn.execute("SELECT COUNT(*) FROM videos WHERE user_rating IS NOT NULL").fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) FROM videos WHERE user_rating IS NOT NULL AND rated_at > ?",
            (since_iso,),
        ).fetchone()
    return int(row[0]) if row else 0


def list_rated_videos(conn: sqlite3.Connection, limit: int = 150) -> list[dict[str, Any]]:
    """Return videos rated or explicitly marked by user for taste matching."""
    rows = conn.execute(
        """
        SELECT v.*, COALESCE(c.tier, 'adhoc') AS channel_tier
        FROM videos v
        LEFT JOIN channels c ON v.channel_id = c.id
        WHERE v.user_rating IS NOT NULL OR v.status IN ('watched', 'skipped')
        ORDER BY COALESCE(v.rated_at, v.created_at) DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [deserialize_video(r) for r in rows]


# ---------------------------------------------------------------------------
# Topics CRUD
# ---------------------------------------------------------------------------


def list_topics(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT t.*, COUNT(tv.video_id) AS video_count
        FROM topics t
        LEFT JOIN topic_videos tv ON tv.topic_id = t.id
        GROUP BY t.id
        ORDER BY t.created_at DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_topic(conn: sqlite3.Connection, topic_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
    if not row:
        return None
    topic = dict(row)
    v_rows = conn.execute(
        """
        SELECT v.*, COALESCE(c.tier, 'adhoc') AS channel_tier, c.folder AS channel_folder,
               COALESCE(NULLIF(v.video_folder, ''), c.folder) AS effective_folder,
               COALESCE(c.is_mega_channel, 0) AS channel_is_mega,
               COALESCE(c.is_priority_channel, 0) AS channel_is_priority,
               cf.title AS collab_for_channel_title
        FROM videos v
        JOIN topic_videos tv ON tv.video_id = v.id
        LEFT JOIN channels c ON v.channel_id = c.id
        LEFT JOIN channels cf ON v.collab_for_channel_id = cf.id
        WHERE tv.topic_id = ?
        ORDER BY tv.added_at DESC
        """,
        (topic_id,),
    ).fetchall()
    topic["videos"] = [deserialize_video(vr) for vr in v_rows]
    topic["video_count"] = len(topic["videos"])
    return topic


def create_topic(
    conn: sqlite3.Connection,
    *,
    name: str,
    description: str | None = None,
    keywords: str | None = None,
) -> dict[str, Any]:
    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO topics (name, description, keywords, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (name.strip(), description or "", keywords or "", now),
    )
    return get_topic(conn, int(cur.lastrowid))  # type: ignore[return-value]


def update_topic(
    conn: sqlite3.Connection,
    topic_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
    keywords: str | None = None,
    comparison_md: str | None = None,
) -> dict[str, Any] | None:
    existing = conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
    if not existing:
        return None
    conn.execute(
        """
        UPDATE topics
        SET name = ?, description = ?, keywords = ?, comparison_md = ?
        WHERE id = ?
        """,
        (
            name.strip() if name and name.strip() else existing["name"],
            description if description is not None else existing["description"],
            keywords if keywords is not None else existing["keywords"],
            comparison_md if comparison_md is not None else existing["comparison_md"],
            topic_id,
        ),
    )
    return get_topic(conn, topic_id)


def delete_topic(conn: sqlite3.Connection, topic_id: int) -> bool:
    cur = conn.execute("DELETE FROM topics WHERE id = ?", (topic_id,))
    return cur.rowcount > 0


def attach_video_to_topic(conn: sqlite3.Connection, topic_id: int, video_id: str) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO topic_videos (topic_id, video_id, added_at)
        VALUES (?, ?, ?)
        """,
        (topic_id, video_id, utc_now_iso()),
    )


def detach_video_from_topic(conn: sqlite3.Connection, topic_id: int, video_id: str) -> bool:
    cur = conn.execute(
        "DELETE FROM topic_videos WHERE topic_id = ? AND video_id = ?",
        (topic_id, video_id),
    )
    return cur.rowcount > 0


def get_db_stats(conn: sqlite3.Connection) -> dict[str, int]:
    """Return high-level counts for health check and UI badges."""
    c_count = conn.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
    core_count = conn.execute("SELECT COUNT(*) FROM channels WHERE tier = 'core'").fetchone()[0]
    v_count = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    new_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM videos v
        LEFT JOIN channels c ON v.channel_id = c.id
        WHERE v.status IN ('new', 'to_watch')
          AND COALESCE(c.tier, 'adhoc') != 'muted'
        """
    ).fetchone()[0]
    t_count = conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0]
    return {
        "channels_total": int(c_count),
        "channels_core": int(core_count),
        "videos_total": int(v_count),
        "videos_inbox": int(new_count),
        "topics_total": int(t_count),
    }


# ---------------------------------------------------------------------------
# Video Embeddings (BLOB float32 vectors)
# ---------------------------------------------------------------------------


def _pack_vector(vector: list[float]) -> bytes:
    arr = array.array("f", (float(x) for x in vector))
    return arr.tobytes()


def _unpack_vector(blob: bytes) -> list[float]:
    arr = array.array("f")
    arr.frombytes(blob)
    return list(arr)


def upsert_video_embedding(
    conn: sqlite3.Connection,
    video_id: str,
    model: str,
    source_hash: str,
    vector: list[float],
) -> None:
    """Store or update dense float32 embedding vector for a video."""
    blob = _pack_vector(vector)
    conn.execute(
        """
        INSERT INTO video_embeddings (video_id, model, source_hash, dim, vector_blob, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(video_id) DO UPDATE SET
            model = excluded.model,
            source_hash = excluded.source_hash,
            dim = excluded.dim,
            vector_blob = excluded.vector_blob,
            updated_at = excluded.updated_at
        """,
        (video_id, model, source_hash, len(vector), blob, utc_now_iso()),
    )


def get_video_embeddings(
    conn: sqlite3.Connection,
    model: str,
    video_ids: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Load stored embeddings for a given embedding model."""
    if video_ids is not None:
        if not video_ids:
            return {}
        placeholders = ",".join("?" for _ in video_ids)
        rows = conn.execute(
            f"""
            SELECT video_id, model, source_hash, dim, vector_blob
            FROM video_embeddings
            WHERE model = ? AND video_id IN ({placeholders})
            """,
            [model, *video_ids],
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT video_id, model, source_hash, dim, vector_blob
            FROM video_embeddings
            WHERE model = ?
            """,
            (model,),
        ).fetchall()

    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        result[row["video_id"]] = {
            "model": row["model"],
            "source_hash": row["source_hash"],
            "dim": int(row["dim"]),
            "vector": _unpack_vector(row["vector_blob"]),
        }
    return result


def get_embedding_stats(conn: sqlite3.Connection, model: str) -> dict[str, Any]:
    """Return count of indexed videos for a given embedding model."""
    total_videos = int(conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0])
    indexed_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM video_embeddings WHERE model = ?",
            (model,),
        ).fetchone()[0]
    )
    return {
        "model": model,
        "indexed_count": indexed_count,
        "total_videos": total_videos,
    }


# ---------------------------------------------------------------------------
# Daily Digests CRUD
# ---------------------------------------------------------------------------


def deserialize_digest(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """Convert a daily_digests row into a dictionary with parsed JSON fields."""
    data = dict(row)
    data["top_videos"] = _json_loads(data.get("top_videos_json"), [])
    data["clusters"] = _json_loads(data.get("clusters_json"), [])
    urls_raw = str(data.get("notebooklm_urls") or "")
    data["notebooklm_urls_list"] = [u.strip() for u in urls_raw.splitlines() if u.strip()]
    return data


def upsert_daily_digest(
    conn: sqlite3.Connection,
    *,
    digest_date: str,
    title: str,
    summary_md: str,
    top_videos: list[dict[str, Any]],
    clusters: list[dict[str, Any]],
    notebooklm_urls: list[str],
    videos_analyzed: int,
    provider_used: str,
) -> dict[str, Any]:
    """Insert or update a daily digest record by calendar date (YYYY-MM-DD)."""
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO daily_digests (
            digest_date, title, summary_md, top_videos_json, clusters_json,
            notebooklm_urls, videos_analyzed, provider_used, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(digest_date) DO UPDATE SET
            title = excluded.title,
            summary_md = excluded.summary_md,
            top_videos_json = excluded.top_videos_json,
            clusters_json = excluded.clusters_json,
            notebooklm_urls = excluded.notebooklm_urls,
            videos_analyzed = excluded.videos_analyzed,
            provider_used = excluded.provider_used,
            created_at = excluded.created_at
        """,
        (
            digest_date,
            title,
            summary_md,
            json.dumps(top_videos, ensure_ascii=False),
            json.dumps(clusters, ensure_ascii=False),
            "\n".join(notebooklm_urls),
            int(videos_analyzed),
            provider_used,
            now,
        ),
    )
    row = conn.execute("SELECT * FROM daily_digests WHERE digest_date = ?", (digest_date,)).fetchone()
    return deserialize_digest(row)  # type: ignore[arg-type]


def list_daily_digests(conn: sqlite3.Connection, limit: int = 30) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM daily_digests ORDER BY digest_date DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [deserialize_digest(r) for r in rows]


def list_videos_for_analytics(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Lightweight query over all videos for accurate 7d/30d channel analytics."""
    rows = conn.execute(
        """
        SELECT id, channel_id, channel_title, title, published_at, created_at,
               duration_sec, status, user_rating, series_name, content_format,
               video_folder, ai_analysis_json,
               COALESCE(seen_impressions, 0) AS seen_impressions, last_seen_in_feed_at
        FROM videos
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        raw_an = item.pop("ai_analysis_json", None)
        item["ai_analysis"] = _json_loads(raw_an, None) if raw_an else None
        out.append(item)
    return out


def record_video_impressions(conn: sqlite3.Connection, video_ids: list[str]) -> int:
    """Count feed impressions (scrolled past) only for still-unseen 'new' videos."""
    now = utc_now_iso()
    updated = 0
    for vid in {v for v in video_ids if v}:
        cur = conn.execute(
            """
            UPDATE videos
            SET seen_impressions = COALESCE(seen_impressions, 0) + 1,
                last_seen_in_feed_at = ?
            WHERE id = ? AND status = 'new'
            """,
            (now, vid),
        )
        updated += int(cur.rowcount or 0)
    return updated


def list_top_series(conn: sqlite3.Connection, *, tier: str | None = "core", limit: int = 18) -> list[dict[str, Any]]:
    """Top recurring series names (hashtags) across non-skipped videos."""
    params: list[Any] = []
    tier_sql = ""
    if tier and tier != "all":
        if tier == "explore":
            tier_sql = "AND COALESCE(c.tier, 'adhoc') IN ('adhoc', 'watchlist')"
        elif tier == "priority":
            tier_sql = "AND COALESCE(c.is_priority_channel, 0) = 1"
        else:
            tier_sql = "AND COALESCE(c.tier, 'adhoc') = ?"
            params.append(tier)
    params.append(limit)
    rows = conn.execute(
        f"""
        SELECT v.series_name AS series, COUNT(*) AS cnt, MAX(v.channel_title) AS channel_title
        FROM videos v
        LEFT JOIN channels c ON v.channel_id = c.id
        WHERE v.status != 'skipped'
          AND v.series_name IS NOT NULL AND TRIM(v.series_name) != ''
          {tier_sql}
        GROUP BY v.series_name
        HAVING COUNT(*) >= 2
        ORDER BY cnt DESC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [{"series": r["series"], "count": int(r["cnt"]), "channel_title": r["channel_title"]} for r in rows]


# ---------------------------------------------------------------------------
# Seen Discoveries CRUD (Anti-repeat memory)
# ---------------------------------------------------------------------------


def record_seen_discoveries(
    conn: sqlite3.Connection,
    video_ids: list[str],
    *,
    status: str = "shown",
    query: str = "",
) -> None:
    """Record discovery candidates as shown so subsequent searches rotate fresh picks."""
    if not video_ids:
        return
    now = utc_now_iso()
    clean_status = status if status in ("shown", "dismissed") else "shown"
    for vid in video_ids:
        if not vid:
            continue
        conn.execute(
            """
            INSERT INTO seen_discoveries (video_id, status, query, seen_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(video_id) DO UPDATE SET
                status = CASE
                    WHEN seen_discoveries.status = 'dismissed' THEN 'dismissed'
                    ELSE excluded.status
                END,
                query = COALESCE(NULLIF(excluded.query, ''), seen_discoveries.query),
                seen_at = excluded.seen_at
            """,
            (vid, clean_status, query, now),
        )


def dismiss_discovery(conn: sqlite3.Connection, video_id: str) -> None:
    """Permanently hide a discovery video candidate from future recommendations."""
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO seen_discoveries (video_id, status, query, seen_at)
        VALUES (?, 'dismissed', '', ?)
        ON CONFLICT(video_id) DO UPDATE SET
            status = 'dismissed',
            seen_at = excluded.seen_at
        """,
        (video_id, now),
    )


def get_excluded_discovery_ids(conn: sqlite3.Connection, shown_days: int = 7) -> set[str]:
    """Return video IDs dismissed or recently shown in discovery results."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, shown_days))).replace(microsecond=0).isoformat()
    rows = conn.execute(
        """
        SELECT video_id
        FROM seen_discoveries
        WHERE status = 'dismissed'
           OR (status = 'shown' AND seen_at >= ?)
        """,
        (cutoff,),
    ).fetchall()
    return {str(r["video_id"]) for r in rows}


def get_daily_digest(conn: sqlite3.Connection, digest_date: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM daily_digests WHERE digest_date = ?", (digest_date,)).fetchone()
    return deserialize_digest(row) if row else None


# ---------------------------------------------------------------------------
# Daily SQLite Backups & Rotation
# ---------------------------------------------------------------------------


def get_backup_dir(db_path: Path | str | None = None) -> Path:
    """Resolve backup directory (env YT_DIGEST_BACKUP_DIR overrides <db_dir>/backups)."""
    env_dir = (os.environ.get("YT_DIGEST_BACKUP_DIR") or "").strip()
    if env_dir:
        return Path(env_dir)
    base_db = Path(db_path) if db_path else get_db_path()
    return base_db.parent / "backups"


def list_backups(
    db_path: Path | str | None = None,
    backup_dir: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Return existing yt_digest_*.db backup snapshots ordered newest-first."""
    bdir = Path(backup_dir) if backup_dir else get_backup_dir(db_path)
    if not bdir.exists():
        return []
    files = sorted(
        (p for p in bdir.glob("yt_digest_*.db") if p.is_file()),
        key=lambda p: p.name,
        reverse=True,
    )
    return [
        {
            "name": p.name,
            "path": str(p),
            "size_bytes": p.stat().st_size,
            "modified_at": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).replace(microsecond=0).isoformat(),
        }
        for p in files
    ]


def _rotate_backups(bdir: Path, keep_count: int) -> list[str]:
    files = sorted(
        (p for p in bdir.glob("yt_digest_*.db") if p.is_file()),
        key=lambda p: p.name,
        reverse=True,
    )
    deleted: list[str] = []
    for old_file in files[keep_count:]:
        try:
            old_file.unlink()
            deleted.append(old_file.name)
        except OSError:
            pass
    return deleted


def create_daily_backup(
    db_path: Path | str | None = None,
    backup_dir: Path | str | None = None,
    *,
    keep_days: int | None = None,
    force: bool = False,
    date_str: str | None = None,
) -> dict[str, Any]:
    """Create a consistent daily SQLite backup using SQLite online backup API and rotate old snapshots."""
    src_path = Path(db_path) if db_path else get_db_path()
    if not src_path.exists():
        raise FileNotFoundError(f"Brak pliku bazy danych: {src_path}")

    bdir = Path(backup_dir) if backup_dir else get_backup_dir(src_path)
    bdir.mkdir(parents=True, exist_ok=True)

    if keep_days is not None:
        keep = max(1, min(60, int(keep_days)))
    else:
        try:
            keep = max(1, min(60, int((os.environ.get("YT_DIGEST_BACKUP_KEEP") or "7").strip())))
        except ValueError:
            keep = 7

    today = (date_str or datetime.now().strftime("%Y-%m-%d")).strip()
    target = bdir / f"yt_digest_{today}.db"

    if target.exists() and not force:
        deleted_old = _rotate_backups(bdir, keep)
        kept_files = list_backups(src_path, bdir)
        return {
            "created": False,
            "skipped_reason": "already_exists_today",
            "path": str(target),
            "size_bytes": target.stat().st_size,
            "deleted_old": deleted_old,
            "kept_count": len(kept_files),
            "backup_dir": str(bdir),
        }

    tmp_path = target.with_suffix(".db.tmp")
    if tmp_path.exists():
        try:
            tmp_path.unlink()
        except OSError:
            pass

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    try:
        src_conn = sqlite3.connect(str(src_path), timeout=30.0)
        dst_conn = sqlite3.connect(str(tmp_path), timeout=30.0)
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        if dst_conn is not None:
            dst_conn.close()
        if src_conn is not None:
            src_conn.close()

    os.replace(tmp_path, target)
    deleted_old = _rotate_backups(bdir, keep)
    kept_files = list_backups(src_path, bdir)
    return {
        "created": True,
        "skipped_reason": None,
        "path": str(target),
        "size_bytes": target.stat().st_size,
        "deleted_old": deleted_old,
        "kept_count": len(kept_files),
        "backup_dir": str(bdir),
    }
