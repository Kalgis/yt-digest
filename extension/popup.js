"use strict";

const API_BASE = "http://127.0.0.1:8000";

async function checkStatus() {
  const el = document.getElementById("ext-status");
  try {
    const res = await fetch(`${API_BASE}/api/health`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const s = data.stats || {};
    el.textContent = `Połączono ✓ • ${s.channels_core ?? 0} kanałów • ${s.videos_inbox ?? 0} w Inboksie`;
    el.style.borderColor = "rgba(43, 166, 64, 0.65)";
  } catch {
    el.textContent = "YT Digest offline — uruchom start.bat (port 8000).";
    el.style.borderColor = "rgba(255, 0, 51, 0.65)";
  }
}

document.getElementById("btn-open-app").addEventListener("click", () => {
  chrome.tabs.create({ url: API_BASE });
});

document.getElementById("btn-autosync-all").addEventListener("click", () => {
  chrome.tabs.create({ url: "https://www.youtube.com/feed/history?ytd_autosync=scroll", active: false });
  chrome.tabs.create({ url: "https://www.youtube.com/playlist?list=LL&ytd_autosync=scroll", active: true });
});

document.getElementById("btn-open-history").addEventListener("click", () => {
  chrome.tabs.create({ url: "https://www.youtube.com/feed/history?ytd_autosync=1" });
});

document.getElementById("btn-open-liked").addEventListener("click", () => {
  chrome.tabs.create({ url: "https://www.youtube.com/playlist?list=LL&ytd_autosync=1" });
});

document.getElementById("btn-open-wl").addEventListener("click", () => {
  chrome.tabs.create({ url: "https://www.youtube.com/playlist?list=WL&ytd_autosync=1" });
});

checkStatus();
