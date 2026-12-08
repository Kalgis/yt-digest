"""Swappable AI engine supporting Ollama (local), Gemini API, and manual Gemini Pro/NotebookLM copy-paste."""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.schemas import ChunkExtractionPayload, VideoAnalysisPayload
from app.youtube_service import format_timestamp

DEFAULT_OLLAMA_MODEL = "gemma4:12b"
DEFAULT_OLLAMA_NUM_CTX = 32768
DEFAULT_OLLAMA_TEMPERATURE = 0.15
DEFAULT_OLLAMA_EMBED_MODEL = "bge-m3"


ANALYSIS_SCHEMA_HINT = """{
  "verdict": "watch | summary_enough | skip",
  "fit_score": 1-10,
  "value_density": 1-10,
  "one_liner": "1 konkretne zdanie bez lania wody; jeśli tytuł to clickbait, wskaż to wprost.",
  "bullets": [
    "Wniosek 1",
    "Wniosek 2",
    "Wniosek 3",
    "Wniosek 4",
    "Wniosek 5"
  ],
  "watch_from_timestamp": "np. 04:20 albo 00:00 albo pusty string jeśli skip",
  "watch_from_reason": "Dlaczego warto zacząć właśnie od tego momentu",
  "chapters_digest": [
    {"timestamp": "00:00", "title": "Nazwa rozdziału", "takeaway": "1 zdanie sedna"}
  ],
  "comments_insight": "Co wnoszą komentarze (kontry, poprawki, polecane alternatywy). Jeśli brak komentarzy, napisz wprost: Brak pobranych komentarzy.",
  "further_reading": [
    {"label": "Nazwa narzędzia/artykułu/tematu", "url_or_topic": "URL z opisu lub hasło do dalszego zgłębienia"}
  ],
  "topics_tags": ["tag1", "tag2", "tag3"],
  "fit_reason": "Krótkie uzasadnienie dopasowania w odniesieniu do profilu gustu i podobnych filmów użytkownika."
}"""

ANALYSIS_SCHEMA_HINT_EN = """{
  "verdict": "watch | summary_enough | skip",
  "fit_score": 1-10,
  "value_density": 1-10,
  "one_liner": "1 concrete sentence with zero fluff; explicitly call out clickbait if the title misleads.",
  "bullets": [
    "Key takeaway 1",
    "Key takeaway 2",
    "Key takeaway 3",
    "Key takeaway 4",
    "Key takeaway 5"
  ],
  "watch_from_timestamp": "e.g. 04:20 or 00:00 or empty string if skip",
  "watch_from_reason": "Why it makes sense to start watching at this timestamp",
  "chapters_digest": [
    {"timestamp": "00:00", "title": "Chapter title", "takeaway": "1-sentence core point"}
  ],
  "comments_insight": "What viewer comments add (rebuttals, corrections, alternatives). If none, state: No comments fetched.",
  "further_reading": [
    {"label": "Tool / paper / topic name", "url_or_topic": "URL from description or keyword to explore further"}
  ],
  "topics_tags": ["tag1", "tag2", "tag3"],
  "fit_reason": "Brief justification referencing the user's taste profile and similar rated videos."
}"""


def _resolve_lang(settings: dict[str, str] | None) -> str:
    return "en" if str((settings or {}).get("ui_language") or "pl").strip().lower() == "en" else "pl"


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extract and parse a JSON object from raw LLM output (handling markdown code fences)."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Model zwrócił pustą odpowiedź.")

    # Strip ```json ... ``` fences if present
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Nie udało się sparsować poprawnego obiektu JSON z odpowiedzi AI.")


