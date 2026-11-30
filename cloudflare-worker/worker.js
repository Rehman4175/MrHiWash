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
  const config = repoConfig(env);

  try {
    await githubFetch(
      "repos/" + config.repo + "/actions/workflows/" + config.workflow + "/dispatches",
      env,
      {
        method: "POST",
        body: {
          ref: config.ref,
          inputs: {
            mode: mode,
            dry_run: String(dryRun),
            duration_minutes: String(durationMinutes),
            max_devices: String(maxDevices),
          },
        },
      }
    );

    return jsonResponse({
      ok: true,
      message: "Run started.",
      mode: mode,
      dry_run: dryRun,
      max_devices: maxDevices,
      duration_minutes: durationMinutes,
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
  const config = repoConfig(env);
  const path = "repos/" + config.repo + "/actions/variables/WASHCALL_DRY_RUN";

  try {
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
        body: { name: "WASHCALL_DRY_RUN", value: dryRun },
      });
    } else {
      await githubFetch("repos/" + config.repo + "/actions/variables", env, {
        method: "POST",
        body: { name: "WASHCALL_DRY_RUN", value: dryRun },
      });
    }

    return jsonResponse({
      ok: true,
      message:
        dryRun === "true"
          ? "20-minute auto is now DRY RUN only."
          : "20-minute auto is now REAL RESET every 20 minutes.",
      dry_run: dryRun,
    });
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
.foot{color:var(--muted);font-size:12px;text-align:center;padding:10px 0 20px}
</style>
</head>
<body>
<div class="wrap">
<header>
<h1>WashCall Control</h1>
<div class="sub">Single-link online runner. Results are written to GitHub Actions artifacts. A 20-minute schedule keeps the tool active 24x7.</div>
<span class="badge">TOKEN STAYS SERVER-SIDE</span>
</header>

<div class="card">
<h2>START A RUN</h2>
<div class="row">
<div><label>Mode</label><select id="mode"><option value="manual">Manual - one pass</option><option value="auto">Auto - repeat cycles</option></select></div>
<div><label>Dry run</label><select id="dry"><option value="true">true - safe test</option><option value="false">false - real reset</option></select></div>
<div><label>Max devices</label><input id="maxDevices" type="number" min="0" value="1"></div>
</div>
<div class="row" style="margin-top:10px">
<div><label>Duration minutes</label><input id="duration" type="number" min="0" max="18" value="18"></div>
<div style="grid-column:span 2;display:flex;gap:10px;align-items:end">
<button id="btnStart" style="margin-top:0">START</button>
<button id="btnSafe" class="secondary" style="margin-top:0">SAFE DRY RUN</button>
<button id="btnRefresh" class="secondary" style="margin-top:0">REFRESH</button>
</div>
</div>
<div id="msg">Ready. Start with a safe dry run.</div>
</div>

<div class="card">
<h2>20-MINUTE AUTO</h2>
<div class="sub" id="autoState">Loading auto mode...</div>
<div style="display:flex;gap:10px;flex-wrap:wrap">
<button id="btnAutoOff" class="secondary" style="margin-top:10px;flex:1">AUTO OFF · DRY RUN</button>
<button id="btnAutoOn" class="danger" style="margin-top:10px;flex:1">AUTO ON · REAL RESET</button>
</div>
</div>

<div class="card">
<h2>LATEST RUNS</h2>
<table>
<thead><tr><th>Status</th><th>Mode / Result</th><th>Time</th><th>Link</th></tr></thead>
<tbody id="runs"><tr><td colspan="4">Loading...</td></tr></tbody>
</table>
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
function setMsg(text, kind){ msg.textContent=text; msg.className=kind||""; }

function collect(safe){
  return {
    mode: document.getElementById("mode").value,
    dry_run: safe ? "true" : document.getElementById("dry").value,
    max_devices: document.getElementById("maxDevices").value,
    duration_minutes: document.getElementById("duration").value
  };
}

async function start(safe){
  setMsg("Starting run...", "");
  try{
    var res = await fetch("/api/start",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(collect(safe))});
    var data = await res.json();
    if(!res.ok || !data.ok){ setMsg("ERROR: "+data.message, "err"); return; }
    setMsg("STARTED · mode="+data.mode+" · dry_run="+data.dry_run+" · max_devices="+data.max_devices+". Refreshing status...", "ok");
    setTimeout(refresh, 2500);
  }catch(err){ setMsg("ERROR: "+err.message, "err"); }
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
  }catch(err){ setMsg("STATUS ERROR: "+err.message, "err"); }
}

async function loadAuto(){
  try{
    var res = await fetch("/api/auto",{cache:"no-store"});
    var data = await res.json();
    if(!res.ok || !data.ok){ document.getElementById("autoState").textContent="Auto status unavailable."; return; }
    document.getElementById("autoState").textContent = data.dry_run === "true"
      ? "Current: DRY RUN every 20 minutes (safe)."
      : "Current: REAL RESET every 20 minutes (live).";
  }catch(err){ document.getElementById("autoState").textContent="Auto status unavailable."; }
}

async function autoMode(value){
  if(value === "false" && !confirm("Turn on REAL RESET every 20 minutes? This will change live device states.")) return;
  setMsg("Updating 20-minute auto mode...", "");
  try{
    var res = await fetch("/api/auto",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({dry_run:value})});
    var data = await res.json();
    if(!res.ok || !data.ok){ setMsg("ERROR: "+data.message, "err"); return; }
    setMsg("AUTO UPDATED · "+data.message, "ok");
    loadAuto();
  }catch(err){ setMsg("ERROR: "+err.message, "err"); }
}

document.getElementById("btnStart").onclick=function(){start(false)};
document.getElementById("btnSafe").onclick=function(){start(true)};
document.getElementById("btnRefresh").onclick=refresh;
document.getElementById("btnAutoOff").onclick=function(){autoMode("true")};
document.getElementById("btnAutoOn").onclick=function(){autoMode("false")};
refresh();
loadAuto();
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
    if (url.pathname === "/" || url.pathname === "/index.html") {
      return htmlResponse(page(env));
    }
    return new Response("Not found", { status: 404 });
  },
};
