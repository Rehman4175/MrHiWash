WashCall Control Worker
=======================

Live URL: https://washcall-control.washcall.workers.dev

This is the single public link. It uses the same dark layout as the local web
remote:

  LIVE STATUS      Latest GitHub run, progress bar and parsed run counters.
  LIVE FAULTED COUNT  Dashboard Faulted count with All/Running/Free/Offline/Online.
                   REFRESH COUNT first reads the latest run log; if there is no
                   fresh count it runs a safe count-only job, never a reset.
  START MANUAL     One pass over all currently listed Faulted devices, then stop.
                   Refuses to start while another non-count run is active.
  START AUTO       Repeat cycles inside one GitHub job until STOP / CANCEL.
  STOP / CANCEL    Cancels the active GitHub job. GitHub cannot stop gracefully.
  DRY RUN          Ticked by default. Untick only for a live reset run.
  FAST MODE        Ticked by default; passes speed=fast to the workflow.
  REFRESH          Reloads run status and the latest terminal log.
  TERMINAL         Two separate dark panels: RUN TERMINAL for manual/auto runs
                   and COUNT TERMINAL for count-only jobs. Neither overwrites
                   the other. GitHub setup/cleanup noise is filtered out, and
                   original run timestamps are kept on each log line.
  LOAD RUN LOG     Reloads the real GitHub Actions log into the active terminal.
  AUTO OFF         Sets WASHCALL_DRY_RUN=true; scheduled runs only list devices.
  AUTO ON          Sets WASHCALL_DRY_RUN=false; scheduled runs reset live.
  SAVE INTERVAL    5, 10, 15, 20, 30, 45, 60, 120 minutes or custom 1-1440.

Max devices defaults to 0, which means all Faulted devices. The GitHub runner
always filters to Faulted devices only.

GitHub Actions uses a separate concurrency group for each mode (count, manual,
auto). A count job therefore never queues behind or cancels a manual/auto run,
and a reset run never blocks a count job. Jobs of the same mode are serialized
so the same kind of work cannot overlap itself.

LIVE COUNT
----------
REFRESH COUNT dispatches the workflow with mode=count. That job only logs in,
opens the dashboard and records `FAULTED_COUNT ...` in its log; it never clicks
Reset Device State. Normal manual/auto runs also write `FAULTED_COUNT ...` before
and after each cycle, so the page updates while devices are being reset. The
Worker reads the newest run log and stores the latest count in repository
variables:

  WASHCALL_FAULTED_COUNT           latest Faulted number
  WASHCALL_COUNT_INFO              JSON with total/running/free/offline/online
  WASHCALL_COUNT_UPDATED           ISO timestamp of the last successful count
  WASHCALL_COUNT_RUN_ID            GitHub run that supplied the latest count
  WASHCALL_COUNT_STARTED           set while a count job is being refreshed
  WASHCALL_LAST_COUNT_REFRESH      cron throttle (10 minutes)

The Worker cron also refreshes the count every 10 minutes automatically.

The GitHub token stays inside Cloudflare as a Worker Secret; it is never exposed
to the browser. The GitHub Actions workflow does the actual reset work.

SCHEDULING
----------
The Worker cron runs every minute and reads two repository variables:
  WASHCALL_SCHEDULE_MINUTES      chosen interval, default 20
  WASHCALL_LAST_AUTO_DISPATCH    ISO timestamp of the last scheduled dispatch

It dispatches only when the interval has elapsed. Changing the interval resets
the countdown from that moment. The GitHub Actions `schedule:` block was removed
so there is no duplicate run.

FILES
-----
  worker.js                  Worker UI, API, cron handler and log reader
  wrangler.toml              Worker config with the every-minute cron trigger
  package.json               fflate dependency for unzipping GitHub logs
  deploy_from_git_token.py   Uploads the cached GitHub token and deploys
  _endpoint_test.mjs         Local mock test (no real network calls)

ONE-TIME SETUP
--------------
1. Cloudflare login once:

     cmd /c "npx.cmd wrangler login"

2. Compile check:

     python deploy_from_git_token.py --check

3. Set the GitHub token as a Worker Secret and deploy:

     python deploy_from_git_token.py

   The script reads the token cached by Git Credential Manager and never prints
   it. The cached token needs `repo` and `workflow` scopes.

If you prefer a Cloudflare API token, set CLOUDFLARE_API_TOKEN and
CLOUDFLARE_ACCOUNT_ID before running step 3.

SECURITY
--------
Anyone with the Worker URL can start runs and switch AUTO ON. Keep it private.
The AUTO ON button asks for confirmation in the browser. If you want a PIN code
on the page, add a Worker Secret named APP_PIN and ask for the check to be added.
