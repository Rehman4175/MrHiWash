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

function classifyRun(run, hint) {
  const title = String(run.display_title || "");
  if (/^count\b/i.test(title)) return "count";
  if (/^(manual|auto)\b/i.test(title)) return "reset";
  const hintMs = hint && hint.at ? new Date(hint.at).getTime() : Number.NaN;
  const created = new Date(run.created_at).getTime();
  if (
    !Number.isNaN(hintMs) &&
    !Number.isNaN(created) &&
    Math.abs(created - hintMs) < 60000
  ) {
    return hint.kind === "count" ? "count" : "reset";
  }
  return "reset";
}

async function readDispatchHint(env) {
  try {
    const value = await getVariable(env, "WASHCALL_LAST_DISPATCH", "{}");
    const parsed = JSON.parse(value);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch (err) {
    return {};
  }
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

async function deleteVariable(env, name) {
  const config = repoConfig(env);
  const path = "repos/" + config.repo + "/actions/variables/" + name;
  try {
    await githubFetch(path, env, { method: "DELETE" });
  } catch (err) {
    const message = String(err.message || err);
    if (!/Not Found|404/i.test(message)) throw err;
  }
}

async function recordDispatch(env, kind) {
  try {
    await setVariable(
      env,
      "WASHCALL_LAST_DISPATCH",
      JSON.stringify({ kind: kind, at: new Date().toISOString() })
    );
  } catch (err) {
    console.error("DISPATCH_HINT_FAILED " + String(err.message || err));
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

  const stamp = now.toISOString();
  try {
    await setVariable(env, "WASHCALL_LAST_AUTO_DISPATCH", stamp);
    await recordDispatch(env, "reset");
    await dispatchWorkflow(env, {
      mode: "manual",
      dry_run: dryRun,
      duration_minutes: "18",
      max_devices: "0",
      speed: "fast",
    });
    console.log("SCHEDULED_DISPATCH_OK dry_run=" + dryRun + " interval=" + minutes);
  } catch (err) {
    console.error("SCHEDULED_DISPATCH_FAILED " + String(err.message || err));
  }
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
    const runsData = await githubFetch(
      "repos/" +
        config.repo +
        "/actions/workflows/" +
        config.workflow +
        "/runs?per_page=10",
      env
    );
    // Only an explicitly named reset run blocks a new reset. A count job or a
    // run whose display title has not been populated yet must never block it;
    // GitHub's per-mode concurrency queue already prevents duplicate resets.
    const active = (runsData.workflow_runs || []).find(function (run) {
      if (!/^(queued|in_progress|waiting)$/.test(run.status)) return false;
      return /^(manual|auto)\b/i.test(String(run.display_title || ""));
    });
    if (active) {
      return jsonResponse(
        {
          ok: false,
          message:
            "A GitHub run is already active (#" +
            active.id +
            "). Wait for it to finish or press STOP / CANCEL.",
          run_id: active.id,
        },
        409
      );
    }

    await recordDispatch(env, "reset");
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
    const hint = await readDispatchHint(env);
    const runs = (data.workflow_runs || []).map(function (run) {
      const title = String(run.display_title || "");
      const kind = classifyRun(run, hint);
      return {
        id: run.id,
        status: run.status,
        conclusion: run.conclusion,
        title: title,
        kind: kind,
        created_at: run.created_at,
        url: run.html_url,
      };
    });
    const isActive = function (run) {
      return /^(queued|in_progress|waiting)$/.test(run.status);
    };
    const activeReset = runs.find(function (run) {
      return run.kind === "reset" && isActive(run);
    });
    const activeCount = runs.find(function (run) {
      return run.kind === "count" && isActive(run);
    });
    return jsonResponse({
      ok: true,
      runs: runs,
      active_reset: activeReset ? activeReset.id : null,
      active_count: activeCount ? activeCount.id : null,
    });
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

async function fetchRunLogLines(env, runId) {
  const config = repoConfig(env);
  const token = env.GITHUB_TOKEN;
  if (!token) throw new Error("GITHUB_TOKEN secret is not set in this Worker.");
  const response = await fetch(
    "https://api.github.com/repos/" + config.repo + "/actions/runs/" + runId + "/logs",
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
  if (!response.ok) throw new Error("GitHub log HTTP " + response.status);
  const bytes = new Uint8Array(await response.arrayBuffer());
  const files = unzipSync(bytes);
  const name = Object.keys(files).find(function (key) {
    return key.endsWith(".txt");
  });
  if (!name) throw new Error("No text log found in archive.");
  return new TextDecoder().decode(files[name]).split(/\r?\n/).filter(Boolean);
}

function cleanLogLines(lines) {
  const allowed = [
    /CONFIG_READY /,
    /RUN_CONFIG /,
    /RUN_LOG_FILE /,
    /ENTRY_RECORD /,
    /Speed profile:/,
    /Mode: /,
    /Browser view:/,
    /DRY RUN is ON/,
    /STATUS /,
    /STATS /,
    /RECORD #\d+/,
    /FAULTED_COUNT/,
    /COUNT_MODE_DONE/,
    /HEADLESS_RUN_DONE/,
    /FINAL SUMMARY \|/,
    /No entries failed/,
    /No further page found/,
    /Next page: \d+/,
    /Page \d+: \d+ device/,
    /Search complete/,
    /Chrome ready/,
    /Signing in/,
    /Login successful/,
    /Opening login page/,
    /Selecting country flag/,
    /Selected flag/,
    /Login payload user prepared/,
    /Applying state filter/,
    /Opening Device Management page/,
    /State dropdown set/,
    /Clicking Search/,
    /Reading live Faulted count/,
    /Opening dashboard for live Faulted count/,
    /Finished\./,
    /LIVE_COUNT_UNAVAILABLE/,
    /\bERROR\b/,
    /\bWARN\b/,
  ];
  const excluded = [
    /##\[/,
    /\[command\]/,
    /WASHCALL_(PHONE|PASSWORD|TOKEN)/,
    /DeprecationWarning/i,
    /Node\.js \d+ is deprecated/i,
    /^shell:/i,
    /^env:/i,
    /pythonLocation|PKG_CONFIG_PATH|Python[23]?_ROOT_DIR|LD_LIBRARY_PATH/i,
    /Post job cleanup|Cleaning up orphan processes|Temporarily overriding HOME/i,
    /safe\.directory|submodule foreach|git config|extraheader|remote\.origin\.url/i,
    /artifact|upload-artifact/i,
    /retention-days|compression-level|if-no-files-found|include-hidden-files/i,
    /Successfully installed|Requirement already satisfied/i,
    /CONFIG_READY dry_run=%s/,
  ];
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    let line = String(lines[i])
      .replace(/\x1b\[[0-9;]*m/g, "")
      .replace(
        /^\d{4}-\d{2}-\d{2}T(\d{2}:\d{2}:\d{2})(?:\.\d+)?Z?\s*(?:\[\d{2}:\d{2}:\d{2}\]\s*)?/,
        "[$1] "
      )
      .trim();
    if (!line) continue;
    if (excluded.some(function (re) { return re.test(line); })) continue;
    if (!allowed.some(function (re) { return re.test(line); })) continue;
    out.push(line);
  }
  return out;
}

function parseCountLines(lines) {
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i];
    const match = line.match(/FAULTED_COUNT\s+(\d+)/);
    if (!match) continue;
    const info = { count: Number(match[1]) };
    const pairs = {
      total: /total=(\d+)/,
      running: /running=(\d+)/,
      free: /free=(\d+)/,
      offline: /offline=(\d+)/,
      online: /online=(\d+)/,
    };
    Object.keys(pairs).forEach(function (key) {
      const found = line.match(pairs[key]);
      if (found) info[key] = Number(found[1]);
    });
    const source = line.match(/source=(\S+)/);
    info.source = source ? source[1] : "log";
    return info;
  }
  return null;
}

async function storeCountInfo(env, info, runId) {
  await setVariable(env, "WASHCALL_FAULTED_COUNT", String(info.count));
  await setVariable(env, "WASHCALL_COUNT_INFO", JSON.stringify(info));
  await setVariable(env, "WASHCALL_COUNT_UPDATED", new Date().toISOString());
  if (runId) await setVariable(env, "WASHCALL_COUNT_RUN_ID", String(runId));
}

async function syncPendingCount(env) {
  const started = await getVariable(env, "WASHCALL_COUNT_STARTED", "");
  if (!started) return false;
  const config = repoConfig(env);
  let data = {};
  try {
    data = await githubFetch(
      "repos/" + config.repo + "/actions/workflows/" + config.workflow + "/runs?per_page=10",
      env
    );
  } catch (err) {
    return true;
  }
  const startedMs = new Date(started).getTime();
  const run = (data.workflow_runs || []).find(function (item) {
    const t = new Date(item.created_at).getTime();
    return !Number.isNaN(t) && !Number.isNaN(startedMs) && t >= startedMs - 5000;
  });
  if (!run || run.status !== "completed") return true;

  let lines = [];
  try {
    lines = await fetchRunLogLines(env, run.id);
  } catch (err) {
    await deleteVariable(env, "WASHCALL_COUNT_STARTED");
    return false;
  }
  const info = parseCountLines(lines);
  if (info) await storeCountInfo(env, info, run.id);
  await deleteVariable(env, "WASHCALL_COUNT_STARTED");
  return false;
}

async function syncCountFromLatestRun(env, force) {
  const lastSync = await getVariable(env, "WASHCALL_COUNT_LAST_SYNC", "");
  const lastSyncMs = lastSync ? new Date(lastSync).getTime() : Number.NaN;
  if (
    !force &&
    !Number.isNaN(lastSyncMs) &&
    Date.now() - lastSyncMs < 10000
  ) {
    return false;
  }
  await setVariable(env, "WASHCALL_COUNT_LAST_SYNC", new Date().toISOString());

  const config = repoConfig(env);
  let data = {};
  try {
    data = await githubFetch(
      "repos/" + config.repo + "/actions/workflows/" + config.workflow + "/runs?per_page=10",
      env
    );
  } catch (err) {
    return false;
  }
  const run = (data.workflow_runs || [])[0];
  if (!run) return false;

  const storedRun = await getVariable(env, "WASHCALL_COUNT_RUN_ID", "");
  const storedCount = await getVariable(env, "WASHCALL_FAULTED_COUNT", "");
  if (run.status === "completed" && String(run.id) === storedRun && storedCount) return false;

  let lines = [];
  try {
    lines = await fetchRunLogLines(env, run.id);
  } catch (err) {
    return false;
  }
  const info = parseCountLines(lines);
  if (!info) return false;
  if (String(info.count) === storedCount && String(run.id) === storedRun) return false;
  await storeCountInfo(env, info, run.id);
  return true;
}

async function handleCount(request, env) {
  try {
    const pending = await syncPendingCount(env);
    const syncRequested =
      new URL(request.url).searchParams.get("sync") === "1";
    await syncCountFromLatestRun(env, syncRequested);
    const countText = await getVariable(env, "WASHCALL_FAULTED_COUNT", "");
    const infoText = await getVariable(env, "WASHCALL_COUNT_INFO", "{}");
    const updated = await getVariable(env, "WASHCALL_COUNT_UPDATED", "");
    let info = {};
    try {
      info = JSON.parse(infoText);
    } catch (err) {
      info = {};
    }
    return jsonResponse({
      ok: true,
      count: countText ? Number(countText) : null,
      total: info.total ?? null,
      running: info.running ?? null,
      free: info.free ?? null,
      offline: info.offline ?? null,
      online: info.online ?? null,
      source: info.source || "",
      updated_at: updated || null,
      pending: pending,
    });
  } catch (err) {
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

async function handleCountDispatch(env) {
  const existing = await getVariable(env, "WASHCALL_COUNT_STARTED", "");
  if (existing) {
    const existingMs = new Date(existing).getTime();
    if (!Number.isNaN(existingMs) && Date.now() - existingMs < 5 * 60000) {
      return jsonResponse({
        ok: true,
        pending: true,
        message: "A live Faulted count refresh is already running.",
      });
    }
    await deleteVariable(env, "WASHCALL_COUNT_STARTED");
  }

  const started = new Date(Date.now() - 3000).toISOString();
  try {
    await setVariable(env, "WASHCALL_COUNT_STARTED", started);
    await recordDispatch(env, "count");
    await dispatchWorkflow(env, {
      mode: "count",
      dry_run: "true",
      duration_minutes: "0",
      max_devices: "0",
      speed: "fast",
    });
    return jsonResponse({ ok: true, message: "Live Faulted count refresh started." });
  } catch (err) {
    try {
      await deleteVariable(env, "WASHCALL_COUNT_STARTED");
    } catch (ignored) {}
    return jsonResponse({ ok: false, message: String(err.message || err) }, 502);
  }
}

async function handleScheduledCount(env) {
  try {
    try {
      await syncCountFromLatestRun(env, false);
    } catch (err) {
      console.error("COUNT_SYNC_FAILED " + String(err.message || err));
    }

    const last = await getVariable(env, "WASHCALL_LAST_COUNT_REFRESH", "");
    const lastMs = last ? new Date(last).getTime() : Number.NaN;
    if (!Number.isNaN(lastMs) && Date.now() - lastMs < 60000) return;

    await setVariable(env, "WASHCALL_LAST_COUNT_REFRESH", new Date().toISOString());
    try {
      const response = await handleCountDispatch(env);
      const data = await response.json();
      if (!data.ok) throw new Error(data.message);
      console.log("SCHEDULED_COUNT_REFRESH_OK");
    } catch (err) {
      try {
        await deleteVariable(env, "WASHCALL_LAST_COUNT_REFRESH");
      } catch (ignored) {}
      console.error(
        "SCHEDULED_COUNT_REFRESH_FAILED " + String(err.message || err)
      );
    }
  } catch (err) {
    console.error("SCHEDULED_COUNT_ERROR " + String(err.message || err));
  }
}

async function handleLog(request, env) {
  const url = new URL(request.url);
  const runId = String(url.searchParams.get("run_id") || "").replace(/[^0-9]/g, "");
  if (!runId) {
    return jsonResponse({ ok: false, message: "Missing run_id." }, 400);
  }
  try {
    const lines = cleanLogLines(await fetchRunLogLines(env, runId));
    return jsonResponse({
      ok: true,
      run_id: runId,
      file: "run-log.txt",
      lines: lines.slice(-300),
    });
  } catch (err) {
    const message = String(err.message || err);
    if (/HTTP 404|HTTP 409|Not Found|not available|No text log/i.test(message)) {
      return jsonResponse({
        ok: true,
        run_id: runId,
        file: "run-log.txt",
        lines: [],
        pending: true,
      });
    }
    return jsonResponse({ ok: false, message: message }, 502);
  }
}

async function handleCancel(request, env) {
  const config = repoConfig(env);
  const kind = String(new URL(request.url).searchParams.get("kind") || "all").toLowerCase();
  try {
    const data = await githubFetch(
      "repos/" + config.repo + "/actions/workflows/" + config.workflow + "/runs?per_page=10",
      env
    );
    const hint = await readDispatchHint(env);
    const runs = (data.workflow_runs || []).map(function (run) {
      return {
        id: run.id,
        status: run.status,
        kind: classifyRun(run, hint),
      };
    });
    const isActive = function (run) {
      return /^(queued|in_progress|waiting)$/.test(run.status);
    };
    let active = null;
    if (kind === "count") {
      active = runs.find(function (run) {
        return run.kind === "count" && isActive(run);
      });
    } else if (kind === "reset") {
      active = runs.find(function (run) {
        return run.kind === "reset" && isActive(run);
      });
    } else {
      active = runs.find(function (run) {
        return run.kind === "reset" && isActive(run);
      }) || runs.find(isActive);
    }
    if (!active) {
      return jsonResponse({
        ok: true,
        cancelled: false,
        message: "No active " + (kind === "all" ? "" : kind + " ") + "GitHub run to cancel.",
      });
    }
    await githubFetch(
      "repos/" + config.repo + "/actions/runs/" + active.id + "/cancel",
      env,
      { method: "POST" }
    );
    return jsonResponse({
      ok: true,
      cancelled: true,
      kind: active.kind,
      run_id: active.id,
      message: "Cancellation requested for " + active.kind + " run #" + active.id + ".",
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
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>WashCall Control - Online</title>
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
.status.ok{color:var(--green)}.status.err{color:var(--red)}
.bar{height:10px;background:var(--panel2);border:1px solid var(--line);border-radius:9px;overflow:hidden;margin:10px 0 12px}
.bar>i{display:block;height:100%;width:0%;background:var(--cyan);transition:width .3s ease}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.stat{background:var(--panel2);border:1px solid var(--line);border-radius:10px;padding:10px;text-align:center}
.stat b{display:block;font-size:18px;color:var(--text)}
.stat span{font-size:11px;color:var(--muted)}
.countline{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
.countline b{font-size:42px;line-height:1;color:var(--amber)}
.countline span{font-size:13px;color:var(--muted)}
.countmeta{display:flex;gap:12px;flex-wrap:wrap;margin-top:8px;font-size:11px;color:var(--muted)}
.countmeta b{color:var(--text)}
.buttons{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
button{width:100%;margin-top:10px;padding:13px;border:0;border-radius:9px;background:var(--cyan);color:#041014;font-weight:bold;font-size:14px;cursor:pointer}
button.auto{background:#22344a;color:var(--text)}
button.stop{grid-column:1 / -1;background:var(--red);color:#fff}
button.secondary{background:#22344a;color:var(--text)}
button.danger{background:var(--amber);color:#1a1300}
button:hover{filter:brightness(1.08)}
button:disabled{opacity:.5;cursor:not-allowed}
details{margin-top:12px;border-top:1px solid var(--line);padding-top:10px}
summary{cursor:pointer;color:var(--cyan);font-size:13px}
label{display:block;color:var(--muted);font-size:12px;margin-bottom:5px}
select,input{width:100%;background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:10px;font-family:inherit;font-size:14px}
.grid,.row{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:10px}
.checks{display:grid;grid-template-columns:repeat(2,1fr);gap:10px;margin-top:12px}
.check{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--text)}
input[type=checkbox]{appearance:none;-webkit-appearance:none;width:22px;height:22px;border:2px solid var(--line);border-radius:5px;background:var(--panel2);position:relative;flex:0 0 auto;margin:0;padding:0}
input[type=checkbox]:checked{background:var(--cyan);border-color:var(--cyan)}
input[type=checkbox]:checked::after{content:"";position:absolute;left:6px;top:2px;width:5px;height:11px;border:solid #041014;border-width:0 2px 2px 0;transform:rotate(45deg)}
input[type=checkbox]:disabled{opacity:.45}
.logbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.logbar button{width:auto;flex:1;min-width:120px;margin-top:0}
.logbar a{color:var(--text);font-size:12px;font-weight:bold;text-decoration:none;background:#22344a;border:1px solid var(--line);padding:9px 11px;border-radius:8px}
#log,#countLog{background:#05090d;border:1px solid var(--line);border-radius:10px;padding:12px;height:300px;overflow:auto;font-family:inherit;font-size:12px;line-height:1.55;white-space:pre-wrap;word-break:break-word;color:#cfe3f2}
#log div,#countLog div{margin:0 0 2px}
.logbar button.active{background:#16404a;border-color:var(--cyan);color:var(--cyan)}
.INFO{color:#e8eef5}.OK{color:var(--green)}.WARN{color:var(--amber)}.ERROR{color:var(--red)}
table{width:100%;border-collapse:collapse;font-size:12px}
th,td{text-align:left;padding:8px 6px;border-bottom:1px solid var(--line);color:var(--muted)}
a{color:#8fd3ff}
.note{font-size:11px;color:var(--muted);margin-top:10px;line-height:1.5}
.foot{color:var(--muted);font-size:12px;text-align:center;padding:10px 0 20px}
@media(max-width:620px){.grid,.row,.checks,.buttons,.stats{grid-template-columns:1fr}button.stop{grid-column:auto}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>WashCall Control</h1>
  <div class="sub">Online GitHub Actions runner. Manual START processes all currently listed Faulted devices once, then stops. STOP cancels the GitHub job; there is no graceful in-job stop.</div>
  <span class="badge">ONLINE CONTROL · TOKEN STAYS SERVER-SIDE</span>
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
  <div class="note" id="runLine">Loading latest run...</div>
</div>

<div class="card">
  <h2>LIVE FAULTED COUNT</h2>
  <div class="countline"><b id="faultedCount">--</b><span>Faulted devices on the dashboard</span></div>
  <div class="countmeta">
    <span>All <b id="cTotal">--</b></span>
    <span>Running <b id="cRunning">--</b></span>
    <span>Free <b id="cFree">--</b></span>
    <span>Offline <b id="cOffline">--</b></span>
    <span>Online <b id="cOnline">--</b></span>
  </div>
  <div class="note" id="countTime">Loading live count...</div>
  <button class="secondary" id="btnRefreshCount">REFRESH COUNT</button>
  <div class="note">Refresh reads the dashboard with a safe count-only GitHub job. It never resets a device. The Worker also refreshes this automatically every minute. If DRY RUN is ticked, no device is reset, so this number will not fall after a run.</div>
</div>

<div class="card">
  <h2>CONTROL</h2>
  <div class="buttons">
    <button id="startBtn">START MANUAL</button>
    <button class="auto" id="autoBtn">START AUTO</button>
    <button class="stop" id="stopBtn" disabled>STOP / CANCEL</button>
  </div>
  <details>
    <summary>Run options</summary>
    <div class="grid">
      <div><label>State filter</label><input id="state" type="text" value="Faulted"></div>
      <div><label>Delay between devices (ms)</label><input id="delay" type="number" min="0" value="30"></div>
      <div><label>Retries after failure</label><input id="retry" type="number" min="0" value="2"></div>
      <div><label>Retry delay (ms)</label><input id="retryDelay" type="number" min="0" value="120"></div>
      <div><label>Summary every (entries)</label><input id="summaryEvery" type="number" min="1" value="50"></div>
      <div><label>Max devices (0 = all)</label><input id="max" type="number" min="0" value="0"></div>
      <div><label>Run duration (minutes)</label><input id="duration" type="number" min="0" max="18" value="18"></div>
      <div><label>Auto scan interval (minutes)</label><input id="autoInterval" type="number" min="0" step="0.5" value="1"></div>
      <div><label>Empty-list wait (ms)</label><input id="emptyWait" type="number" min="0" value="10000"></div>
    </div>
    <div class="checks">
      <label class="check"><input id="showBrowser" type="checkbox" disabled> Show Browser</label>
      <label class="check"><input id="dry" type="checkbox" checked> Dry run</label>
      <label class="check"><input id="fastMode" type="checkbox" checked> Fast mode</label>
      <label class="check"><input id="stopErr" type="checkbox"> Stop on repeated failure</label>
    </div>
    <div class="note">Show Browser is not available on GitHub runners. The runner always checks only Faulted devices. Max devices 0 = all currently listed Faulted devices; manual mode then stops. Only Max devices, Dry run, Fast mode, Duration and Mode are sent to GitHub; the other displayed options use the saved runner defaults.</div>
  </details>
  <div class="status" id="msg">Ready. Start with a safe dry run.</div>
</div>

<div class="card">
  <h2>SCHEDULED AUTO · INTERVAL</h2>
  <div class="sub" id="autoState">Loading auto mode...</div>
  <div class="row">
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
    <div><button id="btnSaveSchedule">SAVE INTERVAL</button></div>
  </div>
  <div class="buttons" style="grid-template-columns:1fr 1fr;margin-top:10px">
    <button id="btnAutoOff" class="auto">AUTO OFF · DRY RUN</button>
    <button id="btnAutoOn" class="danger">AUTO ON · REAL RESET</button>
  </div>
  <div class="sub" id="scheduleState" style="margin-top:8px">Loading schedule...</div>
</div>

<div class="card">
  <h2>TERMINAL</h2>
  <div class="logbar">
    <button id="btnRunTerminal" class="secondary">RUN TERMINAL</button>
    <button id="btnCountTerminal" class="secondary">COUNT TERMINAL</button>
    <button id="btnLoadLog" class="secondary">LOAD RUN LOG</button>
    <button id="btnRefresh" class="secondary">REFRESH</button>
    <button id="btnClearTerm" class="secondary">CLEAR</button>
    <a href="https://github.com/${config.repo}/actions" target="_blank" rel="noopener">OPEN RUNS + ARTIFACTS</a>
    <a href="https://github.com/${config.repo}/settings/variables/actions" target="_blank" rel="noopener">AUTO MODE SWITCH</a>
  </div>
  <div id="log"><div class="INFO">[ready] Run terminal initialized. Manual/auto runs show here.</div></div>
  <div id="countLog" style="display:none"><div class="INFO">[ready] Count terminal initialized. Count-only jobs show here.</div></div>
</div>

<div class="card">
  <h2>LATEST RUNS</h2>
  <table>
    <thead><tr><th>Status</th><th>Mode / Result</th><th>Time</th><th>Link</th></tr></thead>
    <tbody id="runs"><tr><td colspan="4">Loading...</td></tr></tbody>
  </table>
</div>

<div class="foot">WashCall Device Reset Tool · powered by GitHub Actions</div>
</div>

<script>
var msg = document.getElementById("msg");
var logEl = document.getElementById("log");
var countLogEl = document.getElementById("countLog");
var latestRunId = "";
var latestCountRunId = "";
var activeResetRunId = "";
var activeCountRunId = "";
var lastRunKey = "";
var lastLogKey = "";
var lastCountLogKey = "";
var lastScheduleKey = "";
var activeTerminal = "run";
var currentMinutes = 20;

function stamp(){ return new Date().toLocaleTimeString("en-GB",{hour12:false}); }
function setMsg(text, kind){ msg.textContent = text; msg.className = "status" + (kind ? " " + kind : ""); }
function normKind(kind){
  var k = String(kind || "INFO").toUpperCase();
  return k === "OK" || k === "WARN" || k === "ERROR" ? k : "INFO";
}
function appendTo(el, text, kind, when){
  var line = document.createElement("div");
  line.className = normKind(kind);
  line.textContent = "[" + (when || stamp()) + "] " + text;
  var nearBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 40;
  el.appendChild(line);
  if (nearBottom) el.scrollTop = el.scrollHeight;
}
function appendLog(text, kind){ appendTo(logEl, text, kind); }
function appendCountLog(text, kind){ appendTo(countLogEl, text, kind); }
function logKind(line){
  var upper = String(line).toUpperCase();
  if (upper.indexOf("ERROR") !== -1 || upper.indexOf("FAILED") !== -1 || upper.indexOf("TRACEBACK") !== -1) return "ERROR";
  if (upper.indexOf("WARN") !== -1) return "WARN";
  if (upper.indexOf("FAULTED_COUNT") !== -1 || upper.indexOf("OK") !== -1) return "OK";
  return "INFO";
}
function renderInto(el, lines, key, lastKey){
  if (key === lastKey) return lastKey;
  el.textContent = "";
  for (var i = 0; i < lines.length; i++){
    var raw = String(lines[i]);
    var timed = raw.match(/^\\[(\\d{2}:\\d{2}:\\d{2})\\]\\s*(.*)$/);
    if (timed) appendTo(el, timed[2], logKind(timed[2]), timed[1]);
    else appendTo(el, raw, logKind(raw));
  }
  return key;
}
function renderLog(lines, key){ lastLogKey = renderInto(logEl, lines, key, lastLogKey); }
function renderCountLog(lines, key){ lastCountLogKey = renderInto(countLogEl, lines, key, lastCountLogKey); }
function showTerminal(which){
  activeTerminal = which;
  var runOn = which === "run";
  logEl.style.display = runOn ? "block" : "none";
  countLogEl.style.display = runOn ? "none" : "block";
  document.getElementById("btnRunTerminal").className = runOn ? "secondary active" : "secondary";
  document.getElementById("btnCountTerminal").className = runOn ? "secondary" : "secondary active";
}
function firstNumber(text){
  var out = "";
  for (var i = 0; i < String(text).length; i++){
    var ch = String(text)[i];
    if (ch >= "0" && ch <= "9") out += ch;
    else if (out) break;
  }
  return out ? Number(out) : 0;
}
function parseStats(lines){
  var out = {processed:0, ok:0, failed:0, retries:0, skipped:0, page:1, done:0, total:1};
  for (var i = lines.length - 1; i >= 0; i--){
    var line = String(lines[i]);
    if (line.indexOf("FINAL SUMMARY") !== -1 && line.indexOf("Processed:") !== -1){
      var parts = line.split("|");
      for (var j = 0; j < parts.length; j++){
        var p = parts[j];
        if (p.indexOf("Processed:") !== -1) out.processed = firstNumber(p);
        if (p.indexOf("OK:") !== -1) out.ok = firstNumber(p);
        if (p.indexOf("Failed:") !== -1) out.failed = firstNumber(p);
        if (p.indexOf("Retries:") !== -1) out.retries = firstNumber(p);
        if (p.indexOf("Skipped:") !== -1) out.skipped = firstNumber(p);
        if (p.indexOf("Page:") !== -1) out.page = firstNumber(p);
      }
      break;
    }
  }
  for (var k = lines.length - 1; k >= 0; k--){
    var row = String(lines[k]);
    if (row.indexOf("Page ") !== -1 && row.indexOf("Recorded:") !== -1){
      var head = row.split("Page ")[1].split("|")[0].trim();
      var halves = head.split(":");
      out.page = firstNumber(halves[0]) || out.page;
      var frac = String(halves[1] || "").split("/");
      out.done = firstNumber(frac[0]);
      out.total = firstNumber(frac[1]) || 1;
      break;
    }
  }
  return out;
}
function renderStats(st){
  document.getElementById("sProcessed").textContent = st.processed;
  document.getElementById("sOk").textContent = st.ok;
  document.getElementById("sFailed").textContent = st.failed;
  document.getElementById("sRetries").textContent = st.retries;
  document.getElementById("sSkipped").textContent = st.skipped;
  document.getElementById("sPage").textContent = st.page;
  var total = Math.max(1, Number(st.total) || 1);
  document.getElementById("bar").style.width = Math.min(100, (Number(st.done || 0) / total) * 100) + "%";
}
function collect(){
  return {
    mode: "manual",
    dry_run: document.getElementById("dry").checked ? "true" : "false",
    max_devices: document.getElementById("max").value,
    duration_minutes: document.getElementById("duration").value,
    speed: document.getElementById("fastMode").checked ? "fast" : "normal"
  };
}
async function startMode(mode){
  var payload = collect();
  payload.mode = mode;
  if (mode === "auto" && payload.dry_run === "false" && !confirm("Repeat live resets every 1 minute(s) inside this GitHub run? Live device states will change. Continue?")) return;
  if (mode === "manual" && payload.dry_run === "false" && !confirm("Reset all currently listed Faulted devices once? Live device states will change. Continue?")) return;
  setMsg("Starting " + mode + " run...", "");
  appendLog("DISPATCH mode=" + mode + " dry_run=" + payload.dry_run + " max_devices=" + payload.max_devices + " speed=" + payload.speed, "INFO");
  try{
    var res = await fetch("/api/start", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    var data = await res.json();
    if (!res.ok || !data.ok){ setMsg("ERROR: " + data.message, "err"); appendLog("DISPATCH_FAILED " + data.message, "ERROR"); return; }
    setMsg("STARTED · mode=" + data.mode + " · dry_run=" + data.dry_run + " · max_devices=" + data.max_devices + " · speed=" + data.speed + ".", "ok");
    appendLog("DISPATCH_OK run queued on GitHub Actions speed=" + data.speed, "OK");
    setTimeout(refresh, 2500);
  }catch(err){
    setMsg("ERROR: " + err.message, "err");
    appendLog("DISPATCH_ERROR " + err.message, "ERROR");
  }
}
var lastCountUpdated = "";
function paintCount(data){
  document.getElementById("faultedCount").textContent = data.count === null || data.count === undefined ? "--" : data.count;
  document.getElementById("cTotal").textContent = data.total === null || data.total === undefined ? "--" : data.total;
  document.getElementById("cRunning").textContent = data.running === null || data.running === undefined ? "--" : data.running;
  document.getElementById("cFree").textContent = data.free === null || data.free === undefined ? "--" : data.free;
  document.getElementById("cOffline").textContent = data.offline === null || data.offline === undefined ? "--" : data.offline;
  document.getElementById("cOnline").textContent = data.online === null || data.online === undefined ? "--" : data.online;
  if (!data.updated_at){
    document.getElementById("countTime").textContent = data.pending ? "Counting on GitHub..." : "No count yet. Press REFRESH COUNT.";
  } else {
    document.getElementById("countTime").textContent = "Updated " + data.updated_at + (data.pending ? " · Refresh in progress..." : "");
  }
}
async function loadCount(){
  try{
    var res = await fetch("/api/count", {cache:"no-store"});
    var data = await res.json();
    if (!res.ok || !data.ok){
      document.getElementById("countTime").textContent = "Count unavailable: " + data.message;
      return {ok:false};
    }
    paintCount(data);
    if (data.updated_at && data.updated_at !== lastCountUpdated){
      lastCountUpdated = data.updated_at;
      appendCountLog("FAULTED_COUNT " + data.count + " total=" + data.total + " running=" + data.running, "OK");
    }
    return data;
  }catch(err){
    document.getElementById("countTime").textContent = "Count unavailable: " + err.message;
    return {ok:false};
  }
}
function watchCount(){
  document.getElementById("countTime").textContent = "Counting on GitHub...";
  var tries = 0;
  var timer = setInterval(async function(){
    tries += 1;
    var state = await loadCount();
    if ((state && state.ok && !state.pending && state.count !== null) || tries >= 18){
      clearInterval(timer);
      setMsg(tries >= 18 ? "Count refresh is taking longer than expected." : "Live Faulted count updated.", "ok");
    }
  }, 5000);
}
async function refreshCount(){
  setMsg("Refreshing live Faulted count...", "");
  appendCountLog("COUNT_REFRESH_REQUESTED", "INFO");
  try{
    var syncRes = await fetch("/api/count?sync=1", {cache:"no-store"});
    var syncData = await syncRes.json();
    if (syncRes.ok && syncData.ok && syncData.count !== null &&
        syncData.updated_at && syncData.updated_at !== lastCountUpdated){
      paintCount(syncData);
      lastCountUpdated = syncData.updated_at;
      appendCountLog("FAULTED_COUNT " + syncData.count + " total=" + syncData.total + " running=" + syncData.running, "OK");
      setMsg("Live Faulted count updated from the latest run.", "ok");
      return;
    }
    if (syncData && syncData.pending){
      setMsg("Count refresh is already running...", "ok");
      watchCount();
      return;
    }
    var res = await fetch("/api/count", {method:"POST"});
    var data = await res.json();
    if (!res.ok || !data.ok){ setMsg("ERROR: " + data.message, "err"); appendCountLog("COUNT_REFRESH_FAILED " + data.message, "ERROR"); return; }
    setMsg(data.message, "ok");
    watchCount();
  }catch(err){ setMsg("ERROR: " + err.message, "err"); appendCountLog("COUNT_REFRESH_ERROR " + err.message, "ERROR"); }
}
async function refresh(){
  try{
    var res = await fetch("/api/status", {cache:"no-store"});
    var data = await res.json();
    if (!res.ok || !data.ok){ setMsg("STATUS ERROR: " + data.message, "err"); return; }
    var runs = data.runs || [];
    var body = document.getElementById("runs");
    if (!runs.length){
      body.innerHTML = "<tr><td colspan='4'>No runs yet.</td></tr>";
      setMsg("No runs yet. Start with a safe dry run.", "");
      return;
    }
    body.innerHTML = runs.map(function(r){
      var status = r.status + (r.conclusion ? " / " + r.conclusion : "");
      return "<tr><td>" + status + "</td><td>" + (r.title || "") + "</td><td>" + r.created_at + "</td><td><a href='" + r.url + "' target='_blank' rel='noopener'>open</a></td></tr>";
    }).join("");

    var resetRuns = runs.filter(function(r){ return r.kind !== "count"; });
    var countRuns = runs.filter(function(r){ return r.kind === "count"; });
    var topReset = resetRuns[0] || null;
    var topCount = countRuns[0] || null;
    var top = topReset || topCount;
    latestRunId = topReset ? String(topReset.id) : "";
    latestCountRunId = topCount ? String(topCount.id) : "";
    activeResetRunId = data.active_reset ? String(data.active_reset) : "";
    activeCountRunId = data.active_count ? String(data.active_count) : "";

    var active = Boolean(activeResetRunId);
    var key = top.id + "|" + top.status + "|" + (top.conclusion || "");
    var label = topReset ? "Run" : "Count run";
    document.getElementById("status").textContent = label + " #" + top.id + " · " + top.status + (top.conclusion ? " / " + top.conclusion : "");
    document.getElementById("runLine").textContent = "Started " + top.created_at + " · " + (active ? "Reset run active." : (activeCountRunId ? "Count job active; reset controls stay available." : "No reset run active."));
    document.getElementById("startBtn").disabled = active;
    document.getElementById("autoBtn").disabled = active;
    document.getElementById("stopBtn").disabled = !(active || activeCountRunId);
    if (key !== lastRunKey){
      lastRunKey = key;
      appendLog(label.toUpperCase() + " #" + top.id + " " + top.status + (top.conclusion ? " / " + top.conclusion : ""), top.conclusion === "success" ? "OK" : "INFO");
    }
    setMsg(label + " #" + top.id + " · " + top.status + (top.conclusion ? " / " + top.conclusion : "") + ".", active ? "" : "ok");

    if (latestRunId){
      try{
        var logRes = await fetch("/api/log?run_id=" + latestRunId, {cache:"no-store"});
        var logData = await logRes.json();
        if (logRes.ok && logData.ok){
          renderLog(logData.lines, latestRunId + "|" + topReset.status + "|" + (topReset.conclusion || ""));
          renderStats(parseStats(logData.lines));
        }
      }catch(err){}
    }
    if (latestCountRunId && (activeTerminal === "count" || latestCountRunId !== lastCountLogKey.split("|")[0])){
      try{
        var countLogRes = await fetch("/api/log?run_id=" + latestCountRunId, {cache:"no-store"});
        var countLogData = await countLogRes.json();
        if (countLogRes.ok && countLogData.ok){
          renderCountLog(countLogData.lines, latestCountRunId + "|" + topCount.status + "|" + (topCount.conclusion || ""));
        }
      }catch(err){}
    }
  }catch(err){ setMsg("STATUS ERROR: " + err.message, "err"); }
}
async function cancelRun(){
  var kind = activeResetRunId ? "reset" : (activeCountRunId ? "count" : "all");
  setMsg("Cancelling active " + (kind === "all" ? "" : kind + " ") + "GitHub run...", "");
  appendLog("CANCEL_REQUESTED kind=" + kind, "WARN");
  try{
    var res = await fetch("/api/cancel?kind=" + kind, {method:"POST"});
    var data = await res.json();
    if (!res.ok || !data.ok){ setMsg("ERROR: " + data.message, "err"); appendLog("CANCEL_FAILED " + data.message, "ERROR"); return; }
    setMsg(data.message, "ok");
    appendLog("CANCEL_RESULT " + data.message, "WARN");
    setTimeout(refresh, 2500);
  }catch(err){ setMsg("ERROR: " + err.message, "err"); appendLog("CANCEL_ERROR " + err.message, "ERROR"); }
}
async function loadSchedule(){
  try{
    var res = await fetch("/api/schedule", {cache:"no-store"});
    var data = await res.json();
    if (!res.ok || !data.ok){ document.getElementById("autoState").textContent = "Auto status unavailable."; return; }
    currentMinutes = Number(data.minutes);
    document.getElementById("scheduleSelect").value = String(currentMinutes);
    if (document.getElementById("scheduleSelect").value === ""){
      document.getElementById("scheduleSelect").value = "custom";
      document.getElementById("scheduleCustom").value = String(currentMinutes);
    }
    document.getElementById("autoState").textContent = data.dry_run === "true"
      ? "Current: DRY RUN every " + currentMinutes + " minute(s) (safe)."
      : "Current: REAL RESET every " + currentMinutes + " minute(s) (live).";
    document.getElementById("scheduleState").textContent = data.last_dispatch
      ? "Last scheduled dispatch: " + data.last_dispatch
      : "Last scheduled dispatch: none yet. The Worker checks every minute.";
    var scheduleKey = currentMinutes + "|" + data.dry_run;
    if (scheduleKey !== lastScheduleKey){
      lastScheduleKey = scheduleKey;
      appendLog("SCHEDULE interval=" + currentMinutes + "m dry_run=" + data.dry_run, "INFO");
    }
  }catch(err){
    document.getElementById("autoState").textContent = "Auto status unavailable.";
    appendLog("SCHEDULE_STATUS_ERROR " + err.message, "ERROR");
  }
}
async function autoMode(value){
  if (value === "false" && !confirm("Turn on REAL RESET every " + currentMinutes + " minute(s)? This will change live device states.")) return;
  setMsg("Updating scheduled auto mode...", "");
  appendLog("AUTO_MODE_SET dry_run=" + value, "INFO");
  try{
    var res = await fetch("/api/auto", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({dry_run:value})});
    var data = await res.json();
    if (!res.ok || !data.ok){ setMsg("ERROR: " + data.message, "err"); appendLog("AUTO_MODE_FAILED " + data.message, "ERROR"); return; }
    setMsg("AUTO UPDATED · " + data.message, "ok");
    appendLog("AUTO_MODE_OK " + data.message, "OK");
    loadSchedule();
  }catch(err){ setMsg("ERROR: " + err.message, "err"); appendLog("AUTO_MODE_ERROR " + err.message, "ERROR"); }
}
async function saveSchedule(){
  var choice = document.getElementById("scheduleSelect").value;
  var minutes = choice === "custom" ? Number(document.getElementById("scheduleCustom").value) : Number(choice);
  if (!Number.isFinite(minutes) || minutes < 1 || minutes > 1440){
    setMsg("ERROR: minutes must be between 1 and 1440.", "err");
    appendLog("SCHEDULE_INVALID " + minutes, "ERROR");
    return;
  }
  setMsg("Saving interval...", "");
  appendLog("SCHEDULE_SET minutes=" + minutes, "INFO");
  try{
    var res = await fetch("/api/schedule", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({minutes:minutes})});
    var data = await res.json();
    if (!res.ok || !data.ok){ setMsg("ERROR: " + data.message, "err"); appendLog("SCHEDULE_FAILED " + data.message, "ERROR"); return; }
    setMsg("INTERVAL SAVED · " + data.message, "ok");
    appendLog("SCHEDULE_OK " + data.message, "OK");
    loadSchedule();
  }catch(err){ setMsg("ERROR: " + err.message, "err"); appendLog("SCHEDULE_ERROR " + err.message, "ERROR"); }
}
async function loadLog(){
  var isCount = activeTerminal === "count";
  var runId = isCount ? latestCountRunId : latestRunId;
  if (!runId){ setMsg("No " + (isCount ? "count" : "reset") + " run selected yet. Refresh first.", "err"); return; }
  setMsg("Loading " + (isCount ? "count" : "reset") + " log for run #" + runId + "...", "");
  appendLog("LOG_LOAD kind=" + (isCount ? "count" : "reset") + " run=" + runId, "INFO");
  try{
    var res = await fetch("/api/log?run_id=" + runId, {cache:"no-store"});
    var data = await res.json();
    if (!res.ok || !data.ok){ setMsg("ERROR: " + data.message, "err"); appendLog("LOG_FAILED " + data.message, "ERROR"); return; }
    var lines = data.lines.slice(-150);
    if (isCount) renderCountLog(lines, "count|" + runId + "|" + Date.now());
    else { renderLog(lines, "reset|" + runId + "|" + Date.now()); renderStats(parseStats(data.lines)); }
    setMsg("LOG LOADED · " + data.file + " (" + lines.length + " lines).", "ok");
  }catch(err){ setMsg("ERROR: " + err.message, "err"); appendLog("LOG_ERROR " + err.message, "ERROR"); }
}
document.getElementById("startBtn").onclick = function(){ startMode("manual"); };
document.getElementById("autoBtn").onclick = function(){ startMode("auto"); };
document.getElementById("stopBtn").onclick = cancelRun;
document.getElementById("btnRefresh").onclick = function(){ refresh(); loadCount(); };
document.getElementById("btnRefreshCount").onclick = refreshCount;
document.getElementById("btnAutoOff").onclick = function(){ autoMode("true"); };
document.getElementById("btnAutoOn").onclick = function(){ autoMode("false"); };
document.getElementById("btnSaveSchedule").onclick = saveSchedule;
document.getElementById("btnLoadLog").onclick = loadLog;
document.getElementById("btnRunTerminal").onclick = function(){ showTerminal("run"); };
document.getElementById("btnCountTerminal").onclick = function(){ showTerminal("count"); refresh(); };
document.getElementById("btnClearTerm").onclick = function(){
  if (activeTerminal === "count"){ countLogEl.textContent = ""; lastCountLogKey = ""; }
  else { logEl.textContent = ""; lastLogKey = ""; }
};
document.getElementById("scheduleSelect").onchange = function(){
  if (this.value === "custom") document.getElementById("scheduleCustom").focus();
};
refresh();
loadSchedule();
loadCount();
setInterval(refresh, 10000);
setInterval(loadSchedule, 60000);
setInterval(loadCount, 10000);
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
    if (url.pathname === "/api/cancel" && request.method === "POST") {
      return handleCancel(request, env);
    }
    if (url.pathname === "/api/count" && request.method === "POST") {
      return handleCountDispatch(env);
    }
    if (url.pathname === "/api/count") {
      return handleCount(request, env);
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
    if (url.pathname === "/favicon.ico") {
      return new Response(null, { status: 204 });
    }
    return new Response("Not found", { status: 404 });
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(handleScheduled(env));
    ctx.waitUntil(handleScheduledCount(env));
  },
};
