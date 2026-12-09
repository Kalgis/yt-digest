"use strict";

const state = {
  videos: [],
  exploreVideos: [],
  trialChannels: [],
  channels: [],
  suggestions: [],
  topics: [],
  topicSuggestions: [],
  folders: [],
  availableFolders: [],
  activeFolderKey: null,
  activeFolderTop5: [],
  clusters: [],
  digests: [],
  digestVideosRaw: [],
  digestBudgetMaxMin: "all",
  activeDigestDate: null,
  activeTopicId: null,
  rulesModalChannelId: null,
  outsideCandidates: [],
  settings: {},
  selectedVideoIds: new Set(),
  currentModalVideoId: null,
  focusedIndex: -1,
  activeSeriesFilter: "",
  sessionImpressionsSent: new Set(),
  impressionQueue: new Set(),
  impressionObserver: null,
  impressionFlushTimer: null,
  syncPollTimer: null,
  wasSyncRunning: false,
  semanticDefaultApplied: false,
};

function _tr(key, fallback = "") {
  return typeof window.t === "function" ? window.t(key, fallback) : fallback || key;
}

const STATUS_LABELS = {
  get new() { return _tr("status_new", "Nowe"); },
  get to_watch() { return _tr("status_to_watch", "Do obejrzenia"); },
  get watched() { return _tr("status_watched", "Obejrzane"); },
  get summary_read() { return _tr("status_summary_read", "Wystarczył skrót"); },
  get skipped() { return _tr("status_skipped", "Pominięte"); },
};

function getVerdictMeta(key) {
  if (key === "watch") return { label: _tr("verdict_watch", "Obejrzyj"), cls: "badge-watch" };
  if (key === "skip") return { label: _tr("verdict_skip", "Pomiń"), cls: "badge-skip" };
  return { label: _tr("verdict_summary_enough", "Wystarczy skrót"), cls: "badge-summary" };
}

function getTierMeta(key) {
  if (key === "core") return { label: _tr("tier_core", "Subskrypcja"), cls: "badge-core" };
  if (key === "watchlist") return { label: _tr("tier_watchlist", "Watchlist"), cls: "badge-watchlist" };
  if (key === "muted") return { label: _tr("tier_muted", "Pominięty"), cls: "badge-muted" };
  return { label: _tr("tier_adhoc", "Spoza subów"), cls: "badge-adhoc" };
}

function getPriorityMeta(key) {
  const map = {
    key: { label: _tr("prio_key", "⭐ Kluczowe"), short: "⭐", cls: "badge-priority-key", title: _tr("prio_key", "Kluczowe") },
    for_fun: { label: _tr("prio_for_fun", "🎮 For fun"), short: "🎮", cls: "badge-priority-fun", title: _tr("prio_for_fun", "For fun") },
    when_time: { label: _tr("prio_when_time", "⏱️ Jak czas"), short: "⏱️", cls: "badge-priority-time", title: _tr("prio_when_time", "Jak mam czas") },
    later: { label: _tr("prio_later", "📌 Na później"), short: "📌", cls: "badge-priority-later", title: _tr("prio_later", "Na później") },
  };
  return map[key] || null;
}

const PRIORITY_KEYS = ["key", "for_fun", "when_time", "later"];

const VERDICT_META = {
  get watch() { return getVerdictMeta("watch"); },
  get summary_enough() { return getVerdictMeta("summary_enough"); },
  get skip() { return getVerdictMeta("skip"); },
};

const TIER_META = {
  get core() { return getTierMeta("core"); },
  get watchlist() { return getTierMeta("watchlist"); },
  get adhoc() { return getTierMeta("adhoc"); },
  get muted() { return getTierMeta("muted"); },
};

const PRIORITY_META = {
  get key() { return getPriorityMeta("key"); },
  get for_fun() { return getPriorityMeta("for_fun"); },
  get when_time() { return getPriorityMeta("when_time"); },
  get later() { return getPriorityMeta("later"); },
};

function renderSimpleMarkdown(md) {
  const safe = esc(md || "");
  return safe
    .split(/\r?\n/)
    .map((line) => {
      const formatted = line.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
      if (formatted.startsWith("### ")) return `<h4>${formatted.slice(4)}</h4>`;
      if (formatted.startsWith("## ")) return `<h3>${formatted.slice(3)}</h3>`;
      if (formatted.startsWith("# ")) return `<h2>${formatted.slice(2)}</h2>`;
      if (formatted.startsWith("- ")) return `<li>${formatted.slice(2)}</li>`;
      if (!formatted.trim()) return "";
      return `<p>${formatted}</p>`;
    })
    .join("\n")
    .replace(/(<li>[\s\S]*?<\/li>(?:\n<li>[\s\S]*?<\/li>)*)/g, "<ul>$1</ul>");
}

async function refreshActiveView() {
  const activePanel = document.querySelector(".tab-panel.active")?.id || "tab-inbox";
  const tasks = [loadHealth()];
  if (activePanel === "tab-inbox") tasks.push(loadInbox());
  else if (activePanel === "tab-explore") tasks.push(loadExplore());
  else if (activePanel === "tab-folders") {
    tasks.push(loadFolders());
    if (state.activeFolderKey) tasks.push(openFolderDetail(state.activeFolderKey));
  }
  else if (activePanel === "tab-collabs") tasks.push(loadCollabFindings());
  else if (activePanel === "tab-topics") {
    tasks.push(state.activeTopicId ? openTopicDetail(state.activeTopicId) : loadTopics());
  } else if (activePanel === "tab-digest") {
    tasks.push(loadDigestDetail(state.activeDigestDate));
  }
  await Promise.all(tasks);
}

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function safeHttpUrl(raw) {
  try {
    const u = new URL(String(raw || ""));
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : "#";
  } catch {
    return "#";
  }
}

function fmtDuration(sec) {
  if (!sec || sec <= 0) return "";
  const total = Math.floor(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function fmtDate(iso) {
  if (!iso) return "";
  try {
    const locale = typeof window.getUiLang === "function" && window.getUiLang() === "en" ? "en-US" : "pl-PL";
    return new Date(iso).toLocaleDateString(locale, { day: "2-digit", month: "short", year: "numeric" });
  } catch {
    return iso.slice(0, 10);
  }
}

function fmtPubDate(v) {
  return v?.published_at ? fmtDate(v.published_at) : "";
}

function fmtScheduleTime(iso) {
  if (!iso) return "";
  try {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return String(iso).slice(0, 16);
    const now = new Date();
    const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
    const hhmm = dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    if (
      dt.getFullYear() === now.getFullYear() &&
      dt.getMonth() === now.getMonth() &&
      dt.getDate() === now.getDate()
    ) {
      return `${_tr("date_today", "dziś")} ${hhmm}`;
    }
    if (
      dt.getFullYear() === tomorrow.getFullYear() &&
      dt.getMonth() === tomorrow.getMonth() &&
      dt.getDate() === tomorrow.getDate()
    ) {
      return `${_tr("date_tomorrow", "jutro")} ${hhmm}`;
    }
    const locale = typeof window.getUiLang === "function" && window.getUiLang() === "en" ? "en-US" : "pl-PL";
    const dayStr = dt.toLocaleDateString(locale, { day: "2-digit", month: "short" });
    return `${dayStr}, ${hhmm}`;
  } catch {
    return String(iso).slice(0, 16);
  }
}

function timestampToSeconds(ts) {
  if (!ts) return 0;
  const parts = String(ts).trim().split(":").map((x) => parseInt(x, 10));
  if (parts.some(Number.isNaN)) return 0;
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  return parts[0] || 0;
}

function toast(msg, type = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  document.getElementById("toast-container").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const contentType = res.headers.get("content-type") || "";
  const payload = contentType.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) {
    const detail = typeof payload === "object" && payload?.detail ? payload.detail : String(payload);
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return payload;
}

async function copyText(text, okMsg = "Skopiowano do schowka.") {
  try {
    await navigator.clipboard.writeText(text);
    toast(okMsg, "ok");
  } catch {
    prompt("Skopiuj ręcznie (Ctrl+C):", text);
  }
}

function openModal(id) {
  document.getElementById(id).classList.add("open");
}

function closeModal(id) {
  document.getElementById(id).classList.remove("open");
}

// ---------------------------------------------------------------------------
// Health & Header
// ---------------------------------------------------------------------------

async function loadHealth() {
  const data = await api("/api/health");
  const s = data.stats;
  document.getElementById("stats-subtitle").textContent = _tr(
    "stats_fmt",
    "{subs} subskrypcji • {inbox} do przejrzenia • {total} filmów w bazie"
  )
    .replace("{subs}", s.channels_core)
    .replace("{inbox}", s.videos_inbox)
    .replace("{total}", s.videos_total);
  const pill = document.getElementById("llm-pill");
  const providerNames = {
    ollama: _tr("llm_ollama", "Ollama (lokalnie)"),
    gemini: _tr("llm_gemini", "Gemini API"),
    manual: _tr("llm_manual", "Tryb ręczny (NotebookLM/Gemini)"),
  };
  pill.textContent = `${_tr("llm_prefix", "Silnik AI:")} ${providerNames[data.llm_provider] || data.llm_provider}`;
  pill.classList.toggle("ok", data.llm_provider !== "manual");

  const emb = data.embeddings || {};
  const embEl = document.getElementById("embeddings-status-text");
  if (embEl && typeof emb.indexed_count === "number") {
    embEl.textContent = `Indeks semantyczny (${emb.model || "bge-m3"}): ${emb.indexed_count} / ${emb.total_videos} filmów`;
  }
  const semCb = document.getElementById("filter-semantic");
  if (semCb && !state.semanticDefaultApplied && typeof emb.indexed_count === "number") {
    semCb.checked = emb.indexed_count > 0 && (state.settings.semantic_search_enabled ?? "1") === "1";
    state.semanticDefaultApplied = true;
  }

  const syncPill = document.getElementById("sync-pill");
  const syncState = data.sync_state || {};
  if (syncState.running) {
    syncPill.classList.remove("hidden");
    syncPill.textContent = "RSS: odświeżanie w tle...";
    state.wasSyncRunning = true;
    scheduleSyncPoll();
  } else {
    if (state.wasSyncRunning) {
      state.wasSyncRunning = false;
      syncPill.classList.add("hidden");
      if (syncState.last_result) {
        toast(
          `Auto-RSS: sprawdzono ${syncState.last_result.channels_checked} kanałów, nowych filmów: ${syncState.last_result.added_new}.`,
          "ok"
        );
      }
      loadInbox().catch(() => {});
    } else {
      syncPill.classList.add("hidden");
    }
  }

  const digestPill = document.getElementById("digest-pill");
  const digestState = data.digest_state || {};
  if (digestPill) {
    if (digestState.running) {
      digestPill.classList.remove("hidden");
      digestPill.textContent = digestState.progress ? `Digest: ${digestState.progress}` : "Digest: generowanie...";
      scheduleSyncPoll();
    } else {
      digestPill.classList.add("hidden");
    }
  }

  const tasteHintEl = document.getElementById("taste-ratings-hint");
  if (tasteHintEl && typeof data.ratings_since_profile_update === "number") {
    const updText = data.taste_profile_updated_at ? `Ostatnia aktualizacja: ${fmtDate(data.taste_profile_updated_at)}` : "Jeszcze nie odświeżono";
    tasteHintEl.textContent = `Nowe oceny od aktualizacji profilu: ${data.ratings_since_profile_update} • ${updText}`;
  }

  const collabScanEl = document.getElementById("collab-last-scan");
  if (collabScanEl) {
    if (data.collab_state?.running) {
      collabScanEl.textContent = "Radar Collabów: skanowanie w tle...";
    } else if (data.last_collab_scan_at) {
      collabScanEl.textContent = `Ostatnie automatyczne/pełne skanowanie Radaru: ${fmtDate(data.last_collab_scan_at)} (auto maks. 1x/24h)`;
    } else {
      collabScanEl.textContent = "Radar nie był jeszcze skanowany automatycznie.";
    }
  }
  return data;
}

function scheduleSyncPoll() {
  if (state.syncPollTimer) return;
  state.syncPollTimer = setTimeout(async () => {
    state.syncPollTimer = null;
    try {
      await loadHealth();
    } catch {
      // ignore transient poll error
    }
  }, 2500);
}

// ---------------------------------------------------------------------------
// Inbox & Video Cards
// ---------------------------------------------------------------------------

function buildVideoQueryParams() {
  const p = new URLSearchParams();
  p.set("status", document.getElementById("filter-status").value);
  p.set("verdict", document.getElementById("filter-verdict").value);
  p.set("tier", document.getElementById("filter-tier").value);
  const fmtSel = document.getElementById("filter-format");
  if (fmtSel && fmtSel.value !== "all") p.set("content_format", fmtSel.value);
  const folderSel = document.getElementById("filter-folder");
  if (folderSel && folderSel.value !== "all") p.set("folder", folderSel.value);
  p.set("source", document.getElementById("filter-source").value);
  p.set("priority_tag", document.getElementById("filter-priority").value);
  p.set("duration_filter", document.getElementById("filter-duration").value);
  p.set("rating_filter", document.getElementById("filter-rating").value);
  p.set("sort", document.getElementById("filter-sort").value);
  const q = document.getElementById("filter-search").value.trim();
  if (q) {
    p.set("q", q);
    const semCb = document.getElementById("filter-semantic");
    p.set("search_mode", semCb && semCb.checked ? "hybrid" : "lexical");
  }
  const tag = document.getElementById("filter-tag").value.trim();
  if (tag) p.set("tag", tag);
  if (state.activeSeriesFilter) p.set("series", state.activeSeriesFilter);
  return p.toString();
}

function renderVideoCard(v, opts = {}) {
  const analysis = v.ai_analysis;
  const verdict = analysis ? getVerdictMeta(analysis.verdict) : null;
  const tier = getTierMeta(v.channel_tier || "adhoc");
  const isDone = ["watched", "summary_read", "skipped"].includes(v.status);
  const checked = state.selectedVideoIds.has(v.id) ? "checked" : "";
  const dur = fmtDuration(v.duration_sec);
  const idx = typeof opts.index === "number" ? opts.index : -1;
  const isFocused = idx >= 0 && idx === state.focusedIndex;

  const aiTags = analysis?.topics_tags || [];
  const tagsHtml = aiTags.length
    ? aiTags.map((t) => `<span class="tag-chip" data-tag-click="${esc(t)}">#${esc(t)}</span>`).join(" ")
    : (v.auto_tags || []).map((t) => `<span class="tag-chip badge-auto-tag" data-tag-click="${esc(t)}" title="Auto-tag">#${esc(t)}</span>`).join(" ");

  const currentRating = String(v.user_rating || "");
  const ratingsHtml = `<span class="rating-group">${["1", "2", "3", "4", "5"]
    .map(
      (r) =>
        `<button class="btn btn-sm ${currentRating === r ? "btn-active" : ""}" data-rate="${esc(v.id)}" data-val="${r}" data-current="${esc(currentRating)}" title="${r}/5">${r}</button>`
    )
    .join("")}</span>`;

  const currentPriority = String(v.priority_tag || "");
  const priorityBtnsHtml = `<span class="rating-group">${PRIORITY_KEYS
    .map((k) => {
      const meta = getPriorityMeta(k);
      return `<button class="btn btn-sm ${currentPriority === k ? "btn-active" : ""}" data-priority="${esc(v.id)}" data-val="${k}" data-current="${esc(currentPriority)}" title="${esc(meta.title)}">${meta.short}</button>`;
    })
    .join("")}</span>`;

  const curPrioMeta = getPriorityMeta(currentPriority);
  const priorityBadge = curPrioMeta
    ? `<span class="badge ${curPrioMeta.cls}">${curPrioMeta.label}</span>`
    : "";

  const unknownCh = _tr("card_unknown_channel", "Nieznany kanał");
  const channelHref = v.channel_id ? `https://www.youtube.com/channel/${encodeURIComponent(v.channel_id)}` : "";
  const channelHtml = channelHref
    ? `<a href="${channelHref}" target="_blank" rel="noopener" style="color:inherit; font-weight:700;">${esc(v.channel_title || unknownCh)}</a>`
    : `<strong>${esc(v.channel_title || unknownCh)}</strong>`;

  const isCollab = v.source === "collab" || Boolean(v.collab_for_channel_id);
  const collabLabel = v.collab_for_channel_title ? `Collab: ${v.collab_for_channel_title}` : "Collab";
  const folderName = v.effective_folder || v.channel_folder;
  const isUpcoming = v.live_status === "upcoming" || Boolean(v.is_upcoming);
  const isLiveNow = v.live_status === "live";
  const schedLabel = fmtScheduleTime(v.scheduled_start_at);

  const formatBadge = isUpcoming
    ? `<span class="badge badge-upcoming">${esc(
        schedLabel ? `${_tr("card_upcoming_prefix", "⏳ Zaplanowane:")} ${schedLabel}` : _tr("card_upcoming_generic", "⏳ Zaplanowana premiera / LIVE")
      )}</span>`
    : isLiveNow
    ? `<span class="badge badge-live-now">${esc(_tr("card_live_now", "🔴 TRWA NA ŻYWO"))}</span>`
    : v.content_format === "live"
    ? `<span class="badge badge-live">🔴 LIVE</span>`
    : v.content_format === "podcast"
    ? `<span class="badge badge-podcast">🎙️ Podcast</span>`
    : "";
  const seriesBadge = v.series_name
    ? `<span class="badge badge-series" data-series-click="${esc(v.series_name)}" style="cursor:pointer;">📺 #${esc(v.series_name)}</span>`
    : "";
  const vipBadge = v.channel_is_priority ? `<span class="badge badge-vip">${esc(_tr("card_vip", "⭐ Pilny"))}</span>` : "";

  const statusAnalysisBadge = verdict
    ? `<span class="badge ${verdict.cls}">${verdict.label}</span>`
    : isUpcoming
    ? `<span class="badge badge-upcoming">${esc(_tr("card_not_aired", "Przed emisją"))}</span>`
    : `<span class="badge">${esc(_tr("card_no_analysis", "Bez analizy"))}</span>`;

  const bodyLeadHtml = analysis?.one_liner
    ? `<p class="video-oneliner">${esc(analysis.one_liner)}</p>`
    : isUpcoming
    ? `<div class="upcoming-banner">${esc(
        schedLabel
          ? _tr("card_upcoming_hint", "Zaplanowana transmisja na {time} — streszczenie AI będzie dostępne po emisji.").replace("{time}", schedLabel)
          : _tr("card_upcoming_hint_generic", "Materiał jeszcze się nie odbył — streszczenie AI będzie dostępne po zakończeniu emisji.")
      )}</div>`
    : isLiveNow
    ? `<div class="upcoming-banner">${esc(_tr("card_live_now_hint", "Transmisja trwa obecnie na żywo — analiza AI będzie dostępna po zakończeniu."))}</div>`
    : `<p class="video-oneliner muted">${esc((v.description || "").slice(0, 170) || _tr("card_no_desc", "Brak opisu — kliknij Analizuj AI lub Szczegóły."))}</p>`;

  const analyzeBtnLabel = isUpcoming
    ? _tr("card_check_aired_btn", "Sprawdź status")
    : analysis
    ? _tr("card_reanalyze_btn", "Ponów AI")
    : _tr("card_analyze_btn", "Analizuj AI");

  return `
    <article class="video-card ${isDone ? "is-done" : ""} ${isFocused ? "is-focused" : ""}" data-video-id="${esc(v.id)}" data-index="${idx}" data-new-impression="${v.status === "new" ? "1" : "0"}">
      ${opts.hideCheckbox ? "<div></div>" : `<input type="checkbox" class="video-select-cb" data-id="${esc(v.id)}" ${checked} />`}
      <div class="video-thumb-wrap" data-open-video="${esc(v.id)}" style="cursor:pointer;">
        <img src="${esc(v.thumbnail_url || "")}" alt="" loading="lazy" />
        ${dur ? `<span class="video-duration">${esc(dur)}</span>` : ""}
      </div>
      <div>
        <div class="video-meta">
          ${channelHtml}
          <span class="badge ${tier.cls}">${tier.label}</span>
          ${vipBadge}
          ${folderName ? `<span class="badge badge-folder" data-folder-badge="${esc(folderName)}" style="cursor:pointer;">📁 ${esc(folderName)}</span>` : ""}
          ${formatBadge}
          ${seriesBadge}
          ${isCollab ? `<span class="badge badge-collab">${esc(collabLabel)}</span>` : ""}
          ${priorityBadge}
          ${currentRating ? `<span class="badge badge-rating">★ ${esc(currentRating)}/5</span>` : ""}
          ${fmtPubDate(v) ? `<span>${esc(fmtPubDate(v))}</span>` : ""}
          <span class="badge">${esc(STATUS_LABELS[v.status] || v.status)}</span>
          ${statusAnalysisBadge}
          ${analysis ? `<span class="badge">Fit ${analysis.fit_score}/10 • ${esc(_tr("card_density", "Gęstość"))} ${analysis.value_density}/10</span>` : ""}
          ${typeof v.semantic_score === "number" ? `<span class="badge">${esc(_tr("card_semantic", "Semantyka"))} ${v.semantic_score}%</span>` : ""}
        </div>

        <h3 class="video-title" data-open-video="${esc(v.id)}">${esc(v.title)}</h3>

        ${bodyLeadHtml}

        ${tagsHtml ? `<div style="margin-bottom:8px;">${tagsHtml}</div>` : ""}

        <div class="video-actions">
          <button class="btn btn-sm btn-primary" data-open-video="${esc(v.id)}">${esc(_tr("card_details_btn", "Szczegóły / Streszczenie"))}</button>
          <button class="btn btn-sm" data-analyze-one="${esc(v.id)}">${esc(analyzeBtnLabel)}</button>
          <button class="btn btn-sm ${v.status === "watched" ? "btn-active" : ""}" data-status="${esc(v.id)}" data-val="watched">${esc(_tr("card_watched_btn", "Obejrzane"))}</button>
          <button class="btn btn-sm ${v.status === "summary_read" ? "btn-active" : ""}" data-status="${esc(v.id)}" data-val="summary_read">${esc(_tr("card_summary_btn", "Wystarczył skrót"))}</button>
          <button class="btn btn-sm ${v.status === "skipped" ? "btn-active" : ""}" data-status="${esc(v.id)}" data-val="skipped">${esc(_tr("card_skip_btn", "Pomiń"))}</button>
          ${ratingsHtml}
          ${priorityBtnsHtml}
          <button class="btn btn-sm ${v.status === "to_watch" ? "btn-active" : ""}" data-yt-watch-later="${esc(v.id)}">${esc(_tr("card_watch_later_btn", "🕒 Watch Later YT"))}</button>
          <a class="btn btn-sm btn-yt-link" href="${esc(safeHttpUrl(v.url))}" target="_blank" rel="noopener">${esc(_tr("card_open_yt_btn", "Otwórz na YT ↗"))}</a>
          ${opts.topicId ? `<button class="btn btn-sm btn-danger" data-detach-topic="${opts.topicId}" data-vid="${esc(v.id)}">${esc(_tr("card_remove_topic_btn", "Usuń z tematu"))}</button>` : ""}
        </div>
      </div>
    </article>
  `;
}

function scheduleImpressionFlush() {
  if (state.impressionFlushTimer || !state.impressionQueue.size) return;
  state.impressionFlushTimer = setTimeout(async () => {
    state.impressionFlushTimer = null;
    const batch = Array.from(state.impressionQueue);
    state.impressionQueue.clear();
    if (!batch.length) return;
    try {
      await api("/api/videos/record-impressions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_ids: batch }),
      });
    } catch {
      // ignore passive tracking errors
    }
  }, 4000);
}

function observeInboxImpressions() {
  if (state.impressionObserver) {
    state.impressionObserver.disconnect();
    state.impressionObserver = null;
  }
  if (typeof IntersectionObserver === "undefined") return;
  const timers = new Map();
  state.impressionObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        const card = entry.target;
        const vid = card.dataset.videoId;
        if (!vid || state.sessionImpressionsSent.has(vid)) continue;
        if (entry.isIntersecting && entry.intersectionRatio >= 0.65) {
          if (!timers.has(vid)) {
            const tId = setTimeout(() => {
              timers.delete(vid);
              if (!state.sessionImpressionsSent.has(vid)) {
                state.sessionImpressionsSent.add(vid);
                state.impressionQueue.add(vid);
                scheduleImpressionFlush();
              }
            }, 1500);
            timers.set(vid, tId);
          }
        } else if (timers.has(vid)) {
          clearTimeout(timers.get(vid));
          timers.delete(vid);
        }
      }
    },
    { threshold: [0.65] }
  );
  document.querySelectorAll('#inbox-list .video-card[data-new-impression="1"]').forEach((el) => {
    el._cancelImpTimer = () => {
      const vid = el.dataset.videoId;
      if (vid && timers.has(vid)) {
        clearTimeout(timers.get(vid));
        timers.delete(vid);
      }
      if (vid) {
        state.sessionImpressionsSent.add(vid);
        state.impressionQueue.delete(vid);
      }
    };
    state.impressionObserver.observe(el);
  });
}

