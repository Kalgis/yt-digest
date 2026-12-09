"""FastAPI application and REST API endpoints for YT Digest."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import random
import re
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx

from app import db, llm_service, recommender, youtube_service
from app.schemas import (
    ChannelBulkImportRequest,
    ChannelCreateRequest,
    ChannelDiscoverRequest,
    ChannelUpdateRequest,
    CollabScanRequest,
    DigestGenerateRequest,
    DiscoveryDismissRequest,
    ExtSyncHistoryRequest,
    ExtWatchEventRequest,
    ImportAnalysisRequest,
    OutsideDiscoverRequest,
    PruneOldVideosRequest,
    SettingsUpdateRequest,
    TopicAttachVideosRequest,
    TopicCreateRequest,
    TopicDiscoverRequest,
    TopicUpdateRequest,
    VideoAddUrlsRequest,
    VideoFeedbackRequest,
    VideoImpressionsRequest,
)

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

RSS_SYNC_LOCK = asyncio.Lock()
SYNC_STATE: dict[str, Any] = {
    "running": False,
    "last_started_at": None,
    "last_finished_at": None,
    "last_result": None,
    "last_error": None,
}

COLLAB_SCAN_LOCK = asyncio.Lock()
COLLAB_STATE: dict[str, Any] = {
    "running": False,
    "last_started_at": None,
    "last_finished_at": None,
    "last_result": None,
    "last_error": None,
}

DIGEST_LOCK = asyncio.Lock()
DIGEST_STATE: dict[str, Any] = {
    "running": False,
    "progress": "",
    "last_started_at": None,
    "last_finished_at": None,
    "last_digest_date": None,
    "last_error": None,
}


def _is_collab_scan_due(last_scan_iso: str | None, min_hours: int = 24) -> bool:
    if not last_scan_iso:
        return True
    try:
        dt = datetime.fromisoformat(last_scan_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) >= timedelta(hours=min_hours)
    except ValueError:
        return True


async def _run_collab_scan(
    channel_id: str | None = None,
    max_results_per_channel: int = 10,
    time_filter: str = "month",
) -> dict[str, Any]:
    async with COLLAB_SCAN_LOCK:
        COLLAB_STATE["running"] = True
        COLLAB_STATE["last_started_at"] = db.utc_now_iso()
        COLLAB_STATE["last_error"] = None
        try:
            with db.get_connection() as conn:
                if channel_id:
                    ch = db.get_channel(conn, channel_id)
                    targets = [ch] if ch else []
                else:
                    all_ch = db.list_channels(conn)
                    targets = [c for c in all_ch if c.get("track_collabs") and c.get("tier") != "muted"]
                existing_video_ids = {r["id"] for r in conn.execute("SELECT id FROM videos").fetchall()}

            if not targets:
                return {"channels_scanned": 0, "found_total": 0, "added_new": 0, "findings": []}

            findings: list[dict[str, Any]] = []
            added_count = 0

            for ch in targets:
                raw_hits = await asyncio.to_thread(
                    youtube_service.find_channel_collabs,
                    ch["id"],
                    ch["title"],
                    ch.get("collab_query"),
                    max_results_per_channel,
                    time_filter,
                )
                for hit in raw_hits:
                    vid = hit["video_id"]
                    is_new = vid not in existing_video_ids
                    with db.get_connection() as conn:
                        _ensure_channel_for_video(
                            conn,
                            channel_id=hit.get("channel_id"),
                            channel_title=hit.get("channel_title"),
                            default_tier="adhoc",
                        )
                        saved = db.upsert_video(
                            conn,
                            video_id=vid,
                            title=hit["title"],
                            url=hit["url"],
                            channel_id=hit.get("channel_id"),
                            channel_title=hit.get("channel_title"),
                            duration_sec=hit.get("duration_sec"),
                            thumbnail_url=hit.get("thumbnail_url"),
                            source="collab",
                            collab_for_channel_id=ch["id"],
                        )
                    if is_new:
                        existing_video_ids.add(vid)
                        added_count += 1
                    findings.append(
                        {
                            "for_channel": ch["title"],
                            "for_channel_id": ch["id"],
                            "collab_kind": hit.get("collab_kind", "guest"),
                            "video": saved,
                            "is_new": is_new,
                        }
                    )

            if channel_id is None:
                with db.get_connection() as conn:
                    db.update_settings(conn, {"last_collab_scan_at": db.utc_now_iso()})

            await _probe_recent_upcoming_videos(days=14, limit=25)

            result = {
                "channels_scanned": len(targets),
                "found_total": len(findings),
                "added_new": added_count,
                "findings": findings,
            }
            COLLAB_STATE["last_result"] = {
                "channels_scanned": result["channels_scanned"],
                "found_total": result["found_total"],
                "added_new": result["added_new"],
            }
            return result
        except Exception as exc:
            COLLAB_STATE["last_error"] = str(exc)
            raise
        finally:
            COLLAB_STATE["running"] = False
            COLLAB_STATE["last_finished_at"] = db.utc_now_iso()


async def _run_rss_sync(days_lookback: int | None = None) -> dict[str, Any]:
    async with RSS_SYNC_LOCK:
        SYNC_STATE["running"] = True
        SYNC_STATE["last_started_at"] = db.utc_now_iso()
        SYNC_STATE["last_error"] = None
        try:
            with db.get_connection() as conn:
                settings = db.get_settings(conn)
                rss_channels = db.list_channels(conn, tier="core") + db.list_channels(conn, tier="watchlist")

            lookback = days_lookback or int(settings.get("rss_days_lookback") or 14)
            channel_map = {c["id"]: c for c in rss_channels}
            channel_ids = list(channel_map.keys())
            sync_result = await youtube_service.sync_core_rss_feeds(channel_ids, days_lookback=lookback)

            added_new = 0
            updated_existing = 0
            skipped_by_rules = 0
            with db.get_connection() as conn:
                existing_ids = {
                    row["id"] for row in conn.execute("SELECT id FROM videos").fetchall()
                }
                for item in sync_result["items"]:
                    vid = item["video_id"]
                    is_new = vid not in existing_ids
                    ch = channel_map.get(item["channel_id"])
                    passes_rules, _ = recommender.evaluate_channel_rules(
                        ch,
                        title=item["title"],
                        duration_sec=item.get("duration_sec"),
                    )
                    if not passes_rules:
                        skipped_by_rules += 1
                    chapters = youtube_service.parse_chapters(None, item.get("description"), None)
                    links = youtube_service.extract_and_classify_links(item.get("description"))
                    cls_meta = recommender.classify_video_for_channel(item, ch)
                    db.upsert_video(
                        conn,
                        video_id=vid,
                        title=item["title"],
                        url=item["url"],
                        channel_id=item["channel_id"],
                        channel_title=item["channel_title"],
                        published_at=item.get("published_at"),
                        duration_sec=item.get("duration_sec"),
                        description=item.get("description"),
                        thumbnail_url=item.get("thumbnail_url"),
                        source="rss",
                        initial_status="new" if passes_rules else "skipped",
                        series_name=cls_meta["series_name"],
                        content_format=cls_meta["content_format"],
                        video_folder=cls_meta["video_folder"],
                    )
                    if is_new:
                        db.save_video_enrichment(
                            conn,
                            vid,
                            chapters=chapters,
                            links=links,
                        )
                        existing_ids.add(vid)
                        added_new += 1
                    else:
                        if not passes_rules:
                            conn.execute(
                                "UPDATE videos SET status = 'skipped' WHERE id = ? AND user_rating IS NULL AND status IN ('new', 'to_watch')",
                                (vid,),
                            )
                        updated_existing += 1

                for cid in channel_ids:
                    if cid not in sync_result["errors"]:
                        db.mark_channel_rss_synced(conn, cid)

                smart_attached = _sync_all_smart_topics(conn)

            await _probe_recent_upcoming_videos(days=4, limit=35)

            result = {
                "channels_checked": sync_result["channels_checked"],
                "videos_fetched": len(sync_result["items"]),
                "added_new": added_new,
                "updated_existing": updated_existing,
                "skipped_by_rules": skipped_by_rules,
                "smart_topics_attached": smart_attached,
                "errors_count": len(sync_result["errors"]),
                "errors": sync_result["errors"],
            }
            SYNC_STATE["last_result"] = {
                "channels_checked": result["channels_checked"],
                "added_new": result["added_new"],
                "errors_count": result["errors_count"],
            }
            return result
        except Exception as exc:
            SYNC_STATE["last_error"] = str(exc)
            raise
        finally:
            SYNC_STATE["running"] = False
            SYNC_STATE["last_finished_at"] = db.utc_now_iso()


def _sync_all_smart_topics(conn: Any, *, topic_id: int | None = None) -> int:
    """Auto-attach matching non-skipped videos from DB to existing topic collections."""
    topics = [t] if (topic_id is not None and (t := db.get_topic(conn, topic_id))) else db.list_topics(conn)
    if not topics:
        return 0
    videos = db.list_videos(conn, status="not_skipped", limit=800)
    if not videos:
        return 0

    attached_total = 0
    for tp in topics:
        tid = int(tp["id"])
        existing_rows = conn.execute(
            "SELECT video_id FROM topic_videos WHERE topic_id = ?", (tid,)
        ).fetchall()
        existing_vids = {r["video_id"] for r in existing_rows}
        matched_ids = recommender.match_videos_for_topic(tp, videos)
        for vid in matched_ids:
            if vid not in existing_vids:
                db.attach_video_to_topic(conn, tid, vid)
                existing_vids.add(vid)
                attached_total += 1
    return attached_total


def _score_digest_video(v: dict[str, Any]) -> float:
    an = v.get("ai_analysis") or {}
    verdict_bonus = {"watch": 30.0, "summary_enough": 15.0, "skip": -20.0}.get(str(an.get("verdict") or ""), 5.0)
    fit = float(an.get("fit_score") or 5.0) * 3.0
    density = float(an.get("value_density") or 5.0) * 2.0
    prio = 15.0 if v.get("priority_tag") == "key" else (4.0 if v.get("priority_tag") == "for_fun" else 0.0)
    collab = 5.0 if (v.get("source") == "collab" or v.get("collab_for_channel_id")) else 0.0
    unseen = 12.0 if v.get("status") in ("new", "to_watch") else 0.0
    liked = 4.0 if int(v.get("user_rating") or 0) >= 4 else 0.0
    return verdict_bonus + fit + density + prio + collab + unseen + liked


async def _probe_recent_upcoming_videos(days: int = 4, limit: int = 35) -> dict[str, int]:
    """Probe recent undated or upcoming/live videos on YouTube to store scheduled start times & dates."""
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=max(1, days))).isoformat()
    with db.get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id
            FROM videos
            WHERE status IN ('new', 'to_watch')
              AND (
                live_status IN ('upcoming', 'live')
                OR published_at IS NULL
                OR (
                    duration_sec IS NULL
                    AND live_status IS NULL
                    AND COALESCE(NULLIF(published_at, ''), created_at) >= ?
                )
              )
            ORDER BY COALESCE(NULLIF(published_at, ''), created_at) DESC
            LIMIT ?
            """,
            (cutoff_iso, max(1, min(100, limit))),
        ).fetchall()
    probe_ids = [r["id"] for r in rows]
    if not probe_ids:
        return {"probed": 0, "upcoming": 0, "live": 0}
    with suppress(Exception):
        probed = await youtube_service.probe_live_statuses_async(probe_ids)
        upcoming_cnt = 0
        live_cnt = 0
        with db.get_connection() as conn:
            for vid, meta in probed.items():
                ls = meta.get("live_status")
                if ls == "upcoming":
                    upcoming_cnt += 1
                elif ls == "live":
                    live_cnt += 1
                fmt = "live" if ls in ("upcoming", "live") else None
                db.update_video_live_metadata(
                    conn,
                    vid,
                    live_status=ls,
                    scheduled_start_at=meta.get("scheduled_start_at"),
                    duration_sec=meta.get("duration_sec"),
                    content_format=fmt,
                    published_at=meta.get("published_at"),
                )
        return {"probed": len(probed), "upcoming": upcoming_cnt, "live": live_cnt}
    return {"probed": 0, "upcoming": 0, "live": 0}


def _format_upcoming_notice(live_status: str, scheduled_start_at: str | None, lang: str = "pl") -> str:
    is_en = str(lang or "pl").strip().lower() == "en"
    time_str = ""
    if scheduled_start_at:
        try:
            dt = datetime.fromisoformat(scheduled_start_at.replace("Z", "+00:00")).astimezone()
            time_str = dt.strftime("%d.%m %H:%M")
        except ValueError:
            time_str = scheduled_start_at[:16]
    if live_status == "live":
        return (
            "🔴 Stream is currently live. Full AI analysis (with transcript) will be available after it finishes."
            if is_en
            else "🔴 Transmisja trwa obecnie na żywo. Pełna analiza AI (z transkrypcją) będzie dostępna po jej zakończeniu."
        )
    if time_str:
        return (
            f"⏳ Scheduled stream / premiere — starts at {time_str}. AI analysis will be available after broadcast."
            if is_en
            else f"⏳ Zaplanowana transmisja / premiera — start: {time_str}. Analiza AI będzie dostępna po zakończeniu emisji."
        )
    return (
        "⏳ This video hasn't aired yet (scheduled stream / premiere). AI analysis will be available after broadcast."
        if is_en
        else "⏳ Ten materiał jeszcze się nie odbył (zaplanowana premiera / LIVE). Analiza AI będzie dostępna po emisji."
    )


