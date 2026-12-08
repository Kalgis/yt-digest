"use strict";

const API_BASE = "http://127.0.0.1:8000";
const ALLOWED_PATH_RE = /^\/api\/(health|ext\/[A-Za-z0-9_/-]+)$/;

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || msg.type !== "YT_DIGEST_API") return false;
  const path = String(msg.path || "");
  if (path.includes("..") || !ALLOWED_PATH_RE.test(path)) {
    sendResponse({ ok: false, error: "Disallowed API path" });
    return false;
  }
  const method = msg.method === "POST" ? "POST" : "GET";
  const fetchOpts = { method };
  if (method === "POST" && msg.body !== undefined) {
    fetchOpts.headers = { "Content-Type": "application/json" };
    fetchOpts.body = JSON.stringify(msg.body);
  }
  fetch(`${API_BASE}${path}`, fetchOpts)
    .then(async (res) => {
      const data = await res.json().catch(() => null);
      sendResponse({ ok: res.ok, status: res.status, data });
    })
    .catch((err) => {
      sendResponse({ ok: false, error: String(err) });
    });
  return true;
});