def normalize_analysis_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize and validate an AI analysis dict so frontend always receives predictable types."""
    verdict = str(data.get("verdict") or "summary_enough").strip().lower()
    if verdict not in ("watch", "summary_enough", "skip"):
        verdict = "summary_enough"

    def _clamp_int(val: Any, default: int = 5) -> int:
        try:
            num = int(round(float(val)))
            return max(1, min(10, num))
        except (TypeError, ValueError):
            return default

    bullets_raw = data.get("bullets") or []
    bullets = [str(b).strip() for b in bullets_raw if str(b).strip()][:7]

    chapters_raw = data.get("chapters_digest") or []
    chapters_digest: list[dict[str, str]] = []
    for ch in chapters_raw:
        if isinstance(ch, dict):
            chapters_digest.append(
                {
                    "timestamp": str(ch.get("timestamp") or "00:00").strip(),
                    "title": str(ch.get("title") or "Rozdział").strip(),
                    "takeaway": str(ch.get("takeaway") or "").strip(),
                }
            )

    further_raw = data.get("further_reading") or []
    further_reading: list[dict[str, str]] = []
    for item in further_raw:
        if isinstance(item, dict):
            further_reading.append(
                {
                    "label": str(item.get("label") or item.get("title") or "Źródło").strip(),
                    "url_or_topic": str(item.get("url_or_topic") or item.get("url") or "").strip(),
                }
            )
        elif isinstance(item, str) and item.strip():
            further_reading.append({"label": item.strip(), "url_or_topic": item.strip()})

    tags_raw = data.get("topics_tags") or []
    topics_tags = [str(t).strip().lower().lstrip("#") for t in tags_raw if str(t).strip()][:6]

    return {
        "verdict": verdict,
        "fit_score": _clamp_int(data.get("fit_score"), 5),
        "value_density": _clamp_int(data.get("value_density"), 5),
        "one_liner": str(data.get("one_liner") or "").strip(),
        "bullets": bullets,
        "watch_from_timestamp": str(data.get("watch_from_timestamp") or "").strip(),
        "watch_from_reason": str(data.get("watch_from_reason") or "").strip(),
        "chapters_digest": chapters_digest,
        "comments_insight": str(data.get("comments_insight") or "").strip(),
        "further_reading": further_reading,
        "topics_tags": topics_tags,
        "fit_reason": str(data.get("fit_reason") or "").strip(),
    }


def _chunk_text(text: str, chunk_size: int = 16000, overlap: int = 400) -> list[str]:
    if len(text) <= chunk_size:
        return [text]
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_size)
        if end < len(text):
            nl = text.rfind("\n", start + int(chunk_size * 0.7), end)
            if nl > start:
                end = nl
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [c for c in chunks if c]


def resolve_synthesis_provider(settings: dict[str, str]) -> str:
    """Resolve provider for cross-video synthesis and taste profile updates."""
    raw = (settings.get("synthesis_provider") or "same").strip().lower()
    if not raw or raw == "same":
        return (settings.get("llm_provider") or "ollama").strip().lower()
    return raw


_TAILSCALE_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def validate_ollama_base_url(raw_url: str) -> str:
    """Validate that Ollama URL points only to localhost, LAN (RFC1918), or Tailscale."""
    cleaned = (raw_url or "http://localhost:11434").strip().rstrip("/") or "http://localhost:11434"
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Adres Ollama musi używać http:// lub https:// oraz poprawnej nazwy hosta.")

    host = parsed.hostname.strip().lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local") or host.endswith(".ts.net"):
        return cleaned

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError(
            "Ze względów bezpieczeństwa (SSRF) adres Ollama musi wskazywać localhost, sieć lokalną lub Tailscale."
        ) from exc

    if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
        raise ValueError("Niedozwolony adres IP dla serwera Ollama.")
    if ip_obj.is_loopback or ip_obj.is_private or ip_obj in _TAILSCALE_CGNAT_NET:
        return cleaned
    raise ValueError("Ze względów bezpieczeństwa (SSRF) publiczny adres IP nie jest dozwolony dla Ollama.")


def get_ollama_runtime_config(
    settings: dict[str, str],
    *,
    for_synthesis: bool = False,
) -> dict[str, Any]:
    """Build normalized Ollama runtime settings (URL, model, num_ctx, temperature, think)."""
    base_url = validate_ollama_base_url(settings.get("ollama_base_url") or "http://localhost:11434")
    model = (settings.get("ollama_model") or DEFAULT_OLLAMA_MODEL).strip() or DEFAULT_OLLAMA_MODEL
    if for_synthesis:
        synth_model = (settings.get("synthesis_ollama_model") or "").strip()
        if synth_model:
            model = synth_model

    try:
        num_ctx = int(str(settings.get("ollama_num_ctx") or DEFAULT_OLLAMA_NUM_CTX).strip())
    except (TypeError, ValueError):
        num_ctx = DEFAULT_OLLAMA_NUM_CTX
    num_ctx = max(4096, min(131072, num_ctx))

    try:
        temperature = float(str(settings.get("ollama_temperature") or DEFAULT_OLLAMA_TEMPERATURE).strip())
    except (TypeError, ValueError):
        temperature = DEFAULT_OLLAMA_TEMPERATURE
    temperature = max(0.0, min(1.0, temperature))

    raw_think = str(settings.get("ollama_think") or "0").strip().lower()
    think = raw_think in ("1", "true", "yes", "on")

    return {
        "base_url": base_url,
        "model": model,
        "num_ctx": num_ctx,
        "temperature": temperature,
        "think": think,
    }


def compute_single_shot_char_limit(num_ctx: int) -> int:
    """Estimate safe single-shot transcript character budget leaving room for prompt and output."""
    return max(18000, int((num_ctx - 6000) * 2.6))


def _format_user_rating(rating: Any, priority_tag: Any = None) -> str:
    r_map = {"5": "5/5", "up": "5/5", "4": "4/5", "3": "3/5", "neutral": "3/5", "2": "2/5", "1": "1/5", "down": "1/5"}
    p_map = {"key": "Kluczowe", "for_fun": "For fun", "when_time": "Jak czas", "later": "Na później"}
    r_str = r_map.get(str(rating or "").strip().lower(), "")
    p_str = p_map.get(str(priority_tag or "").strip().lower(), "")
    parts = [p for p in (r_str, p_str) if p]
    return " • ".join(parts)


def build_video_analysis_prompt(
    video: dict[str, Any],
    taste_profile: str,
    similar_rated: list[dict[str, Any]],
    transcript_override: str | None = None,
    lang: str = "pl",
) -> tuple[str, str]:
    """Build system and user prompts for structured video analysis in Polish or English."""
    is_en = str(lang or "pl").strip().lower() == "en"
    if is_en:
        system_prompt = (
            "You are a ruthless, concrete YouTube content analyst. Write strictly in English. "
            "Your goal is to save the user's time: separate concrete signal from fluff, "
            "expose clickbait and hidden sponsorships, and decide whether the video is worth watching or if the summary is enough. "
            "Always return ONLY a valid JSON object matching the schema, with no extra text."
        )

        duration_str = format_timestamp(video.get("duration_sec")) if video.get("duration_sec") else "unknown"
        chapters = video.get("chapters") or []
        chapters_str = (
            "\n".join(f"- {c.get('timestamp')} {c.get('title')}" for c in chapters[:30])
            if chapters
            else "No explicit chapters."
        )

        knowledge_links = [
            lnk.get("url") for lnk in (video.get("links") or []) if lnk.get("category") == "knowledge"
        ]
        links_str = "\n".join(f"- {u}" for u in knowledge_links[:12]) if knowledge_links else "No knowledge links in description."

        comments = video.get("comments") or []
        comments_str = (
            "\n".join(
                f"- [{c.get('likes', 0)} likes] {c.get('author')}: {c.get('text')}"
                for c in comments[:15]
            )
            if comments
            else "No comments fetched."
        )

        similar_str = (
            "\n".join(
                f"- \"{s.get('title')}\" ({s.get('channel_title')}) -> rating: {_format_user_rating(s.get('user_rating'), s.get('priority_tag')) or s.get('status')}; note: {s.get('user_note') or 'none'}"
                for s in similar_rated
            )
            if similar_rated
            else "No similar rated videos yet."
        )

        transcript = transcript_override if transcript_override is not None else (video.get("transcript_text") or "")
        if not transcript:
            transcript = "(No transcript available — evaluate cautiously from description, chapters, and comments and note this in one_liner)."

        user_prompt = f"""Analyze the following YouTube video and return JSON strictly matching the schema.

