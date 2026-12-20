# Jarvis — Full-Duplex Windows Voice Assistant

A **full-duplex, live-call-style voice assistant** for Windows. Keep your voice pipeline **100% local** (Silero VAD v6, acoustic echo cancellation for laptop speakers, `faster-whisper`, and Kokoro TTS) while switching the LLM brain on the fly between **local Ollama** and **API providers** (Groq, Google Gemini text API, OpenRouter, NVIDIA NIM, or any OpenAI-compatible endpoint) from a built-in **local Admin Panel**.

---

## Highlights

- **Full-duplex live audio engine** ([`jarvis/audio.py`](jarvis/audio.py))
  - Single persistent **16 kHz / 32 ms** microphone stream + persistent **24 kHz** ring-buffer speaker stream (no gaps between sentences).
  - **Bundled Silero VAD v6** (`onnxruntime` CPU, ~0.1–0.2 ms/frame) — rejects non-speech humming and room noise.
  - **Built-in Acoustic Echo Cancellation (`PBFDAF` NLMS)** tuned for **laptop speakers** with bulk-delay estimation and double-talk protection.
  - **Interrupt / barge-in in every state** (`thinking`, `tool`, and `speaking`) with a smooth **25 ms fade-out**, instant LLM stream cancellation, and played-only conversation memory (`[interrupted]` tagging).
  - **Dynamic endpointing**: faster cutoff (`480 ms`) for brief commands (*"stop"*, *"pause"*, *"yes"*), normal pause (`650 ms`) for longer thoughts.
- **Built-in Admin Panel (`http://127.0.0.1:17494/admin`)** ([`jarvis/admin_ui.py`](jarvis/admin_ui.py))
  - Switch routing modes **live with zero restart**:
    - `Ollama Only` (100% offline local)
    - `API First + Ollama Fallback` (auto-fallback chain with **30 s circuit breaker** on timeouts/429/5xx; always keeps local Ollama as final safety net)
    - `API Only` (cloud-only + optional secondary API fallback)
  - Manage **Groq**, **Gemini**, **OpenRouter**, **Custom OpenAI-compatible** (e.g., NVIDIA NIM, Cerebras, Together, LM Studio), and **Ollama**.
  - **Fetch Models** button (live `GET /models`), **Test** connectivity button with latency, **Model Reasoning Effort** control (`Off` / `Low` / `Medium` / `High` / `Default`), live status telemetry (VAD, AEC dB, barge-in count, last brain/latency), mute/stop controls, and recent logs.
  - API keys are stored separately in `data/secrets.json` (**gitignored**), never echoed in full over HTTP.
- **27 built-in tools** ([`jarvis/tools.py`](jarvis/tools.py))
  - **Apps & folders**: `open_app` (routes websites into the controlled browser), `open_folder` (`"C drive"`, `"Downloads"`, `"This PC"`, or any path via `explorer.exe`), `close_app`
  - **Controlled browser (CDP)** ([`jarvis/browser.py`](jarvis/browser.py)): `open_url`, `youtube_play` (with playback verification + modern YouTube homepage fallback), `browser_control` (`click`, `type`, `press`, `pause`, `resume`, `toggle_play`, `seek`, `scroll`, `back`, `forward`, `refresh`, `tabs`, `switch_tab`, `close_tab`, `read_page`)
  - **Desktop control** ([`jarvis/pc.py`](jarvis/pc.py)): DPI-aware `computer_control` (mouse click/double/right/move/drag/scroll, Unicode clipboard-safe typing, hotkeys, window focus/list)
  - **System & info**: `set_volume`, `set_mute`, `media_control`, `lock_screen`, `power_action` (requires spoken yes/no confirmation; re-asks on conflicting answers), `get_current_time`, `get_system_status`, `get_weather` (`wttr.in`), `daily_briefing`
  - **Productivity & memory**: `set_timer`, `cancel_timers`, `clipboard_get`, `clipboard_set`, `take_note`, `search_notes` (SQLite FTS5), `remember_fact`, `forget_fact`, `list_facts`, `search_files`, `analyze_screen` (local Ollama vision or API vision)
- **Smart tool gating & hallucination protection**: casual chat/greetings send **0 tool schemas** (faster responses + stops random tool triggers on humming/small talk), plus `is_stt_hallucination()` filters common Whisper noise artifacts.
- **Floating Control Pill & Tray Icon** ([`jarvis/ctl.py`](jarvis/ctl.py), [`jarvis/tray.py`](jarvis/tray.py)): live animated island showing listening/hearing/thinking/speaking/muted states, mute button, end-call button, and right-click tray access to the Admin Panel and logs.
- **Single-click launcher** ([`jarvis/launcher.py`](jarvis/launcher.py)): starts both the Jarvis server and Control pill with no console flash.

