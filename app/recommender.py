"""Pure-Python taste matching, channel reputation, and topic clustering."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

TOKEN_RE = re.compile(r"[a-zA-ZąćęłńóśźżĄĆĘŁŃÓŚŹŻ0-9]{2,}")

STOP_WORDS = {
    # Polish
    "oraz", "albo", "ale", "czy", "jak", "jaki", "jaka", "jakie", "jest", "są", "być",
    "to", "ta", "te", "ten", "tym", "tego", "tej", "dla", "bez", "pod", "nad", "przy",
    "przez", "przed", "po", "od", "do", "na", "za", "ze", "we", "nie", "tak", "już",
    "tylko", "może", "bardzo", "kiedy", "gdzie", "dlaczego", "który", "która", "które",
    "się", "co", "coś", "film", "odcinek", "kanał", "wideo", "youtube",
    # English
    "the", "and", "for", "with", "that", "this", "from", "into", "about", "your",
    "you", "are", "was", "were", "have", "has", "had", "how", "why", "what", "when",
    "where", "which", "who", "will", "can", "not", "but", "all", "out", "use", "using",
    "video", "watch", "part", "episode", "new", "best", "top", "2024", "2025", "2026",
}


def tokenize(text: str) -> list[str]:
    """Extract normalized tokens while preserving Polish diacritics."""
    tokens = [t.lower() for t in TOKEN_RE.findall(text or "")]
    return [t for t in tokens if t not in STOP_WORDS and len(t) >= 2]


def _video_feature_tokens(video: dict[str, Any]) -> Counter[str]:
    title = str(video.get("title") or "")
    channel = str(video.get("channel_title") or "")
    desc = str(video.get("description") or "")[:400]
    analysis = video.get("ai_analysis") or {}
    tags = " ".join(str(t) for t in (analysis.get("topics_tags") or []))

    weighted_text = " ".join([title, title, title, tags, tags, channel, desc])
    return Counter(tokenize(weighted_text))


def _cosine_tfidf(
    vec_a: Counter[str],
    vec_b: Counter[str],
    idf: dict[str, float],
) -> float:
    if not vec_a or not vec_b:
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for term, cnt in vec_a.items():
        w = cnt * idf.get(term, 1.0)
        norm_a += w * w
        if term in vec_b:
            dot += w * (vec_b[term] * idf.get(term, 1.0))
    for term, cnt in vec_b.items():
        w = cnt * idf.get(term, 1.0)
        norm_b += w * w
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def build_embedding_document(video: dict[str, Any]) -> tuple[str, str]:
    """Build deterministic text representation for embedding and its SHA-1 source hash."""
    analysis = video.get("ai_analysis") or {}
    tags = ", ".join(str(t).strip() for t in (analysis.get("topics_tags") or []) if str(t).strip())
    bullets = " | ".join(str(b).strip() for b in (analysis.get("bullets") or [])[:5] if str(b).strip())
    parts: list[str] = []
    if video.get("title"):
        parts.append(f"Tytuł: {str(video['title']).strip()}")
    if video.get("channel_title"):
        parts.append(f"Kanał: {str(video['channel_title']).strip()}")
    if tags:
        parts.append(f"Tagi: {tags}")
    if analysis.get("one_liner"):
        parts.append(f"Sedno: {str(analysis['one_liner']).strip()}")
    if bullets:
        parts.append(f"Wnioski: {bullets}")
    if video.get("description"):
        parts.append(f"Opis: {str(video['description']).strip()[:500]}")
    if not analysis and video.get("transcript_text"):
        parts.append(f"Transkrypcja: {str(video['transcript_text']).strip()[:700]}")

    doc = "\n".join(parts)[:2000].strip() or str(video.get("id") or "")
    source_hash = hashlib.sha1(doc.encode("utf-8")).hexdigest()
    return doc, source_hash


def cosine_similarity_dense(vec_a: list[float] | None, vec_b: list[float] | None) -> float:
    """Compute cosine similarity between two dense float vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_a) * math.sqrt(norm_b))


def _extract_vec(entry: Any) -> list[float] | None:
    if entry is None:
        return None
    if isinstance(entry, dict):
        vec = entry.get("vector")
        return vec if isinstance(vec, list) else None
    if isinstance(entry, list):
        return entry
    return None


