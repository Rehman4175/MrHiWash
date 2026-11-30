"""
WashCall Device Reset Tool - Web Remote
=======================================

Small dependency-free web server that lets a phone (or any browser) control the
same Selenium automation engine used by washcall_reset_tool.py.

Run on the computer/server where Chrome and this folder live:

    python web_app.py

Then open the URL printed in the console on the phone. For use from outside the
LAN, run this on an always-on VPS and put it behind HTTPS (see SERVER_SETUP.txt).

The phone is only a remote control. The actual Chrome/Selenium work happens on
this machine, so this laptop can be switched off only when the web app runs on a
separate always-on server.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import sys
import threading
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import washcall_reset_tool as core


OPTION_KEYS = (
    "state_filter",
    "show_browser",
    "fast_mode",
    "delay_ms",
    "retry_count",
    "retry_delay_ms",
    "summary_every",
    "max_devices",
    "auto_interval_minutes",
    "empty_wait_ms",
    "stop_on_error",
    "dry_run",
)

INT_KEYS = (
    "delay_ms",
    "retry_count",
    "retry_delay_ms",
    "summary_every",
    "max_devices",
    "empty_wait_ms",
)

FLOAT_KEYS = ("auto_interval_minutes",)

BOOL_KEYS = ("show_browser", "fast_mode", "stop_on_error", "dry_run")


def ensure_token(cfg: dict) -> tuple[dict, str]:
    token = str(cfg.get("web_token", "") or "").strip()
    if not token:
        token = secrets.token_hex(4)  # 8 characters: easy to type on a phone
        cfg["web_token"] = token
        core.save_config(cfg)
    return cfg, token


def lan_ips() -> list[str]:
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.gethostbyname_ex(socket.gethostname())[2]:
            if info not in ips and not info.startswith("127."):
                ips.append(info)
    except Exception:
        pass
    return ips or ["127.0.0.1"]


def normalize_options(raw: dict) -> dict:
    cfg = core.load_config()
    raw = raw if isinstance(raw, dict) else {}

    if "state_filter" in raw:
        cfg["state_filter"] = str(raw.get("state_filter") or "").strip() or "Faulted"

    for key in INT_KEYS:
        if key in raw:
            try:
                cfg[key] = int(raw.get(key) or 0)
            except (TypeError, ValueError):
                pass
            if key == "summary_every":
                cfg[key] = max(1, int(cfg.get(key) or 50))
            else:
                cfg[key] = max(0, int(cfg.get(key) or 0))

    for key in FLOAT_KEYS:
        if key in raw:
            try:
                cfg[key] = round(max(0.0, float(raw.get(key) or 0)), 3)
            except (TypeError, ValueError):
                pass

    for key in BOOL_KEYS:
        if key in raw:
            cfg[key] = core.as_bool(raw.get(key))

    return cfg


class WebState:
    """Thread-safe bridge between the Selenium worker and HTTP handlers."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.events: deque[dict] = deque(maxlen=1000)
        self.logs: deque[str] = deque(maxlen=400)
        self.next_id = 1
        self.running = False
        self.mode = "manual"
        self.status = "Ready. Run a dry test first."
        self.stats = {
            "processed": 0,
            "ok": 0,
            "failed": 0,
            "retries": 0,
            "skipped": 0,
            "page": 1,
        }
        self.progress = {"done": 0, "total": 1, "mode": "determinate"}
        self.status_text = self.status
        self.record_path = ""
        self.log_path = ""
        self.error = ""
        self.worker = None
        self.thread = None
        self.stop_event = None

    # ------------------------------------------------------------- events
    def emit(self, kind, data=None, level=None) -> None:
        with self.lock:
            event = {
                "id": self.next_id,
                "kind": str(kind),
                "data": data,
                "level": str(level or "INFO"),
            }
            self.next_id += 1
            self.events.append(event)

            if kind == "LOG":
                self.logs.append(str(data))
            elif kind == "STATUS":
                self.status = str(data)
            elif kind == "STATS":
                self.stats = dict(data or {})
            elif kind == "PROGRESS":
                data = data or {}
                self.progress["done"] = int(data.get("page_done", 0))
                self.progress["total"] = max(1, int(data.get("page_total", 1)))
            elif kind == "PAGE_TOTAL":
                self.progress["total"] = max(1, int(data or 1))
                self.progress["done"] = 0
            elif kind == "LOGFILE":
                self.log_path = str(data)
            elif kind == "RECORDFILE":
                self.record_path = str(data)
            elif kind == "ERROR":
                self.error = str(data)
            elif kind == "DONE":
                self.running = False
                self.worker = None

    # -------------------------------------------------------------- actions
    def start(self, raw_options: dict) -> tuple[bool, str]:
        with self.lock:
            if self.running:
                return False, "A task is already running."

        cfg = normalize_options(raw_options)
        core.save_config(cfg)
        requested_mode = str(raw_options.get("mode", "manual") or "manual").lower()
        auto = requested_mode in ("auto", "automatic", "loop")

        with self.lock:
            self.cfg = cfg
            self.running = True
            self.mode = "auto" if auto else "manual"
            self.status = "Starting..."
            self.error = ""
            self.record_path = ""
            self.log_path = ""
            self.stats = {
                "processed": 0,
                "ok": 0,
                "failed": 0,
                "retries": 0,
                "skipped": 0,
                "page": 1,
            }
            self.progress = {"done": 0, "total": 1, "mode": "determinate"}
            self.logs.clear()
            self.logs.append(
                "[%s] Web remote: %s mode requested."
                % (datetime.now().strftime("%H:%M:%S"), self.mode)
            )
            self.stop_event = threading.Event()
            self.worker = core.ResetAutomation(cfg, self.emit, self.stop_event)
            worker = self.worker
            self.thread = threading.Thread(
                target=self._run, args=(worker, auto), daemon=True
            )
            self.thread.start()
        return True, "Started in %s mode." % ("automatic" if auto else "manual")

    def _run(self, worker, auto: bool = False) -> None:
        try:
            worker.run(auto=auto)
        except Exception as exc:  # defensive fallback
            self.emit("ERROR", str(exc), "ERROR")
            self.emit("DONE")
        finally:
            with self.lock:
                self.running = False

    def stop(self) -> tuple[bool, str]:
        with self.lock:
            if not self.running or self.stop_event is None:
                return False, "No active task to stop."
            self.stop_event.set()
            return True, "STOP requested. Current device will finish safely."

    def save_options(self, raw_options: dict) -> tuple[bool, str]:
        cfg = normalize_options(raw_options)
        core.save_config(cfg)
        with self.lock:
            self.cfg = cfg
        return True, "Options saved."

    # -------------------------------------------------------------- snapshot
    def snapshot(self, after: int = 0) -> dict:
        with self.lock:
            try:
                after = int(after or 0)
            except (TypeError, ValueError):
                after = 0
            fresh = [event for event in self.events if event["id"] > after]
            options = {key: self.cfg.get(key) for key in OPTION_KEYS}
            return {
                "running": self.running,
                "mode": self.mode,
                "status": self.status,
                "stats": dict(self.stats),
                "progress": dict(self.progress),
                "events": fresh,
                "latest_id": self.next_id - 1,
                "record_path": os.path.basename(self.record_path) if self.record_path else "",
                "log_path": os.path.basename(self.log_path) if self.log_path else "",
                "error": self.error,
                "options": options,
                "server_time": datetime.now().strftime("%H:%M:%S"),
            }


HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>WashCall Control - Local</title>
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
.status{font-size:14px;color:var(--text);min-height:22px;line-height:1.5}
.bar{height:10px;background:var(--panel2);border:1px solid var(--line);border-radius:9px;overflow:hidden;margin:10px 0 12px}
.bar>i{display:block;height:100%;width:0%;background:var(--cyan);transition:width .3s ease}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.stat{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:10px;text-align:center}
.stat b{display:block;font-size:18px;color:var(--text)}
.stat span{font-size:11px;color:var(--muted)}
.buttons{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
button{width:100%;margin-top:10px;padding:13px;border:0;border-radius:9px;background:var(--cyan);color:#041014;font-weight:bold;font-size:14px;cursor:pointer}
button.auto{background:#22344a;color:var(--text)}
button.stop{grid-column:1 / -1;background:var(--red);color:#fff}
button:hover{filter:brightness(1.08)}
button:disabled{opacity:.5;cursor:not-allowed}
details{margin-top:12px;border-top:1px solid var(--line);padding-top:10px}
summary{cursor:pointer;color:var(--cyan);font-size:13px}
label{display:block;color:var(--muted);font-size:12px;margin-bottom:5px}
select,input{width:100%;background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:10px;font-family:inherit;font-size:14px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:10px}
.checks{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin-top:12px}
.check{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text)}
input[type=checkbox]{appearance:none;-webkit-appearance:none;width:22px;height:22px;border:2px solid var(--line);border-radius:5px;background:var(--panel2);position:relative;flex:0 0 auto;margin:0;padding:0}
input[type=checkbox]:checked{background:var(--cyan);border-color:var(--cyan)}
input[type=checkbox]:checked::after{content:"";position:absolute;left:6px;top:2px;width:5px;height:11px;border:solid #041014;border-width:0 2px 2px 0;transform:rotate(45deg)}
.logbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.logbar a{color:var(--text);font-size:12px;font-weight:bold;text-decoration:none;background:#22344a;border:1px solid var(--line);padding:9px 11px;border-radius:8px}
#log{background:#05090d;border:1px solid var(--line);border-radius:10px;padding:12px;height:300px;overflow:auto;font-family:inherit;font-size:12px;line-height:1.55;white-space:pre-wrap;word-break:break-word;color:#cfe3f2}
#log div{margin:0 0 2px}
.INFO{color:#e8eef5}.STEP{color:#7ab8ff}.OK{color:var(--green)}.WARN{color:var(--amber)}.ERROR{color:var(--red)}.DEBUG{color:#9aa8b8}
#toast{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);background:var(--panel);border:1px solid var(--line);color:var(--text);padding:10px 16px;border-radius:10px;font-size:13px;opacity:0;pointer-events:none;transition:opacity .2s;z-index:10}
#toast.show{opacity:1}
.note{font-size:11px;color:var(--muted);margin-top:10px;line-height:1.5}
.foot{color:var(--muted);font-size:12px;text-align:center;padding:10px 0 20px}
@media(max-width:620px){.grid,.checks,.buttons,.stats{grid-template-columns:1fr}button.stop{grid-column:auto}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>WashCall Control</h1>
  <div class="sub">Local web remote running on this machine. Manual START processes all currently listed Faulted devices once, then stops.</div>
  <span class="badge">LOCAL CONTROL · TOKEN LOCKED</span>
</header>

<div class="card">
  <h2>LIVE STATUS</h2>
  <div class="status" id="status">Connecting...</div>
  <div class="bar"><i id="bar"></i></div>
  <div class="stats">
    <div class="stat"><b id="sProcessed">0</b><span>Processed</span></div>
    <div class="stat"><b id="sOk">0</b><span>OK</span></div>
    <div class="stat"><b id="sFailed">0</b><span>Failed</span></div>
    <div class="stat"><b id="sRetries">0</b><span>Retries</span></div>
    <div class="stat"><b id="sSkipped">0</b><span>Skipped</span></div>
    <div class="stat"><b id="sPage">1</b><span>Page</span></div>
  </div>
</div>

<div class="card">
  <h2>CONTROL</h2>
  <div class="buttons">
    <button class="start" id="startBtn">START MANUAL</button>
    <button class="auto" id="autoBtn">START AUTO</button>
    <button class="stop" id="stopBtn">STOP</button>
  </div>
  <details>
    <summary>Run options</summary>
    <div class="grid">
      <div><label>State filter</label><input id="state" type="text"></div>
      <div><label>Delay between devices (ms)</label><input id="delay" type="number" min="0"></div>
      <div><label>Retries after failure</label><input id="retry" type="number" min="0"></div>
      <div><label>Retry delay (ms)</label><input id="retryDelay" type="number" min="0"></div>
      <div><label>Summary every (entries)</label><input id="summaryEvery" type="number" min="1"></div>
      <div><label>Max devices (0 = all)</label><input id="max" type="number" min="0"></div>
      <div><label>Auto scan interval (minutes)</label><input id="autoInterval" type="number" min="0" step="0.5"></div>
      <div><label>Empty-list wait (ms)</label><input id="emptyWait" type="number" min="0"></div>
    </div>
    <div class="checks">
      <label class="check"><input id="showBrowser" type="checkbox"> Show Browser</label>
      <label class="check"><input id="dry" type="checkbox"> Dry run</label>
      <label class="check"><input id="fastMode" type="checkbox"> Fast mode</label>
      <label class="check"><input id="stopErr" type="checkbox"> Stop on repeated failure</label>
    </div>
    <div class="note">Show Browser off = hidden background. Fast mode shortens waits without changing the safety checks. Max devices 0 = all Faulted devices; manual mode then stops.</div>
  </details>
  <div class="note">Credentials stay on the server in config.json and are never sent to the phone.</div>
</div>

<div class="card">
  <h2>TERMINAL</h2>
  <div class="logbar">
    <a id="recordLink" href="#" download style="display:none">Download entry record (CSV)</a>
    <a id="logLink" href="#" download style="display:none">Download run log</a>
  </div>
  <div id="log"></div>
</div>
<div class="foot">WashCall Device Reset Tool · local web remote</div>
</div>
<div id="toast"></div>
<script>
const TOKEN = "__TOKEN__";
const $ = (id) => document.getElementById(id);
let after = 0;
let initialized = false;

function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toast.t);
  toast.t = setTimeout(() => el.classList.remove('show'), 2600);
}

async function api(path, options) {
  const sep = path.includes('?') ? '&' : '?';
  const url = path + sep + 'token=' + encodeURIComponent(TOKEN);
  const res = await fetch(url, options);
  if (!res.ok) throw new Error('HTTP ' + res.status);
  return res.json();
}

function appendLog(text, level) {
  const log = $('log');
  const nearBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 40;
  const line = document.createElement('div');
  line.className = (level || 'INFO').toUpperCase();
  line.textContent = text;
  log.appendChild(line);
  if (nearBottom) log.scrollTop = log.scrollHeight;
}

function applyOptions(o) {
  $('state').value = o.state_filter || 'Faulted';
  $('delay').value = o.delay_ms ?? 30;
  $('retry').value = o.retry_count ?? 2;
  $('retryDelay').value = o.retry_delay_ms ?? 120;
  $('summaryEvery').value = o.summary_every ?? 50;
  $('max').value = o.max_devices ?? 0;
  $('autoInterval').value = o.auto_interval_minutes ?? 1;
  $('emptyWait').value = o.empty_wait_ms ?? 10000;
  $('showBrowser').checked = !!o.show_browser;
  $('dry').checked = !!o.dry_run;
  $('fastMode').checked = o.fast_mode !== false;
  $('stopErr').checked = !!o.stop_on_error;
}

function collectOptions() {
  return {
    state_filter: $('state').value,
    delay_ms: $('delay').value,
    retry_count: $('retry').value,
    retry_delay_ms: $('retryDelay').value,
    summary_every: $('summaryEvery').value,
    max_devices: $('max').value,
    auto_interval_minutes: $('autoInterval').value,
    empty_wait_ms: $('emptyWait').value,
    show_browser: $('showBrowser').checked,
    dry_run: $('dry').checked,
    fast_mode: $('fastMode').checked,
    stop_on_error: $('stopErr').checked
  };
}

function render(s) {
  $('status').textContent = s.status || '';
  const st = s.stats || {};
  $('sProcessed').textContent = st.processed ?? 0;
  $('sOk').textContent = st.ok ?? 0;
  $('sFailed').textContent = st.failed ?? 0;
  $('sRetries').textContent = st.retries ?? 0;
  $('sSkipped').textContent = st.skipped ?? 0;
  $('sPage').textContent = st.page ?? 1;

  const p = s.progress || {done:0,total:1};
  const total = Math.max(1, Number(p.total) || 1);
  $('bar').style.width = Math.min(100, (Number(p.done || 0) / total) * 100) + '%';

  $('startBtn').disabled = !!s.running;
  $('autoBtn').disabled = !!s.running;
  $('stopBtn').disabled = false;

  if (!initialized && !s.running) { applyOptions(s.options || {}); initialized = true; }

  const suffix = 'token=' + encodeURIComponent(TOKEN);
  if (s.record_path) {
    $('recordLink').style.display = 'inline-block';
    $('recordLink').href = '/download?kind=record&name=' + encodeURIComponent(s.record_path) + '&' + suffix;
  }
  if (s.log_path) {
    $('logLink').style.display = 'inline-block';
    $('logLink').href = '/download?kind=log&name=' + encodeURIComponent(s.log_path) + '&' + suffix;
  }
  if (s.error && !s.running) toast(s.error);

  for (const e of (s.events || [])) {
    after = Math.max(after, Number(e.id) || 0);
    if (e.kind === 'LOG') appendLog(String(e.data), e.level);
  }
}

async function poll() {
  try {
    const s = await api('/state?after=' + after);
    render(s);
  } catch (err) {
    $('status').textContent = 'Connection lost: ' + err.message;
  }
  setTimeout(poll, 600);
}

async function startMode(mode) {
  const opt = collectOptions();
  const state = opt.state_filter || 'Faulted';
  if (!opt.dry_run) {
    const msg = mode === 'auto'
      ? 'REPEAT the reset cycle for "' + state + '" every ' + (opt.auto_interval_minutes || 0) + ' minute(s) until you press STOP. Continue?'
      : 'Reset all currently listed "' + state + '" devices once, then stop? A dry run is recommended first.';
    if (!confirm(msg)) return;
  }
  try {
    const r = await api('/start', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify(Object.assign({mode: mode}, opt))
    });
    toast(r.message || (r.ok ? 'Started.' : 'Could not start.'));
    initialized = false;
  } catch (err) { toast('Start failed: ' + err.message); }
}

$('startBtn').onclick = () => startMode('manual');
$('autoBtn').onclick = () => startMode('auto');

$('stopBtn').onclick = async () => {
  try {
    const r = await api('/stop', {method:'POST'});
    toast(r.message || (r.ok ? 'STOP requested.' : 'No active task.'));
  } catch (err) { toast('Stop failed: ' + err.message); }
};

poll();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "WashCallWebRemote/1.0"

    def log_message(self, fmt, *args):  # keep the console clean
        return

    # ------------------------------------------------------------- helpers
    def _query(self) -> dict:
        return parse_qs(urlparse(self.path).query)

    def _authorized(self) -> bool:
        token = self._query().get("token", [""])[0]
        return bool(token) and secrets.compare_digest(token, TOKEN)

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code: int = 200) -> None:
        self._send(
            code,
            json.dumps(obj, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _deny(self) -> None:
        self._json({"ok": False, "error": "Invalid access token."}, 401)

    def _body_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    # ---------------------------------------------------------------- GET
    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        if not self._authorized():
            self._deny()
            return

        if path in ("/", ""):
            html = HTML.replace("__TOKEN__", TOKEN)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path == "/state":
            after = self._query().get("after", ["0"])[0]
            self._json(STATE.snapshot(after))
            return

        if path == "/health":
            self._json({"ok": True, "time": datetime.now().isoformat(timespec="seconds")})
            return

        if path == "/download":
            self._download()
            return

        self._json({"ok": False, "error": "Not found."}, 404)

    def _download(self) -> None:
        query = self._query()
        kind = query.get("kind", [""])[0]
        name = os.path.basename(unquote(query.get("name", [""])[0]))
        if kind == "record":
            folder = core.LOG_DIR
            prefix = "entries_"
        elif kind == "log":
            folder = core.LOG_DIR
            prefix = "run_"
        else:
            self._json({"ok": False, "error": "Unknown download type."}, 400)
            return

        if not name.startswith(prefix) or not name.endswith((".csv", ".log")):
            self._json({"ok": False, "error": "Invalid file name."}, 400)
            return

        path = os.path.join(folder, name)
        if not os.path.isfile(path) or not os.path.abspath(path).startswith(
            os.path.abspath(folder) + os.sep
        ):
            self._json({"ok": False, "error": "File not found."}, 404)
            return

        try:
            with open(path, "rb") as fh:
                body = fh.read()
        except Exception as exc:
            self._json({"ok": False, "error": str(exc)}, 500)
            return
        ctype = "text/csv; charset=utf-8" if name.endswith(".csv") else "text/plain; charset=utf-8"
        self._send(200, body, ctype)

    # --------------------------------------------------------------- POST
    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not self._authorized():
            self._deny()
            return

        if path == "/start":
            ok, message = STATE.start(self._body_json())
            self._json({"ok": ok, "message": message}, 200 if ok else 409)
            return

        if path == "/stop":
            ok, message = STATE.stop()
            self._json({"ok": ok, "message": message}, 200 if ok else 409)
            return

        if path == "/options":
            ok, message = STATE.save_options(self._body_json())
            self._json({"ok": ok, "message": message})
            return

        self._json({"ok": False, "error": "Not found."}, 404)


CONFIG = core.load_config()
CONFIG, TOKEN = ensure_token(CONFIG)
STATE = WebState(CONFIG)


def main() -> None:
    try:
        port = int(CONFIG.get("web_port", 8765) or 8765)
    except (TypeError, ValueError):
        port = 8765

    print("=" * 68)
    print("WashCall Device Reset Tool - Web Remote")
    print("=" * 68)
    print("Access URL (this computer): http://127.0.0.1:%d/?token=%s" % (port, TOKEN))
    for ip in lan_ips():
        print("Access URL (phone / remote): http://%s:%d/?token=%s" % (ip, port, TOKEN))
    print("Access token: %s" % TOKEN)
    print("Chrome must be installed here. Show Browser off = hidden background mode.")
    print("Press Ctrl+C to stop this web server.")
    print("=" * 68)

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nWeb remote stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
