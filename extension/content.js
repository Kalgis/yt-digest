(() => {
  "use strict";

  const PRIORITIES = [
    { key: "key", label: "⭐ Kluczowe" },
    { key: "for_fun", label: "🎮 For fun" },
    { key: "when_time", label: "⏱️ Jak czas" },
    { key: "later", label: "📌 Na później" }
  ];

  let currentVideoId = null;
  const autoMarkedVideos = new Set();
  const nativeSyncedVideos = new Set();
  let currentState = { status: null, user_rating: null, priority_tag: null };
  let lastUrl = location.href;
  let scrollAbortRequested = false;
  let pendingWatchLaterVid = null;
  let watchLaterInFlight = false;

  function captureWatchLaterIntent() {
    try {
      const u = new URL(location.href);
      const vid = extractVideoId(u.href);
      const hasQuery = u.searchParams.get("ytd_wl") === "1";
      const hasHash = /(?:^|[#&])ytd_wl=1(?:&|$)/.test(u.hash || "");
      if (vid && (hasQuery || hasHash)) {
        pendingWatchLaterVid = vid;
        if (hasQuery) u.searchParams.delete("ytd_wl");
        if (hasHash) {
          const cleanHash = (u.hash || "")
            .replace(/^#/, "")
            .split("&")
            .filter((part) => part && part !== "ytd_wl=1")
            .join("&");
          u.hash = cleanHash ? `#${cleanHash}` : "";
        }
        history.replaceState(null, "", u.toString());
      }
    } catch {
      // ignore URL parsing errors
    }
  }

  function extractVideoId(urlStr) {
    try {
      const u = new URL(urlStr, location.origin);
      if (u.pathname === "/watch") {
        const v = u.searchParams.get("v");
        return v && /^[A-Za-z0-9_-]{11}$/.test(v) ? v : null;
      }
    } catch {
      return null;
    }
    return null;
  }

  function extractChannelMeta() {
    const link = document.querySelector(
      "ytd-video-owner-renderer a[href*='/channel/'], ytd-video-owner-renderer #channel-name a"
    );
    const channelTitle = (link?.textContent || "").trim() || null;
    let channelId = null;
    const href = link?.getAttribute("href") || "";
    const m = href.match(/\/channel\/(UC[A-Za-z0-9_-]{22})/);
    if (m) channelId = m[1];
    return { channel_id: channelId, channel_title: channelTitle };
  }

  function extractVideoTitle() {
    const el = document.querySelector("h1.ytd-watch-metadata yt-formatted-string, #title h1");
    return (el?.textContent || document.title.replace(/ - YouTube$/, "")).trim();
  }

  function apiFetch(path, { method = "GET", body } = {}) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage({ type: "YT_DIGEST_API", path, method, body }, (resp) => {
        if (chrome.runtime.lastError) {
          reject(new Error(chrome.runtime.lastError.message));
          return;
        }
        if (!resp || !resp.ok) {
          reject(new Error(resp?.error || `HTTP ${resp?.status || 0}`));
          return;
        }
        resolve(resp.data);
      });
    });
  }

  function ensureStyles() {
    if (document.getElementById("yt-digest-ext-style")) return;
    const style = document.createElement("style");
    style.id = "yt-digest-ext-style";
    style.textContent = `
      #yt-digest-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        margin: 10px 0;
        padding: 8px 12px;
        border-radius: 10px;
        background: #181818;
        border: 1px solid #303030;
        color: #f1f1f1;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        font-size: 12px;
      }
      #yt-digest-bar .ytd-ext-btn {
        cursor: pointer;
        border: 1px solid #3c3c3c;
        background: #272727;
        color: #f1f1f1;
        border-radius: 6px;
        padding: 4px 8px;
        font-size: 12px;
        font-weight: 600;
      }
      #yt-digest-bar .ytd-ext-btn:hover {
        background: #3a3a3a;
      }
      #yt-digest-bar .ytd-ext-btn.active {
        background: #ff0033;
        border-color: #ff0033;
        color: #fff;
      }
      #yt-digest-bar .ytd-ext-status {
        margin-left: auto;
        color: #aaaaaa;
        font-size: 11px;
      }
      #yt-digest-list-panel {
        position: fixed;
        right: 22px;
        bottom: 22px;
        z-index: 9999;
        width: 320px;
        padding: 12px 14px;
        border-radius: 12px;
        border: 1px solid #383838;
        background: #181818;
        color: #f1f1f1;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        font-size: 12px;
        box-shadow: 0 10px 30px rgba(0, 0, 0, 0.55);
        display: flex;
        flex-direction: column;
        gap: 8px;
      }
      #yt-digest-list-panel .ytd-list-row {
        display: flex;
        gap: 6px;
        flex-wrap: wrap;
        align-items: center;
      }
      #yt-digest-list-panel .ytd-list-btn {
        flex: 1;
        cursor: pointer;
        border: 1px solid #3c3c3c;
        background: #272727;
        color: #f1f1f1;
        border-radius: 8px;
        padding: 6px 10px;
        font-size: 12px;
        font-weight: 600;
      }
      #yt-digest-list-panel .ytd-list-btn.primary {
        background: #ff0033;
        border-color: #ff0033;
        color: #fff;
      }
      #yt-digest-list-panel .ytd-list-btn:disabled {
        opacity: 0.6;
        cursor: not-allowed;
      }
    `;
    document.head.appendChild(style);
  }

  function renderWatchBar(statusMessage = "") {
    if (!currentVideoId) return;
    ensureStyles();
    const mountTarget =
      document.querySelector("#above-the-fold #top-row") ||
      document.querySelector("#above-the-fold") ||
      document.querySelector("#below");
    if (!mountTarget) return;

    let bar = document.getElementById("yt-digest-bar");
    if (!bar) {
      bar = document.createElement("div");
      bar.id = "yt-digest-bar";
      mountTarget.insertAdjacentElement("afterend", bar);
    }

    const rateBtns = ["1", "2", "3", "4", "5"]
      .map(
        (r) =>
          `<button class="ytd-ext-btn ${String(currentState.user_rating || "") === r ? "active" : ""}" data-ext-rate="${r}">${r}★</button>`
      )
      .join("");

    const prioBtns = PRIORITIES.map(
      (p) =>
        `<button class="ytd-ext-btn ${currentState.priority_tag === p.key ? "active" : ""}" data-ext-prio="${p.key}">${p.label}</button>`
    ).join("");

    const isWatched = currentState.status === "watched";
    const isToWatch = currentState.status === "to_watch";
    const statusText =
      statusMessage ||
      (isWatched
        ? `YT Digest: Obejrzane${currentState.user_rating ? ` • ${currentState.user_rating}/5` : ""}`
        : isToWatch
          ? "YT Digest: Do obejrzenia"
          : "YT Digest: gotowy (auto-watched od 50%)");

    bar.innerHTML = `
      <strong>YT Digest:</strong>
      <button class="ytd-ext-btn ${isWatched ? "active" : ""}" data-ext-watched="1">✓ Obejrzane</button>
      <button class="ytd-ext-btn ${isToWatch ? "active" : ""}" data-ext-towatch="1">🕒 Do obejrzenia</button>
      <span>| Ocena:</span>
      ${rateBtns}
      <span>|</span>
      ${prioBtns}
      <span class="ytd-ext-status" id="ytd-ext-status-msg"></span>
    `;
    const statusEl = bar.querySelector("#ytd-ext-status-msg");
    if (statusEl) statusEl.textContent = statusText;
  }

  async function sendWatchEvent(patch) {
    if (!currentVideoId) return;
    const videoEl = document.querySelector("video");
    const durationSec = videoEl && Number.isFinite(videoEl.duration) ? Math.round(videoEl.duration) : null;
    const ch = extractChannelMeta();
    const payload = {
      video_id: currentVideoId,
      url: `https://www.youtube.com/watch?v=${currentVideoId}`,
      title: extractVideoTitle(),
      channel_id: ch.channel_id,
      channel_title: ch.channel_title,
      duration_sec: durationSec,
      status: patch.status || currentState.status || "watched",
      ...patch
    };
    try {
      const res = await apiFetch("/api/ext/watch-event", {
        method: "POST",
        body: payload
      });
      if (res.video) {
        currentState = {
          status: res.video.status,
          user_rating: res.video.user_rating,
          priority_tag: res.video.priority_tag
        };
      }
      renderWatchBar("Zapisano w YT Digest ✓");
    } catch {
      renderWatchBar("Brak połączenia z YT Digest (127.0.0.1:8000)");
    }
  }

  function getNativeYtThumbState() {
    if (document.querySelector('like-button-view-model button[aria-pressed="true"], #segmented-like-button button[aria-pressed="true"]')) {
      return "4";
    }
    if (document.querySelector('dislike-button-view-model button[aria-pressed="true"], #segmented-dislike-button button[aria-pressed="true"]')) {
      return "1";
    }
    return null;
  }

  async function loadVideoState(vid) {
    try {
      const res = await apiFetch(`/api/ext/video-state/${encodeURIComponent(vid)}`);
      if (res.exists) {
        currentState = {
          status: res.status,
          user_rating: res.user_rating,
          priority_tag: res.priority_tag
        };
      } else {
        currentState = { status: null, user_rating: null, priority_tag: null };
      }
      renderWatchBar();
      if (!currentState.user_rating && !nativeSyncedVideos.has(vid)) {
        const nativeThumb = getNativeYtThumbState();
        if (nativeThumb) {
          nativeSyncedVideos.add(vid);
          sendWatchEvent({
            status: currentState.status || "watched",
            user_rating: nativeThumb
          });
        }
      }
    } catch {
      renderWatchBar("YT Digest offline");
    }
  }

  function delay(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  function isElementVisible(el) {
    if (!el) return false;
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden") return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function findVisibleSaveButton() {
    const scope =
      document.querySelector("ytd-watch-metadata #actions") ||
      document.querySelector("#above-the-fold #actions") ||
      document.querySelector("#menu-container");
    if (!scope) return null;
    const candidates = Array.from(scope.querySelectorAll('button, [role="button"]')).filter(isElementVisible);
    return (
      candidates.find((btn) => {
        const label = [btn.getAttribute("aria-label"), btn.getAttribute("title"), btn.textContent]
          .filter(Boolean)
          .join(" ")
          .replace(/\s+/g, " ")
          .trim();
        if (!label) return false;
        if (/(pobierz|download|udostępnij|share|klip|clip|dzięki|thanks|więcej|more actions)/i.test(label)) {
          return false;
        }
        return /\b(zapisz|save)\b/i.test(label);
      }) || null
    );
  }

  function findVisibleMoreActionsButton() {
    const selectors = [
      'ytd-watch-metadata #actions ytd-menu-renderer button[aria-label*="Więcej" i]',
      'ytd-watch-metadata #actions ytd-menu-renderer button[aria-label*="More actions" i]',
      'ytd-watch-metadata #actions ytd-menu-renderer > yt-button-shape button',
      'ytd-watch-metadata #actions ytd-menu-renderer yt-icon-button button',
      'ytd-watch-metadata #actions button[aria-label*="Więcej" i]',
      'ytd-watch-metadata #actions button[aria-label*="More actions" i]',
      '#above-the-fold #actions ytd-menu-renderer button[aria-label*="Więcej" i]',
      '#above-the-fold #actions ytd-menu-renderer button[aria-label*="More actions" i]',
      '#above-the-fold #actions ytd-menu-renderer > yt-button-shape button'
    ];
    for (const sel of selectors) {
      const matches = Array.from(document.querySelectorAll(sel)).filter(isElementVisible);
      if (matches.length) return matches[0];
    }
    return null;
  }

  function closeYtPopup() {
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", keyCode: 27, bubbles: true }));
    const closeBtn = Array.from(
      document.querySelectorAll(
        'ytd-popup-container button[aria-label*="Zamknij" i], ytd-popup-container button[aria-label*="Close" i], tp-yt-paper-dialog button[aria-label*="Close" i]'
      )
    ).find(isElementVisible);
    if (closeBtn) closeBtn.click();
    const backdrop = document.querySelector("tp-yt-iron-overlay-backdrop");
    if (backdrop && isElementVisible(backdrop)) backdrop.click();
  }

  async function addToNativeWatchLater() {
    if (!currentVideoId || watchLaterInFlight) return false;
    watchLaterInFlight = true;
    try {
      for (let attempt = 0; attempt < 16; attempt++) {
        let saveBtn = findVisibleSaveButton();
        if (!saveBtn) {
          const moreBtn = findVisibleMoreActionsButton();
          if (moreBtn) {
            moreBtn.click();
            await delay(450);
            const popupScope = document.querySelector("ytd-popup-container") || document;
            const menuItems = Array.from(
              popupScope.querySelectorAll(
                'ytd-menu-service-item-renderer, yt-list-item-view-model, tp-yt-paper-item, [role="menuitem"]'
              )
            ).filter(isElementVisible);
            saveBtn =
              menuItems.find((el) => {
                const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
                return /\b(zapisz|save)\b/i.test(txt) && !/(pobierz|download)/i.test(txt);
              }) || null;
          }
        }

        if (saveBtn) {
          saveBtn.click();
          for (let wait = 0; wait < 12; wait++) {
            await delay(300);
            const dialogScope =
              document.querySelector(
                "ytd-add-to-playlist-renderer, tp-yt-paper-dialog, yt-sheet-view-model, ytd-popup-container"
              ) || document;
            const rows = Array.from(
              dialogScope.querySelectorAll(
                'ytd-playlist-add-to-option-renderer, toggleable-list-item-view-model, yt-list-item-view-model, tp-yt-paper-checkbox, [role="checkbox"], [role="option"], [role="menuitemcheckbox"]'
              )
            ).filter(isElementVisible);
            const wlRow = rows.find((el) => /do obejrzenia|watch later/i.test(el.textContent || ""));
            if (wlRow) {
              const ctrl =
                (wlRow.matches('[role="checkbox"], tp-yt-paper-checkbox, input[type="checkbox"]')
                  ? wlRow
                  : wlRow.querySelector(
                      '[role="checkbox"], tp-yt-paper-checkbox, input[type="checkbox"], button'
                    )) || wlRow;
              const ctrlLabel = (ctrl.getAttribute?.("aria-label") || wlRow.getAttribute?.("aria-label") || "").trim();
              const alreadyChecked =
                ctrl.getAttribute?.("aria-checked") === "true" ||
                ctrl.getAttribute?.("aria-pressed") === "true" ||
                ctrl.getAttribute?.("aria-selected") === "true" ||
                ctrl.hasAttribute?.("checked") ||
                Boolean(ctrl.checked) ||
                wlRow.getAttribute?.("aria-checked") === "true" ||
                wlRow.getAttribute?.("aria-selected") === "true" ||
                wlRow.hasAttribute?.("checked") ||
                /(usuń z|remove from|zapisano w|saved to)/i.test(ctrlLabel);

              if (!alreadyChecked) {
                ctrl.click();
                await delay(450);
                renderWatchBar("Dodano do Watch Later na YT ✓");
              } else {
                renderWatchBar("Już na Watch Later na YT ✓");
              }
              closeYtPopup();
              return true;
            }
          }
        }
        await delay(500);
      }
      renderWatchBar("Kliknij natywne Zapisz → Do obejrzenia poniżej");
      return false;
    } finally {
      watchLaterInFlight = false;
    }
  }

  async function triggerAutoWatchLater() {
    captureWatchLaterIntent();
    if (!currentVideoId || pendingWatchLaterVid !== currentVideoId) return;
    pendingWatchLaterVid = null;
    await addToNativeWatchLater();
  }

  function parseCardDurationSec(card) {
    const durText = (
      card.querySelector(
        "ytd-thumbnail-overlay-time-status-renderer #text, badge-shape .badge-shape-wiz__text, .yt-badge-shape__text"
      )?.textContent || ""
    ).trim();
    const m = durText.match(/^(?:(\d+):)?(\d{1,2}):(\d{2})$/);
    if (!m) return null;
    return Number(m[1] || 0) * 3600 + Number(m[2]) * 60 + Number(m[3]);
  }

  function isShortCard(card, href, title) {
    if ((href || "").includes("/shorts/")) return true;
    if (/#shorts?\b/i.test(title || "")) return true;
    if (card.querySelector('ytd-thumbnail-overlay-time-status-renderer[overlay-style="SHORTS"]')) {
      return true;
    }
    const totalSec = parseCardDurationSec(card);
    if (totalSec && totalSec > 0 && totalSec <= 90) return true;
    return false;
  }

  function findCardTitleAnchor(card) {
    const exact =
      card.querySelector("a#video-title") ||
      card.querySelector("a.yt-lockup-metadata-view-model__title") ||
      card.querySelector("h3 a[href*='/watch']");
    if (exact) return exact;
    return (
      Array.from(card.querySelectorAll("a[href*='/watch']")).find(
        (el) =>
          el.id !== "thumbnail" &&
          !el.closest("ytd-thumbnail, yt-thumbnail-view-model, .yt-lockup-view-model__content-image")
      ) || null
    );
  }

  function isCorruptedScrapedTitle(title) {
    const t = String(title || "").replace(/\s+/g, " ").trim();
    if (!t) return true;
    const low = t.toLowerCase();
    if (low.includes("now playing")) return true;
    if (/^watched\s*\d/i.test(t)) return true;
    if (/^(?:\d{1,2}:)?\d{1,2}:\d{2}$/.test(t)) return true;
    return false;
  }

  function extractCleanCardTitle(card, anchor) {
    const candidates = [
      anchor?.getAttribute("title"),
      anchor?.querySelector("yt-formatted-string, span")?.textContent,
      anchor?.textContent,
      card.querySelector("h3 .yt-core-attributed-string, h3")?.textContent
    ];
    for (const raw of candidates) {
      const clean = String(raw || "").replace(/\s+/g, " ").trim();
      if (clean && !isCorruptedScrapedTitle(clean)) {
        return clean;
      }
    }
    return null;
  }

  function getListConfig() {
    if (location.pathname.startsWith("/feed/history")) {
      return {
        mode: "history",
        label: "Historia YT",
        target_status: "watched",
        default_rating: null,
        only_if_unrated: true
      };
    }
    if (location.pathname === "/playlist") {
      const listId = new URLSearchParams(location.search).get("list");
      if (listId === "LL") {
        return {
          mode: "liked",
          label: "Polubione (👍 → 4★)",
          target_status: "watched",
          default_rating: "4",
          only_if_unrated: true
        };
      }
      if (listId === "WL") {
        return {
          mode: "wl",
          label: "Watch Later (Do obejrzenia)",
          target_status: "to_watch",
          default_rating: null,
          only_if_unrated: true
        };
      }
    }
    return null;
  }

  function extractListCardChannel(card, titleAnchor) {
    const chAnchors = Array.from(
      card.querySelectorAll("ytd-channel-name a, yt-content-metadata-view-model a, a[href*='/channel/'], a[href^='/@']")
    ).filter((el) => el !== titleAnchor && !(el.getAttribute("href") || "").includes("/watch?"));
    const chLink = chAnchors[0] || null;
    const chHref = chLink?.getAttribute("href") || "";
    const cm = chHref.match(/\/channel\/(UC[A-Za-z0-9_-]{22})/);
    let chTitle = (chLink?.textContent || "").replace(/\s+/g, " ").trim() || null;

    if (!chTitle) {
      const metaEls = card.querySelectorAll(
        "ytd-channel-name #text, yt-content-metadata-view-model .yt-core-attributed-string, .yt-content-metadata-view-model-wiz__metadata-text, #channel-name #text"
      );
      for (const el of metaEls) {
        const txt = (el.textContent || "").replace(/\s+/g, " ").trim();
        if (!txt || txt === "•" || txt === "·") continue;
        if (/(?:wyświetleń|views|temu|ago|\d+\s*(?:sek|min|godz|dni|mies|lat|tys|mln))/i.test(txt)) continue;
        chTitle = txt;
        break;
      }
    }
    return { channel_id: cm ? cm[1] : null, channel_title: chTitle };
  }

  function collectListItems(cfg, includeUnbarHistory) {
    const cards = Array.from(
      document.querySelectorAll("ytd-video-renderer, ytd-playlist-video-renderer, yt-lockup-view-model")
    );
    const items = [];
    const seen = new Set();
    let skippedShort = 0;
    let skippedPartial = 0;

    for (const card of cards) {
      const a = findCardTitleAnchor(card);
      const href = a?.getAttribute("href") || "";
      if (!href) continue;
      const titleText = extractCleanCardTitle(card, a);
      const durSec = parseCardDurationSec(card);
      if (isShortCard(card, href, titleText || "")) {
        skippedShort++;
        continue;
      }

      if (cfg.mode === "history") {
        const progressEl = card.querySelector(
          "ytd-thumbnail-overlay-resume-playback-renderer #progress, yt-thumbnail-overlay-progress-bar-view-model .ytThumbnailOverlayProgressBarHostWatchedProgressBarSegment, #progress, [class*='WatchedProgressBar'][style*='width']"
        );
        const rawWidth = progressEl?.style?.width || "";
        const pct = rawWidth ? parseFloat(rawWidth) : NaN;
        if (progressEl && !Number.isNaN(pct)) {
          if (pct > 0 && pct < 50) {
            skippedPartial++;
            continue;
          }
          if (pct === 0 && !includeUnbarHistory) {
            skippedPartial++;
            continue;
          }
        } else if (!includeUnbarHistory) {
          skippedPartial++;
          continue;
        }
      }

      let vid = null;
      try {
        vid = extractVideoId(new URL(href, location.origin).href);
      } catch {
        vid = null;
      }
      if (!vid || seen.has(vid)) continue;
      seen.add(vid);

      const chMeta = extractListCardChannel(card, a);
      items.push({
        video_id: vid,
        url: `https://www.youtube.com/watch?v=${vid}`,
        title: titleText,
        channel_id: chMeta.channel_id,
        channel_title: chMeta.channel_title,
        duration_sec: durSec
      });
    }
    return { items, skippedShort, skippedPartial };
  }

  async function syncItemsInChunks(cfg, items) {
    let markedWatched = 0;
    let markedToWatch = 0;
    let addedNew = 0;
    let ratedUpdated = 0;
    let titlesRepaired = 0;
    for (let i = 0; i < items.length; i += 200) {
      const chunk = items.slice(i, i + 200);
      const res = await apiFetch("/api/ext/sync-history", {
        method: "POST",
        body: {
          items: chunk,
          target_status: cfg.target_status,
          default_rating: cfg.default_rating,
          only_if_unrated: cfg.only_if_unrated
        }
      });
      markedWatched += res.marked_watched || 0;
      markedToWatch += res.marked_to_watch || 0;
      addedNew += res.added_new || 0;
      ratedUpdated += res.rated_updated || 0;
      titlesRepaired += res.titles_repaired || 0;
    }
    return { markedWatched, markedToWatch, addedNew, ratedUpdated, titlesRepaired };
  }

  async function runListSync(cfg, { autoScrollSteps = 0 } = {}) {
    const statusEl = document.getElementById("ytd-list-status");
    const syncBtn = document.getElementById("ytd-list-sync-btn");
    const scrollBtn = document.getElementById("ytd-list-scroll-btn");
    const includeUnbar = document.getElementById("ytd-include-unbar")?.checked ?? true;
    if (syncBtn) syncBtn.disabled = true;
    if (scrollBtn && autoScrollSteps > 0) scrollBtn.textContent = "Stop";

    try {
      scrollAbortRequested = false;
      if (autoScrollSteps > 0) {
        let lastH = 0;
        let stagnant = 0;
        for (let step = 1; step <= autoScrollSteps; step++) {
          if (scrollAbortRequested) break;
          if (statusEl) statusEl.textContent = `Ładowanie starszych (${step}/${autoScrollSteps})...`;
          window.scrollTo(0, document.documentElement.scrollHeight);
          await delay(1500);
          const curH = document.documentElement.scrollHeight;
          if (curH === lastH) {
            stagnant++;
            if (stagnant >= 2) break;
          } else {
            stagnant = 0;
            lastH = curH;
          }
        }
      }

      const { items, skippedShort, skippedPartial } = collectListItems(cfg, includeUnbar);
      if (!items.length) {
        if (statusEl) {
          statusEl.textContent = `Brak pasujących filmów (pominięto: ${skippedShort} Shorts, ${skippedPartial} <50%).`;
        }
        return;
      }
      if (statusEl) statusEl.textContent = `Wysyłanie ${items.length} filmów do YT Digest...`;
      const res = await syncItemsInChunks(cfg, items);
      sessionStorage.setItem(`ytd_autosync_${cfg.mode}`, String(Date.now()));
      if (statusEl) {
        const rep = res.titlesRepaired ? ` • napraw. tyt.: ${res.titlesRepaired}` : "";
        if (cfg.mode === "liked") {
          statusEl.textContent = `✓ ${items.length} sprawdz. • ${res.ratedUpdated} ocen 4★ • ${res.markedWatched} obejrz. • ${res.addedNew} nowych${rep}`;
        } else if (cfg.mode === "wl") {
          statusEl.textContent = `✓ ${items.length} sprawdz. • ${res.markedToWatch} oznacz. • ${res.addedNew} nowych (Do obejrzenia)${rep}`;
        } else {
          statusEl.textContent = `✓ ${items.length} sprawdz. • ${res.markedWatched} oznacz. • ${res.addedNew} nowych (pominięto ${skippedPartial} <50%)${rep}`;
        }
      }
    } catch {
      if (statusEl) statusEl.textContent = "Błąd połączenia z YT Digest (sprawdź port 8000)";
    } finally {
      if (syncBtn) syncBtn.disabled = false;
      if (scrollBtn) scrollBtn.textContent = "Załaduj starsze + Sync";
    }
  }

  function renderListPanel() {
    const cfg = getListConfig();
    if (!cfg) {
      document.getElementById("yt-digest-list-panel")?.remove();
      return;
    }
    ensureStyles();
    let panel = document.getElementById("yt-digest-list-panel");
    if (!panel) {
      panel = document.createElement("div");
      panel.id = "yt-digest-list-panel";
      document.body.appendChild(panel);
    }

    const unbarToggleHtml =
      cfg.mode === "history"
        ? `<label style="display:flex; align-items:center; gap:6px; font-size:11px; color:#ccc; cursor:pointer;">
             <input type="checkbox" id="ytd-include-unbar" checked />
             Zalicz starsze / SmartTube bez czerwonego paska
           </label>`
        : "";

    panel.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center;">
        <strong>YT Digest • ${cfg.label}</strong>
      </div>
      ${unbarToggleHtml}
      <div class="ytd-list-row">
        <button class="ytd-list-btn primary" id="ytd-list-sync-btn">Sync widoczne</button>
        <button class="ytd-list-btn" id="ytd-list-scroll-btn">Załaduj starsze + Sync</button>
      </div>
      <div id="ytd-list-status" style="color:#aaa; font-size:11px;">Gotowy do synchronizacji.</div>
    `;

    panel.querySelector("#ytd-list-sync-btn")?.addEventListener("click", () => {
      runListSync(cfg, { autoScrollSteps: 0 });
    });
    panel.querySelector("#ytd-list-scroll-btn")?.addEventListener("click", (ev) => {
      if (ev.target.textContent === "Stop") {
        scrollAbortRequested = true;
        return;
      }
      runListSync(cfg, { autoScrollSteps: 8 });
    });

    const urlObj = new URL(location.href);
    const autoMode = urlObj.searchParams.get("ytd_autosync");
    if (autoMode) {
      urlObj.searchParams.delete("ytd_autosync");
      history.replaceState(null, "", urlObj.toString());
      setTimeout(() => runListSync(cfg, { autoScrollSteps: autoMode === "scroll" ? 4 : 0 }), 1400);
      return;
    }

    const lastAuto = Number(sessionStorage.getItem(`ytd_autosync_${cfg.mode}`) || "0");
    if (!lastAuto || Date.now() - lastAuto > 3 * 60 * 1000) {
      setTimeout(() => runListSync(cfg, { autoScrollSteps: 0 }), 1600);
    }
  }

  function handleNavigation() {
    captureWatchLaterIntent();
    const vid = extractVideoId(location.href);
    if (vid !== currentVideoId) {
      currentVideoId = vid;
      currentState = { status: null, user_rating: null, priority_tag: null };
      document.getElementById("yt-digest-bar")?.remove();
      if (vid) {
        setTimeout(() => {
          renderWatchBar();
          loadVideoState(vid);
          triggerAutoWatchLater();
        }, 700);
      }
    } else if (vid && pendingWatchLaterVid === vid) {
      triggerAutoWatchLater();
    }
    renderListPanel();
  }

  document.addEventListener("click", (ev) => {
    const rateBtn = ev.target.closest?.("[data-ext-rate]");
    if (rateBtn) {
      const val = rateBtn.dataset.extRate;
      const isClearing = String(currentState.user_rating || "") === val;
      sendWatchEvent(isClearing ? { clear_rating: true } : { user_rating: val });
      return;
    }
    const prioBtn = ev.target.closest?.("[data-ext-prio]");
    if (prioBtn) {
      const val = prioBtn.dataset.extPrio;
      const isClearing = currentState.priority_tag === val;
      sendWatchEvent(isClearing ? { clear_priority_tag: true } : { priority_tag: val });
      return;
    }
    const watchedBtn = ev.target.closest?.("[data-ext-watched]");
    if (watchedBtn) {
      sendWatchEvent({ status: "watched" });
      return;
    }
    const toWatchBtn = ev.target.closest?.("[data-ext-towatch]");
    if (toWatchBtn) {
      sendWatchEvent({ status: "to_watch" });
      addToNativeWatchLater();
      return;
    }
    const nativeThumbBtn = ev.target.closest?.(
      "like-button-view-model, #segmented-like-button, dislike-button-view-model, #segmented-dislike-button"
    );
    if (nativeThumbBtn && currentVideoId) {
      setTimeout(() => {
        const nativeThumb = getNativeYtThumbState();
        if (!nativeThumb) return;
        if (nativeThumb === "4" && String(currentState.user_rating || "") === "5") return;
        sendWatchEvent({
          status: currentState.status || "watched",
          user_rating: nativeThumb
        });
      }, 300);
    }
  });

  // Track active playback progress (auto-mark watched from >= 50%)
  setInterval(() => {
    if (location.href !== lastUrl) {
      lastUrl = location.href;
      handleNavigation();
    }
    if (!currentVideoId) return;
    if (!document.getElementById("yt-digest-bar")) {
      renderWatchBar();
    }
    if (autoMarkedVideos.has(currentVideoId) || currentState.status === "watched") return;
    const player = document.getElementById("movie_player");
    if (player && player.classList.contains("ad-showing")) return;
    const video = document.querySelector("video");
    if (video && video.duration > 90 && !video.paused && !video.ended && video.currentTime >= video.duration * 0.5) {
      autoMarkedVideos.add(currentVideoId);
      sendWatchEvent({ status: "watched" });
    }
  }, 2000);

  captureWatchLaterIntent();
  window.addEventListener("yt-navigate-finish", handleNavigation);
  handleNavigation();
})();
