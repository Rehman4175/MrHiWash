WashCall Control Worker
=======================

This is the single public URL page. It opens like a small tool:

  START            Manual one-pass run or repeat cycles inside one run.
  SAFE DRY RUN     Starts with dry_run=true regardless of the dropdown.
  REFRESH          Shows the latest GitHub Actions runs.
  AUTO OFF         Sets WASHCALL_DRY_RUN=true; the 20-minute schedule only lists.
  AUTO ON          Sets WASHCALL_DRY_RUN=false; the 20-minute schedule resets live.

The GitHub token stays inside Cloudflare as a Worker Secret; it is never exposed
to the browser. The GitHub Actions workflow still does the actual work. It also
has a 20-minute schedule, so the tool stays active 24x7 even when nobody opens
this page.

Files
-----
  worker.js                  Worker UI + API
  wrangler.toml              Worker configuration
  deploy_from_git_token.py   Uploads the cached GitHub token and deploys

One-time setup
--------------
1. Create a free Cloudflare account: https://dash.cloudflare.com/sign-up
2. In this folder, log in once in a terminal:

     cmd /c "npx.cmd wrangler login"

3. Compile-check locally (no login needed):

     python deploy_from_git_token.py --check

4. Set the GitHub token as a Worker Secret and deploy:

     python deploy_from_git_token.py

   The script reads the token already cached by Git Credential Manager and never
   prints it. The cached token must have `repo` and `workflow` scopes.

5. Wrangler prints a public URL like:

     https://washcall-control.<your-subdomain>.workers.dev

Open that URL on phone or PC. It is the only link you need. Bookmark it.

If you already have a Cloudflare API token instead of browser login, set these
environment variables and run step 4:

  CLOUDFLARE_API_TOKEN
  CLOUDFLARE_ACCOUNT_ID

Security note
-------------
Anyone with the Worker URL can start runs and switch AUTO ON. Keep the URL
private. The AUTO ON button asks for confirmation in the browser. If you want a
PIN code on the page, add a Worker Secret named APP_PIN and ask for the PIN check
to be enabled.