### USER TASTE PROFILE:
{taste_profile}

### SIMILAR RATED VIDEOS:
{similar_str}

### VIDEO METADATA:
- Title: {video.get('title')}
- Channel: {video.get('channel_title') or 'Unknown'}
- URL: {video.get('url')}
- Duration: {duration_str}
- Published: {video.get('published_at') or 'unknown'}

### CHAPTERS:
{chapters_str}

### DESCRIPTION LINKS (non-promo):
{links_str}

### DESCRIPTION (excerpt):
{(video.get('description') or '')[:1500]}

### TOP COMMENTS (spam filtered):
{comments_str}

### TRANSCRIPT / SEGMENT SUMMARY:
{transcript}

### REQUIRED JSON SCHEMA:
{ANALYSIS_SCHEMA_HINT_EN}
"""
        return system_prompt, user_prompt

    system_prompt = (
        "Jesteś bezlitosnym, konkretnym analitykiem treści YouTube. Piszesz wyłącznie po polsku. "
        "Twoim celem jest zaoszczędzić użytkownikowi czas: oddzielasz konkret od lania wody, "
        "wykrywasz clickbait oraz ukryte reklamy, wskazujesz czy film trzeba obejrzeć czy wystarczy skrót. "
        "Zawsze zwracasz WYŁĄCZNIE poprawny obiekt JSON zgodny ze schematem, bez dodatkowego tekstu."
    )

    duration_str = format_timestamp(video.get("duration_sec")) if video.get("duration_sec") else "nieznana"
    chapters = video.get("chapters") or []
    chapters_str = (
        "\n".join(f"- {c.get('timestamp')} {c.get('title')}" for c in chapters[:30])
        if chapters
        else "Brak jawnych rozdziałów."
    )

    knowledge_links = [
        lnk.get("url") for lnk in (video.get("links") or []) if lnk.get("category") == "knowledge"
    ]
    links_str = "\n".join(f"- {u}" for u in knowledge_links[:12]) if knowledge_links else "Brak linków merytorycznych w opisie."

    comments = video.get("comments") or []
    comments_str = (
        "\n".join(
            f"- [{c.get('likes', 0)} polubień] {c.get('author')}: {c.get('text')}"
            for c in comments[:15]
        )
        if comments
        else "Brak pobranych komentarzy."
    )

    similar_str = (
        "\n".join(
            f"- \"{s.get('title')}\" ({s.get('channel_title')}) -> ocena: {_format_user_rating(s.get('user_rating'), s.get('priority_tag')) or s.get('status')}; notatka: {s.get('user_note') or 'brak'}"
            for s in similar_rated
        )
        if similar_rated
        else "Brak wcześniejszych podobnych ocen."
    )

    transcript = transcript_override if transcript_override is not None else (video.get("transcript_text") or "")
    if not transcript:
        transcript = "(Brak dostępnej transkrypcji — oceń ostrożnie na podstawie opisu, rozdziałów i komentarzy i zaznacz to w one_liner)."

    user_prompt = f"""Przeanalizuj poniższy film z YouTube i zwróć JSON ściśle według schematu.

### PROFIL GUSTU UŻYTKOWNIKA:
{taste_profile}

### PODOBNE FILMY OCENIONE WCZEŚNIEJ PRZEZ UŻYTKOWNIKA:
{similar_str}

### METADANE FILMU:
- Tytuł: {video.get('title')}
- Kanał: {video.get('channel_title') or 'Nieznany'}
- URL: {video.get('url')}
- Długość: {duration_str}
- Data publikacji: {video.get('published_at') or 'nieznana'}

### ROZDZIAŁY:
{chapters_str}

### LINKI MERYTORYCZNE Z OPISU (bez spamu/promo):
{links_str}

### OPIS (fragment):
{(video.get('description') or '')[:1500]}

### NAJLEPSZE KOMENTARZE WIDZÓW (po odfiltrowaniu spamu):
{comments_str}

### TRANSKRYPCJA / STRESZCZENIE SEGMENTÓW:
{transcript}

