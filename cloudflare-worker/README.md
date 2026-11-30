WashCall Control Worker
=======================

Live URL: https://washcall-control.washcall.workers.dev

This is the single public link. It opens like a small version of the Python tool:

  START            Manual one-pass run or repeat cycles inside one run.
                   FAST MODE is ticked by default and passes speed=fast to the
                   workflow, shortening waits without changing safety checks.
  SAFE DRY RUN     Starts with dry_run=true regardless of the dropdown.
  REFRESH          Shows the latest GitHub Actions runs.
  TERMINAL         Dark console panel with timestamped control events.
  LOAD RUN LOG     Appends the latest real GitHub Actions log into the terminal.
  AUTO OFF         Sets WASHCALL_DRY_RUN=true; scheduled runs only list devices.
  AUTO ON          Sets WASHCALL_DRY_RUN=false; scheduled runs reset live.
  SAVE INTERVAL    5, 10, 15, 20, 30, 45, 60, 120 minutes or custom 1-1440.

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