async function loadInboxSeriesBar() {
  const bar = document.getElementById("inbox-series-bar");
  if (!bar) return;
  try {
    const tierVal = document.getElementById("filter-tier")?.value || "core";
    const data = await api(`/api/videos/series?tier=${encodeURIComponent(tierVal)}&limit=14`);
    const list = data.series || [];
    if (!list.length && !state.activeSeriesFilter) {
      bar.classList.add("hidden");
      bar.innerHTML = "";
      return;
    }
    bar.classList.remove("hidden");
    const chips = list.map(
      (s) =>
        `<button class="chip-pill ${state.activeSeriesFilter === s.series ? "active" : ""}" data-series-click="${esc(s.series)}" title="${esc(s.channel_title || "")}">#${esc(s.series)} (${s.count})</button>`
    );
    if (state.activeSeriesFilter) {
      chips.push(`<button class="chip-pill" data-series-clear="1">${esc(_tr("series_clear", "✕ Wyczyść serię"))}</button>`);
    }
    bar.innerHTML = `<span class="muted" style="font-size:0.8rem;">${esc(_tr("series_label", "Serie:"))}</span>` + chips.join("");
  } catch {
    // ignore
  }
}

async function loadInbox() {
  const qs = buildVideoQueryParams();
  const [data] = await Promise.all([api(`/api/videos?${qs}`), loadInboxSeriesBar()]);
  state.videos = data.videos || [];
  if (state.focusedIndex >= state.videos.length) {
    state.focusedIndex = state.videos.length ? state.videos.length - 1 : -1;
  }
  document.getElementById("inbox-count-label").textContent = `${state.videos.length} ${_tr("videos_count_suffix", "filmów")}`;

  const container = document.getElementById("inbox-list");
  if (!state.videos.length) {
    container.innerHTML = `<div class="card muted">${esc(_tr("inbox_empty", "Brak filmów z subskrypcji Core pasujących do filtrów."))}</div>`;
    return;
  }
  container.innerHTML = state.videos.map((v, idx) => renderVideoCard(v, { index: idx })).join("");
  observeInboxImpressions();
}

async function renderExploreSuggestedChannels() {
  const box = document.getElementById("explore-suggested-channels");
  if (!box) return;
  try {
    const data = await api("/api/channels/hygiene");
    const items = [...(data.rising_outside || []), ...(data.new_to_check || [])];
    const unique = [];
    const seen = new Set();
    for (const c of items) {
      if (c && c.id && !seen.has(c.id)) {
        seen.add(c.id);
        unique.push(c);
      }
    }
    if (!unique.length) {
      box.innerHTML = `<div class="muted">Brak dodatkowych sugestii spoza subskrypcji — oceń kilka filmów lub uruchom wyszukiwarkę poniżej.</div>`;
      return;
    }
    box.innerHTML = unique
      .slice(0, 16)
      .map(
        (c) => `
        <div class="hygiene-item" style="padding:8px 0;">
          <div style="min-width:0;">
            <strong>${esc(c.title)}</strong>
            <div class="muted" style="font-size:0.78rem;">${esc(c.hygiene_reason || "")}</div>
          </div>
          <div style="display:flex; gap:6px; flex-wrap:wrap; flex-shrink:0;">
            <button class="btn btn-sm" data-set-vip="${esc(c.id)}" title="Dodaj do Core i oznacz jako ⭐ Pilny">⭐ VIP</button>
            <button class="btn btn-sm btn-primary" data-set-tier="${esc(c.id)}" data-tier="core">+ Core</button>
            <button class="btn btn-sm" data-set-tier="${esc(c.id)}" data-tier="watchlist">+ Na próbę</button>
            <button class="btn btn-sm btn-danger" data-set-tier="${esc(c.id)}" data-tier="muted">✕</button>
          </div>
        </div>`
      )
      .join("");
  } catch {
    box.innerHTML = "";
  }
}

async function renderExploreTrialChannels() {
  const box = document.getElementById("explore-trial-list");
  if (!box) return;
  const data = await api("/api/channels?tier=watchlist");
  state.trialChannels = data.channels || [];
  if (!state.trialChannels.length) {
    box.innerHTML = `<div class="muted">Brak kanałów na próbie (Watchlist). Dodaj kanał z odkryć albo zmień poziom kanału na Watchlist.</div>`;
    return;
  }
  box.innerHTML = state.trialChannels
    .map((c) => {
      const st = c.stats || {};
      const daysTxt = c.days_on_trial != null ? `Na próbie: ${c.days_on_trial} dni` : "Na próbie";
      const avgTxt = st.avg_rating ? `śr. ${st.avg_rating}★ (${st.rated_count})` : "brak ocen";
      return `
        <div class="hygiene-item" style="padding:10px 0;">
          <div style="min-width:0;">
            <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
              <strong>${esc(c.title)}</strong>
              <span class="badge ${esc(c.time_verdict_cls || "badge-verdict-ok")}">${esc(c.time_verdict_label || "OK")}</span>
            </div>
            <div class="muted" style="font-size:0.8rem; margin-top:3px;">
              ${esc(daysTxt)} • 30d: ${st.videos_30d || 0} filmów • Obejrzano: ${st.watched_count || 0} • ${esc(avgTxt)}
            </div>
          </div>
          <div style="display:flex; gap:6px; flex-wrap:wrap; flex-shrink:0;">
            <button class="btn btn-sm btn-primary" data-set-tier="${esc(c.id)}" data-tier="core">🚀 Awansuj do Core</button>
            <button class="btn btn-sm" data-edit-rules="${esc(c.id)}">⚙️ Reguły</button>
            <button class="btn btn-sm btn-danger" data-set-tier="${esc(c.id)}" data-tier="muted">🗑️ Odpuść</button>
          </div>
        </div>`;
    })
    .join("");
}

async function loadExplore() {
  const p = new URLSearchParams();
  p.set("status", document.getElementById("explore-status")?.value || "active");
  p.set("tier", document.getElementById("explore-tier")?.value || "explore");
  const fmt = document.getElementById("explore-format")?.value;
  if (fmt && fmt !== "all") p.set("content_format", fmt);
  p.set("sort", document.getElementById("explore-sort")?.value || "newest");
  const q = document.getElementById("explore-search")?.value.trim();
  if (q) p.set("q", q);
  p.set("limit", "150");

  const [vRes] = await Promise.all([
    api(`/api/videos?${p.toString()}`),
    renderExploreTrialChannels(),
    renderExploreSuggestedChannels(),
  ]);
  state.exploreVideos = vRes.videos || [];
  const cntEl = document.getElementById("explore-count-label");
  if (cntEl) cntEl.textContent = `${state.exploreVideos.length} filmów`;

  const listEl = document.getElementById("explore-videos-list");
  if (!listEl) return;
  listEl.innerHTML = state.exploreVideos.length
    ? state.exploreVideos.map((v) => renderVideoCard(v, { hideCheckbox: true })).join("")
    : `<div class="card muted">Brak materiałów spoza subskrypcji dla wybranego filtra. Skorzystaj z wyszukiwarki odkryć poniżej lub zapisz film do Watch Later na YouTube.</div>`;
}

async function loadClusters() {
  const el = document.getElementById("clusters-container");
  const data = await api("/api/videos/clusters?days=14");
  const clusters = data.clusters || [];
  state.clusters = clusters;
  if (!clusters.length) {
    el.innerHTML = `<div class="muted">Na razie brak powtarzających się tematów między różnymi kanałami z ostatnich 14 dni (pojawią się po pobraniu większej liczby filmów lub analizie AI).</div>`;
    return;
  }
  el.innerHTML = `
    <div class="cluster-grid">
      ${clusters
        .map(
          (c, idx) => `
          <div class="cluster-box">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px; flex-wrap:wrap;">
              <strong>${esc(c.label)}</strong>
              <div style="display:flex; gap:6px; align-items:center;">
                <span class="badge">${c.video_count} filmy / ${c.channel_count} kanały</span>
                <button class="btn btn-sm" data-create-topic-cluster="${idx}">+ Zapisz jako temat</button>
              </div>
            </div>
            <div class="muted" style="font-size:0.82rem; margin-bottom:8px;">
              Lider: <strong>${esc(c.leader_channel)}</strong> — ${esc(c.leader_title)}
            </div>
            <div style="display:flex; flex-direction:column; gap:5px;">
              ${c.videos
                .map(
                  (cv) => `
                  <button class="btn btn-sm" style="justify-content:space-between; text-align:left;" data-open-video="${esc(cv.id)}">
                    <span>${esc(cv.channel_title)}: ${esc(cv.title.slice(0, 48))}${cv.title.length > 48 ? "…" : ""}</span>
                    <span class="badge">${cv.fit_score ? `${cv.fit_score}/10` : "-"}</span>
                  </button>`
                )
                .join("")}
            </div>
          </div>`
        )
        .join("")}
    </div>
  `;
}

