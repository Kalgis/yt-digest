"""Pydantic request/response schemas for YT Digest API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


RatingInput = Literal["1", "2", "3", "4", "5", "up", "neutral", "down"]
PriorityTagInput = Literal["key", "for_fun", "when_time", "later"]


class ChannelCreateRequest(BaseModel):
    url_or_id: str = Field(..., min_length=2)
    tier: Literal["core", "watchlist", "adhoc", "muted"] = "core"
    track_collabs: bool = False
    collab_query: str | None = None
    title: str | None = None


class ChannelUpdateRequest(BaseModel):
    tier: Literal["core", "watchlist", "adhoc", "muted"] | None = None
    track_collabs: bool | None = None
    collab_query: str | None = None
    title: str | None = None
    folder: str | None = None
    clear_folder: bool = False
    filter_include_keywords: str | None = None
    filter_exclude_keywords: str | None = None
    filter_min_duration_min: int | None = Field(default=None, ge=0, le=1440)
    filter_max_duration_min: int | None = Field(default=None, ge=0, le=1440)
    is_mega_channel: bool | None = None
    filter_exclude_live: bool | None = None
    is_priority_channel: bool | None = None
    clear_rules: bool = False


class ChannelBulkImportRequest(BaseModel):
    text: str = Field(..., min_length=2)
    tier: Literal["core", "watchlist", "adhoc", "muted"] = "core"


class VideoAddUrlsRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1)
    topic_id: int | None = None
    source: Literal["manual", "topic_search", "collab", "chrome_ext"] = "manual"
    collab_for_channel_id: str | None = None
    auto_enrich: bool = True
    initial_status: Literal["new", "to_watch", "watched", "summary_read", "skipped"] = "new"
    initial_rating: RatingInput | None = None
    initial_priority_tag: PriorityTagInput | None = None
    initial_note: str | None = None


class VideoFeedbackRequest(BaseModel):
    status: Literal["new", "to_watch", "watched", "summary_read", "skipped"] | None = None
    user_rating: RatingInput | None = None
    clear_rating: bool = False
    priority_tag: PriorityTagInput | None = None
    clear_priority_tag: bool = False
    user_note: str | None = None


class ExtWatchEventRequest(BaseModel):
    video_id: str | None = None
    url: str | None = None
    title: str | None = None
    channel_id: str | None = None
    channel_title: str | None = None
    duration_sec: int | None = None
    status: Literal["new", "to_watch", "watched", "summary_read", "skipped"] = "watched"
    user_rating: RatingInput | None = None
    clear_rating: bool = False
    priority_tag: PriorityTagInput | None = None
    clear_priority_tag: bool = False
    user_note: str | None = None


class ExtHistoryItem(BaseModel):
    video_id: str | None = None
    url: str | None = None
    title: str | None = None
    channel_id: str | None = None
    channel_title: str | None = None
    duration_sec: int | None = None


class ExtSyncHistoryRequest(BaseModel):
    items: list[ExtHistoryItem] = Field(..., min_length=1, max_length=1000)
    target_status: Literal["watched", "to_watch"] = "watched"
    default_rating: RatingInput | None = None
    only_if_unrated: bool = True


class ChannelDiscoverRequest(BaseModel):
    interests: str | None = None
    max_channels: int = Field(default=12, ge=3, le=25)
    time_filter: Literal["week", "month", "year", "all"] = "month"
    filter_slop: bool = True


class DigestGenerateRequest(BaseModel):
    force: bool = True
    analyze_limit: int | None = Field(default=None, ge=0, le=25)
    lookback_hours: int | None = Field(default=None, ge=12, le=168)
    period: Literal["day", "week"] = "day"
    include_watched: bool = True


class PruneOldVideosRequest(BaseModel):
    days: int = Field(default=30, ge=7, le=365)


class ImportAnalysisRequest(BaseModel):
    analysis: dict[str, Any] | str


class TopicCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = ""
    keywords: str | None = ""


class TopicUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    keywords: str | None = None


class TopicAttachVideosRequest(BaseModel):
    video_ids: list[str] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    auto_enrich: bool = True


class TopicDiscoverRequest(BaseModel):
    query: str | None = None
    max_results: int = Field(default=10, ge=3, le=25)
    time_filter: Literal["week", "month", "year", "all"] = "month"
    filter_slop: bool = True
    exclude_subscribed: bool = True


class OutsideDiscoverRequest(BaseModel):
    interests: str | None = None
    topic_id: int | None = None
    max_results: int = Field(default=20, ge=3, le=30)
    time_filter: Literal["week", "month", "year", "all"] = "month"
    sort_mode: Literal["popular_fit", "relevance"] = "popular_fit"
    filter_slop: bool = True
    rotate: bool = False
    exclude_seen: bool = True


class VideoImpressionsRequest(BaseModel):
    video_ids: list[str] = Field(..., min_length=1, max_length=200)


class DiscoveryDismissRequest(BaseModel):
    video_id: str = Field(..., min_length=5, max_length=32)


class CollabScanRequest(BaseModel):
    channel_id: str | None = None
    max_results_per_channel: int = Field(default=10, ge=2, le=25)
    time_filter: Literal["week", "month", "year", "all"] = "month"


class ChapterDigestItem(BaseModel):
    timestamp: str = "00:00"
    title: str
    takeaway: str


class FurtherReadingItem(BaseModel):
    label: str
    url_or_topic: str


class VideoAnalysisPayload(BaseModel):
    verdict: Literal["watch", "summary_enough", "skip"]
    fit_score: int = Field(..., ge=1, le=10)
    value_density: int = Field(..., ge=1, le=10)
    one_liner: str
    bullets: list[str]
    watch_from_timestamp: str = ""
    watch_from_reason: str = ""
    chapters_digest: list[ChapterDigestItem] = Field(default_factory=list)
    comments_insight: str = ""
    further_reading: list[FurtherReadingItem] = Field(default_factory=list)
    topics_tags: list[str] = Field(default_factory=list)
    fit_reason: str = ""


class ChunkExtractionPayload(BaseModel):
    segment_summary: str
    key_points: list[str] = Field(default_factory=list)
    notable_chapters: list[ChapterDigestItem] = Field(default_factory=list)
    mentioned_tools_or_refs: list[str] = Field(default_factory=list)


class SettingsUpdateRequest(BaseModel):
    llm_provider: Literal["ollama", "gemini", "manual"] | None = None
    ollama_base_url: str | None = None
    ollama_model: str | None = None
    ollama_num_ctx: str | None = None
    ollama_temperature: str | None = None
    ollama_think: str | None = None
    ollama_embed_model: str | None = None
    synthesis_provider: Literal["same", "ollama", "gemini", "manual"] | None = None
    synthesis_ollama_model: str | None = None
    semantic_search_enabled: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    youtube_api_key: str | None = None
    taste_profile: str | None = None
    discovery_interests: str | None = None
    rss_days_lookback: str | None = None
    auto_sync_on_startup: str | None = None
    auto_collab_scan_daily: str | None = None
    auto_daily_digest: str | None = None
    daily_digest_max_analyze: str | None = None
    auto_prune_days: str | None = None
    hide_shorts: str | None = None
    ui_language: Literal["pl", "en"] | None = None
    ui_theme: Literal["yt-dark", "yt-light"] | None = None
    digest_include_watched: str | None = None
    allowed_extension_id: str | None = None