---

## Architecture

```text
Mic (16 kHz / 32 ms) ──► PBFDAF AEC ──► Silero VAD v6 ──► Full-Duplex _live_loop
                            ▲                                     │
                 24 kHz → 16 kHz ref                     STT (faster-whisper)
                            │                                     │
Speaker (24 kHz) ◄── Ring Buffer (25 ms fade) ◄── TTS (Kokoro) ◄── Tool Gate + LLM Router
                                                                 │ (Groq / Gemini / OpenRouter /
                                                                 │  Custom / Ollama + fallback)
                                                                 ▼
                                                     27 Local Tools (Browser CDP,
                                                     Desktop, Folders, Memory, Vision)
```

---

## Requirements

- **Windows 10/11** (64-bit)
- **Python 3.12+** and [`uv`](https://docs.astral.sh/uv/)
- **Ollama** (for local LLM / vision / offline fallback) — e.g. `ollama pull qwen3.5:4b`
- **Voicebox backend** (`voicebox-server-cuda.exe` with Kokoro preset voice `"Eric"`), or automatic **Windows SAPI** fallback if Voicebox isn't installed/running
- **Brave, Chrome, or Edge** (for CDP browser control; Jarvis uses its own persistent profile under `data/browser-profile-<engine>`)

---

## Setup

1. **Clone & install dependencies:**
   ```powershell
   git clone https://github.com/Noob-code7/jarvis.git
   cd jarvis
   uv sync
   ```

2. **Create your local config:**
   ```powershell
   Copy-Item config.example.json config.json
   ```
   Update `voicebox_exe` and `voicebox_data_dir` in `config.json` to match your machine (or leave Voicebox unused to fall back to Windows SAPI).

3. **Pull a local Ollama model (for offline use / fallback / vision):**
   ```powershell
   ollama pull qwen3.5:4b
   ```

4. **Start Jarvis:**
   ```powershell
   # Single-click style (starts both server + floating pill):
   .\.venv\Scripts\pythonw.exe -m jarvis.launcher

   # Or via PowerShell CLI:
   powershell -ExecutionPolicy Bypass -File .\jarvis.ps1 start
   ```

5. **Optional — install Windows Startup autostart & Desktop shortcuts:**
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install_autostart.ps1 -Desktop
   ```
   *(Remove later with `.\install_autostart.ps1 -Remove`.)*

---

## How to Use

### Daily Controls
- **Just speak** — no wake word required (optional leading `"Hey Jarvis"` / `"Jarvis"` is stripped automatically).
- **Interrupt anytime** — speak over Jarvis while it is thinking, running a tool, or speaking.
- **Mute / Unmute:** press **`F9`** anywhere, click the mic button on the floating pill, or use the tray icon / Admin Panel.
- **Stop Jarvis:** click the red end-call button on the pill, right-click the tray icon → **Stop Jarvis server**, or run `.\jarvis.ps1 stop`.

### CLI Commands (`jarvis.ps1`)
| Command | Action |
|---|---|
| `.\jarvis.ps1 start` | Start Jarvis hidden and wait until `READY` |
| `.\jarvis.ps1 stop` | Stop Jarvis and its Voicebox backend |
| `.\jarvis.ps1 restart` | Restart Jarvis |
| `.\jarvis.ps1 status` | Show running state, Voicebox/Ollama health, and recent log |
| `.\jarvis.ps1 admin` | Open the Admin Panel in your browser |
| `.\jarvis.ps1 logs` | Open `data\logs` in Explorer |

### Using the Admin Panel (`http://127.0.0.1:17494/admin`)
1. Open via `.\jarvis.ps1 admin` or tray right-click → **Open Admin Panel**.
2. Choose **Routing Mode** (e.g. `API First + Ollama Fallback`).
3. Paste an API key for **Groq**, **Gemini**, **OpenRouter**, or **Custom OpenAI-compatible** (e.g. NVIDIA NIM: Base URL `https://integrate.api.nvidia.com/v1`, Model `nvidia/nemotron-3.5-lightning-30b-a3b`).
4. Click **Fetch Models** to pull live active model IDs, then **Test** to verify latency.
5. Set **Model Effort (Reasoning)** (`Low` recommended for fast voice turns with reasoning models like `openai/gpt-oss-20b` or Nemotron 3.5 Lightning; keep `Max Reply Tokens` around `512`).
6. Click **Save & Apply** — changes take effect **immediately** on the next turn (only `voice_profile`, `tts_engine`, `stt_model`, and `mute_key` require a restart).

### Example Voice Commands
- **Folders & apps:** *"Open C drive"*, *"Open Downloads"*, *"Open This PC"*, *"Open Notepad"*, *"Close Chrome"*
- **Browser & YouTube:** *"Open YouTube"*, *"Play lofi hip hop on YouTube"*, *"Click the second video"*, *"Pause"*, *"Resume"*, *"Skip ahead 15 seconds"*, *"Scroll down"*, *"List open tabs"*, *"Read this page"*
- **Desktop:** *"List open windows"*, *"Focus the Calculator window"*, *"Press Ctrl+S"*, *"Type hello world"*
- **System & info:** *"Set volume to 40%"*, *"Mute"*, *"What time is it?"*, *"What's the weather?"*, *"How's my battery?"*, *"What's on my screen?"*, *"Lock the screen"*, *"Shut down the laptop"* (asks yes/no confirmation)
- **Timers, notes & memory:** *"Set a timer for 10 minutes for tea"*, *"Take a note: buy batteries"*, *"Search my notes for batteries"*, *"Remember that I like masala chai"*, *"Find my file named invoice"*

---

## Project Structure

```text
jarvis/
  __main__.py     entry point (python -m jarvis)
  launcher.py     single-click launcher (server + floating control pill)
  main.py         full-duplex live session, barge-in, tool gating, memory tracking
  audio.py        persistent I/O streams, Silero VAD v6, PBFDAF AEC, fade-out interrupt
  llm.py          multi-provider router (Ollama, Groq, Gemini, OpenRouter, Custom)
  tts.py          Voicebox/Kokoro synth pipeline + SAPI fallback
  stt.py          offline faster-whisper wrapper
  tools.py        27 registered tools (apps, folders, browser, desktop, system, memory)
  browser.py      Chrome DevTools Protocol automation & YouTube verification
  pc.py           DPI-aware desktop mouse/keyboard/window control
  memory.py       SQLite + FTS5 persistent notes, facts, and chat history
  control.py      localhost HTTP control API & Admin Panel endpoints
  admin_ui.py     offline single-file Admin Panel HTML/CSS/JS
  ctl.py          floating dynamic-island control pill UI
  tray.py         system tray icon & menu
  config.py       config defaults, save/load, and data/secrets.json management
  wake.py         optional openWakeWord wrapper
scripts/          developer probes & diagnostics
config.example.json  template configuration (copy to config.json)
jarvis.ps1        CLI helper (start/stop/restart/status/admin/logs)
install_autostart.ps1  Windows Startup & Desktop shortcut installer
```

---

## Troubleshooting

- **Mic hears nothing:** check your laptop's hardware mic-mute key (e.g. `F8` on HP Victus) and Windows Microphone privacy permissions.
- **Speaker echo self-interrupts:** in the Admin Panel, raise `echo_guard_ratio` (`0.35` → `0.50`) or `barge_in_frames_speaking` (`6` → `8`).
- **Hard to interrupt while Jarvis speaks:** lower `vad_threshold_barge` (`0.65` → `0.55`).
- **Cloud API returns empty reply (`"Sorry, I didn't get an answer"`):** reasoning models can spend tokens thinking — set **Model Effort** to `Low` or `Off` and **Max Reply Tokens** to `512`+.
- **Cloud API times out / rate-limits:** `api_with_fallback` automatically cools down failing endpoints for 30 s and falls back to the next provider (and local Ollama). Check `data\logs\jarvis.log` or the Admin Panel **Recent Log** box.
- **Browser actions fail:** Jarvis controls its own browser window (Brave `9222`, Chrome `9223`, Edge `9224`). Closing it is safe — Jarvis relaunches it on the next web request.

---

## Security & Privacy

- The control API & Admin Panel bind strictly to **`127.0.0.1`** and reject cross-origin `POST` requests.
- API keys are stored only in **`data/secrets.json`** (ignored by `.gitignore`) and are never returned in full by the API.
- `config.json`, `data/` (chat history DB, browser profiles/cookies, logs, cache, PID), `.venv/`, and `*.bak*` files are all excluded by `.gitignore`.
- Voice capture, VAD, AEC, STT, and TTS run **100% locally**. When using an API provider, only transcribed text (and screenshots only if you route vision to an API) is sent to that provider.