// ---------------------------------------------------------------------------
// Video Detail Modal
// ---------------------------------------------------------------------------

async function openVideoModal(videoId) {
  state.currentModalVideoId = videoId;
  const data = await api(`/api/videos/${encodeURIComponent(videoId)}`);
  const v = data.video;
  const analysis = v.ai_analysis;
  const dur = fmtDuration(v.duration_sec);

  const watchFromSec = timestampToSeconds(analysis?.watch_from_timestamp);
  const watchFromHref = watchFromSec > 0 ? `${v.url}&t=${watchFromSec}s` : v.url;

  const bulletsHtml = analysis?.bullets?.length
    ? `<ul class="bullet-list">${analysis.bullets.map((b) => `<li>${esc(b)}</li>`).join("")}</ul>`
    : `<div class="muted">Brak jeszcze streszczenia AI.</div>`;

  const chaptersSource = analysis?.chapters_digest?.length
    ? analysis.chapters_digest
    : (v.chapters || []).map((c) => ({ timestamp: c.timestamp, title: c.title, takeaway: "" }));

  const chaptersHtml = chaptersSource.length
    ? chaptersSource
        .map((ch) => {
          const sec = timestampToSeconds(ch.timestamp);
          return `
            <div class="chapter-row">
              <a href="${esc(v.url)}&t=${sec}s" target="_blank" rel="noopener" class="badge">${esc(ch.timestamp)} ↗</a>
              <div>
                <strong>${esc(ch.title)}</strong>
                ${ch.takeaway ? `<div class="muted" style="font-size:0.84rem;">${esc(ch.takeaway)}</div>` : ""}
              </div>
            </div>`;
        })
        .join("")
    : `<div class="muted">Brak rozdziałów w tym materiale.</div>`;

  const knowledgeLinks = (v.links || []).filter((l) => l.category === "knowledge");
  const furtherReading = analysis?.further_reading || [];

  const linksHtml = [
    ...furtherReading.map(
      (f) =>
        `<li><strong>${esc(f.label)}</strong>: ${
          /^https?:\/\//i.test(f.url_or_topic)
            ? `<a href="${esc(safeHttpUrl(f.url_or_topic))}" target="_blank" rel="noopener">${esc(f.url_or_topic)}</a>`
            : `<span>${esc(f.url_or_topic)}</span>`
        }</li>`
    ),
    ...knowledgeLinks
      .filter((k) => !furtherReading.some((f) => f.url_or_topic === k.url))
      .slice(0, 8)
      .map((k) => `<li><a href="${esc(safeHttpUrl(k.url))}" target="_blank" rel="noopener">${esc(k.domain)} — ${esc(k.url)}</a></li>`),
  ].join("");

  const commentsHtml = (v.comments || []).length
    ? v.comments
        .slice(0, 10)
        .map(
          (c) => `
          <div class="comment-item">
            <div style="display:flex; justify-content:space-between; margin-bottom:3px;">
              <strong>${esc(c.author)}</strong>
              <span class="muted">👍 ${c.likes}</span>
            </div>
            <div>${esc(c.text)}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">Brak pobranych komentarzy — kliknij "Pobierz transkrypcję + komentarze".</div>`;

  const topicOptions = state.topics
    .map((t) => `<option value="${t.id}">${esc(t.name)}</option>`)
    .join("");

  const modalSched = fmtScheduleTime(v.scheduled_start_at);
  const modalIsUpcoming = v.live_status === "upcoming" || Boolean(v.is_upcoming);
  const modalIsLiveNow = v.live_status === "live";
  const modalSchedBanner = modalIsUpcoming
    ? `<div class="upcoming-banner">${esc(
        modalSched
          ? _tr("card_upcoming_hint", "Zaplanowana transmisja na {time} — streszczenie AI będzie dostępne po emisji.").replace("{time}", modalSched)
          : _tr("card_upcoming_hint_generic", "Materiał jeszcze się nie odbył — streszczenie AI będzie dostępne po zakończeniu emisji.")
      )}</div>`
    : modalIsLiveNow
    ? `<div class="upcoming-banner">${esc(_tr("card_live_now_hint", "Transmisja trwa obecnie na żywo — analiza AI będzie dostępna po zakończeniu."))}</div>`
    : "";

  document.getElementById("video-detail-content").innerHTML = `
    <div class="modal-header">
      <div>
        <div class="video-meta">
          <strong>${esc(v.channel_title || "")}</strong>
          ${v.source === "collab" || v.collab_for_channel_id ? `<span class="badge badge-collab">${esc(v.collab_for_channel_title ? `Collab: ${v.collab_for_channel_title}` : "Collab")}</span>` : ""}
          ${v.series_name ? `<span class="badge badge-series">📺 ${esc(v.series_name)}</span>` : ""}
          ${modalIsUpcoming ? `<span class="badge badge-upcoming">${esc(modalSched ? `${_tr("card_upcoming_prefix", "⏳ Zaplanowane:")} ${modalSched}` : _tr("card_upcoming_generic", "⏳ Zaplanowana premiera / LIVE"))}</span>` : ""}
          ${modalIsLiveNow ? `<span class="badge badge-live-now">${esc(_tr("card_live_now", "🔴 TRWA NA ŻYWO"))}</span>` : ""}
          ${fmtPubDate(v) ? `<span>${esc(fmtPubDate(v))}</span>` : ""}
          ${dur ? `<span>${esc(dur)}</span>` : ""}
          ${v.has_transcript ? `<span class="badge badge-watch">Transkrypcja (${esc(v.transcript_lang || "ok")})</span>` : `<span class="badge">Brak transkrypcji</span>`}
        </div>
        <h2 style="margin:4px 0 0; font-size:1.18rem;">${esc(v.title)}</h2>
      </div>
      <button class="btn btn-sm" data-close-modal="modal-video-detail">Zamknij</button>
    </div>

    ${modalSchedBanner}

    <div class="video-actions" style="margin-bottom:12px;">
      <a class="btn btn-sm btn-primary" href="${esc(watchFromHref)}" target="_blank" rel="noopener">
        Otwórz na YouTube ${analysis?.watch_from_timestamp ? `od ${esc(analysis.watch_from_timestamp)}` : ""} ↗
      </a>
      <button class="btn btn-sm" id="modal-btn-enrich">Pobierz transkrypcję + komentarze</button>
      <button class="btn btn-sm btn-primary" id="modal-btn-analyze">${esc(modalIsUpcoming ? _tr("card_check_aired_btn", "Sprawdź status") : _tr("card_analyze_btn", "Analizuj AI"))}</button>
      <button class="btn btn-sm" id="modal-btn-copy-prompt">Kopiuj prompt do Gemini Pro / NotebookLM</button>
    </div>

    <div class="card" style="background:var(--surface-2);">
      <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between;">
        <div class="video-actions">
          ${["to_watch", "watched", "summary_read", "skipped"]
            .map(
              (st) =>
                `<button class="btn btn-sm ${v.status === st ? "btn-active" : ""}" data-modal-status="${st}">${STATUS_LABELS[st]}</button>`
            )
            .join("")}
        </div>
        <div class="video-actions">
          ${["1", "2", "3", "4", "5"]
            .map(
              (r) =>
                `<button class="btn btn-sm ${String(v.user_rating || "") === r ? "btn-active" : ""}" data-modal-rate="${r}" data-current="${esc(v.user_rating || "")}">${r} ★</button>`
            )
            .join("")}
        </div>
        <div class="video-actions">
          ${PRIORITY_KEYS
            .map((k) => {
              const meta = getPriorityMeta(k);
              return `<button class="btn btn-sm ${String(v.priority_tag || "") === k ? "btn-active" : ""}" data-modal-priority="${k}" data-current="${esc(v.priority_tag || "")}">${meta.label}</button>`;
            })
            .join("")}
        </div>
      </div>

      <div style="display:flex; gap:8px; margin-top:10px; flex-wrap:wrap;">
        <input class="input" id="modal-user-note" style="flex:1; min-width:220px;" value="${esc(v.user_note || "")}" placeholder="Twoja krótka notatka (uczy system rekomendacji)..." />
        <button class="btn btn-sm" id="modal-save-note">Zapisz notatkę</button>
        <select class="select" id="modal-attach-topic">
          <option value="">Przypisz do tematu...</option>
          ${topicOptions}
        </select>
      </div>
    </div>

    ${
      analysis
        ? `
        <div class="card" style="background:var(--surface-2);">
          <div style="display:flex; flex-wrap:wrap; gap:8px; margin-bottom:8px;">
            <span class="badge ${getVerdictMeta(analysis.verdict).cls}">
              Werdykt: ${getVerdictMeta(analysis.verdict).label}
            </span>
            <span class="badge">Dopasowanie: ${analysis.fit_score}/10</span>
            <span class="badge">Gęstość wiedzy: ${analysis.value_density}/10</span>
          </div>
          <p style="margin:0 0 8px;"><strong>Sedno:</strong> ${esc(analysis.one_liner)}</p>
          ${analysis.watch_from_reason ? `<p class="muted" style="margin:0 0 8px; font-size:0.87rem;"><strong>Od kiedy oglądać (${esc(analysis.watch_from_timestamp || "00:00")}):</strong> ${esc(analysis.watch_from_reason)}</p>` : ""}
          ${analysis.fit_reason ? `<p class="muted" style="margin:0; font-size:0.85rem;"><strong>Dlaczego taka ocena:</strong> ${esc(analysis.fit_reason)}</p>` : ""}
        </div>`
        : ""
    }

    <div class="section-label">5 kluczowych wniosków</div>
    ${bulletsHtml}

    <div class="section-label">Co mówią komentarze (po odfiltrowaniu spamu i reklam)</div>
    ${analysis?.comments_insight ? `<div class="card" style="background:var(--surface-2); margin-bottom:10px;">${esc(analysis.comments_insight)}</div>` : ""}
    ${commentsHtml}

    <div class="section-label">Rozdziały (kliknij, aby skoczyć do momentu)</div>
    ${chaptersHtml}

    <div class="section-label">Linki do dalszej wiedzy (bez linków sponsorów)</div>
    ${linksHtml ? `<ul class="bullet-list">${linksHtml}</ul>` : `<div class="muted">Brak linków merytorycznych w opisie.</div>`}

    <details style="margin-top:14px;">
      <summary style="cursor:pointer; color:var(--text-muted); font-size:0.88rem;">Wklej analizę JSON ręcznie (z Gemini Pro w przeglądarce)</summary>
      <textarea class="textarea" id="modal-manual-json" rows="5" style="margin-top:8px;" placeholder='Wklej tu odpowiedź JSON z Gemini Pro...'></textarea>
      <button class="btn btn-sm btn-primary" id="modal-btn-import-json" style="margin-top:6px;">Zapisz wklejoną analizę</button>
    </details>
  `;

  openModal("modal-video-detail");
}

// ---------------------------------------------------------------------------
// Topics Tab
// ---------------------------------------------------------------------------

async function loadTopicSuggestions() {
  const grid = document.getElementById("topic-suggestions-grid");
  if (!grid) return;
  try {
    const data = await api("/api/topics/suggestions");
    state.topicSuggestions = data.suggestions || [];
    if (!state.topicSuggestions.length) {
      grid.innerHTML = `<div class="muted">Wszystkie sugerowane tematy są już w Twojej kolekcji.</div>`;
      return;
    }
    const kindLabels = {
      core: "Główny",
      auxiliary: "Pomocniczy",
      from_ratings: "Z ocen 4–5★",
    };
    grid.innerHTML = state.topicSuggestions
      .map(
        (s, idx) => `
        <button class="preset-chip ${s.kind === "auxiliary" ? "auxiliary" : ""}" data-create-preset="${idx}">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
            <strong>+ ${esc(s.name)}</strong>
            <span class="badge">${s.matching_count || 0} filmów</span>
          </div>
          <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; font-size:0.78rem;">
            <span class="muted">${esc((s.description || "").slice(0, 68))}</span>
            <span class="badge">${kindLabels[s.kind] || "Temat"}</span>
          </div>
        </button>`
      )
      .join("");
  } catch {
    grid.innerHTML = "";
  }
}

async function loadTopics() {
  const data = await api("/api/topics");
  state.topics = data.topics || [];

  const selectModal = document.getElementById("modal-urls-topic");
  selectModal.innerHTML =
    `<option value="">Bez przypisywania do tematu</option>` +
    state.topics.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("");

  const outsideTopicSel = document.getElementById("outside-topic-select");
  if (outsideTopicSel) {
    const prev = outsideTopicSel.value;
    outsideTopicSel.innerHTML =
      `<option value="">Profil Gustu / własne</option>` +
      state.topics.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("");
    if ([...outsideTopicSel.options].some((o) => o.value === prev)) outsideTopicSel.value = prev;
  }

  const listEl = document.getElementById("topics-list");
  if (!state.topics.length) {
    listEl.innerHTML = `<div class="muted">Brak tematów. Wybierz kafelek powyżej lub utwórz własny temat po lewej.</div>`;
    return;
  }
  listEl.innerHTML = state.topics
    .map(
      (t) => `
      <button class="btn ${state.activeTopicId === t.id ? "btn-active" : ""}" style="justify-content:space-between;" data-select-topic="${t.id}">
        <span><strong>${esc(t.name)}</strong> ${t.keywords ? `<span class="muted">(${esc(t.keywords)})</span>` : ""}</span>
        <span class="badge">${t.video_count} filmów</span>
      </button>`
    )
    .join("");
}

async function openTopicDetail(topicId) {
  state.activeTopicId = topicId;
  await loadTopics();
  const data = await api(`/api/topics/${topicId}`);
  const t = data.topic;

  document.getElementById("topic-detail-card").classList.remove("hidden");
  document.getElementById("topic-detail-title").textContent = t.name;
  document.getElementById("topic-detail-keywords").textContent =
    [t.description, t.keywords ? `Słowa kluczowe: ${t.keywords}` : ""].filter(Boolean).join(" • ");
  document.getElementById("topic-discover-query").value = t.keywords || t.name;
  document.getElementById("topic-discover-results").innerHTML = "";

  const compBox = document.getElementById("topic-comparison-box");
  if (t.comparison_md) {
    compBox.classList.remove("hidden");
    compBox.innerHTML = `<div class="section-label" style="margin-top:0;">Porównanie filmów w temacie</div><pre style="white-space:pre-wrap; font-family:inherit; margin:0;">${esc(t.comparison_md)}</pre>`;
  } else {
    compBox.classList.add("hidden");
    compBox.innerHTML = "";
  }

  const vidsEl = document.getElementById("topic-videos-list");
  vidsEl.innerHTML = (t.videos || []).length
    ? t.videos.map((v) => renderVideoCard(v, { hideCheckbox: true, topicId: t.id })).join("")
    : `<div class="muted">Ten temat jest jeszcze pusty. Wklej linki powyżej albo wyszukaj kandydatów z YouTube.</div>`;
}

// ---------------------------------------------------------------------------
// Channels & Collab Radar Tabs
// ---------------------------------------------------------------------------

function formatChannelRulesSummary(c) {
  const parts = [];
  if (c.filter_exclude_live) parts.push("🚫 LIVE");
  if (c.filter_include_keywords) parts.push(`+${c.filter_include_keywords}`);
  if (c.filter_exclude_keywords) parts.push(`-${c.filter_exclude_keywords}`);
  if (c.filter_min_duration_min != null || c.filter_max_duration_min != null) {
    const mn = c.filter_min_duration_min ?? 0;
    const mx = c.filter_max_duration_min != null ? `${c.filter_max_duration_min}m` : "∞";
    parts.push(`${mn}–${mx}`);
  }
  return parts.length ? parts.join(" • ") : "Brak";
}

function populateFolderFilterSelect() {
  const sel = document.getElementById("filter-folder");
  if (!sel) return;
  const prev = sel.value;
  const opts = [`<option value="all">Wszystkie foldery</option>`];
  for (const f of state.folders) {
    opts.push(`<option value="${esc(f.key === "__none__" ? "none" : f.name)}">${esc(f.name)} (${f.active_count}/${f.video_count})</option>`);
  }
  sel.innerHTML = opts.join("");
  if ([...sel.options].some((o) => o.value === prev)) sel.value = prev;
}

async function loadFolders() {
  const data = await api("/api/folders");
  state.folders = data.folders || [];
  state.availableFolders = data.available_folders || [];
  populateFolderFilterSelect();

  const grid = document.getElementById("folders-grid");
  if (!grid) return;
  grid.innerHTML = state.folders
    .map((f) => {
      const thumbs = (f.preview_thumbnails || [])
        .slice(0, 4)
        .map((t) => `<img src="${esc(t.thumbnail_url)}" alt="" loading="lazy" />`)
        .join("");
      const mosaic = thumbs || `<div class="folder-mosaic-empty">Brak miniatur</div>`;
      const activeCls = state.activeFolderKey === f.key ? "active" : "";
      const previewCh = (f.channels_preview || []).slice(0, 3).join(", ");
      return `
        <div class="folder-card ${activeCls}" data-open-folder="${esc(f.key)}">
          <div class="folder-mosaic">${mosaic}</div>
          <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
            <strong>📁 ${esc(f.name)}</strong>
            <span class="badge">${f.active_count} nowych / ${f.video_count}</span>
          </div>
          <div class="muted" style="font-size:0.8rem;">
            Kanały: ${f.channel_count}${previewCh ? ` • ${esc(previewCh)}` : ""}
          </div>
        </div>`;
    })
    .join("");
}

function renderFolderScreenCard(v) {
  const analysis = v.ai_analysis;
  const dur = fmtDuration(v.duration_sec);
  const verdict = analysis ? getVerdictMeta(analysis.verdict) : null;
  const isUpcoming = v.live_status === "upcoming" || Boolean(v.is_upcoming);
  const isLiveNow = v.live_status === "live";
  const schedStr = fmtScheduleTime(v.scheduled_start_at);
  const liveBadge = isUpcoming
    ? `<span class="badge badge-upcoming">${esc(schedStr ? `${_tr("card_upcoming_prefix", "⏳ Zaplanowane:")} ${schedStr}` : _tr("card_upcoming_generic", "⏳ Zaplanowana premiera / LIVE"))}</span>`
    : isLiveNow
    ? `<span class="badge badge-live-now">${esc(_tr("card_live_now", "🔴 TRWA NA ŻYWO"))}</span>`
    : "";
  const topicsBadges = (v.topics || [])
    .map((tp) => `<span class="badge badge-topic">📂 Temat: ${esc(tp.name)}</span>`)
    .join(" ");
  const clusterBadge = v.cluster_info
    ? `<span class="badge badge-cluster" title="Powiązane kanały: ${esc((v.cluster_info.other_channels || []).join(', '))}">🔗 Klaster (${v.cluster_info.channel_count} kan.): ${esc(v.cluster_info.label)}</span>`
    : "";
  const isCollab = v.source === "collab" || Boolean(v.collab_for_channel_id);
  const collabBadge = isCollab
    ? `<span class="badge badge-collab">🤝 ${esc(v.collab_for_channel_title || "Collab")}</span>`
    : "";

  return `
    <article class="screen-card" data-video-id="${esc(v.id)}">
      <div class="screen-thumb" data-open-video="${esc(v.id)}">
        <img src="${esc(v.thumbnail_url || "")}" alt="" loading="lazy" />
        ${dur ? `<span class="video-duration">${esc(dur)}</span>` : ""}
      </div>
      <div class="screen-body">
        <div class="video-meta" style="margin-bottom:2px;">
          <strong>${esc(v.channel_title || "Kanał")}</strong>
          ${fmtPubDate(v) ? `<span>${esc(fmtPubDate(v))}</span>` : ""}
          ${liveBadge}
          ${v.series_name ? `<span class="badge badge-series">📺 ${esc(v.series_name)}</span>` : ""}
          ${verdict ? `<span class="badge ${verdict.cls}">${verdict.label}</span>` : ""}
          ${v.user_rating ? `<span class="badge badge-rating">★ ${esc(v.user_rating)}/5</span>` : ""}
        </div>
        <h4 class="screen-title" data-open-video="${esc(v.id)}">${esc(v.title)}</h4>
        <div style="display:flex; flex-wrap:wrap; gap:5px;">
          ${topicsBadges}
          ${clusterBadge}
          ${collabBadge}
        </div>
        <p class="muted" style="font-size:0.82rem; margin:2px 0 6px; flex:1;">
          ${esc(analysis?.one_liner || (v.description || "").slice(0, 120) || "Kliknij szczegóły lub otwórz na YouTube.")}
        </p>
        <div style="display:flex; flex-wrap:wrap; gap:6px;">
          <button class="btn btn-sm btn-primary" data-open-video="${esc(v.id)}">Szczegóły</button>
          <button class="btn btn-sm ${v.status === "watched" ? "btn-active" : ""}" data-status="${esc(v.id)}" data-val="watched">Obejrzane</button>
          <button class="btn btn-sm ${v.status === "skipped" ? "btn-active" : ""}" data-status="${esc(v.id)}" data-val="skipped">Pomiń</button>
          <button class="btn btn-sm ${v.status === "to_watch" ? "btn-active" : ""}" data-yt-watch-later="${esc(v.id)}" title="Dodaj do Watch Later na YouTube">🕒 Watch Later</button>
          <a class="btn btn-sm" href="${esc(v.url)}" target="_blank" rel="noopener">YT ↗</a>
        </div>
      </div>
    </article>`;
}

async function openFolderDetail(folderKey) {
  state.activeFolderKey = folderKey;
  document.querySelectorAll(".folder-card").forEach((el) => {
    el.classList.toggle("active", el.dataset.openFolder === folderKey);
  });
  const statusVal = document.getElementById("folder-video-status")?.value || "active";
  const data = await api(`/api/folders/${encodeURIComponent(folderKey)}/videos?status=${encodeURIComponent(statusVal)}`);
  state.activeFolderTop5 = data.top5_urls || [];

  const card = document.getElementById("folder-detail-card");
  card.classList.remove("hidden");
  document.getElementById("folder-detail-title").textContent = `📁 ${data.folder} (${data.count})`;
  document.getElementById("folder-detail-subtitle").textContent =
    "Duże karty ze screenami, cross-referencjami tematów/klastrów i paczką Top 5 do NotebookLM.";

  const grid = document.getElementById("folder-videos-grid");
  const vids = data.videos || [];
  grid.innerHTML = vids.length
    ? vids.map(renderFolderScreenCard).join("")
    : `<div class="muted">Brak filmów w tym folderze dla wybranego filtra statusu.</div>`;
}

async function loadChannels() {
  const tierFilter = document.getElementById("channels-tier-filter").value;
  const qs = tierFilter && tierFilter !== "all" ? `?tier=${encodeURIComponent(tierFilter)}` : "";
  const [data, foldersRes] = await Promise.all([
    api(`/api/channels${qs}`),
    state.availableFolders.length ? Promise.resolve(null) : api("/api/folders"),
  ]);
  if (foldersRes?.available_folders) state.availableFolders = foldersRes.available_folders;
  state.channels = data.channels || [];
  state.suggestions = data.suggestions || [];

  // Populate suggestions card
  const sugCard = document.getElementById("channel-suggestions-card");
  const sugList = document.getElementById("channel-suggestions-list");
  if (!state.suggestions.length) {
    sugCard.classList.add("hidden");
  } else {
    sugCard.classList.remove("hidden");
    sugList.innerHTML = state.suggestions
      .map(
        (s) => `
        <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; padding:8px 0; border-bottom:1px solid var(--border); flex-wrap:wrap;">
          <div>
            <strong>${esc(s.title)}</strong> — <span class="muted">${esc(s.suggestion_text)}</span>
          </div>
          <div style="display:flex; gap:6px; flex-wrap:wrap;">
            ${
              s.suggestion === "promote_to_core"
                ? `<button class="btn btn-sm" data-set-vip="${esc(s.id)}" title="Przenieś do Core + ⭐ Pilny">⭐ VIP (Pilny)</button>
                   <button class="btn btn-sm btn-primary" data-set-tier="${esc(s.id)}" data-tier="core">Przenieś do Core</button>
                   <button class="btn btn-sm" data-set-tier="${esc(s.id)}" data-tier="watchlist">Na próbę</button>
                   <button class="btn btn-sm btn-danger" data-set-tier="${esc(s.id)}" data-tier="muted">✕</button>`
                : `<button class="btn btn-sm" data-set-tier="${esc(s.id)}" data-tier="watchlist">Przenieś na Watchlist</button>
                   <button class="btn btn-sm btn-danger" data-set-tier="${esc(s.id)}" data-tier="muted">Wycisz</button>`
            }
          </div>
        </div>`
      )
      .join("");
  }

  // Populate channels table
  const verdictFilter = document.getElementById("channels-verdict-filter")?.value || "all";
  const visibleChannels = state.channels.filter((c) => {
    if (verdictFilter === "all") return true;
    if (verdictFilter === "mega_channel") return Boolean(c.is_mega_effective || c.is_mega_channel);
    return c.time_verdict === verdictFilter;
  });
  const tbody = document.getElementById("channels-tbody");
  tbody.innerHTML = visibleChannels
    .map(
      (c) => {
        const folderOpts = [
          `<option value="">— Brak —</option>`,
          ...state.availableFolders.map(
            (fn) => `<option value="${esc(fn)}" ${c.folder === fn ? "selected" : ""}>${esc(fn)}</option>`
          ),
        ];
        if (c.folder && !state.availableFolders.includes(c.folder)) {
          folderOpts.push(`<option value="${esc(c.folder)}" selected>${esc(c.folder)}</option>`);
        }
        const rulesLabel = formatChannelRulesSummary(c);
        const st = c.stats || {};
        const lastTxt =
          st.days_since_last_video != null
            ? st.days_since_last_video === 0
              ? "Dziś"
              : `${st.days_since_last_video}d temu`
            : "—";
        const seriesCnt = (c.detected_series || []).length;
        const isWeak = st.avg_rating != null && st.rated_count >= 2 && st.avg_rating < 3.6;
        const avgHtml = st.avg_rating
          ? `<span style="${isWeak ? "color:var(--red-fg); font-weight:700;" : ""}">★ ${st.avg_rating}/5 (${st.rated_count})</span>`
          : "—";
        const watchRateTxt = st.watch_rate_pct != null ? `${st.watch_rate_pct}% obej.` : "0%";
        const scrolledTxt = st.scrolled_past_videos > 0 ? ` • Przewinięte: ${st.scrolled_past_videos}` : "";
        return `
      <tr>
        <td>
          <strong>${esc(c.title)}</strong>
          <div class="muted" style="font-size:0.76rem; display:flex; gap:8px; align-items:center; flex-wrap:wrap; margin-top:2px;">
            <label style="display:inline-flex; align-items:center; gap:4px; cursor:pointer;">
              <input type="checkbox" data-ch-collab="${esc(c.id)}" ${c.track_collabs ? "checked" : ""} />
              <span>Radar collabów</span>
            </label>
            <span>• ${watchRateTxt}${scrolledTxt}</span>
          </div>
        </td>
        <td>
          <select class="select" data-ch-tier="${esc(c.id)}">
            <option value="core" ${c.tier === "core" ? "selected" : ""}>Core (Subskrypcja)</option>
            <option value="watchlist" ${c.tier === "watchlist" ? "selected" : ""}>Watchlist</option>
            <option value="adhoc" ${c.tier === "adhoc" ? "selected" : ""}>Spoza subów</option>
            <option value="muted" ${c.tier === "muted" ? "selected" : ""}>Pominięty (Wyciszony)</option>
          </select>
        </td>
        <td>
          <select class="select" data-ch-folder="${esc(c.id)}" style="max-width:165px;">
            ${folderOpts.join("")}
          </select>
        </td>
        <td><strong>${st.videos_7d ?? 0}</strong> / ${st.videos_30d ?? 0}</td>
        <td><span class="muted" style="font-size:0.82rem;">${esc(lastTxt)}</span></td>
        <td>
          <button class="btn btn-sm ${rulesLabel !== "Brak" ? "btn-active" : ""}" data-edit-rules="${esc(c.id)}" title="${esc(rulesLabel)}">
            ⚙️ ${esc(rulesLabel.length > 20 ? rulesLabel.slice(0, 20) + "…" : rulesLabel)}
          </button>
          ${seriesCnt ? `<div class="muted" style="font-size:0.74rem; margin-top:2px;">Serie: ${seriesCnt}</div>` : ""}
        </td>
        <td style="text-align:center;">
          <div style="display:inline-flex; gap:8px; align-items:center;">
            <input type="checkbox" data-ch-priority="${esc(c.id)}" ${c.is_priority_channel ? "checked" : ""} title="⭐ Pilny (VIP) — priorytet w Inboksie i Digeście" />
            <input type="checkbox" data-ch-mega="${esc(c.id)}" ${c.is_mega_channel ? "checked" : ""} title="🏭 Kombajn — per-film foldery i serie" />
          </div>
        </td>
        <td>${avgHtml}</td>
        <td><span class="badge ${esc(c.time_verdict_cls || "badge-verdict-ok")}">${esc(c.time_verdict_label || "✅ OK")}</span></td>
        <td><button class="btn btn-sm btn-danger" data-del-channel="${esc(c.id)}">Usuń</button></td>
      </tr>`;
      }
    )
    .join("");

  // Populate Collab Radar controls
  const collabSelect = document.getElementById("collab-channel-select");
  collabSelect.innerHTML = state.channels
    .filter((c) => c.tier !== "muted")
    .map((c) => `<option value="${esc(c.id)}">${esc(c.title)} (${c.tier})</option>`)
    .join("");

  const tracked = state.channels.filter((c) => c.track_collabs);
  const trackedEl = document.getElementById("collab-tracked-list");
  trackedEl.innerHTML = tracked.length
    ? tracked
        .map(
          (c) => `
          <span class="pill ok">
            ${esc(c.title)}${c.collab_query ? ` (${esc(c.collab_query)})` : ""}
            <button class="btn btn-sm" style="padding:1px 6px;" data-disable-collab="${esc(c.id)}">×</button>
          </span>`
        )
        .join("")
    : `<span class="muted">Nie wybrano jeszcze żadnego autora do Radaru Collabów.</span>`;
}

async function loadCollabFindings() {
  const showDone = document.getElementById("collab-show-done")?.checked ?? false;
  const qs = showDone ? "source=collab&status=all&limit=100" : "source=collab&status=active&limit=100";
  const data = await api(`/api/videos?${qs}`);
  let list = data.videos || [];
  if (!showDone) {
    list = list.filter((v) => !v.user_rating);
  }
  const el = document.getElementById("collab-findings-list");
  el.innerHTML = list.length
    ? list.map((v) => renderVideoCard(v, { hideCheckbox: true })).join("")
    : `<div class="muted">${showDone ? "Brak wykrytych występów gościnnych." : "Wszystkie występy gościnne zostały już obejrzane lub ocenione (zaznacz „Pokaż też obejrzane i ocenione”, aby zobaczyć historię)."}</div>`;
}

document.getElementById("collab-show-done")?.addEventListener("change", loadCollabFindings);

// ---------------------------------------------------------------------------
// Daily Digest Tab
// ---------------------------------------------------------------------------

function renderDigestVideosFiltered() {
  const vidsList = document.getElementById("digest-videos-list");
  if (!vidsList) return;
  const maxMin = state.digestBudgetMaxMin === "all" ? null : Number(state.digestBudgetMaxMin);
  const filtered = (state.digestVideosRaw || []).filter((v) => {
    if (!maxMin) return true;
    return v.duration_sec && v.duration_sec <= maxMin * 60;
  });
  vidsList.innerHTML = filtered.length
    ? filtered.map((v) => renderVideoCard(v, { hideCheckbox: true })).join("")
    : `<div class="muted">${maxMin ? `Brak materiałów ≤ ${maxMin} min w tym digeście.` : "Brak materiałów w tym digeście."}</div>`;
}

function renderDigestPayload(digest, videos) {
  const banner = document.getElementById("digest-status-banner");
  const mdBox = document.getElementById("digest-markdown-box");
  const clCard = document.getElementById("digest-clusters-card");
  const clBox = document.getElementById("digest-clusters-box");
  state.digestVideosRaw = videos || [];

  if (!digest) {
    banner.textContent = "Brak wygenerowanego digestu dla wybranej daty.";
    mdBox.innerHTML = `<span class="muted">${esc(window.t("digest_empty", "Kliknij „Generuj / Odśwież teraz”."))}</span>`;
    clCard.classList.add("hidden");
    renderDigestVideosFiltered();
    return;
  }

  banner.textContent = `Data: ${digest.digest_date} • Przeanalizowano AI: ${digest.videos_analyzed} • Silnik: ${digest.provider_used || "deterministic"} • Wygenerowano: ${fmtDate(digest.created_at)}`;
  mdBox.innerHTML = renderSimpleMarkdown(digest.summary_md);

  const clusters = digest.clusters || [];
  if (clusters.length) {
    clCard.classList.remove("hidden");
    clBox.innerHTML = `<div class="cluster-grid">${clusters
      .map(
        (c) => `
        <div class="cluster-box">
          <div style="display:flex; justify-content:space-between; gap:8px; margin-bottom:6px;">
            <strong>${esc(c.label)}</strong>
            <span class="badge">${c.video_count} filmy / ${c.channel_count} kanały</span>
          </div>
          <div class="muted" style="font-size:0.82rem;">Lider: <strong>${esc(c.leader_channel)}</strong> — ${esc(c.leader_title)}</div>
        </div>`
      )
      .join("")}</div>`;
  } else {
    clCard.classList.add("hidden");
    clBox.innerHTML = "";
  }

  renderDigestVideosFiltered();
}

async function loadDigestDetail(dateStr) {
  const target = dateStr || state.activeDigestDate;
  if (!target) {
    renderDigestPayload(null, []);
    return;
  }
  state.activeDigestDate = target;
  const data = await api(`/api/digests/${encodeURIComponent(target)}`);
  renderDigestPayload(data.digest, data.videos || []);
}

async function loadDigests() {
  const data = await api("/api/digests?limit=30");
  state.digests = data.digests || [];
  const sel = document.getElementById("digest-date-select");
  if (!state.digests.length) {
    sel.innerHTML = `<option value="">Brak zapisanych dni</option>`;
    state.activeDigestDate = null;
    renderDigestPayload(null, []);
    return;
  }
  if (!state.activeDigestDate || !state.digests.some((d) => d.digest_date === state.activeDigestDate)) {
    state.activeDigestDate = state.digests[0].digest_date;
  }
  sel.innerHTML = state.digests
    .map(
      (d) =>
        `<option value="${esc(d.digest_date)}" ${d.digest_date === state.activeDigestDate ? "selected" : ""}>${esc(d.digest_date)} (${d.top_videos?.length || 0} filmów)</option>`
    )
    .join("");
  await loadDigestDetail(state.activeDigestDate);
}

// ---------------------------------------------------------------------------
// Settings Tab
// ---------------------------------------------------------------------------

function toggleProviderFields() {
  const provider = document.getElementById("setting-llm-provider").value;
  const synth = document.getElementById("setting-synthesis-provider").value;
  const effectiveSynth = synth === "same" ? provider : synth;
  document.getElementById("ollama-fields").classList.toggle("hidden", provider !== "ollama" && effectiveSynth !== "ollama");
  document.getElementById("gemini-fields").classList.toggle("hidden", provider !== "gemini" && effectiveSynth !== "gemini");
  document.getElementById("synthesis-ollama-model-wrap").classList.toggle("hidden", effectiveSynth !== "ollama");
}

async function loadSettings() {
  const data = await api("/api/settings");
  const s = data.settings || {};
  state.settings = s;
  document.getElementById("setting-taste-profile").value = s.taste_profile || "";
  const discEl = document.getElementById("setting-discovery-interests");
  if (discEl) discEl.value = s.discovery_interests || "";
  const outsideIn = document.getElementById("outside-interests-input");
  if (outsideIn && !outsideIn.value && s.discovery_interests) outsideIn.value = s.discovery_interests;
  document.getElementById("setting-llm-provider").value = s.llm_provider || "ollama";
  document.getElementById("setting-ollama-url").value = s.ollama_base_url || "http://localhost:11434";
  document.getElementById("setting-ollama-model").value = s.ollama_model || "gemma4:12b";
  document.getElementById("setting-ollama-num-ctx").value = s.ollama_num_ctx || "32768";
  document.getElementById("setting-ollama-temp").value = s.ollama_temperature || "0.15";
  document.getElementById("setting-ollama-think").checked = (s.ollama_think ?? "0") === "1";
  document.getElementById("setting-synthesis-provider").value = s.synthesis_provider || "same";
  document.getElementById("setting-synthesis-ollama-model").value = s.synthesis_ollama_model || "";
  document.getElementById("setting-semantic-search").checked = (s.semantic_search_enabled ?? "1") === "1";
  document.getElementById("setting-ollama-embed-model").value = s.ollama_embed_model || "bge-m3";
  document.getElementById("setting-gemini-key").value = s.gemini_api_key || "";
  document.getElementById("setting-gemini-model").value = s.gemini_model || "gemini-2.5-flash";
  document.getElementById("setting-yt-key").value = s.youtube_api_key || "";
  document.getElementById("setting-rss-days").value = s.rss_days_lookback || "14";
  document.getElementById("setting-auto-sync").checked = (s.auto_sync_on_startup ?? "1") === "1";
  document.getElementById("setting-auto-collab").checked = (s.auto_collab_scan_daily ?? "1") === "1";
  document.getElementById("setting-auto-daily-digest").checked = (s.auto_daily_digest ?? "1") === "1";
  const digestIncCb = document.getElementById("setting-digest-include-watched");
  const digestTabIncCb = document.getElementById("digest-include-watched");
  const incWatchedVal = (s.digest_include_watched ?? "1") === "1";
  if (digestIncCb) digestIncCb.checked = incWatchedVal;
  if (digestTabIncCb) digestTabIncCb.checked = incWatchedVal;
  if (window.applyUiTheme) window.applyUiTheme(s.ui_theme || "yt-dark");
  if (window.applyUiLanguage) window.applyUiLanguage(s.ui_language || "pl");
  document.getElementById("setting-digest-max-analyze").value = s.daily_digest_max_analyze || "10";
  const extIdEl = document.getElementById("setting-allowed-ext-id");
  if (extIdEl) extIdEl.value = s.allowed_extension_id || "";
  toggleProviderFields();
}

async function saveSettings() {
  const payload = {
    llm_provider: document.getElementById("setting-llm-provider").value,
    ollama_base_url: document.getElementById("setting-ollama-url").value.trim(),
    ollama_model: document.getElementById("setting-ollama-model").value.trim(),
    ollama_num_ctx: document.getElementById("setting-ollama-num-ctx").value,
    ollama_temperature: document.getElementById("setting-ollama-temp").value.trim() || "0.15",
    ollama_think: document.getElementById("setting-ollama-think").checked ? "1" : "0",
    synthesis_provider: document.getElementById("setting-synthesis-provider").value,
    synthesis_ollama_model: document.getElementById("setting-synthesis-ollama-model").value.trim(),
    semantic_search_enabled: document.getElementById("setting-semantic-search").checked ? "1" : "0",
    ollama_embed_model: document.getElementById("setting-ollama-embed-model").value.trim() || "bge-m3",
    gemini_api_key: document.getElementById("setting-gemini-key").value.trim(),
    gemini_model: document.getElementById("setting-gemini-model").value.trim(),
    youtube_api_key: document.getElementById("setting-yt-key").value.trim(),
    taste_profile: document.getElementById("setting-taste-profile").value.trim(),
    discovery_interests: document.getElementById("setting-discovery-interests")?.value.trim() || "",
    rss_days_lookback: document.getElementById("setting-rss-days").value.trim() || "14",
    auto_sync_on_startup: document.getElementById("setting-auto-sync").checked ? "1" : "0",
    auto_collab_scan_daily: document.getElementById("setting-auto-collab").checked ? "1" : "0",
    auto_daily_digest: document.getElementById("setting-auto-daily-digest").checked ? "1" : "0",
    digest_include_watched: document.getElementById("setting-digest-include-watched")?.checked ? "1" : "0",
    daily_digest_max_analyze: document.getElementById("setting-digest-max-analyze").value.trim() || "10",
    allowed_extension_id: document.getElementById("setting-allowed-ext-id")?.value.trim() || "",
  };
  await api("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  state.settings = { ...state.settings, ...payload };
  await loadHealth();
  toast("Zapisano ustawienia.", "ok");
}

// ---------------------------------------------------------------------------
// Batch Analysis & Actions
// ---------------------------------------------------------------------------

async function analyzeSingleVideo(videoId) {
  const res = await api(`/api/videos/${encodeURIComponent(videoId)}/analyze`, { method: "POST" });
  if (res.mode === "manual") {
    await copyText(res.prompt, "Tryb ręczny: skopiowano prompt do schowka! Wklej go w Gemini Pro.");
    await openVideoModal(videoId);
  }
  return res;
}

async function runBatchAnalyze() {
  let ids = Array.from(state.selectedVideoIds);
  if (!ids.length) {
    ids = state.videos
      .filter((v) => !v.ai_analysis && v.live_status !== "upcoming" && !v.is_upcoming)
      .slice(0, 10)
      .map((v) => v.id);
  }
  if (!ids.length) {
    toast("Brak zaznaczonych lub nieprzeanalizowanych filmów.", "error");
    return;
  }
  if ((state.settings.llm_provider || "") === "manual") {
    toast("Tryb ręczny analizuje po 1 filmie (otwórz film i skopiuj prompt).", "error");
    return;
  }

  const box = document.getElementById("batch-progress-box");
  const txt = document.getElementById("batch-progress-text");
  const pct = document.getElementById("batch-progress-pct");
  const fill = document.getElementById("batch-progress-fill");
  box.classList.remove("hidden");

  let okCount = 0;
  let upcomingSkipped = 0;
  for (let i = 0; i < ids.length; i++) {
    const vid = ids[i];
    const progress = Math.round(((i + 1) / ids.length) * 100);
    txt.textContent = `Analizowanie filmu ${i + 1} z ${ids.length} (${vid})...`;
    pct.textContent = `${progress}%`;
    fill.style.width = `${progress}%`;
    try {
      const r = await api(`/api/videos/${encodeURIComponent(vid)}/analyze`, { method: "POST" });
      if (r.mode === "upcoming" || r.mode === "live_now") {
        upcomingSkipped++;
      } else {
        okCount++;
      }
    } catch (err) {
      toast(`Błąd przy ${vid}: ${err.message}`, "error");
    }
  }

  box.classList.add("hidden");
  if (okCount > 0 && (state.settings.semantic_search_enabled ?? "1") === "1") {
    try {
      await api("/api/embeddings/reindex", { method: "POST" });
      await loadHealth();
    } catch {
      // ignore embedding sync errors when Ollama embed model is absent
    }
  }
  await loadInbox();
  toast(
    upcomingSkipped > 0
      ? `Przeanalizowano ${okCount}/${ids.length} filmów (pominięto ${upcomingSkipped} przed emisją).`
      : `Przeanalizowano ${okCount}/${ids.length} filmów.`,
    "ok"
  );
}

// ---------------------------------------------------------------------------
// Event Wiring
// ---------------------------------------------------------------------------

document.addEventListener("click", async (ev) => {
  const t = ev.target;

  // Tabs
  const tabBtn = t.closest(".tab-btn");
  if (tabBtn) {
    const name = tabBtn.dataset.tab;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === tabBtn));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${name}`));
    if (name === "digest") await loadDigests();
    if (name === "inbox") await loadInbox();
    if (name === "explore") await loadExplore();
    if (name === "folders") await loadFolders();
    if (name === "topics") await Promise.all([loadTopics(), loadTopicSuggestions(), loadClusters()]);
    if (name === "collabs") {
      await Promise.all([loadChannels(), loadCollabFindings(), loadHealth()]);
    }
    if (name === "channels") await Promise.all([loadChannels(), loadChannelHygiene()]);
    if (name === "settings") await loadSettings();
    return;
  }

  if (t.id === "btn-jump-to-explore") {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "explore"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-explore"));
    await loadExplore();
    return;
  }

  const presetChip = t.closest("[data-create-preset]");
  if (presetChip) {
    const idx = Number(presetChip.dataset.createPreset);
    const preset = state.topicSuggestions[idx];
    if (!preset) return;
    presetChip.disabled = true;
    try {
      const res = await api("/api/topics", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: preset.name,
          keywords: preset.keywords,
          description: preset.description || "",
        }),
      });
      const tid = res.topic?.id;
      let attached = 0;
      if (tid) {
        const syncRes = await api(`/api/topics/${tid}/auto-attach`, { method: "POST" });
        attached = syncRes.attached || 0;
        await openTopicDetail(tid);
      }
      await loadTopicSuggestions();
      toast(`Utworzono Smart Kolekcję „${preset.name}” (dopięto ${attached} filmów).`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      presetChip.disabled = false;
    }
    return;
  }

  const inboxBudgetBtn = t.closest("[data-inbox-budget]");
  if (inboxBudgetBtn) {
    const val = inboxBudgetBtn.dataset.inboxBudget;
    document.querySelectorAll("[data-inbox-budget]").forEach((b) => b.classList.toggle("active", b === inboxBudgetBtn));
    const durSel = document.getElementById("filter-duration");
    if (durSel) durSel.value = val;
    await loadInbox();
    return;
  }

  const digestBudgetBtn = t.closest("[data-digest-budget]");
  if (digestBudgetBtn) {
    state.digestBudgetMaxMin = digestBudgetBtn.dataset.digestBudget;
    document.querySelectorAll("[data-digest-budget]").forEach((b) => b.classList.toggle("active", b === digestBudgetBtn));
    renderDigestVideosFiltered();
    return;
  }

  // Add to YouTube Watch Later + mark to_watch
  const wlBtn = t.closest("[data-yt-watch-later]");
  if (wlBtn) {
    const vid = wlBtn.dataset.ytWatchLater;
    window.open(`https://www.youtube.com/watch?v=${encodeURIComponent(vid)}&ytd_wl=1#ytd_wl=1`, "_blank", "noopener");
    try {
      await api(`/api/videos/${encodeURIComponent(vid)}/feedback`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: "to_watch" }),
      });
      await refreshActiveView();
      toast("Oznaczono 'Do obejrzenia' i otwarto YouTube (wtyczka doda do Watch Later).", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  // Subscribe suggested external channel (Watchlist or Core)
  const addSugChBtn = t.closest("[data-add-suggested-channel]");
  if (addSugChBtn) {
    const target = addSugChBtn.dataset.addSuggestedChannel;
    const tier = addSugChBtn.dataset.tier || "watchlist";
    addSugChBtn.disabled = true;
    addSugChBtn.textContent = "Dodaję...";
    try {
      await api("/api/channels", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url_or_id: target, tier }),
      });
      addSugChBtn.textContent = "Dodano ✓";
      await Promise.all([loadChannels(), loadHealth()]);
      toast(`Dodano kanał do poziomu ${tier === "core" ? "Core" : "Watchlist"}.`, "ok");
    } catch (err) {
      addSugChBtn.disabled = false;
      addSugChBtn.textContent = tier === "core" ? "+ Core" : "+ Watchlist";
      toast(err.message, "error");
    }
    return;
  }

  // Close modals
  const closeTarget = t.closest("[data-close-modal]")?.dataset.closeModal;
  if (closeTarget) {
    closeModal(closeTarget);
    return;
  }
  if (t.classList.contains("modal-backdrop")) {
    t.classList.remove("open");
    return;
  }

  // Open video detail modal
  const openVid = t.closest("[data-open-video]")?.dataset.openVideo;
  if (openVid) {
    try {
      await openVideoModal(openVid);
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  // Tag chip quick filter
  const tagClick = t.closest("[data-tag-click]")?.dataset.tagClick;
  if (tagClick) {
    document.getElementById("filter-tag").value = tagClick;
    await loadInbox();
    return;
  }

  // Analyze single video
  const analyzeVid = t.closest("[data-analyze-one]")?.dataset.analyzeOne;
  if (analyzeVid) {
    const btn = t.closest("[data-analyze-one]");
    btn.disabled = true;
    btn.textContent = "Sprawdzam...";
    try {
      const res = await analyzeSingleVideo(analyzeVid);
      await refreshActiveView();
      if (res?.mode === "upcoming" || res?.mode === "live_now") {
        toast(res.message, "ok");
      } else {
        toast("Analiza zakończona.", "ok");
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
    return;
  }

  // Card status, rating & priority tag
  const statusBtn = t.closest("[data-status]");
  if (statusBtn) {
    try {
      await api(`/api/videos/${encodeURIComponent(statusBtn.dataset.status)}/feedback`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status: statusBtn.dataset.val }),
      });
      await refreshActiveView();
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  const rateBtn = t.closest("[data-rate]");
  if (rateBtn) {
    try {
      const isClearing = rateBtn.dataset.current === rateBtn.dataset.val;
      await api(`/api/videos/${encodeURIComponent(rateBtn.dataset.rate)}/feedback`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(isClearing ? { clear_rating: true } : { user_rating: rateBtn.dataset.val }),
      });
      await refreshActiveView();
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  const prioBtn = t.closest("[data-priority]");
  if (prioBtn) {
    try {
      const isClearing = prioBtn.dataset.current === prioBtn.dataset.val;
      await api(`/api/videos/${encodeURIComponent(prioBtn.dataset.priority)}/feedback`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(isClearing ? { clear_priority_tag: true } : { priority_tag: prioBtn.dataset.val }),
      });
      await refreshActiveView();
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  // Click on inbox card body updates focus index
  const cardEl = t.closest("#inbox-list .video-card[data-index]");
  if (cardEl && !t.closest("button, a, input, select, textarea")) {
    setFocusedIndex(Number(cardEl.dataset.index));
  }

  // Modal actions
  if (t.id === "modal-btn-enrich" && state.currentModalVideoId) {
    t.disabled = true;
    t.textContent = "Pobieranie...";
    try {
      await api(`/api/videos/${encodeURIComponent(state.currentModalVideoId)}/enrich`, { method: "POST" });
      await openVideoModal(state.currentModalVideoId);
      toast("Pobrano metadane, rozdziały, napisy i komentarze.", "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      t.disabled = false;
    }
    return;
  }

  if (t.id === "modal-btn-analyze" && state.currentModalVideoId) {
    t.disabled = true;
    t.textContent = "Sprawdzam...";
    try {
      const res = await analyzeSingleVideo(state.currentModalVideoId);
      await openVideoModal(state.currentModalVideoId);
      await refreshActiveView();
      if (res?.mode === "upcoming" || res?.mode === "live_now") {
        toast(res.message, "ok");
      } else {
        toast("Gotowe!", "ok");
      }
    } catch (err) {
      toast(err.message, "error");
    } finally {
      t.disabled = false;
    }
    return;
  }

  if (t.id === "modal-btn-copy-prompt" && state.currentModalVideoId) {
    try {
      const res = await api(`/api/videos/${encodeURIComponent(state.currentModalVideoId)}/prompt-bundle`);
      await copyText(res.prompt, "Skopiowano paczkę promptu do schowka (wklej w Gemini Pro lub NotebookLM).");
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  if (t.id === "modal-btn-import-json" && state.currentModalVideoId) {
    const raw = document.getElementById("modal-manual-json").value.trim();
    if (!raw) return toast("Wklej najpierw JSON.", "error");
    try {
      await api(`/api/videos/${encodeURIComponent(state.currentModalVideoId)}/import-analysis`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ analysis: raw }),
      });
      await openVideoModal(state.currentModalVideoId);
      await loadInbox();
      toast("Zapisano wklejoną analizę AI.", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  if (t.dataset.modalStatus && state.currentModalVideoId) {
    await api(`/api/videos/${encodeURIComponent(state.currentModalVideoId)}/feedback`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: t.dataset.modalStatus }),
    });
    await openVideoModal(state.currentModalVideoId);
    await refreshActiveView();
    return;
  }

  if (t.dataset.modalRate && state.currentModalVideoId) {
    const isClearing = t.dataset.current === t.dataset.modalRate;
    await api(`/api/videos/${encodeURIComponent(state.currentModalVideoId)}/feedback`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(isClearing ? { clear_rating: true } : { user_rating: t.dataset.modalRate }),
    });
    await openVideoModal(state.currentModalVideoId);
    await refreshActiveView();
    return;
  }

  if (t.dataset.modalPriority && state.currentModalVideoId) {
    const isClearing = t.dataset.current === t.dataset.modalPriority;
    await api(`/api/videos/${encodeURIComponent(state.currentModalVideoId)}/feedback`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(isClearing ? { clear_priority_tag: true } : { priority_tag: t.dataset.modalPriority }),
    });
    await openVideoModal(state.currentModalVideoId);
    await refreshActiveView();
    return;
  }

  if (t.id === "modal-save-note" && state.currentModalVideoId) {
    const note = document.getElementById("modal-user-note").value;
    await api(`/api/videos/${encodeURIComponent(state.currentModalVideoId)}/feedback`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_note: note }),
    });
    toast("Zapisano notatkę.", "ok");
    return;
  }

  // Create topic from cluster
  const clusterTopicBtn = t.closest("[data-create-topic-cluster]");
  if (clusterTopicBtn) {
    const idx = Number(clusterTopicBtn.dataset.createTopicCluster);
    const cluster = state.clusters[idx];
    if (!cluster) return;
    clusterTopicBtn.disabled = true;
    try {
      const created = await api("/api/topics", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: cluster.label,
          keywords: (cluster.tags || []).join(", "),
          description: `Utworzono z klastra (${cluster.video_count} filmów z ${cluster.channel_count} kanałów)`,
        }),
      });
      await api(`/api/topics/${created.topic.id}/videos`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_ids: (cluster.videos || []).map((v) => v.id) }),
      });
      await openTopicDetail(created.topic.id);
      toast(`Zapisano temat „${cluster.label}”.`, "ok");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      clusterTopicBtn.disabled = false;
    }
    return;
  }

  // Topic selection & detach & discover add
  const topicSelectBtn = t.closest("[data-select-topic]");
  if (topicSelectBtn) {
    await openTopicDetail(Number(topicSelectBtn.dataset.selectTopic));
    return;
  }

  const detachBtn = t.closest("[data-detach-topic]");
  if (detachBtn) {
    await api(`/api/topics/${detachBtn.dataset.detachTopic}/videos/${encodeURIComponent(detachBtn.dataset.vid)}`, {
      method: "DELETE",
    });
    await openTopicDetail(Number(detachBtn.dataset.detachTopic));
    return;
  }

  const addDiscoveredBtn = t.closest("[data-add-discovered]");
  if (addDiscoveredBtn && state.activeTopicId) {
    addDiscoveredBtn.disabled = true;
    addDiscoveredBtn.textContent = "Dodaję...";
    try {
      await api(`/api/topics/${state.activeTopicId}/videos`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ urls: [addDiscoveredBtn.dataset.addDiscovered], auto_enrich: true }),
      });
      await openTopicDetail(state.activeTopicId);
      toast("Dodano film do tematu.", "ok");
    } catch (err) {
      toast(err.message, "error");
    }
    return;
  }

  // Cancel passive scroll-by timer when user interacts with card
  const clickedInboxCard = t.closest("#inbox-list .video-card[data-new-impression='1']");
  if (clickedInboxCard && typeof clickedInboxCard._cancelImpTimer === "function" && t.closest("button, a")) {
    clickedInboxCard._cancelImpTimer();
  }

  // Channel suggestions / VIP / delete / disable collab
  const setVipBtn = t.closest("[data-set-vip]");
  if (setVipBtn) {
    await api(`/api/channels/${encodeURIComponent(setVipBtn.dataset.setVip)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tier: "core", is_priority_channel: true }),
    });
    await Promise.all([loadChannels(), refreshActiveView()]);
    toast("Dodano kanał do Core i oznaczono jako ⭐ Pilny (VIP).", "ok");
    return;
  }

  const seriesClick = t.closest("[data-series-click]")?.dataset.seriesClick;
  if (seriesClick) {
    state.activeSeriesFilter = state.activeSeriesFilter === seriesClick ? "" : seriesClick;
    if (!document.getElementById("tab-inbox")?.classList.contains("active")) {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "inbox"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-inbox"));
    }
    await loadInbox();
    return;
  }

  if (t.closest("[data-series-clear]")) {
    state.activeSeriesFilter = "";
    await loadInbox();
    return;
  }

  const setTierBtn = t.closest("[data-set-tier]");
  if (setTierBtn) {
    await api(`/api/channels/${encodeURIComponent(setTierBtn.dataset.setTier)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tier: setTierBtn.dataset.tier }),
    });
    await Promise.all([loadChannels(), refreshActiveView()]);
    toast("Zmieniono poziom kanału.", "ok");
    return;
  }

  const delChannelBtn = t.closest("[data-del-channel]");
  if (delChannelBtn) {
    await api(`/api/channels/${encodeURIComponent(delChannelBtn.dataset.delChannel)}`, { method: "DELETE" });
    await Promise.all([loadChannels(), loadHealth()]);
    return;
  }

  const disCollabBtn = t.closest("[data-disable-collab]");
  if (disCollabBtn) {
    await api(`/api/channels/${encodeURIComponent(disCollabBtn.dataset.disableCollab)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ track_collabs: false }),
    });
    await loadChannels();
    return;
  }

  const openFolderCard = t.closest("[data-open-folder]");
  if (openFolderCard) {
    await openFolderDetail(openFolderCard.dataset.openFolder);
    return;
  }

  const folderBadge = t.closest("[data-folder-badge]");
  if (folderBadge) {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "folders"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-folders"));
    await loadFolders();
    await openFolderDetail(folderBadge.dataset.folderBadge);
    return;
  }

  const editRulesBtn = t.closest("[data-edit-rules]");
  if (editRulesBtn) {
    const cid = editRulesBtn.dataset.editRules;
    const ch = state.channels.find((x) => x.id === cid) || state.trialChannels.find((x) => x.id === cid);
    if (ch) {
      state.rulesModalChannelId = cid;
      document.getElementById("rules-modal-title").textContent = `Reguły: ${ch.title}`;
      document.getElementById("rules-include-kw").value = ch.filter_include_keywords || "";
      document.getElementById("rules-exclude-kw").value = ch.filter_exclude_keywords || "";
      document.getElementById("rules-min-min").value = ch.filter_min_duration_min ?? "";
      document.getElementById("rules-max-min").value = ch.filter_max_duration_min ?? "";
      const excLiveCb = document.getElementById("rules-exclude-live");
      if (excLiveCb) excLiveCb.checked = Boolean(ch.filter_exclude_live);

      const seriesWrap = document.getElementById("rules-detected-series-wrap");
      const seriesList = document.getElementById("rules-detected-series-list");
      const detected = ch.detected_series || [];
      if (seriesWrap && seriesList) {
        if (detected.length) {
          seriesWrap.classList.remove("hidden");
          seriesList.innerHTML = detected
            .map(
              (s) => `
              <span class="badge badge-series" style="gap:4px;">
                ${esc(s.name)} (${s.count})
                <button class="btn btn-sm" style="padding:0 5px;" data-series-add-inc="${esc(s.name)}" title="Wymagaj tej serii">+</button>
                <button class="btn btn-sm" style="padding:0 5px;" data-series-add-exc="${esc(s.name)}" title="Wyklucz tę serię">−</button>
              </span>`
            )
            .join("");
        } else {
          seriesWrap.classList.add("hidden");
          seriesList.innerHTML = "";
        }
      }
      openModal("modal-channel-rules");
    }
    return;
  }

  const addSeriesInc = t.closest("[data-series-add-inc]")?.dataset.seriesAddInc;
  if (addSeriesInc) {
    const inp = document.getElementById("rules-include-kw");
    const cur = inp.value.split(",").map((x) => x.trim()).filter(Boolean);
    if (!cur.includes(addSeriesInc)) cur.push(addSeriesInc);
    inp.value = cur.join(", ");
    return;
  }

  const addSeriesExc = t.closest("[data-series-add-exc]")?.dataset.seriesAddExc;
  if (addSeriesExc) {
    const inp = document.getElementById("rules-exclude-kw");
    const cur = inp.value.split(",").map((x) => x.trim()).filter(Boolean);
    if (!cur.includes(addSeriesExc)) cur.push(addSeriesExc);
    inp.value = cur.join(", ");
    return;
  }

  const dismissOutBtn = t.closest("[data-dismiss-outside]");
  if (dismissOutBtn) {
    const vid = dismissOutBtn.dataset.dismissOutside;
    dismissOutBtn.disabled = true;
    try {
      await api("/api/discover/dismiss", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ video_id: vid }),
      });
      dismissOutBtn.closest(".screen-card")?.remove();
      toast("Ukryto propozycję — nie pojawi się ponownie.", "ok");
    } catch (err) {
      dismissOutBtn.disabled = false;
      toast(err.message, "error");
    }
    return;
  }

  const addOutsideBtn = t.closest("[data-add-outside]");
  if (addOutsideBtn) {
    addOutsideBtn.disabled = true;
    addOutsideBtn.textContent = "Dodaję...";
    try {
      await api("/api/videos/add-url", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          urls: [addOutsideBtn.dataset.addOutside],
          source: "topic_search",
          initial_status: "to_watch",
          auto_enrich: true,
        }),
      });
      addOutsideBtn.textContent = "Dodano ✓";
      toast("Dodano film do kolejki Do sprawdzenia.", "ok");
      await Promise.all([loadExplore(), loadHealth()]);
    } catch (err) {
      addOutsideBtn.disabled = false;
      addOutsideBtn.textContent = "+ Do sprawdzenia";
      toast(err.message, "error");
    }
    return;
  }
});

document.addEventListener("change", async (ev) => {
  const t = ev.target;

  if (t.classList.contains("video-select-cb")) {
    if (t.checked) state.selectedVideoIds.add(t.dataset.id);
    else state.selectedVideoIds.delete(t.dataset.id);
    return;
  }

  if (t.id === "inbox-select-all") {
    state.selectedVideoIds.clear();
    if (t.checked) state.videos.forEach((v) => state.selectedVideoIds.add(v.id));
    document.querySelectorAll(".video-select-cb").forEach((cb) => {
      cb.checked = t.checked;
    });
    return;
  }

  if (["filter-status", "filter-verdict", "filter-tier", "filter-format", "filter-folder", "filter-source", "filter-priority", "filter-duration", "filter-rating", "filter-sort", "filter-semantic"].includes(t.id)) {
    await loadInbox();
    return;
  }

  if (["explore-status", "explore-tier", "explore-format", "explore-sort"].includes(t.id)) {
    await loadExplore();
    return;
  }

  if (t.id === "folder-video-status" && state.activeFolderKey) {
    await openFolderDetail(state.activeFolderKey);
    return;
  }

  if (t.dataset.chFolder) {
    const val = t.value;
    await api(`/api/channels/${encodeURIComponent(t.dataset.chFolder)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(val ? { folder: val } : { clear_folder: true }),
    });
    await Promise.all([loadChannels(), loadFolders()]);
    toast("Zaktualizowano folder kanału.", "ok");
    return;
  }

  if (t.id === "digest-date-select" && t.value) {
    await loadDigestDetail(t.value);
    return;
  }

  if (t.id === "modal-attach-topic" && t.value && state.currentModalVideoId) {
    await api(`/api/topics/${t.value}/videos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ video_ids: [state.currentModalVideoId] }),
    });
    toast("Przypisano film do tematu.", "ok");
    t.value = "";
    return;
  }

  if (t.dataset.chTier) {
    await api(`/api/channels/${encodeURIComponent(t.dataset.chTier)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tier: t.value }),
    });
    await Promise.all([loadChannels(), loadHealth()]);
    toast("Zaktualizowano poziom kanału.", "ok");
    return;
  }

  if (t.dataset.chCollab) {
    await api(`/api/channels/${encodeURIComponent(t.dataset.chCollab)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ track_collabs: t.checked }),
    });
    await loadChannels();
    return;
  }

  if (t.dataset.chPriority) {
    await api(`/api/channels/${encodeURIComponent(t.dataset.chPriority)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_priority_channel: t.checked }),
    });
    await Promise.all([loadChannels(), loadInbox()]);
    toast(t.checked ? "Oznaczono kanał jako ⭐ Pilny (VIP)." : "Wyłączono oznaczenie ⭐ Pilny.", "ok");
    return;
  }

  if (t.dataset.chMega) {
    await api(`/api/channels/${encodeURIComponent(t.dataset.chMega)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_mega_channel: t.checked }),
    });
    await Promise.all([loadChannels(), loadFolders(), loadInbox()]);
    toast(t.checked ? "Oznaczono jako kanał-kombajn (per-film foldery i serie)." : "Wyłączono tryb kombajnu.", "ok");
    return;
  }

  if (t.id === "channels-tier-filter" || t.id === "channels-verdict-filter") {
    await loadChannels();
    return;
  }

  if (t.id === "setting-llm-provider" || t.id === "setting-synthesis-provider") {
    toggleProviderFields();
    return;
  }

  if (t.id === "ollama-detected-models" && t.value) {
    document.getElementById("setting-ollama-model").value = t.value;
  }
});

// Search debounce
let searchTimer = null;
["filter-search", "filter-tag"].forEach((id) => {
  document.getElementById(id).addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadInbox(), 260);
  });
});

document.getElementById("explore-search")?.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadExplore(), 260);
});

// Topbar & specific buttons
document.getElementById("btn-open-add-url").addEventListener("click", async () => {
  await loadTopics();
  openModal("modal-add-url");
});

document.getElementById("btn-submit-add-urls").addEventListener("click", async (ev) => {
  const btn = ev.target;
  const raw = document.getElementById("modal-urls-input").value;
  const urls = raw.split(/\r?\n/).map((u) => u.trim()).filter(Boolean);
  if (!urls.length) return toast("Wklej przynajmniej jeden link YouTube.", "error");
  const topicId = document.getElementById("modal-urls-topic").value;
  const initialStatus = document.getElementById("modal-urls-status").value || "new";
  const initialRating = document.getElementById("modal-urls-rating").value || null;
  const initialPriority = document.getElementById("modal-urls-priority").value || null;
  const initialNoteRaw = document.getElementById("modal-urls-note").value.trim();

  btn.disabled = true;
  btn.textContent = "Pobieranie danych...";
  try {
    const res = await api("/api/videos/add-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        urls,
        topic_id: topicId ? Number(topicId) : null,
        auto_enrich: true,
        initial_status: initialStatus,
        initial_rating: initialRating,
        initial_priority_tag: initialPriority,
        initial_note: initialNoteRaw || null,
      }),
    });
    document.getElementById("modal-urls-input").value = "";
    document.getElementById("modal-urls-note").value = "";
    document.getElementById("modal-urls-status").value = "new";
    document.getElementById("modal-urls-rating").value = "";
    document.getElementById("modal-urls-priority").value = "";
    closeModal("modal-add-url");
    await Promise.all([loadInbox(), loadHealth()]);
    toast(`Dodano ${res.added.length} filmów.`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Dodaj i pobierz transkrypcję + komentarze";
  }
});

document.getElementById("btn-shortcuts-help").addEventListener("click", () => {
  openModal("modal-shortcuts");
});

document.getElementById("btn-copy-top5-notebooklm").addEventListener("click", async () => {
  if (!state.videos.length) return toast("Brak filmów w Inboxie.", "error");
  const verdictRank = { watch: 3, summary_enough: 2, skip: 0 };
  const ranked = [...state.videos].sort((a, b) => {
    const va = verdictRank[a.ai_analysis?.verdict] ?? 1;
    const vb = verdictRank[b.ai_analysis?.verdict] ?? 1;
    if (vb !== va) return vb - va;
    const fa = a.ai_analysis?.fit_score ?? 0;
    const fb = b.ai_analysis?.fit_score ?? 0;
    if (fb !== fa) return fb - fa;
    return String(b.published_at || b.created_at || "").localeCompare(String(a.published_at || a.created_at || ""));
  });
  const top5 = ranked.slice(0, 5);
  await copyText(top5.map((v) => v.url).join("\n"), `Skopiowano Top ${top5.length} linków do NotebookLM.`);
});

document.getElementById("btn-sync-rss").addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  btn.textContent = "Synchronizacja RSS...";
  try {
    const res = await api("/api/channels/sync-rss", { method: "POST" });
    await Promise.all([loadInbox(), loadHealth()]);
    toast(`Sprawdzono ${res.channels_checked} kanałów. Nowych filmów: ${res.added_new}.`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Odśwież subskrypcje (RSS)";
  }
});

document.getElementById("btn-batch-analyze").addEventListener("click", runBatchAnalyze);

document.getElementById("btn-copy-notebooklm").addEventListener("click", async () => {
  const selected = state.videos.filter((v) => state.selectedVideoIds.has(v.id));
  const list = selected.length ? selected : state.videos.slice(0, 10);
  if (!list.length) return toast("Brak filmów do skopiowania.", "error");
  await copyText(list.map((v) => v.url).join("\n"), `Skopiowano ${list.length} linków do wklejenia w NotebookLM.`);
});

document.getElementById("btn-refresh-clusters").addEventListener("click", async () => {
  await loadClusters();
  toast("Odświeżono klastry tematyczne.", "ok");
});

// Digest buttons
document.getElementById("btn-generate-digest").addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  btn.textContent = "Generowanie...";
  try {
    const period = document.getElementById("digest-period")?.value || "day";
    const includeWatched = document.getElementById("digest-include-watched")?.checked ?? true;
    const res = await api("/api/digests/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: true, period, include_watched: includeWatched }),
    });
    state.activeDigestDate = res.digest?.digest_date || null;
    await Promise.all([loadDigests(), loadHealth()]);
    toast(period === "week" ? "Wygenerowano Przegląd 7 dni!" : "Wygenerowano Digest Dnia!", "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = window.t("digest_generate_btn", "Generuj / Odśwież teraz");
  }
});

document.getElementById("btn-digest-copy-nlm").addEventListener("click", async () => {
  const current = state.digests.find((d) => d.digest_date === state.activeDigestDate);
  const urls = current?.notebooklm_urls_list || [];
  if (!urls.length) return toast("Brak linków w bieżącym digeście.", "error");
  await copyText(urls.join("\n"), `Skopiowano ${urls.length} linków dnia do NotebookLM.`);
});

// Topics buttons
document.getElementById("btn-create-topic").addEventListener("click", async () => {
  const name = document.getElementById("topic-new-name").value.trim();
  const keywords = document.getElementById("topic-new-keywords").value.trim();
  const description = document.getElementById("topic-new-desc").value.trim();
  if (!name) return toast("Podaj nazwę tematu.", "error");
  try {
    const res = await api("/api/topics", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, keywords, description }),
    });
    document.getElementById("topic-new-name").value = "";
    document.getElementById("topic-new-keywords").value = "";
    document.getElementById("topic-new-desc").value = "";
    let attached = 0;
    if (res.topic?.id) {
      const attachRes = await api(`/api/topics/${res.topic.id}/auto-attach`, { method: "POST" });
      attached = attachRes.attached || 0;
      await openTopicDetail(res.topic.id);
    }
    await loadTopicSuggestions();
    toast(`Utworzono temat (dopięto ${attached} filmów).`, "ok");
  } catch (err) {
    toast(err.message, "error");
  }
});

document.getElementById("btn-topic-add-urls").addEventListener("click", async (ev) => {
  if (!state.activeTopicId) return;
  const raw = document.getElementById("topic-add-urls").value;
  const urls = raw.split(/\r?\n/).map((u) => u.trim()).filter(Boolean);
  if (!urls.length) return toast("Wklej linki YouTube.", "error");
  ev.target.disabled = true;
  ev.target.textContent = "Dodaję...";
  try {
    await api(`/api/topics/${state.activeTopicId}/videos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ urls, auto_enrich: true }),
    });
    document.getElementById("topic-add-urls").value = "";
    await openTopicDetail(state.activeTopicId);
    toast("Dodano filmy do tematu.", "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
    ev.target.textContent = "Dodaj linki i pobierz dane";
  }
});

