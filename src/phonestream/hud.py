"""Self-contained offline HTML/SVG HUD served by `pstream serve` at `/ui`.

Renders live PhoneStream frames with 1:1 aligned SVG target rings/trajectories,
guardrail takeover/confirm controls, and a live StepOverride + voice input bar.
"""

HUD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PhoneStream HUD</title>
<style>
  :root {
    --bg: #0f1115; --panel: #171a21; --border: #262b36;
    --text: #eef1f6; --muted: #8b95a7; --accent: #3b82f6;
    --green: #22c55e; --yellow: #f59e0b; --red: #ef4444;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
    background: var(--bg); color: var(--text); display: grid;
    grid-template-columns: minmax(300px, 420px) 1fr; height: 100vh; overflow: hidden;
  }
  .stage {
    display: flex; align-items: center; justify-content: center; padding: 16px;
    border-right: 1px solid var(--border); background: #0a0c10;
  }
  .phone-wrap {
    position: relative; max-height: calc(100vh - 32px); max-width: 100%;
    aspect-ratio: 9 / 19.5; border-radius: 18px; overflow: hidden;
    border: 1px solid var(--border); background: #111;
    box-shadow: 0 18px 48px rgba(0, 0, 0, .55);
  }
  #screen { width: 100%; height: 100%; object-fit: contain; display: block; }
  #overlay { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
  .sidebar { display: flex; flex-direction: column; padding: 18px; gap: 14px; overflow: hidden; }
  .header { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  .badge {
    padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600;
    background: var(--panel); border: 1px solid var(--border); color: var(--muted);
  }
  .badge.running { color: var(--accent); border-color: var(--accent); }
  .badge.completed { color: var(--green); border-color: var(--green); }
  .badge.paused_confirm { color: var(--yellow); border-color: var(--yellow); }
  .badge.paused_takeover, .badge.failed { color: var(--red); border-color: var(--red); }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 12px;
    display: flex; flex-direction: column; gap: 10px;
  }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  input[type=text], select {
    flex: 1; min-width: 160px; background: #0d1016; color: var(--text);
    border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; font-size: 13px;
  }
  button {
    background: var(--accent); color: #fff; border: 0; border-radius: 8px;
    padding: 8px 12px; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  button.secondary { background: #242a35; color: var(--text); }
  button.warn { background: var(--yellow); color: #111; }
  button.danger { background: var(--red); color: #fff; }
  button:disabled { opacity: .45; cursor: not-allowed; }
  label.chk { font-size: 12px; color: var(--muted); display: inline-flex; gap: 5px; align-items: center; }
  #guardBox { display: none; border-color: var(--yellow); }
  #guardBox.red { border-color: var(--red); }
  #log {
    flex: 1; overflow-y: auto; font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px; line-height: 1.5; color: #cbd5e1;
  }
  .ev { padding: 6px 8px; border-bottom: 1px solid #1f2430; }
  .ev .k { color: var(--accent); font-weight: 600; margin-right: 6px; }
  @keyframes pulse {
    0% { r: 16; opacity: 1; }
    100% { r: 44; opacity: 0; }
  }
  .ring-pulse { animation: pulse 1.1s ease-out infinite; }
</style>
</head>
<body>
  <div class="stage">
    <div class="phone-wrap">
      <img id="screen" alt="PhoneStream live frame" />
      <svg id="overlay" viewBox="0 0 720 1568" preserveAspectRatio="xMidYMid meet"></svg>
    </div>
  </div>
  <div class="sidebar">
    <div class="header">
      <strong>PhoneStream Live HUD</strong>
      <span id="statusBadge" class="badge">idle</span>
    </div>

    <div class="card">
      <div class="row">
        <input id="goalInput" type="text" placeholder="输入目标，例如：打开蓝牙设置查看状态" />
        <button id="startBtn">启动</button>
      </div>
      <div class="row">
        <input id="profileInput" type="text" placeholder="Profile（留空走默认，如 magpie_cloud / local）" />
        <label class="chk"><input id="guideChk" type="checkbox" /> 只标注不点击</label>
        <label class="chk"><input id="touchChk" type="checkbox" checked /> 触屏即接管</label>
      </div>
    </div>

    <div class="card">
      <div class="row">
        <input id="overrideInput" type="text" placeholder="运行中热纠偏（如：不对，点下面那个）" />
        <button id="overrideBtn" class="secondary">纠偏</button>
        <button id="micBtn" class="secondary" title="浏览器语音输入">语音</button>
        <button id="stopBtn" class="danger">停止</button>
      </div>
    </div>

    <div id="guardBox" class="card">
      <div id="guardMsg" style="font-size:13px;font-weight:600;"></div>
      <div class="row">
        <button id="approveBtn" class="warn">批准黄灯并继续</button>
        <button id="resumeBtn" class="secondary">我已手动处理，继续</button>
      </div>
    </div>

    <div class="card" style="flex:1;min-height:0;">
      <div style="font-size:12px;color:var(--muted);">实时事件流 (SSE)</div>
      <div id="log"></div>
    </div>
  </div>

<script>
const token = new URLSearchParams(location.search).get("token") || "";
const authHeaders = { "Authorization": "Bearer " + token, "Content-Type": "application/json" };
let activeSid = null, es = null, frameTimer = null;

const $ = (id) => document.getElementById(id);
function setBadge(st) {
  const b = $("statusBadge");
  b.textContent = st;
  b.className = "badge " + st;
}
function addLog(kind, data) {
  const div = document.createElement("div");
  div.className = "ev";
  div.innerHTML = `<span class="k">${kind}</span><span>${JSON.stringify(data)}</span>`;
  $("log").prepend(div);
}
function drawOverlay(action, frameSize, guardLevel) {
  const svg = $("overlay");
  if (frameSize && frameSize.length === 2) {
    svg.setAttribute("viewBox", `0 0 ${frameSize[0]} ${frameSize[1]}`);
  }
  svg.innerHTML = "";
  if (!action || !action.points) return;
  const color = guardLevel === "red" ? "#ef4444" : guardLevel === "yellow" ? "#f59e0b" : "#3b82f6";
  const p = action.points;
  if (action.kind === "tap" && p.length === 2) {
    svg.innerHTML = `
      <circle cx="${p[0]}" cy="${p[1]}" r="20" fill="${color}" fill-opacity="0.22" stroke="${color}" stroke-width="4" />
      <circle cx="${p[0]}" cy="${p[1]}" r="16" fill="none" stroke="${color}" stroke-width="3" class="ring-pulse" />
      <circle cx="${p[0]}" cy="${p[1]}" r="5" fill="#fff" />`;
  } else if (action.kind === "swipe" && p.length === 4) {
    svg.innerHTML = `
      <line x1="${p[0]}" y1="${p[1]}" x2="${p[2]}" y2="${p[3]}" stroke="${color}" stroke-width="6" stroke-linecap="round" />
      <circle cx="${p[0]}" cy="${p[1]}" r="10" fill="${color}" />
      <circle cx="${p[2]}" cy="${p[3]}" r="14" fill="none" stroke="${color}" stroke-width="4" />`;
  }
}
function refreshFrame() {
  if (!activeSid) return;
  $("screen").src = `/sessions/${activeSid}/frame.jpg?token=${encodeURIComponent(token)}&t=${Date.now()}`;
}
function connectSSE(sid) {
  if (es) es.close();
  if (frameTimer) clearInterval(frameTimer);
  activeSid = sid;
  $("guardBox").style.display = "none";
  setBadge("running");
  refreshFrame();
  frameTimer = setInterval(refreshFrame, 800);
  es = new EventSource(`/sessions/${sid}/events?token=${encodeURIComponent(token)}`);
  ["FrameUpdated", "ActionPlanned", "GuideAnnotation", "ActionExecuted", "GuardrailTriggered", "SessionFinished"].forEach((k) => {
    es.addEventListener(k, (ev) => {
      const parsed = JSON.parse(ev.data);
      const d = parsed.data || {};
      if (k !== "FrameUpdated") addLog(k, d);
      if (k === "FrameUpdated") refreshFrame();
      if (k === "ActionPlanned" || k === "GuideAnnotation") {
        drawOverlay(d.action, d.frame_size, d.guard_level);
      }
      if (k === "GuardrailTriggered") {
        setBadge(d.status || "paused_takeover");
        $("guardBox").style.display = "flex";
        $("guardBox").className = "card" + (d.status === "paused_takeover" ? " red" : "");
        $("guardMsg").textContent = (d.status === "paused_confirm" ? "黄灯确认：" : "红灯/人工接管：") + (d.reason || "");
        $("approveBtn").style.display = d.status === "paused_confirm" ? "inline-block" : "none";
      }
      if (k === "SessionFinished") {
        setBadge(d.status || "completed");
        refreshFrame();
        if (frameTimer) clearInterval(frameTimer);
        if (es) es.close();
      }
    });
  });
}

$("startBtn").onclick = async () => {
  const goal = $("goalInput").value.trim();
  if (!goal) return;
  const body = {
    goal,
    guide_only: $("guideChk").checked,
    touch_takeover: $("touchChk").checked,
  };
  const prof = $("profileInput").value.trim();
  if (prof) body.profile = prof;
  const r = await fetch("/sessions", { method: "POST", headers: authHeaders, body: JSON.stringify(body) });
  const data = await r.json();
  if (data.session_id) connectSSE(data.session_id);
  else addLog("Error", data);
};
$("overrideBtn").onclick = async () => {
  if (!activeSid) return;
  const goal = $("overrideInput").value.trim();
  if (!goal) return;
  const r = await fetch(`/sessions/${activeSid}/override`, { method: "POST", headers: authHeaders, body: JSON.stringify({ goal }) });
  addLog("Override", await r.json());
  $("overrideInput").value = "";
};
$("stopBtn").onclick = async () => {
  if (!activeSid) return;
  const r = await fetch(`/sessions/${activeSid}/override`, { method: "POST", headers: authHeaders, body: JSON.stringify({}) });
  addLog("Interrupt", await r.json());
};
$("approveBtn").onclick = async () => {
  if (!activeSid) return;
  const r = await fetch(`/sessions/${activeSid}/resume`, { method: "POST", headers: authHeaders, body: JSON.stringify({ auto_confirm: true }) });
  const d = await r.json();
  if (d.session_id) connectSSE(d.session_id);
};
$("resumeBtn").onclick = async () => {
  if (!activeSid) return;
  const r = await fetch(`/sessions/${activeSid}/resume`, { method: "POST", headers: authHeaders, body: JSON.stringify({ auto_confirm: false }) });
  const d = await r.json();
  if (d.session_id) connectSSE(d.session_id);
};
$("micBtn").onclick = () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { addLog("Voice", { error: "Browser SpeechRecognition unavailable; use POST /sessions/{id}/voice" }); return; }
  const rec = new SR();
  rec.lang = "zh-CN";
  rec.onresult = async (ev) => {
    const transcript = ev.results[0][0].transcript;
    $("overrideInput").value = transcript;
    if (activeSid) {
      const r = await fetch(`/sessions/${activeSid}/voice`, { method: "POST", headers: authHeaders, body: JSON.stringify({ transcript, final: true }) });
      addLog("VoiceOverride", await r.json());
    }
  };
  rec.start();
};
</script>
</body>
</html>
"""