### WYMAGANY SCHEMAT JSON:
{ANALYSIS_SCHEMA_HINT}
"""
    return system_prompt, user_prompt


def build_manual_prompt_bundle(
    video: dict[str, Any],
    taste_profile: str,
    similar_rated: list[dict[str, Any]],
    lang: str = "pl",
) -> str:
    """Create a single copy-pasteable prompt for browser Gemini Pro or NotebookLM."""
    sys_p, usr_p = build_video_analysis_prompt(
        video,
        taste_profile,
        similar_rated,
        transcript_override=(video.get("transcript_text") or "")[:120000] or None,
        lang=lang,
    )
    return f"{sys_p}\n\n---\n\n{usr_p}"


async def _call_ollama(
    base_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    json_mode: bool = True,
    *,
    response_schema: dict[str, Any] | None = None,
    num_ctx: int = DEFAULT_OLLAMA_NUM_CTX,
    temperature: float = DEFAULT_OLLAMA_TEMPERATURE,
    think: bool | None = False,
    keep_alive: str | int | None = None,
    timeout: float = 300.0,
) -> str:
    url = f"{base_url.rstrip('/')}/api/chat"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "stream": False,
        "options": {"temperature": temperature, "num_ctx": num_ctx},
    }
    if response_schema is not None:
        payload["format"] = response_schema
    elif json_mode:
        payload["format"] = "json"
    if think is not None:
        payload["think"] = think
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive

    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(url, json=payload)
        if resp.status_code == 400 and "think" in payload:
            err_low = resp.text.lower()
            if "think" in err_low or "unknown field" in err_low:
                retry_payload = dict(payload)
                retry_payload.pop("think", None)
                resp = await client.post(url, json=retry_payload)
        resp.raise_for_status()
        data = resp.json()
    return str(((data.get("message") or {}).get("content")) or "").strip()


async def embed_texts_ollama(
    base_url: str,
    model: str,
    texts: list[str],
    *,
    batch_size: int = 16,
    keep_alive: str = "60s",
    timeout: float = 120.0,
) -> list[list[float]]:
    """Compute dense embeddings via Ollama /api/embed in batches."""
    if not texts:
        return []
    url = f"{base_url.rstrip('/')}/api/embed"
    all_vectors: list[list[float]] = []
    async with httpx.AsyncClient(timeout=timeout) as client:
        for i in range(0, len(texts), max(1, batch_size)):
            batch = texts[i : i + max(1, batch_size)]
            resp = await client.post(
                url,
                json={
                    "model": model,
                    "input": batch,
                    "truncate": True,
                    "keep_alive": keep_alive,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            vectors = data.get("embeddings") or []
            if len(vectors) != len(batch):
                raise RuntimeError(
                    f"Ollama /api/embed zwróciła {len(vectors)} wektorów dla paczki {len(batch)} tekstów."
                )
            all_vectors.extend([[float(x) for x in vec] for vec in vectors])
    return all_vectors


async def get_ollama_ps(base_url: str) -> list[dict[str, Any]]:
    """Query Ollama /api/ps for currently loaded models and VRAM placement."""
    url = f"{base_url.rstrip('/')}/api/ps"
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()

    running: list[dict[str, Any]] = []
    for m in data.get("models") or []:
        size = int(m.get("size") or 0)
        vram = int(m.get("size_vram") or 0)
        gpu_pct = round((vram / size) * 100.0, 1) if size > 0 else 0.0
        running.append(
            {
                "name": m.get("name") or m.get("model") or "",
                "size_gb": round(size / (1024**3), 2),
                "vram_gb": round(vram / (1024**3), 2),
                "gpu_pct": gpu_pct,
                "is_full_gpu": gpu_pct >= 99.5,
                "context_length": m.get("context_length"),
            }
        )
    return running


async def _call_gemini(
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    json_mode: bool = True,
) -> str:
    if not api_key.strip():
        raise ValueError("Brak klucza Gemini API w Ustawieniach.")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    gen_config: dict[str, Any] = {"temperature": 0.2}
    if json_mode:
        gen_config["responseMimeType"] = "application/json"

    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": gen_config,
    }
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(url, params={"key": api_key.strip()}, json=payload)
        resp.raise_for_status()
        data = resp.json()

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini API nie zwróciło odpowiedzi.")
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    return "".join(str(p.get("text") or "") for p in parts).strip()


async def analyze_video_with_ai(
    video: dict[str, Any],
    settings: dict[str, str],
    similar_rated: list[dict[str, Any]],
) -> dict[str, Any]:
    """Run video analysis using configured provider (ollama or gemini), with map-reduce for long Ollama transcripts."""
    provider = (settings.get("llm_provider") or "ollama").strip().lower()
    lang = _resolve_lang(settings)
    is_en = lang == "en"
    taste_profile = settings.get("taste_profile") or ""
    transcript = video.get("transcript_text") or ""

    if provider == "manual":
        raise ValueError("Wybrany tryb 'manual' nie wywołuje automatycznie API — użyj paczki promptu.")

    if provider == "ollama":
        cfg = get_ollama_runtime_config(settings, for_synthesis=False)
        base_url = cfg["base_url"]
        model = cfg["model"]
        num_ctx = cfg["num_ctx"]
        temperature = cfg["temperature"]
        think = cfg["think"]

        single_shot_limit = compute_single_shot_char_limit(num_ctx)
        transcript_for_final = transcript
        if len(transcript) > single_shot_limit:
            chunk_size = max(14000, int(single_shot_limit * 0.65))
            chunks = _chunk_text(transcript, chunk_size=chunk_size, overlap=400)
            chunk_schema = ChunkExtractionPayload.model_json_schema()
            summaries: list[str] = []
            for idx, chunk in enumerate(chunks, start=1):
                if is_en:
                    chunk_sys = (
                        "You are a precise fact extractor for video transcripts. "
                        "Write strictly in English and return ONLY a valid JSON object matching the schema."
                    )
                    chunk_usr = (
                        f'Extract key facts, claims, numbers, tools, and chapter suggestions '
                        f'from segment {idx}/{len(chunks)} of the video "{video.get("title")}". '
                        f"Preserve [MM:SS] timestamps.\n\n{chunk}"
                    )
                else:
                    chunk_sys = (
                        "Jesteś precyzyjnym ekstraktorem faktów z transkrypcji wideo. "
                        "Odpowiadasz wyłącznie po polsku i zwracasz wyłącznie poprawny obiekt JSON zgodny ze schematem."
                    )
                    chunk_usr = (
                        f'Wyciągnij najważniejsze fakty, tezy, liczby, narzędzia i propozycje rozdziałów '
                        f'z fragmentu {idx}/{len(chunks)} filmu "{video.get("title")}". '
                        f"Zachowaj znaczniki czasu [MM:SS].\n\n{chunk}"
                    )
                raw_chunk = await _call_ollama(
                    base_url,
                    model,
                    chunk_sys,
                    chunk_usr,
                    json_mode=True,
                    response_schema=chunk_schema,
                    num_ctx=num_ctx,
                    temperature=temperature,
                    think=think,
                )
                try:
                    parsed_chunk = ChunkExtractionPayload.model_validate(_extract_json_object(raw_chunk))
                    ch_lines = "\n".join(
                        f"  - [{c.timestamp}] {c.title}: {c.takeaway}"
                        for c in parsed_chunk.notable_chapters
                    )
                    pts = "\n".join(f"- {p}" for p in parsed_chunk.key_points)
                    tools = ", ".join(parsed_chunk.mentioned_tools_or_refs) or ("none" if is_en else "brak")
                    if is_en:
                        formatted = (
                            f"--- Part {idx}/{len(chunks)} ---\n"
                            f"Summary: {parsed_chunk.segment_summary}\n"
                            f"Key points:\n{pts or '-'}\n"
                            f"Chapters:\n{ch_lines or 'none'}\n"
                            f"Tools/refs: {tools}"
                        )
                    else:
                        formatted = (
                            f"--- Część {idx}/{len(chunks)} ---\n"
                            f"Streszczenie: {parsed_chunk.segment_summary}\n"
                            f"Kluczowe punkty:\n{pts or '-'}\n"
                            f"Rozdziały:\n{ch_lines or 'brak'}\n"
                            f"Narzędzia/źródła: {tools}"
                        )
                except Exception:
                    part_lbl = "Part" if is_en else "Część"
                    formatted = f"--- {part_lbl} {idx}/{len(chunks)} ---\n{raw_chunk[:3000]}"
                summaries.append(formatted)
            transcript_for_final = "\n\n".join(summaries)

        sys_p, usr_p = build_video_analysis_prompt(
            video, taste_profile, similar_rated, transcript_override=transcript_for_final or None, lang=lang
        )
        raw_out = await _call_ollama(
            base_url,
            model,
            sys_p,
            usr_p,
            json_mode=True,
            response_schema=VideoAnalysisPayload.model_json_schema(),
            num_ctx=num_ctx,
            temperature=temperature,
            think=think,
        )
        parsed = _extract_json_object(raw_out)
        return normalize_analysis_payload(parsed)

    if provider == "gemini":
        api_key = settings.get("gemini_api_key") or ""
        model = settings.get("gemini_model") or "gemini-2.5-flash"
        sys_p, usr_p = build_video_analysis_prompt(
            video,
            taste_profile,
            similar_rated,
            transcript_override=transcript[:180000] if transcript else None,
            lang=lang,
        )
        raw_out = await _call_gemini(api_key, model, sys_p, usr_p, json_mode=True)
        parsed = _extract_json_object(raw_out)
        return normalize_analysis_payload(parsed)

    raise ValueError(f"Nieznany provider AI: {provider}")


async def compare_topic_videos(
    topic: dict[str, Any],
    videos: list[dict[str, Any]],
    settings: dict[str, str],
) -> dict[str, Any]:
    """Compare videos within a topic and recommend which one to watch first."""
    if not videos:
        raise ValueError("Temat nie zawiera jeszcze żadnych filmów do porównania.")

    items_desc: list[str] = []
    for idx, v in enumerate(videos, start=1):
        analysis = v.get("ai_analysis") or {}
        bullets = analysis.get("bullets") or []
        summary_block = (
            f"Werdykt: {analysis.get('verdict')} | Fit: {analysis.get('fit_score')}/10 | "
            f"Gęstość: {analysis.get('value_density')}/10\n"
            f"One-liner: {analysis.get('one_liner')}\n"
            f"Wnioski: {'; '.join(bullets[:5])}\n"
            f"Komentarze: {analysis.get('comments_insight') or 'brak'}"
            if analysis
            else f"Opis: {(v.get('description') or '')[:500]}\nFragment transkrypcji: {(v.get('transcript_text') or '')[:1200]}"
        )
        items_desc.append(
            f"{idx}. \"{v.get('title')}\" — {v.get('channel_title')} (długość: {format_timestamp(v.get('duration_sec'))})\n"
            f"URL: {v.get('url')}\n{summary_block}"
        )

    is_en = _resolve_lang(settings) == "en"
    if is_en:
        sys_p = (
            "You are a knowledge curator. Compare several videos on the same topic in English. "
            "Be concrete, avoid filler, and format cleanly in Markdown."
        )
        usr_p = f"""Compare the following videos on **{topic.get('name')}** (keywords: {topic.get('keywords') or 'none'}).
