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
import os
import subprocess
import sys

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


def wrangler(args, input_text=None) -> subprocess.CompletedProcess:
    command = ["cmd", "/c", "npx.cmd", "--yes", "wrangler@latest"] + args
    return subprocess.run(
        command,
        input=input_text,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        cwd=HERE,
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

    deploy = wrangler(["deploy", "--keep-vars"])
    print_result("WRANGLER_DEPLOY", deploy)
    return 0 if deploy.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