def _pre_rank_digest_candidate(
    v: dict[str, Any],
    ch_rep_map: dict[str, dict[str, Any]],
    liked_tokens: set[str],
    now_utc: datetime,
) -> tuple[float, str]:
    """Score unanalyzed digest candidates so top-10 picks have highest signal."""
    score = 0.0
    if v.get("status") in ("new", "to_watch"):
        score += 25.0
    if v.get("channel_is_priority"):
        score += 25.0
    tier = v.get("channel_tier") or "adhoc"
    score += 15.0 if tier == "core" else (6.0 if tier == "watchlist" else -10.0)

    ch_rep = ch_rep_map.get(str(v.get("channel_id") or ""))
    if ch_rep:
        rep_score = float((ch_rep.get("stats") or {}).get("reputation_score") or 50)
        score += (rep_score - 50.0) * 0.4

    bad_slop, _ = recommender.is_slop_or_drama(v.get("title"), v.get("channel_title"))
    if bad_slop:
        score -= 35.0

    fmt = v.get("content_format") or recommender.detect_content_format(
        v.get("title"), v.get("channel_title"), v.get("duration_sec")
    )
    if fmt == "live":
        score -= 18.0

    dur = int(v.get("duration_sec") or 0)
    if 300 <= dur <= 4500:
        score += 10.0
    elif dur > 7200:
        score -= 6.0

    if liked_tokens:
        v_toks = set(recommender.tokenize(f"{v.get('title') or ''} {v.get('series_name') or ''}"))
        overlap = len(v_toks & liked_tokens)
        score += min(20.0, overlap * 4.0)

    pub_dt = recommender._parse_iso_dt(v.get("published_at"))
    if pub_dt is not None and (now_utc - pub_dt) <= timedelta(hours=24):
        score += 8.0

    return (round(score, 2), v.get("published_at") or v.get("created_at") or "")


async def _run_daily_digest(
    *,
    force: bool = False,
    analyze_limit: int | None = None,
    lookback_hours: int | None = None,
    period: Literal["day", "week"] = "day",
    include_watched: bool = True,
) -> dict[str, Any]:
    today_str = datetime.now().strftime("%Y-%m-%d")
    digest_key = f"{today_str}_7d" if period == "week" else today_str
    async with DIGEST_LOCK:
        if not force:
            with db.get_connection() as conn:
                settings = db.get_settings(conn)
                if period == "day" and settings.get("last_daily_digest_date") == today_str:
                    existing = db.get_daily_digest(conn, digest_key)
                    if existing:
                        return existing
                elif period == "week":
                    existing = db.get_daily_digest(conn, digest_key)
                    if existing:
                        return existing

        DIGEST_STATE["running"] = True
        DIGEST_STATE["progress"] = "Przygotowywanie listy filmów..."
        DIGEST_STATE["last_started_at"] = db.utc_now_iso()
        DIGEST_STATE["last_error"] = None
        try:
            with db.get_connection() as conn:
                settings = db.get_settings(conn)
                list_status = "not_skipped" if include_watched else "active"
                all_pool = db.list_videos(conn, status=list_status, limit=400)

            now_utc = datetime.now(timezone.utc)
            if period == "week":
                cutoff_recent = now_utc - timedelta(days=7)
            else:
                hours = lookback_hours or 24
                midnight_utc = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
                cutoff_recent = min(midnight_utc, now_utc - timedelta(hours=max(12, hours)))
            cutoff_week = now_utc - timedelta(days=7)

            def _in_window(vid_row: dict[str, Any], cutoff_dt: datetime) -> bool:
                dt = recommender._parse_iso_dt(vid_row.get("published_at") or vid_row.get("created_at"))
                return dt is None or dt >= cutoff_dt

            recent_pool = [v for v in all_pool if _in_window(v, cutoff_recent)]
            if len(recent_pool) < 5:
                recent_pool = [v for v in all_pool if _in_window(v, cutoff_week)]
            if not recent_pool:
                recent_pool = all_pool[:18]
            aired_pool = [v for v in recent_pool if v.get("live_status") != "upcoming"]
            if aired_pool:
                recent_pool = aired_pool

            max_an = (
                analyze_limit
                if analyze_limit is not None
                else int(settings.get("daily_digest_max_analyze") or 10)
            )
            provider = (settings.get("llm_provider") or "ollama").strip().lower()
            videos_analyzed = 0

            if max_an > 0 and provider != "manual":
                with db.get_connection() as conn:
                    rated = db.list_rated_videos(conn)
                    all_ch = db.list_channels(conn)
                    analytics_vids = db.list_videos_for_analytics(conn)
                    embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
                    emb_map = db.get_video_embeddings(conn, embed_model, [r["id"] for r in rated])

                ch_rep_map = {
                    c["id"]: c for c in recommender.compute_channel_reputation(all_ch, analytics_vids)
                }
                liked_tokens: set[str] = set()
                for rv in rated:
                    if int(rv.get("user_rating") or 0) >= 4:
                        liked_tokens.update(recommender.tokenize(rv.get("title") or ""))
                        for tg in (rv.get("ai_analysis") or {}).get("topics_tags") or []:
                            liked_tokens.update(recommender.tokenize(str(tg)))

                unanalyzed_sorted = sorted(
                    [v for v in recent_pool if not v.get("ai_analysis") and v.get("live_status") not in ("upcoming", "live")],
                    key=lambda x: _pre_rank_digest_candidate(x, ch_rep_map, liked_tokens, now_utc),
                    reverse=True,
                )
                to_analyze = unanalyzed_sorted[:max_an]

                for idx, v in enumerate(to_analyze, start=1):
                    DIGEST_STATE["progress"] = f"Analiza AI {idx}/{len(to_analyze)}"
                    vid = v["id"]
                    try:
                        if not v.get("transcript_text") and not v.get("comments"):
                            enriched = await asyncio.to_thread(
                                youtube_service.fetch_video_enrichment,
                                vid,
                                settings.get("youtube_api_key", ""),
                                True,
                            )
                            with db.get_connection() as conn:
                                cid = enriched.get("channel_id") or v.get("channel_id")
                                ctitle = enriched.get("channel_title") or v.get("channel_title")
                                _ensure_channel_for_video(conn, channel_id=cid, channel_title=ctitle, default_tier="adhoc")
                                v = db.save_video_enrichment(
                                    conn,
                                    vid,
                                    title=enriched.get("title"),
                                    channel_id=cid,
                                    channel_title=ctitle,
                                    published_at=enriched.get("published_at"),
                                    duration_sec=enriched.get("duration_sec"),
                                    description=enriched.get("description"),
                                    thumbnail_url=enriched.get("thumbnail_url"),
                                    chapters=enriched.get("chapters"),
                                    links=enriched.get("links"),
                                    transcript_text=enriched.get("transcript_text"),
                                    transcript_lang=enriched.get("transcript_lang"),
                                    comments=enriched.get("comments"),
                                    live_status=enriched.get("live_status") if enriched.get("live_status") is not None else db._UNSET,
                                    scheduled_start_at=enriched.get("scheduled_start_at") if enriched.get("live_status") is not None else db._UNSET,
                                ) or v
                            if v.get("live_status") in ("upcoming", "live") and not v.get("transcript_text"):
                                continue
                        similar = recommender.find_similar_rated_videos(v, rated, top_k=5, embeddings=emb_map or None)
                        analysis = await llm_service.analyze_video_with_ai(v, settings, similar)
                        with db.get_connection() as conn:
                            db.save_video_analysis(conn, vid, analysis, provider)
                        videos_analyzed += 1
                    except Exception as exc:
                        if isinstance(exc, httpx.ConnectError) or "connect" in str(exc).lower():
                            break
                        continue

            DIGEST_STATE["progress"] = "Tworzenie briefingu..."
            with db.get_connection() as conn:
                refreshed = db.list_videos(conn, status=list_status, limit=400)
                embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
                emb_all = db.get_video_embeddings(conn, embed_model, [v["id"] for v in refreshed])

            pool_ids = {v["id"] for v in recent_pool}
            fresh_pool = [v for v in refreshed if v["id"] in pool_ids] or refreshed[:20]
            clusters = recommender.build_topic_clusters(fresh_pool, days=7, embeddings=emb_all or None)

            # Deduplicate videos sharing a cluster so Top picks cover distinct themes
            cluster_by_vid: dict[str, int] = {}
            for c_idx, cl in enumerate(clusters):
                for cv in cl.get("videos") or []:
                    if cv.get("id") and cv["id"] not in cluster_by_vid:
                        cluster_by_vid[str(cv["id"])] = c_idx

            ranked = sorted(
                fresh_pool,
                key=lambda v: (_score_digest_video(v), v.get("published_at") or v.get("created_at") or ""),
                reverse=True,
            )
            max_top = 12 if period == "week" else 9
            top_videos: list[dict[str, Any]] = []
            picked_ids: set[str] = set()
            seen_clusters: set[int] = set()
            overflow: list[dict[str, Any]] = []
            for v in ranked:
                c_idx = cluster_by_vid.get(v["id"])
                if c_idx is not None and c_idx in seen_clusters:
                    overflow.append(v)
                    continue
                if c_idx is not None:
                    seen_clusters.add(c_idx)
                top_videos.append(v)
                picked_ids.add(v["id"])
                if len(top_videos) >= max_top:
                    break
            for v in overflow:
                if len(top_videos) >= min(max_top, 6):
                    break
                if v["id"] not in picked_ids:
                    top_videos.append(v)
                    picked_ids.add(v["id"])

            if include_watched:
                watched_extras = [
                    v for v in ranked if v["id"] not in picked_ids and v.get("status") in ("watched", "summary_read")
                ][:4]
                for we in watched_extras:
                    if len(top_videos) < max_top + 3:
                        top_videos.append(we)
                        picked_ids.add(we["id"])

            summary_md, provider_used = await llm_service.generate_daily_digest_markdown(
                digest_key,
                top_videos,
                clusters,
                settings.get("taste_profile") or "",
                settings,
                period=period,
            )

            top_videos_compact = [
                {
                    "id": v["id"],
                    "title": v["title"],
                    "channel_title": v.get("channel_title"),
                    "url": v["url"],
                    "duration_sec": v.get("duration_sec"),
                    "status": v.get("status"),
                    "user_rating": v.get("user_rating"),
                    "verdict": (v.get("ai_analysis") or {}).get("verdict"),
                    "fit_score": (v.get("ai_analysis") or {}).get("fit_score"),
                    "one_liner": (v.get("ai_analysis") or {}).get("one_liner"),
                    "priority_tag": v.get("priority_tag"),
                }
                for v in top_videos
            ]
            nlm_urls = [v["url"] for v in top_videos]
            title = f"Przegląd 7 dni — {today_str}" if period == "week" else f"Digest dnia — {today_str}"

            with db.get_connection() as conn:
                saved = db.upsert_daily_digest(
                    conn,
                    digest_date=digest_key,
                    title=title,
                    summary_md=summary_md,
                    top_videos=top_videos_compact,
                    clusters=clusters[:6],
                    notebooklm_urls=nlm_urls,
                    videos_analyzed=videos_analyzed,
                    provider_used=provider_used,
                )
                if period == "day":
                    db.update_settings(conn, {"last_daily_digest_date": today_str})

            if period == "day":
                DIGEST_STATE["last_digest_date"] = today_str
            return saved
        except Exception as exc:
            DIGEST_STATE["last_error"] = str(exc)
            raise
        finally:
            DIGEST_STATE["running"] = False
            DIGEST_STATE["progress"] = ""
            DIGEST_STATE["last_finished_at"] = db.utc_now_iso()


async def _startup_daily_pipeline() -> None:
    """Run daily DB backup, RSS sync, daily Collab Radar, and once-per-day Digest sequentially on first startup."""
    with suppress(Exception):
        await asyncio.to_thread(db.create_daily_backup)

    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        all_channels = db.list_channels(conn)
    rss_channels = [c for c in all_channels if c.get("tier") in ("core", "watchlist")]

    if settings.get("auto_sync_on_startup", "1") == "1" and len(rss_channels) > 0:
        with suppress(Exception):
            await _run_rss_sync()

    tracked_collabs = [c for c in all_channels if c.get("track_collabs") and c.get("tier") != "muted"]
    if (
        settings.get("auto_collab_scan_daily", "1") == "1"
        and len(tracked_collabs) > 0
        and _is_collab_scan_due(settings.get("last_collab_scan_at"), 24)
    ):
        with suppress(Exception):
            await _run_collab_scan(time_filter="month")

    today_str = datetime.now().strftime("%Y-%m-%d")
    if (
        settings.get("auto_daily_digest", "1") == "1"
        and settings.get("last_daily_digest_date") != today_str
    ):
        with suppress(Exception):
            await _run_daily_digest(force=False)


async def _periodic_backup_loop(interval_hours: int = 6) -> None:
    """Ensure daily backup runs even if the server stays up continuously across midnight."""
    while True:
        await asyncio.sleep(max(1, interval_hours) * 3600)
        with suppress(Exception):
            await asyncio.to_thread(db.create_daily_backup)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    pipeline_task: asyncio.Task[Any] | None = None
    backup_task: asyncio.Task[Any] | None = None
    if os.environ.get("YT_DIGEST_DISABLE_STARTUP_SYNC") != "1":
        pipeline_task = asyncio.create_task(_startup_daily_pipeline())
        backup_task = asyncio.create_task(_periodic_backup_loop())
    try:
        yield
    finally:
        for t in (pipeline_task, backup_task):
            if t and not t.done():
                t.cancel()
                with suppress(asyncio.CancelledError):
                    await t