Answer concisely across 4 sections:
1. **Best video to start with** (which to pick first and why)
2. **Deepest / most technical video** (if different)
3. **What overlaps and can be skipped**
4. **What is missing / follow-up search terms worth checking**

Videos:
{chr(10).join(items_desc)}
"""
    else:
        sys_p = (
            "Jesteś kuratorem wiedzy. Porównujesz kilka filmów na ten sam temat po polsku. "
            "Pisz konkretnie, bez ogólników, w czytelnym Markdownie."
        )
        usr_p = f"""Porównaj poniższe filmy w temacie **{topic.get('name')}** (słowa kluczowe: {topic.get('keywords') or 'brak'}).
Odpowiedz krótko i konkretnie w 4 sekcjach:
1. **Najlepszy film na start** (który wybrać jako pierwszy i dlaczego)
2. **Najbardziej techniczny / głęboki materiał** (jeśli inny)
3. **Co się powtarza i co można pominąć**
4. **Czego brakuje / jakie hasła warto jeszcze sprawdzić**

Filmy:
{chr(10).join(items_desc)}
"""

    provider = resolve_synthesis_provider(settings)
    if provider == "manual":
        return {"mode": "manual", "prompt": f"{sys_p}\n\n---\n\n{usr_p}", "markdown": None}
    if provider == "ollama":
        cfg = get_ollama_runtime_config(settings, for_synthesis=True)
        md = await _call_ollama(
            cfg["base_url"],
            cfg["model"],
            sys_p,
            usr_p,
            json_mode=False,
            num_ctx=cfg["num_ctx"],
            temperature=min(0.25, cfg["temperature"] + 0.05),
            think=cfg["think"],
        )
        return {"mode": "ollama", "markdown": md, "prompt": None}
    if provider == "gemini":
        md = await _call_gemini(
            settings.get("gemini_api_key") or "",
            settings.get("gemini_model") or "gemini-2.5-flash",
            sys_p,
            usr_p,
            json_mode=False,
        )
        return {"mode": "gemini", "markdown": md, "prompt": None}
    raise ValueError(f"Nieznany provider AI: {provider}")


def _split_taste_and_discovery(raw_text: str) -> tuple[str, str]:
    """Split LLM response into main taste profile and optional outside-subs discovery queries."""
    lines = [ln.rstrip() for ln in (raw_text or "").splitlines()]
    kept: list[str] = []
    discovery = ""
    for ln in lines:
        stripped = ln.strip()
        low = stripped.lower()
        if low.startswith("tematy do odkrywania:") or low.startswith("discovery topics:"):
            discovery = stripped.split(":", 1)[1].strip()
        else:
            kept.append(ln)
    profile = "\n".join(kept).strip() or (raw_text or "").strip()
    return profile, discovery


async def synthesize_taste_profile(
    current_profile: str,
    rated_videos: list[dict[str, Any]],
    settings: dict[str, str],
) -> dict[str, Any]:
    """Synthesize an updated taste profile and outside-subscriptions discovery queries."""
    if not rated_videos:
        raise ValueError("Oceń najpierw kilka filmów (1-5 ★ lub notatki), aby zaktualizować profil gustu.")

    history_lines = []
    for v in rated_videos[:45]:
        tags = ", ".join((v.get("ai_analysis") or {}).get("topics_tags") or [])
        label = _format_user_rating(v.get("user_rating"), v.get("priority_tag")) or v.get("status")
        history_lines.append(
            f"- [{label}] \"{v.get('title')}\" ({v.get('channel_title')}) "
            f"| tagi: {tags or '-'} | notatka: {v.get('user_note') or '-'}"
        )

    is_en = _resolve_lang(settings) == "en"
    current_interests = (settings.get("discovery_interests") or "").strip() or (
        "(none — derive from ratings)" if is_en else "(brak — wygeneruj na podstawie ocen)"
    )
    if is_en:
        sys_p = (
            "You maintain a deep YouTube viewer taste profile and short discovery search queries outside subscriptions. "
            "Respond strictly in English plain text (10-14 concrete bullet points across 5 sections: "
            "`1. What you value most`, `2. What bores or turns you off`, `3. Preferred formats and length`, "
            "`4. Channel & priority patterns`, `5. Hypotheses — what new directions to surface`), "
            "and on the very last line write exactly: "
            "`Discovery topics: phrase 1, phrase 2, phrase 3, phrase 4, phrase 5, phrase 6, phrase 7`. "
            "Each phrase in `Discovery topics:` MUST be SHORT (2-4 words like real YouTube searches, e.g. `local llm quantization`, `longevity clinical trials`, `bitcoin macro cycles`)."
        )
        usr_p = f"""Current taste profile:
{current_profile}

