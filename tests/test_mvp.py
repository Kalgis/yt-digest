"""Automated tests for YT Digest MVP."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest
from fastapi.testclient import TestClient

from app import db, llm_service, recommender, schemas, youtube_service
from app.main import app


def test_parse_takeout_csv_en_and_pl_with_bom():
    en_csv = (
        "\ufeffChannel Id,Channel Url,Channel Title\n"
        "UC1234567890123456789012,https://www.youtube.com/channel/UC1234567890123456789012,Fireship\n"
        "UCabcdefghijklmnopqrstuv,https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv,3Blue1Brown\n"
    ).encode("utf-8")
    parsed_en = youtube_service.parse_takeout_csv(en_csv)
    assert len(parsed_en) == 2
    assert parsed_en[0]["channel_id"] == "UC1234567890123456789012"
    assert parsed_en[0]["title"] == "Fireship"

    pl_csv = (
        "\ufeffIdentyfikator kanału,Adres URL kanału,Tytuł kanału\n"
        "UC9999999999999999999999,https://www.youtube.com/channel/UC9999999999999999999999,Kanał Naukowy\n"
    ).encode("utf-8")
    parsed_pl = youtube_service.parse_takeout_csv(pl_csv)
    assert len(parsed_pl) == 1
    assert parsed_pl[0]["title"] == "Kanał Naukowy"


def test_parse_chapters_and_classify_links():
    desc = """
    Sprawdź kod na GitHubie: https://github.com/example/yt-digest
    Dokumentacja FastAPI: https://fastapi.tiangolo.com/
    Sponsor odcinka NordVPN: https://nordvpn.com/creator?utm_source=yt
    Mój Instagram: https://www.instagram.com/creator/

    0:00 Wstęp i teza
    02:45 Benchmark lokalnych modeli
    12:10 Podsumowanie i wnioski
    """
    chapters = youtube_service.parse_chapters(None, desc, duration_sec=900)
    assert len(chapters) == 3
    assert chapters[1]["start_sec"] == 165
    assert chapters[1]["timestamp"] == "02:45"
    assert chapters[1]["title"] == "Benchmark lokalnych modeli"

    links = youtube_service.extract_and_classify_links(desc)
    by_domain = {l["domain"]: l["category"] for l in links}
    assert by_domain["github.com"] == "knowledge"
    assert by_domain["fastapi.tiangolo.com"] == "knowledge"
    assert by_domain["nordvpn.com"] == "promo"
    assert by_domain["instagram.com"] == "social"


def test_filter_comments_drops_spam_and_promos():
    raw = [
        {"author": "Bot1", "text": "Message me on WhatsApp +123456 for crypto profit signals!", "likes": 500},
        {"author": "Bot2", "text": "Claim your MrBeast giveaway prize at http://scam.example.com", "likes": 300},
        {"author": "Kid", "text": "First!", "likes": 100},
        {"author": "CreatorChannel", "text": "Kod rabatowy 20% na sponsora: link w opisie!", "likes": 250},
        {
            "author": "MarekDev",
            "text": "Świetny benchmark, ale przy 08:40 autor myli VRAM z pamięcią zunifikowaną — warto to poprawić.",
            "likes": 85,
        },
        {
            "author": "AnnaK",
            "text": "Alternatywnie zamiast płatnego narzędzia polecam lokalny skrypt oparty o yt-dlp.",
            "likes": 42,
        },
    ]
    cleaned = youtube_service.filter_comments(raw, channel_author="CreatorChannel", limit=10)
    authors = [c["author"] for c in cleaned]
    assert authors == ["MarekDev", "AnnaK"]


def test_recommender_similarity_reputation_and_clusters():
    now_iso = datetime.now(timezone.utc).isoformat()
    channels = [
        {"id": "UC_CORE_GOOD", "title": "Good Tech", "tier": "core"},
        {"id": "UC_CORE_NOISY", "title": "Clickbait News", "tier": "core"},
        {"id": "UC_ADHOC_GEM", "title": "Hidden Gem", "tier": "adhoc"},
    ]
    videos = [
        {
            "id": "v1",
            "channel_id": "UC_ADHOC_GEM",
            "channel_title": "Hidden Gem",
            "title": "Benchmark Qwen 2.5 14B na RTX 5070 Ti",
            "description": "Szczegółowy test lokalnych modeli LLM i kwantyzacji Q4_K_M",
            "published_at": now_iso,
            "status": "watched",
            "user_rating": "up",
            "user_note": "Bardzo konkretne liczby",
            "ai_analysis": {"topics_tags": ["llm", "rtx5070ti", "benchmark"], "fit_score": 9, "value_density": 9},
        },
        {
            "id": "v2",
            "channel_id": "UC_ADHOC_GEM",
            "channel_title": "Hidden Gem",
            "title": "Optymalizacja Ollama i vLLM lokalnie",
            "description": "Praktyczny poradnik konfiguracji GPU",
            "published_at": now_iso,
            "status": "watched",
            "user_rating": "up",
            "user_note": "Super",
            "ai_analysis": {"topics_tags": ["llm", "ollama"], "fit_score": 9, "value_density": 8},
        },
        {
            "id": "v3",
            "channel_id": "UC_CORE_GOOD",
            "channel_title": "Good Tech",
            "title": "Porównanie Qwen 2.5 vs Gemma 3 na lokalnym GPU",
            "description": "Test modeli na RTX 5070 Ti",
            "published_at": now_iso,
            "status": "new",
            "user_rating": None,
            "ai_analysis": {"topics_tags": ["llm", "benchmark"], "fit_score": 8, "value_density": 8},
        },
        # 3 skipped/down videos for UC_CORE_NOISY -> demote suggestion
        {
            "id": "n1",
            "channel_id": "UC_CORE_NOISY",
            "channel_title": "Clickbait News",
            "title": "SZOK! AI ZNISZCZY WSZYSTKO",
            "published_at": now_iso,
            "status": "skipped",
            "user_rating": "down",
            "ai_analysis": {"topics_tags": ["drama"], "fit_score": 2, "value_density": 2},
        },
        {
            "id": "n2",
            "channel_id": "UC_CORE_NOISY",
            "channel_title": "Clickbait News",
            "title": "KONIEC PROGRAMISTÓW 2026",
            "published_at": now_iso,
            "status": "skipped",
            "user_rating": "down",
            "ai_analysis": {"topics_tags": ["drama"], "fit_score": 2, "value_density": 1},
        },
        {
            "id": "n3",
            "channel_id": "UC_CORE_NOISY",
            "channel_title": "Clickbait News",
            "title": "NOWA DRAMA W DOLINIE KRZEMOWEJ",
            "published_at": now_iso,
            "status": "skipped",
            "user_rating": None,
            "ai_analysis": {"topics_tags": ["news"], "fit_score": 3, "value_density": 2},
        },
    ]

    similar = recommender.find_similar_rated_videos(videos[2], [videos[0], videos[1], videos[3]], top_k=2)
    assert len(similar) >= 1
    assert similar[0]["id"] in ("v1", "v2")

    rep = recommender.compute_channel_reputation(channels, videos)
    by_id = {c["id"]: c for c in rep}
    assert by_id["UC_ADHOC_GEM"]["suggestion"] == "promote_to_core"
    assert by_id["UC_CORE_NOISY"]["suggestion"] == "demote_or_mute"

    clusters = recommender.build_topic_clusters(videos, days=14)
    assert len(clusters) >= 1
    assert any(c["channel_count"] >= 2 and "llm" in c["tags"] for c in clusters)


def test_api_end_to_end_with_temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_yt_digest.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    # Mock YouTube enrichment so tests never hit external network
    def fake_enrich(video_id: str, youtube_api_key: str = "", fetch_comments: bool = True):
        return {
            "video_id": video_id,
            "title": "Jak działa FastAPI i SQLite WAL",
            "channel_id": "UC_EXTERNAL_AUTHOR_1234",
            "channel_title": "External Dev",
            "published_at": "2026-12-01T10:00:00+00:00",
            "duration_sec": 720,
            "description": "0:00 Start\n03:00 SQLite WAL\nhttps://github.com/tiangolo/fastapi",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "chapters": [
                {"start_sec": 0, "timestamp": "00:00", "title": "Start"},
                {"start_sec": 180, "timestamp": "03:00", "title": "SQLite WAL"},
            ],
            "links": [{"url": "https://github.com/tiangolo/fastapi", "domain": "github.com", "category": "knowledge"}],
            "comments": [{"author": "DevUser", "text": "WAL mode robi ogromną różnicę przy współbieżności.", "likes": 19}],
            "transcript_text": "[00:00] Cześć dzisiaj omawiamy SQLite WAL i FastAPI.",
            "transcript_lang": "pl",
        }

    monkeypatch.setattr(youtube_service, "fetch_video_enrichment", fake_enrich)

    with TestClient(app) as client:
        # 1. Health
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

        # 2. Import Takeout CSV
        csv_bytes = b"Channel Id,Channel Url,Channel Title\nUC1111111111111111111111,https://www.youtube.com/channel/UC1111111111111111111111,Core Channel\n"
        r = client.post(
            "/api/channels/import-takeout",
            files={"file": ("subscriptions.csv", csv_bytes, "text/csv")},
        )
        assert r.status_code == 200
        assert r.json()["imported"] == 1

        # 3. Create topic
        r = client.post("/api/topics", json={"name": "SQLite & FastAPI", "keywords": "sqlite wal, fastapi"})
        assert r.status_code == 200
        topic_id = r.json()["topic"]["id"]

        # 4. Add external URL (creates channel as adhoc and attaches to topic)
        r = client.post(
            "/api/videos/add-url",
            json={"urls": ["https://www.youtube.com/watch?v=dQw4w9WgXcQ"], "topic_id": topic_id, "auto_enrich": True},
        )
        assert r.status_code == 200
        vid = r.json()["added"][0]["id"]
        assert vid == "dQw4w9WgXcQ"

        # Check external channel saved as adhoc
        ch_res = client.get("/api/channels").json()
        ext = [c for c in ch_res["channels"] if c["id"] == "UC_EXTERNAL_AUTHOR_1234"]
        assert len(ext) == 1
        assert ext[0]["tier"] == "adhoc"

        # 5. Update channel tier & collab radar
        r = client.patch("/api/channels/UC_EXTERNAL_AUTHOR_1234", json={"tier": "watchlist", "track_collabs": True})
        assert r.status_code == 200
        assert r.json()["channel"]["tier"] == "watchlist"
        assert r.json()["channel"]["track_collabs"] == 1

        # 6. Feedback
        r = client.patch(
            f"/api/videos/{vid}/feedback",
            json={"status": "watched", "user_rating": "up", "user_note": "Świetny konkret"},
        )
        assert r.status_code == 200
        assert r.json()["video"]["status"] == "watched"
        assert r.json()["video"]["user_rating"] == "5"

        # 7. Prompt bundle & manual JSON import
        r = client.get(f"/api/videos/{vid}/prompt-bundle")
        assert r.status_code == 200
        assert "Jak działa FastAPI i SQLite WAL" in r.json()["prompt"]

        sample_json = json.dumps(
            {
                "verdict": "watch",
                "fit_score": 9,
                "value_density": 8,
                "one_liner": "Konkretny poradnik o SQLite WAL.",
                "bullets": ["Punkt 1", "Punkt 2", "Punkt 3", "Punkt 4", "Punkt 5"],
                "watch_from_timestamp": "03:00",
                "watch_from_reason": "Od tego momentu zaczyna się konkretna konfiguracja.",
                "chapters_digest": [{"timestamp": "03:00", "title": "SQLite WAL", "takeaway": "Włącz WAL mode."}],
                "comments_insight": "Widzowie potwierdzają wzrost wydajności.",
                "further_reading": [{"label": "Repozytorium", "url_or_topic": "https://github.com/tiangolo/fastapi"}],
                "topics_tags": ["sqlite", "fastapi"],
                "fit_reason": "Pasuje do profilu technicznego.",
            }
        )
        r = client.post(f"/api/videos/{vid}/import-analysis", json={"analysis": sample_json})
        assert r.status_code == 200
        assert r.json()["video"]["ai_analysis"]["verdict"] == "watch"
        assert r.json()["video"]["ai_provider_used"] == "manual"

        # 8. Settings update
        r = client.put("/api/settings", json={"llm_provider": "manual", "rss_days_lookback": "21"})
        assert r.status_code == 200
        assert r.json()["settings"]["llm_provider"] == "manual"
        assert r.json()["settings"]["rss_days_lookback"] == "21"


def test_parse_takeout_zip_and_empty_archive():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "Takeout/YouTube i YouTube Music/subskrypcje/subskrypcje.csv",
            "\ufeffIdentyfikator kanału,Adres URL kanału,Tytuł kanału\n"
            "UC1234567890123456789012,https://www.youtube.com/channel/UC1234567890123456789012,Fireship\n",
        )
        zf.writestr(
            "Takeout/YouTube i YouTube Music/historia/historia oglądania.json",
            json.dumps(
                [
                    {
                        "title": "Watched FastAPI Tutorial",
                        "titleUrl": "https://www.youtube.com/watch?v=abcdefghijk",
                        "subtitles": [
                            {
                                "name": "Fireship",
                                "url": "https://www.youtube.com/channel/UC1234567890123456789012",
                            }
                        ],
                        "time": "2026-12-01T12:00:00.000Z",
                    },
                    {
                        "title": "Obejrzano: Polski materiał",
                        "titleUrl": "https://www.youtube.com/watch?v=12345678901",
                        "subtitles": [{"name": "Kanał PL"}],
                        "time": "2026-12-02T12:00:00.000Z",
                    },
                ]
            ),
        )
    parsed = youtube_service.parse_takeout_upload(buf.getvalue(), "takeout.zip")
    assert parsed["is_empty_takeout_archive"] is False
    assert len(parsed["channels"]) == 1
    assert parsed["channels"][0]["channel_id"] == "UC1234567890123456789012"
    assert len(parsed["watch_history"]) == 2
    assert parsed["watch_history"][0]["title"] == "FastAPI Tutorial"
    assert parsed["watch_history"][1]["title"] == "Polski materiał"

    empty_buf = io.BytesIO()
    with zipfile.ZipFile(empty_buf, "w") as zf:
        zf.writestr("Takeout/archive_browser.html", "<html><body>No data found</body></html>")
    empty_parsed = youtube_service.parse_takeout_upload(empty_buf.getvalue(), "empty.zip")
    assert empty_parsed["is_empty_takeout_archive"] is True
    assert empty_parsed["channels"] == []
    assert empty_parsed["watch_history"] == []


def test_parse_watch_history_html_and_bulk_channels():
    html_bytes = (
        '<div><a href="https://www.youtube.com/watch?v=abcdefghijk">Test &amp; Demo</a><br>'
        '<a href="https://www.youtube.com/channel/UC1234567890123456789012">Author</a><br>'
        '8 gru 2026, 11:29:03 CET<br></div>'
    ).encode("utf-8")
    hist = youtube_service.parse_watch_history_html(html_bytes)
    assert len(hist) == 1
    assert hist[0]["video_id"] == "abcdefghijk"
    assert hist[0]["title"] == "Test & Demo"
    assert hist[0]["channel_id"] == "UC1234567890123456789012"
    assert hist[0]["channel_title"] == "Author"
    assert hist[0]["watched_at"] == "2026-12-08T11:29:03+00:00"

    raw_bulk = """
    <a href="/channel/UC1234567890123456789012">Ch1</a>
    https://www.youtube.com/@Fireship
    contact@example.com
    @3Blue1Brown
    UC1234567890123456789012
    """
    bulk = youtube_service.parse_channels_bulk_text(raw_bulk)
    cids = [b["channel_id"] for b in bulk if b["channel_id"]]
    handles = [b["handle"] for b in bulk if b["handle"]]
    assert cids == ["UC1234567890123456789012"]
    assert handles == ["@Fireship", "@3Blue1Brown"]


def test_api_takeout_zip_bulk_initial_feedback_and_sync_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_v2.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    def fake_enrich(video_id: str, youtube_api_key: str = "", fetch_comments: bool = True):
        return {
            "video_id": video_id,
            "title": f"Video {video_id}",
            "channel_id": "UC9999999999999999999999",
            "channel_title": "Test Creator",
            "published_at": "2026-12-03T10:00:00+00:00",
            "duration_sec": 420,
            "description": "Opis testowy",
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "chapters": [],
            "links": [],
            "comments": [],
            "transcript_text": "Hello world",
            "transcript_lang": "en",
        }

    monkeypatch.setattr(youtube_service, "fetch_video_enrichment", fake_enrich)

    with TestClient(app) as client:
        # 1. Health includes sync_state & settings support auto_sync_on_startup
        h = client.get("/api/health")
        assert h.status_code == 200
        assert "sync_state" in h.json()

        s_res = client.put("/api/settings", json={"auto_sync_on_startup": "0"})
        assert s_res.status_code == 200
        assert s_res.json()["settings"]["auto_sync_on_startup"] == "0"

        # 2. Pre-add an unseen video that will later appear in Takeout watch history
        r_pre = client.post(
            "/api/videos/add-url",
            json={"urls": ["https://www.youtube.com/watch?v=vid11111111"], "auto_enrich": True},
        )
        assert r_pre.status_code == 200
        assert r_pre.json()["added"][0]["status"] == "new"

        # 3. Upload Takeout .zip with subscriptions + watch history (vid11111111 + new vid22222222)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "Takeout/YouTube/subscriptions/subscriptions.csv",
                "Channel Id,Channel Url,Channel Title\n"
                "UCaaaaaaaaaaaaaaaaaaaaaa,https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa,Core Sub\n",
            )
            zf.writestr(
                "Takeout/YouTube/history/watch-history.json",
                json.dumps(
                    [
                        {"title": "Watched Old", "titleUrl": "https://www.youtube.com/watch?v=vid11111111"},
                        {"title": "Watched New", "titleUrl": "https://www.youtube.com/watch?v=vid22222222"},
                    ]
                ),
            )
        r_zip = client.post(
            "/api/channels/import-takeout",
            files={"file": ("takeout.zip", buf.getvalue(), "application/zip")},
        )
        assert r_zip.status_code == 200
        payload = r_zip.json()
        assert payload["imported"] == 1
        assert payload["history_imported"] == 1
        assert payload["marked_watched"] == 1

        # 4. Filter watched_unrated should show both watched videos without rating
        r_unrated = client.get("/api/videos?status=watched_unrated")
        assert r_unrated.status_code == 200
        ids_unrated = {v["id"] for v in r_unrated.json()["videos"]}
        assert {"vid11111111", "vid22222222"}.issubset(ids_unrated)

        # 5. Add URL with initial_status=watched & initial_rating=up
        r_rated = client.post(
            "/api/videos/add-url",
            json={
                "urls": ["https://www.youtube.com/watch?v=vid33333333"],
                "auto_enrich": True,
                "initial_status": "watched",
                "initial_rating": "up",
                "initial_note": "Obejrzane na YT, świetny konkret",
            },
        )
        assert r_rated.status_code == 200
        v3 = r_rated.json()["added"][0]
        assert v3["status"] == "watched"
        assert v3["user_rating"] == "5"
        assert v3["user_note"] == "Obejrzane na YT, świetny konkret"

        # 6. Bulk channel import with UC IDs
        r_bulk = client.post(
            "/api/channels/import-bulk",
            json={
                "text": "https://www.youtube.com/channel/UCbbbbbbbbbbbbbbbbbbbbbb\nUCcccccccccccccccccccccc",
                "tier": "core",
            },
        )
        assert r_bulk.status_code == 200
        assert r_bulk.json()["imported"] == 2


def test_muted_channel_persists_across_takeout_and_hides_from_inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_muted.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    csv_bytes = (
        b"Channel Id,Channel Url,Channel Title\n"
        b"UCcanalplus123456789012,https://www.youtube.com/channel/UCcanalplus123456789012,CANAL+ SPORT\n"
    )

    with TestClient(app) as client:
        r_imp = client.post(
            "/api/channels/import-takeout",
            files={"file": ("subscriptions.csv", csv_bytes, "text/csv")},
        )
        assert r_imp.status_code == 200
        assert r_imp.json()["imported"] == 1

        with db.get_connection(temp_db) as conn:
            db.upsert_video(
                conn,
                video_id="cpvid111111",
                title="Skrót meczu",
                url="https://www.youtube.com/watch?v=cpvid111111",
                channel_id="UCcanalplus123456789012",
                channel_title="CANAL+ SPORT",
                source="rss",
            )

        r_mute = client.patch("/api/channels/UCcanalplus123456789012", json={"tier": "muted"})
        assert r_mute.status_code == 200
        assert r_mute.json()["channel"]["tier"] == "muted"
        assert r_mute.json()["channel"]["track_collabs"] == 0

        # Video is marked skipped and hidden from default Inbox views
        v_all = client.get("/api/videos?status=all").json()["videos"]
        assert all(v["id"] != "cpvid111111" for v in v_all)

        v_active = client.get("/api/videos?status=active").json()["videos"]
        assert all(v["id"] != "cpvid111111" for v in v_active)

        v_muted = client.get("/api/videos?tier=muted&status=all").json()["videos"]
        assert len(v_muted) == 1
        assert v_muted[0]["id"] == "cpvid111111"
        assert v_muted[0]["status"] == "skipped"

        # Re-importing Takeout CSV must keep the channel muted
        r_reimp = client.post(
            "/api/channels/import-takeout",
            files={"file": ("subscriptions.csv", csv_bytes, "text/csv")},
        )
        assert r_reimp.status_code == 200
        channels = client.get("/api/channels").json()["channels"]
        canal = [c for c in channels if c["id"] == "UCcanalplus123456789012"][0]
        assert canal["tier"] == "muted"


def test_find_channel_collabs_native_and_guest_filtering(monkeypatch: pytest.MonkeyPatch):
    sample_hits = [
        # Own channel -> excluded
        {
            "video_id": "ownvid11111",
            "title": "Instytut Kryptografii analizuje rynek",
            "url": "https://www.youtube.com/watch?v=ownvid11111",
            "channel_id": "UCUn8HNJJ4rMGKeQG11cowCg",
            "channel_title": "Instytut Kryptografii",
            "duration_sec": 900,
            "thumbnail_url": "https://i.ytimg.com/vi/ownvid11111/hqdefault.jpg",
        },
        # Primary uploader native collab -> excluded (already in own RSS)
        {
            "video_id": "primvid2222",
            "title": "Bezpieczeństwo w AI",
            "url": "https://www.youtube.com/watch?v=primvid2222",
            "channel_id": None,
            "channel_title": "Instytut Kryptografii i Doktor Górski",
            "duration_sec": 1200,
            "thumbnail_url": "https://i.ytimg.com/vi/primvid2222/hqdefault.jpg",
        },
        # Collaborator native collab -> KEPT as native
        {
            "video_id": "natvid33333",
            "title": "7 zasad Warrena Buffetta",
            "url": "https://www.youtube.com/watch?v=natvid33333",
            "channel_id": None,
            "channel_title": "IK Mikołaj Pecheniuk i Instytut Kryptografii",
            "duration_sec": 1300,
            "thumbnail_url": "https://i.ytimg.com/vi/natvid33333/hqdefault.jpg",
        },
        # Guest interview -> KEPT as guest
        {
            "video_id": "gstvid44444",
            "title": "Rozmowa z Instytut Kryptografii o BTC",
            "url": "https://www.youtube.com/watch?v=gstvid44444",
            "channel_id": "UChosthosthost1234567890",
            "channel_title": "Podcast XYZ",
            "duration_sec": 2400,
            "thumbnail_url": "https://i.ytimg.com/vi/gstvid44444/hqdefault.jpg",
        },
        # Unrelated noise -> excluded
        {
            "video_id": "noisevid555",
            "title": "Losowy film o grach",
            "url": "https://www.youtube.com/watch?v=noisevid555",
            "channel_id": "UCnoise1234567890123456",
            "channel_title": "Inny Kanał",
            "duration_sec": 600,
            "thumbnail_url": "https://i.ytimg.com/vi/noisevid555/hqdefault.jpg",
        },
    ]

    monkeypatch.setattr(youtube_service, "search_youtube_videos", lambda *args, **kwargs: list(sample_hits))

    results = youtube_service.find_channel_collabs(
        channel_id="UCUn8HNJJ4rMGKeQG11cowCg",
        channel_title="Instytut Kryptografii",
        collab_query="Instytut Kryptografii",
        max_results=10,
        time_filter="month",
    )
    assert [r["video_id"] for r in results] == ["natvid33333", "gstvid44444"]
    assert [r["collab_kind"] for r in results] == ["native", "guest"]


def test_api_collab_scan_marks_videos_and_persists_last_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_collabs.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(
            conn,
            channel_id="UC_TARGET_12345678901234",
            title="Inner War Saga",
            tier="core",
            track_collabs=1,
            collab_query="Inner War Saga, Viking Pawlak",
        )

    def fake_find_collabs(channel_id, channel_title, collab_query=None, max_results=10, time_filter="month"):
        return [
            {
                "video_id": "collab11111",
                "title": "Używki i świadomość | Paweł Pawlak",
                "url": "https://www.youtube.com/watch?v=collab11111",
                "channel_id": None,
                "channel_title": "Teorie Tańculi i Inner War Saga",
                "duration_sec": 7800,
                "thumbnail_url": "https://i.ytimg.com/vi/collab11111/hqdefault.jpg",
                "collab_kind": "native",
            }
        ]

    monkeypatch.setattr(youtube_service, "find_channel_collabs", fake_find_collabs)

    with TestClient(app) as client:
        r_scan = client.post("/api/collabs/scan", json={"time_filter": "month"})
        assert r_scan.status_code == 200
        scan_data = r_scan.json()
        assert scan_data["channels_scanned"] == 1
        assert scan_data["added_new"] == 1
        assert scan_data["findings"][0]["collab_kind"] == "native"

        r_list = client.get("/api/videos?source=collab&status=all")
        assert r_list.status_code == 200
        vids = r_list.json()["videos"]
        assert len(vids) == 1
        assert vids[0]["id"] == "collab11111"
        assert vids[0]["collab_for_channel_id"] == "UC_TARGET_12345678901234"
        assert vids[0]["collab_for_channel_title"] == "Inner War Saga"

        r_set = client.get("/api/settings")
        assert r_set.status_code == 200
        assert r_set.json()["settings"]["last_collab_scan_at"] != ""

        r_upd = client.put("/api/settings", json={"auto_collab_scan_daily": "0"})
        assert r_upd.status_code == 200
        assert r_upd.json()["settings"]["auto_collab_scan_daily"] == "0"


def test_call_ollama_payload_and_think_fallback(monkeypatch: pytest.MonkeyPatch):
    captured_payloads: list[dict] = []

    class FakeResponse:
        def __init__(self, status_code: int, payload: dict, text: str = ""):
            self.status_code = status_code
            self._payload = payload
            self.text = text

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("err", request=None, response=self)  # type: ignore[arg-type]

        def json(self):
            return self._payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            captured_payloads.append(dict(json or {}))
            if len(captured_payloads) == 1:
                return FakeResponse(400, {}, text="unknown field: think")
            return FakeResponse(200, {"message": {"content": '{"ok": true}'}})

    monkeypatch.setattr(llm_service.httpx, "AsyncClient", FakeAsyncClient)

    schema = schemas.VideoAnalysisPayload.model_json_schema()
    out = asyncio.run(
        llm_service._call_ollama(
            "http://localhost:11434",
            "gemma4:12b",
            "sys",
            "usr",
            response_schema=schema,
            num_ctx=32768,
            temperature=0.15,
            think=False,
        )
    )
    assert out == '{"ok": true}'
    assert len(captured_payloads) == 2
    assert captured_payloads[0]["options"] == {"temperature": 0.15, "num_ctx": 32768}
    assert captured_payloads[0]["format"] == schema
    assert captured_payloads[0]["think"] is False
    assert "think" not in captured_payloads[1]


def test_ollama_single_shot_vs_structured_map_reduce(monkeypatch: pytest.MonkeyPatch):
    calls: list[dict] = []

    async def fake_call_ollama(base_url, model, system_prompt, user_prompt, json_mode=True, **kwargs):
        calls.append({"model": model, "schema": kwargs.get("response_schema"), "num_ctx": kwargs.get("num_ctx")})
        if kwargs.get("response_schema") == schemas.ChunkExtractionPayload.model_json_schema():
            return json.dumps(
                {
                    "segment_summary": "Fragment o kwantyzacji i VRAM.",
                    "key_points": ["Punkt z chunka [05:00]"],
                    "notable_chapters": [{"timestamp": "05:00", "title": "VRAM", "takeaway": "Mieści się w 12 GB."}],
                    "mentioned_tools_or_refs": ["Ollama"],
                }
            )
        return json.dumps(
            {
                "verdict": "watch",
                "fit_score": 9,
                "value_density": 8,
                "one_liner": "Konkretny test VRAM.",
                "bullets": ["Punkt 1", "Punkt 2", "Punkt 3"],
                "watch_from_timestamp": "05:00",
                "watch_from_reason": "Start konkretów.",
                "chapters_digest": [{"timestamp": "05:00", "title": "VRAM", "takeaway": "100% GPU"}],
                "comments_insight": "Brak pobranych komentarzy.",
                "further_reading": [],
                "topics_tags": ["ollama", "vram"],
                "fit_reason": "Wysoka gęstość.",
            }
        )

    monkeypatch.setattr(llm_service, "_call_ollama", fake_call_ollama)

    settings = {
        "llm_provider": "ollama",
        "ollama_base_url": "http://localhost:11434",
        "ollama_model": "gemma4:12b",
        "ollama_num_ctx": "32768",
        "ollama_temperature": "0.15",
        "ollama_think": "0",
        "taste_profile": "Konkret",
    }

    # 1) Under limit -> single-shot (1 call)
    short_video = {"id": "short1", "title": "Krótki test", "transcript_text": "Ala ma kota.\n" * 500}
    res_short = asyncio.run(llm_service.analyze_video_with_ai(short_video, settings, []))
    assert res_short["verdict"] == "watch"
    assert len(calls) == 1
    assert calls[0]["schema"] == schemas.VideoAnalysisPayload.model_json_schema()

    # 2) Over limit -> structured map + reduce (>1 call)
    calls.clear()
    limit = llm_service.compute_single_shot_char_limit(32768)
    long_video = {"id": "long1", "title": "Długi podcast", "transcript_text": ("Linia transkrypcji testowej.\n" * ((limit // 28) + 600))}
    res_long = asyncio.run(llm_service.analyze_video_with_ai(long_video, settings, []))
    assert res_long["verdict"] == "watch"
    assert len(calls) >= 3
    assert calls[0]["schema"] == schemas.ChunkExtractionPayload.model_json_schema()
    assert calls[-1]["schema"] == schemas.VideoAnalysisPayload.model_json_schema()


def test_hybrid_routing_analysis_vs_synthesis(monkeypatch: pytest.MonkeyPatch):
    used = {"ollama": 0, "gemini": 0}

    async def fake_ollama(*args, **kwargs):
        used["ollama"] += 1
        return json.dumps(
            {
                "verdict": "summary_enough",
                "fit_score": 7,
                "value_density": 7,
                "one_liner": "Lokalna analiza.",
                "bullets": ["A", "B", "C"],
                "watch_from_timestamp": "00:00",
                "watch_from_reason": "Start",
                "chapters_digest": [],
                "comments_insight": "Brak",
                "further_reading": [],
                "topics_tags": ["ai"],
                "fit_reason": "OK",
            }
        )

    async def fake_gemini(*args, **kwargs):
        used["gemini"] += 1
        return "## Porównanie z Gemini"

    monkeypatch.setattr(llm_service, "_call_ollama", fake_ollama)
    monkeypatch.setattr(llm_service, "_call_gemini", fake_gemini)

    base_settings = {
        "llm_provider": "ollama",
        "ollama_model": "gemma4:12b",
        "synthesis_provider": "manual",
        "gemini_api_key": "test-key",
        "gemini_model": "gemini-2.5-flash",
    }

    video = {"id": "v1", "title": "Test", "transcript_text": "Treść"}
    asyncio.run(llm_service.analyze_video_with_ai(video, base_settings, []))
    assert used["ollama"] == 1

    cmp_manual = asyncio.run(llm_service.compare_topic_videos({"name": "AI"}, [video], base_settings))
    assert cmp_manual["mode"] == "manual"
    assert cmp_manual["prompt"] is not None

    taste_manual = asyncio.run(llm_service.synthesize_taste_profile("Profil", [video], base_settings))
    assert taste_manual["mode"] == "manual"

    gemini_settings = {**base_settings, "synthesis_provider": "gemini"}
    cmp_gem = asyncio.run(llm_service.compare_topic_videos({"name": "AI"}, [video], gemini_settings))
    assert cmp_gem["mode"] == "gemini"
    assert used["gemini"] == 1


def test_embeddings_storage_semantic_search_and_clustering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_emb.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    now_iso = datetime.now(timezone.utc).isoformat()
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_CH_A111111111111111", title="Kanał A", tier="core")
        db.upsert_channel(conn, channel_id="UC_CH_B222222222222222", title="Kanał B", tier="core")
        db.upsert_video(
            conn,
            video_id="sem_v1",
            title="Optymalizacja lokalnego GPU pod modele językowe",
            url="https://www.youtube.com/watch?v=sem_v1",
            channel_id="UC_CH_A111111111111111",
            channel_title="Kanał A",
            published_at=now_iso,
            description="Test pamięci VRAM i kwantyzacji.",
        )
        db.upsert_video(
            conn,
            video_id="sem_v2",
            title="Jak skonfigurować kartę graficzną do własnego AI",
            url="https://www.youtube.com/watch?v=sem_v2",
            channel_id="UC_CH_B222222222222222",
            channel_title="Kanał B",
            published_at=now_iso,
            description="Poradnik sprzętowy.",
        )
        db.upsert_video(
            conn,
            video_id="sem_v3",
            title="Przepis na szybki makaron carbonara",
            url="https://www.youtube.com/watch?v=sem_v3",
            channel_id="UC_CH_B222222222222222",
            channel_title="Kanał B",
            published_at=now_iso,
            description="Kuchnia włoska.",
        )

        # Round-trip dense vector check
        db.upsert_video_embedding(conn, "sem_v1", "bge-m3", "h1", [1.0, 0.0, 0.0])
        loaded = db.get_video_embeddings(conn, "bge-m3", ["sem_v1"])
        assert "sem_v1" in loaded
        assert loaded["sem_v1"]["dim"] == 3
        assert db.get_embedding_stats(conn, "bge-m3")["indexed_count"] == 1

    # Mock Ollama /api/embed deterministically based on topic text
    async def fake_embed(base_url, model, texts, **kwargs):
        vecs = []
        for t in texts:
            low = t.lower()
            if "makaron" in low or "kuchnia" in low:
                vecs.append([0.0, 1.0, 0.0])
            else:
                vecs.append([0.95, 0.05, 0.0])
        return vecs

    monkeypatch.setattr(llm_service, "embed_texts_ollama", fake_embed)

    with TestClient(app) as client:
        # 1. Reindex all 3 videos
        r_idx = client.post("/api/embeddings/reindex?force=true")
        assert r_idx.status_code == 200
        assert r_idx.json()["indexed"] == 3
        assert r_idx.json()["total_indexed"] == 3

        # 2. Semantic clusters should group sem_v1 + sem_v2 despite disjoint titles/no tags
        r_cls = client.get("/api/videos/clusters?days=30")
        assert r_cls.status_code == 200
        clusters = r_cls.json()["clusters"]
        assert any({v["id"] for v in c["videos"]} == {"sem_v1", "sem_v2"} for c in clusters)

        # 3. Hybrid semantic search matches sem_v1 & sem_v2 even without exact words
        r_sem = client.get("/api/videos?status=all&q=sprzęt+ai+lokalnie&search_mode=hybrid")
        assert r_sem.status_code == 200
        data_sem = r_sem.json()
        assert data_sem["search_mode_used"] == "hybrid"
        ids_sem = [v["id"] for v in data_sem["videos"]]
        assert "sem_v1" in ids_sem and "sem_v2" in ids_sem
        assert "sem_v3" not in ids_sem
        assert isinstance(data_sem["videos"][0]["semantic_score"], int)

        # 4. Graceful fallback to lexical when embedding call fails
        async def broken_embed(*args, **kwargs):
            raise RuntimeError("Ollama offline")

        monkeypatch.setattr(llm_service, "embed_texts_ollama", broken_embed)
        r_fb = client.get("/api/videos?status=all&q=carbonara&search_mode=hybrid")
        assert r_fb.status_code == 200
        assert r_fb.json()["search_mode_used"] == "lexical_fallback"
        assert [v["id"] for v in r_fb.json()["videos"]] == ["sem_v3"]


def test_ratings_1_to_5_priority_tags_filters_and_pruning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_etap1.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    now_iso = datetime.now(timezone.utc).isoformat()
    old_iso = "2026-09-01T10:00:00+00:00"

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_TEST_MAIN_111111111", title="Test Channel", tier="core")
        db.upsert_video(
            conn,
            video_id="short_key11",
            title="Szybki konkret 10 min",
            url="https://www.youtube.com/watch?v=short_key11",
            channel_id="UC_TEST_MAIN_111111111",
            channel_title="Test Channel",
            published_at=now_iso,
            duration_sec=600,
        )
        db.upsert_video(
            conn,
            video_id="long_later1",
            title="Długi podcast 2h",
            url="https://www.youtube.com/watch?v=long_later1",
            channel_id="UC_TEST_MAIN_111111111",
            channel_title="Test Channel",
            published_at=now_iso,
            duration_sec=7200,
        )
        db.upsert_video(
            conn,
            video_id="old_unrated",
            title="Stary nieoceniony film",
            url="https://www.youtube.com/watch?v=old_unrated",
            channel_id="UC_TEST_MAIN_111111111",
            channel_title="Test Channel",
            published_at=old_iso,
            duration_sec=1200,
        )
        db.upsert_video(
            conn,
            video_id="old_rated11",
            title="Stary oceniony 4/5",
            url="https://www.youtube.com/watch?v=old_rated11",
            channel_id="UC_TEST_MAIN_111111111",
            channel_title="Test Channel",
            published_at=old_iso,
            duration_sec=1200,
            initial_status="watched",
            initial_rating="4",
        )
        topic = db.create_topic(conn, name="Ważny temat")
        db.upsert_video(
            conn,
            video_id="old_topic11",
            title="Stary film w temacie",
            url="https://www.youtube.com/watch?v=old_topic11",
            channel_id="UC_TEST_MAIN_111111111",
            channel_title="Test Channel",
            published_at=old_iso,
            duration_sec=1200,
        )
        db.attach_video_to_topic(conn, topic["id"], "old_topic11")

    with TestClient(app) as client:
        r_fb = client.patch(
            "/api/videos/short_key11/feedback",
            json={"status": "watched", "user_rating": "5", "priority_tag": "key"},
        )
        assert r_fb.status_code == 200
        assert r_fb.json()["video"]["user_rating"] == "5"
        assert r_fb.json()["video"]["priority_tag"] == "key"

        r_fb2 = client.patch(
            "/api/videos/long_later1/feedback",
            json={"priority_tag": "later"},
        )
        assert r_fb2.status_code == 200

        # Filters: priority_tag, rating_filter, duration_filter
        assert [v["id"] for v in client.get("/api/videos?status=all&priority_tag=key").json()["videos"]] == ["short_key11"]
        assert [v["id"] for v in client.get("/api/videos?status=all&duration_filter=le15").json()["videos"]] == ["short_key11"]
        assert [v["id"] for v in client.get("/api/videos?status=all&duration_filter=gt60").json()["videos"]] == ["long_later1"]
        high_ids = {v["id"] for v in client.get("/api/videos?status=all&rating_filter=high").json()["videos"]}
        assert high_ids == {"short_key11", "old_rated11"}

        # Safe pruning (> 30 days): deletes old_unrated, keeps old_rated11 & old_topic11
        r_prune = client.post("/api/videos/prune-old", json={"days": 30})
        assert r_prune.status_code == 200
        assert r_prune.json()["deleted"] == 1
        remaining_ids = {v["id"] for v in client.get("/api/videos?status=all").json()["videos"]}
        assert "old_unrated" not in remaining_ids
        assert "old_rated11" in remaining_ids
        assert "old_topic11" in remaining_ids


def test_chrome_extension_and_daily_digest_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_ext_digest.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    now_iso = datetime.now(timezone.utc).isoformat()
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_CORE_DIG_1111111111", title="Digest Channel", tier="core")
        db.upsert_video(
            conn,
            video_id="digvid11111",
            title="Najważniejszy materiał dnia",
            url="https://www.youtube.com/watch?v=digvid11111",
            channel_id="UC_CORE_DIG_1111111111",
            channel_title="Digest Channel",
            published_at=now_iso,
            duration_sec=720,
        )

    with TestClient(app) as client:
        # 1. Extension watch-event (create + update rating & priority_tag)
        r_ext = client.post(
            "/api/ext/watch-event",
            json={
                "video_id": "extvid22222",
                "title": "Obejrzane na Chrome",
                "channel_id": "UC_EXT_CH_111111111111",
                "channel_title": "External Creator",
                "duration_sec": 800,
                "status": "watched",
                "user_rating": "4",
                "priority_tag": "for_fun",
            },
        )
        assert r_ext.status_code == 200
        assert r_ext.json()["video"]["status"] == "watched"
        assert r_ext.json()["video"]["user_rating"] == "4"
        assert r_ext.json()["video"]["priority_tag"] == "for_fun"

        r_st = client.get("/api/ext/video-state/extvid22222")
        assert r_st.status_code == 200
        assert r_st.json()["exists"] is True
        assert r_st.json()["user_rating"] == "4"

        # 2. Extension sync-history marks digvid11111? No, test with separate unseen video + new history item
        with db.get_connection(temp_db) as conn:
            db.upsert_video(
                conn,
                video_id="histunseen1",
                title="Unseen RSS",
                url="https://www.youtube.com/watch?v=histunseen1",
                channel_id="UC_CORE_DIG_1111111111",
                channel_title="Digest Channel",
                published_at=now_iso,
            )
        r_sync = client.post(
            "/api/ext/sync-history",
            json={
                "items": [
                    {"video_id": "histunseen1", "title": "Unseen RSS"},
                    {"video_id": "histnew2222", "title": "Nowy z historii"},
                ]
            },
        )
        assert r_sync.status_code == 200
        assert r_sync.json()["marked_watched"] == 1
        assert r_sync.json()["added_new"] == 1

        # 2b. Extension liked-playlist sync sets default_rating=4 without overwriting manual 5★
        with db.get_connection(temp_db) as conn:
            db.upsert_video(
                conn,
                video_id="manualfive5",
                title="Manual 5 Star",
                url="https://www.youtube.com/watch?v=manualfive5",
                channel_id="UC_CORE_DIG_1111111111",
                channel_title="Digest Channel",
                published_at=now_iso,
                initial_status="watched",
                initial_rating="5",
            )
        r_liked = client.post(
            "/api/ext/sync-history",
            json={
                "items": [
                    {"video_id": "histunseen1", "title": "Unseen RSS"},
                    {"video_id": "manualfive5", "title": "Manual 5 Star"},
                    {"video_id": "likednew333", "title": "Polubiony na TV"},
                ],
                "default_rating": "4",
                "only_if_unrated": True,
            },
        )
        assert r_liked.status_code == 200
        assert r_liked.json()["rated_updated"] == 2
        assert r_liked.json()["added_new"] == 1
        assert client.get("/api/ext/video-state/histunseen1").json()["user_rating"] == "4"
        assert client.get("/api/ext/video-state/manualfive5").json()["user_rating"] == "5"
        assert client.get("/api/ext/video-state/likednew333").json()["user_rating"] == "4"

        # 3. Generate Daily Digest (analyze_limit=0, manual provider so deterministic without calling local Ollama)
        with db.get_connection(temp_db) as conn:
            db.update_settings(conn, {"llm_provider": "manual"})
        r_dig = client.post("/api/digests/generate", json={"force": True, "analyze_limit": 0})
        assert r_dig.status_code == 200
        digest = r_dig.json()["digest"]
        assert digest["provider_used"] == "deterministic"
        assert len(digest["top_videos"]) >= 1
        assert digest["top_videos"][0]["id"] == "digvid11111"

        r_list = client.get("/api/digests")
        assert r_list.status_code == 200
        assert len(r_list.json()["digests"]) == 1

        r_det = client.get(f"/api/digests/{digest['digest_date']}")
        assert r_det.status_code == 200
        assert len(r_det.json()["videos"]) >= 1


def test_scoped_cors_protects_settings_and_allows_extension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_cors.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    with TestClient(app) as client:
        r_health = client.get("/api/health", headers={"Origin": ext_origin})
        assert r_health.status_code == 200
        assert r_health.headers.get("access-control-allow-origin") == ext_origin
        assert r_health.headers.get("access-control-allow-private-network") == "true"

        r_ext = client.get("/api/ext/video-state/dQw4w9WgXcQ", headers={"Origin": ext_origin})
        assert r_ext.status_code == 200
        assert r_ext.headers.get("access-control-allow-origin") == ext_origin

        r_set = client.get("/api/settings", headers={"Origin": ext_origin})
        assert r_set.status_code == 200
        assert "access-control-allow-origin" not in r_set.headers

        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert r_idx.headers.get("cache-control") == "no-cache"

        # CSRF origin checks on mutating endpoints
        assert client.post("/api/channels/sync-rss", headers={"Origin": "https://evil.example"}).status_code == 403
        assert client.put("/api/settings", json={"rss_days_lookback": "10"}, headers={"Origin": ext_origin}).status_code == 403
        assert client.post(
            "/api/ext/watch-event",
            json={"video_id": "dQw4w9WgXcQ"},
            headers={"Origin": "https://evil.example"},
        ).status_code == 403
        assert client.put(
            "/api/settings",
            json={"rss_days_lookback": "14"},
            headers={"Origin": "http://127.0.0.1:8000"},
        ).status_code == 200


def test_shorts_filtered_in_takeout_extension_and_inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_shorts.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    hist_json = json.dumps(
        [
            {"title": "Watched Short URL", "titleUrl": "https://www.youtube.com/shorts/shortvid111"},
            {"title": "Watched Hashtag #shorts", "titleUrl": "https://www.youtube.com/watch?v=shortvid222"},
            {"title": "Watched Real Video", "titleUrl": "https://www.youtube.com/watch?v=longvid3333"},
        ]
    ).encode("utf-8")
    parsed_hist = youtube_service.parse_watch_history_json(hist_json)
    assert [h["video_id"] for h in parsed_hist] == ["longvid3333"]

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_SHORTS_TEST_11111111", title="Test Ch", tier="core")
        db.upsert_video(
            conn,
            video_id="shortdur444",
            title="Krótki klip",
            url="https://www.youtube.com/watch?v=shortdur444",
            channel_id="UC_SHORTS_TEST_11111111",
            channel_title="Test Ch",
            duration_sec=60,
        )
        db.upsert_video(
            conn,
            video_id="shorttag555",
            title="Szybki tip #shorts",
            url="https://www.youtube.com/watch?v=shorttag555",
            channel_id="UC_SHORTS_TEST_11111111",
            channel_title="Test Ch",
            duration_sec=120,
        )
        db.upsert_video(
            conn,
            video_id="realvid6666",
            title="Pełny materiał 15 min",
            url="https://www.youtube.com/watch?v=realvid6666",
            channel_id="UC_SHORTS_TEST_11111111",
            channel_title="Test Ch",
            duration_sec=900,
        )

    with TestClient(app) as client:
        r_ext = client.post(
            "/api/ext/watch-event",
            json={"video_id": "shortext777", "title": "Short 45s", "duration_sec": 45},
        )
        assert r_ext.status_code == 200
        assert r_ext.json().get("skipped_short") is True

        vids = client.get("/api/videos?status=all").json()["videos"]
        assert [v["id"] for v in vids] == ["realvid6666"]


def test_channel_rules_engine_and_apply_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_rules.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    cid = "UC_CANAL_TEST_12345678"
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id=cid, title="CANAL+ SPORT", tier="core")
        db.update_channel(
            conn,
            cid,
            folder="Sport",
            filter_include_keywords="SKRÓT",
            filter_min_duration_min=5,
            filter_max_duration_min=15,
        )
        db.upsert_video(
            conn,
            video_id="skrot_ok_1",
            title="Real - Barca SKRÓT MECZU",
            url="https://www.youtube.com/watch?v=skrot_ok_1",
            channel_id=cid,
            channel_title="CANAL+ SPORT",
            duration_sec=540,
        )
        db.upsert_video(
            conn,
            video_id="studio_bad",
            title="Liga+ Extra STUDIO po kolejce",
            url="https://www.youtube.com/watch?v=studio_bad",
            channel_id=cid,
            channel_title="CANAL+ SPORT",
            duration_sec=600,
        )
        db.upsert_video(
            conn,
            video_id="skrot_long",
            title="SKRÓT rozszerzony 25 min",
            url="https://www.youtube.com/watch?v=skrot_long",
            channel_id=cid,
            channel_title="CANAL+ SPORT",
            duration_sec=1500,
        )

    with TestClient(app) as client:
        # Partial PATCH changing tier must preserve existing rules and folder
        r_patch = client.patch(f"/api/channels/{cid}", json={"tier": "core"})
        assert r_patch.status_code == 200
        ch = r_patch.json()["channel"]
        assert ch["folder"] == "Sport"
        assert ch["filter_include_keywords"] == "SKRÓT"
        assert ch["filter_min_duration_min"] == 5
        assert ch["filter_max_duration_min"] == 15

        # Apply rules retroactively
        r_apply = client.post(f"/api/channels/{cid}/apply-rules")
        assert r_apply.status_code == 200
        assert r_apply.json()["skipped_count"] == 2
        assert set(r_apply.json()["skipped_videos"]) == {"studio_bad", "skrot_long"}

        active = client.get("/api/videos?status=active").json()["videos"]
        assert [v["id"] for v in active] == ["skrot_ok_1"]


def test_folders_collection_view_and_outside_subs_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_folders_outside.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    # Verify taste + discovery splitter
    prof, disc = llm_service._split_taste_and_discovery(
        "- Lubi konkretne analizy.\nTematy do odkrywania: długowieczność sen, bitcoin makro"
    )
    assert "Lubi konkretne analizy" in prof
    assert disc == "długowieczność sen, bitcoin makro"

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_KRYPTO_111", title="Instytut Kryptografii", tier="core")
        db.upsert_channel(conn, channel_id="UC_ZDR_222", title="Mauricz TV", tier="core")
        db.upsert_channel(conn, channel_id="UC_MUTED_333", title="Meczowy Spam", tier="muted")
        db.upsert_video(
            conn,
            video_id="vid_btc_1",
            title="Bitcoin analiza cyklu makro",
            url="https://www.youtube.com/watch?v=vid_btc_1",
            channel_id="UC_KRYPTO_111",
            channel_title="Instytut Kryptografii",
            duration_sec=900,
        )
        db.upsert_video(
            conn,
            video_id="vid_zdr_1",
            title="Mauricz o śnie i kortyzolu",
            url="https://www.youtube.com/watch?v=vid_zdr_1",
            channel_id="UC_ZDR_222",
            channel_title="Mauricz TV",
            duration_sec=1200,
            initial_rating="5",
        )
        # Cluster match across channels on "bitcoin"
        db.upsert_video(
            conn,
            video_id="vid_zdr_2",
            title="Bitcoin a zdrowie psychiczne tradera",
            url="https://www.youtube.com/watch?v=vid_zdr_2",
            channel_id="UC_ZDR_222",
            channel_title="Mauricz TV",
            duration_sec=800,
        )

    def fake_search(query: str, max_results: int = 10, exclude_channel_id=None, time_filter: str = "all", min_duration_sec: int = 0):
        return [
            {
                "video_id": "sub_hit_1",
                "title": "Film z mojej subskrypcji",
                "url": "https://www.youtube.com/watch?v=sub_hit_1",
                "channel_id": "UC_KRYPTO_111",
                "channel_title": "Instytut Kryptografii",
                "duration_sec": 700,
            },
            {
                "video_id": "muted_hit_2",
                "title": "Film z wyciszonego kanału",
                "url": "https://www.youtube.com/watch?v=muted_hit_2",
                "channel_id": "UC_MUTED_333",
                "channel_title": "Meczowy Spam",
                "duration_sec": 700,
            },
            {
                "video_id": "short_hit_3",
                "title": "Krótki materiał #shorts",
                "url": "https://www.youtube.com/shorts/short_hit_3",
                "channel_id": "UC_OUTSIDE_999",
                "channel_title": "Nowy Autor",
                "duration_sec": 50,
            },
            {
                "video_id": "outside_ok_4",
                "title": "Świetna analiza makro spoza subów",
                "url": "https://www.youtube.com/watch?v=outside_ok_4",
                "channel_id": "UC_OUTSIDE_999",
                "channel_title": "Nowy Autor",
                "duration_sec": 1400,
            },
        ]

    monkeypatch.setattr(youtube_service, "search_youtube_videos", fake_search)

    with TestClient(app) as client:
        r_auto = client.post("/api/channels/auto-folders")
        assert r_auto.status_code == 200
        assert r_auto.json()["assigned"] >= 2

        r_folders = client.get("/api/folders")
        assert r_folders.status_code == 200
        f_names = [f["name"] for f in r_folders.json()["folders"]]
        assert "Krypto" in f_names
        assert "Zdrowie & Medycyna" in f_names

        r_f_vids = client.get("/api/folders/Krypto/videos")
        assert r_f_vids.status_code == 200
        assert [v["id"] for v in r_f_vids.json()["videos"]] == ["vid_btc_1"]
        assert r_f_vids.json()["top5_urls"] == ["https://www.youtube.com/watch?v=vid_btc_1"]

        r_inbox_f = client.get("/api/videos?folder=Krypto&status=all")
        assert [v["id"] for v in r_inbox_f.json()["videos"]] == ["vid_btc_1"]

        r_out = client.post("/api/discover/outside-subs", json={"interests": "bitcoin makro", "max_results": 10})
        assert r_out.status_code == 200
        cands = r_out.json()["candidates"]
        assert [c["video_id"] for c in cands] == ["outside_ok_4"]

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["ratings_since_profile_update"] == 1


def test_digest_day_and_week_including_watched_and_morning_routine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_digest_periods.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    now_iso = datetime.now(timezone.utc).isoformat()
    five_days_ago = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    with db.get_connection(temp_db) as conn:
        db.update_settings(conn, {"llm_provider": "manual"})
        db.upsert_channel(conn, channel_id="UC_DIG_NEW_111", title="Kanał AI", tier="core")
        db.upsert_video(
            conn,
            video_id="new_short_5m",
            title="Szybki przegląd LLM (4 min)",
            url="https://www.youtube.com/watch?v=new_short_5m",
            channel_id="UC_DIG_NEW_111",
            channel_title="Kanał AI",
            published_at=now_iso,
            duration_sec=240,
            initial_status="new",
        )
        db.upsert_video(
            conn,
            video_id="watched_today_1",
            title="Obejrzany dzisiaj wykład o badaniach",
            url="https://www.youtube.com/watch?v=watched_today_1",
            channel_id="UC_DIG_NEW_111",
            channel_title="Kanał AI",
            published_at=now_iso,
            duration_sec=1100,
            initial_status="watched",
            initial_rating="5",
        )
        db.upsert_video(
            conn,
            video_id="week_old_1",
            title="Analiza sprzed 5 dni",
            url="https://www.youtube.com/watch?v=week_old_1",
            channel_id="UC_DIG_NEW_111",
            channel_title="Kanał AI",
            published_at=five_days_ago,
            duration_sec=900,
            initial_status="watched",
            initial_rating="4",
        )
        db.upsert_video(
            conn,
            video_id="skipped_hide_1",
            title="Pominięty materiał",
            url="https://www.youtube.com/watch?v=skipped_hide_1",
            channel_id="UC_DIG_NEW_111",
            channel_title="Kanał AI",
            published_at=now_iso,
            duration_sec=600,
            initial_status="skipped",
        )

    with TestClient(app) as client:
        # 5-min duration filter in Inbox
        r_le5 = client.get("/api/videos?status=all&duration_filter=le5")
        assert [v["id"] for v in r_le5.json()["videos"]] == ["new_short_5m"]

        # Day digest including watched
        r_day = client.post(
            "/api/digests/generate",
            json={"force": True, "period": "day", "include_watched": True, "analyze_limit": 0},
        )
        assert r_day.status_code == 200
        day_dig = r_day.json()["digest"]
        day_ids = [v["id"] for v in day_dig["top_videos"]]
        assert "new_short_5m" in day_ids
        assert "watched_today_1" in day_ids
        assert "skipped_hide_1" not in day_ids
        assert "Już obejrzane" in day_dig["summary_md"]

        # Week digest saved under separate _7d key
        r_week = client.post(
            "/api/digests/generate",
            json={"force": True, "period": "week", "include_watched": True, "analyze_limit": 0},
        )
        assert r_week.status_code == 200
        week_dig = r_week.json()["digest"]
        assert week_dig["digest_date"].endswith("_7d")
        week_ids = [v["id"] for v in week_dig["top_videos"]]
        assert "week_old_1" in week_ids

        # Both exist in digests list
        r_all = client.get("/api/digests")
        assert len(r_all.json()["digests"]) == 2

        # Morning routine 1-click endpoint
        r_morn = client.post("/api/automations/morning-routine")
        assert r_morn.status_code == 200
        assert r_morn.json()["digest"]["digest_date"] == day_dig["digest_date"]


def test_smart_topics_auto_sync_anti_slop_and_channel_hygiene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_smart_hygiene.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    # Anti-slop filter checks
    assert recommender.is_slop_or_drama("MEGA AFERA NA YOUTUBE! SZOKUJĄCE WYZNANIE")[0] is True
    assert recommender.is_slop_or_drama("SZOK! NIE UWIERZYSZ CO SIĘ STAŁO!!!!")[0] is True
    assert recommender.is_slop_or_drama("ARSENAL - TOTTENHAM SKRÓT MECZU PREMIER LEAGUE")[0] is False
    assert recommender.is_slop_or_drama("Analiza cyklu Bitcoin makro 2026")[0] is False

    # Granular 21 folders check
    assert len(recommender.DEFAULT_FOLDERS) >= 20
    assert recommender.suggest_folder_for_channel("Kanał Zero") == "Publicystyka & Polityka"
    assert recommender.suggest_folder_for_channel("Astrofaza") == "Nauka & Kosmos"
    assert recommender.suggest_folder_for_channel("Jeff Nippard") == "Trening & Siłownia"

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_LOW_111", title="Ignorowany Kanał", tier="core")
        db.upsert_channel(conn, channel_id="UC_RISE_222", title="Świetny Spoza", tier="adhoc")
        db.upsert_channel(conn, channel_id="UC_LLM_333", title="AI Praktycznie", tier="core")
        for idx in range(3):
            db.upsert_video(
                conn,
                video_id=f"low_{idx}",
                title=f"Stary odcinek {idx}",
                url=f"https://www.youtube.com/watch?v=low_{idx}",
                channel_id="UC_LOW_111",
                channel_title="Ignorowany Kanał",
                initial_status="new",
            )
        db.upsert_video(
            conn,
            video_id="rise_ok_1",
            title="Lokalne LLM Ollama i RTX 5070 Ti",
            url="https://www.youtube.com/watch?v=rise_ok_1",
            channel_id="UC_RISE_222",
            channel_title="Świetny Spoza",
            initial_status="watched",
            initial_rating="5",
        )
        db.upsert_video(
            conn,
            video_id="ai_sub_1",
            title="Nowy Claude i modele AI w praktyce",
            url="https://www.youtube.com/watch?v=ai_sub_1",
            channel_id="UC_LLM_333",
            channel_title="AI Praktycznie",
            initial_status="new",
        )

    def fake_search_popular(query: str, max_results: int = 10, exclude_channel_id=None, time_filter: str = "all", min_duration_sec: int = 0):
        return [
            {
                "video_id": "drama_1",
                "title": "WIELKA DRAMA AI i AFERA W INTERNECIE!!!",
                "url": "https://www.youtube.com/watch?v=drama_1",
                "channel_id": "UC_DRAMA_X",
                "channel_title": "Plotek",
                "duration_sec": 700,
                "view_count": 900000,
            },
            {
                "video_id": "good_low_views",
                "title": "Praktyczne wdrożenie AI LLM",
                "url": "https://www.youtube.com/watch?v=good_low_views",
                "channel_id": "UC_GOOD_A",
                "channel_title": "Kanał A",
                "duration_sec": 1200,
                "view_count": 1500,
            },
            {
                "video_id": "good_popular",
                "title": "Lokalne LLM i AI benchmark 2026",
                "url": "https://www.youtube.com/watch?v=good_popular",
                "channel_id": "UC_GOOD_B",
                "channel_title": "Kanał B",
                "duration_sec": 1500,
                "view_count": 180000,
            },
        ]

    monkeypatch.setattr(youtube_service, "search_youtube_videos", fake_search_popular)

    with TestClient(app) as client:
        r_sug = client.get("/api/topics/suggestions")
        assert r_sug.status_code == 200
        sugs = r_sug.json()["suggestions"]
        assert any("Lokalne AI" in s["name"] and s["matching_count"] >= 2 for s in sugs)

        ai_preset = next(s for s in sugs if "Lokalne AI" in s["name"])
        r_create = client.post("/api/topics", json={"name": ai_preset["name"], "keywords": ai_preset["keywords"]})
        tid = r_create.json()["topic"]["id"]

        r_sync = client.post("/api/topics/auto-sync")
        assert r_sync.status_code == 200
        assert r_sync.json()["attached"] >= 2
        t_det = client.get(f"/api/topics/{tid}").json()["topic"]
        assert {v["id"] for v in t_det["videos"]} == {"rise_ok_1", "ai_sub_1"}

        # Outside discovery sorts popular + fit first and strips slop/drama
        r_out = client.post(
            "/api/discover/outside-subs",
            json={"topic_id": tid, "max_results": 10, "filter_slop": True, "sort_mode": "popular_fit"},
        )
        assert r_out.status_code == 200
        assert r_out.json()["slop_filtered_count"] >= 1
        assert [c["video_id"] for c in r_out.json()["candidates"]] == ["good_popular", "good_low_views"]

        # Channel hygiene
        r_hyg = client.get("/api/channels/hygiene")
        assert r_hyg.status_code == 200
        hyg = r_hyg.json()
        assert any(c["id"] == "UC_LOW_111" for c in hyg["low_engagement_core"])
        assert any(c["id"] == "UC_RISE_222" for c in hyg["rising_outside"])


def test_ext_sync_watch_later_and_channel_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_wl_ch_discover.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    assert len(recommender.SMART_TOPIC_PRESETS) >= 24

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_CORE_SKIP_1", title="Sub Ignorowany", tier="core")
        db.upsert_channel(conn, channel_id="UC_MUTED_SKIP_2", title="Wyciszony", tier="muted")
        db.upsert_channel(conn, channel_id="UC_CORE_ZERO_1", title="Kanał Zero Akcji", tier="core")
        for idx in range(2):
            db.upsert_video(
                conn,
                video_id=f"ign_vid_00{idx + 1}",
                title=f"Ignorowany {idx}",
                url=f"https://www.youtube.com/watch?v=ign_vid_00{idx + 1}",
                channel_id="UC_CORE_ZERO_1",
                channel_title="Kanał Zero Akcji",
                initial_status="new",
            )
        db.upsert_video(
            conn,
            video_id="skip_lik_01",
            title="Stary pominięty ale polubiony",
            url="https://www.youtube.com/watch?v=skip_lik_01",
            channel_id="UC_CORE_SKIP_1",
            channel_title="Sub Ignorowany",
            initial_status="skipped",
        )
        db.upsert_video(
            conn,
            video_id="new_wl_0001",
            title="Nowy do Watch Later",
            url="https://www.youtube.com/watch?v=new_wl_0001",
            channel_id="UC_CORE_SKIP_1",
            channel_title="Sub Ignorowany",
            initial_status="new",
        )

    def fake_search_channels(query: str, max_results: int = 10, exclude_channel_id=None, time_filter: str = "all", min_duration_sec: int = 0):
        return [
            {
                "video_id": "core_vid_99",
                "title": "Z mojej subskrypcji",
                "url": "https://www.youtube.com/watch?v=core_vid_99",
                "channel_id": "UC_CORE_SKIP_1",
                "channel_title": "Sub Ignorowany",
                "duration_sec": 700,
                "view_count": 50000,
            },
            {
                "video_id": "slop_vid_88",
                "title": "WIELKA AFERA I DRAMA!!!",
                "url": "https://www.youtube.com/watch?v=slop_vid_88",
                "channel_id": "UC_SLOP_88",
                "channel_title": "Plotki",
                "duration_sec": 700,
                "view_count": 300000,
            },
            {
                "video_id": "ext_vid_001",
                "title": "Świetny kanał o badaniach naukowych",
                "url": "https://www.youtube.com/watch?v=ext_vid_001",
                "channel_id": "UC_EXT_NEW_11111111111",
                "channel_title": "Nauka Pro",
                "duration_sec": 1200,
                "view_count": 120000,
            },
            {
                "video_id": "ext_vid_002",
                "title": "Kolejny materiał Nauka Pro",
                "url": "https://www.youtube.com/watch?v=ext_vid_002",
                "channel_id": "UC_EXT_NEW_11111111111",
                "channel_title": "Nauka Pro",
                "duration_sec": 1100,
                "view_count": 80000,
            },
        ]

    monkeypatch.setattr(youtube_service, "search_youtube_videos", fake_search_channels)

    with TestClient(app) as client:
        # 1. Watch Later sync (target_status=to_watch)
        r_wl = client.post(
            "/api/ext/sync-history",
            json={
                "items": [
                    {"video_id": "new_wl_0001", "title": "Nowy do Watch Later"},
                    {"video_id": "wl_brand_02", "title": "Zupełnie nowy z WL"},
                ],
                "target_status": "to_watch",
            },
        )
        assert r_wl.status_code == 200
        assert r_wl.json()["marked_to_watch"] == 1
        assert r_wl.json()["added_new"] == 1
        assert client.get("/api/ext/video-state/new_wl_0001").json()["status"] == "to_watch"
        assert client.get("/api/ext/video-state/wl_brand_02").json()["status"] == "to_watch"

        # 2. Liked playlist sync promotes even previously skipped video to watched + 4★
        r_ll = client.post(
            "/api/ext/sync-history",
            json={
                "items": [{"video_id": "skip_lik_01", "title": "Stary pominięty ale polubiony"}],
                "target_status": "watched",
                "default_rating": "4",
                "only_if_unrated": True,
            },
        )
        assert r_ll.status_code == 200
        assert r_ll.json()["marked_watched"] == 1
        assert r_ll.json()["rated_updated"] == 1
        st = client.get("/api/ext/video-state/skip_lik_01").json()
        assert st["status"] == "watched"
        assert st["user_rating"] == "4"

        # 3. Hygiene detects low engagement from 2 unwatched videos
        r_hyg = client.get("/api/channels/hygiene")
        assert r_hyg.status_code == 200
        assert any(c["id"] == "UC_CORE_ZERO_1" for c in r_hyg.json()["low_engagement_core"])

        # 4. Channel discovery groups unique external non-slop channels
        r_disc = client.post("/api/channels/discover-suggested", json={"interests": "nauka badania"})
        assert r_disc.status_code == 200
        data = r_disc.json()
        assert data["slop_filtered_count"] >= 1
        assert [c["channel_id"] for c in data["channels"]] == ["UC_EXT_NEW_11111111111"]
        assert data["channels"][0]["hits_count"] == 2


def test_security_hardening_headers_ssrf_and_ext_pinning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_sec.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    # Zip Bomb guard
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Takeout/YouTube/subscriptions.csv", "Channel Id,Channel Url,Channel Title\nUC1234567890123456789012,https://www.youtube.com/channel/UC1234567890123456789012,OkCh\n")
    monkeypatch.setattr(youtube_service, "MAX_TAKEOUT_ZIP_TOTAL_BYTES", 20)
    with pytest.raises(ValueError, match="limit"):
        youtube_service.parse_takeout_upload(buf.getvalue(), "takeout.zip")

    with TestClient(app) as client:
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert r_idx.headers.get("x-content-type-options") == "nosniff"
        assert r_idx.headers.get("x-frame-options") == "DENY"
        assert r_idx.headers.get("referrer-policy") == "no-referrer"
        assert "script-src 'self'" in (r_idx.headers.get("content-security-policy") or "")
        assert "https://*.ytimg.com" in (r_idx.headers.get("content-security-policy") or "")

        # SSRF protection on ollama_base_url
        assert client.put("/api/settings", json={"ollama_base_url": "http://169.254.169.254/latest"}).status_code == 400
        assert client.put("/api/settings", json={"ollama_base_url": "https://evil.example"}).status_code == 400
        assert client.put("/api/settings", json={"ollama_base_url": "http://127.0.0.1:11434"}).status_code == 200
        assert client.put("/api/settings", json={"ollama_base_url": "http://100.80.10.5:11434"}).status_code == 200

        # Extension ID pinning
        pinned_id = "a" * 32
        other_id = "b" * 32
        assert client.put("/api/settings", json={"allowed_extension_id": pinned_id}).status_code == 200
        assert client.post(
            "/api/ext/watch-event",
            json={"video_id": "dQw4w9WgXcQ"},
            headers={"Origin": f"chrome-extension://{other_id}"},
        ).status_code == 403
        assert client.post(
            "/api/ext/watch-event",
            json={"video_id": "dQw4w9WgXcQ"},
            headers={"Origin": f"chrome-extension://{pinned_id}"},
        ).status_code == 200


def test_ext_sync_links_channel_by_title_and_repairs_corrupted_title(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_repair.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_HUB_1234567890123456", title="Andrew Huberman", tier="core")
        db.upsert_video(
            conn,
            video_id="hubvid00001",
            title="WATCHED2:20:22Now playing",
            url="https://www.youtube.com/watch?v=hubvid00001",
            channel_id=None,
            channel_title="Andrew Huberman",
            initial_status="to_watch",
        )

    with TestClient(app) as client:
        res = client.post(
            "/api/ext/sync-history",
            json={
                "items": [
                    {
                        "video_id": "hubvid00001",
                        "title": "Science of Motivation & Drive",
                        "channel_id": None,
                        "channel_title": "Andrew Huberman",
                        "duration_sec": 8422,
                    },
                    {
                        "video_id": "hubvid00002",
                        "title": "18:20",
                        "channel_id": None,
                        "channel_title": "Andrew Huberman",
                    },
                ],
                "target_status": "watched",
            },
        )
        assert res.status_code == 200
        assert res.json()["titles_repaired"] == 1

        with db.get_connection(temp_db) as conn:
            v1 = db.get_video(conn, "hubvid00001")
            v2 = db.get_video(conn, "hubvid00002")
            assert v1 is not None and v1["title"] == "Science of Motivation & Drive"
            assert v1["channel_id"] == "UC_HUB_1234567890123456"
            assert v1["channel_tier"] == "core"
            assert v1["duration_sec"] == 8422
            assert v2 is not None and v2["title"] == "Film hubvid00002"
            assert v2["channel_id"] == "UC_HUB_1234567890123456"


def test_mega_channel_series_format_and_per_video_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_mega.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    assert recommender.extract_series_name("ZŁOTO I BITCOIN W KRYZYSIE | RYNKI OD ZERA", "Kanał Zero") == "RYNKI OD ZERA"
    assert recommender.extract_series_name("GODZINA ZERO #223: ROZMOWA TYGODNIA", "Kanał Zero") == "GODZINA ZERO"
    assert recommender.detect_content_format("GODZINA ZERO #223: DEBATA LIVE", "Kanał Zero", 5400) == "live"
    assert recommender.detect_content_format("Wywiad o ekonomii i giełdzie", "Kanał Zero", 4200) == "podcast"

    now_iso = datetime.now(timezone.utc).isoformat()
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_MEGA_ZERO_1111111111", title="Kanał Zero", tier="core")
        db.update_channel(conn, "UC_MEGA_ZERO_1111111111", folder="Publicystyka & Polityka", is_mega_channel=True)
        db.upsert_video(
            conn,
            video_id="mega_btc_01",
            title="BITCOIN I ALTCOINY W HOSSIE | RYNKI OD ZERA",
            url="https://www.youtube.com/watch?v=mega_btc_01",
            channel_id="UC_MEGA_ZERO_1111111111",
            channel_title="Kanał Zero",
            published_at=now_iso,
            duration_sec=1800,
            description="Analiza on-chain blockchain Bitcoin.",
        )
        db.upsert_video(
            conn,
            video_id="mega_live_2",
            title="PORANNE ROZMOWY ZERO: TRANSMISJA LIVE",
            url="https://www.youtube.com/watch?v=mega_live_2",
            channel_id="UC_MEGA_ZERO_1111111111",
            channel_title="Kanał Zero",
            published_at=now_iso,
            duration_sec=5000,
        )

    with TestClient(app) as client:
        r_bf = client.post("/api/channels/backfill-metadata")
        assert r_bf.status_code == 200
        assert r_bf.json()["videos_updated"] == 2
        assert r_bf.json()["per_video_folders_assigned"] >= 1

        # Bitcoin video from mega-channel lands in Krypto folder via video_folder override
        r_f = client.get("/api/folders/Krypto/videos?status=active")
        assert r_f.status_code == 200
        ids_krypto = [v["id"] for v in r_f.json()["videos"]]
        assert "mega_btc_01" in ids_krypto

        # Content format filter: not_live hides mega_live_2
        r_nl = client.get("/api/videos?content_format=not_live")
        assert r_nl.status_code == 200
        assert [v["id"] for v in r_nl.json()["videos"]] == ["mega_btc_01"]

        # Enable filter_exclude_live rule & apply -> mega_live_2 becomes skipped
        r_rule = client.patch("/api/channels/UC_MEGA_ZERO_1111111111", json={"filter_exclude_live": True})
        assert r_rule.status_code == 200
        r_app = client.post("/api/channels/UC_MEGA_ZERO_1111111111/apply-rules")
        assert r_app.status_code == 200
        assert r_app.json()["skipped_count"] == 1
        assert client.get("/api/videos/mega_live_2").json()["video"]["status"] == "skipped"


def test_channel_analytics_3_6_threshold_and_explore_tier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_analytics_36.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    assert youtube_service.is_corrupted_ext_title("LIVE") is True
    assert youtube_service.is_corrupted_ext_title("Film JGjE7SzVNus") is True

    now_iso = datetime.now(timezone.utc).isoformat()
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_WEAK_CORE_1111111111", title="Słaby Kanał", tier="core")
        db.upsert_channel(conn, channel_id="UC_TRIAL_WL_11111111111", title="Kanał Na Próbie", tier="core")
        db.update_channel(conn, "UC_TRIAL_WL_11111111111", tier="watchlist")

        # 2 dated videos + 1 undated bulk import -> avg = 3.5 (< 3.6 => weak_rating), videos_30d == 2
        db.upsert_video(
            conn,
            video_id="weak_vid_01",
            title="Średni film 1",
            url="https://www.youtube.com/watch?v=weak_vid_01",
            channel_id="UC_WEAK_CORE_1111111111",
            channel_title="Słaby Kanał",
            published_at=now_iso,
            initial_status="watched",
            initial_rating="4",
        )
        db.upsert_video(
            conn,
            video_id="weak_vid_02",
            title="Słabszy film 2",
            url="https://www.youtube.com/watch?v=weak_vid_02",
            channel_id="UC_WEAK_CORE_1111111111",
            channel_title="Słaby Kanał",
            published_at=now_iso,
            initial_status="watched",
            initial_rating="3",
        )
        db.upsert_video(
            conn,
            video_id="undated_bk1",
            title="Import bez daty publikacji",
            url="https://www.youtube.com/watch?v=undated_bk1",
            channel_id="UC_WEAK_CORE_1111111111",
            channel_title="Słaby Kanał",
            published_at=None,
            initial_status="new",
        )
        db.upsert_video(
            conn,
            video_id="wl_explore1",
            title="Do sprawdzenia WL",
            url="https://www.youtube.com/watch?v=wl_explore1",
            channel_id="UC_TRIAL_WL_11111111111",
            channel_title="Kanał Na Próbie",
            published_at=now_iso,
            initial_status="to_watch",
        )
        db.upsert_video(
            conn,
            video_id="adhoc_exp_1",
            title="Zewnętrzny film Watch Later",
            url="https://www.youtube.com/watch?v=adhoc_exp_1",
            channel_id=None,
            channel_title="Gość Zewnętrzny",
            published_at=now_iso,
            initial_status="to_watch",
        )

    with TestClient(app) as client:
        r_ch = client.get("/api/channels")
        assert r_ch.status_code == 200
        chs = {c["id"]: c for c in r_ch.json()["channels"]}
        weak_ch = chs["UC_WEAK_CORE_1111111111"]
        assert weak_ch["stats"]["avg_rating"] == 3.5
        assert weak_ch["stats"]["videos_30d"] == 2  # undated_bk1 excluded
        assert weak_ch["time_verdict"] == "weak_rating"
        assert weak_ch["suggestion"] == "demote_or_mute"

        trial_ch = chs["UC_TRIAL_WL_11111111111"]
        assert trial_ch["trial_started_at"] is not None
        assert trial_ch["days_on_trial"] == 0

        # Tier isolation: core hides explore videos; explore returns adhoc + watchlist only
        core_ids = {v["id"] for v in client.get("/api/videos?status=active&tier=core").json()["videos"]}
        assert core_ids == {"undated_bk1"}
        explore_ids = {v["id"] for v in client.get("/api/videos?status=active&tier=explore").json()["videos"]}
        assert explore_ids == {"wl_explore1", "adhoc_exp_1"}


def test_discovery_dismiss_and_seen_exclusion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_disc_seen.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    def fake_search(query: str, max_results: int = 10, exclude_channel_id=None, time_filter: str = "all", min_duration_sec: int = 0):
        return [
            {
                "video_id": "disc_keep_1",
                "title": "Dobra analiza bitcoin makro",
                "url": "https://www.youtube.com/watch?v=disc_keep_1",
                "channel_id": "UC_EXT_DIS_11111111111",
                "channel_title": "Makro Pro",
                "duration_sec": 900,
                "view_count": 50000,
            },
            {
                "video_id": "disc_dism_2",
                "title": "Kolejna analiza bitcoin",
                "url": "https://www.youtube.com/watch?v=disc_dism_2",
                "channel_id": "UC_EXT_DIS_22222222222",
                "channel_title": "Crypto Info",
                "duration_sec": 800,
                "view_count": 30000,
            },
        ]

    monkeypatch.setattr(youtube_service, "search_youtube_videos", fake_search)

    with TestClient(app) as client:
        r_dis = client.post("/api/discover/dismiss", json={"video_id": "disc_dism_2"})
        assert r_dis.status_code == 200

        # First search excludes dismissed disc_dism_2 and returns disc_keep_1
        r1 = client.post("/api/discover/outside-subs", json={"interests": "bitcoin makro", "exclude_seen": True})
        assert r1.status_code == 200
        assert [c["video_id"] for c in r1.json()["candidates"]] == ["disc_keep_1"]
        assert r1.json()["seen_filtered_count"] >= 1

        # Second search excludes already-shown disc_keep_1 as well!
        r2 = client.post("/api/discover/outside-subs", json={"interests": "bitcoin makro", "exclude_seen": True})
        assert r2.status_code == 200
        assert r2.json()["candidates"] == []
        assert r2.json()["seen_filtered_count"] >= 2


def test_priority_vip_channels_scroll_impressions_and_21_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_vip_scroll.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    # 21-folder granular routing verification
    assert recommender.suggest_folder_for_channel("GAMETIME HIGHLIGHTS") == "NBA, NFL & Sporty USA"
    assert recommender.suggest_folder_for_channel("Chess.com: Polska") == "Szachy & Gry Logiczne"
    assert recommender.suggest_folder_for_channel("BraciaRodzen") == "Zdrowie & Medycyna"
    assert recommender.suggest_folder_for_channel("Rick Beato") == "Muzyka & Koncerty"

    now_iso = datetime.now(timezone.utc).isoformat()
    older_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_VIP_CH_111111111111", title="Kanał Zero", tier="core")
        db.upsert_channel(conn, channel_id="UC_SCROLL_CH_222222222", title="Przewijany Kanał", tier="core")
        db.upsert_video(
            conn,
            video_id="vip_ser_001",
            title="Wybory i gospodarka | GODZINA ZERO",
            url="https://www.youtube.com/watch?v=vip_ser_001",
            channel_id="UC_VIP_CH_111111111111",
            channel_title="Kanał Zero",
            published_at=older_iso,
            initial_status="new",
            series_name="GODZINA ZERO",
            content_format="vod",
        )
        db.upsert_video(
            conn,
            video_id="vip_ser_002",
            title="Debata budżetowa | GODZINA ZERO",
            url="https://www.youtube.com/watch?v=vip_ser_002",
            channel_id="UC_VIP_CH_111111111111",
            channel_title="Kanał Zero",
            published_at=older_iso,
            initial_status="new",
            series_name="GODZINA ZERO",
            content_format="vod",
        )
        for idx in range(4):
            db.upsert_video(
                conn,
                video_id=f"scr_vid_00{idx + 1}",
                title=f"Przewijany film {idx + 1}",
                url=f"https://www.youtube.com/watch?v=scr_vid_00{idx + 1}",
                channel_id="UC_SCROLL_CH_222222222",
                channel_title="Przewijany Kanał",
                published_at=now_iso,
                initial_status="new",
            )
        old_iso = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        db.upsert_video(
            conn,
            video_id="scr_wat_005",
            title="Obejrzany — nie nabija scroll",
            url="https://www.youtube.com/watch?v=scr_wat_005",
            channel_id="UC_SCROLL_CH_222222222",
            channel_title="Przewijany Kanał",
            published_at=old_iso,
            initial_status="watched",
        )

    with TestClient(app) as client:
        # 1. VIP toggle & priority tier/sort
        r_vip = client.patch("/api/channels/UC_VIP_CH_111111111111", json={"is_priority_channel": True})
        assert r_vip.status_code == 200
        assert r_vip.json()["channel"]["is_priority_channel"] == 1

        r_only_vip = client.get("/api/videos?tier=priority")
        assert r_only_vip.status_code == 200
        assert {v["id"] for v in r_only_vip.json()["videos"]} == {"vip_ser_001", "vip_ser_002"}
        assert "auto_tags" in r_only_vip.json()["videos"][0]

        r_sort_vip = client.get("/api/videos?status=active&sort=priority_desc")
        assert r_sort_vip.status_code == 200
        assert r_sort_vip.json()["videos"][0]["channel_is_priority"] == 1

        # 2. Series endpoint lists recurring series hashtags
        r_ser = client.get("/api/videos/series?tier=core")
        assert r_ser.status_code == 200
        assert r_ser.json()["series"][0]["series"] == "GODZINA ZERO"
        assert r_ser.json()["series"][0]["count"] == 2

        # 3. Record impressions: updates only 'new' videos (4), ignores watched (1)
        r_imp = client.post(
            "/api/videos/record-impressions",
            json={"video_ids": ["scr_vid_001", "scr_vid_002", "scr_vid_003", "scr_vid_004", "scr_wat_005"]},
        )
        assert r_imp.status_code == 200
        assert r_imp.json()["updated"] == 4

        # Check scroll-by verdict & hygiene
        r_ch = client.get("/api/channels")
        chs = {c["id"]: c for c in r_ch.json()["channels"]}
        scr_ch = chs["UC_SCROLL_CH_222222222"]
        assert scr_ch["stats"]["scrolled_past_videos"] == 4
        assert scr_ch["time_verdict"] == "time_waster"
        assert "przewijane" in scr_ch["time_verdict_label"]

        r_hyg = client.get("/api/channels/hygiene")
        assert any(c["id"] == "UC_SCROLL_CH_222222222" for c in r_hyg.json()["low_engagement_core"])


def test_tailscale_origin_guard_and_pwa_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_tailscale_pwa.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    monkeypatch.delenv("YT_DIGEST_ALLOW_TAILSCALE", raising=False)
    db.init_db(temp_db)

    with TestClient(app) as client:
        # Tailscale origins blocked by default when YT_DIGEST_ALLOW_TAILSCALE is unset
        assert (
            client.put(
                "/api/settings",
                json={"rss_days_lookback": "14"},
                headers={"Origin": "https://laptop.tail123.ts.net"},
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/settings",
                json={"rss_days_lookback": "14"},
                headers={"Origin": "http://100.100.10.20:8000"},
            ).status_code
            == 403
        )

        # Enabled Tailscale mode accepts *.ts.net and CGNAT 100.64.0.0/10, rejects spoofed/public/LAN
        monkeypatch.setenv("YT_DIGEST_ALLOW_TAILSCALE", "1")
        assert (
            client.put(
                "/api/settings",
                json={"rss_days_lookback": "14"},
                headers={"Origin": "https://laptop.tail123.ts.net"},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/settings",
                json={"rss_days_lookback": "14"},
                headers={"Origin": "http://100.100.10.20:8000"},
            ).status_code
            == 200
        )
        assert (
            client.put(
                "/api/settings",
                json={"rss_days_lookback": "14"},
                headers={"Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/settings",
                json={"rss_days_lookback": "14"},
                headers={"Origin": "https://fake.ts.net.evil.com"},
            ).status_code
            == 403
        )
        assert (
            client.put(
                "/api/settings",
                json={"rss_days_lookback": "14"},
                headers={"Origin": "http://192.168.1.50:8000"},
            ).status_code
            == 403
        )

        # PWA assets & headers
        r_man = client.get("/manifest.webmanifest")
        assert r_man.status_code == 200
        assert r_man.json()["display"] == "standalone"

        r_sw = client.get("/sw.js")
        assert r_sw.status_code == 200
        assert r_sw.headers.get("service-worker-allowed") == "/"

        assert client.get("/static/icon.svg").status_code == 200
        assert client.get("/static/icon-192.png").status_code == 200


def test_english_ai_prompts_and_digest_language():
    vid = {
        "title": "Deep Dive into Local Quantization",
        "channel_title": "AI Lab",
        "url": "https://www.youtube.com/watch?v=en_prompt_1",
        "duration_sec": 900,
    }
    sys_en, usr_en = llm_service.build_video_analysis_prompt(vid, "Prefers concise specs", [], lang="en")
    assert "strictly in English" in sys_en
    assert "USER TASTE PROFILE" in usr_en

    md_en = llm_service._build_deterministic_digest_md(
        "2026-12-08",
        [{**vid, "status": "new"}],
        [],
        period="day",
        lang="en",
    )
    assert "## 3-Minute Daily Briefing (2026-12-08)" in md_en
    assert "### To catch up (unwatched)" in md_en

    prof, disc = llm_service._split_taste_and_discovery("Likes deep dives\nDiscovery topics: local llm, macro bitcoin")
    assert prof == "Likes deep dives"
    assert disc == "local llm, macro bitcoin"


def test_rss_sync_includes_watchlist_channels_into_explore(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    temp_db = tmp_path / "test_watchlist_rss.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    now_iso = datetime.now(timezone.utc).isoformat()
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_CORE_RSS_1111111111", title="Core Ch", tier="core")
        db.upsert_channel(conn, channel_id="UC_WATCH_RSS_222222222", title="Trial Ch", tier="watchlist")
        db.upsert_channel(conn, channel_id="UC_ADHOC_RSS_333333333", title="Adhoc Ch", tier="adhoc")
        db.upsert_channel(conn, channel_id="UC_MUTED_RSS_444444444", title="Muted Ch", tier="muted")

    seen_channel_ids: list[str] = []

    async def fake_sync(channel_ids: list[str], days_lookback: int = 14) -> dict[str, Any]:
        seen_channel_ids.extend(channel_ids)
        return {
            "channels_checked": len(channel_ids),
            "errors": {},
            "items": [
                {
                    "video_id": "core_rss_01",
                    "title": "Core RSS Upload",
                    "url": "https://www.youtube.com/watch?v=core_rss_01",
                    "channel_id": "UC_CORE_RSS_1111111111",
                    "channel_title": "Core Ch",
                    "published_at": now_iso,
                    "duration_sec": 600,
                    "description": "Core desc",
                },
                {
                    "video_id": "wl_rss_0001",
                    "title": "Trial Watchlist RSS Upload",
                    "url": "https://www.youtube.com/watch?v=wl_rss_0001",
                    "channel_id": "UC_WATCH_RSS_222222222",
                    "channel_title": "Trial Ch",
                    "published_at": now_iso,
                    "duration_sec": 720,
                    "description": "Trial desc",
                },
            ],
        }

    monkeypatch.setattr(youtube_service, "sync_core_rss_feeds", fake_sync)

    with TestClient(app) as client:
        r_sync = client.post("/api/channels/sync-rss")
        assert r_sync.status_code == 200
        assert r_sync.json()["added_new"] == 2
        assert set(seen_channel_ids) == {"UC_CORE_RSS_1111111111", "UC_WATCH_RSS_222222222"}

        core_ids = {v["id"] for v in client.get("/api/videos?tier=core").json()["videos"]}
        assert core_ids == {"core_rss_01"}

        explore_ids = {v["id"] for v in client.get("/api/videos?tier=explore").json()["videos"]}
        assert explore_ids == {"wl_rss_0001"}


def test_upcoming_live_detection_and_graceful_analyze(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 1. Unit parsing of YouTube watch HTML fragments
    upcoming_html = (
        '{"videoDetails":{"isUpcoming":true,"isLiveContent":false},'
        '"playabilityStatus":{"status":"LIVE_STREAM_OFFLINE"},'
        '"liveBroadcastDetails":{"isLiveNow":false,"startTimestamp":"2026-12-09T19:05:00+00:00"}}'
    )
    up_meta = youtube_service.parse_watch_live_metadata(upcoming_html)
    assert up_meta["live_status"] == "upcoming"
    assert up_meta["scheduled_start_at"] == "2026-12-09T19:05:00+00:00"
    assert up_meta["duration_sec"] is None

    live_html = '{"isUpcoming":false,"isLiveNow":true,"isLiveContent":true,"startTimestamp":"2026-12-09T18:00:00+00:00"}'
    live_meta = youtube_service.parse_watch_live_metadata(live_html)
    assert live_meta["live_status"] == "live"
    assert live_meta["duration_sec"] is None

    vod_html = '{"isUpcoming":false,"isLiveNow":false,"isLiveContent":true,"lengthSeconds":"4200"}'
    vod_meta = youtube_service.parse_watch_live_metadata(vod_html)
    assert vod_meta["live_status"] == "was_live"
    assert vod_meta["duration_sec"] == 4200
    assert vod_meta["scheduled_start_at"] is None

    # 2. Integration: /analyze returns 200 calm notice (never 502) and persists schedule
    temp_db = tmp_path / "test_upcoming.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    now_iso = datetime.now(timezone.utc).isoformat()
    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_UPCOMING_1111111111", title="Live Ch", tier="core")
        db.upsert_video(
            conn,
            video_id="upcoming001",
            title="Wieczorny program LIVE",
            url="https://www.youtube.com/watch?v=upcoming001",
            channel_id="UC_UPCOMING_1111111111",
            channel_title="Live Ch",
            published_at=now_iso,
            content_format="live",
        )
        db.upsert_video(
            conn,
            video_id="aired_vod_2",
            title="Gotowy odcinek VOD",
            url="https://www.youtube.com/watch?v=aired_vod_2",
            channel_id="UC_UPCOMING_1111111111",
            channel_title="Live Ch",
            published_at=now_iso,
            duration_sec=900,
        )
        db.update_settings(conn, {"llm_provider": "manual"})

    monkeypatch.setattr(
        youtube_service,
        "fetch_watch_live_metadata",
        lambda vid, timeout=8.0: {
            "live_status": "upcoming",
            "scheduled_start_at": "2026-12-09T19:05:00+00:00",
            "duration_sec": None,
        },
    )

    llm_called = []

    async def fail_if_llm_called(*args, **kwargs):
        llm_called.append(True)
        raise AssertionError("LLM should not be called for upcoming streams")

    monkeypatch.setattr(llm_service, "analyze_video_with_ai", fail_if_llm_called)

    with TestClient(app) as client:
        r_an = client.post("/api/videos/upcoming001/analyze")
        assert r_an.status_code == 200
        body = r_an.json()
        assert body["mode"] == "upcoming"
        assert body["scheduled_start_at"] == "2026-12-09T19:05:00+00:00"
        assert "Zaplanowana transmisja" in body["message"]
        assert body["video"]["is_upcoming"] is True
        assert llm_called == []

        # Digest excludes upcoming video when aired videos exist
        r_dig = client.post("/api/digests/generate", json={"force": True, "analyze_limit": 0})
        assert r_dig.status_code == 200
        top_ids = {v["id"] for v in r_dig.json()["digest"]["top_videos"]}
        assert "aired_vod_2" in top_ids
        assert "upcoming001" not in top_ids


def test_backfill_missing_published_dates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    html = '{"publishDate":"2026-09-10T06:00:16-07:00","lengthSeconds":"1850","isLiveContent":false}'
    parsed = youtube_service.parse_watch_live_metadata(html)
    assert parsed["published_at"] == "2026-09-10T13:00:16+00:00"
    assert parsed["duration_sec"] == 1850

    temp_db = tmp_path / "test_backfill_dates.db"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_BACKFILL_1111111111", title="Backfill Ch", tier="core")
        db.upsert_video(
            conn,
            video_id="nodate_vid1",
            title="Undated Collab Video",
            url="https://www.youtube.com/watch?v=nodate_vid1",
            channel_id="UC_BACKFILL_1111111111",
            channel_title="Backfill Ch",
            published_at=None,
            source="collab",
        )
        db.upsert_video(
            conn,
            video_id="hasdate_vid",
            title="Already Dated Video",
            url="https://www.youtube.com/watch?v=hasdate_vid",
            channel_id="UC_BACKFILL_1111111111",
            channel_title="Backfill Ch",
            published_at="2026-10-01T12:00:00+00:00",
        )

    async def fake_probe(ids: list[str], concurrency: int = 12, timeout: float = 8.0) -> dict[str, Any]:
        return {
            vid: {
                "live_status": "none",
                "scheduled_start_at": None,
                "duration_sec": 1234,
                "published_at": "2026-09-10T13:00:16+00:00",
            }
            for vid in ids
        }

    monkeypatch.setattr(youtube_service, "probe_live_statuses_async", fake_probe)

    with TestClient(app) as client:
        r = client.post("/api/videos/backfill-dates?limit=50")
        assert r.status_code == 200
        assert r.json()["checked"] == 1
        assert r.json()["updated_dates"] == 1

        v1 = client.get("/api/videos/nodate_vid1").json()["video"]
        assert v1["published_at"] == "2026-09-10T13:00:16+00:00"
        assert v1["duration_sec"] == 1234

        v2 = client.get("/api/videos/hasdate_vid").json()["video"]
        assert v2["published_at"] == "2026-10-01T12:00:00+00:00"


def test_daily_db_backup_and_rotation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import sqlite3

    temp_db = tmp_path / "yt_digest.db"
    backup_dir = tmp_path / "backups"
    monkeypatch.setenv("YT_DIGEST_DB_PATH", str(temp_db))
    monkeypatch.setenv("YT_DIGEST_BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("YT_DIGEST_DISABLE_STARTUP_SYNC", "1")
    db.init_db(temp_db)

    with db.get_connection(temp_db) as conn:
        db.upsert_channel(conn, channel_id="UC_BACKUP_11111111111", title="Backup Ch", tier="core")
        db.upsert_video(
            conn,
            video_id="backup_vid1",
            title="Important Rated Video",
            url="https://www.youtube.com/watch?v=backup_vid1",
            channel_id="UC_BACKUP_11111111111",
            channel_title="Backup Ch",
            initial_rating="5",
        )

    # Create 9 daily snapshots with keep_days=7 -> oldest 2 deleted, 7 kept
    for day in range(1, 10):
        res = db.create_daily_backup(
            temp_db,
            backup_dir,
            keep_days=7,
            date_str=f"2026-12-0{day}",
        )
        assert res["created"] is True

    remaining = db.list_backups(temp_db, backup_dir)
    remaining_names = [b["name"] for b in remaining]
    assert len(remaining_names) == 7
    assert "yt_digest_2026-12-01.db" not in remaining_names
    assert "yt_digest_2026-12-02.db" not in remaining_names
    assert "yt_digest_2026-12-09.db" in remaining_names

    # Verify duplicate call for same day skips cleanly unless forced
    dup = db.create_daily_backup(temp_db, backup_dir, keep_days=7, date_str="2026-12-09")
    assert dup["created"] is False
    assert dup["skipped_reason"] == "already_exists_today"

    # Verify backup file integrity and data
    bconn = sqlite3.connect(str(backup_dir / "yt_digest_2026-12-09.db"))
    try:
        assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        row = bconn.execute("SELECT title, user_rating FROM videos WHERE id = 'backup_vid1'").fetchone()
        assert row == ("Important Rated Video", "5")
    finally:
        bconn.close()

    # Endpoints work via REST API
    with TestClient(app) as client:
        r_run = client.post("/api/backups/run")
        assert r_run.status_code == 200
        assert r_run.json()["created"] is True

        r_list = client.get("/api/backups")
        assert r_list.status_code == 200
        assert len(r_list.json()["backups"]) >= 1