app = FastAPI(title="YT Digest", version="0.1.0", lifespan=lifespan)

LOCAL_APP_ORIGIN_RE = re.compile(r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$")
ALLOWED_EXT_ORIGIN_RE = re.compile(r"^(chrome-extension://[a-z]{32}|http://(127\.0\.0\.1|localhost)(:\d+)?)$")
_TAILSCALE_V4_NET = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_V6_NET = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_TAILSCALE_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\.ts\.net$"
)
CSP_HEADER_VALUE = (
    "default-src 'self'; "
    "img-src 'self' https://*.ytimg.com https://*.ggpht.com data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "manifest-src 'self'; "
    "worker-src 'self'"
)


def _is_app_origin_allowed(origin: str) -> bool:
    if LOCAL_APP_ORIGIN_RE.match(origin):
        return True
    if os.environ.get("YT_DIGEST_ALLOW_TAILSCALE") != "1":
        return False
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        return False
    host = parsed.hostname.strip().lower()
    if _TAILSCALE_HOST_RE.match(host):
        return True
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (ip_obj.version == 4 and ip_obj in _TAILSCALE_V4_NET) or (
        ip_obj.version == 6 and ip_obj in _TAILSCALE_V6_NET
    )


def _is_ext_origin_allowed(origin: str) -> bool:
    if not origin or not ALLOWED_EXT_ORIGIN_RE.match(origin):
        return False
    if origin.startswith("chrome-extension://"):
        with db.get_connection() as conn:
            pinned = (db.get_settings(conn).get("allowed_extension_id") or "").strip().lower()
        if pinned and re.match(r"^[a-z]{32}$", pinned):
            return origin == f"chrome-extension://{pinned}"
    return True


@app.middleware("http")
async def scoped_cors_and_cache_middleware(request: Request, call_next):
    path = request.url.path
    origin = request.headers.get("origin") or ""
    is_ext_path = path == "/api/health" or path.startswith("/api/ext/")
    origin_allowed = _is_ext_origin_allowed(origin) if is_ext_path else False

    if request.method in ("POST", "PUT", "PATCH", "DELETE") and origin:
        if is_ext_path:
            if not origin_allowed:
                return Response(status_code=403, content="Forbidden origin")
        elif not _is_app_origin_allowed(origin):
            return Response(status_code=403, content="Forbidden origin")

    if request.method == "OPTIONS" and is_ext_path and origin_allowed:
        resp = Response(status_code=204)
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Allow-Private-Network"] = "true"
        resp.headers["Vary"] = "Origin"
        return resp

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = CSP_HEADER_VALUE
    if is_ext_path and origin_allowed:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Private-Network"] = "true"
        response.headers["Vary"] = "Origin"
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _ensure_channel_for_video(
    conn,
    *,
    channel_id: str | None,
    channel_title: str | None,
    default_tier: str = "adhoc",
) -> str | None:
    if not channel_id:
        return None
    existing = db.get_channel(conn, channel_id)
    if existing:
        return channel_id
    db.upsert_channel(
        conn,
        channel_id=channel_id,
        title=channel_title or channel_id,
        tier=default_tier,
    )
    return channel_id


async def _add_single_url_and_maybe_enrich(
    raw_url: str,
    *,
    source: str = "manual",
    topic_id: int | None = None,
    collab_for_channel_id: str | None = None,
    auto_enrich: bool = True,
    initial_status: str = "new",
    initial_rating: str | None = None,
    initial_priority_tag: str | None = None,
    initial_note: str | None = None,
) -> dict[str, Any]:
    vid = youtube_service.extract_video_id(raw_url)
    if not vid:
        raise ValueError(f"Nieprawidłowy link lub ID YouTube: {raw_url}")

    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        existing = db.get_video(conn, vid)

    enriched: dict[str, Any] = {}
    if auto_enrich and (not existing or not existing.get("transcript_text")):
        enriched = await asyncio.to_thread(
            youtube_service.fetch_video_enrichment,
            vid,
            settings.get("youtube_api_key", ""),
            True,
        )

    with db.get_connection() as conn:
        cid = enriched.get("channel_id") or (existing.get("channel_id") if existing else None)
        ctitle = enriched.get("channel_title") or (existing.get("channel_title") if existing else None)
        _ensure_channel_for_video(conn, channel_id=cid, channel_title=ctitle, default_tier="adhoc")

        video = db.upsert_video(
            conn,
            video_id=vid,
            title=enriched.get("title") or (existing.get("title") if existing else f"Film {vid}"),
            url=f"https://www.youtube.com/watch?v={vid}",
            channel_id=cid,
            channel_title=ctitle,
            published_at=enriched.get("published_at"),
            duration_sec=enriched.get("duration_sec"),
            description=enriched.get("description"),
            thumbnail_url=enriched.get("thumbnail_url"),
            source=source,
            collab_for_channel_id=collab_for_channel_id,
            initial_status=initial_status,
            initial_rating=initial_rating,
            initial_priority_tag=initial_priority_tag,
            initial_note=initial_note,
        )

        if enriched:
            video = db.save_video_enrichment(
                conn,
                vid,
                title=enriched.get("title"),
                channel_id=cid,
                channel_title=ctitle,
                published_at=enriched.get("published_at"),
                duration_sec=enriched.get("duration_sec"),
                description=enriched.get("description"),
                thumbnail_url=enriched.get("thumbnail_url"),
                chapters=enriched.get("chapters"),
                links=enriched.get("links"),
                transcript_text=enriched.get("transcript_text"),
                transcript_lang=enriched.get("transcript_lang"),
                comments=enriched.get("comments"),
                live_status=enriched.get("live_status") if enriched.get("live_status") is not None else db._UNSET,
                scheduled_start_at=enriched.get("scheduled_start_at") if enriched.get("live_status") is not None else db._UNSET,
            )
            if cid and video:
                ch = db.get_channel(conn, cid)
                cls_meta = recommender.classify_video_for_channel(video, ch)
                db.update_video_classification(
                    conn,
                    vid,
                    series_name=cls_meta["series_name"],
                    content_format=cls_meta["content_format"],
                    video_folder=cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None,
                )
                ok, reason = recommender.evaluate_channel_rules(
                    ch,
                    title=video.get("title"),
                    duration_sec=video.get("duration_sec"),
                )
                if not ok and video.get("user_rating") is None and video.get("status") in ("new", "to_watch"):
                    video = db.update_video_feedback(conn, vid, status="skipped")
                else:
                    video = db.get_video(conn, vid)
        else:
            ch = db.get_channel(conn, cid) if cid else None
            if video:
                cls_meta = recommender.classify_video_for_channel(video, ch)
                db.update_video_classification(
                    conn,
                    vid,
                    series_name=cls_meta["series_name"],
                    content_format=cls_meta["content_format"],
                    video_folder=cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None,
                )
                video = db.get_video(conn, vid)

        if existing and (
            initial_status != "new"
            or initial_rating is not None
            or initial_priority_tag is not None
            or initial_note is not None
        ):
            video = db.update_video_feedback(
                conn,
                vid,
                status=initial_status if initial_status != "new" else None,
                user_rating=initial_rating,
                priority_tag=initial_priority_tag,
                user_note=initial_note,
            )

        if topic_id is not None:
            if not db.get_topic(conn, topic_id):
                raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")
            db.attach_video_to_topic(conn, topic_id, vid)
            video = db.get_video(conn, vid)

    return video  # type: ignore[return-value]


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Brak pliku static/index.html")
    return FileResponse(str(index_path))