Current outside-subscription interests:
{current_interests}

Recent user ratings and decisions (sample up to 45 videos):
{chr(10).join(history_lines)}

Write an insightful, concrete, practical taste profile covering topics, depth, format, and length, and on the final line provide 6-8 short (2-4 word) YouTube search queries (`Discovery topics: ...`) spanning both top 4-5★ themes and promising adjacent niches."""
    else:
        sys_p = (
            "Aktualizujesz pogłębiony profil preferencji użytkownika oglądającego YouTube oraz krótkie frazy wyszukiwania spoza subskrypcji. "
            "Odpowiadasz po polsku czystym tekstem (10–14 konkretnych punktów w 5 sekcjach: "
            "`1. Co cenisz najbardziej`, `2. Co Cię nudzi / odrzuca`, `3. Preferowane formaty i długość`, "
            "`4. Wzorce z kanałów i priorytetów`, `5. Hipotezy — co nowego warto podsuwać`), "
            "a na samym końcu dokładnie jedna linia w formacie: "
            "`Tematy do odkrywania: fraza 1, fraza 2, fraza 3, fraza 4, fraza 5, fraza 6, fraza 7`. "
            "Każda fraza w `Tematy do odkrywania:` musi być KRÓTKA (2–4 słowa, tak jak wpisuje się w wyszukiwarkę YouTube, np. `makroekonomia bitcoin`, `autofagia badania`, `llm lokalnie`)."
        )
        usr_p = f"""Obecny profil gustu:
{current_profile}

Obecne zainteresowania poza subskrypcjami:
{current_interests}

Ostatnie oceny i decyzje użytkownika (próbka do 45 filmów):
{chr(10).join(history_lines)}

