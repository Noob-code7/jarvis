"""Self-contained, offline HTML/CSS/JS Admin Panel served at http://127.0.0.1:17494/admin."""
from __future__ import annotations

ADMIN_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jarvis Admin Panel</title>
<style>
  :root {
    --bg: #0b0e14;
    --panel: #131822;
    --panel2: #19202e;
    --border: #263042;
    --text: #e6ecf5;
    --muted: #8b9ab2;
    --accent: #3bc4ff;
    --ok: #2fbf71;
    --warn: #ffb02e;
    --err: #e5484d;
    --r: 10px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.45;
  }
  .wrap { max-width: 980px; margin: 0 auto; padding: 20px 18px 48px; }
  header {
    display: flex; align-items: center; justify-content: space-between;
    gap: 12px; flex-wrap: wrap; margin-bottom: 16px;
  }
  h1 { margin: 0; font-size: 20px; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--ok); display: inline-block; }
  .dot.muted { background: var(--warn); }
  .dot.speaking { background: #ff9f43; }
  .dot.thinking, .dot.tool { background: var(--accent); }
  .dot.off { background: var(--err); }
  .sub { color: var(--muted); font-size: 12.5px; }
  .btn-row { display: flex; gap: 8px; flex-wrap: wrap; }
  button {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    padding: 7px 13px; border-radius: 8px; cursor: pointer; font-size: 13px; font-weight: 500;
  }
  button:hover { border-color: var(--accent); }
  button.primary { background: #145b7d; border-color: #2690c2; }
  button.primary:hover { background: #1a6e96; }
  button.danger { background: #3b1c20; border-color: #7d2f36; color: #ffadb0; }
  button.danger:hover { border-color: var(--err); }
  button.small { padding: 5px 10px; font-size: 12px; }
  .stats {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 10px; margin-bottom: 16px;
  }
  .stat {
    background: var(--panel); border: 1px solid var(--border); border-radius: var(--r);
    padding: 10px 12px;
  }
  .stat .k { font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
  .stat .v { font-size: 15px; font-weight: 600; margin-top: 2px; word-break: break-word; }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: var(--r);
    padding: 16px; margin-bottom: 14px;
  }
  .card h2 {
    margin: 0 0 12px; font-size: 14.5px; font-weight: 600; color: var(--accent);
    display: flex; align-items: center; justify-content: space-between;
  }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
  .field { display: flex; flex-direction: column; gap: 4px; }
  label { font-size: 12px; color: var(--muted); }
  input[type="text"], input[type="password"], input[type="number"], select {
    background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 7px; padding: 7px 9px; font-size: 13px; width: 100%;
  }
  input:focus, select:focus { outline: none; border-color: var(--accent); }
  .check { display: flex; align-items: center; gap: 8px; padding-top: 18px; }
  .check input { width: 16px; height: 16px; accent-color: var(--accent); }
  .check label { font-size: 13px; color: var(--text); cursor: pointer; }
  .prov-box {
    background: var(--panel2); border: 1px solid var(--border); border-radius: 8px;
    padding: 12px; margin-top: 10px;
  }
  .prov-head {
    display: flex; align-items: center; justify-content: space-between;
    gap: 8px; flex-wrap: wrap; margin-bottom: 8px;
  }
  .prov-title { font-weight: 600; font-size: 13.5px; }
  .badge {
    font-size: 11px; padding: 2px 7px; border-radius: 999px;
    background: #1d2636; color: var(--muted); border: 1px solid var(--border);
  }
  .badge.ok { color: #7be0a5; border-color: #256845; background: #10261b; }
  .badge.warn { color: #ffd07a; border-color: #7d571a; background: #261c0c; }
  .key-row { display: flex; gap: 6px; align-items: center; }
  .test-msg { font-size: 12px; margin-top: 6px; min-height: 16px; color: var(--muted); }
  .test-msg.ok { color: #7be0a5; }
  .test-msg.err { color: #ff8e92; }
  .banner {
    display: none; padding: 10px 14px; border-radius: 8px; margin-bottom: 12px;
    font-size: 13px; font-weight: 500;
  }
  .banner.ok { display: block; background: #10261b; border: 1px solid #256845; color: #7be0a5; }
  .banner.err { display: block; background: #2e1518; border: 1px solid #7d2f36; color: #ff9fa2; }
  .note { font-size: 11.5px; color: var(--muted); margin-top: 6px; }
  pre.logs {
    background: var(--bg); border: 1px solid var(--border); border-radius: 8px;
    padding: 10px; font-size: 11.5px; color: #b9c6da; max-height: 260px;
    overflow: auto; white-space: pre-wrap; margin: 0; font-family: Consolas, monospace;
  }
  .sticky-save {
    position: sticky; bottom: 12px; background: rgba(19, 24, 34, 0.96);
    border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px;
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    backdrop-filter: blur(6px);
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1><span id="stateDot" class="dot"></span> Jarvis Admin Panel</h1>
      <div class="sub">Localhost only (127.0.0.1) &bull; API keys are saved in <code>data/secrets.json</code> and never sent back in full</div>
    </div>
    <div class="btn-row">
      <button id="btnMute" onclick="toggleMute()">Mute / Unmute (F9)</button>
      <button class="primary" onclick="saveConfig()">Save &amp; Apply</button>
      <button class="danger" onclick="shutdownServer()">Stop Jarvis</button>
    </div>
  </header>

  <div id="banner" class="banner"></div>

  <div class="stats">
    <div class="stat"><div class="k">State</div><div class="v" id="stState">-</div></div>
    <div class="stat"><div class="k">Active Chain</div><div class="v" id="stChain">-</div></div>
    <div class="stat"><div class="k">Last Reply Brain</div><div class="v" id="stLast">-</div></div>
    <div class="stat"><div class="k">VAD / Mic</div><div class="v" id="stMic">-</div></div>
    <div class="stat"><div class="k">AEC / Barge-ins</div><div class="v" id="stAec">-</div></div>
  </div>

  <!-- 0. TEXT COMMAND BACKUP & LIVE ACTIVITY -->
  <div class="card">
    <h2>Text Command Backup &amp; Live Step <span id="stStep" class="badge">Idle</span></h2>
    <div class="key-row" style="margin-bottom:8px;">
      <input type="text" id="chatInput" placeholder="Type any command or question (e.g. 'Open C drive', 'Switch to local', 'Stop everything')..." onkeydown="if(event.key==='Enter')sendChat()">
      <label style="display:flex;align-items:center;gap:4px;white-space:nowrap;color:var(--text);font-size:12px;">
        <input type="checkbox" id="chatSpeak" checked> Speak
      </label>
      <button class="primary" onclick="sendChat()">Send</button>
      <button class="danger" onclick="stopAll()">Stop All</button>
    </div>
    <div id="chatReply" class="test-msg" style="margin-bottom:8px;"></div>
    <div id="pendingBox" class="banner" style="margin-bottom:8px;"></div>
    <pre id="activityFeed" class="logs" style="max-height:170px;">Waiting for activity...</pre>
  </div>

  <!-- 1. LLM ROUTING -->
  <div class="card">
    <h2>Brain &amp; Routing Mode</h2>
    <div class="grid">
      <div class="field">
        <label for="llm_mode">Routing Mode (applies instantly)</label>
        <select id="llm_mode">
          <option value="ollama">Ollama Only (100% local)</option>
          <option value="api_with_fallback">API First + Ollama Fallback</option>
          <option value="api_only">API Only (no Ollama fallback)</option>
        </select>
      </div>
      <div class="field">
        <label for="api_provider">Primary API Provider</label>
        <select id="api_provider">
          <option value="groq">Groq (fast free tier)</option>
          <option value="gemini">Google Gemini (text API)</option>
          <option value="openrouter">OpenRouter (:free models)</option>
          <option value="custom">Custom OpenAI-compatible</option>
        </select>
      </div>
      <div class="field">
        <label for="fallback_provider">Fallback Provider</label>
        <select id="fallback_provider">
          <option value="ollama">Ollama (local)</option>
          <option value="gemini">Gemini</option>
          <option value="groq">Groq</option>
          <option value="openrouter">OpenRouter</option>
          <option value="custom">Custom</option>
          <option value="none">None</option>
        </select>
      </div>
      <div class="field">
        <label for="vision_provider">Screen Vision Provider</label>
        <select id="vision_provider">
          <option value="ollama">Ollama (local qwen3.5:4b)</option>
          <option value="gemini">Gemini</option>
          <option value="openrouter">OpenRouter</option>
          <option value="custom">Custom</option>
        </select>
      </div>
    </div>

    <!-- Groq -->
    <div class="prov-box">
      <div class="prov-head">
        <div><span class="prov-title">Groq</span> <span id="badge_groq" class="badge">No key</span></div>
        <div class="btn-row">
          <button class="small" onclick="fetchModels('groq')">Fetch Models</button>
          <button class="small" onclick="testProvider('groq')">Test Groq</button>
        </div>
      </div>
      <div class="grid">
        <div class="field">
          <label>API Key</label>
          <div class="key-row">
            <input type="password" id="groq_api_key" placeholder="Paste gsk_... key (leave blank to keep saved)">
            <button class="small" onclick="toggleShow('groq_api_key')">Show</button>
            <button class="small" onclick="clearKey('groq')">Clear</button>
          </div>
        </div>
        <div class="field">
          <label>Model</label>
          <input type="text" id="groq_model" list="groq_models" placeholder="openai/gpt-oss-120b">
          <datalist id="groq_models">
            <option value="openai/gpt-oss-120b">
            <option value="openai/gpt-oss-20b">
            <option value="qwen/qwen3.8-27b">
            <option value="llama-3.1-8b-instant">
          </datalist>
        </div>
      </div>
      <div id="msg_groq" class="test-msg"></div>
    </div>

    <!-- Gemini -->
    <div class="prov-box">
      <div class="prov-head">
        <div><span class="prov-title">Google Gemini (Text API — not Live socket)</span> <span id="badge_gemini" class="badge">No key</span></div>
        <div class="btn-row">
          <button class="small" onclick="fetchModels('gemini')">Fetch Models</button>
          <button class="small" onclick="testProvider('gemini')">Test Gemini</button>
        </div>
      </div>
      <div class="grid">
        <div class="field">
          <label>API Key</label>
          <div class="key-row">
            <input type="password" id="gemini_api_key" placeholder="Paste AIza... key (leave blank to keep saved)">
            <button class="small" onclick="toggleShow('gemini_api_key')">Show</button>
            <button class="small" onclick="clearKey('gemini')">Clear</button>
          </div>
        </div>
        <div class="field">
          <label>Model</label>
          <input type="text" id="gemini_model" list="gemini_models" placeholder="gemini-2.5-flash">
          <datalist id="gemini_models">
            <option value="gemini-2.5-flash">
            <option value="gemini-2.5-flash-lite">
            <option value="gemini-2.0-flash">
          </datalist>
        </div>
      </div>
      <div id="msg_gemini" class="test-msg"></div>
    </div>

    <!-- OpenRouter -->
    <div class="prov-box">
      <div class="prov-head">
        <div><span class="prov-title">OpenRouter</span> <span id="badge_openrouter" class="badge">No key</span></div>
        <div class="btn-row">
          <button class="small" onclick="fetchModels('openrouter')">Fetch Models</button>
          <button class="small" onclick="testProvider('openrouter')">Test OpenRouter</button>
        </div>
      </div>
      <div class="grid">
        <div class="field">
          <label>API Key</label>
          <div class="key-row">
            <input type="password" id="openrouter_api_key" placeholder="Paste sk-or-... key (leave blank to keep saved)">
            <button class="small" onclick="toggleShow('openrouter_api_key')">Show</button>
            <button class="small" onclick="clearKey('openrouter')">Clear</button>
          </div>
        </div>
        <div class="field">
          <label>Model</label>
          <input type="text" id="openrouter_model" list="openrouter_models" placeholder="meta-llama/llama-3.3-70b-instruct:free">
          <datalist id="openrouter_models">
            <option value="meta-llama/llama-3.3-70b-instruct:free">
            <option value="qwen/qwen3-coder:free">
            <option value="google/gemma-3-27b-it:free">
            <option value="deepseek/deepseek-chat-v3-0324:free">
          </datalist>
        </div>
      </div>
      <div id="msg_openrouter" class="test-msg"></div>
    </div>

    <!-- Custom -->
    <div class="prov-box">
      <div class="prov-head">
        <div><span class="prov-title">Custom OpenAI-Compatible (Cerebras, Together, LM Studio, vLLM)</span> <span id="badge_custom" class="badge">Optional</span></div>
        <div class="btn-row">
          <button class="small" onclick="fetchModels('custom')">Fetch Models</button>
          <button class="small" onclick="testProvider('custom')">Test Custom</button>
        </div>
      </div>
      <div class="grid">
        <div class="field">
          <label>Base URL</label>
          <input type="text" id="custom_base_url" placeholder="https://api.cerebras.ai/v1">
        </div>
        <div class="field">
          <label>Model</label>
          <input type="text" id="custom_model" list="custom_models" placeholder="llama-3.3-70b">
          <datalist id="custom_models"></datalist>
        </div>
        <div class="field">
          <label>API Key (optional for local servers)</label>
          <div class="key-row">
            <input type="password" id="custom_api_key" placeholder="Leave blank to keep saved">
            <button class="small" onclick="toggleShow('custom_api_key')">Show</button>
            <button class="small" onclick="clearKey('custom')">Clear</button>
          </div>
        </div>
      </div>
      <div id="msg_custom" class="test-msg"></div>
    </div>

    <!-- Ollama -->
    <div class="prov-box">
      <div class="prov-head">
        <div><span class="prov-title">Local Ollama (Offline / Fallback)</span> <span id="badge_ollama" class="badge ok">Local</span></div>
        <button class="small" onclick="testProvider('ollama')">Test Ollama</button>
      </div>
      <div class="grid">
        <div class="field">
          <label>Ollama URL</label>
          <input type="text" id="ollama_url" placeholder="http://127.0.0.1:11434">
        </div>
        <div class="field">
          <label>Local Model</label>
          <input type="text" id="model" list="ollama_models" placeholder="qwen3.5:4b">
          <datalist id="ollama_models"></datalist>
        </div>
      </div>
      <div id="msg_ollama" class="test-msg"></div>
    </div>
  </div>

  <!-- 2. GENERATION & TOOLS -->
  <div class="card">
    <h2>Generation &amp; Tool Gating</h2>
    <div class="grid">
      <div class="field"><label for="temperature">Temperature</label><input type="number" step="0.05" min="0" max="2" id="temperature"></div>
      <div class="field">
        <label for="reasoning_effort">Model Effort (Reasoning)</label>
        <select id="reasoning_effort">
          <option value="none">Off / Minimal (fastest voice)</option>
          <option value="low">Low (recommended for voice)</option>
          <option value="medium">Medium (balanced)</option>
          <option value="high">High (deep thinking, slower)</option>
          <option value="default">Provider Default</option>
        </select>
      </div>
      <div class="field"><label for="max_reply_tokens">Max Reply Tokens</label><input type="number" min="40" max="4096" id="max_reply_tokens"></div>
      <div class="field"><label for="num_ctx">Local Context (num_ctx)</label><input type="number" min="2048" max="32768" step="1024" id="num_ctx"></div>
      <div class="field"><label for="api_timeout_s">API Timeout (seconds)</label><input type="number" min="5" max="120" id="api_timeout_s"></div>
      <div class="field"><label for="max_history_turns">History Turns</label><input type="number" min="1" max="30" id="max_history_turns"></div>
      <div class="check"><input type="checkbox" id="tool_gating"><label for="tool_gating">Smart Tool Gating (prevents random actions on chat/humming)</label></div>
    </div>
  </div>

  <!-- 3. VOICE & LIVE AUDIO -->
  <div class="card">
    <h2>Voice &amp; Full-Duplex Audio (Laptop Speakers)</h2>
    <div class="grid">
      <div class="field"><label for="assistant_name">Assistant Name</label><input type="text" id="assistant_name"></div>
      <div class="field"><label for="user_name">Your Name</label><input type="text" id="user_name"></div>
      <div class="field"><label for="weather_location">Weather City (blank = auto)</label><input type="text" id="weather_location"></div>
      <div class="field"><label for="voice_profile">Voice Profile (restart to apply)</label><input type="text" id="voice_profile"></div>
      <div class="field"><label for="tts_engine">TTS Engine (restart to apply)</label>
        <select id="tts_engine"><option value="kokoro">kokoro</option><option value="luxtts">luxtts</option><option value="qwen">qwen</option></select>
      </div>
      <div class="field"><label for="stt_model">STT Model (restart to apply)</label><input type="text" id="stt_model"></div>
      <div class="field"><label for="vad_threshold_idle">VAD Threshold (idle)</label><input type="number" step="0.05" min="0.1" max="0.95" id="vad_threshold_idle"></div>
      <div class="field"><label for="vad_threshold_barge">VAD Threshold (barge-in)</label><input type="number" step="0.05" min="0.1" max="0.95" id="vad_threshold_barge"></div>
      <div class="field"><label for="echo_guard_ratio">Echo Guard Ratio (speakers)</label><input type="number" step="0.05" min="0" max="2" id="echo_guard_ratio"></div>
      <div class="field"><label for="barge_in_frames_speaking">Barge Frames (speaking)</label><input type="number" min="2" max="20" id="barge_in_frames_speaking"></div>
      <div class="field"><label for="barge_in_frames_thinking">Barge Frames (thinking)</label><input type="number" min="2" max="20" id="barge_in_frames_thinking"></div>
      <div class="field"><label for="silence_ms">End Silence (ms)</label><input type="number" min="250" max="2500" step="50" id="silence_ms"></div>
      <div class="field"><label for="fast_silence_ms">Fast Silence (short cmds, ms)</label><input type="number" min="200" max="1500" step="20" id="fast_silence_ms"></div>
      <div class="field"><label for="interrupt_fade_ms">Interrupt Fade-out (ms)</label><input type="number" min="5" max="150" step="5" id="interrupt_fade_ms"></div>
      <div class="field"><label for="mute_key">Mute Hotkey (restart to apply)</label><input type="text" id="mute_key"></div>
      <div class="field"><label for="cdp_port">Browser CDP Port</label><input type="number" min="1024" max="65535" id="cdp_port"></div>
      <div class="field">
        <label for="listen_mode">Listen Mode (applies live)</label>
        <select id="listen_mode">
          <option value="always_on">Always On (Live Call)</option>
          <option value="wake_word">Wake Word ("Hey Jarvis")</option>
          <option value="ptt">Push-to-Talk (hold Mute Key / F9)</option>
        </select>
      </div>
      <div class="check"><input type="checkbox" id="barge_in"><label for="barge_in">Allow Barge-in Interrupt</label></div>
      <div class="check"><input type="checkbox" id="aec_enabled"><label for="aec_enabled">Acoustic Echo Cancellation (AEC)</label></div>
      <div class="check"><input type="checkbox" id="chime"><label for="chime">Mute / Timer Chimes</label></div>
    </div>
    <div class="note">Routing mode, API keys, models, temperature, tool gating, barge-in, AEC, and chimes apply <b>immediately</b> without restarting. Voice profile, TTS engine, STT model, and hotkey apply on restart.</div>
  </div>

  <!-- 4. LOGS -->
  <div class="card">
    <h2>Recent Log <button class="small" onclick="loadLogs()">Refresh</button></h2>
    <pre id="logs" class="logs">Loading...</pre>
  </div>

  <div class="sticky-save">
    <span class="sub" id="dirtyHint">Loaded.</span>
    <button class="primary" onclick="saveConfig()">Save &amp; Apply Changes</button>
  </div>
</div>

<script>
const CFG_KEYS = [
  "llm_mode","api_provider","fallback_provider","vision_provider",
  "model","ollama_url","groq_model","gemini_model","openrouter_model",
  "custom_base_url","custom_model","api_timeout_s",
  "temperature","reasoning_effort","max_reply_tokens","num_ctx","max_history_turns","tool_gating",
  "assistant_name","user_name","weather_location","voice_profile","tts_engine","stt_model",
  "vad_threshold_idle","vad_threshold_barge","echo_guard_ratio",
  "barge_in_frames_speaking","barge_in_frames_thinking",
  "silence_ms","fast_silence_ms","interrupt_fade_ms","mute_key","cdp_port",
  "barge_in","listen_mode","aec_enabled","chime"
];
const NUM_KEYS = new Set([
  "api_timeout_s","temperature","max_reply_tokens","num_ctx","max_history_turns",
  "vad_threshold_idle","vad_threshold_barge","echo_guard_ratio",
  "barge_in_frames_speaking","barge_in_frames_thinking",
  "silence_ms","fast_silence_ms","interrupt_fade_ms","cdp_port"
]);
const BOOL_KEYS = new Set(["tool_gating","barge_in","aec_enabled","chime"]);
const clearFlags = {};

function showBanner(msg, ok=true) {
  const b = document.getElementById("banner");
  b.textContent = msg;
  b.className = "banner " + (ok ? "ok" : "err");
}

function toggleShow(id) {
  const el = document.getElementById(id);
  el.type = el.type === "password" ? "text" : "password";
}

function clearKey(p) {
  clearFlags[p + "_api_key"] = true;
  document.getElementById(p + "_api_key").value = "";
  const badge = document.getElementById("badge_" + p);
  badge.textContent = "Will clear on Save";
  badge.className = "badge warn";
  document.getElementById("dirtyHint").textContent = "Unsaved changes — click Save & Apply.";
}

function updateBadges(secrets) {
  for (const p of ["groq","gemini","openrouter","custom"]) {
    const info = secrets[p + "_api_key"] || {};
    const badge = document.getElementById("badge_" + p);
    if (info.has_key) {
      badge.textContent = "Saved: " + info.masked;
      badge.className = "badge ok";
    } else {
      badge.textContent = p === "custom" ? "No key (optional)" : "No key";
      badge.className = "badge";
    }
  }
}

async function loadAll() {
  try {
    const r = await fetch("/api/config");
    const data = await r.json();
    const cfg = data.config || {};
    for (const k of CFG_KEYS) {
      const el = document.getElementById(k);
      if (!el || cfg[k] === undefined || cfg[k] === null) continue;
      if (BOOL_KEYS.has(k)) el.checked = !!cfg[k];
      else el.value = cfg[k];
    }
    updateBadges(data.secrets || {});
    const dl = document.getElementById("ollama_models");
    dl.innerHTML = "";
    for (const m of (data.ollama_models || [])) {
      const opt = document.createElement("option");
      opt.value = m;
      dl.appendChild(opt);
    }
    document.getElementById("dirtyHint").textContent = "Synced with running Jarvis.";
  } catch (e) {
    showBanner("Failed to load config: " + e, false);
  }
  await loadStatus();
  await loadLogs();
}

async function saveConfig() {
  const updates = {};
  for (const k of CFG_KEYS) {
    const el = document.getElementById(k);
    if (!el) continue;
    if (BOOL_KEYS.has(k)) updates[k] = el.checked;
    else if (NUM_KEYS.has(k)) updates[k] = Number(el.value);
    else updates[k] = el.value.trim();
  }
  const secretUpdates = {};
  for (const p of ["groq","gemini","openrouter","custom"]) {
    const k = p + "_api_key";
    const raw = document.getElementById(k).value.trim();
    if (raw) secretUpdates[k] = raw;
    else if (clearFlags[k]) secretUpdates[k] = "";
  }
  try {
    const r = await fetch("/api/config", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({config: updates, secrets: secretUpdates})
    });
    const data = await r.json();
    if (!r.ok) {
      showBanner("Save failed: " + (data.error || r.status), false);
      return;
    }
    for (const p of ["groq","gemini","openrouter","custom"]) {
      document.getElementById(p + "_api_key").value = "";
      delete clearFlags[p + "_api_key"];
    }
    updateBadges(data.secrets || {});
    document.getElementById("dirtyHint").textContent = "Saved & applied live.";
    showBanner("Saved and applied immediately! Active chain: " + (data.active_chain || []).join(" → "), true);
    await loadStatus();
  } catch (e) {
    showBanner("Save failed: " + e, false);
  }
}

function setModelOptions(p, models) {
  const dl = document.getElementById(p === "ollama" ? "ollama_models" : (p + "_models"));
  if (!dl || !Array.isArray(models)) return;
  dl.innerHTML = "";
  for (const m of models) {
    const o = document.createElement("option");
    o.value = m;
    dl.appendChild(o);
  }
}

async function fetchModels(p) {
  const msg = document.getElementById("msg_" + p);
  msg.className = "test-msg";
  msg.textContent = "Fetching active models for " + p + "...";
  const body = {provider: p};
  if (p === "ollama") {
    body.base_url = document.getElementById("ollama_url").value.trim();
  } else {
    const k = document.getElementById(p + "_api_key").value.trim();
    if (k) body.api_key = k;
    if (p === "custom") body.base_url = document.getElementById("custom_base_url").value.trim();
  }
  try {
    const r = await fetch("/api/list-models", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
    const d = await r.json();
    if (d.ok && (d.models || []).length) {
      setModelOptions(p, d.models);
      msg.className = "test-msg ok";
      msg.textContent = "✓ Loaded " + d.models.length + " active models into dropdown: " + d.models.slice(0, 8).join(", ") + (d.models.length > 8 ? " …" : "");
    } else {
      msg.className = "test-msg err";
      msg.textContent = "✗ " + (d.error || "No models returned");
    }
  } catch (e) {
    msg.className = "test-msg err";
    msg.textContent = "✗ " + e;
  }
}

async function testProvider(p) {
  const msg = document.getElementById("msg_" + p);
  msg.className = "test-msg";
  msg.textContent = "Testing " + p + "...";
  const body = {provider: p};
  if (p === "ollama") {
    body.base_url = document.getElementById("ollama_url").value.trim();
    body.model = document.getElementById("model").value.trim();
  } else {
    body.model = document.getElementById(p + "_model").value.trim();
    const k = document.getElementById(p + "_api_key").value.trim();
    if (k) body.api_key = k;
    if (p === "custom") body.base_url = document.getElementById("custom_base_url").value.trim();
  }
  try {
    const r = await fetch("/api/test-provider", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    });
    const d = await r.json();
    if (d.models) setModelOptions(p, d.models);
    if (d.ok) {
      msg.className = "test-msg ok";
      msg.textContent = "✓ " + (d.message || "Connected") + " (" + d.latency_ms + " ms)";
    } else {
      msg.className = "test-msg err";
      msg.textContent = "✗ " + (d.error || "Failed");
    }
  } catch (e) {
    msg.className = "test-msg err";
    msg.textContent = "✗ " + e;
  }
}

async function loadStatus() {
  try {
    const r = await fetch("/status");
    const s = await r.json();
    const dot = document.getElementById("stateDot");
    dot.className = "dot " + (s.muted ? "muted" : (s.state || "listening"));
    document.getElementById("stState").textContent = (s.muted ? "muted" : (s.state || "listening")).toUpperCase();
    const llm = s.llm || {};
    document.getElementById("stChain").textContent = (llm.active_chain || ["ollama"]).join(" → ");
    const last = llm.last_provider && llm.last_provider !== "none"
      ? llm.last_provider + "/" + (llm.last_model || "") + " (" + llm.last_latency_ms + " ms)"
      : "No turns yet";
    document.getElementById("stLast").textContent = last + (llm.last_fallback_reason ? " [fallback]" : "");
    document.getElementById("stMic").textContent = "VAD " + Number(s.vad_prob || 0).toFixed(2) + " • RMS " + Number(s.level || 0).toFixed(3);
    document.getElementById("stAec").textContent = (s.aec_active ? Number(s.aec_erle_db || 0).toFixed(1) + " dB" : "off") + " • " + (s.barge_ins || 0) + " cuts";
    document.getElementById("btnMute").textContent = s.muted ? "Unmute (F9)" : "Mute (F9)";
    document.getElementById("stStep").textContent = s.current_step || "Idle";
    const pbox = document.getElementById("pendingBox");
    if (s.pending_confirm) {
      pbox.className = "banner err";
      pbox.textContent = "Awaiting confirmation: " + s.pending_confirm + " — reply 'yes' or 'no' (voice or text).";
    } else {
      pbox.className = "banner";
    }
  } catch (e) {
    document.getElementById("stateDot").className = "dot off";
    document.getElementById("stState").textContent = "OFFLINE";
  }
}

async function loadActivity() {
  try {
    const r = await fetch("/api/activity");
    const d = await r.json();
    const lines = (d.items || []).map(ev => {
      const st = ev.status ? "[" + ev.status + "] " : "";
      const det = ev.detail ? " — " + ev.detail : "";
      return ev.ts + " " + ev.kind.toUpperCase() + " " + st + ev.summary + det;
    });
    const el = document.getElementById("activityFeed");
    el.textContent = lines.join("\n") || "No activity yet this session.";
    el.scrollTop = el.scrollHeight;
  } catch (e) {}
}

async function sendChat() {
  const inp = document.getElementById("chatInput");
  const text = inp.value.trim();
  if (!text) return;
  const speak = document.getElementById("chatSpeak").checked;
  const out = document.getElementById("chatReply");
  out.className = "test-msg";
  out.textContent = "Sending...";
  inp.value = "";
  try {
    const r = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({text, speak})
    });
    const d = await r.json();
    if (d.ok) {
      out.className = "test-msg ok";
      out.textContent = "Jarvis (" + (d.provider || "?") + ", " + (d.latency_ms || 0) + " ms): " + (d.reply || "(done)");
    } else {
      out.className = "test-msg err";
      out.textContent = "Error: " + (d.error || "failed");
    }
    await loadStatus();
    await loadActivity();
  } catch (e) {
    out.className = "test-msg err";
    out.textContent = "Error: " + e;
  }
}

async function stopAll() {
  try {
    const r = await fetch("/api/stop-all", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({include_timers: false})
    });
    const d = await r.json();
    showBanner(d.message || "Stopped everything.", true);
    await loadStatus();
    await loadActivity();
  } catch (e) {
    showBanner("Stop failed: " + e, false);
  }
}

async function loadLogs() {
  try {
    const r = await fetch("/api/logs");
    const d = await r.json();
    const el = document.getElementById("logs");
    el.textContent = (d.lines || []).join("\n") || "(no logs yet)";
    el.scrollTop = el.scrollHeight;
  } catch (e) {}
}

async function toggleMute() {
  await fetch("/toggle-mute", {method: "POST"});
  await loadStatus();
}

async function shutdownServer() {
  if (!confirm("Stop the Jarvis server?")) return;
  await fetch("/shutdown", {method: "POST"});
  showBanner("Jarvis is shutting down.", true);
}

for (const k of CFG_KEYS) {
  const el = document.getElementById(k);
  if (el) el.addEventListener("change", () => {
    document.getElementById("dirtyHint").textContent = "Unsaved changes — click Save & Apply.";
  });
}

loadAll();
loadActivity();
setInterval(() => { loadStatus(); loadActivity(); }, 1500);
</script>
</body>
</html>
"""
