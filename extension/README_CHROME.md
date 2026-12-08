# YT Digest Sync — Chrome Extension (v1.0.6)

[English](#english) | [Polski](#polski)

---

## English

### Installation (Developer Mode)
1. Open `chrome://extensions` in Chrome (or Brave / Edge).
2. Enable **Developer mode** in the top-right corner.
3. Click **Load unpacked** and select the `extension/` folder inside this repository.
4. *(Optional Security Pinning)* Copy the 32-character Extension ID from `chrome://extensions` and paste it into **YT Digest -> Settings -> Chrome Extension ID** so no other browser extension can post to your local server.

### What it does
- **Auto-watched tracking:** Marks a YouTube video as `watched` in YT Digest once you watch **>= 50%** of its duration (ignores Shorts).
- **Quick rating bar:** Adds a compact `1–5 ★` rating and priority tag bar (`⭐ Key`, `🎮 For fun`, `⏱️ When free`, `📌 Later`) directly below the YouTube player.
- **Native 👍 / 👎 sync:** Clicking YouTube's Like/Dislike buttons syncs `4★` or `1★` (never overwrites manual `5★`).
- **One-click Watch Later (`?ytd_wl=1`):** Clicking `🕒 Watch Later YT` inside YT Digest opens YouTube and lets the extension queue/sync the Watch Later state.
- **Bulk playlist sync:** Adds sync buttons on `youtube.com/feed/history` (watched `>= 50%`), `playlist?list=LL` (Liked -> `4★`), and `playlist?list=WL` (Watch Later).

---

## Polski

### Instalacja (Tryb dewelopera)
1. Otwórz `chrome://extensions` w Chrome (lub Brave / Edge).
2. Włącz **Tryb dewelopera** w prawym górnym rogu.
3. Kliknij **Załaduj rozpakowane** i wskaż folder `extension/` z tego repozytorium.
4. *(Opcjonalne przypięcie bezpieczeństwa)* Skopiuj 32-znakowe ID wtyczki z `chrome://extensions` i wklej je w **YT Digest -> Ustawienia -> ID wtyczki Chrome**, aby żadna inna wtyczka nie mogła wysyłać danych do lokalnego serwera.

### Funkcje wtyczki
- **Auto-śledzenie obejrzanych:** Po obejrzeniu **≥ 50%** filmu na YouTube automatycznie wysyła status `watched` do YT Digest (ignoruje Shorts).
- **Pasek szybkiej oceny:** Pod odtwarzaczem dodaje oceny **1–5 ★** i etykiety (`⭐ Kluczowe`, `🎮 For fun`, `⏱️ Jak czas`, `📌 Na później`).
- **Natywne 👍 / 👎:** Kliknięcie kciuka w górę/dół na YouTube zapisuje odpowiednio `4★` lub `1★` (bez nadpisywania ręcznych piątek).
- **Watch Later 1-klik (`?ytd_wl=1`):** Przycisk `🕒 Watch Later YT` w YT Digest współpracuje z wtyczką na YouTube.
- **Synchronizacja list YT:** Dodaje przyciski synchronizacji na `feed/history`, `playlist?list=LL` (Polubione -> `4★`) oraz `playlist?list=WL` (Do obejrzenia).