Napisz pogłębiony, konkretny i praktyczny profil gustu z obserwacjami o formatach, długości i tematach, a w ostatniej linii podaj 6–8 krótkich (2–4 słowa) zapytań YouTube (`Tematy do odkrywania: ...`) zarówno dla Twoich topowych tematów 4–5★, jak i świeżych pokrewnych kierunków spoza obecnych subskrypcji."""

    provider = resolve_synthesis_provider(settings)
    if provider == "manual":
        return {"mode": "manual", "taste_profile": None, "discovery_interests": None, "prompt": f"{sys_p}\n\n---\n\n{usr_p}"}
    if provider == "ollama":
        cfg = get_ollama_runtime_config(settings, for_synthesis=True)
        text = await _call_ollama(
            cfg["base_url"],
            cfg["model"],
            sys_p,
            usr_p,
            json_mode=False,
            num_ctx=cfg["num_ctx"],
            temperature=min(0.25, cfg["temperature"] + 0.05),
            think=cfg["think"],
        )
        profile, discovery = _split_taste_and_discovery(text)
        return {"mode": "ollama", "taste_profile": profile, "discovery_interests": discovery, "prompt": None}
    if provider == "gemini":
        text = await _call_gemini(
            settings.get("gemini_api_key") or "",
            settings.get("gemini_model") or "gemini-2.5-flash",
            sys_p,
            usr_p,
            json_mode=False,
        )
        profile, discovery = _split_taste_and_discovery(text)
        return {"mode": "gemini", "taste_profile": profile, "discovery_interests": discovery, "prompt": None}
    raise ValueError(f"Nieznany provider AI: {provider}")


async def test_llm_connection(settings: dict[str, str]) -> dict[str, Any]:
    """Check Ollama availability + installed/running VRAM models, or validate Gemini API key."""
    provider = (settings.get("llm_provider") or "ollama").strip().lower()
    if provider == "manual":
        return {
            "ok": True,
            "provider": "manual",
            "message": "Tryb ręczny aktywny — aplikacja generuje gotowe prompty do wklejenia w Gemini Pro / NotebookLM.",
            "models": [],
        }

    if provider == "ollama":
        cfg = get_ollama_runtime_config(settings, for_synthesis=False)
        base_url = cfg["base_url"].rstrip("/")
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(f"{base_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
        models = [m.get("name") for m in (data.get("models") or []) if m.get("name")]

        running_models: list[dict[str, Any]] = []
        try:
            running_models = await get_ollama_ps(base_url)
        except Exception:
            running_models = []

        target_model = cfg["model"]
        embed_model = (settings.get("ollama_embed_model") or DEFAULT_OLLAMA_EMBED_MODEL).strip() or DEFAULT_OLLAMA_EMBED_MODEL

        def _is_installed(name: str) -> bool:
            if name in models:
                return True
            if ":" not in name and f"{name}:latest" in models:
                return True
            return any(m.split(":", 1)[0] == name for m in models)

        target_installed = _is_installed(target_model)
        embed_installed = _is_installed(embed_model)

        notes = [f"Połączono z Ollama ({len(models)} modeli, num_ctx={cfg['num_ctx']})."]
        if not target_installed:
            notes.append(f"Uwaga: model '{target_model}' nie jest jeszcze pobrany.")
        if not embed_installed:
            notes.append(f"Brak modelu embeddingów '{embed_model}'.")
        if running_models:
            ps_parts = []
            for rm in running_models:
                status = "100% GPU" if rm["is_full_gpu"] else f"UWAGA CPU/RAM ({rm['gpu_pct']}% GPU)"
                ps_parts.append(f"{rm['name']} [{status}, ctx={rm.get('context_length') or '?'}]")
            notes.append("VRAM (/api/ps): " + "; ".join(ps_parts))

        return {
            "ok": True,
            "provider": "ollama",
            "message": " ".join(notes),
            "models": models,
            "running_models": running_models,
            "target_model_installed": target_installed,
            "embed_model_installed": embed_installed,
        }

    if provider == "gemini":
        api_key = (settings.get("gemini_api_key") or "").strip()
        model = settings.get("gemini_model") or "gemini-2.5-flash"
        if not api_key:
            return {"ok": False, "provider": "gemini", "message": "Wklej klucz Gemini API.", "models": []}
        out = await _call_gemini(api_key, model, "Respond concisely.", "Reply with OK.", json_mode=False)
        return {
            "ok": True,
            "provider": "gemini",
            "message": f"Połączono z Gemini API ({model}). Odpowiedź: {out[:40]}",
            "models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        }

    return {"ok": False, "provider": provider, "message": f"Nieznany provider: {provider}", "models": []}


def _build_deterministic_digest_md(
    digest_date: str,
    top_videos: list[dict[str, Any]],
    clusters: list[dict[str, Any]],
    *,
    period: str = "day",
    lang: str = "pl",
) -> str:
    """Build a crisp fallback Markdown briefing when LLM is offline or in manual mode."""
    is_en = str(lang or "pl").strip().lower() == "en"
    p_map = (
        {"key": "Key", "for_fun": "For fun", "when_time": "When free", "later": "Later"}
        if is_en
        else {"key": "Kluczowe", "for_fun": "For fun", "when_time": "Jak czas", "later": "Na później"}
    )
    heading = (
        (
            f"## 7-Day Weekly Briefing ({digest_date.replace('_7d', '')})"
            if period == "week"
            else f"## 3-Minute Daily Briefing ({digest_date})"
        )
        if is_en
        else (
            f"## Przegląd ostatnich 7 dni ({digest_date.replace('_7d', '')})"
            if period == "week"
            else f"## 3-minutowy skrót dnia ({digest_date})"
        )
    )
    lines: list[str] = [heading, ""]
    if not top_videos:
        lines.append(
            "No videos in the selected time window. All caught up!"
            if is_en
            else "Brak materiałów w wybranym oknie czasowym. Wszystko nadrobione!"
        )
        return "\n".join(lines)

    if clusters:
        lines.append("### Hot cross-channel themes (Clusters)" if is_en else "### Gorące tematy z kilku kanałów (Klastry)")
        for cl in clusters[:4]:
            if is_en:
                lines.append(
                    f"- **{cl.get('label')}** ({cl.get('video_count')} videos / {cl.get('channel_count')} channels) "
                    f"— lead: **{cl.get('leader_channel')}**: {cl.get('leader_title')}"
                )
            else:
                lines.append(
                    f"- **{cl.get('label')}** ({cl.get('video_count')} filmy / {cl.get('channel_count')} kanały) "
                    f"— lider: **{cl.get('leader_channel')}**: {cl.get('leader_title')}"
                )
        lines.append("")

    unwatched = [v for v in top_videos if v.get("status") in ("new", "to_watch")]
    watched = [v for v in top_videos if v.get("status") in ("watched", "summary_read")]

    def _fmt_item(v: dict[str, Any]) -> str:
        an = v.get("ai_analysis") or {}
        dur = format_timestamp(v.get("duration_sec")) if v.get("duration_sec") else "?"
        badge_parts = []
        if an.get("verdict"):
            badge_parts.append(f"verdict: {an['verdict']}" if is_en else f"werdykt: {an['verdict']}")
        if an.get("fit_score"):
            badge_parts.append(f"Fit {an['fit_score']}/10")
        if v.get("user_rating"):
            badge_parts.append(f"★ {v['user_rating']}/5")
        if v.get("priority_tag") in p_map:
            badge_parts.append(p_map[v["priority_tag"]])
        if v.get("source") == "collab" or v.get("collab_for_channel_id"):
            badge_parts.append("Collab")
        meta = f" ({', '.join(badge_parts)})" if badge_parts else ""
        summary = an.get("one_liner") or (v.get("description") or "").replace("\n", " ").strip()[:160]
        return (
            f"- **{v.get('channel_title') or ('Channel' if is_en else 'Kanał')}** — **{v.get('title')}** [{dur}]{meta}"
            + (f": {summary}" if summary else "")
        )

    if unwatched:
        lines.append("### To catch up (unwatched)" if is_en else "### Do nadrobienia (jeszcze nieobejrzane)")
        for v in unwatched:
            lines.append(_fmt_item(v))
        lines.append("")

    if watched:
        lines.append("### Already watched (key takeaways)" if is_en else "### Już obejrzane (kluczowe wnioski do utrwalenia)")
        for v in watched:
            lines.append(_fmt_item(v))

    return "\n".join(lines)


async def generate_daily_digest_markdown(
    digest_date: str,
    top_videos: list[dict[str, Any]],
    clusters: list[dict[str, Any]],
    taste_profile: str,
    settings: dict[str, str],
    *,
    period: str = "day",
) -> tuple[str, str]:
    """Generate a concise 3-minute daily or 7-day briefing in Markdown (falls back gracefully)."""
    lang = _resolve_lang(settings)
    is_en = lang == "en"
    fallback_md = _build_deterministic_digest_md(digest_date, top_videos, clusters, period=period, lang=lang)
    provider = resolve_synthesis_provider(settings)
    if provider == "manual" or not top_videos:
        return fallback_md, "deterministic"

    vid_lines = []
    for v in top_videos:
        an = v.get("ai_analysis") or {}
        dur = format_timestamp(v.get("duration_sec")) if v.get("duration_sec") else "?"
        bullets = " | ".join((an.get("bullets") or [])[:3])
        if is_en:
            st_lbl = "watched" if v.get("status") in ("watched", "summary_read") else "new"
            vid_lines.append(
                f"- [{st_lbl}] [{v.get('channel_title')}] {v.get('title')} (len: {dur}, "
                f"fit={an.get('fit_score') or '?'}, rating={v.get('user_rating') or '-'}) "
                f"| core: {an.get('one_liner') or (v.get('description') or '')[:160]} | points: {bullets or '-'}"
            )
        else:
            st_pl = "obejrzane" if v.get("status") in ("watched", "summary_read") else "nowe"
            vid_lines.append(
                f"- [{st_pl}] [{v.get('channel_title')}] {v.get('title')} (czas: {dur}, "
                f"fit={an.get('fit_score') or '?'}, ocena={v.get('user_rating') or '-'}) "
                f"| sedno: {an.get('one_liner') or (v.get('description') or '')[:160]} | punkty: {bullets or '-'}"
            )

    if is_en:
        cluster_lines = (
            "\n".join(
                f"- {c.get('label')} ({c.get('channel_count')} channels): lead {c.get('leader_channel')} — {c.get('leader_title')}"
                for c in clusters[:5]
            )
            or "No overlapping clusters."
        )
        period_label = "the last 7 days (weekly digest)" if period == "week" else "today"
        sys_p = (
            "You create an ultra-concise YouTube briefing in English for a busy reader ('zero time' mode). "
            "No intros, no fluff. Clean Markdown only."
        )
        usr_p = f"""Window: {period_label} ({digest_date})