document.getElementById("btn-topic-discover").addEventListener("click", async (ev) => {
  if (!state.activeTopicId) return;
  const query = document.getElementById("topic-discover-query").value.trim();
  ev.target.disabled = true;
  ev.target.textContent = "Szukam...";
  try {
    const res = await api(`/api/topics/${state.activeTopicId}/discover`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, max_results: 10 }),
    });
    const out = document.getElementById("topic-discover-results");
    out.innerHTML = (res.candidates || []).length
      ? res.candidates
          .map(
            (c) => `
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; padding:6px 0; border-bottom:1px solid var(--border); font-size:0.85rem;">
              <div>
                <a href="${esc(c.url)}" target="_blank" rel="noopener"><strong>${esc(c.title)}</strong></a>
                <div class="muted">${esc(c.channel_title)} ${c.duration_sec ? `• ${fmtDuration(c.duration_sec)}` : ""}</div>
              </div>
              <button class="btn btn-sm" data-add-discovered="${esc(c.url)}">+ Dodaj</button>
            </div>`
          )
          .join("")
      : `<div class="muted">Brak nowych wyników dla tego zapytania.</div>`;
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
    ev.target.textContent = "Szukaj na YT";
  }
});

document.getElementById("btn-topic-compare").addEventListener("click", async (ev) => {
  if (!state.activeTopicId) return;
  ev.target.disabled = true;
  ev.target.textContent = "Porównuję...";
  try {
    const res = await api(`/api/topics/${state.activeTopicId}/compare`, { method: "POST" });
    if (res.mode === "manual") {
      await copyText(res.prompt, "Tryb ręczny: skopiowano prompt porównawczy do schowka!");
    } else {
      await openTopicDetail(state.activeTopicId);
      toast("Wygenerowano porównanie filmów w temacie.", "ok");
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
    ev.target.textContent = "Porównaj filmy w temacie";
  }
});

document.getElementById("btn-topic-copy-links").addEventListener("click", async () => {
  if (!state.activeTopicId) return;
  const data = await api(`/api/topics/${state.activeTopicId}`);
  const urls = (data.topic.videos || []).map((v) => v.url);
  if (!urls.length) return toast("Temat jest pusty.", "error");
  await copyText(urls.join("\n"), `Skopiowano ${urls.length} linków z tematu do NotebookLM.`);
});

document.getElementById("btn-topic-delete").addEventListener("click", async () => {
  if (!state.activeTopicId) return;
  await api(`/api/topics/${state.activeTopicId}`, { method: "DELETE" });
  state.activeTopicId = null;
  document.getElementById("topic-detail-card").classList.add("hidden");
  await loadTopics();
  toast("Usunięto temat.", "ok");
});

// Collab Radar buttons
document.getElementById("btn-enable-collab").addEventListener("click", async () => {
  const cid = document.getElementById("collab-channel-select").value;
  if (!cid) return toast("Najpierw zaimportuj lub dodaj kanał.", "error");
  const query = document.getElementById("collab-custom-query").value.trim() || null;
  await api(`/api/channels/${encodeURIComponent(cid)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ track_collabs: true, collab_query: query }),
  });
  document.getElementById("collab-custom-query").value = "";
  await loadChannels();
  toast("Dodano autora do Radaru Collabów.", "ok");
});

document.getElementById("btn-scan-collabs").addEventListener("click", async (ev) => {
  const timeFilter = document.getElementById("collab-time-filter").value || "month";
  ev.target.disabled = true;
  ev.target.textContent = "Skanowanie YouTube...";
  try {
    const res = await api("/api/collabs/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ time_filter: timeFilter }),
    });
    await Promise.all([loadCollabFindings(), loadInbox(), loadHealth()]);
    toast(`Przeskanowano ${res.channels_scanned} autorów. Nowe występy: ${res.added_new}.`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
    ev.target.textContent = "Skanuj występy gościnne";
  }
});

// Channels buttons
document.getElementById("btn-upload-takeout").addEventListener("click", async (ev) => {
  const fileInput = document.getElementById("takeout-file");
  if (!fileInput.files?.length) return toast("Wybierz plik .zip, .csv, .json lub .html z Google Takeout.", "error");
  const formData = new FormData();
  formData.append("file", fileInput.files[0]);
  ev.target.disabled = true;
  ev.target.textContent = "Importowanie...";
  try {
    const res = await api("/api/channels/import-takeout", { method: "POST", body: formData });
    await Promise.all([loadChannels(), loadHealth(), loadInbox()]);
    const parts = [];
    if (res.imported) parts.push(`${res.imported} kanałów Core`);
    if (res.history_imported) parts.push(`${res.history_imported} filmów z historii`);
    if (res.marked_watched) parts.push(`${res.marked_watched} istniejących oznaczono jako obejrzane`);
    toast(parts.length ? `Zaimportowano: ${parts.join(", ")}.` : "Import zakończony.", "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
    ev.target.textContent = "Importuj Takeout";
  }
});

document.getElementById("btn-import-bulk-channels").addEventListener("click", async (ev) => {
  const raw = document.getElementById("channels-bulk-input").value.trim();
  const tier = document.getElementById("channels-bulk-tier").value;
  if (!raw) return toast("Wklej linki kanałów, @handle lub źródło strony.", "error");
  ev.target.disabled = true;
  ev.target.textContent = "Importowanie...";
  try {
    const res = await api("/api/channels/import-bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: raw, tier }),
    });
    document.getElementById("channels-bulk-input").value = "";
    await Promise.all([loadChannels(), loadHealth()]);
    const errInfo = res.errors?.length ? ` (błędy: ${res.errors.length})` : "";
    toast(`Zaimportowano ${res.imported} z ${res.found} wykrytych kanałów${errInfo}.`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
    ev.target.textContent = "Importuj listę kanałów";
  }
});

document.getElementById("btn-add-channel").addEventListener("click", async (ev) => {
  const url = document.getElementById("channel-add-url").value.trim();
  const tier = document.getElementById("channel-add-tier").value;
  if (!url) return toast("Podaj URL kanału lub @handle.", "error");
  ev.target.disabled = true;
  try {
    await api("/api/channels", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url_or_id: url, tier }),
    });
    document.getElementById("channel-add-url").value = "";
    await Promise.all([loadChannels(), loadHealth()]);
    toast("Dodano kanał.", "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
  }
});

// Settings buttons
document.getElementById("btn-save-settings").addEventListener("click", saveSettings);

document.getElementById("btn-test-llm").addEventListener("click", async () => {
  await saveSettings();
  const outEl = document.getElementById("llm-test-result");
  outEl.textContent = "Testowanie połączenia...";
  const res = await api("/api/settings/test-llm", { method: "POST" });
  outEl.textContent = res.message;
  outEl.style.color = res.ok ? "#86efac" : "#fca5a5";

  const modelsSelect = document.getElementById("ollama-detected-models");
  if (res.provider === "ollama" && res.models?.length) {
    modelsSelect.classList.remove("hidden");
    modelsSelect.innerHTML =
      `<option value="">Wybierz model...</option>` +
      res.models.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
  }
});

document.getElementById("btn-reindex-embeddings").addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "Indeksowanie...";
  try {
    await saveSettings();
    const res = await api("/api/embeddings/reindex", { method: "POST" });
    await loadHealth();
    toast(
      `Zaindeksowano ${res.indexed} nowych/zmienionych filmów (łącznie ${res.total_indexed}/${res.total_videos}) w ${res.duration_sec}s.`,
      "ok"
    );
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
});

document.getElementById("btn-refresh-taste").addEventListener("click", async (ev) => {
  ev.target.disabled = true;
  try {
    const res = await api("/api/settings/refresh-taste-profile", { method: "POST" });
    if (res.mode === "manual") {
      await copyText(res.prompt, "Tryb ręczny: skopiowano prompt aktualizacji profilu gustu!");
    } else if (res.taste_profile) {
      document.getElementById("setting-taste-profile").value = res.taste_profile;
      if (res.discovery_interests) {
        const discEl = document.getElementById("setting-discovery-interests");
        if (discEl) discEl.value = res.discovery_interests;
      }
      await loadHealth();
      toast("Zaktualizowano profil gustu oraz tematy spoza subskrypcji!", "ok");
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
  }
});

async function handleAutoFolders(ev) {
  const btn = ev.target;
  btn.disabled = true;
  try {
    const res = await api("/api/channels/auto-folders", { method: "POST" });
    await Promise.all([loadFolders(), loadChannels(), loadInbox()]);
    toast(`Przypisano foldery do ${res.assigned} kanałów.`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
}

document.getElementById("btn-auto-folders")?.addEventListener("click", handleAutoFolders);
document.getElementById("btn-channels-auto-folders")?.addEventListener("click", handleAutoFolders);
document.getElementById("btn-auto-folders-recalc")?.addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  try {
    const res1 = await api("/api/channels/auto-folders?overwrite=true", { method: "POST" });
    const res2 = await api("/api/channels/backfill-metadata", { method: "POST" });
    await Promise.all([loadFolders(), loadChannels(), loadInbox()]);
    toast(`Przeliczono ${res1.assigned} kanałów do 21 kategorii oraz ${res2.per_video_folders_assigned} filmów w kombajnach.`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
});
document.getElementById("btn-explore-refresh-sug")?.addEventListener("click", renderExploreSuggestedChannels);

document.getElementById("btn-folder-copy-top5")?.addEventListener("click", async () => {
  if (!state.activeFolderTop5.length) return toast("Brak filmów do skopiowania w tym folderze.", "error");
  await copyText(state.activeFolderTop5.join("\n"), `Skopiowano ${state.activeFolderTop5.length} linków Top 5 z folderu do NotebookLM.`);
});

document.getElementById("btn-folder-open-inbox")?.addEventListener("click", async () => {
  if (!state.activeFolderKey) return;
  const filterVal = state.activeFolderKey === "__none__" ? "none" : state.activeFolderKey;
  const sel = document.getElementById("filter-folder");
  if (sel) sel.value = filterVal;
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "inbox"));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-inbox"));
  await loadInbox();
});

document.getElementById("btn-backfill-mega")?.addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "Klasyfikowanie...";
  try {
    const res = await api("/api/channels/backfill-metadata", { method: "POST" });
    await Promise.all([loadChannels(), loadFolders(), loadInbox()]);
    toast(
      `Oznaczono ${res.mega_channels_flagged} kombajnów • sklasyfikowano ${res.videos_updated} filmów (${res.per_video_folders_assigned} w folderach tematycznych).`,
      "ok"
    );
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
});

async function runOutsideDiscover(rotate, btn) {
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "Szukam...";
  const box = document.getElementById("outside-discover-results");
  const metaEl = document.getElementById("outside-discover-meta");
  try {
    const interests = document.getElementById("outside-interests-input").value.trim();
    const topicIdVal = document.getElementById("outside-topic-select")?.value;
    const timeFilter = document.getElementById("outside-time-filter").value;
    const filterSlop = document.getElementById("outside-antislop")?.checked ?? true;
    const res = await api("/api/discover/outside-subs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        interests: interests || null,
        topic_id: topicIdVal ? Number(topicIdVal) : null,
        max_results: 20,
        time_filter: timeFilter,
        sort_mode: "popular_fit",
        filter_slop: filterSlop,
        rotate: Boolean(rotate),
        exclude_seen: true,
      }),
    });
    const list = res.candidates || [];
    state.outsideCandidates = list;
    if (metaEl) {
      metaEl.textContent = `Zapytania: ${(res.queries || []).join(", ")} • Wykluczone kanały: ${res.excluded_channels_count || 0} • Odfiltrowano slop/dramy: ${res.slop_filtered_count || 0} • Pominięto powtórki: ${res.seen_filtered_count || 0}`;
    }
    if (!list.length) {
      box.innerHTML = `<div class="muted">Brak nowych świeżych filmów spoza subskrypcji dla zapytań: ${esc((res.queries || []).join(", "))}. Kliknij „🎲 Losuj świeżą paczkę”, aby spróbować innych nisz.</div>`;
    } else {
      box.innerHTML = list
        .map(
          (c) => `
          <article class="screen-card">
            <div class="screen-thumb">
              <a href="${esc(safeHttpUrl(c.url))}" target="_blank" rel="noopener">
                <img src="${esc(c.thumbnail_url || "")}" alt="" loading="lazy" />
              </a>
              ${c.duration_sec ? `<span class="video-duration">${esc(fmtDuration(c.duration_sec))}</span>` : ""}
            </div>
            <div class="screen-body">
              <div class="video-meta" style="margin-bottom:2px;">
                <strong>${esc(c.channel_title || "Kanał spoza subów")}</strong>
                <span class="badge badge-adhoc">${esc(c.matched_query || "Odkrycie")}</span>
                ${c.view_count ? `<span class="badge">👁️ ${Number(c.view_count).toLocaleString("pl-PL")}</span>` : ""}
              </div>
              <h4 class="screen-title">
                <a href="${esc(safeHttpUrl(c.url))}" target="_blank" rel="noopener" style="color:inherit; text-decoration:none;">${esc(c.title)}</a>
              </h4>
              <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:auto; padding-top:6px;">
                <button class="btn btn-sm btn-primary" data-add-outside="${esc(c.url)}">+ Do sprawdzenia</button>
                <button class="btn btn-sm" data-dismiss-outside="${esc(c.video_id)}" title="Ukryj — nie pokazuj więcej">✕ Nie pokazuj</button>
                <a class="btn btn-sm" href="${esc(safeHttpUrl(c.url))}" target="_blank" rel="noopener">YT ↗</a>
              </div>
            </div>
          </article>`
        )
        .join("");
      toast(`Znaleziono ${list.length} świeżych filmów spoza subskrypcji.`, "ok");
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

document.getElementById("btn-discover-outside")?.addEventListener("click", (ev) => runOutsideDiscover(false, ev.target));
document.getElementById("btn-discover-outside-rotate")?.addEventListener("click", (ev) => runOutsideDiscover(true, ev.target));

async function loadChannelHygiene() {
  const lowEl = document.getElementById("hygiene-low-list");
  const risingEl = document.getElementById("hygiene-rising-list");
  const newEl = document.getElementById("hygiene-new-list");
  if (!lowEl || !risingEl || !newEl) return;
  try {
    const data = await api("/api/channels/hygiene");
    const renderRows = (items, actionsFn, emptyMsg) =>
      items.length
        ? items
            .slice(0, 8)
            .map(
              (c) => `
              <div class="hygiene-item">
                <div style="min-width:0;">
                  <strong>${esc(c.title)}</strong>
                  <div class="muted" style="font-size:0.76rem;">${esc(c.hygiene_reason || "")}</div>
                </div>
                <div style="display:flex; gap:4px; flex-shrink:0;">${actionsFn(c)}</div>
              </div>`
            )
            .join("")
        : `<div class="muted" style="font-size:0.82rem;">${emptyMsg}</div>`;

    lowEl.innerHTML = renderRows(
      data.low_engagement_core || [],
      (c) => `<button class="btn btn-sm" data-set-tier="${esc(c.id)}" data-tier="watchlist">Watchlist</button><button class="btn btn-sm btn-danger" data-set-tier="${esc(c.id)}" data-tier="muted">Wycisz</button>`,
      "Brak kanałów z zerowym zaangażowaniem."
    );
    risingEl.innerHTML = renderRows(
      data.rising_outside || [],
      (c) => `<button class="btn btn-sm" data-set-vip="${esc(c.id)}" title="Core + ⭐ Pilny">⭐ VIP</button><button class="btn btn-sm btn-primary" data-set-tier="${esc(c.id)}" data-tier="core">+ Core</button><button class="btn btn-sm" data-set-tier="${esc(c.id)}" data-tier="watchlist">+ Watchlist</button>`,
      "Brak obiecujących kanałów spoza subów."
    );
    newEl.innerHTML = renderRows(
      data.new_to_check || [],
      (c) => `<button class="btn btn-sm" data-set-tier="${esc(c.id)}" data-tier="watchlist">Watchlist</button>`,
      "Wszystkie nowe kanały zostały już sprawdzone."
    );
  } catch {
    // ignore
  }
}

document.getElementById("btn-refresh-hygiene")?.addEventListener("click", loadChannelHygiene);

document.getElementById("btn-toggle-more-filters")?.addEventListener("click", () => {
  document.getElementById("inbox-more-filters")?.classList.toggle("hidden");
});

document.getElementById("btn-auto-sync-topics")?.addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  try {
    const res = await api("/api/topics/auto-sync", { method: "POST" });
    await Promise.all([loadTopics(), loadTopicSuggestions()]);
    if (state.activeTopicId) await openTopicDetail(state.activeTopicId);
    toast(`Zsynchronizowano Smart Kolekcje: dopięto ${res.attached || 0} pasujących filmów.`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btn-topic-auto-attach")?.addEventListener("click", async () => {
  if (!state.activeTopicId) return;
  const res = await api(`/api/topics/${state.activeTopicId}/auto-attach`, { method: "POST" });
  await openTopicDetail(state.activeTopicId);
  toast(`Dopięto ${res.attached || 0} pasujących filmów do tej kolekcji.`, "ok");
});

document.getElementById("btn-create-custom-folder")?.addEventListener("click", async () => {
  const inp = document.getElementById("folder-custom-name");
  const name = inp?.value.trim();
  if (!name) return toast("Wpisz nazwę własnego folderu.", "error");
  if (!state.availableFolders.includes(name)) state.availableFolders.push(name);
  inp.value = "";
  await loadChannels();
  toast(`Dodano folder „${name}” — przypisz do niego dowolny kanał w zakładce Kanały i Reputacja.`, "ok");
});

document.getElementById("btn-toggle-lang")?.addEventListener("click", async () => {
  const next = window.getUiLang() === "pl" ? "en" : "pl";
  window.applyUiLanguage(next);
  state.settings.ui_language = next;
  await api("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ui_language: next }),
  });
  await refreshActiveView();
});

document.getElementById("btn-toggle-theme")?.addEventListener("click", async () => {
  const cur = document.documentElement.getAttribute("data-theme") || "yt-dark";
  const next = cur === "yt-dark" ? "yt-light" : "yt-dark";
  window.applyUiTheme(next);
  state.settings.ui_theme = next;
  await api("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ui_theme: next }),
  });
});

document.getElementById("btn-discover-channels")?.addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "Szukam kanałów...";
  const grid = document.getElementById("suggested-new-channels-grid");
  const metaEl = document.getElementById("discover-channels-meta");
  try {
    const interests = document.getElementById("discover-channels-interests")?.value.trim() || "";
    const res = await api("/api/channels/discover-suggested", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ interests: interests || null, max_channels: 12, time_filter: "month", filter_slop: true }),
    });
    const list = res.channels || [];
    if (metaEl) {
      metaEl.textContent = `Tematy wyszukiwania: ${(res.queries || []).join(", ")} • Znaleziono kanałów: ${list.length} • Odfiltrowano slop/dramy: ${res.slop_filtered_count || 0}`;
    }
    if (!list.length) {
      grid.innerHTML = `<div class="muted">Brak nowych kandydatów spoza subskrypcji dla zapytań: ${esc((res.queries || []).join(", "))}.</div>`;
    } else {
      grid.innerHTML = list
        .map((ch) => {
          const bv = ch.best_video || {};
          return `
          <article class="screen-card">
            <div class="screen-thumb">
              <a href="${esc(safeHttpUrl(bv.url || ch.channel_url))}" target="_blank" rel="noopener">
                <img src="${esc(bv.thumbnail_url || "")}" alt="" loading="lazy" />
              </a>
              ${bv.duration_sec ? `<span class="video-duration">${esc(fmtDuration(bv.duration_sec))}</span>` : ""}
            </div>
            <div class="screen-body">
              <div class="video-meta" style="margin-bottom:2px;">
                <a href="${esc(safeHttpUrl(ch.channel_url))}" target="_blank" rel="noopener"><strong>${esc(ch.channel_title)}</strong></a>
                <span class="badge">${ch.hits_count} trafień</span>
                ${bv.view_count ? `<span class="badge">👁️ ${Number(bv.view_count).toLocaleString("pl-PL")}</span>` : ""}
              </div>
              <div style="display:flex; flex-wrap:wrap; gap:4px; margin-bottom:4px;">
                ${(ch.matched_queries || []).map((q) => `<span class="badge badge-topic">${esc(q)}</span>`).join("")}
              </div>
              <h4 class="screen-title">
                <a href="${esc(safeHttpUrl(bv.url || ch.channel_url))}" target="_blank" rel="noopener" style="color:inherit; text-decoration:none;">${esc(bv.title || ch.channel_title)}</a>
              </h4>
              <div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:auto; padding-top:6px;">
                <button class="btn btn-sm btn-primary" data-add-suggested-channel="${esc(ch.subscribe_target)}" data-tier="watchlist">+ Watchlist</button>
                <button class="btn btn-sm" data-add-suggested-channel="${esc(ch.subscribe_target)}" data-tier="core">+ Core</button>
                <a class="btn btn-sm" href="${esc(safeHttpUrl(ch.channel_url))}" target="_blank" rel="noopener">Kanał ↗</a>
              </div>
            </div>
          </article>`;
        })
        .join("");
      toast(`Znaleziono ${list.length} rekomendowanych nowych kanałów.`, "ok");
    }
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
});

document.getElementById("btn-morning-routine")?.addEventListener("click", async (ev) => {
  const btn = ev.target;
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "⏳ ...";
  try {
    const res = await api("/api/automations/morning-routine", { method: "POST" });
    state.activeDigestDate = res.digest?.digest_date || null;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === "digest"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-digest"));
    await Promise.all([loadDigests(), loadInbox(), loadTopics(), loadHealth()]);
    toast(
      `Poranna Pigułka gotowa: +${res.rss?.added_new || 0} RSS, +${res.smart_topics_attached || 0} do kolekcji!`,
      "ok"
    );
  } catch (err) {
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
});

async function saveChannelRules(applyNow) {
  const cid = state.rulesModalChannelId;
  if (!cid) return;
  const minRaw = document.getElementById("rules-min-min").value.trim();
  const maxRaw = document.getElementById("rules-max-min").value.trim();
  const payload = {
    filter_include_keywords: document.getElementById("rules-include-kw").value.trim() || null,
    filter_exclude_keywords: document.getElementById("rules-exclude-kw").value.trim() || null,
    filter_min_duration_min: minRaw ? Number(minRaw) : null,
    filter_max_duration_min: maxRaw ? Number(maxRaw) : null,
    filter_exclude_live: document.getElementById("rules-exclude-live")?.checked ?? false,
  };
  await api(`/api/channels/${encodeURIComponent(cid)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (applyNow) {
    const res = await api(`/api/channels/${encodeURIComponent(cid)}/apply-rules?restore_matching=true`, { method: "POST" });
    toast(`Zastosowano reguły: pominięto ${res.skipped_count}, przywrócono ${res.restored_count}.`, "ok");
  } else {
    toast("Zapisano reguły filtrowania kanału.", "ok");
  }
  closeModal("modal-channel-rules");
  await Promise.all([loadChannels(), loadInbox(), loadHealth()]);
}

document.getElementById("btn-save-channel-rules")?.addEventListener("click", () => saveChannelRules(false).catch((e) => toast(e.message, "error")));
document.getElementById("btn-save-and-apply-rules")?.addEventListener("click", () => saveChannelRules(true).catch((e) => toast(e.message, "error")));
document.getElementById("btn-clear-channel-rules")?.addEventListener("click", async () => {
  const cid = state.rulesModalChannelId;
  if (!cid) return;
  await api(`/api/channels/${encodeURIComponent(cid)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ clear_rules: true }),
  });
  closeModal("modal-channel-rules");
  await loadChannels();
  toast("Wyczyszczono reguły kanału.", "ok");
});

document.getElementById("btn-prune-old").addEventListener("click", async (ev) => {
  ev.target.disabled = true;
  try {
    const res = await api("/api/videos/prune-old", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ days: 30 }),
    });
    await Promise.all([loadInbox(), loadHealth()]);
    toast(`Usunięto ${res.deleted} starych nieocenionych filmów (> ${res.days} dni).`, "ok");
  } catch (err) {
    toast(err.message, "error");
  } finally {
    ev.target.disabled = false;
  }
});

// ---------------------------------------------------------------------------
// Keyboard Navigation & Shortcuts (Inbox)
// ---------------------------------------------------------------------------

function setFocusedIndex(newIdx) {
  const cards = document.querySelectorAll("#inbox-list .video-card");
  if (!cards.length) {
    state.focusedIndex = -1;
    return;
  }
  const clamped = Math.max(0, Math.min(cards.length - 1, newIdx));
  state.focusedIndex = clamped;
  cards.forEach((c, idx) => c.classList.toggle("is-focused", idx === clamped));
  cards[clamped].scrollIntoView({ block: "nearest", behavior: "smooth" });
}

document.addEventListener("keydown", async (ev) => {
  if (ev.key === "Escape") {
    document.querySelectorAll(".modal-backdrop.open").forEach((m) => m.classList.remove("open"));
    return;
  }

  const tag = (ev.target?.tagName || "").toUpperCase();
  if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || ev.target?.isContentEditable) return;
  if (document.querySelector(".modal-backdrop.open")) {
    if (ev.key === "?") {
      closeModal("modal-shortcuts");
    }
    return;
  }

  if (ev.key === "?") {
    ev.preventDefault();
    openModal("modal-shortcuts");
    return;
  }

  const inboxActive = document.getElementById("tab-inbox").classList.contains("active");
  if (!inboxActive || !state.videos.length) return;

  const key = ev.key.toLowerCase();
  if (key === "j" || ev.key === "ArrowDown") {
    ev.preventDefault();
    setFocusedIndex(state.focusedIndex < 0 ? 0 : state.focusedIndex + 1);
    return;
  }
  if (key === "k" || ev.key === "ArrowUp") {
    ev.preventDefault();
    setFocusedIndex(state.focusedIndex <= 0 ? 0 : state.focusedIndex - 1);
    return;
  }

  const activeIdx = state.focusedIndex >= 0 && state.focusedIndex < state.videos.length ? state.focusedIndex : 0;
  const activeVideo = state.videos[activeIdx];
  if (!activeVideo) return;
  if (state.focusedIndex < 0) setFocusedIndex(0);

  if (ev.key === "Enter") {
    ev.preventDefault();
    await openVideoModal(activeVideo.id);
    return;
  }
  if (key === "o") {
    ev.preventDefault();
    window.open(activeVideo.url, "_blank", "noopener");
    return;
  }
  if (key === "w" || key === "s" || key === "x") {
    ev.preventDefault();
    const statusMap = { w: "watched", s: "summary_read", x: "skipped" };
    const nextStatus = statusMap[key];
    await api(`/api/videos/${encodeURIComponent(activeVideo.id)}/feedback`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: nextStatus }),
    });
    await Promise.all([loadInbox(), loadHealth()]);
    toast(`Status: ${STATUS_LABELS[nextStatus]}`, "ok");
    return;
  }
  if (["1", "2", "3", "4", "5"].includes(key)) {
    ev.preventDefault();
    const isClearing = String(activeVideo.user_rating || "") === key;
    await api(`/api/videos/${encodeURIComponent(activeVideo.id)}/feedback`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(isClearing ? { clear_rating: true } : { user_rating: key }),
    });
    await loadInbox();
    toast(isClearing ? "Wyczyszczono ocenę." : `Ocena: ★ ${key}/5`, "ok");
    return;
  }
  if (key === "a") {
    ev.preventDefault();
    toast(`Analizowanie: ${activeVideo.title.slice(0, 40)}...`, "ok");
    try {
      const res = await analyzeSingleVideo(activeVideo.id);
      await loadInbox();
      if (res?.mode === "upcoming" || res?.mode === "live_now") {
        toast(res.message, "ok");
      } else {
        toast("Analiza AI zakończona.", "ok");
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }
});

// Initial boot
(async function boot() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
  try {
    const [healthData] = await Promise.all([loadHealth(), loadSettings(), loadTopics(), loadTopicSuggestions(), loadFolders(), loadInbox()]);
    const syncState = healthData?.sync_state || {};
    const autoSyncEnabled = (state.settings.auto_sync_on_startup ?? "1") === "1";
    const coreCount = healthData?.stats?.channels_core || 0;
    const lastFinishedMs = syncState.last_finished_at ? Date.parse(syncState.last_finished_at) : 0;
    const staleSync = !lastFinishedMs || Date.now() - lastFinishedMs > 30 * 60 * 1000;

    if (autoSyncEnabled && coreCount > 0 && !syncState.running && staleSync) {
      const syncPill = document.getElementById("sync-pill");
      syncPill.classList.remove("hidden");
      syncPill.textContent = "RSS: odświeżanie w tle...";
      api("/api/channels/sync-rss", { method: "POST" })
        .then(async (res) => {
          syncPill.classList.add("hidden");
          await Promise.all([loadInbox(), loadHealth()]);
          toast(`Auto-RSS: sprawdzono ${res.channels_checked} kanałów, nowych filmów: ${res.added_new}.`, "ok");
        })
        .catch(() => {
          syncPill.classList.add("hidden");
        });
    }
  } catch (err) {
    toast(`Błąd inicjalizacji: ${err.message}`, "error");
  }
})();
