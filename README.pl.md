# YT Digest — Lokalny Inbox YouTube, Podsumowania AI i Profil Gustu

> **[English documentation → README.md](./README.md)**

**YT Digest** to prywatna, lokalna aplikacja webowa + wtyczka Chrome, która zastępuje algorytmiczny feed YouTube świadomą kuratelą treści, ustrukturyzowanymi analizami AI, grupowaniem tematów między kanałami oraz dostępem mobilnym przez Tailscale + PWA.

Wszystko działa na Twoim komputerze w oparciu o lokalną bazę SQLite (`data/yt_digest.db`) i lokalne modele Ollama (lub opcjonalne Gemini API / tryb ręczny z NotebookLM) — bez chmury i bez telemetrii.

---

## Najważniejsze funkcje

- **Czysty Inbox + osobna zakładka „Do sprawdzenia”**
  - Główny **Inbox** domyślnie pokazuje wyłącznie Twoje stałe subskrypcje (**Core**).
  - Zakładka **Do sprawdzenia** oddziela Watch Later, kanały na próbie (`watchlist`), sugestie systemu oraz odkrycia spoza subskrypcji.
- **Kanały-Kombajny i automatyczna kategoryzacja**
  - Automatycznie wykrywa powtarzające się serie (`#Seria`) z tytułów filmów, rozróżnia `🔴 LIVE` / `🎙️ Podcast` / `VOD` i kieruje filmy z dużych kanałów do **21 szczegółowych folderów tematycznych**.
  - Reguły per kanał: wymagane/wykluczone słowa kluczowe, min./maks. czas trwania i 1-klik `Wyklucz LIVE`.
- **Kanały VIP (`⭐ Pilny`) i Analityka Czasu**
  - Oznaczaj ulubione kanały jako **⭐ Pilne** (priorytet w Inboksie oraz bonus `+25` w Digeście dnia).
  - Prawdziwe daty publikacji (`published_at`, bez fałszowania daty przez `created_at`), tempo publikacji `7d / 30d`, wykrywanie słabych kanałów `< 3.6★` oraz śledzenie przewijania nieoglądanych kart (`IntersectionObserver` -> alert *„Tracisz czas”*).
- **Dwujęzyczny interfejs i prompty AI (PL / EN)**
  - Jednym kliknięciem w nagłówku przełączasz język UI oraz język analiz AI między **polskim (`PL`)** i **angielskim (`EN`)**.
  - **Ollama lokalnie (0 zł):** JSON Schema (`gemma4:12b`, `qwen3.5:9b`) z automatycznym map-reduce dla wielogodzinnych nagrań + lokalne embeddingi `bge-m3` do wyszukiwania semantycznego i klastrów tematycznych 14 dni.
  - **Gemini API / Tryb hybrydowy:** opcjonalny darmowy klucz z Google AI Studio (`gemini-2.5-flash`).
  - **Tryb ręczny / NotebookLM:** gotowe paczki promptów oraz eksport linków Top 5 / Digest pod NotebookLM Audio Overview.
- **Radar Collabów i Występów Gościnnych**
  - Wyszukuje natywne kolaboracje YouTube oraz wywiady i występy Twoich autorów na obcych kanałach.
- **Wtyczka Chrome (v1.0.6)**
  - Automatycznie oznacza obejrzane filmy (`≥ 50%`), dodaje pasek `1–5★` pod odtwarzaczem, synchronizuje natywne 👍/👎, przycisk `🕒 Watch Later YT` oraz listy Historia / Polubione / Watch Later.
- **Dostęp z telefonu (PWA + Tailscale)**
  - Aplikacja działa jako instalowalne **PWA** (`manifest.webmanifest` + `/sw.js` + widok mobilny) udostępniane prywatnie tylko na Twoje urządzenia w sieci **Tailscale** (`https://<laptop>.<tailnet>.ts.net`), gdy laptop jest włączony.

---

## Szybki start (Desktop)

### Wymagania
- Python **3.11+**
- Opcjonalnie: [Ollama](https://ollama.com/download) (`ollama pull gemma4:12b` oraz `ollama pull bge-m3`)
- Opcjonalnie: Google Chrome / Chromium dla wtyczki synchronizującej

### 1. Instalacja i uruchomienie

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

Aplikacja otworzy się pod `http://127.0.0.1:8000` (baza danych zapisuje się w `data/yt_digest.db`).

### 2. Import subskrypcji i historii
1. Na [Google Takeout](https://takeout.google.com/) wybierz wyłącznie **YouTube i YouTube Music** (`subscriptions.csv`, opcjonalnie `watch-history.json`).
2. W zakładce **Kanały i Reputacja** wgraj pobrany `.zip` (lub wklej HTML ze strony `youtube.com/feed/channels`).
3. Kliknij **Odśwież subskrypcje (RSS)** lub **☀️ Poranna Pigułka**.

### 3. Wtyczka Chrome (opcjonalnie)
Instrukcja instalacji i przypięcia ID wtyczki znajduje się w [`extension/README_CHROME.md`](./extension/README_CHROME.md).

---

## Dostęp z telefonu przez Tailscale + PWA (prywatnie, gdy laptop działa)

YT Digest nie wystawia niczego do publicznego internetu. Aby wygodnie korzystać z telefonu jak z aplikacji mobilnej:

1. **Zainstaluj Tailscale** na laptopie ([tailscale.com/download](https://tailscale.com/download)) oraz na telefonie (Google Play / App Store) i zaloguj się na to samo konto.
2. **Włącz HTTPS w Tailscale** (raz): w [Tailscale Admin -> DNS](https://login.tailscale.com/admin/dns) kliknij **Enable HTTPS** (wymagane przez Android/iOS do instalacji PWA).
3. **Uruchom YT Digest w trybie Tailscale:**
   - **Windows:** Uruchom **`start-tailscale.bat`** (ustawia `YT_DIGEST_ALLOW_TAILSCALE=1` i włącza `tailscale serve --bg 8000`).
   - **macOS / Linux:** Uruchom `./start.sh --tailscale`.
4. **Zainstaluj na telefonie:**
   - Otwórz na telefonie adres HTTPS wypisany przez `tailscale serve status` (np. `https://<laptop>.<tailnet>.ts.net`).
   - Na Androidzie (Chrome): menu `⋮` → **Zainstaluj aplikację / Dodaj do ekranu głównego**.
   - Na iPhone (Safari): ikona Udostępnij → **Do ekranu początkowego**.

---

## Testy automatyczne

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_mvp.py -q
```

Testy używają tymczasowych baz w `tmp_path` (`YT_DIGEST_DISABLE_STARTUP_SYNC=1`) i nie modyfikują Twojej bazy `data/yt_digest.db`.

---

## Licencja

Licencja MIT — szczegóły w pliku [`LICENSE`](./LICENSE).