Taste profile: {taste_profile}

Recurring themes (multi-channel clusters):
{cluster_lines}

Selected videos (both [new] to review and [watched] from this window):
{chr(10).join(vid_lines)}

Write a 2-3 minute briefing with exactly 3 sections:
## Key Takeaways of the Window
(max 4 concrete points — include key insights from [watched] videos to reinforce memory)

## Recurring Themes — Which 1 Video Suffices
(highlight topic duplicates; if no clusters, state in 1 sentence that topics are distinct)

## Action Plan (What to Watch vs Already Done)
Split concisely into: **Worth Watching**, **Summary Enough / Later**, **Key Takeaways from Watched**."""
    else:
        cluster_lines = (
            "\n".join(
                f"- {c.get('label')} ({c.get('channel_count')} kanały): lider {c.get('leader_channel')} — {c.get('leader_title')}"
                for c in clusters[:5]
            )
            or "Brak powtarzających się klastrów."
        )

        period_label = "ostatnich 7 dni (przegląd tygodnia)" if period == "week" else "dzisiejszego dnia"
        sys_p = (
            "Tworzysz ultra-zwięzły briefing z YouTube w języku polskim dla zapracowanego odbiorcy (tryb '0 czasu'). "
            "Zero wstępów, zero lania wody. Czysty Markdown."
        )
        usr_p = f"""Zakres: {period_label} ({digest_date})
Profil gustu: {taste_profile}

Powtarzające się tematy (klastry z wielu kanałów):
{cluster_lines}

Wybrane materiały (zarówno [nowe] do nadrobienia, jak i [obejrzane] z tego okresu):
{chr(10).join(vid_lines)}

Ułóż krótki briefing do przeczytania w 2–3 minuty z dokładnie 3 sekcjami:
## Najważniejsze wnioski okresu
(max 4 konkretne punkty — także z filmów oznaczonych jako [obejrzane], żeby utrwalić kluczową wiedzę)

## Powtarzające się tematy — który 1 film wystarczy
(wskaż duplikaty tematyczne; jeśli brak klastrów, napisz w 1 zdaniu że tematy są rozproszone)

## Plan działania (co nadrobić vs co już odhaczone)
Podziel zwięźle na: **Warto nadrobić**, **Wystarczy skrót / Na później**, **Kluczowe z obejrzanych**."""

    try:
        if provider == "ollama":
            cfg = get_ollama_runtime_config(settings, for_synthesis=True)
            md = await _call_ollama(
                cfg["base_url"],
                cfg["model"],
                sys_p,
                usr_p,
                json_mode=False,
                num_ctx=cfg["num_ctx"],
                temperature=min(0.25, cfg["temperature"] + 0.05),
                think=cfg["think"],
            )
            if md.strip():
                return md.strip(), "ollama"
        elif provider == "gemini":
            md = await _call_gemini(
                settings.get("gemini_api_key") or "",
                settings.get("gemini_model") or "gemini-2.5-flash",
                sys_p,
                usr_p,
                json_mode=False,
            )
            if md.strip():
                return md.strip(), "gemini"
    except Exception:
        pass
    return fallback_md, "deterministic"
