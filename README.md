# WashCall Device Reset Tool

## Single online link (open this on phone or PC)

**https://washcall-control.washcall.workers.dev**

This page opens the tool directly. Use `START MANUAL` for one pass over all
Faulted devices, `START AUTO` for repeat cycles, and `STOP / CANCEL` to cancel an
active GitHub job. `LIVE FAULTED COUNT` shows the dashboard count and updates
during runs; `REFRESH COUNT` runs a safe count-only job and never resets a
device. `START MANUAL` is refused while another run is active, and
`AUTO ON` / `AUTO OFF` control scheduled auto. The interval is changeable on the page (default 20
minutes, up to 1 hour or more). `DRY RUN` and `FAST MODE` are ticked by default.
No laptop or separate app is needed. The GitHub token stays server-side in the
Cloudflare Worker.

Selenium-based tool for the MrHiWash / Haier WashCall platform. It signs in,
filters devices by state (default: `Faulted`) and resets each matching device:

`Reset Device State` → `Save Changes` → confirm `Whether to Confirm reset`

Every processed device gets one CSV row. Re-seen devices update the same row.
Progress summaries are printed every 50 entries and a detailed final summary is
written at the end of each run.

## Two ways to use it

### 1. Windows desktop / phone web remote
See [README.txt](README.txt), [INSTALL.txt](INSTALL.txt) and
[SERVER_SETUP.txt](SERVER_SETUP.txt).

```bat
run.bat          :: desktop GUI
start_web.bat    :: phone web remote on the local network
```

### 2. GitHub Actions online (manual + scheduled auto)
See [GITHUB_ACTIONS.txt](GITHUB_ACTIONS.txt) for full setup.

- `workflow_dispatch` → **Run workflow** for a manual one-pass run.
- Cloudflare Worker cron → scheduled runs at the interval chosen on the control
  page (default 20 minutes). The Worker checks every minute and dispatches only
  when the interval has elapsed.
- `headless_runner.py` runs the same engine without Tkinter. `mode=count` only
  reads the dashboard count and is used by the `REFRESH COUNT` button.

This repository is public so GitHub's standard Linux runners are free.
`config.json` is never committed. The workflow creates it from encrypted
repository Secrets at run time.

## Required GitHub Secrets

| Secret | Value |
|---|---|
| `WASHCALL_PHONE` | 10-digit phone / user ID |
| `WASHCALL_PASSWORD` | account password |

Optional:

| Secret / Variable | Purpose |
|---|---|
| `WASHCALL_WEB_TOKEN` | only if `web_app.py` is also used |
| `WASHCALL_DRY_RUN` | repository Variable: `true` (safe default) or `false` for real resets |
| `WASHCALL_AUTO_INTERVAL_MINUTES` | repository Variable for `mode=auto` inside a run |

## Safety

- Start with `dry_run=true` and `max_devices=1`.
- GitHub jobs are limited to 6 hours; this workflow uses a 19-minute timeout to
  fit the shortest scheduled interval.
- There is no live STOP button on GitHub. Cancel the run in the Actions tab.
- Logs and `logs/entries_*.csv` are attached to every run as artifacts.
- Keep `config.json` private. It is excluded by `.gitignore`.

## Main files

- `washcall_reset_tool.py` — desktop GUI and engine
- `headless_runner.py` — GUI-free CLI runner
- `web_app.py` — phone web remote
- `.github/workflows/washcall.yml` — manual workflow used by the scheduler
- `GITHUB_ACTIONS.txt` — complete online setup guide
