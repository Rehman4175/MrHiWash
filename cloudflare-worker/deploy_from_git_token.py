"""Deploy the WashCall Control Worker without printing any token.

The GitHub token is read from Git Credential Manager on this PC and uploaded to
Cloudflare as the Worker secret GITHUB_TOKEN. Cloudflare login must already be
active (run: cmd /c "npx.cmd wrangler login").

Usage:
    python deploy_from_git_token.py --check   # compile only, no upload/login
    python deploy_from_git_token.py           # set secret + deploy
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def cached_github_token() -> str:
    result = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        text=True,
        capture_output=True,
        cwd=HERE,
    )
    if result.returncode != 0:
        raise SystemExit("GIT_CREDENTIAL_FILL_FAILED")

    values = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value

    token = values.get("password", "").strip()
    if not token:
        raise SystemExit("NO_CACHED_GITHUB_TOKEN")
    return token


def saved_cloudflare_token() -> str:
    """Read Wrangler's OAuth token without printing it."""
    if os.environ.get("CLOUDFLARE_API_TOKEN", "").strip():
        return os.environ["CLOUDFLARE_API_TOKEN"].strip()

    config_path = os.path.join(
        os.environ.get("APPDATA", os.path.expanduser("~")),
        "xdg.config",
        ".wrangler",
        "config",
        "default.toml",
    )
    if not os.path.exists(config_path):
        return ""

    with open(config_path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            match = re.match(r'\s*oauth_token\s*=\s*"([^"]+)"', line)
            if match:
                return match.group(1).strip()
    return ""


def cloudflare_api(method: str, path: str, body=None) -> dict:
    token = saved_cloudflare_token()
    if not token:
        return {"success": False, "errors": [{"code": "NO_CLOUDFLARE_TOKEN"}]}

    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        "https://api.cloudflare.com/client/v4" + path,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "User-Agent": "washcall-control-deploy",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.load(exc)
        except Exception:
            payload = {}
        payload["http"] = exc.code
        return payload
    except Exception as exc:
        return {"success": False, "errors": [{"code": type(exc).__name__}]}


def ensure_workers_subdomain() -> str:
    accounts = cloudflare_api("GET", "/accounts?per_page=5")
    if not accounts.get("success") or not accounts.get("result"):
        return ""
    account_id = accounts["result"][0]["id"]

    current = cloudflare_api("GET", "/accounts/%s/workers/subdomain" % account_id)
    if current.get("success"):
        return str(current.get("result", {}).get("subdomain", ""))

    for candidate in (
        "washcall",
        "washcall-control",
        "mrhiwash",
        "rehman-washcall",
        "washcalltools",
    ):
        result = cloudflare_api(
            "PUT",
            "/accounts/%s/workers/subdomain" % account_id,
            {"subdomain": candidate},
        )
        if result.get("success"):
            return str(result.get("result", {}).get("subdomain", candidate))
    return ""


def wrangler(args, input_text=None) -> subprocess.CompletedProcess:
    command = ["cmd", "/c", "npx.cmd", "--yes", "wrangler@latest"] + args
    env = dict(os.environ)
    # Do not copy Wrangler's saved OAuth session into CLOUDFLARE_API_TOKEN.
    # Wrangler then treats it as a restricted API token and rejects it.
    # If the user intentionally set CLOUDFLARE_API_TOKEN, it is already here.
    env["WRANGLER_SEND_METRICS"] = "false"
    return subprocess.run(
        command,
        input=input_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=HERE,
        env=env,
    )


def ascii_text(text: str) -> str:
    return text.encode("ascii", "replace").decode("ascii")


def print_result(label: str, result: subprocess.CompletedProcess) -> None:
    print(label, result.returncode)
    output = (result.stdout or "").strip()
    if output:
        print(ascii_text(output[-3000:]))
    if result.returncode != 0:
        error = (result.stderr or "").strip()
        if error:
            print("ERROR", ascii_text(error[-1500:]))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--check",
        action="store_true",
        help="Compile locally with wrangler deploy --dry-run; no token upload.",
    )
    args = parser.parse_args(argv)

    if args.check:
        result = wrangler(["deploy", "--dry-run", "--keep-vars"])
        print_result("WRANGLER_CHECK", result)
        return 0 if result.returncode == 0 else 1

    token = cached_github_token()
    secret = wrangler(["secret", "put", "GITHUB_TOKEN"], input_text=token + "\n")
    print_result("GITHUB_TOKEN_SECRET", secret)
    if secret.returncode != 0:
        print(
            "Cloudflare login is required first. Run: "
            'cmd /c "npx.cmd wrangler login"'
        )
        return 1

    subdomain = ensure_workers_subdomain()
    if subdomain:
        print("WORKERS_SUBDOMAIN", subdomain)
    else:
        print(
            "WORKERS_SUBDOMAIN_UNAVAILABLE register one at "
            "https://dash.cloudflare.com/workers/onboarding"
        )

    deploy = wrangler(["deploy", "--keep-vars"])
    print_result("WRANGLER_DEPLOY", deploy)
    return 0 if deploy.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
