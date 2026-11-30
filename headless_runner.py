"""
Headless command-line runner for GitHub Actions.

Runs the same ResetAutomation engine as the desktop GUI, but does not create any
Tkinter window. Credentials are read from the local config.json file, which the
GitHub Actions workflow creates from encrypted repository Secrets at run time.

Examples
--------
    python headless_runner.py --mode manual --dry-run true --max-devices 1
    python headless_runner.py --mode auto --duration-minutes 18 --dry-run false
    python headless_runner.py --mode count
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import types


def install_tkinter_stubs_if_needed() -> None:
    """Let the core engine import on systems without Tkinter (GitHub runners)."""
    try:
        import tkinter  # noqa: F401

        return
    except Exception:
        pass

    for name in ("tkinter", "tkinter.ttk", "tkinter.messagebox", "tkinter.scrolledtext"):
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)

    tk = sys.modules["tkinter"]
    tk.ttk = sys.modules["tkinter.ttk"]
    tk.messagebox = sys.modules["tkinter.messagebox"]
    tk.scrolledtext = sys.modules["tkinter.scrolledtext"]


install_tkinter_stubs_if_needed()

import washcall_reset_tool as core  # noqa: E402  (must come after the stubs)


def emit(kind: str, *payload) -> None:
    """Console equivalent of the GUI's event sink."""
    if kind == "LOG" and payload:
        print(payload[0], flush=True)
    elif kind == "LOGFILE" and payload:
        print("RUN_LOG_FILE %s" % payload[0], flush=True)
    elif kind == "STATUS" and payload:
        print("STATUS %s" % payload[0], flush=True)
    elif kind == "STATS" and payload:
        print("STATS %s" % json.dumps(payload[0]), flush=True)
    elif kind == "FAULTED_COUNT" and payload:
        print("FAULTED_COUNT_JSON %s" % json.dumps(payload[0]), flush=True)
    elif kind == "ERROR" and payload:
        print("ERROR %s" % payload[0], flush=True)
    elif kind == "DONE":
        print("HEADLESS_RUN_DONE", flush=True)


def start_graceful_timer(stop_event: threading.Event, minutes: float) -> None:
    """Ask the engine to stop cleanly after the requested time."""
    if minutes <= 0:
        return

    def timer() -> None:
        time.sleep(minutes * 60.0)
        print(
            "TIME_LIMIT_REACHED requesting graceful stop after %.2f minute(s)."
            % minutes,
            flush=True,
        )
        stop_event.set()

    threading.Thread(target=timer, name="wcr-timer", daemon=True).start()


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run WashCall Reset Tool without a GUI."
    )
    parser.add_argument(
        "--mode",
        choices=("manual", "auto", "count"),
        default="manual",
        help="manual = one pass; auto = repeat cycles; count = read dashboard only",
    )
    parser.add_argument(
        "--dry-run",
        choices=("true", "false"),
        default=None,
        help="Override the dry_run setting from config.json",
    )
    parser.add_argument(
        "--max-devices",
        type=int,
        default=None,
        help="Override max_devices (0 = all)",
    )
    parser.add_argument(
        "--auto-interval-minutes",
        type=float,
        default=None,
        help="Override auto_interval_minutes",
    )
    parser.add_argument(
        "--duration-minutes",
        type=float,
        default=0.0,
        help="Gracefully stop after N minutes (0 = no timer)",
    )
    parser.add_argument(
        "--speed",
        choices=("fast", "normal"),
        default="fast",
        help="fast = short waits and quick dialog checks; normal = saved waits",
    )
    return parser.parse_args(argv)


def build_config(args: argparse.Namespace) -> dict:
    cfg = core.load_config()
    if args.dry_run is not None:
        cfg["dry_run"] = core.as_bool(args.dry_run)
    if args.max_devices is not None:
        cfg["max_devices"] = max(0, int(args.max_devices))
    if args.auto_interval_minutes is not None:
        cfg["auto_interval_minutes"] = max(0.0, float(args.auto_interval_minutes))

    cfg["fast_mode"] = args.speed == "fast"

    # GitHub-hosted runners have no desktop session. Always stay hidden there.
    cfg["show_browser"] = False

    print(
        "RUN_CONFIG mode=%s dry_run=%s max_devices=%s auto_interval_minutes=%s speed=%s"
        % (
            args.mode,
            cfg["dry_run"],
            cfg["max_devices"],
            cfg["auto_interval_minutes"],
            args.speed,
        ),
        flush=True,
    )
    return cfg


def main(argv=None) -> int:
    args = parse_args(argv)
    cfg = build_config(args)

    os.makedirs(core.LOG_DIR, exist_ok=True)
    os.makedirs(core.DEBUG_DIR, exist_ok=True)

    stop_event = threading.Event()
    start_graceful_timer(stop_event, args.duration_minutes)

    worker = core.ResetAutomation(cfg, emit, stop_event)
    try:
        if args.mode == "count":
            worker.count_only()
        else:
            worker.run(auto=(args.mode == "auto"))
    except KeyboardInterrupt:
        print("INTERRUPTED requesting graceful stop.", flush=True)
        stop_event.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