def find_similar_rated_videos(
    target_video: dict[str, Any],
    rated_videos: list[dict[str, Any]],
    top_k: int = 5,
    embeddings: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return top_k previously rated/marked videos most similar to target_video (hybrid dense + TF-IDF)."""
    target_id = target_video.get("id")
    candidates = [v for v in rated_videos if v.get("id") != target_id]
    if not candidates:
        return []

    target_tf = _video_feature_tokens(target_video)
    cand_tfs = [_video_feature_tokens(v) for v in candidates]

    doc_freq: Counter[str] = Counter()
    for tf in [target_tf, *cand_tfs]:
        for term in tf:
            doc_freq[term] += 1

    n_docs = len(candidates) + 1
    idf = {term: math.log((1 + n_docs) / (1 + df)) + 1.0 for term, df in doc_freq.items()}

    target_vec = _extract_vec(embeddings.get(str(target_id))) if embeddings and target_id else None

    scored: list[tuple[float, dict[str, Any]]] = []
    for cand, tf in zip(candidates, cand_tfs):
        tfidf_sim = _cosine_tfidf(target_tf, tf, idf)
        cand_vec = _extract_vec(embeddings.get(str(cand.get("id")))) if embeddings else None
        if target_vec and cand_vec:
            dense_sim = max(0.0, cosine_similarity_dense(target_vec, cand_vec))
            sim = 0.72 * dense_sim + 0.28 * tfidf_sim
        else:
            sim = tfidf_sim

        if cand.get("channel_id") and cand.get("channel_id") == target_video.get("channel_id"):
            sim += 0.08
        if sim > 0.03:
            scored.append((sim, cand))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    result: list[dict[str, Any]] = []
    for sim, cand in scored[:top_k]:
        result.append(
            {
                "id": cand.get("id"),
                "title": cand.get("title"),
                "channel_title": cand.get("channel_title"),
                "user_rating": cand.get("user_rating"),
                "priority_tag": cand.get("priority_tag"),
                "status": cand.get("status"),
                "user_note": cand.get("user_note") or "",
                "similarity": round(sim, 3),
            }
        )
    return result


def _rating_to_int(val: Any) -> int | None:
    if val is None:
        return None
    raw = str(val).strip().lower()
    mapping = {"5": 5, "up": 5, "4": 4, "3": 3, "neutral": 3, "2": 2, "1": 1, "down": 1}
    return mapping.get(raw)


_SERIES_NOISE = {
    "live", "shorts", "nowy odcinek", "na żywo", "watched", "now playing",
    "official video", "trailer", "zwiastun", "zapowiedź", "teaser", "clip",
}
_PIPE_SERIES_SPLIT_RE = re.compile(r"\s*\|\s*")
_COLON_SERIES_RE = re.compile(
    r"^([A-ZĄĆĘŁŃÓŚŹŻ0-9][A-ZĄĆĘŁŃÓŚŹŻa-ząćęłńóśźż0-9 '&+\-]{2,36}?)(?:\s*#\d+|\s+odc\.?\s*\d+)?\s*[:\-–—]\s+.+"
)
_DASH_CAPS_SERIES_RE = re.compile(
    r"\s[-–—]\s+([A-ZĄĆĘŁŃÓŚŹŻ0-9][A-ZĄĆĘŁŃÓŚŹŻ0-9 '&+\-]{4,36})$"
)
_LIVE_TITLE_RE = re.compile(
    r"(?:\blive\b|na\s+żywo|\bstream\b|transmisj|poranne\s+rozmowy|\bporanek\b|godzina\s+zero|dziennikarskie\s+zero|studio\s+meczowe|studio\s+pomeczowe)",
    re.IGNORECASE,
)
_PODCAST_TITLE_RE = re.compile(
    r"(?:\bpodcast\b|\brozmow[ay]\b|\bwywiad\b|\bdebata\b|\bdyskusj[ae]\b|\bpanel\b|\bq\s*&\s*a\b|\bama\b)",
    re.IGNORECASE,
)


def extract_series_name(title: str | None, channel_title: str | None = None) -> str | None:
    """Detect recurring series markers like '| RYNKI OD ZERA' or 'GODZINA ZERO #223: ...'."""
    t = " ".join(str(title or "").split()).strip()
    if not t or len(t) < 6:
        return None
    ch_low = (channel_title or "").strip().lower()
    candidate: str | None = None

    # 1. Pipe suffix: "... | RYNKI OD ZERA"
    if "|" in t:
        parts = [p.strip() for p in _PIPE_SERIES_SPLIT_RE.split(t) if p.strip()]
        if len(parts) >= 2:
            tail = parts[-1]
            tail_clean = re.sub(r"\s*#\d+$", "", tail).strip()
            if 3 <= len(tail_clean) <= 44 and not tail_clean.isdigit() and tail_clean.lower() != ch_low:
                candidate = tail_clean

    # 2. Numbered or uppercase prefix: "GODZINA ZERO #223: ..." or "LIGA OD KUCHNI: ..."
    if not candidate:
        m = _COLON_SERIES_RE.match(t)
        if m:
            prefix = m.group(1).strip()
            words = prefix.split()
            letters = [c for c in prefix if c.isalpha()]
            upper_ratio = (sum(1 for c in letters if c.isupper()) / len(letters)) if letters else 0.0
            has_num = "#" in t[: len(prefix) + 8]
            if 1 <= len(words) <= 5 and (upper_ratio >= 0.7 or has_num) and prefix.lower() != ch_low:
                candidate = prefix

    # 3. All-caps dash suffix: "... - PORANNE ROZMOWY ZERO"
    if not candidate:
        m = _DASH_CAPS_SERIES_RE.search(t)
        if m:
            tail = m.group(1).strip()
            letters = [c for c in tail if c.isalpha()]
            if letters and all(c.isupper() for c in letters) and tail.lower() != ch_low:
                candidate = tail

    if not candidate:
        return None
    cleaned = re.sub(r"\s*(?:#\d+|odc\.?\s*\d+)$", "", candidate, flags=re.IGNORECASE).strip(" -–—:|")
    if len(cleaned) < 3 or len(cleaned) > 42 or cleaned.lower() in _SERIES_NOISE or cleaned.lower() == ch_low:
        return None
    return cleaned


def detect_content_format(
    title: str | None,
    channel_title: str | None = None,
    duration_sec: int | None = None,
) -> str:
    """Classify video format as 'live', 'podcast', 'short_vod', or 'vod'."""
    t = str(title or "")
    ch_low = str(channel_title or "").strip().lower()
    dur = int(duration_sec) if duration_sec else 0
    if _LIVE_TITLE_RE.search(t):
        return "live"
    if ch_low.endswith("live") and dur >= 3600:
        return "live"
    if dur >= 7200 and not _PODCAST_TITLE_RE.search(t):
        return "live"
    if _PODCAST_TITLE_RE.search(t) or dur >= 3300:
        return "podcast"
    if 0 < dur <= 900:
        return "short_vod"
    return "vod"


def classify_video_for_channel(
    video: dict[str, Any],
    channel: dict[str, Any] | None,
) -> dict[str, str | None]:
    """Compute series_name, content_format, and (for mega-channels) per-video folder."""
    title = str(video.get("title") or "")
    ch_title = str(video.get("channel_title") or (channel or {}).get("title") or "")
    dur = video.get("duration_sec")
    desc = str(video.get("description") or "")[:400]

    series_name = extract_series_name(title, ch_title)
    content_format = detect_content_format(title, ch_title, dur)
    video_folder: str | None = None
    if channel and channel.get("is_mega_channel"):
        video_folder = suggest_folder_for_channel(None, [title, title, desc])
    return {
        "series_name": series_name,
        "content_format": content_format,
        "video_folder": video_folder,
    }


def compute_channel_reputation(
    channels: list[dict[str, Any]],
    videos: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute per-channel engagement/reputation scores, 7d/30d stats, series, and time verdicts."""
    now_utc = datetime.now(timezone.utc)
    cutoff_7d = now_utc - timedelta(days=7)
    cutoff_30d = now_utc - timedelta(days=30)

    by_channel: dict[str, list[dict[str, Any]]] = {}
    for v in videos:
        cid = v.get("channel_id")
        if cid:
            by_channel.setdefault(cid, []).append(v)

    rating_weights = {5: 18.0, 4: 10.0, 3: 2.0, 2: -10.0, 1: -18.0}

    enriched: list[dict[str, Any]] = []
    for ch in channels:
        cid = ch["id"]
        ch_videos = by_channel.get(cid, [])
        total = len(ch_videos)
        numeric_ratings = [r for r in (_rating_to_int(v.get("user_rating")) for v in ch_videos) if r is not None]
        up_count = sum(1 for r in numeric_ratings if r >= 4)
        neutral_count = sum(1 for r in numeric_ratings if r == 3)
        down_count = sum(1 for r in numeric_ratings if r <= 2)
        rated_count = len(numeric_ratings)
        avg_rating = round(sum(numeric_ratings) / len(numeric_ratings), 1) if numeric_ratings else None

        watched_count = sum(1 for v in ch_videos if v.get("status") == "watched")
        summary_read_count = sum(1 for v in ch_videos if v.get("status") == "summary_read")
        skipped_count = sum(1 for v in ch_videos if v.get("status") == "skipped")
        scrolled_past_videos = sum(
            1
            for v in ch_videos
            if v.get("status") == "new" and int(v.get("seen_impressions") or 0) >= 1
        )
        total_impressions = sum(
            int(v.get("seen_impressions") or 0)
            for v in ch_videos
            if v.get("status") == "new"
        )

        # Strict real published_at analytics (never fallback to bulk-import created_at)
        videos_7d = 0
        videos_30d = 0
        recent_watched_30d = 0
        max_pub_dt: datetime | None = None
        series_counts: Counter[str] = Counter()
        for v in ch_videos:
            pub_raw = v.get("published_at")
            if pub_raw:
                pub_dt = _parse_iso_dt(pub_raw)
                if pub_dt is not None:
                    if pub_dt >= cutoff_7d:
                        videos_7d += 1
                    if pub_dt >= cutoff_30d:
                        videos_30d += 1
                        if v.get("status") in ("watched", "summary_read"):
                            recent_watched_30d += 1
                    if max_pub_dt is None or pub_dt > max_pub_dt:
                        max_pub_dt = pub_dt
            sname = v.get("series_name") or extract_series_name(v.get("title"), ch.get("title"))
            if sname:
                series_counts[sname] += 1

        last_published_at = max_pub_dt.replace(microsecond=0).isoformat() if max_pub_dt else None
        days_since_last_video = max(0, (now_utc - max_pub_dt).days) if max_pub_dt else None
        watch_rate_pct = round(100 * (watched_count + summary_read_count) / total) if total > 0 else None
        detected_series = [
            {"name": name, "count": cnt}
            for name, cnt in series_counts.most_common(8)
            if cnt >= 2
        ]

        fit_scores = [
            float((v.get("ai_analysis") or {}).get("fit_score"))
            for v in ch_videos
            if (v.get("ai_analysis") or {}).get("fit_score") is not None
        ]
        avg_ai_fit = round(sum(fit_scores) / len(fit_scores), 1) if fit_scores else None

        # Reputation score (0-100), starts neutral at 50 when no feedback yet
        score = 50.0
        for r in numeric_ratings:
            score += rating_weights.get(r, 0.0)
        score += watched_count * 6.0
        score += summary_read_count * 3.0
        score -= skipped_count * 6.0
        if avg_ai_fit is not None:
            score += (avg_ai_fit - 5.5) * 2.5
        reputation_score = int(max(0, min(100, round(score))))

        tier = ch.get("tier") or "core"
        days_on_trial: int | None = None
        if tier == "watchlist":
            trial_dt = _parse_iso_dt(ch.get("trial_started_at") or ch.get("created_at"))
            if trial_dt is not None:
                days_on_trial = max(0, (now_utc - trial_dt).days)

        is_mega_effective = bool(ch.get("is_mega_channel")) or videos_30d >= 15

        time_verdict = "ok"
        time_verdict_label = "✅ OK"
        time_verdict_cls = "badge-verdict-ok"

        scroll_waster = tier == "core" and (
            (scrolled_past_videos >= 4 and recent_watched_30d == 0)
            or scrolled_past_videos >= 6
        )

        if rated_count >= 2 and avg_rating is not None and avg_rating < 3.6:
            time_verdict = "weak_rating"
            time_verdict_label = f"⚠️ Słabo ({avg_rating}/5 < 3.6★)"
            time_verdict_cls = "badge-verdict-bad"
        elif tier == "watchlist" and up_count >= 2 and (avg_rating is None or avg_rating >= 3.8):
            time_verdict = "trial_promote"
            time_verdict_label = "🚀 Awansuj do Core"
            time_verdict_cls = "badge-verdict-top"
        elif tier == "watchlist" and (
            (days_on_trial is not None and days_on_trial >= 14 and watched_count == 0 and up_count == 0)
            or (skipped_count >= 3 and watched_count == 0)
        ):
            time_verdict = "trial_drop"
            time_verdict_label = "🗑️ Odpuść z próby"
            time_verdict_cls = "badge-verdict-bad"
        elif scroll_waster or (
            tier == "core"
            and (
                (videos_30d >= 8 and watched_count == 0 and summary_read_count == 0 and up_count == 0)
                or (skipped_count >= 3 and watched_count == 0 and up_count == 0)
            )
        ):
            time_verdict = "time_waster"
            time_verdict_label = (
                f"⚠️ Tracisz czas (przewijane: {scrolled_past_videos})"
                if scroll_waster
                else "⚠️ Tracisz czas"
            )
            time_verdict_cls = "badge-verdict-bad"
        elif is_mega_effective:
            time_verdict = "mega_channel"
            time_verdict_label = f"🏭 Kombajn ({videos_30d}/30d)"
            time_verdict_cls = "badge-verdict-mega"
        elif tier == "core" and days_since_last_video is not None and days_since_last_video >= 45:
            time_verdict = "dormant"
            time_verdict_label = f"💤 Cisza ({days_since_last_video}d)"
            time_verdict_cls = "badge-verdict-muted"
        elif rated_count >= 2 and avg_rating is not None and avg_rating >= 4.2:
            time_verdict = "top_value"
            time_verdict_label = f"🔥 Wysoki zwrot ({avg_rating}★)"
            time_verdict_cls = "badge-verdict-top"

        suggestion: str | None = None
        suggestion_text: str | None = None

        if tier in ("adhoc", "watchlist") and up_count >= 2 and up_count > down_count and (avg_rating is None or avg_rating >= 3.6):
            suggestion = "promote_to_core"
            suggestion_text = (
                f"Masz już {up_count} wysokie oceny (4–5 ★) dla tego autora — warto przenieść do Subskrypcji (Core)."
            )
        elif tier == "core" and time_verdict in ("weak_rating", "time_waster"):
            suggestion = "demote_or_mute"
            if time_verdict == "weak_rating":
                suggestion_text = (
                    f"Średnia ocen {avg_rating}/5 (< 3.6 ★ przy {rated_count} ocenach) — rozważ Watchlistę lub wyciszenie."
                )
            elif scroll_waster:
                suggestion_text = (
                    f"Przewinięto {scrolled_past_videos} nieobejrzanych filmów z tego kanału — rozważ Watchlistę lub wyciszenie."
                )
            else:
                suggestion_text = (
                    f"W ostatnich 30 dniach wyszło {videos_30d} filmów (pominięto {skipped_count}), 0 obejrzanych — rozważ Watchlistę lub reguły serii."
                )

        enriched.append(
            {
                **ch,
                "is_mega_effective": is_mega_effective,
                "days_on_trial": days_on_trial,
                "detected_series": detected_series,
                "time_verdict": time_verdict,
                "time_verdict_label": time_verdict_label,
                "time_verdict_cls": time_verdict_cls,
                "stats": {
                    "total_videos": total,
                    "videos_7d": videos_7d,
                    "videos_30d": videos_30d,
                    "recent_watched_30d": recent_watched_30d,
                    "scrolled_past_videos": scrolled_past_videos,
                    "total_impressions": total_impressions,
                    "last_published_at": last_published_at,
                    "days_since_last_video": days_since_last_video,
                    "watch_rate_pct": watch_rate_pct,
                    "rated_count": rated_count,
                    "up_count": up_count,
                    "neutral_count": neutral_count,
                    "down_count": down_count,
                    "avg_rating": avg_rating,
                    "watched_count": watched_count,
                    "summary_read_count": summary_read_count,
                    "skipped_count": skipped_count,
                    "avg_ai_fit": avg_ai_fit,
                    "reputation_score": reputation_score,
                },
                "suggestion": suggestion,
                "suggestion_text": suggestion_text,
            }
        )

    return enriched


def _parse_iso_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def build_topic_clusters(
    videos: list[dict[str, Any]],
    days: int = 14,
    embeddings: dict[str, Any] | None = None,
    semantic_threshold: float = 0.78,
) -> list[dict[str, Any]]:
    """Group recent videos from >=2 distinct channels sharing tags, >=0.28 title Jaccard, or dense semantic similarity."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, days))
    recent: list[dict[str, Any]] = []
    for v in videos:
        dt = _parse_iso_dt(v.get("published_at") or v.get("created_at"))
        if dt is None or dt >= cutoff:
            recent.append(v)

    if len(recent) < 2:
        return []

    n = len(recent)
    title_tokens = [set(tokenize(str(v.get("title") or ""))) for v in recent]
    tag_sets = [
        {str(t).strip().lower() for t in ((v.get("ai_analysis") or {}).get("topics_tags") or []) if str(t).strip()}
        for v in recent
    ]
    dense_vecs = [_extract_vec(embeddings.get(str(v.get("id")))) if embeddings else None for v in recent]

    # Union-Find to cluster connected videos
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    shared_tags_map: dict[tuple[int, int], set[str]] = {}
    semantic_pairs: set[int] = set()
    for i in range(n):
        for j in range(i + 1, n):
            common_tags = tag_sets[i] & tag_sets[j]
            toks_i, toks_j = title_tokens[i], title_tokens[j]
            union_toks = toks_i | toks_j
            jaccard = (len(toks_i & toks_j) / len(union_toks)) if union_toks else 0.0
            dense_sim = (
                cosine_similarity_dense(dense_vecs[i], dense_vecs[j])
                if (dense_vecs[i] is not None and dense_vecs[j] is not None)
                else 0.0
            )
            if common_tags or jaccard >= 0.28 or dense_sim >= semantic_threshold:
                union(i, j)
                if common_tags:
                    shared_tags_map[(i, j)] = common_tags
                if dense_sim >= semantic_threshold and not common_tags and jaccard < 0.28:
                    semantic_pairs.add(i)
                    semantic_pairs.add(j)

    groups: dict[int, list[int]] = {}
    for idx in range(n):
        groups.setdefault(find(idx), []).append(idx)

    clusters: list[dict[str, Any]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        distinct_channels = {recent[m].get("channel_id") or recent[m].get("channel_title") for m in members}
        if len(distinct_channels) < 2:
            continue

        tag_counts: Counter[str] = Counter()
        for m in members:
            for t in tag_sets[m]:
                tag_counts[t] += 1
        top_tags = [tag for tag, cnt in tag_counts.most_common(4) if cnt >= 2]
        if not top_tags:
            # Fallback to common title tokens
            tok_counts: Counter[str] = Counter()
            for m in members:
                for tok in title_tokens[m]:
                    tok_counts[tok] += 1
            top_tags = [tok for tok, cnt in tok_counts.most_common(3) if cnt >= 2]

        has_semantic_only = any(m in semantic_pairs for m in members)
        label = ", ".join(top_tags) if top_tags else ("Podobne semantycznie" if has_semantic_only else "Wspólny temat")
        cluster_videos = [recent[m] for m in members]
        cluster_videos.sort(
            key=lambda v: (
                (v.get("ai_analysis") or {}).get("fit_score") or 0,
                (v.get("ai_analysis") or {}).get("value_density") or 0,
                v.get("published_at") or "",
            ),
            reverse=True,
        )
        leader = cluster_videos[0]
        clusters.append(
            {
                "label": label,
                "tags": top_tags,
                "match_type": "semantic" if has_semantic_only and not top_tags else "hybrid" if has_semantic_only else "tags/title",
                "video_count": len(cluster_videos),
                "channel_count": len(distinct_channels),
                "leader_video_id": leader.get("id"),
                "leader_title": leader.get("title"),
                "leader_channel": leader.get("channel_title"),
                "videos": [
                    {
                        "id": v.get("id"),
                        "title": v.get("title"),
                        "channel_title": v.get("channel_title"),
                        "fit_score": (v.get("ai_analysis") or {}).get("fit_score"),
                        "value_density": (v.get("ai_analysis") or {}).get("value_density"),
                        "verdict": (v.get("ai_analysis") or {}).get("verdict"),
                        "status": v.get("status"),
                    }
                    for v in cluster_videos
                ],
            }
        )

    clusters.sort(key=lambda c: (c["channel_count"], c["video_count"]), reverse=True)
    return clusters


def rank_videos_semantic(
    videos: list[dict[str, Any]],
    query: str,
    query_vector: list[float] | None,
    embeddings: dict[str, Any],
    *,
    min_score: float = 0.36,
) -> list[dict[str, Any]]:
    """Rank videos by hybrid dense cosine similarity + lexical hit bonus."""
    q_low = (query or "").strip().lower()
    q_tokens = tokenize(q_low)
    scored: list[tuple[float, dict[str, Any]]] = []

    for v in videos:
        analysis = v.get("ai_analysis") or {}
        haystack = " ".join(
            [
                str(v.get("title") or ""),
                str(v.get("channel_title") or ""),
                str(v.get("description") or "")[:1500],
                str(analysis.get("one_liner") or ""),
                " ".join(str(b) for b in (analysis.get("bullets") or [])),
                " ".join(str(t) for t in (analysis.get("topics_tags") or [])),
                str(v.get("transcript_text") or "")[:4000],
            ]
        ).lower()

        lex_hit = False
        lex_bonus = 0.0
        if q_low and q_low in haystack:
            lex_hit = True
            lex_bonus = 0.25
        elif q_tokens and all(tok in haystack for tok in q_tokens):
            lex_hit = True
            lex_bonus = 0.18

        vec = _extract_vec(embeddings.get(str(v.get("id"))))
        dense_sim = cosine_similarity_dense(query_vector, vec) if (query_vector and vec) else 0.0
        combined = dense_sim + lex_bonus

        if combined >= min_score or lex_hit:
            item = dict(v)
            item["semantic_score"] = int(max(1, min(100, round(min(1.0, combined) * 100))))
            scored.append((combined, item))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [pair[1] for pair in scored]


DEFAULT_FOLDERS: tuple[str, ...] = (
    "Krypto",
    "Finanse & Giełda",
    "Biznes & Przedsiębiorczość",
    "Publicystyka & Polityka",
    "Geopolityka & Militaria",
    "Historia & Archeologia",
    "Nauka & Kosmos",
    "AI & Lokalne LLM",
    "Technologia & Hardware",
    "Zdrowie & Medycyna",
    "Dieta, Suplementy & Długowieczność",
    "Trening & Siłownia",
    "Piłka Nożna",
    "NBA, NFL & Sporty USA",
    "Sporty Walki, F1 & Inne Sporty",
    "Gaming — RPG & Strategie",
    "Gaming — Rozgrywka & Retro",
    "Szachy & Gry Logiczne",
    "Rozwój, Psychologia & Języki",
    "Kino, Seriale & Kultura",
    "Muzyka & Koncerty",
)

_FOLDER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Krypto": (
        "321 crypto", "321cryptoplanb", "comparic blockchain", "encyklopedia kryptowalut",
        "instytut kryptografii", "kanga", "krypto", "mike satoshi", "phil konieczny",
        "piotr ostapowicz", "coffeezilla", "voidzilla", "maciej ziomek", "michal lewicz",
        "paul crow", "kryptomisja", "bitcoin", "wb:btc", "wb:eth", "blockchain", "altcoin", "kyudo",
    ),
    "Finanse & Giełda": (
        "czas inwestora", "damian olszewski", "finansowa edukacja", "finansowy preppers",
        "independent trader", "marcin iwuć", "silver star", "wesley options",
        "jarzombek", "jakub mościcki", "retarded guru", "paweł albrecht",
        "giełd", "inwest", "pieni", "akcje", "wb:etf", "złoto", "nieruchom", "rynki od zera",
    ),
    "Biznes & Przedsiębiorczość": (
        "biznes misja", "przygody przedsiębiorców", "maciej wieczorek",
        "biznes", "przedsiębior", "wb:saas", "startup", "e-commerce", "marketing", "sprzedaż",
    ),
    "Publicystyka & Polityka": (
        "kanał zero", "namzalezy", "radek pogoda", "kanał bez cenzury",
        "świadomie niezależni", "sygnał", "neostradamus", "polityk", "publicyst",
        "komentarz", "stanowski", "wybory", "wb:rząd", "wb:sejm", "godzina zero",
        "interwencja zero", "przekaz dnia", "poranne rozmowy zero", "środek dnia",
    ),
    "Geopolityka & Militaria": (
        "grzegorz kusz", "geopolit", "militar", "wb:nato", "ukrain", "tajwan", "bliski wschód",
        "bezpieczeństwo narodowe", "drony", "armia", "wojsk", "konflikt", "wywiad",
    ),
    "Historia & Archeologia": (
        "ciekawehistorie", "dan carlin", "historia", "historie", "irytujacyhistoryk",
        "iwo archiwa", "oblicza xx wieku", "powojnie", "grzegorz bobrek", "history",
        "ii wojna", "archeolog", "starożyt", "średniowiecz", "bitw", "historia realna",
    ),
    "Nauka & Kosmos": (
        "astrofaza", "fizyka bez zamulania", "kacper pitala", "nad horyzontem zdarzeń",
        "scifun", "veritasium", "vsauce", "wymarłezoo", "mateusz araszkiewicz",
        "nauka", "science", "kosmos", "fizyk", "astro", "biologia", "ewolucj", "kwantow",
    ),
    "AI & Lokalne LLM": (
        "startuj ai", "lex fridman", "sztuczna inteligencja", "wb:llm", "ollama", "chatgpt",
        "claude", "gemini", "wb:ai", "agent ai", "prompt", "machine learning",
    ),
    "Technologia & Hardware": (
        "nvidia", "wb:rtx", "programowan", "technolog", "hardware", "benchmark",
        "coding", "wb:software", "cyberbezpieczeń", "prywatnoś", "linux", "smartfon",
    ),
    "Zdrowie & Medycyna": (
        "andrew huberman", "huberman", "bartosz czekała", "dr bartek", "kulczyński",
        "inna medycyna", "biomental", "profil holistyczny", "forma na życie",
        "braciarodzen", "pacjenci", "zdrow", "medycyn", "wb:sen", "kortyzol", "tarczyc",
        "hormon", "badania krwi", "wątroba", "cukier", "insulina",
    ),
    "Dieta, Suplementy & Długowieczność": (
        "jakub mauricz", "ketokocur", "sekrety długowieczności", "best lab",
        "wiktoria i sylwester kłos", "diet", "suplement", "longevity", "długowiecz",
        "odżyw", "biohack", "wb:keto", "witamin", "magnez", "kreatyn",
    ),
    "Trening & Siłownia": (
        "andy galpin", "athlean-x", "jeff nippard", "jeremy ethier", "mario tomic",
        "mateusz ostręga", "picturefit", "stalowy szok", "tomek grzymski",
        "trener michał kanclerz", "fitness avenue", "trening", "siłown", "hipertrof",
        "mięśni", "fitness", "wb:bieg", "kalistenik", "ćwiczen",
    ),
    "Piłka Nożna": (
        "canal+ sport", "fcbarca", "laliga", "meczyki", "tomasz ćwiąkała", "łukasz gagaska",
        "kanał sportowy", "piłka", "ekstraklasa", "liga mistrzów", "premier league",
        "la liga", "football office", "champions club", "skrót meczu", "wb:mecz", "wb:gol",
    ),
    "NBA, NFL & Sporty USA": (
        "gametime highlights", "wb:nfl", "wb:nba", "super bowl", "quarterback",
        "touchdown", "koszykówk", "playoffs", "basketball", "football season",
    ),
    "Sporty Walki, F1 & Inne Sporty": (
        "wb:f1", "wb:ufc", "wb:mma", "wb:boks", "tenis", "formuła 1", "kolarstw",
        "sporty walki", "igi świątek", "grand prix", "bieg", "maraton",
    ),
    "Gaming — RPG & Strategie": (
        "arkadikuss", "inner war saga", "kiszak", "kartografia w grach", "spammiej",
        "wb:rpg", "wiedźmin", "cyberpunk", "strategi", "gothic", "elden ring", "baldur", "soulslike",
    ),
    "Gaming — Rozgrywka & Retro": (
        "arhn.eu", "daj pada", "granady", "granatv", "snakeiter", "to znowu oni",
        "wirtual", "zagrajniktv", "wb:yosh", "flothar", "retro", "trackmania", "speedrun",
        "zagrajmy", "steam", "twitch", "recenzja gry",
    ),
    "Szachy & Gry Logiczne": (
        "chess.com", "szach", "chess", "gambit", "turniej szachowy", "debiut", "magnum", "carlsen",
    ),
    "Rozwój, Psychologia & Języki": (
        "better ideas", "maciej rogacewicz", "matt d'avella", "rafal mazur", "rafał mazur",
        "zmiana doświadczania", "arlena witt", "zenjaskiniowca", "rozwój", "mental",
        "psycholog", "stoic", "produktywn", "nawyk", "mindset", "dyscyplin", "relacj", "angielsk",
    ),
    "Kino, Seriale & Kultura": (
        "300kultura", "filmowe shoty", "joeybtoonz", "na gałęzi", "ponarzekajmy o filmach",
        "prezowski", "sfilmowani", "bez dyskusji podcast", "kino", "recenzja filmu",
        "serial", "książ", "kultur", "miszmasz", "oscar", "netflix",
    ),
    "Muzyka & Koncerty": (
        "rick beato", "gigi d'agostino", "blink-182", "simple minds", "muzyk",
        "gitar", "koncert", "płyta", "album", "perkusj", "fortepian", "wokal", "utwór",
    ),
}


def _kw_matches(kw: str, text: str) -> bool:
    if not text:
        return False
    if kw.startswith("wb:"):
        term = kw[3:]
        return bool(re.search(rf"(?<![a-ząćęłńóśźż0-9]){re.escape(term)}(?![a-ząćęłńóśźż0-9])", text))
    return kw in text


def suggest_folder_for_channel(
    channel_title: str | None,
    video_titles: list[str] | None = None,
) -> str | None:
    """Assign one of the curated topic folders to a channel using weighted keyword matching."""
    ch_low = (channel_title or "").lower()
    v_texts = [str(t or "").lower() for t in (video_titles or [])[:25]]
    best_folder: str | None = None
    best_score = 0

    for folder in DEFAULT_FOLDERS:
        kws = _FOLDER_KEYWORDS.get(folder, ())
        score = 0
        for kw in kws:
            if _kw_matches(kw, ch_low):
                score += 3
            for vt in v_texts:
                if _kw_matches(kw, vt):
                    score += 1
        if score > best_score:
            best_score = score
            best_folder = folder

    return best_folder if best_score >= 2 else None


_AUTO_TAG_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("bitcoin", ("bitcoin", "wb:btc")),
    ("krypto", ("krypto", "altcoin", "blockchain", "wb:eth", "defi")),
    ("finanse", ("giełd", "inwest", "złoto", "wb:etf", "rynki od zera", "akcje", "inflacj", "podatk", "nieruchom")),
    ("biznes", ("biznes", "startup", "wb:saas", "przedsiębior", "marketing")),
    ("polityka", ("polityk", "wybory", "wb:rząd", "wb:sejm", "tusk", "kaczyński", "mentzen", "rokita")),
    ("geopolityka", ("geopolit", "wb:nato", "ukrain", "chiny", "wb:usa", "rosj", "izrael", "bliski wschód")),
    ("militaria", ("armia", "wojsk", "dron", "czołg", "rakiety", "obrona")),
    ("historia", ("historia", "ii wojna", "archeolog", "bitw", "starożyt")),
    ("nauka", ("nauka", "fizyk", "kosmos", "kwantow", "ewolucj", "badania")),
    ("ai", ("wb:llm", "ollama", "chatgpt", "claude", "gemini", "sztuczna inteligencja", "wb:ai")),
    ("zdrowie", ("zdrow", "medycyn", "wb:sen", "kortyzol", "tarczyc", "hormon", "wątroba", "insulina")),
    ("trening", ("trening", "hipertrof", "siłown", "mięśni", "kreatyn")),
    ("piłka", ("ekstraklasa", "liga mistrzów", "premier league", "la liga", "barcelona", "reprezentacj", "mecz")),
    ("sport-usa", ("wb:nfl", "wb:nba", "super bowl", "playoffs")),
    ("gaming", ("wiedźmin", "cyberpunk", "rpg", "soulslike", "recenzja gry", "steam", "trackmania")),
    ("kino", ("recenzja filmu", "kino", "serial", "netflix", "oscar")),
)


def suggest_auto_tags_for_video(
    title: str | None,
    description: str | None = None,
    video_folder: str | None = None,
) -> list[str]:
    """Generate 1-3 lightweight lowercase topic hashtags from title/description/folder."""
    text = f"{title or ''} {(description or '')[:350]}".lower()
    tags: list[str] = []
    for tag, patterns in _AUTO_TAG_RULES:
        if any(_kw_matches(pat, text) for pat in patterns):
            tags.append(tag)
            if len(tags) >= 3:
                break
    if not tags and video_folder:
        first_word = re.split(r"[\s,&—]+", video_folder.strip().lower())[0]
        if len(first_word) >= 3:
            tags.append(first_word)
    return tags


_SLOP_PHRASES: tuple[str, ...] = (
    "drama", "afera", "skandal", "patostream", "famemma", "fame mma",
    "clout mma", "prime mma", "boxdel", "wardęga", "konopskyy",
    "wyciekło", "szokujące wyznanie", "rozstali się", "zniszczył go",
    "zaorał", "nie uwierzysz", "kliknij zanim", "reakcja na dram",
    "dramat na", "prank", "you won't believe", "gone wrong",
    "shocking truth", "ai slop", "destroyed in seconds", "got canceled",
    "mega drama", "ostre spięcie", "beef ", "diss ",
)


def is_slop_or_drama(title: str | None, channel_title: str | None = None) -> tuple[bool, str | None]:
    """Return (True, reason) for clickbait, drama, or low-effort slop titles."""
    raw_title = (title or "").strip()
    combined_low = f"{raw_title} {channel_title or ''}".lower()
    for phrase in _SLOP_PHRASES:
        if phrase in combined_low:
            return True, f"Slop/drama: {phrase.strip()}"

    if "!!!" in raw_title or "???" in raw_title or (raw_title.count("!") + raw_title.count("?")) >= 4:
        return True, "Clickbait (nadmiar wykrzykników/pytajników)"

    alpha_chars = [ch for ch in raw_title if ch.isalpha()]
    if len(alpha_chars) >= 28:
        upper_ratio = sum(1 for ch in alpha_chars if ch.isupper()) / len(alpha_chars)
        low_title = raw_title.lower()
        sport_whitelist = any(tok in low_title for tok in ("skrót", "highlights", "mecz", "ekstraklasa", "liga"))
        if upper_ratio >= 0.78 and not sport_whitelist:
            return True, "Clickbait (ALL CAPS)"

    return False, None


def score_outside_candidate(
    candidate: dict[str, Any],
    query_tokens: set[str],
    taste_tokens: set[str],
) -> float:
    """Rank an outside-subscription discovery candidate by popularity + taste/query fit."""
    title_low = (candidate.get("title") or "").lower()
    toks = set(tokenize(title_low))
    q_hits = len(toks & query_tokens)
    t_hits = len(toks & taste_tokens)
    views = int(candidate.get("view_count") or 0)
    pop_score = min(4.0, max(0.0, math.log10(max(10, views)) - 2.0)) if views > 0 else 1.2
    dur = int(candidate.get("duration_sec") or 0)
    dur_bonus = 0.8 if 360 <= dur <= 3600 else (0.2 if dur > 0 else 0.0)
    return round(pop_score + q_hits * 1.4 + t_hits * 0.9 + dur_bonus, 3)


SMART_TOPIC_PRESETS: tuple[dict[str, str], ...] = (
    {"name": "Bitcoin, On-Chain & Cykle Makro", "keywords": "bitcoin, btc, cykl, on-chain, halving, makro, etf, altcoin", "kind": "core", "description": "Analizy rynku krypto, on-chain i cykli makroekonomicznych."},
    {"name": "Finanse, Inwestowanie & Złoto", "keywords": "inwestowanie, giełda, etf, złoto, obligacje, ekonomia, inflacja, trader", "kind": "core", "description": "Strategie inwestycyjne, finanse osobiste i rynki globalne."},
    {"name": "Geopolityka & Publicystyka", "keywords": "geopolityka, polityka, wybory, gospodarka, komentarz, polska, usa, chiny", "kind": "core", "description": "Konkretne komentarze geopolityczne i gospodarcze bez sensacji."},
    {"name": "Lokalne AI, LLM & Technologia", "keywords": "llm, ai, sztuczna inteligencja, ollama, claude, gemini, rtx, programowanie", "kind": "core", "description": "Praktyczne modele AI, lokalne wdrożenia i nowości technologiczne."},
    {"name": "Zdrowie, Sen & Długowieczność", "keywords": "sen, kortyzol, długowieczność, longevity, dieta, suplementy, tarczyca, hormony, huberman", "kind": "core", "description": "Medycyna oparta na badaniach, sen, hormony i biohacking."},
    {"name": "Trening Siłowy & Hipertrofia", "keywords": "trening, siłownia, hipertrofia, mięśnie, nippard, galpin, mauricz, regeneracja", "kind": "core", "description": "Metodyka treningu siłowego, budowa masy i sprawność."},
    {"name": "Historia Nowożytna & Wojny", "keywords": "historia, ii wojna, powojnie, xx wiek, zimna wojna, historia realna, archeologia", "kind": "core", "description": "Kanały historyczne i głębokie analizy historyczne."},
    {"name": "Nauka, Fizyka & Kosmos", "keywords": "kosmos, fizyka, nauka, astrofaza, veritasium, kwantowa, ewolucja, wszechświat", "kind": "core", "description": "Popularyzacja nauki, astronomia, fizyka i biologia."},
    {"name": "RPG, Strategie & Dobre Recenzje Gier", "keywords": "rpg, wiedźmin, cyberpunk, recenzja gry, strategia, soulslike, steam, fabuła", "kind": "core", "description": "Konkretne recenzje, analizy mechanik i lore gier."},
    {"name": "Piłka Nożna & Skróty Meczów", "keywords": "skrót, mecz, ekstraklasa, liga mistrzów, premier league, la liga, barcelona, taktyka", "kind": "core", "description": "Skróty meczów oraz analizy taktyczne."},
    {"name": "Psychologia, Stoicyzm & Nawyki", "keywords": "stoicyzm, nawyki, psychologia, produktywność, dyscyplina, mental, relacje, skupienie", "kind": "core", "description": "Praktyczna psychologia, odporność mentalna i nawyki."},
    {"name": "Cyberbezpieczeństwo & Prywatność", "keywords": "cyberbezpieczeństwo, prywatność, haker, bezpieczeństwo, oszustwo, scam, hasła", "kind": "auxiliary", "description": "Temat pomocniczy: ochrona kont, prywatność i wykrywanie scamów."},
    {"name": "Automatyzacja, Praca & Produktywność", "keywords": "automatyzacja, workflow, produktywność, agent, narzędzia, python, organizacja", "kind": "auxiliary", "description": "Temat pomocniczy: automatyzacje, narzędzia AI do pracy i oszczędzanie czasu."},
    {"name": "Kino, Muzyka & Eseje Kulturalne", "keywords": "film, kino, recenzja filmu, serial, muzyka, gitara, książka, esej", "kind": "auxiliary", "description": "Temat pomocniczy: analizy filmowe, muzyczne i kulturalne."},
    {"name": "DeFi, Ethereum & Altcoiny", "keywords": "ethereum, eth, defi, solana, warstwa 2, staking, airdrop, altcoin, tokenomia", "kind": "core", "description": "Głębsza analiza projektów poza Bitcoinem: ekosystem ETH, DeFi i altcoiny."},
    {"name": "Gospodarka Polski, Podatki & Nieruchomości", "keywords": "polska gospodarka, podatki, nieruchomości, mieszkania, zus, nbp, kredyt, prawo", "kind": "core", "description": "Krajowe finanse, podatki, rynek nieruchomości i realna gospodarka."},
    {"name": "Suplementacja & Badania Krwi", "keywords": "suplementacja, badania krwi, ferrytyna, witamina d, tsh, alt, glukoza, insulina, lipidogram", "kind": "core", "description": "Praktyczna interpretacja wyników badań, dobór suplementów i profilaktyka."},
    {"name": "Mobilność, Fizjoterapia & Regeneracja", "keywords": "mobilność, fizjoterapia, ból pleców, kręgosłup, kontuzja, rozciąganie, staw, sen", "kind": "auxiliary", "description": "Temat pomocniczy: zdrowe stawy, prewencja urazów i regeneracja po treningu."},
    {"name": "Mózg, Dopamina & Higiena Cyfrowa", "keywords": "dopamina, koncentracja, adhd, układ nerwowy, stres, neurobiologia, detox cyfrowy, nawyk", "kind": "auxiliary", "description": "Temat pomocniczy: zarządzanie uwagą, dopaminą i odpornością na przebodźcowanie."},
    {"name": "II Wojna Światowa & Militaria", "keywords": "ii wojna, wehrmacht, kampania, bitwa, czołg, lotnictwo, pacyfik, stalingrad, wywiad", "kind": "core", "description": "Historia konfliktów zbrojnych XX wieku, taktyka i sprzęt wojskowy."},
    {"name": "Starożytność & Średniowiecze", "keywords": "rzym, grecja, średniowiecze, wikingowie, krucjaty, cesarstwo, antyk, archeologia", "kind": "core", "description": "Dawne cywilizacje, wielkie imperia i odkrycia archeologiczne."},
    {"name": "Psychologia Społeczna & Relacje", "keywords": "relacje, komunikacja, psychologia społeczna, perswazja, negocjacje, toksyczność, charyzma", "kind": "auxiliary", "description": "Temat pomocniczy: dynamika relacji, komunikacja i psychologia wywierania wpływu."},
    {"name": "Biznes, Przedsiębiorczość & SaaS", "keywords": "biznes, firma, sprzedaż, marketing, startup, saas, model biznesowy, skala, zarabianie", "kind": "core", "description": "Budowanie firm, case studies przedsiębiorców i produkty cyfrowe."},
    {"name": "Indie Games, Soulslike & Strategie", "keywords": "soulslike, roguelike, gra niezależna, indie, strategia, taktyczna, mody, elden ring", "kind": "core", "description": "Niszowe perełki gamingowe, głębokie mechaniki i gry strategiczne."},
)


def match_videos_for_topic(
    topic: dict[str, Any],
    videos: list[dict[str, Any]],
    *,
    embeddings: dict[str, Any] | None = None,
    topic_vector: list[float] | None = None,
) -> list[str]:
    """Return video IDs from videos matching topic keywords or dense vector."""
    raw_kw = f"{topic.get('keywords') or ''},{topic.get('name') or ''}"
    phrases = [p.strip().lower() for p in re.split(r"[,;\n]+", raw_kw) if len(p.strip()) >= 3]
    kw_tokens = set(tokenize(f"{topic.get('name') or ''} {topic.get('keywords') or ''}"))
    if not phrases and not kw_tokens:
        return []

    matched: list[str] = []
    for v in videos:
        if v.get("status") == "skipped" or v.get("channel_tier") == "muted":
            continue
        an = v.get("ai_analysis") or {}
        tags_str = " ".join(str(t) for t in (an.get("topics_tags") or []))
        hay = " ".join(
            [
                str(v.get("title") or ""),
                str(v.get("channel_title") or ""),
                tags_str,
                str(an.get("one_liner") or ""),
            ]
        ).lower()

        phrase_hits = sum(1 for ph in phrases if ph in hay)
        tok_hits = len(set(tokenize(hay)) & kw_tokens)
        dense_hit = False
        if topic_vector and embeddings and v.get("id") in embeddings:
            vec = _extract_vec(embeddings.get(str(v["id"])))
            if vec and cosine_similarity_dense(topic_vector, vec) >= 0.56:
                dense_hit = True

        if phrase_hits >= 1 or tok_hits >= 2 or dense_hit:
            matched.append(str(v["id"]))
    return matched


def compute_subscription_hygiene(
    channels: list[dict[str, Any]],
    videos: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Identify low-engagement core channels, rising outside channels, and unreviewed finds."""
    enriched = compute_channel_reputation(channels, videos)
    max_fit_by_ch: dict[str, int] = {}
    recent_unwatched_by_ch: dict[str, int] = {}
    for v in videos:
        cid = v.get("channel_id")
        if not cid:
            continue
        fit = int((v.get("ai_analysis") or {}).get("fit_score") or 0)
        if fit > max_fit_by_ch.get(cid, 0):
            max_fit_by_ch[cid] = fit
        if v.get("status") in ("new", "to_watch"):
            recent_unwatched_by_ch[cid] = recent_unwatched_by_ch.get(cid, 0) + 1

    low_engagement_core: list[dict[str, Any]] = []
    rising_outside: list[dict[str, Any]] = []
    new_to_check: list[dict[str, Any]] = []
    trial_review: list[dict[str, Any]] = []

    for ch in enriched:
        st = ch.get("stats") or {}
        cid = ch["id"]
        tier = ch.get("tier")
        total = int(st.get("total_videos") or 0)
        videos_30d = int(st.get("videos_30d") or 0)
        watched = int(st.get("watched_count") or 0)
        sum_read = int(st.get("summary_read_count") or 0)
        skipped = int(st.get("skipped_count") or 0)
        scrolled = int(st.get("scrolled_past_videos") or 0)
        days_silent = st.get("days_since_last_video")
        up = int(st.get("up_count") or 0)
        rated = int(st.get("rated_count") or 0)
        avg = st.get("avg_rating")

        if tier == "core":
            if avg is not None and avg < 3.6 and rated >= 2:
                item = dict(ch)
                item["hygiene_reason"] = f"Niska średnia ocen ({avg}/5 < 3.6 ★ przy {rated} ocenach)"
                low_engagement_core.append(item)
            elif (scrolled >= 3 and int(st.get("recent_watched_30d") or 0) == 0) or ch.get("time_verdict") == "time_waster":
                item = dict(ch)
                item["hygiene_reason"] = f"Przewinięto {scrolled} nieobejrzanych filmów bez kliknięcia" if scrolled >= 3 else (ch.get("suggestion_text") or "Niskie zaangażowanie / pomijane filmy")
                low_engagement_core.append(item)
            elif total >= 2 and watched == 0 and sum_read == 0 and up == 0:
                item = dict(ch)
                item["hygiene_reason"] = f"0 obejrzanych i 0 wysokich ocen na {total} filmów ({videos_30d} w 30d)"
                low_engagement_core.append(item)
            elif skipped >= 3 and watched == 0:
                item = dict(ch)
                item["hygiene_reason"] = f"Pominięto {skipped} filmów bez żadnego obejrzanego"
                low_engagement_core.append(item)
            elif total == 0 or (days_silent is not None and days_silent >= 60):
                item = dict(ch)
                item["hygiene_reason"] = (
                    "Brak nowych filmów w bazie (kanał nieaktywny)"
                    if total == 0
                    else f"Cisza na kanale od {days_silent} dni ({watched} obejrzanych)"
                )
                low_engagement_core.append(item)
        elif tier == "watchlist":
            tr_item = dict(ch)
            days_tr = ch.get("days_on_trial") or 0
            if ch.get("time_verdict") == "trial_promote":
                tr_item["hygiene_reason"] = f"Próba ({days_tr}d): {up}× 4–5★ — gotowy do awansu na Core"
            elif ch.get("time_verdict") == "trial_drop":
                tr_item["hygiene_reason"] = f"Próba ({days_tr}d): brak zainteresowania — rozważ usunięcie/wyciszenie"
            else:
                tr_item["hygiene_reason"] = f"Na próbie od {days_tr}d • {watched} obejrz. • śr. {avg or '—'}"
            trial_review.append(tr_item)
            if up >= 1 or watched >= 2:
                rising_outside.append(tr_item)
        elif tier == "adhoc":
            if up >= 1 or watched >= 2:
                item = dict(ch)
                item["hygiene_reason"] = f"Polubione ({up}× 4–5★) / obejrzane ({watched}) spoza Core"
                rising_outside.append(item)
            elif recent_unwatched_by_ch.get(cid, 0) >= 1 and (max_fit_by_ch.get(cid, 0) >= 7 or rated == 0):
                item = dict(ch)
                item["hygiene_reason"] = f"{recent_unwatched_by_ch.get(cid, 0)} nowe materiały do sprawdzenia"
                new_to_check.append(item)

    low_engagement_core.sort(key=lambda c: (c["stats"].get("avg_rating") or 5.0, c["stats"].get("reputation_score") or 50, -(c["stats"].get("videos_30d") or 0)))
    rising_outside.sort(key=lambda c: (c["stats"].get("up_count") or 0, c["stats"].get("watched_count") or 0), reverse=True)
    new_to_check.sort(key=lambda c: max_fit_by_ch.get(c["id"], 0), reverse=True)
    trial_review.sort(key=lambda c: (0 if c.get("time_verdict") == "trial_promote" else 1 if c.get("time_verdict") == "trial_drop" else 2, -(c.get("days_on_trial") or 0)))

    return {
        "low_engagement_core": low_engagement_core[:30],
        "rising_outside": rising_outside[:25],
        "new_to_check": new_to_check[:20],
        "trial_review": trial_review[:30],
    }


def _split_keywords(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip().lower() for part in str(raw).split(",") if part.strip()]


def evaluate_channel_rules(
    channel: dict[str, Any] | None,
    *,
    title: str | None = None,
    duration_sec: int | None = None,
) -> tuple[bool, str | None]:
    """Check whether a video matches per-channel keyword, LIVE, and duration rules."""
    if not channel:
        return True, None

    if channel.get("filter_exclude_live"):
        fmt = detect_content_format(title, channel.get("title"), duration_sec)
        if fmt == "live":
            return False, "Wykluczony format LIVE / stream"

    title_low = (title or "").lower()
    inc_kws = _split_keywords(channel.get("filter_include_keywords"))
    if inc_kws and title is not None:
        if not any(kw in title_low for kw in inc_kws):
            return False, f"Brak wymaganego słowa kluczowego ({channel.get('filter_include_keywords')})"

    exc_kws = _split_keywords(channel.get("filter_exclude_keywords"))
    if exc_kws and title is not None:
        for kw in exc_kws:
            if kw in title_low:
                return False, f"Wykluczone słowo kluczowe: {kw}"

    if duration_sec is not None and duration_sec > 0:
        min_min = channel.get("filter_min_duration_min")
        max_min = channel.get("filter_max_duration_min")
        if min_min is not None and int(min_min) > 0 and duration_sec < int(min_min) * 60:
            return False, f"Za krótki ({duration_sec // 60} min < {int(min_min)} min)"
        if max_min is not None and int(max_min) > 0 and duration_sec > int(max_min) * 60:
            return False, f"Za długi ({round(duration_sec / 60)} min > {int(max_min)} min)"

    return True, None
