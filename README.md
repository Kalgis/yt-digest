# YT Digest — Local-First YouTube Inbox, AI Summaries & Taste Engine

> **[Polska wersja dokumentacji → README.pl.md](./README.pl.md)**

**YT Digest** is a private, local-first web application + Chrome extension designed to replace algorithmic YouTube doomscrolling with intentional curation, structured AI summaries, multi-channel clustering, and mobile PWA access over Tailscale.

Everything runs on your own machine using SQLite (`data/yt_digest.db`), local Ollama models (or optional Gemini API / manual NotebookLM copy-paste), with zero cloud lock-in or telemetry.

---

## Key Features

- **Smart Inbox vs. "To Explore" Separation**
  - Your main **Inbox** defaults strictly to **Core subscriptions** so outside videos and trial channels never pollute your daily feed.
  - Dedicated **To Explore** (`Do sprawdzenia`) tab holds Watch Later (`to_watch`), trial channels (`watchlist`), system suggestions, and outside-subscription discovery.
- **Mega-Channel ("Kanały-Kombajny") & Format Controls**
  - Automatically detects recurring `#Series` hashtags from video titles (`extract_series_name`), classifies `🔴 LIVE` / `🎙️ Podcast` / `VOD`, and routes mega-channel uploads into **21 specific topic folders** per video.
  - Per-channel filtering rules: required/excluded keywords, min/max duration, and one-click `Exclude LIVE`.
- **VIP Channels (`⭐ Priority`) & Time-Value Analytics**
  - Pin must-watch creators as **VIP Priority** (`+25` ranking boost in Daily Digest and dedicated Inbox filter).
  - Real `published_at` velocity metrics (`7d / 30d`, last upload age), passive scroll-by tracking (`IntersectionObserver` impressions -> *"Wasting time"* alert if scrolled past repeatedly), and `< 3.6★` weak-channel detection.
- **Bilingual AI Engine (EN / PL)**
  - Toggle UI & AI prompt output language between **English (`EN`)** and **Polish (`PL`)** directly from the top bar.
  - **Ollama (local, $0):** Structured JSON outputs (`gemma4:12b`, `qwen3.5:9b`, or any local model) with automatic map-reduce for multi-hour podcasts + `bge-m3` dense embeddings for hybrid semantic search & 14-day multi-channel topic clustering.
  - **Gemini API (optional):** Plug in a free Google AI Studio key for `gemini-2.5-flash`, or mix local single-video analysis with cloud synthesis.
  - **Manual / NotebookLM mode:** Copy formatted prompts or export Top 5 / Digest URL bundles for NotebookLM Audio Overviews.
- **Collab & Guest Appearance Radar**
  - Tracks native YouTube collaborations and guest appearances/interviews of your favorite creators on external channels.
- **Chrome Extension (v1.0.6)**
  - Auto-marks videos as watched at `>= 50%`, embeds a `1–5★` + priority bar under the YouTube player, syncs native 👍/👎, Watch Later (`?ytd_wl=1`), and bulk-imports History / Liked / Watch Later playlists.
- **Private Phone Access (PWA + Tailscale)**
  - Installable **PWA** (`manifest.webmanifest` + `/sw.js` + responsive mobile layout) designed to work privately from your phone over **Tailscale Serve** (`https://<your-laptop>.<tailnet>.ts.net`) whenever your laptop is on — no public hosting required.

---

## Quick Start (Desktop)

### Prerequisites
- Python **3.11+**
- Optional: [Ollama](https://ollama.com/download) for local AI (`ollama pull gemma4:12b` and `ollama pull bge-m3`)
- Optional: Google Chrome / Chromium for the companion extension

### 1. Install & Run

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
.\start.bat
```

**macOS / Linux:**
```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
chmod +x start.sh
./start.sh
```

Open **`http://127.0.0.1:8000`** in your browser. All data stays locally in `data/yt_digest.db`.

### 2. Import Subscriptions & History
1. Go to [Google Takeout](https://takeout.google.com/), select only **YouTube and YouTube Music** (`subscriptions.csv`, optionally `watch-history.json`).
2. In YT Digest, open **Channels & Reputation** and upload the Takeout `.zip` (or individual files), or paste URLs from `youtube.com/feed/channels`.
3. Click **Sync Subscriptions (RSS)** in the header (or click **Morning Routine** for 1-click RSS sync + Smart Collections + Daily Digest).

### 3. Install the Chrome Extension (Optional)
See [`extension/README_CHROME.md`](./extension/README_CHROME.md) for loading `extension/` in Developer Mode and optional CORS Extension ID pinning.

---

## Mobile Access via Tailscale + PWA (Private, On-Demand)

YT Digest does **not** expose any public server. Instead, you can install it on Android or iOS as a full-screen **PWA** routed exclusively through your encrypted private **Tailscale** network whenever your laptop is awake:

1. **Install Tailscale** on both your laptop ([tailscale.com/download](https://tailscale.com/download)) and your phone (App Store / Google Play), and sign in with the same account.
2. **Enable HTTPS certificates** once in the [Tailscale Admin Console -> DNS](https://login.tailscale.com/admin/dns) (*Enable HTTPS*). HTTPS is required by mobile browsers to install PWAs ("Add to Home Screen").
3. **Start YT Digest in Tailscale mode:**
   - **Windows:** Double-click **`start-tailscale.bat`** (sets `YT_DIGEST_ALLOW_TAILSCALE=1` and runs `tailscale serve --bg 8000` pointing to `127.0.0.1:8000`).
   - **macOS / Linux:** Run `./start.sh --tailscale`.
4. **Install on your phone:**
   - Open the HTTPS URL printed by `tailscale serve status` (e.g. `https://<machine>.<tailnet>.ts.net`) in Safari (iOS) or Chrome (Android).
   - Tap **Share -> Add to Home Screen** (iOS) or **Menu -> Install app** (Android).

*(Alternative without HTTPS/PWA installation: run `start-tailscale.bat --direct` and open `http://<tailscale-ip>:8000` on your phone, though browser PWA standalone mode requires HTTPS via `tailscale serve`.)*

---

## Security Design

- Mutating endpoints reject untrusted `Origin` headers (only `127.0.0.1` / `localhost`, optionally pinned Chrome Extension IDs, and strictly `100.64.0.0/10` / `*.ts.net` when `YT_DIGEST_ALLOW_TAILSCALE=1` is active).
- Strict Content Security Policy (`default-src 'self'`, thumbnails restricted to `https://*.ytimg.com` and `https://*.ggpht.com`, `frame-ancestors 'none'`).
- SSRF guard on `ollama_base_url` (only localhost, RFC1918 LAN, or Tailscale addresses allowed) and Zip Bomb protection on Takeout archive uploads.
- `data/`, `*.db*`, and `.env` are excluded in `.gitignore` so personal viewing history and API keys are never committed.

---

## Development & Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_mvp.py -q
```

Tests run against isolated temporary SQLite databases (`tmp_path`) with startup sync disabled (`YT_DIGEST_DISABLE_STARTUP_SYNC=1`) and never touch `data/yt_digest.db`.

---

## License

MIT License — see [`LICENSE`](./LICENSE).