@app.get("/manifest.webmanifest", include_in_schema=False)
def serve_manifest() -> FileResponse:
    manifest_path = STATIC_DIR / "manifest.webmanifest"
    if not manifest_path.exists():
        raise HTTPException(status_code=404, detail="Missing manifest.webmanifest")
    return FileResponse(str(manifest_path), media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def serve_sw() -> FileResponse:
    sw_path = STATIC_DIR / "sw.js"
    if not sw_path.exists():
        raise HTTPException(status_code=404, detail="Missing sw.js")
    return FileResponse(
        str(sw_path),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    with db.get_connection() as conn:
        stats = db.get_db_stats(conn)
        settings = db.get_settings(conn)
        embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
        emb_stats = db.get_embedding_stats(conn, embed_model)
        taste_updated_at = settings.get("taste_profile_updated_at", "")
        ratings_since = db.get_ratings_since(conn, taste_updated_at)
    return {
        "status": "ok",
        "llm_provider": settings.get("llm_provider", "ollama"),
        "ollama_model": settings.get("ollama_model", llm_service.DEFAULT_OLLAMA_MODEL),
        "synthesis_provider": llm_service.resolve_synthesis_provider(settings),
        "embeddings": emb_stats,
        "stats": stats,
        "ratings_since_profile_update": ratings_since,
        "taste_profile_updated_at": taste_updated_at,
        "sync_state": SYNC_STATE,
        "collab_state": COLLAB_STATE,
        "last_collab_scan_at": settings.get("last_collab_scan_at", ""),
        "digest_state": DIGEST_STATE,
        "last_daily_digest_date": settings.get("last_daily_digest_date", ""),
    }


@app.get("/api/backups")
def get_backups() -> dict[str, Any]:
    return {
        "backup_dir": str(db.get_backup_dir()),
        "backups": db.list_backups(),
    }


@app.post("/api/backups/run")
async def run_backup_now() -> dict[str, Any]:
    return await asyncio.to_thread(db.create_daily_backup, force=True)


# ---------------------------------------------------------------------------
# Channels & Subscriptions
# ---------------------------------------------------------------------------


@app.get("/api/channels")
def get_channels(tier: str | None = None) -> dict[str, Any]:
    with db.get_connection() as conn:
        channels = db.list_channels(conn, tier=tier)
        videos = db.list_videos_for_analytics(conn)
    enriched = recommender.compute_channel_reputation(channels, videos)
    suggestions = [c for c in enriched if c.get("suggestion")]
    return {"channels": enriched, "suggestions": suggestions}


@app.post("/api/channels")
async def create_channel(req: ChannelCreateRequest) -> dict[str, Any]:
    try:
        resolved = await asyncio.to_thread(youtube_service.resolve_channel_from_url, req.url_or_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with db.get_connection() as conn:
        channel = db.upsert_channel(
            conn,
            channel_id=resolved["channel_id"],
            title=req.title or resolved["title"],
            handle=resolved.get("handle"),
            url=resolved.get("url"),
            tier=req.tier,
            track_collabs=int(req.track_collabs),
            collab_query=req.collab_query,
            upgrade_tier_if_core=(req.tier == "core"),
        )
    return {"channel": channel}


@app.patch("/api/channels/{channel_id}")
def patch_channel(channel_id: str, req: ChannelUpdateRequest) -> dict[str, Any]:
    fields = req.model_fields_set
    kwargs: dict[str, Any] = {
        "tier": req.tier,
        "track_collabs": req.track_collabs,
        "title": req.title,
        "clear_folder": req.clear_folder,
        "clear_rules": req.clear_rules,
    }
    if "collab_query" in fields:
        kwargs["collab_query"] = req.collab_query
    if "folder" in fields:
        kwargs["folder"] = req.folder
    if "filter_include_keywords" in fields:
        kwargs["filter_include_keywords"] = req.filter_include_keywords
    if "filter_exclude_keywords" in fields:
        kwargs["filter_exclude_keywords"] = req.filter_exclude_keywords
    if "filter_min_duration_min" in fields:
        kwargs["filter_min_duration_min"] = req.filter_min_duration_min
    if "filter_max_duration_min" in fields:
        kwargs["filter_max_duration_min"] = req.filter_max_duration_min
    if "is_mega_channel" in fields:
        kwargs["is_mega_channel"] = req.is_mega_channel
    if "filter_exclude_live" in fields:
        kwargs["filter_exclude_live"] = req.filter_exclude_live
    if "is_priority_channel" in fields:
        kwargs["is_priority_channel"] = req.is_priority_channel
    with db.get_connection() as conn:
        updated = db.update_channel(conn, channel_id, **kwargs)
        if not updated:
            raise HTTPException(status_code=404, detail="Nie znaleziono kanału.")
        if "is_mega_channel" in fields:
            rows = conn.execute(
                "SELECT id, title, channel_title, description, duration_sec FROM videos WHERE channel_id = ?",
                (channel_id,),
            ).fetchall()
            for r in rows:
                cls_meta = recommender.classify_video_for_channel(dict(r), updated)
                db.update_video_classification(
                    conn,
                    r["id"],
                    series_name=cls_meta["series_name"],
                    content_format=cls_meta["content_format"],
                    video_folder=cls_meta["video_folder"] if updated.get("is_mega_channel") else None,
                )
    return {"channel": updated}


@app.post("/api/channels/{channel_id}/apply-rules")
def apply_channel_rules_endpoint(channel_id: str, restore_matching: bool = False) -> dict[str, Any]:
    with db.get_connection() as conn:
        channel = db.get_channel(conn, channel_id)
        if not channel:
            raise HTTPException(status_code=404, detail="Nie znaleziono kanału.")
        vids = db.list_videos(conn, channel_id=channel_id, limit=500, include_muted=True, hide_shorts=False)
        skipped_ids: list[str] = []
        restored_ids: list[str] = []
        for v in vids:
            ok, _reason = recommender.evaluate_channel_rules(
                channel,
                title=v.get("title"),
                duration_sec=v.get("duration_sec"),
            )
            if not ok and v.get("user_rating") is None and v.get("status") in ("new", "to_watch"):
                db.update_video_feedback(conn, v["id"], status="skipped")
                skipped_ids.append(v["id"])
            elif ok and restore_matching and v.get("user_rating") is None and v.get("status") == "skipped":
                db.update_video_feedback(conn, v["id"], status="new")
                restored_ids.append(v["id"])
    return {
        "channel_id": channel_id,
        "checked": len(vids),
        "skipped_count": len(skipped_ids),
        "restored_count": len(restored_ids),
        "skipped_videos": skipped_ids,
    }


@app.post("/api/channels/auto-folders")
def auto_assign_channel_folders(overwrite: bool = False) -> dict[str, Any]:
    with db.get_connection() as conn:
        channels = db.list_channels(conn)
        rows = conn.execute(
            "SELECT channel_id, title FROM videos WHERE channel_id IS NOT NULL ORDER BY COALESCE(published_at, created_at) DESC"
        ).fetchall()
        titles_by_channel: dict[str, list[str]] = {}
        for r in rows:
            cid = r["channel_id"]
            if len(titles_by_channel.setdefault(cid, [])) < 25:
                titles_by_channel[cid].append(r["title"] or "")

        assigned = 0
        folder_counts: dict[str, int] = {}
        for ch in channels:
            current_folder = (ch.get("folder") or "").strip()
            if current_folder and not overwrite:
                folder_counts[current_folder] = folder_counts.get(current_folder, 0) + 1
                continue
            suggested = recommender.suggest_folder_for_channel(ch.get("title"), titles_by_channel.get(ch["id"]))
            if suggested:
                db.update_channel(conn, ch["id"], folder=suggested)
                assigned += 1
                folder_counts[suggested] = folder_counts.get(suggested, 0) + 1
    return {"assigned": assigned, "folders": folder_counts}


@app.post("/api/channels/backfill-metadata")
def backfill_channel_metadata() -> dict[str, Any]:
    """Flag mega-channels (>=15 dated videos/30d) and classify series, formats, and per-video folders."""
    cutoff_30d = datetime.now(timezone.utc) - timedelta(days=30)
    mega_flagged = 0
    videos_updated = 0
    per_video_folders = 0
    with db.get_connection() as conn:
        channels = db.list_channels(conn)
        ch_map = {c["id"]: c for c in channels}
        count_30d: dict[str, int] = {}
        rows = conn.execute(
            "SELECT id, channel_id, channel_title, title, description, duration_sec, published_at FROM videos"
        ).fetchall()
        for r in rows:
            cid = r["channel_id"]
            if cid and r["published_at"]:
                dt = recommender._parse_iso_dt(r["published_at"])
                if dt and dt >= cutoff_30d:
                    count_30d[cid] = count_30d.get(cid, 0) + 1

        for cid, ch in list(ch_map.items()):
            if count_30d.get(cid, 0) >= 15 and not ch.get("is_mega_channel"):
                updated_ch = db.update_channel(conn, cid, is_mega_channel=True)
                if updated_ch:
                    ch_map[cid] = updated_ch
                    mega_flagged += 1

        for r in rows:
            r_dict = dict(r)
            ch = ch_map.get(r_dict.get("channel_id") or "")
            cls_meta = recommender.classify_video_for_channel(r_dict, ch)
            v_folder = cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None
            if v_folder:
                per_video_folders += 1
            conn.execute(
                """
                UPDATE videos
                SET series_name = ?,
                    content_format = ?,
                    video_folder = ?
                WHERE id = ?
                """,
                (cls_meta["series_name"], cls_meta["content_format"], v_folder, r_dict["id"]),
            )
            videos_updated += 1

    return {
        "mega_channels_flagged": mega_flagged,
        "videos_updated": videos_updated,
        "per_video_folders_assigned": per_video_folders,
    }


@app.get("/api/channels/hygiene")
def get_channels_hygiene() -> dict[str, Any]:
    with db.get_connection() as conn:
        channels = db.list_channels(conn)
        videos = db.list_videos_for_analytics(conn)
    return recommender.compute_subscription_hygiene(channels, videos)


@app.post("/api/channels/discover-suggested")
async def discover_suggested_channels(req: ChannelDiscoverRequest) -> dict[str, Any]:
    """Recommend new non-subscribed channels aligned with the user's topics, interests, and 4-5★ history."""
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        channels = db.list_channels(conn)
        topics = db.list_topics(conn)
        rated = db.list_rated_videos(conn, limit=40)

    excluded_cids = {
        c["id"] for c in channels if c.get("tier") in ("core", "muted") and c.get("id")
    }
    excluded_titles = {
        str(c.get("title") or "").strip().lower()
        for c in channels
        if c.get("tier") in ("core", "muted") and c.get("title")
    }

    queries: list[str] = []
    if (req.interests or "").strip():
        queries = [
            p.strip() for p in re.split(r"[,;\n]+", str(req.interests)) if len(p.strip()) >= 3
        ][:5]
    else:
        seen_q: set[str] = set()
        for raw_src in (settings.get("discovery_interests") or "").split(","):
            q = raw_src.strip()
            if len(q) >= 3 and q.lower() not in seen_q:
                seen_q.add(q.lower())
                queries.append(q)
                if len(queries) >= 3:
                    break
        for tp in topics:
            first_kw = (tp.get("keywords") or "").split(",")[0].strip() or str(tp.get("name") or "").strip()
            if len(first_kw) >= 3 and first_kw.lower() not in seen_q:
                seen_q.add(first_kw.lower())
                queries.append(first_kw)
                if len(queries) >= 5:
                    break
        if len(queries) < 4:
            tag_counts: dict[str, int] = {}
            for v in rated:
                if int(v.get("user_rating") or 0) < 4:
                    continue
                for tg in (v.get("ai_analysis") or {}).get("topics_tags") or []:
                    clean_t = str(tg).strip()
                    if len(clean_t) >= 3 and clean_t.lower() not in seen_q:
                        tag_counts[clean_t] = tag_counts.get(clean_t, 0) + 1
            for tg, _ in sorted(tag_counts.items(), key=lambda kv: kv[1], reverse=True):
                seen_q.add(tg.lower())
                queries.append(tg)
                if len(queries) >= 5:
                    break
        if not queries:
            queries = ["bitcoin makro analiza", "zdrowie długowieczność badania", "sztuczna inteligencja llm"]

    taste_tokens = set(recommender.tokenize(settings.get("taste_profile") or ""))
    grouped: dict[str, dict[str, Any]] = {}
    slop_filtered = 0

    for q in queries:
        hits = await asyncio.to_thread(
            youtube_service.search_youtube_videos,
            q,
            10,
            None,
            req.time_filter,
            120,
        )
        q_tokens = set(recommender.tokenize(q))
        for h in hits:
            if youtube_service.is_short_entry(h.get("url"), h.get("title"), h.get("duration_sec")):
                continue
            cid = h.get("channel_id")
            ctitle = str(h.get("channel_title") or "").strip()
            ctitle_low = ctitle.lower()
            if not ctitle and not cid:
                continue
            if (cid and cid in excluded_cids) or (ctitle_low and ctitle_low in excluded_titles):
                continue
            if req.filter_slop:
                bad, _ = recommender.is_slop_or_drama(h.get("title"), ctitle)
                if bad:
                    slop_filtered += 1
                    continue

            key = cid or f"title:{ctitle_low}"
            score = recommender.score_outside_candidate(h, q_tokens, taste_tokens)
            existing = grouped.get(key)
            if existing is None:
                grouped[key] = {
                    "channel_id": cid,
                    "channel_title": ctitle or str(cid),
                    "channel_url": f"https://www.youtube.com/channel/{cid}" if cid else h.get("url"),
                    "subscribe_target": cid or h.get("url"),
                    "matched_queries": [q],
                    "hits_count": 1,
                    "score": score,
                    "best_video": {
                        "video_id": h.get("video_id"),
                        "title": h.get("title"),
                        "url": h.get("url"),
                        "thumbnail_url": h.get("thumbnail_url"),
                        "duration_sec": h.get("duration_sec"),
                        "view_count": h.get("view_count"),
                    },
                }
            else:
                existing["hits_count"] += 1
                if q not in existing["matched_queries"]:
                    existing["matched_queries"].append(q)
                if score > existing["score"]:
                    existing["score"] = score
                    existing["best_video"] = {
                        "video_id": h.get("video_id"),
                        "title": h.get("title"),
                        "url": h.get("url"),
                        "thumbnail_url": h.get("thumbnail_url"),
                        "duration_sec": h.get("duration_sec"),
                        "view_count": h.get("view_count"),
                    }
                existing["score"] = round(existing["score"] + 0.6, 3)

    ranked_channels = sorted(
        grouped.values(),
        key=lambda item: (item["hits_count"], item["score"]),
        reverse=True,
    )
    return {
        "queries": queries,
        "channels": ranked_channels[: req.max_channels],
        "slop_filtered_count": slop_filtered,
    }


@app.delete("/api/channels/{channel_id}")
def remove_channel(channel_id: str) -> dict[str, Any]:
    with db.get_connection() as conn:
        ok = db.delete_channel(conn, channel_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Nie znaleziono kanału.")
    return {"deleted": True}


@app.post("/api/channels/import-takeout")
async def import_takeout(file: UploadFile = File(...)) -> dict[str, Any]:
    content = await file.read()
    parsed = youtube_service.parse_takeout_upload(content, file.filename or "")
    channels = parsed["channels"]
    watch_history = parsed["watch_history"]

    if parsed["is_empty_takeout_archive"] and not channels and not watch_history:
        raise HTTPException(
            status_code=400,
            detail=(
                "Archiwum Takeout jest puste (brak subskrypcji i historii). "
                "Sprawdź, czy na takeout.google.com wybrałeś właściwe konto Google lub Konto marki (Brand Account)."
            ),
        )
    if not channels and not watch_history:
        raise HTTPException(
            status_code=400,
            detail="Nie znaleziono subskrypcji ani historii oglądania w pliku (.zip / .csv / .json / .html).",
        )

    imported_count = 0
    history_imported = 0
    marked_watched = 0

    with db.get_connection() as conn:
        for item in channels:
            db.upsert_channel(
                conn,
                channel_id=item["channel_id"],
                title=item["title"],
                url=item["url"],
                tier="core",
                upgrade_tier_if_core=True,
            )
            imported_count += 1

        if watch_history:
            existing_ids = {row["id"] for row in conn.execute("SELECT id FROM videos").fetchall()}
            for item in watch_history[:250]:
                vid = item["video_id"]
                if vid in existing_ids:
                    if db.mark_video_watched_if_unseen(conn, vid):
                        marked_watched += 1
                    continue

                cid = _ensure_channel_for_video(
                    conn,
                    channel_id=item.get("channel_id"),
                    channel_title=item.get("channel_title"),
                    default_tier="adhoc",
                )
                db.upsert_video(
                    conn,
                    video_id=vid,
                    title=item["title"],
                    url=item["url"],
                    channel_id=cid,
                    channel_title=item.get("channel_title"),
                    published_at=item.get("watched_at"),
                    source="takeout_history",
                    initial_status="watched",
                )
                existing_ids.add(vid)
                history_imported += 1

    return {
        "imported": imported_count,
        "total_in_csv": len(channels),
        "history_imported": history_imported,
        "marked_watched": marked_watched,
        "files_detected": parsed["files_detected"],
    }


@app.post("/api/channels/import-bulk")
async def import_channels_bulk(req: ChannelBulkImportRequest) -> dict[str, Any]:
    items = youtube_service.parse_channels_bulk_text(req.text)
    if not items:
        raise HTTPException(
            status_code=400,
            detail="Nie znaleziono żadnych linków kanałów, ID (UC...) ani uchwytów @handle.",
        )

    direct_items = [it for it in items if it.get("channel_id")]
    handle_items = [it for it in items if not it.get("channel_id")][:40]

    imported = 0
    errors: list[dict[str, str]] = []
    upgrade_core = req.tier == "core"

    with db.get_connection() as conn:
        for it in direct_items:
            cid = it["channel_id"]
            db.upsert_channel(
                conn,
                channel_id=cid,
                title=cid,
                url=it["url_or_id"],
                tier=req.tier,
                upgrade_tier_if_core=upgrade_core,
            )
            imported += 1

    if handle_items:
        sem = asyncio.Semaphore(4)

        async def _resolve_one(it: dict[str, str]) -> dict[str, Any]:
            async with sem:
                return await asyncio.to_thread(youtube_service.resolve_channel_from_url, it["url_or_id"])

        resolved_results = await asyncio.gather(
            *[_resolve_one(it) for it in handle_items],
            return_exceptions=True,
        )
        with db.get_connection() as conn:
            for it, res in zip(handle_items, resolved_results):
                if isinstance(res, Exception):
                    errors.append({"target": it["url_or_id"], "error": str(res)})
                    continue
                db.upsert_channel(
                    conn,
                    channel_id=res["channel_id"],
                    title=res["title"],
                    handle=res.get("handle"),
                    url=res.get("url"),
                    tier=req.tier,
                    upgrade_tier_if_core=upgrade_core,
                )
                imported += 1

    return {"imported": imported, "found": len(items), "errors": errors}


@app.post("/api/channels/sync-rss")
async def sync_rss(days_lookback: int | None = None) -> dict[str, Any]:
    return await _run_rss_sync(days_lookback=days_lookback)


# ---------------------------------------------------------------------------
# Videos, Clustering, Enrichment & AI Analysis
# ---------------------------------------------------------------------------


@app.get("/api/videos/clusters")
def get_video_clusters(days: int = Query(default=14, ge=1, le=90)) -> dict[str, Any]:
    with db.get_connection() as conn:
        videos = db.list_videos(conn, limit=400)
        settings = db.get_settings(conn)
        embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
        emb_map = db.get_video_embeddings(conn, embed_model, [v["id"] for v in videos])
    clusters = recommender.build_topic_clusters(videos, days=days, embeddings=emb_map or None)
    return {"clusters": clusters}


@app.get("/api/videos")
async def get_videos(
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
    search_mode: Literal["lexical", "semantic", "hybrid"] = "lexical",
    sort: str = "newest",
    limit: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    clean_q = (q or "").strip()
    if clean_q and search_mode in ("semantic", "hybrid"):
        with db.get_connection() as conn:
            settings = db.get_settings(conn)
            hide_shorts = settings.get("hide_shorts", "1") == "1"
            embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
            base_url = (settings.get("ollama_base_url") or "http://localhost:11434").strip()
            candidates = db.list_videos(
                conn,
                status=status,
                verdict=verdict,
                tier=tier,
                folder=folder,
                channel_id=channel_id,
                topic_id=topic_id,
                tag=tag,
                source=source,
                priority_tag=priority_tag,
                rating_filter=rating_filter,
                duration_filter=duration_filter,
                content_format=content_format,
                series=series,
                q=None,
                sort=sort,
                limit=500,
                hide_shorts=hide_shorts,
            )
            emb_map = db.get_video_embeddings(conn, embed_model, [v["id"] for v in candidates])

        if emb_map:
            try:
                vecs = await llm_service.embed_texts_ollama(base_url, embed_model, [clean_q])
                q_vec = vecs[0] if vecs else None
                if q_vec:
                    ranked = recommender.rank_videos_semantic(candidates, clean_q, q_vec, emb_map)
                    top_ranked = ranked[:limit]
                    for v in top_ranked:
                        if not v.get("ai_analysis"):
                            v["auto_tags"] = recommender.suggest_auto_tags_for_video(
                                v.get("title"), v.get("description"), v.get("effective_folder")
                            )
                    return {
                        "videos": top_ranked,
                        "count": len(top_ranked),
                        "search_mode_used": search_mode,
                    }
            except Exception:
                pass

        with db.get_connection() as conn:
            fallback_videos = db.list_videos(
                conn,
                status=status,
                verdict=verdict,
                tier=tier,
                folder=folder,
                channel_id=channel_id,
                topic_id=topic_id,
                tag=tag,
                source=source,
                priority_tag=priority_tag,
                rating_filter=rating_filter,
                duration_filter=duration_filter,
                content_format=content_format,
                series=series,
                q=clean_q,
                sort=sort,
                limit=limit,
                hide_shorts=hide_shorts,
            )
        for v in fallback_videos:
            if not v.get("ai_analysis"):
                v["auto_tags"] = recommender.suggest_auto_tags_for_video(
                    v.get("title"), v.get("description"), v.get("effective_folder")
                )
        return {
            "videos": fallback_videos,
            "count": len(fallback_videos),
            "search_mode_used": "lexical_fallback",
        }

    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        hide_shorts = settings.get("hide_shorts", "1") == "1"
        videos = db.list_videos(
            conn,
            status=status,
            verdict=verdict,
            tier=tier,
            folder=folder,
            channel_id=channel_id,
            topic_id=topic_id,
            tag=tag,
            source=source,
            priority_tag=priority_tag,
            rating_filter=rating_filter,
            duration_filter=duration_filter,
            content_format=content_format,
            series=series,
            q=clean_q or None,
            sort=sort,
            limit=limit,
            hide_shorts=hide_shorts,
        )
    for v in videos:
        if not v.get("ai_analysis"):
            v["auto_tags"] = recommender.suggest_auto_tags_for_video(
                v.get("title"), v.get("description"), v.get("effective_folder")
            )
    return {"videos": videos, "count": len(videos), "search_mode_used": "lexical"}


@app.get("/api/videos/series")
def get_top_video_series(
    tier: str | None = "core",
    limit: int = Query(default=18, ge=1, le=40),
) -> dict[str, Any]:
    with db.get_connection() as conn:
        items = db.list_top_series(conn, tier=tier, limit=limit)
    return {"series": items}


@app.post("/api/videos/record-impressions")
def record_video_impressions_endpoint(req: VideoImpressionsRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        updated = db.record_video_impressions(conn, req.video_ids)
    return {"ok": True, "updated": updated}


@app.post("/api/videos/add-url")
async def add_video_urls(req: VideoAddUrlsRequest) -> dict[str, Any]:
    added: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for raw in req.urls:
        clean = raw.strip()
        if not clean:
            continue
        try:
            video = await _add_single_url_and_maybe_enrich(
                clean,
                source=req.source,
                topic_id=req.topic_id,
                collab_for_channel_id=req.collab_for_channel_id,
                auto_enrich=req.auto_enrich,
                initial_status=req.initial_status,
                initial_rating=req.initial_rating,
                initial_priority_tag=req.initial_priority_tag,
                initial_note=req.initial_note,
            )
            added.append(video)
        except Exception as exc:
            errors.append({"url": clean, "error": str(exc)})

    if not added and errors:
        raise HTTPException(status_code=400, detail=errors[0]["error"])

    return {"added": added, "errors": errors}


@app.get("/api/videos/{video_id}")
def get_video_detail(video_id: str) -> dict[str, Any]:
    with db.get_connection() as conn:
        video = db.get_video(conn, video_id)
    if not video:
        raise HTTPException(status_code=404, detail="Nie znaleziono filmu.")
    return {"video": video}


@app.post("/api/videos/{video_id}/enrich")
async def enrich_video(video_id: str) -> dict[str, Any]:
    with db.get_connection() as conn:
        existing = db.get_video(conn, video_id)
        settings = db.get_settings(conn)
    if not existing:
        raise HTTPException(status_code=404, detail="Nie znaleziono filmu.")

    enriched = await asyncio.to_thread(
        youtube_service.fetch_video_enrichment,
        video_id,
        settings.get("youtube_api_key", ""),
        True,
    )
    with db.get_connection() as conn:
        cid = enriched.get("channel_id") or existing.get("channel_id")
        ctitle = enriched.get("channel_title") or existing.get("channel_title")
        _ensure_channel_for_video(conn, channel_id=cid, channel_title=ctitle, default_tier="adhoc")
        updated = db.save_video_enrichment(
            conn,
            video_id,
            title=enriched.get("title"),
            channel_id=cid,
            channel_title=ctitle,
            published_at=enriched.get("published_at"),
            duration_sec=enriched.get("duration_sec"),
            description=enriched.get("description"),
            thumbnail_url=enriched.get("thumbnail_url"),
            chapters=enriched.get("chapters"),
            links=enriched.get("links"),
            transcript_text=enriched.get("transcript_text"),
            transcript_lang=enriched.get("transcript_lang"),
            comments=enriched.get("comments"),
            live_status=enriched.get("live_status") if enriched.get("live_status") is not None else db._UNSET,
            scheduled_start_at=enriched.get("scheduled_start_at") if enriched.get("live_status") is not None else db._UNSET,
        )
        rule_skipped_reason: str | None = None
        if cid and updated:
            ch = db.get_channel(conn, cid)
            cls_meta = recommender.classify_video_for_channel(updated, ch)
            db.update_video_classification(
                conn,
                video_id,
                series_name=cls_meta["series_name"],
                content_format=cls_meta["content_format"],
                video_folder=cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None,
            )
            ok, reason = recommender.evaluate_channel_rules(
                ch,
                title=updated.get("title"),
                duration_sec=updated.get("duration_sec"),
            )
            if not ok and updated.get("user_rating") is None and updated.get("status") in ("new", "to_watch"):
                updated = db.update_video_feedback(conn, video_id, status="skipped")
                rule_skipped_reason = reason
            else:
                updated = db.get_video(conn, video_id)
    return {"video": updated, "rule_skipped_reason": rule_skipped_reason}


@app.get("/api/videos/{video_id}/prompt-bundle")
def get_prompt_bundle(video_id: str) -> dict[str, Any]:
    with db.get_connection() as conn:
        video = db.get_video(conn, video_id)
        if not video:
            raise HTTPException(status_code=404, detail="Nie znaleziono filmu.")
        settings = db.get_settings(conn)
        rated = db.list_rated_videos(conn)
        embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
        emb_ids = [video_id, *[r["id"] for r in rated]]
        emb_map = db.get_video_embeddings(conn, embed_model, emb_ids)

    similar = recommender.find_similar_rated_videos(video, rated, top_k=5, embeddings=emb_map or None)
    prompt = llm_service.build_manual_prompt_bundle(
        video,
        settings.get("taste_profile") or "",
        similar,
        lang=settings.get("ui_language", "pl"),
    )
    return {"video_id": video_id, "prompt": prompt, "similar_used": similar}


@app.post("/api/videos/probe-upcoming")
async def probe_upcoming_videos(days: int = 4, limit: int = 35) -> dict[str, int]:
    """Probe recent undated/live videos to refresh upcoming start times."""
    return await _probe_recent_upcoming_videos(days=days, limit=limit)


@app.post("/api/videos/backfill-dates")
async def backfill_missing_published_dates(limit: int = 120, include_watched: bool = True) -> dict[str, int]:
    """Backfill missing published_at dates and durations from YouTube watch HTML."""
    capped = max(1, min(300, limit))
    status_clause = "" if include_watched else "AND status IN ('new', 'to_watch')"
    with db.get_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT id
            FROM videos
            WHERE (published_at IS NULL OR published_at = '') {status_clause}
            ORDER BY
                CASE WHEN status IN ('new', 'to_watch') THEN 0 ELSE 1 END ASC,
                CASE WHEN source = 'collab' THEN 0 ELSE 1 END ASC,
                created_at DESC
            LIMIT ?
            """,
            (capped,),
        ).fetchall()
    probe_ids = [r["id"] for r in rows]
    if not probe_ids:
        return {"checked": 0, "updated_dates": 0}

    probed = await youtube_service.probe_live_statuses_async(probe_ids, concurrency=12)
    updated_dates = 0
    with db.get_connection() as conn:
        for vid, meta in probed.items():
            pub = meta.get("published_at")
            ls = meta.get("live_status")
            fmt = "live" if ls in ("upcoming", "live") else None
            db.update_video_live_metadata(
                conn,
                vid,
                live_status=ls,
                scheduled_start_at=meta.get("scheduled_start_at"),
                duration_sec=meta.get("duration_sec"),
                content_format=fmt,
                published_at=pub,
            )
            if pub:
                updated_dates += 1
    return {"checked": len(probe_ids), "updated_dates": updated_dates}


@app.post("/api/videos/{video_id}/analyze")
async def analyze_video(video_id: str, force_enrich: bool = False) -> dict[str, Any]:
    with db.get_connection() as conn:
        video = db.get_video(conn, video_id)
        settings = db.get_settings(conn)
    if not video:
        raise HTTPException(status_code=404, detail="Nie znaleziono filmu.")

    if force_enrich or video.get("live_status") in ("upcoming", "live") or (not video.get("transcript_text") and not video.get("comments")):
        enriched = await asyncio.to_thread(
            youtube_service.fetch_video_enrichment,
            video_id,
            settings.get("youtube_api_key", ""),
            True,
        )
        with db.get_connection() as conn:
            cid = enriched.get("channel_id") or video.get("channel_id")
            ctitle = enriched.get("channel_title") or video.get("channel_title")
            _ensure_channel_for_video(conn, channel_id=cid, channel_title=ctitle, default_tier="adhoc")
            video = db.save_video_enrichment(
                conn,
                video_id,
                title=enriched.get("title"),
                channel_id=cid,
                channel_title=ctitle,
                published_at=enriched.get("published_at"),
                duration_sec=enriched.get("duration_sec"),
                description=enriched.get("description"),
                thumbnail_url=enriched.get("thumbnail_url"),
                chapters=enriched.get("chapters"),
                links=enriched.get("links"),
                transcript_text=enriched.get("transcript_text"),
                transcript_lang=enriched.get("transcript_lang"),
                comments=enriched.get("comments"),
                live_status=enriched.get("live_status") if enriched.get("live_status") is not None else db._UNSET,
                scheduled_start_at=enriched.get("scheduled_start_at") if enriched.get("live_status") is not None else db._UNSET,
            )
            if cid and video:
                ch = db.get_channel(conn, cid)
                cls_meta = recommender.classify_video_for_channel(video, ch)
                db.update_video_classification(
                    conn,
                    video_id,
                    series_name=cls_meta["series_name"],
                    content_format="live" if video.get("live_status") in ("upcoming", "live") else cls_meta["content_format"],
                    video_folder=cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None,
                )
                ok, reason = recommender.evaluate_channel_rules(
                    ch,
                    title=video.get("title"),
                    duration_sec=video.get("duration_sec"),
                )
                if not ok and video.get("user_rating") is None and video.get("status") in ("new", "to_watch"):
                    video = db.update_video_feedback(conn, video_id, status="skipped")
                    return {"mode": "rule_skipped", "reason": reason, "video": video, "similar_used": []}
                video = db.get_video(conn, video_id)

    if video and (video.get("live_status") == "upcoming" or (video.get("live_status") == "live" and not video.get("transcript_text"))):
        mode = "upcoming" if video.get("live_status") == "upcoming" else "live_now"
        return {
            "mode": mode,
            "scheduled_start_at": video.get("scheduled_start_at"),
            "message": _format_upcoming_notice(
                video.get("live_status") or "upcoming",
                video.get("scheduled_start_at"),
                settings.get("ui_language", "pl"),
            ),
            "video": video,
            "similar_used": [],
        }

    with db.get_connection() as conn:
        rated = db.list_rated_videos(conn)
        embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
        emb_ids = [video_id, *[r["id"] for r in rated]]
        emb_map = db.get_video_embeddings(conn, embed_model, emb_ids)
    similar = recommender.find_similar_rated_videos(video, rated, top_k=5, embeddings=emb_map or None)

    provider = (settings.get("llm_provider") or "ollama").strip().lower()
    if provider == "manual":
        prompt = llm_service.build_manual_prompt_bundle(
            video,
            settings.get("taste_profile") or "",
            similar,
            lang=settings.get("ui_language", "pl"),
        )
        return {
            "mode": "manual",
            "prompt": prompt,
            "video": video,
            "similar_used": similar,
        }

    try:
        analysis = await llm_service.analyze_video_with_ai(video, settings, similar)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Błąd analizy AI ({provider}): {exc}") from exc

    with db.get_connection() as conn:
        updated = db.save_video_analysis(conn, video_id, analysis, provider)
    return {"mode": provider, "video": updated, "similar_used": similar}


@app.post("/api/videos/{video_id}/import-analysis")
def import_manual_analysis(video_id: str, req: ImportAnalysisRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        existing = db.get_video(conn, video_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Nie znaleziono filmu.")

        try:
            if isinstance(req.analysis, str):
                raw_dict = llm_service._extract_json_object(req.analysis)
            else:
                raw_dict = req.analysis
            normalized = llm_service.normalize_analysis_payload(raw_dict)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Niepoprawny JSON analizy: {exc}") from exc

        updated = db.save_video_analysis(conn, video_id, normalized, "manual")
    return {"video": updated}


@app.patch("/api/videos/{video_id}/feedback")
def update_feedback(video_id: str, req: VideoFeedbackRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        updated = db.update_video_feedback(
            conn,
            video_id,
            status=req.status,
            user_rating=req.user_rating,
            clear_rating=req.clear_rating,
            priority_tag=req.priority_tag,
            clear_priority_tag=req.clear_priority_tag,
            user_note=req.user_note,
        )
    if not updated:
        raise HTTPException(status_code=404, detail="Nie znaleziono filmu.")
    return {"video": updated}


@app.post("/api/videos/prune-old")
def prune_old_videos(req: PruneOldVideosRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        deleted = db.prune_old_unrated_videos(conn, max_age_days=req.days)
    return {"deleted": deleted, "days": req.days}


@app.post("/api/videos/repair-placeholders")
async def repair_placeholder_videos(limit: int = Query(default=60, ge=1, le=200)) -> dict[str, Any]:
    """Fetch real titles & channels via public YouTube oEmbed for placeholder 'Film <id>' / 'LIVE' rows."""
    with db.get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, title, channel_id, channel_title, duration_sec, description
            FROM videos
            WHERE title LIKE 'Film %'
               OR title LIKE '%Now playing%'
               OR title GLOB '[0-9]*:[0-9][0-9]*'
               OR UPPER(TRIM(title)) IN ('LIVE', 'SHORTS', 'PREMIERE', 'PREMIERA', 'NA ŻYWO', 'WATCHED')
               OR channel_title IS NULL
               OR TRIM(channel_title) = ''
            ORDER BY CASE
                        WHEN status = 'to_watch' THEN 0
                        WHEN status = 'watched' AND user_rating IS NULL THEN 1
                        ELSE 2
                     END,
                     COALESCE(published_at, created_at) DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        all_channels = db.list_channels(conn)
        ch_by_id = {ch["id"]: ch for ch in all_channels}
        ch_by_title = {
            str(ch["title"]).strip().lower(): ch["id"]
            for ch in all_channels
            if ch.get("title")
        }

    targets = [dict(r) for r in rows]
    if not targets:
        return {"checked": 0, "repaired": 0, "linked_channels": 0}

    sem = asyncio.Semaphore(8)
    fetched: list[tuple[dict[str, Any], str | None, str | None]] = []

    async with httpx.AsyncClient(timeout=6.0) as client:
        async def _probe(row_dict: dict[str, Any]) -> None:
            vid = row_dict["id"]
            async with sem:
                try:
                    resp = await client.get(
                        "https://www.youtube.com/oembed",
                        params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
                    )
                    if resp.status_code == 200:
                        payload = resp.json()
                        t = (payload.get("title") or "").strip() or None
                        a = (payload.get("author_name") or "").strip() or None
                        fetched.append((row_dict, t, a))
                except Exception:
                    return

        await asyncio.gather(*(_probe(t) for t in targets))

    repaired = 0
    linked_channels = 0
    with db.get_connection() as conn:
        for row_dict, real_title, author_name in fetched:
            vid = row_dict["id"]
            resolved_cid = row_dict.get("channel_id")
            if not resolved_cid and author_name:
                resolved_cid = ch_by_title.get(author_name.lower())
                if resolved_cid:
                    linked_channels += 1
            cur_bad = youtube_service.is_corrupted_ext_title(row_dict.get("title"))
            new_title = real_title if (real_title and cur_bad) else row_dict.get("title")
            new_ch_title = row_dict.get("channel_title") or author_name
            conn.execute(
                """
                UPDATE videos
                SET title = COALESCE(NULLIF(?, ''), title),
                    channel_id = COALESCE(channel_id, ?),
                    channel_title = COALESCE(NULLIF(channel_title, ''), ?)
                WHERE id = ?
                """,
                (new_title, resolved_cid, new_ch_title, vid),
            )
            ch = ch_by_id.get(resolved_cid or "")
            cls_meta = recommender.classify_video_for_channel(
                {
                    "title": new_title,
                    "channel_title": new_ch_title,
                    "duration_sec": row_dict.get("duration_sec"),
                    "description": row_dict.get("description"),
                },
                ch,
            )
            db.update_video_classification(
                conn,
                vid,
                series_name=cls_meta["series_name"],
                content_format=cls_meta["content_format"],
                video_folder=cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None,
            )
            if real_title and cur_bad:
                repaired += 1

    return {"checked": len(targets), "repaired": repaired, "linked_channels": linked_channels}


# ---------------------------------------------------------------------------
# Daily Digests
# ---------------------------------------------------------------------------


@app.get("/api/digests")
def list_digests(limit: int = Query(default=30, ge=1, le=90)) -> dict[str, Any]:
    with db.get_connection() as conn:
        digests = db.list_daily_digests(conn, limit=limit)
    return {"digests": digests}


@app.get("/api/digests/{digest_date}")
def get_digest_detail(digest_date: str) -> dict[str, Any]:
    with db.get_connection() as conn:
        digest = db.get_daily_digest(conn, digest_date)
        if not digest:
            raise HTTPException(status_code=404, detail="Nie znaleziono digestu dla tego dnia.")
        live_videos: list[dict[str, Any]] = []
        for item in digest.get("top_videos") or []:
            vid = item.get("id")
            if not vid:
                continue
            v = db.get_video(conn, vid)
            if v:
                live_videos.append(v)
    return {"digest": digest, "videos": live_videos}


@app.post("/api/digests/generate")
async def generate_digest_now(req: DigestGenerateRequest) -> dict[str, Any]:
    digest = await _run_daily_digest(
        force=req.force,
        analyze_limit=req.analyze_limit,
        lookback_hours=req.lookback_hours,
        period=req.period,
        include_watched=req.include_watched,
    )
    with db.get_connection() as conn:
        live_videos = [
            v
            for item in (digest.get("top_videos") or [])
            if item.get("id") and (v := db.get_video(conn, item["id"])) is not None
        ]
    return {"digest": digest, "videos": live_videos}


@app.post("/api/automations/morning-routine")
async def run_morning_routine() -> dict[str, Any]:
    """1-click automation: RSS sync -> Smart Topics attach -> Daily Digest (including watched)."""
    rss_res: dict[str, Any] = {"channels_checked": 0, "added_new": 0, "smart_topics_attached": 0}
    with suppress(Exception):
        rss_res = await _run_rss_sync()
    with db.get_connection() as conn:
        extra_attached = _sync_all_smart_topics(conn)
        settings = db.get_settings(conn)
    include_watched = settings.get("digest_include_watched", "1") == "1"
    digest = await _run_daily_digest(force=True, period="day", include_watched=include_watched)
    with db.get_connection() as conn:
        live_videos = [
            v
            for item in (digest.get("top_videos") or [])
            if item.get("id") and (v := db.get_video(conn, item["id"])) is not None
        ]
    return {
        "rss": rss_res,
        "smart_topics_attached": (rss_res.get("smart_topics_attached") or 0) + extra_attached,
        "digest": digest,
        "videos": live_videos,
    }


# ---------------------------------------------------------------------------
# Chrome Extension Sync API
# ---------------------------------------------------------------------------


@app.get("/api/ext/video-state/{video_id}")
def ext_get_video_state(video_id: str) -> dict[str, Any]:
    vid = youtube_service.extract_video_id(video_id) or video_id
    with db.get_connection() as conn:
        v = db.get_video(conn, vid)
    if not v:
        return {"exists": False, "video_id": vid}
    an = v.get("ai_analysis") or {}
    return {
        "exists": True,
        "video_id": vid,
        "status": v.get("status"),
        "user_rating": v.get("user_rating"),
        "priority_tag": v.get("priority_tag"),
        "ai_verdict": an.get("verdict"),
        "fit_score": an.get("fit_score"),
    }


@app.post("/api/ext/watch-event")
def ext_watch_event(req: ExtWatchEventRequest) -> dict[str, Any]:
    if youtube_service.is_short_entry(req.url, req.title, req.duration_sec):
        return {"ok": True, "skipped_short": True, "video": None}
    vid = youtube_service.extract_video_id(req.video_id or req.url or "")
    if not vid:
        raise HTTPException(status_code=400, detail="Brak poprawnego video_id lub URL YouTube.")
    clean_url = f"https://www.youtube.com/watch?v={vid}"
    with db.get_connection() as conn:
        existing = db.get_video(conn, vid)
        cid = req.channel_id or (existing.get("channel_id") if existing else None)
        ctitle = req.channel_title or (existing.get("channel_title") if existing else None)
        if cid:
            _ensure_channel_for_video(conn, channel_id=cid, channel_title=ctitle, default_tier="adhoc")
        ch = db.get_channel(conn, cid) if cid else None
        cls_meta = recommender.classify_video_for_channel(
            {
                "title": (req.title or "").strip() or (existing.get("title") if existing else ""),
                "channel_title": ctitle,
                "duration_sec": req.duration_sec or (existing.get("duration_sec") if existing else None),
                "description": existing.get("description") if existing else "",
            },
            ch,
        )

        if existing is None:
            video = db.upsert_video(
                conn,
                video_id=vid,
                title=(req.title or "").strip() or f"Film {vid}",
                url=clean_url,
                channel_id=cid,
                channel_title=ctitle,
                duration_sec=req.duration_sec,
                source="chrome_ext",
                initial_status=req.status,
                initial_rating=req.user_rating,
                initial_priority_tag=req.priority_tag,
                initial_note=req.user_note,
                series_name=cls_meta["series_name"],
                content_format=cls_meta["content_format"],
                video_folder=cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None,
            )
        else:
            db.upsert_video(
                conn,
                video_id=vid,
                title=(req.title or "").strip() or existing["title"],
                url=clean_url,
                channel_id=cid,
                channel_title=ctitle,
                duration_sec=req.duration_sec,
                series_name=cls_meta["series_name"],
                content_format=cls_meta["content_format"],
                video_folder=cls_meta["video_folder"] if (ch and ch.get("is_mega_channel")) else None,
            )
            video = db.update_video_feedback(
                conn,
                vid,
                status=req.status,
                user_rating=req.user_rating,
                clear_rating=req.clear_rating,
                priority_tag=req.priority_tag,
                clear_priority_tag=req.clear_priority_tag,
                user_note=req.user_note,
            )
    return {"ok": True, "video": video}


@app.post("/api/ext/sync-history")
def ext_sync_history(req: ExtSyncHistoryRequest) -> dict[str, Any]:
    marked_watched = 0
    marked_to_watch = 0
    added_new = 0
    rated_updated = 0
    titles_repaired = 0
    norm_default = db.normalize_rating(req.default_rating)
    with db.get_connection() as conn:
        channel_by_title: dict[str, str] = {
            str(ch["title"]).strip().lower(): ch["id"]
            for ch in db.list_channels(conn)
            if ch.get("title")
        }
        existing_map: dict[str, tuple[str, str | None, str | None, str | None]] = {
            row["id"]: (row["status"], row["user_rating"], row["title"], row["channel_id"])
            for row in conn.execute("SELECT id, status, user_rating, title, channel_id FROM videos").fetchall()
        }
        for item in req.items:
            if youtube_service.is_short_entry(item.url, item.title, item.duration_sec):
                continue
            vid = youtube_service.extract_video_id(item.video_id or item.url or "")
            if not vid:
                continue

            clean_item_title = " ".join((item.title or "").split()).strip()
            valid_title = clean_item_title if not youtube_service.is_corrupted_ext_title(clean_item_title) else None
            resolved_cid = item.channel_id
            if not resolved_cid and item.channel_title:
                resolved_cid = channel_by_title.get(item.channel_title.strip().lower())

            if vid in existing_map:
                cur_status, cur_rating, cur_title, cur_cid = existing_map[vid]
                if (valid_title and youtube_service.is_corrupted_ext_title(cur_title)) or (resolved_cid and not cur_cid) or item.duration_sec:
                    new_title = valid_title if (valid_title and youtube_service.is_corrupted_ext_title(cur_title)) else cur_title
                    conn.execute(
                        """
                        UPDATE videos
                        SET title = ?,
                            channel_id = COALESCE(channel_id, ?),
                            channel_title = COALESCE(NULLIF(channel_title, ''), ?),
                            duration_sec = COALESCE(duration_sec, ?)
                        WHERE id = ?
                        """,
                        (new_title, resolved_cid, item.channel_title, item.duration_sec, vid),
                    )
                    if new_title != cur_title:
                        titles_repaired += 1
                    cur_title = new_title
                    cur_cid = cur_cid or resolved_cid

                if req.target_status == "watched":
                    if cur_status in ("new", "to_watch") or (norm_default and cur_status == "skipped"):
                        db.update_video_feedback(conn, vid, status="watched")
                        cur_status = "watched"
                        marked_watched += 1
                    if norm_default and (not req.only_if_unrated or cur_rating is None):
                        db.update_video_feedback(conn, vid, user_rating=norm_default)
                        cur_rating = norm_default
                        rated_updated += 1
                elif req.target_status == "to_watch":
                    if cur_status == "new":
                        db.update_video_feedback(conn, vid, status="to_watch")
                        cur_status = "to_watch"
                        marked_to_watch += 1
                existing_map[vid] = (cur_status, cur_rating, cur_title, cur_cid)
                continue

            if resolved_cid:
                _ensure_channel_for_video(
                    conn,
                    channel_id=resolved_cid,
                    channel_title=item.channel_title,
                    default_tier="adhoc",
                )
            init_rating = norm_default if req.target_status == "watched" else None
            final_title = valid_title or f"Film {vid}"
            cls_meta = recommender.classify_video_for_channel(
                {
                    "title": final_title,
                    "channel_title": item.channel_title,
                    "duration_sec": item.duration_sec,
                },
                None,
            )
            db.upsert_video(
                conn,
                video_id=vid,
                title=final_title,
                url=f"https://www.youtube.com/watch?v={vid}",
                channel_id=resolved_cid,
                channel_title=item.channel_title,
                duration_sec=item.duration_sec,
                source="chrome_ext",
                initial_status=req.target_status,
                initial_rating=init_rating,
                series_name=cls_meta["series_name"],
                content_format=cls_meta["content_format"],
            )
            existing_map[vid] = (req.target_status, init_rating, final_title, resolved_cid)
            added_new += 1
            if init_rating:
                rated_updated += 1
    return {
        "ok": True,
        "total_received": len(req.items),
        "marked_watched": marked_watched,
        "marked_to_watch": marked_to_watch,
        "added_new": added_new,
        "rated_updated": rated_updated,
        "titles_repaired": titles_repaired,
    }


# ---------------------------------------------------------------------------
# Topics & Collections
# ---------------------------------------------------------------------------


@app.get("/api/topics")
def get_topics() -> dict[str, Any]:
    with db.get_connection() as conn:
        topics = db.list_topics(conn)
    return {"topics": topics}


@app.get("/api/topics/suggestions")
def get_topic_suggestions() -> dict[str, Any]:
    with db.get_connection() as conn:
        existing_topics = db.list_topics(conn)
        videos = db.list_videos(conn, status="not_skipped", limit=600)
        rated = db.list_rated_videos(conn, limit=60)

    existing_names = {str(t.get("name") or "").strip().lower() for t in existing_topics}
    suggestions: list[dict[str, Any]] = []
    for preset in recommender.SMART_TOPIC_PRESETS:
        if preset["name"].strip().lower() in existing_names:
            continue
        cnt = len(recommender.match_videos_for_topic(preset, videos))
        suggestions.append({**preset, "matching_count": cnt})

    # Add dynamic tag-based ideas from user's 4-5★ videos
    tag_counts: dict[str, int] = {}
    for v in rated:
        if int(v.get("user_rating") or 0) < 4:
            continue
        for tg in (v.get("ai_analysis") or {}).get("topics_tags") or []:
            c = str(tg).strip()
            if len(c) >= 3:
                tag_counts[c] = tag_counts.get(c, 0) + 1
    existing_kw_blob = " ".join(s["keywords"].lower() for s in suggestions)
    for tag_name, _c in sorted(tag_counts.items(), key=lambda kv: kv[1], reverse=True):
        if tag_name.lower() in existing_names or tag_name.lower() in existing_kw_blob:
            continue
        dyn = {
            "name": tag_name.title(),
            "keywords": tag_name,
            "kind": "from_ratings",
            "description": f"Z Twoich wysokich ocen (4–5 ★) dla tagu #{tag_name}.",
        }
        cnt = len(recommender.match_videos_for_topic(dyn, videos))
        if cnt >= 1:
            suggestions.append({**dyn, "matching_count": cnt})
        if len(suggestions) >= 28:
            break

    suggestions.sort(key=lambda s: (0 if s.get("kind") == "core" else 1 if s.get("kind") == "from_ratings" else 2, -(s.get("matching_count") or 0)))
    return {"suggestions": suggestions}


@app.post("/api/topics/auto-sync")
def auto_sync_all_topics() -> dict[str, Any]:
    with db.get_connection() as conn:
        attached = _sync_all_smart_topics(conn)
        topics = db.list_topics(conn)
    return {"attached": attached, "topics": topics}


@app.post("/api/topics/{topic_id}/auto-attach")
def auto_attach_single_topic(topic_id: int) -> dict[str, Any]:
    with db.get_connection() as conn:
        if not db.get_topic(conn, topic_id):
            raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")
        attached = _sync_all_smart_topics(conn, topic_id=topic_id)
        topic = db.get_topic(conn, topic_id)
    return {"attached": attached, "topic": topic}


@app.post("/api/topics")
def create_topic(req: TopicCreateRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        try:
            topic = db.create_topic(
                conn,
                name=req.name,
                description=req.description,
                keywords=req.keywords,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Nie udało się utworzyć tematu: {exc}") from exc
    return {"topic": topic}


@app.get("/api/topics/{topic_id}")
def get_topic_detail(topic_id: int) -> dict[str, Any]:
    with db.get_connection() as conn:
        topic = db.get_topic(conn, topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")
    return {"topic": topic}


@app.patch("/api/topics/{topic_id}")
def patch_topic(topic_id: int, req: TopicUpdateRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        topic = db.update_topic(
            conn,
            topic_id,
            name=req.name,
            description=req.description,
            keywords=req.keywords,
        )
    if not topic:
        raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")
    return {"topic": topic}


@app.delete("/api/topics/{topic_id}")
def remove_topic(topic_id: int) -> dict[str, Any]:
    with db.get_connection() as conn:
        ok = db.delete_topic(conn, topic_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")
    return {"deleted": True}


@app.post("/api/topics/{topic_id}/videos")
async def attach_videos_to_topic(topic_id: int, req: TopicAttachVideosRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        topic = db.get_topic(conn, topic_id)
        if not topic:
            raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")
        for vid in req.video_ids:
            if db.get_video(conn, vid):
                db.attach_video_to_topic(conn, topic_id, vid)

    errors: list[dict[str, str]] = []
    for raw_url in req.urls:
        clean = raw_url.strip()
        if not clean:
            continue
        try:
            await _add_single_url_and_maybe_enrich(
                clean,
                source="manual",
                topic_id=topic_id,
                auto_enrich=req.auto_enrich,
            )
        except Exception as exc:
            errors.append({"url": clean, "error": str(exc)})

    with db.get_connection() as conn:
        updated_topic = db.get_topic(conn, topic_id)
    return {"topic": updated_topic, "errors": errors}


@app.delete("/api/topics/{topic_id}/videos/{video_id}")
def detach_video_from_topic(topic_id: int, video_id: str) -> dict[str, Any]:
    with db.get_connection() as conn:
        ok = db.detach_video_from_topic(conn, topic_id, video_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Nie znaleziono powiązania film-temat.")
    return {"detached": True}


@app.post("/api/topics/{topic_id}/discover")
async def discover_topic_videos(topic_id: int, req: TopicDiscoverRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        topic = db.get_topic(conn, topic_id)
        channels = db.list_channels(conn)
        settings = db.get_settings(conn)
    if not topic:
        raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")

    query = (req.query or topic.get("keywords") or topic.get("name") or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Podaj słowa kluczowe do wyszukania na YouTube.")

    existing_ids = {v["id"] for v in topic.get("videos", [])}
    excluded_cids = {
        c["id"] for c in channels if c.get("tier") in ("core", "muted") and c.get("id")
    } if req.exclude_subscribed else set()
    excluded_titles = {
        str(c.get("title") or "").strip().lower()
        for c in channels
        if c.get("tier") in ("core", "muted") and c.get("title")
    } if req.exclude_subscribed else set()

    candidates = await asyncio.to_thread(
        youtube_service.search_youtube_videos,
        query,
        max(req.max_results * 2, 16),
        None,
        req.time_filter,
        120,
    )
    q_tokens = set(recommender.tokenize(query))
    t_tokens = set(recommender.tokenize(settings.get("taste_profile") or ""))
    filtered: list[dict[str, Any]] = []
    slop_filtered = 0
    for c in candidates:
        vid = c.get("video_id")
        if not vid or vid in existing_ids:
            continue
        if youtube_service.is_short_entry(c.get("url"), c.get("title"), c.get("duration_sec")):
            continue
        cid = c.get("channel_id")
        ctitle_low = str(c.get("channel_title") or "").strip().lower()
        if req.exclude_subscribed and ((cid and cid in excluded_cids) or (ctitle_low and ctitle_low in excluded_titles)):
            continue
        if req.filter_slop:
            bad, _ = recommender.is_slop_or_drama(c.get("title"), c.get("channel_title"))
            if bad:
                slop_filtered += 1
                continue
        item = dict(c)
        item["fit_popularity_score"] = recommender.score_outside_candidate(c, q_tokens, t_tokens)
        filtered.append(item)

    filtered.sort(key=lambda x: x.get("fit_popularity_score") or 0, reverse=True)
    return {"query": query, "candidates": filtered[: req.max_results], "slop_filtered_count": slop_filtered}


@app.post("/api/topics/{topic_id}/compare")
async def compare_topic(topic_id: int) -> dict[str, Any]:
    with db.get_connection() as conn:
        topic = db.get_topic(conn, topic_id)
        settings = db.get_settings(conn)
    if not topic:
        raise HTTPException(status_code=404, detail="Nie znaleziono tematu.")

    try:
        result = await llm_service.compare_topic_videos(topic, topic.get("videos") or [], settings)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if result.get("markdown"):
        with db.get_connection() as conn:
            db.update_topic(conn, topic_id, comparison_md=result["markdown"])

    return result


# ---------------------------------------------------------------------------
# Folders & Collections + Outside-Subscriptions Discovery
# ---------------------------------------------------------------------------


@app.get("/api/folders")
def list_folders_summary() -> dict[str, Any]:
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        hide_shorts = settings.get("hide_shorts", "1") == "1"
        channels = db.list_channels(conn)
        custom_folders = db.list_custom_folders(conn)
        videos = db.list_videos(conn, limit=1000, include_muted=False, hide_shorts=hide_shorts)

    ch_map = {c["id"]: c for c in channels}
    folder_channels: dict[str, list[dict[str, Any]]] = {f: [] for f in recommender.DEFAULT_FOLDERS}
    for c in channels:
        if c.get("tier") == "muted":
            continue
        fname = (c.get("folder") or "").strip() or "Bez folderu"
        folder_channels.setdefault(fname, []).append(c)

    folder_videos: dict[str, list[dict[str, Any]]] = {k: [] for k in folder_channels}
    for v in videos:
        cid = v.get("channel_id")
        ch = ch_map.get(cid) if cid else None
        fname = (
            (v.get("effective_folder") or v.get("video_folder") or (ch or {}).get("folder") or v.get("channel_folder") or "")
            .strip()
            or "Bez folderu"
        )
        folder_videos.setdefault(fname, []).append(v)

    ordered_names = list(recommender.DEFAULT_FOLDERS) + sorted(
        k for k in folder_channels if k not in recommender.DEFAULT_FOLDERS and k != "Bez folderu"
    )
    if folder_channels.get("Bez folderu") or folder_videos.get("Bez folderu"):
        ordered_names.append("Bez folderu")

    items: list[dict[str, Any]] = []
    for name in ordered_names:
        vids = folder_videos.get(name, [])
        chs = folder_channels.get(name, [])
        active_vids = [v for v in vids if v.get("status") in ("new", "to_watch")]
        rated_vids = [v for v in vids if v.get("user_rating") is not None]
        thumbs: list[dict[str, str]] = []
        for v in (active_vids or vids)[:4]:
            if v.get("thumbnail_url"):
                thumbs.append(
                    {
                        "video_id": v["id"],
                        "title": v.get("title") or "",
                        "thumbnail_url": v["thumbnail_url"],
                    }
                )
        items.append(
            {
                "name": name,
                "key": "__none__" if name == "Bez folderu" else name,
                "channel_count": len(chs),
                "video_count": len(vids),
                "active_count": len(active_vids),
                "rated_count": len(rated_vids),
                "channels_preview": [c["title"] for c in chs[:6]],
                "preview_thumbnails": thumbs,
            }
        )
    available_folders = list(recommender.DEFAULT_FOLDERS) + [
        f for f in custom_folders if f not in recommender.DEFAULT_FOLDERS
    ]
    return {"folders": items, "available_folders": available_folders}


@app.get("/api/folders/{folder_name}/videos")
def get_folder_videos(
    folder_name: str,
    status: str = "active",
    limit: int = Query(default=120, ge=1, le=300),
) -> dict[str, Any]:
    filter_folder = "none" if folder_name in ("__none__", "Bez folderu") else folder_name
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        hide_shorts = settings.get("hide_shorts", "1") == "1"
        videos = db.list_videos(
            conn,
            status=status,
            folder=filter_folder,
            limit=limit,
            hide_shorts=hide_shorts,
        )
        recent_all = db.list_videos(conn, limit=250, hide_shorts=hide_shorts)
        embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
        emb_map = db.get_video_embeddings(conn, embed_model, [v["id"] for v in recent_all])

    clusters = recommender.build_topic_clusters(recent_all, days=14, embeddings=emb_map or None)
    cluster_by_video: dict[str, dict[str, Any]] = {}
    for cl in clusters:
        for cv in cl.get("videos") or []:
            cluster_by_video[cv["id"]] = {
                "label": cl["label"],
                "channel_count": cl["channel_count"],
                "video_count": cl["video_count"],
                "other_channels": [
                    x.get("channel_title")
                    for x in (cl.get("videos") or [])
                    if x.get("id") != cv["id"] and x.get("channel_title")
                ][:3],
            }

    for v in videos:
        v["cluster_info"] = cluster_by_video.get(v["id"])

    ranked_for_nb = sorted(
        videos,
        key=lambda v: (
            1 if v.get("status") in ("new", "to_watch") else 0,
            int(v.get("user_rating") or 0),
            (v.get("ai_analysis") or {}).get("fit_score") or 0,
            v.get("published_at") or v.get("created_at") or "",
        ),
        reverse=True,
    )
    top5_urls = [v["url"] for v in ranked_for_nb[:5] if v.get("url")]

    return {
        "folder": "Bez folderu" if filter_folder == "none" else folder_name,
        "videos": videos,
        "count": len(videos),
        "top5_urls": top5_urls,
    }


def _shorten_search_query(raw: str) -> str:
    """Keep discovery queries concise (2-4 meaningful words) for better YouTube hits."""
    cleaned = re.sub(r"[^a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ0-9\s\-]", " ", raw or "")
    words = [w for w in cleaned.split() if len(w) >= 2]
    return " ".join(words[:4]).strip()


@app.post("/api/discover/dismiss")
def dismiss_outside_discovery(req: DiscoveryDismissRequest) -> dict[str, Any]:
    vid = youtube_service.extract_video_id(req.video_id) or req.video_id.strip()
    with db.get_connection() as conn:
        db.dismiss_discovery(conn, vid)
    return {"ok": True, "video_id": vid}


@app.post("/api/discover/outside-subs")
async def discover_outside_subscriptions(req: OutsideDiscoverRequest) -> dict[str, Any]:
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        channels = db.list_channels(conn)
        existing_ids = {row["id"] for row in conn.execute("SELECT id FROM videos").fetchall()}
        excluded_seen_ids = db.get_excluded_discovery_ids(conn, shown_days=7) if req.exclude_seen else set()
        rated = db.list_rated_videos(conn, limit=30)
        topics = db.list_topics(conn)
        topic = db.get_topic(conn, req.topic_id) if req.topic_id is not None else None

    excluded_cids = {
        c["id"] for c in channels if c.get("tier") in ("core", "muted") and c.get("id")
    }
    excluded_titles = {
        str(c.get("title") or "").strip().lower()
        for c in channels
        if c.get("tier") in ("core", "muted") and c.get("title")
    }

    query_pool: list[str] = []
    seen_q_low: set[str] = set()

    def _add_query_phrase(raw_phrase: str) -> None:
        short = _shorten_search_query(raw_phrase)
        if len(short) >= 3 and short.lower() not in seen_q_low:
            seen_q_low.add(short.lower())
            query_pool.append(short)

    if (req.interests or "").strip():
        for part in re.split(r"[,;\n]+", str(req.interests)):
            _add_query_phrase(part)
    elif topic:
        for part in re.split(r"[,;\n]+", str(topic.get("keywords") or topic.get("name") or "")):
            _add_query_phrase(part)
    else:
        for part in re.split(r"[,;\n]+", str(settings.get("discovery_interests") or "")):
            _add_query_phrase(part)
        for tp in topics:
            for part in re.split(r"[,;\n]+", str(tp.get("keywords") or tp.get("name") or "")):
                _add_query_phrase(part)
                break
        tag_counts: dict[str, int] = {}
        for v in rated:
            if int(v.get("user_rating") or 0) < 4:
                continue
            for t in (v.get("ai_analysis") or {}).get("topics_tags") or []:
                clean_t = str(t).strip()
                if len(clean_t) >= 3:
                    tag_counts[clean_t] = tag_counts.get(clean_t, 0) + 1
        for tag_name, _cnt in sorted(tag_counts.items(), key=lambda kv: kv[1], reverse=True):
            _add_query_phrase(tag_name)
        for fallback_q in (
            "bitcoin makro analiza",
            "długowieczność badania kliniczne",
            "lokalne llm ai",
            "geopolityka analiza",
            "hipertrofia trening nauka",
        ):
            _add_query_phrase(fallback_q)

    if not query_pool:
        raise HTTPException(
            status_code=400,
            detail="Podaj tematy do odkrywania lub odśwież Profil Gustu w Ustawieniach, aby wygenerować zapytania.",
        )

    if req.rotate and len(query_pool) > 6:
        queries = random.sample(query_pool, 6)
    else:
        queries = query_pool[:6]

    per_query = max(8, min(18, (req.max_results // max(1, len(queries))) + 8))
    all_candidates: list[dict[str, Any]] = []
    seen_vids: set[str] = set()
    slop_filtered = 0
    seen_filtered = 0
    taste_tokens = set(recommender.tokenize(settings.get("taste_profile") or ""))
    for q in queries:
        hits = await asyncio.to_thread(
            youtube_service.search_youtube_videos,
            q,
            per_query,
            None,
            req.time_filter,
            120,
        )
        q_tokens = set(recommender.tokenize(q))
        for h in hits:
            vid = h.get("video_id")
            if not vid or vid in existing_ids or vid in seen_vids:
                continue
            if vid in excluded_seen_ids:
                seen_filtered += 1
                continue
            cid = h.get("channel_id")
            ctitle_low = str(h.get("channel_title") or "").strip().lower()
            if (cid and cid in excluded_cids) or (ctitle_low and ctitle_low in excluded_titles):
                continue
            if youtube_service.is_short_entry(h.get("url"), h.get("title"), h.get("duration_sec")):
                continue
            if req.filter_slop:
                bad, _ = recommender.is_slop_or_drama(h.get("title"), h.get("channel_title"))
                if bad:
                    slop_filtered += 1
                    continue
            seen_vids.add(vid)
            item = dict(h)
            item["matched_query"] = q
            item["fit_popularity_score"] = recommender.score_outside_candidate(h, q_tokens, taste_tokens)
            all_candidates.append(item)

    if req.sort_mode == "popular_fit":
        all_candidates.sort(key=lambda c: c.get("fit_popularity_score") or 0, reverse=True)

    selected = all_candidates[: req.max_results]
    if selected:
        with db.get_connection() as conn:
            db.record_seen_discoveries(
                conn,
                [str(c["video_id"]) for c in selected if c.get("video_id")],
                status="shown",
                query=", ".join(queries),
            )

    return {
        "queries": queries,
        "candidates": selected,
        "excluded_channels_count": len(excluded_cids),
        "slop_filtered_count": slop_filtered,
        "seen_filtered_count": seen_filtered,
    }


# ---------------------------------------------------------------------------
# Collab Radar
# ---------------------------------------------------------------------------


@app.post("/api/collabs/scan")
async def scan_collabs(req: CollabScanRequest) -> dict[str, Any]:
    res = await _run_collab_scan(
        channel_id=req.channel_id,
        max_results_per_channel=req.max_results_per_channel,
        time_filter=req.time_filter,
    )
    if res["channels_scanned"] == 0:
        raise HTTPException(
            status_code=400,
            detail="Brak kanałów z włączonym Radarem Collabów. Włącz śledzenie dla wybranych autorów.",
        )
    return res


# ---------------------------------------------------------------------------
# Settings & Taste Profile
# ---------------------------------------------------------------------------


@app.get("/api/settings")
def get_app_settings() -> dict[str, Any]:
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
    return {"settings": settings}


@app.put("/api/settings")
def put_app_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
    updates = {k: v for k, v in req.model_dump().items() if v is not None}
    if "ollama_base_url" in updates:
        try:
            updates["ollama_base_url"] = llm_service.validate_ollama_base_url(updates["ollama_base_url"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "allowed_extension_id" in updates:
        ext_id = str(updates["allowed_extension_id"]).strip().lower()
        if ext_id and not re.match(r"^[a-z]{32}$", ext_id):
            raise HTTPException(status_code=400, detail="ID wtyczki Chrome musi mieć dokładnie 32 małe litery a-z.")
        updates["allowed_extension_id"] = ext_id
    with db.get_connection() as conn:
        updated = db.update_settings(conn, updates)
    return {"settings": updated}


@app.post("/api/settings/test-llm")
async def test_llm() -> dict[str, Any]:
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
    try:
        result = await llm_service.test_llm_connection(settings)
        return result
    except Exception as exc:
        return {
            "ok": False,
            "provider": settings.get("llm_provider"),
            "message": f"Błąd połączenia: {exc}",
            "models": [],
        }


@app.post("/api/settings/refresh-taste-profile")
async def refresh_taste_profile() -> dict[str, Any]:
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        rated = db.list_rated_videos(conn, limit=45)
    try:
        res = await llm_service.synthesize_taste_profile(
            settings.get("taste_profile") or "",
            rated,
            settings,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    updates: dict[str, str] = {}
    if res.get("taste_profile"):
        updates["taste_profile"] = res["taste_profile"]
        updates["taste_profile_updated_at"] = db.utc_now_iso()
    if res.get("discovery_interests"):
        updates["discovery_interests"] = res["discovery_interests"]
    if updates:
        with db.get_connection() as conn:
            db.update_settings(conn, updates)

    return res


# ---------------------------------------------------------------------------
# Embeddings & Semantic Search Indexing
# ---------------------------------------------------------------------------


@app.get("/api/embeddings/status")
def get_embeddings_status() -> dict[str, Any]:
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
        stats = db.get_embedding_stats(conn, embed_model)
    return {"ok": True, **stats}


@app.post("/api/embeddings/reindex")
async def reindex_embeddings(
    limit: int = Query(default=500, ge=1, le=2000),
    force: bool = False,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    with db.get_connection() as conn:
        settings = db.get_settings(conn)
        base_url = (settings.get("ollama_base_url") or "http://localhost:11434").strip()
        embed_model = (settings.get("ollama_embed_model") or llm_service.DEFAULT_OLLAMA_EMBED_MODEL).strip()
        videos = db.list_videos(conn, limit=limit)
        existing = db.get_video_embeddings(conn, embed_model, [v["id"] for v in videos])

    to_index: list[tuple[str, str, str]] = []
    skipped = 0
    for v in videos:
        doc, src_hash = recommender.build_embedding_document(v)
        prev = existing.get(v["id"])
        if not force and prev and prev.get("source_hash") == src_hash:
            skipped += 1
            continue
        to_index.append((v["id"], doc, src_hash))

    indexed = 0
    if to_index:
        try:
            vectors = await llm_service.embed_texts_ollama(
                base_url,
                embed_model,
                [item[1] for item in to_index],
                batch_size=16,
                keep_alive="60s",
            )
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Błąd indeksowania embeddingów ({embed_model}): {exc}",
            ) from exc

        with db.get_connection() as conn:
            for (vid, _doc, src_hash), vec in zip(to_index, vectors):
                db.upsert_video_embedding(conn, vid, embed_model, src_hash, vec)
                indexed += 1

    with db.get_connection() as conn:
        stats = db.get_embedding_stats(conn, embed_model)

    return {
        "ok": True,
        "model": embed_model,
        "indexed": indexed,
        "skipped": skipped,
        "total_indexed": stats["indexed_count"],
        "total_videos": stats["total_videos"],
        "duration_sec": round(time.perf_counter() - t0, 2),
    }
