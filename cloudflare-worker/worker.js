import { unzipSync } from "fflate";

const DEFAULT_REPO = "Rehman4175/MrHiWash";
const DEFAULT_WORKFLOW = "washcall.yml";
const DEFAULT_REF = "main";

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function htmlResponse(body) {
  return new Response(body, {
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function repoConfig(env) {
  return {
    repo: env.GITHUB_REPO || DEFAULT_REPO,
    workflow: env.WORKFLOW_FILE || DEFAULT_WORKFLOW,
    ref: env.REF || DEFAULT_REF,
  };
}

async function githubFetch(path, env, options = {}) {
  const token = env.GITHUB_TOKEN;
  if (!token) {
    throw new Error("GITHUB_TOKEN secret is not set in this Worker.");
  }

  const response = await fetch("https://api.github.com/" + path, {
    method: options.method || "GET",
    headers: {
      Authorization: "Bearer " + token,
      Accept: "application/vnd.github+json",
      "User-Agent": "washcall-control-worker",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
    },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });

  const text = await response.text();
  let data = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (err) {
      data = { message: text.slice(0, 300) };
    }
  }

  if (!response.ok) {
    throw new Error(data.message || ("GitHub HTTP " + response.status));
  }
  return data;
}

function clampInt(value, min, max, fallback) {
  const number = parseInt(value, 10);
  if (Number.isNaN(number)) return fallback;
  return Math.min(max, Math.max(min, number));
}

function clampFloat(value, min, max, fallback) {
  const number = parseFloat(value);
  if (Number.isNaN(number)) return fallback;
  return Math.min(max, Math.max(min, number));
}

async function getVariable(env, name, fallback) {
  const config = repoConfig(env);
  try {
    const data = await githubFetch(
      "repos/" + config.repo + "/actions/variables/" + name,
      env
    );
    return String(data.value || fallback);
  } catch (err) {
    const message = String(err.message || err);
    if (/Not Found|404/i.test(message)) return fallback;
    throw err;
  }
}

async function setVariable(env, name, value) {
  const config = repoConfig(env);
  const path = "repos/" + config.repo + "/actions/variables/" + name;
  let exists = true;
  try {
    await githubFetch(path, env);
  } catch (err) {
    const message = String(err.message || err);
    if (/Not Found|404/i.test(message)) {
      exists = false;
    } else {
      throw err;
    }
  }

  if (exists) {
    await githubFetch(path, env, {
      method: "PATCH",
      body: { name: name, value: String(value) },
    });
  } else {
    await githubFetch("repos/" + config.repo + "/actions/variables", env, {
      method: "POST",
      body: { name: name, value: String(value) },
    });
  }
}

async function dispatchWorkflow(env, inputs) {
  const config = repoConfig(env);
  return githubFetch(
    "repos/" + config.repo + "/actions/workflows/" + config.workflow + "/dispatches",
    env,
    {
      method: "POST",
      body: {
        ref: config.ref,
        inputs: inputs,
      },
    }
  );
}

async function handleScheduled(env) {
  const config = repoConfig(env);
  let dryRun = "true";
  let minutes = 20;
  let lastText = "";

  try {
    dryRun = await getVariable(env, "WASHCALL_DRY_RUN", "true");
    minutes = clampInt(
      await getVariable(env, "WASHCALL_SCHEDULE_MINUTES", "20"),
      1,
      1440,
      20
    );
    lastText = await getVariable(env, "WASHCALL_LAST_AUTO_DISPATCH", "");
  } catch (err) {
    console.error("AUTO_SETTINGS_READ_FAILED " + String(err.message || err));
    return;
  }

  const now = new Date();
  const last = lastText ? new Date(lastText) : null;
  const elapsedMinutes = last && !Number.isNaN(last.getTime())
    ? (now.getTime() - last.getTime()) / 60000
    : Number.POSITIVE_INFINITY;

  if (elapsedMinutes < minutes) {
    console.log(
      "SCHEDULE_SKIP wait=" + Math.ceil(minutes - elapsedMinutes) + "m interval=" + minutes
    );
    return;
  }

  await dispatchWorkflow(env, {
    mode: "manual",
    dry_run: dryRun,
    duration_minutes: "18",
    max_devices: "0",
    speed: "fast",
  });
  await setVariable(env, "WASHCALL_LAST_AUTO_DISPATCH", now.toISOString());
  console.log("SCHEDULED_DISPATCH_OK dry_run=" + dryRun + " interval=" + minutes);
}

async function handleStart(request, env) {
  let body = {};
  try {
    body = await request.json();
  } catch (err) {
    body = {};
  }

  const mode = body.mode === "auto" ? "auto" : "manual";
  const dryRun = body.dry_run === true || String(body.dry_run).toLowerCase() === "true";
  const maxDevices = clampInt(body.max_devices, 0, 1000, 0);
  const durationMinutes = clampFloat(body.duration_minutes, 0, 18, 18);
  const speed = body.speed === "normal" ? "normal" : "fast";
  const config = repoConfig(env);

  try {
    await dispatchWorkflow(env, {
      mode: mode,
      dry_run: String(dryRun),
      duration_minutes: String(durationMinutes),
      max_devices: String(maxDevices),
      speed: speed,
    });

    return jsonResponse({
      ok: true,
      message: "Run started.",
      mode: mode,
      dry_run: dryRun,
      max_devices: maxDevices,
      duration_minutes: durationMinutes,
      speed: speed,
      runs_url: "https://github.com/" + config.repo + "/actions",
    });
  } catch (err) {
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

async function handleStatus(env) {
  const config = repoConfig(env);
  try {
    const data = await githubFetch(
      "repos/" +
        config.repo +
        "/actions/workflows/" +
        config.workflow +
        "/runs?per_page=6",
      env
    );
    const runs = (data.workflow_runs || []).map(function (run) {
      return {
        id: run.id,
        status: run.status,
        conclusion: run.conclusion,
        title: run.display_title,
        created_at: run.created_at,
        url: run.html_url,
      };
    });
    return jsonResponse({ ok: true, runs: runs });
  } catch (err) {
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

async function handleAutoStatus(env) {
  const config = repoConfig(env);
  const path = "repos/" + config.repo + "/actions/variables/WASHCALL_DRY_RUN";
  try {
    const data = await githubFetch(path, env);
    return jsonResponse({ ok: true, dry_run: String(data.value || "true") });
  } catch (err) {
    const message = String(err.message || err);
    if (/Not Found|404/i.test(message)) {
      return jsonResponse({ ok: true, dry_run: "true" });
    }
    return jsonResponse({ ok: false, message: message }, 502);
  }
}

async function handleAuto(request, env) {
  let body = {};
  try {
    body = await request.json();
  } catch (err) {
    body = {};
  }

  const dryRun =
    body.dry_run === false || String(body.dry_run).toLowerCase() === "false"
      ? "false"
      : "true";

  try {
    await setVariable(env, "WASHCALL_DRY_RUN", dryRun);
    const minutes = clampInt(
      await getVariable(env, "WASHCALL_SCHEDULE_MINUTES", "20"),
      1,
      1440,
      20
    );
    return jsonResponse({
      ok: true,
      message:
        dryRun === "true"
          ? "Scheduled auto is now DRY RUN only."
          : "Scheduled auto is now REAL RESET every " + minutes + " minute(s).",
      dry_run: dryRun,
    });
  } catch (err) {
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

async function handleScheduleStatus(env) {
  try {
    const minutes = clampInt(
      await getVariable(env, "WASHCALL_SCHEDULE_MINUTES", "20"),
      1,
      1440,
      20
    );
    const dryRun = await getVariable(env, "WASHCALL_DRY_RUN", "true");
    const last = await getVariable(env, "WASHCALL_LAST_AUTO_DISPATCH", "");
    return jsonResponse({
      ok: true,
      minutes: minutes,
      dry_run: dryRun,
      last_dispatch: last,
    });
  } catch (err) {
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

async function handleSchedule(request, env) {
  let body = {};
  try {
    body = await request.json();
  } catch (err) {
    body = {};
  }

  const minutes = clampInt(body.minutes, 1, 1440, 20);
  try {
    await setVariable(env, "WASHCALL_SCHEDULE_MINUTES", String(minutes));
    await setVariable(env, "WASHCALL_LAST_AUTO_DISPATCH", new Date().toISOString());
    return jsonResponse({
      ok: true,
      message: "Auto interval changed to " + minutes + " minute(s).",
      minutes: minutes,
    });
  } catch (err) {
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

async function handleLog(request, env) {
  const config = repoConfig(env);
  const url = new URL(request.url);
  const runId = String(url.searchParams.get("run_id") || "").replace(/[^0-9]/g, "");
  if (!runId) {
    return jsonResponse({ ok: false, message: "Missing run_id." }, 400);
  }

  try {
    const token = env.GITHUB_TOKEN;
    if (!token) throw new Error("GITHUB_TOKEN secret is not set in this Worker.");
    const response = await fetch(
      "https://api.github.com/repos/" +
        config.repo +
        "/actions/runs/" +
        runId +
        "/logs",
      {
        headers: {
          Authorization: "Bearer " + token,
          Accept: "application/vnd.github+json",
          "User-Agent": "washcall-control-worker",
          "X-GitHub-Api-Version": "2022-11-28",
        },
        redirect: "follow",
      }
    );
    if (!response.ok) {
      throw new Error("GitHub log HTTP " + response.status);
    }

    const bytes = new Uint8Array(await response.arrayBuffer());
    const files = unzipSync(bytes);
    const name = Object.keys(files).find(function (key) {
      return key.endsWith(".txt");
    });
    if (!name) throw new Error("No text log found in archive.");

    const text = new TextDecoder().decode(files[name]);
    const lines = text.split(/\r?\n/).filter(Boolean).slice(-300);
    return jsonResponse({ ok: true, run_id: runId, file: name, lines: lines });
  } catch (err) {
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

function page(env) {
  const config = repoConfig(env);
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WashCall Control</title>
<style>
:root{--bg:#0a0f15;--panel:#121a24;--panel2:#0e151e;--line:#26364a;--text:#e8eef5;--muted:#8ea3b8;--cyan:#29c7c9;--green:#39d98a;--amber:#f5b942;--red:#ff6b6b}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(circle at 15% 0%,#14243a 0,var(--bg) 50%);color:var(--text);font-family:Consolas,"Courier New",monospace;min-height:100vh;padding:16px}
.wrap{max-width:780px;margin:0 auto}
header{background:linear-gradient(135deg,#14243a,#0f1823);border:1px solid var(--line);border-radius:14px;padding:18px;margin-bottom:14px}
h1{margin:0 0 6px;font-size:22px;letter-spacing:.5px}
.sub{color:var(--muted);font-size:13px;line-height:1.5}
.badge{display:inline-block;margin-top:10px;padding:5px 10px;border:1px solid #2c6b5a;border-radius:999px;color:var(--green);font-size:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:14px}
.card h2{margin:0 0 12px;font-size:15px;color:var(--cyan)}
.row{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
@media(max-width:620px){.row{grid-template-columns:1fr}}
label{display:block;color:var(--muted);font-size:12px;margin-bottom:5px}
select,input{width:100%;background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:10px;font-family:inherit;font-size:14px}
button{width:100%;margin-top:10px;padding:13px;border:0;border-radius:9px;background:var(--cyan);color:#041014;font-weight:bold;font-size:14px;cursor:pointer}
button.secondary{background:#22344a;color:var(--text)}
button.danger{background:var(--amber);color:#1a1300}
button:hover{filter:brightness(1.08)}
#msg{margin-top:12px;font-size:13px;color:var(--muted);line-height:1.5;min-height:20px}
#msg.ok{color:var(--green)}#msg.err{color:var(--red)}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line);color:var(--muted)}
a{color:#8fd3ff}
pre#terminal{background:#05090d;border:1px solid var(--line);border-radius:10px;padding:12px;height:300px;overflow:auto;font-size:12px;line-height:1.55;white-space:pre-wrap;color:#cfe3f2}
pre#terminal .ok{color:var(--green)}pre#terminal .warn{color:var(--amber)}pre#terminal .err{color:var(--red)}pre#terminal .info{color:#8fd3ff}
.termbar{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.termbar button{margin-top:0;width:auto;flex:1;min-width:120px}
.foot{color:var(--muted);font-size:12px;text-align:center;padding:10px 0 20px}
</style>
</head>
<body>
<div class="wrap">
<header>
<h1>WashCall Control</h1>
<div class="sub">Single-link online runner. Results are written to GitHub Actions artifacts. The scheduled auto below keeps the tool active 24x7, and you can change its interval.</div>
<span class="badge">TOKEN STAYS SERVER-SIDE</span>
</header>

<div class="card">
<h2>START A RUN</h2>
<div class="row">
<div><label>Mode</label><select id="mode"><option value="manual">Manual - one pass</option><option value="auto">Auto - repeat cycles</option></select></div>
<div><label>Dry run</label><select id="dry"><option value="true">true - safe test</option><option value="false">false - real reset</option></select></div>
<div><label>Max devices (0 = all)</label><input id="maxDevices" type="number" min="0" value="0"></div>
</div>
<div class="row" style="margin-top:10px">
<div><label>Duration minutes</label><input id="duration" type="number" min="0" max="18" value="18"></div>
<div><label style="display:flex;align-items:center;gap:8px"><input id="fastMode" type="checkbox" checked> Fast mode (recommended)</label></div>
<div style="display:flex;gap:10px;align-items:end">
<button id="btnStart" style="margin-top:0">START</button>
<button id="btnSafe" class="secondary" style="margin-top:0">SAFE DRY RUN</button>
<button id="btnRefresh" class="secondary" style="margin-top:0">REFRESH</button>
</div>
</div>
<div id="msg">Ready. Start with a safe dry run.</div>
</div>

<div class="card">
<h2>SCHEDULED AUTO · INTERVAL</h2>
<div class="sub" id="autoState">Loading auto mode...</div>
<div class="row" style="margin-top:10px">
<div>
<label>Interval</label>
<select id="scheduleSelect">
<option value="5">5 minutes</option>
<option value="10">10 minutes</option>
<option value="15">15 minutes</option>
<option value="20" selected>20 minutes</option>
<option value="30">30 minutes</option>
<option value="45">45 minutes</option>
<option value="60">1 hour</option>
<option value="120">2 hours</option>
<option value="custom">Custom</option>
</select>
</div>
<div><label>Custom minutes (1-1440)</label><input id="scheduleCustom" type="number" min="1" max="1440" value="20"></div>
<div style="display:flex;align-items:end"><button id="btnSaveSchedule" style="margin-top:0">SAVE INTERVAL</button></div>
</div>
<div style="display:flex;gap:10px;flex-wrap:wrap">
<button id="btnAutoOff" class="secondary" style="margin-top:10px;flex:1">AUTO OFF · DRY RUN</button>
<button id="btnAutoOn" class="danger" style="margin-top:10px;flex:1">AUTO ON · REAL RESET</button>
</div>
<div class="sub" id="scheduleState" style="margin-top:8px">Loading schedule...</div>
</div>

<div class="card">
<h2>LATEST RUNS</h2>
<table>
<thead><tr><th>Status</th><th>Mode / Result</th><th>Time</th><th>Link</th></tr></thead>
<tbody id="runs"><tr><td colspan="4">Loading...</td></tr></tbody>
</table>
</div>

<div class="card">
<h2>TERMINAL</h2>
<div class="termbar">
<button id="btnLoadLog" class="secondary">LOAD RUN LOG</button>
<button id="btnClearTerm" class="secondary">CLEAR</button>
</div>
<pre id="terminal">[ready] WashCall control terminal initialized.
[type] Use SAFE DRY RUN first, then START with dry_run=false.</pre>
</div>

<div class="card">
<h2>QUICK LINKS</h2>
<div class="row">
<a href="https://github.com/${config.repo}/actions"><button class="secondary" style="margin-top:0">OPEN RUNS + ARTIFACTS</button></a>
<a href="https://github.com/${config.repo}/settings/variables/actions"><button class="secondary" style="margin-top:0">AUTO MODE SWITCH</button></a>
</div>
</div>

<div class="foot">WashCall Device Reset Tool · powered by GitHub Actions</div>
</div>

<script>
var msg = document.getElementById("msg");
var terminal = document.getElementById("terminal");
var latestRunId = "";
var lastRunKey = "";
function setMsg(text, kind){ msg.textContent=text; msg.className=kind||""; }
function stamp(){ return new Date().toLocaleTimeString("en-GB",{hour12:false}); }
function termLog(text, kind){
  var line = document.createElement("span");
  if(kind) line.className = kind;
  line.textContent = "[" + stamp() + "] " + text + "\\n";
  terminal.appendChild(line);
  terminal.scrollTop = terminal.scrollHeight;
}

function collect(safe){
  return {
    mode: document.getElementById("mode").value,
    dry_run: safe ? "true" : document.getElementById("dry").value,
    max_devices: document.getElementById("maxDevices").value,
    duration_minutes: document.getElementById("duration").value,
    speed: document.getElementById("fastMode").checked ? "fast" : "normal"
  };
}

async function start(safe){
  var payload = collect(safe);
  setMsg("Starting run...", "");
  termLog("DISPATCH mode=" + payload.mode + " dry_run=" + payload.dry_run + " max_devices=" + payload.max_devices + " speed=" + payload.speed, "info");
  try{
    var res = await fetch("/api/start",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    var data = await res.json();
    if(!res.ok || !data.ok){
      setMsg("ERROR: "+data.message, "err");
      termLog("DISPATCH_FAILED " + data.message, "err");
      return;
    }
    setMsg("STARTED · mode="+data.mode+" · dry_run="+data.dry_run+" · max_devices="+data.max_devices+" · speed="+data.speed+". Refreshing status...", "ok");
    termLog("DISPATCH_OK run queued on GitHub Actions speed=" + data.speed, "ok");
    setTimeout(refresh, 2500);
  }catch(err){
    setMsg("ERROR: "+err.message, "err");
    termLog("DISPATCH_ERROR " + err.message, "err");
  }
}

async function refresh(){
  try{
    var res = await fetch("/api/status",{cache:"no-store"});
    var data = await res.json();
    if(!res.ok || !data.ok){ setMsg("STATUS ERROR: "+data.message, "err"); return; }
    var body = document.getElementById("runs");
    if(!data.runs.length){ body.innerHTML="<tr><td colspan='4'>No runs yet.</td></tr>"; return; }
    body.innerHTML = data.runs.map(function(r){
      var status = r.status + (r.conclusion ? " / "+r.conclusion : "");
      return "<tr><td>"+status+"</td><td>"+(r.title||"")+"</td><td>"+r.created_at+"</td><td><a href='"+r.url+"' target='_blank' rel='noopener'>open</a></td></tr>";
    }).join("");

    var top = data.runs[0];
    latestRunId = String(top.id);
    var key = top.id + "|" + top.status + "|" + (top.conclusion || "");
    if(key !== lastRunKey){
      lastRunKey = key;
      termLog("RUN #" + top.id + " " + top.status + (top.conclusion ? " / " + top.conclusion : ""), top.conclusion === "success" ? "ok" : "info");
    }
  }catch(err){ setMsg("STATUS ERROR: "+err.message, "err"); }
}

var currentMinutes = 20;

async function loadSchedule(){
  try{
    var res = await fetch("/api/schedule",{cache:"no-store"});
    var data = await res.json();
    if(!res.ok || !data.ok){ document.getElementById("autoState").textContent="Auto status unavailable."; return; }
    currentMinutes = Number(data.minutes);
    document.getElementById("scheduleSelect").value = String(currentMinutes);
    if(document.getElementById("scheduleSelect").value === ""){
      document.getElementById("scheduleSelect").value = "custom";
      document.getElementById("scheduleCustom").value = String(currentMinutes);
    }
    document.getElementById("autoState").textContent = data.dry_run === "true"
      ? "Current: DRY RUN every " + currentMinutes + " minute(s) (safe)."
      : "Current: REAL RESET every " + currentMinutes + " minute(s) (live).";
    document.getElementById("scheduleState").textContent = data.last_dispatch
      ? "Last scheduled dispatch: " + data.last_dispatch
      : "Last scheduled dispatch: none yet. The Worker checks every minute.";
    termLog("SCHEDULE interval=" + currentMinutes + "m dry_run=" + data.dry_run, "info");
  }catch(err){
    document.getElementById("autoState").textContent="Auto status unavailable.";
    termLog("SCHEDULE_STATUS_ERROR " + err.message, "err");
  }
}

async function autoMode(value){
  if(value === "false" && !confirm("Turn on REAL RESET every " + currentMinutes + " minute(s)? This will change live device states.")) return;
  setMsg("Updating scheduled auto mode...", "");
  termLog("AUTO_MODE_SET dry_run=" + value, "info");
  try{
    var res = await fetch("/api/auto",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({dry_run:value})});
    var data = await res.json();
    if(!res.ok || !data.ok){ setMsg("ERROR: "+data.message, "err"); termLog("AUTO_MODE_FAILED " + data.message, "err"); return; }
    setMsg("AUTO UPDATED · "+data.message, "ok");
    termLog("AUTO_MODE_OK " + data.message, "ok");
    loadSchedule();
  }catch(err){
    setMsg("ERROR: "+err.message, "err");
    termLog("AUTO_MODE_ERROR " + err.message, "err");
  }
}

async function saveSchedule(){
  var choice = document.getElementById("scheduleSelect").value;
  var minutes = choice === "custom"
    ? Number(document.getElementById("scheduleCustom").value)
    : Number(choice);
  if(!Number.isFinite(minutes) || minutes < 1 || minutes > 1440){
    setMsg("ERROR: minutes must be between 1 and 1440.", "err");
    termLog("SCHEDULE_INVALID " + minutes, "err");
    return;
  }
  setMsg("Saving interval...", "");
  termLog("SCHEDULE_SET minutes=" + minutes, "info");
  try{
    var res = await fetch("/api/schedule",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({minutes:minutes})});
    var data = await res.json();
    if(!res.ok || !data.ok){ setMsg("ERROR: "+data.message, "err"); termLog("SCHEDULE_FAILED " + data.message, "err"); return; }
    setMsg("INTERVAL SAVED · "+data.message, "ok");
    termLog("SCHEDULE_OK " + data.message, "ok");
    loadSchedule();
  }catch(err){
    setMsg("ERROR: "+err.message, "err");
    termLog("SCHEDULE_ERROR " + err.message, "err");
  }
}

async function loadLog(){
  if(!latestRunId){ setMsg("No run selected yet. Refresh first.", "err"); return; }
  setMsg("Loading log for run #" + latestRunId + "...", "");
  termLog("LOG_LOAD run=" + latestRunId, "info");
  try{
    var res = await fetch("/api/log?run_id=" + latestRunId,{cache:"no-store"});
    var data = await res.json();
    if(!res.ok || !data.ok){ setMsg("ERROR: "+data.message, "err"); termLog("LOG_FAILED " + data.message, "err"); return; }
    var lines = data.lines.slice(-150);
    for(var i=0; i<lines.length; i++){
      var kind = /ERROR|FAILED|Traceback/i.test(lines[i]) ? "err" : (/WARN/i.test(lines[i]) ? "warn" : "");
      termLog(lines[i], kind);
    }
    setMsg("LOG LOADED · " + data.file + " (" + lines.length + " lines).", "ok");
  }catch(err){
    setMsg("ERROR: "+err.message, "err");
    termLog("LOG_ERROR " + err.message, "err");
  }
}

document.getElementById("btnStart").onclick=function(){start(false)};
document.getElementById("btnSafe").onclick=function(){start(true)};
document.getElementById("btnRefresh").onclick=refresh;
document.getElementById("btnAutoOff").onclick=function(){autoMode("true")};
document.getElementById("btnAutoOn").onclick=function(){autoMode("false")};
document.getElementById("btnSaveSchedule").onclick=saveSchedule;
document.getElementById("btnLoadLog").onclick=loadLog;
document.getElementById("btnClearTerm").onclick=function(){ terminal.textContent=""; };
document.getElementById("scheduleSelect").onchange=function(){
  if(this.value === "custom") document.getElementById("scheduleCustom").focus();
};
refresh();
loadSchedule();
setInterval(refresh, 15000);
setInterval(loadSchedule, 60000);
</script>
</body>
</html>`;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/api/health") {
      return jsonResponse({ ok: true });
    }
    if (url.pathname === "/api/start" && request.method === "POST") {
      return handleStart(request, env);
    }
    if (url.pathname === "/api/status") {
      return handleStatus(env);
    }
    if (url.pathname === "/api/auto" && request.method === "POST") {
      return handleAuto(request, env);
    }
    if (url.pathname === "/api/auto") {
      return handleAutoStatus(env);
    }
    if (url.pathname === "/api/schedule" && request.method === "POST") {
      return handleSchedule(request, env);
    }
    if (url.pathname === "/api/schedule") {
      return handleScheduleStatus(env);
    }
    if (url.pathname === "/api/log") {
      return handleLog(request, env);
    }
    if (url.pathname === "/" || url.pathname === "/index.html") {
      return htmlResponse(page(env));
    }
    return new Response("Not found", { status: 404 });
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(handleScheduled(env));
  },
};
