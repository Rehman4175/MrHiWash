WashCall Device Reset Tool - Usage (English)
=============================================

What it does
------------
1. Signs in to the MrHiWash / Haier WashCall platform. The India flag (+0091) is
   selected automatically.
2. Opens Device Management > Administrator Manage.
3. Selects the configured state (default: Faulted) and clicks Search.
4. For every matching row it performs:
       Reset Device State -> Save Changes -> confirm "Whether to Confirm reset"
5. Processes all rows on the current page, then every following page that has data.
   If a page is empty (Total 0 items), pagination stops immediately.
6. Automatically retries failed devices. Each device gets ONE CSV row; if it is
   seen again it is updated in the same row, not duplicated. Progress summary is
   printed every 50 new entries and a detailed final summary at the end.
7. Stops safely if Chrome or the Selenium driver is closed unexpectedly.
8. START MANUAL performs one pass. START AUTO repeats the full search/reset
   cycle until STOP is pressed. When no devices are found it waits 60 seconds,
   then performs a fresh login/search instead of clicking through empty pages.
   Chrome stays hidden in the background by default. Tick "Show Browser" only
   when you want to watch the Chrome window.

Portable install on another Windows laptop
------------------------------------------
1. Copy WashCallResetTool_Portable.zip to that laptop and extract it.
2. Double-click install.bat.
3. Enter Phone / User ID and Password when asked (password input is hidden).
4. Choose Y to launch the tool, or start it later with run.bat / start_web.bat.

install.bat installs Python 3.9+ if missing, upgrades pip, installs Selenium
from the included offline wheels (internet fallback), installs Google Chrome if
missing, creates config.json locally, creates Desktop shortcuts and verifies the
source files. Run "install.bat --check" for a no-change status check.

The zip does NOT contain config.json, so no credentials are shipped inside it.
See INSTALL.txt for full details.

Online use with GitHub Actions
------------------------------
The zip also contains a no-GUI runner and a ready workflow:

  headless_runner.py               Runs the engine without a desktop window.
  .github/workflows/washcall.yml   Manual workflow used by the scheduler.
  cloudflare-worker/               Single link, terminal, and changeable interval.
  GITHUB_ACTIONS.txt               Full setup instructions.

Upload the folder to a PUBLIC GitHub repository to use GitHub's free, unlimited
Linux runners. Add WASHCALL_PHONE and WASHCALL_PASSWORD as repository Secrets;
config.json is created from those Secrets during the run and is never committed.
Open https://washcall-control.washcall.workers.dev for one-link control with a
terminal and an auto interval you can change (default 20 minutes). Logs and
entry CSV files are downloadable as run artifacts.

Note: GitHub jobs have a hard limit of 6 hours and this workflow uses a 19-minute
timeout to fit the shortest interval. A GitHub job has no live STOP button;
cancel the run in the Actions tab if needed. For persistent live control use the
VPS web remote instead (SERVER_SETUP.txt).

How to run
----------
- Double-click run.bat  (or run: python washcall_reset_tool.py)
- Enter the 10-digit Phone / User ID (without +91) and Password, then click
  "Save Credentials". They are stored in config.json in this folder.
- Click "Test Login" to verify the connection.
- Tick "Dry run" and click START MANUAL first. This lists the devices but does not
  change anything.
- Untick "Dry run", click START MANUAL and confirm with Yes for one real pass.
- Click START AUTO to keep scanning/resetting in a loop. Each cycle starts with a
  fresh Faulted search. Keep Max devices = 0 for continuous operation. If the
  list is empty, it waits "Empty-list wait (ms)" (default 60000) and refreshes.
- Click STOP at any time. The current device finishes safely and no further
  automatic cycle starts. STOP stays enabled throughout the run.

Buttons
-------
Save Credentials    Save phone/password/options to the local config.json file.
Test Login          Check login only.
Inspect / Dump Page Login + search, then save page HTML/info to debug/ for support.
START MANUAL        Start one reset pass.
START AUTO          Start repeated reset cycles until STOP is pressed.
STOP                Graceful stop; can be clicked while the job is running.
Close Old Browser   Extra safety button; browsers are now always closed automatically.
Clear Log           Clear the live terminal display.
Open Folder         Open this tool folder in Windows Explorer.

Options
-------
State filter            Default: Faulted.
Delay between devices   Small pause after each successful reset (default: 150 ms).
Retries after failure   Extra attempts for a failed device (default: 2).
Retry delay             Pause before each retry (default: 400 ms).
Summary every           Print a progress summary after this many entries (default: 50).
Max devices             0 = all devices, or set a number for a limited test.
Auto scan interval      Pause between automatic cycles, in minutes
                        (default: 1.0; decimals such as 0.5 are allowed).
Empty-list wait         Wait before refreshing when no devices are listed
                        (default: 60000 ms = 1 minute).
Show Browser            OFF = Chrome runs hidden in the background (no popups).
                        Tick it to watch the Chrome window while the job runs.
Dry run                 List devices without changing any state.
Stop on repeated failure
                        Stop after retries are exhausted for a device (default: off).

The old "Keep browser open" option stays removed: Chrome is always closed at the
end of every run/cycle, even when Show Browser is ticked.

Files
-----
washcall_reset_tool.py   Main application.
headless_runner.py       GUI-free runner used by GitHub Actions.
config.json              Saved credentials and options (LOCAL FILE; keep it private).
run.bat                  Windows launcher.
logs/run_*.log           Full log for each run.
logs/entries_*.csv       Per-entry record: time, IMEI, device, address, status,
                         attempts, details, error and final state.
logs/login_test_*.log    Login check log.
debug/                   Output of "Inspect / Dump Page" for troubleshooting.

Notes
-----
- The password is stored in plain text in config.json. Keep this file on your PC
  and do not share it.
- The site confirmation popup uses "OK" (the cancel button may be spelled
  "Cancle" on the site); the tool clicks the OK button.
- If the site layout changes and the tool stops finding elements, run
  "Inspect / Dump Page" and check debug/device_page.html and
  debug/device_page_info.json.
- If you close Chrome accidentally during a run, the tool detects this, stops
  immediately and writes a final summary instead of hanging.

Phone / Web Remote
------------------
web_app.py turns the same automation engine into a small mobile web app.

On the laptop/server where Chrome and this folder live:

  - Windows: double-click start_web.bat
  - Linux:   bash start_web.sh  (or: python3 web_app.py)

The console prints a URL with a token, for example:

  http://192.168.1.20:8765/?token=abcd1234

Open that URL in the phone browser. The phone has START MANUAL, START AUTO and
STOP, plus options, live logs/progress and CSV download. START AUTO keeps looping
until STOP is pressed. Credentials stay on the machine running the web app; they
are never sent to the phone.

Laptop off / outside the house:
  The phone cannot run Chrome/Selenium by itself. For that, run web_app.py on an
  always-on VPS/server and access it over HTTPS. See SERVER_SETUP.txt for the
  complete server + HTTPS + token setup. Then the laptop can be shut down.

Requirements
------------
Python 3.9+, Selenium, Google Chrome and internet access.
Install if needed: pip install selenium
Web remote needs no extra Python package (uses the standard library only).
