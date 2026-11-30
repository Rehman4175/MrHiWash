"""
WashCall Device Reset Tool
==========================

GUI tool to log in to the MrHiWash / Haier WashCall platform, filter devices by
state (default: Faulted) and reset each matching device:

    Reset Device State -> Save Changes -> confirm "Whether to Confirm reset"

The tool processes the current page and then all remaining pages. Every processed
entry is written to a CSV record file, progress summaries are printed every 50
entries, and a detailed final summary is printed when the run ends. A manual
start performs one pass; an automatic start repeats the full search/reset cycle
until STOP is pressed.

Credentials are stored locally in config.json next to this file.
"""

from __future__ import annotations

import csv
import ctypes
import json
import os
import queue
import re
import sys
import subprocess
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime

import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

try:
    from selenium import webdriver
    from selenium.common.exceptions import (
        InvalidSessionIdException,
        NoAlertPresentException,
        NoSuchElementException,
        NoSuchWindowException,
        StaleElementReferenceException,
        TimeoutException,
        WebDriverException,
    )
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
except ImportError as exc:  # pragma: no cover
    sys.stderr.write(
        "Missing dependency: %s\nInstall with: pip install selenium\n" % exc
    )
    raise


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")
DEBUG_DIR = os.path.join(BASE_DIR, "debug")

DEFAULT_CONFIG = {
    "phone": "",
    "password": "",
    "login_url": "https://www.mrhiwash.com/GlobalWashCallManager/login/login.do",
    "device_url": (
        "https://www.mrhiwash.com/GlobalWashCallManager/device/"
        "deviceAdministration/index.do?meun=4"
    ),
    "country_code": "in",
    "state_filter": "Faulted",
    "show_browser": False,
    "dry_run": False,
    "fast_mode": True,
    "delay_ms": 30,
    "retry_count": 2,
    "retry_delay_ms": 120,
    "summary_every": 50,
    "max_devices": 0,
    "auto_interval_minutes": 1.0,
    "empty_wait_ms": 10000,
    "stop_on_error": False,
    "web_port": 8765,
    "web_token": "",
    "element_wait_s": 6.0,
    "login_wait_s": 12.0,
    "page_load_timeout_s": 25.0,
    "overlay_wait_s": 1.2,
    "row_wait_s": 1.2,
    "page_wait_s": 1.2,
    "modal_wait_s": 4.0,
    "confirm_wait_s": 3.0,
    "dialog_close_wait_s": 0.8,
}

# Colors are tuned for the dark terminal background.
LOG_TAGS = {
    "INFO": ("INFO", "#e8eef5"),
    "STEP": ("STEP", "#7ab8ff"),
    "OK": ("OK", "#5ad18b"),
    "WARN": ("WARN", "#ffc46b"),
    "ERROR": ("ERROR", "#ff6b6b"),
    "DEBUG": ("DEBUG", "#9aa8b8"),
}

ENTRY_FIELDS = (
    "Time",
    "No",
    "IMEI",
    "Device Name",
    "Address",
    "Status",
    "Attempts",
    "Details",
    "Error",
    "Final State",
)


class BrowserClosedError(RuntimeError):
    """Raised when Chrome or the Selenium driver disappears during a run."""


@dataclass
class EntryRecord:
    index: int
    time: str
    device_id: str
    device_name: str
    address: str
    status: str
    attempts: int
    details: str
    error: str
    final_state: str

    def as_row(self) -> list:
        return [
            self.time,
            self.index,
            self.device_id,
            self.device_name,
            self.address,
            self.status,
            self.attempts,
            self.details,
            self.error,
            self.final_state,
        ]


# --------------------------------------------------------------------------- #
# Helpers                                                                      #
# --------------------------------------------------------------------------- #

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
            if isinstance(saved, dict):
                cfg.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
        except Exception:
            pass
    return cfg


def save_config(cfg: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)


def as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


# Fast mode keeps every safety check but shortens the waits. The caps below are
# applied on top of saved values, so an existing config.json cannot keep the tool
# slow after this update. Set fast_mode=false to use the saved values as-is.
FAST_LIMITS = {
    "delay_ms": 30,
    "retry_delay_ms": 120,
    "empty_wait_ms": 10000,
    "element_wait_s": 6.0,
    "login_wait_s": 12.0,
    "page_load_timeout_s": 25.0,
    "overlay_wait_s": 1.2,
    "row_wait_s": 1.2,
    "page_wait_s": 1.2,
    "modal_wait_s": 4.0,
    "confirm_wait_s": 3.0,
    "dialog_close_wait_s": 0.8,
}


def apply_speed_profile(cfg: dict) -> dict:
    """Return a config copy with fast-mode caps applied when enabled."""
    result = dict(cfg)
    if not as_bool(result.get("fast_mode", True)):
        return result
    for key, limit in FAST_LIMITS.items():
        try:
            value = float(result.get(key, limit))
        except (TypeError, ValueError):
            value = float(limit)
        if not (value >= 0):
            value = float(limit)
        result[key] = min(value, float(limit))
    return result


def safe_filename(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text)[:80]


def one_line(text, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def enable_dpi_awareness() -> None:
    """Ask Windows for native-resolution rendering instead of blurry scaling."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Automation engine                                                            #
# --------------------------------------------------------------------------- #

class ResetAutomation:
    """Runs Selenium in a worker thread and emits events to the GUI.

    Only the requested reset job is performed: login, apply the state filter,
    search, then reset each selected row. Debugging/inspection actions are
    separate modes and are never part of a normal reset run.
    """

    _shared_driver = None  # reused only to close an old session before a new run

    DIALOG_SELECTORS = (
        ".layui-layer",
        "#_modeldialog",
        ".ui-dialog",
        "[role='dialog']",
        ".modal",
        ".modal-dialog",
    )

    def __init__(self, cfg: dict, emit, stop_event: threading.Event):
        self.cfg = apply_speed_profile(cfg)
        self.emit = emit
        self.stop_event = stop_event
        self.driver = None

        self.ok = 0
        self.failed = 0
        self.skipped = 0
        self.retries = 0
        self.processed = 0
        self.page_no = 1

        self.records: list[EntryRecord] = []
        self.records_by_id: dict[str, int] = {}
        self._record_file = None
        self._csv_writer = None
        self._record_path = ""
        self._log_file = None
        self._abort_reason = ""

    # ---------------------------------------------------------------- logging
    def log(self, message: str, level: str = "INFO") -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = "[%s] %s" % (stamp, message)
        self.emit("LOG", line, level)
        if self._log_file:
            try:
                self._log_file.write(line + "\n")
                self._log_file.flush()
            except Exception:
                pass

    def status(self, text: str) -> None:
        self.emit("STATUS", one_line(text, 180))

    def stats(self) -> None:
        self.emit(
            "STATS",
            {
                "ok": self.ok,
                "failed": self.failed,
                "skipped": self.skipped,
                "retries": self.retries,
                "processed": self.processed,
                "page": self.page_no,
            },
        )

    def check_stop(self) -> bool:
        return self.stop_event.is_set()

    # ------------------------------------------------------------ liveness
    @staticmethod
    def _browser_gone(exc: BaseException) -> bool:
        text = str(exc).lower()
        return any(
            marker in text
            for marker in (
                "no such window",
                "invalid session id",
                "target closed",
                "session not created",
                "chrome not reachable",
                "cannot find chrome",
            )
        )

    def ensure_browser(self) -> None:
        """Abort cleanly if the user closed Chrome or the driver died."""
        d = self.driver
        if d is None:
            self.stop_event.set()
            raise BrowserClosedError("Browser session is not available.")
        try:
            if not d.window_handles:
                raise BrowserClosedError("Chrome window was closed.")
            _ = d.current_url  # cheap liveness probe
        except BrowserClosedError:
            self.stop_event.set()
            raise
        except (NoSuchWindowException, InvalidSessionIdException, WebDriverException) as exc:
            self.stop_event.set()
            raise BrowserClosedError(
                "Browser/driver closed unexpectedly: %s" % one_line(exc, 160)
            ) from exc

    def js(self, script: str, *args):
        """Execute JavaScript and convert a dead browser into BrowserClosedError."""
        self.ensure_browser()
        try:
            return self.driver.execute_script(script, *args)
        except BrowserClosedError:
            raise
        except (NoSuchWindowException, InvalidSessionIdException, WebDriverException) as exc:
            if self._browser_gone(exc):
                self.stop_event.set()
                raise BrowserClosedError(
                    "Browser/driver closed unexpectedly: %s" % one_line(exc, 160)
                ) from exc
            raise

    def navigate(self, url: str) -> None:
        self.ensure_browser()
        try:
            self.driver.get(url)
        except (NoSuchWindowException, InvalidSessionIdException, WebDriverException) as exc:
            if self._browser_gone(exc):
                self.stop_event.set()
                raise BrowserClosedError(
                    "Browser/driver closed during navigation: %s" % one_line(exc, 160)
                ) from exc
            raise

    # ------------------------------------------------------------- browser
    @classmethod
    def close_previous_browser(cls, log=None) -> bool:
        """Close a browser left open by a previous completed run.

        This makes a re-run in the same GUI window safe: the old session is
        closed before a fresh Chrome instance is started.
        """
        d = cls._shared_driver
        if d is None:
            return False
        cls._shared_driver = None
        try:
            if log:
                log("Closing the previous browser session automatically...", "STEP")
            d.quit()
            if log:
                log("Previous browser session closed.", "OK")
        except Exception as exc:
            if log:
                log("Could not close the previous browser cleanly: %s" % one_line(exc), "WARN")
            try:
                d.service.stop()
            except Exception:
                pass
        return True

    @staticmethod
    def _quit_driver(d) -> None:
        try:
            d.quit()
        except Exception:
            try:
                d.service.stop()
            except Exception:
                pass

    def start_browser(self) -> None:
        self.close_previous_browser(log=self.log)
        self.ensure_browser_stop_clear()

        show_browser = as_bool(self.cfg.get("show_browser"))
        opts = Options()
        if show_browser:
            self.log("Starting Chrome in VISIBLE mode...", "STEP")
        else:
            self.log("Starting Chrome in the background (hidden)...", "STEP")
            opts.add_argument("--headless=new")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--start-maximized")
        opts.add_argument("--window-size=1366,900")
        opts.add_argument("--no-first-run")
        opts.add_argument("--no-default-browser-check")
        if not sys.platform.startswith("win"):
            # Required when running headless as root on a Linux VPS.
            opts.add_argument("--no-sandbox")
            opts.add_argument("--disable-dev-shm-usage")
        self.driver = webdriver.Chrome(options=opts)
        ResetAutomation._shared_driver = self.driver
        page_timeout = float(self.cfg.get("page_load_timeout_s", 25.0) or 25.0)
        self.driver.set_page_load_timeout(max(1.0, page_timeout))
        self.log("Chrome ready.", "OK")

    def ensure_browser_stop_clear(self) -> None:
        if self.check_stop():
            raise BrowserClosedError("Run was stopped before Chrome started.")

    def close_browser(self) -> None:
        """Always close Chrome so nothing is left on screen or in memory."""
        d = self.driver
        if not d:
            return
        self.driver = None
        self._quit_driver(d)
        if ResetAutomation._shared_driver is d:
            ResetAutomation._shared_driver = None

    # ---------------------------------------------------------- faulted count
    def get_faulted_count(self) -> dict:
        """Open dashboard and return the live Faulted count."""
        d = self.driver
        self.status("Reading live Faulted count...")
        self.log("Opening dashboard for live Faulted count...", "STEP")
        self.navigate(
            "https://www.mrhiwash.com/GlobalWashCallManager/home/dashboard.do?meun=0"
        )
        element_wait = float(self.cfg.get("element_wait_s", 6.0) or 6.0)
        WebDriverWait(d, max(1.0, element_wait), poll_frequency=0.1).until(
            lambda drv: drv.execute_script("return document.readyState") == "complete"
        )
        self.ensure_browser()

        result = self.js(
            r"""
            function norm(t){ return String(t || '').replace(/\s+/g, ' ').trim(); }
            var out = {faulted: null, total: null, running: null, free: null, offline: null, online: null, source: ''};
            var body = norm(document.body ? document.body.innerText : '');
            var pairs = [['faulted','Faulted'],['total','All'],['running','Running'],['free','Free'],['offline','Offline'],['online','Online']];
            pairs.forEach(function(p){
              var key = p[0], label = p[1];
              var m = body.match(new RegExp('\\b' + label + '\\b[^0-9]{0,30}(\\d+)','i'));
              if (!m) m = body.match(new RegExp('(\\d+)[^0-9]{0,30}\\b' + label + '\\b','i'));
              if (m) out[key] = parseInt(m[1],10);
            });
            if (out.faulted !== null) out.source = 'body';

            if (out.faulted === null) {
              var nodes = Array.prototype.slice.call(document.querySelectorAll('body *'));
              for (var i = 0; i < nodes.length; i++) {
                var txt = norm(nodes[i].innerText || nodes[i].textContent || '');
                if (!txt || txt.length > 100 || !/\bFaulted\b/i.test(txt)) continue;
                var m2 = txt.match(/\bFaulted\b[^0-9]{0,30}(\d+)/i) || txt.match(/(\d+)[^0-9]{0,30}\bFaulted\b/i);
                if (m2) { out.faulted = parseInt(m2[1],10); out.source = 'node'; break; }
              }
            }
            return out;
            """
        ) or {}
        count = result.get("faulted")
        if count is None:
            raise RuntimeError("Faulted count not found on dashboard.")
        count = int(count)
        log_line = (
            "FAULTED_COUNT %d total=%s running=%s free=%s offline=%s online=%s source=%s"
            % (
                count,
                result.get("total"),
                result.get("running"),
                result.get("free"),
                result.get("offline"),
                result.get("online"),
                result.get("source", ""),
            )
        )
        self.log(log_line, "OK")
        self.emit("FAULTED_COUNT", {"count": count, **{k: result.get(k) for k in ("total","running","free","offline","online","source")}})
        return {"ok": True, "count": count, **result}

    def emit_live_count(self, phase: str) -> None:
        """Refresh the dashboard count without failing the device run."""
        try:
            self.get_faulted_count()
        except Exception as exc:
            self.log(
                "LIVE_COUNT_UNAVAILABLE (%s): %s" % (phase, one_line(exc, 140)),
                "WARN",
            )

    # ---------------------------------------------------------------- login
    def login(self) -> None:
        d = self.driver
        phone = str(self.cfg.get("phone", "")).strip()
        password = str(self.cfg.get("password", ""))
        country = str(self.cfg.get("country_code", "in")).strip().lower()

        if not phone or not password:
            raise ValueError(
                "Phone/User ID and Password are both required. Save them first."
            )
        if not re.sub(r"\D", "", phone):
            raise ValueError("Phone number must contain digits.")

        self.status("Signing in...")
        self.log("Opening login page: %s" % self.cfg["login_url"], "STEP")
        self.navigate(self.cfg["login_url"])

        element_wait = float(self.cfg.get("element_wait_s", 6.0) or 6.0)
        wait = WebDriverWait(d, max(1.0, element_wait), poll_frequency=0.1)
        user_input = wait.until(lambda drv: drv.find_element(By.ID, "j_username"))
        self.ensure_browser()

        # The site defaults to the China flag. India uses data-country-code "in".
        self.log("Selecting country flag: %s" % country.upper(), "STEP")
        try:
            flag = wait.until(
                lambda drv: drv.find_element(
                    By.CSS_SELECTOR, ".login_username .selected-flag"
                )
            )
            flag.click()
            li = wait.until(
                lambda drv: drv.find_element(
                    By.CSS_SELECTOR,
                    'ul.country-list li.country[data-country-code="%s"]' % country,
                )
            )
            li.click()
            selected_title = self.js(
                "return document.querySelector('.login_username .selected-flag')?.title || '';"
            )
            self.log("Selected flag: %s" % ascii(selected_title), "OK")
        except BrowserClosedError:
            raise
        except Exception as exc:
            self.log("Country flag could not be selected: %s" % one_line(exc), "WARN")

        user_input.clear()
        user_input.send_keys(phone)
        pw = d.find_element(By.CSS_SELECTOR, 'input[name="j_password"]')
        pw.clear()
        pw.send_keys(password)

        hidden_val = d.find_element(By.ID, "j_username_hidden").get_attribute("value")
        if not hidden_val:
            # The site normally fills this field when Login is clicked. Setting
            # it early lets us verify the exact payload without an extra click.
            hidden_val = self.js(
                r"""
                var flag = document.querySelector('.login_username .selected-flag');
                var title = flag ? (flag.title || '') : '';
                var parts = title.split('+');
                var code = parts.length > 1 ? parts[1].trim() : '';
                var user = document.getElementById('j_username')?.value || '';
                var hidden = document.getElementById('j_username_hidden');
                if (hidden) { hidden.value = code + user; }
                return hidden ? hidden.value : '';
                """
            )
        self.log("Login payload user prepared.", "DEBUG")

        d.find_element(By.ID, "login_buttom").click()

        try:
            login_wait = float(self.cfg.get("login_wait_s", 12.0) or 12.0)
            WebDriverWait(d, max(1.0, login_wait), poll_frequency=0.1).until(
                lambda drv: (
                    "/login/" not in drv.current_url
                    and "login.do" not in drv.current_url
                )
                or self._failed_message_visible(drv)
            )
        except TimeoutException as exc:
            raise RuntimeError("Login timed out: the welcome page was not reached.") from exc
        self.ensure_browser()

        if self._failed_message_visible(d):
            raise RuntimeError("Login failed: phone number or password is incorrect.")

        self.log("Login successful. URL: %s" % d.current_url, "OK")

    @staticmethod
    def _failed_message_visible(drv) -> bool:
        try:
            el = drv.find_element(By.ID, "failedMessage")
            return el.is_displayed()
        except Exception:
            return False

    # --------------------------------------------------------------- filter
    def apply_filter_and_search(self) -> None:
        d = self.driver
        target = str(self.cfg.get("state_filter", "Faulted")).strip()
        self.status("Applying state filter: %s" % target)
        self.log("Opening Device Management page...", "STEP")
        self.navigate(self.cfg["device_url"])

        element_wait = float(self.cfg.get("element_wait_s", 6.0) or 6.0)
        wait = WebDriverWait(d, max(1.0, element_wait), poll_frequency=0.1)
        wait.until(
            lambda drv: drv.find_element(By.ID, "btnSearch")
            if drv.find_elements(By.ID, "btnSearch")
            else drv.find_element(By.CSS_SELECTOR, "select")
        )
        self.ensure_browser()

        result = self.js(
            r"""
            var target = arguments[0];
            var sels = Array.prototype.slice.call(document.querySelectorAll('select'));
            var chosen = null;
            for (var i = 0; i < sels.length; i++) {
                var texts = Array.prototype.slice.call(sels[i].options)
                    .map(function (o) { return (o.text || '').trim(); });
                var hasFaulted = texts.some(function (t) { return /faulted/i.test(t); });
                var hasFree = texts.some(function (t) { return /^free$/i.test(t); });
                var hasPlease = texts.some(function (t) { return /please select/i.test(t); });
                if (hasFaulted && (hasFree || hasPlease)) { chosen = sels[i]; break; }
            }
            if (!chosen) return {ok: false, msg: 'State dropdown not found'};
            var match = null;
            var opts = Array.prototype.slice.call(chosen.options);
            for (var j = 0; j < opts.length; j++) {
                if ((opts[j].text || '').trim().toLowerCase() === target.toLowerCase()) {
                    match = opts[j];
                    break;
                }
            }
            if (!match) {
                return {
                    ok: false,
                    msg: 'State option not found',
                    options: opts.map(function (o) { return (o.text || '').trim(); })
                };
            }
            chosen.value = match.value;
            chosen.dispatchEvent(new Event('change', {bubbles: true}));
            if (window.jQuery) {
                jQuery(chosen).trigger('change').trigger('chosen:updated');
            }
            return {
                ok: true,
                id: chosen.id || '',
                name: chosen.name || '',
                value: match.value,
                selected: (match.text || '').trim()
            };
            """,
            target,
        )

        if not result or not result.get("ok"):
            raise RuntimeError(
                "State dropdown could not be set: %s"
                % (result.get("msg") if result else "unknown error")
            )
        self.log(
            "State dropdown set: %s (id=%s, name=%s)"
            % (result.get("selected"), result.get("id"), result.get("name")),
            "OK",
        )

        self.log("Clicking Search (#btnSearch)...", "STEP")
        self.safe_click_css("#btnSearch", fallback_texts=["Search", "Search "])
        # Poll the site render directly; no fixed sleep is needed.
        overlay_wait = float(self.cfg.get("overlay_wait_s", 1.2) or 1.2)
        deadline = time.time() + overlay_wait
        while time.time() < deadline:
            if self.check_stop():
                return
            ready = self.js("return document.readyState === 'complete';")
            overlays = self.js("return document.querySelectorAll('.blockOverlay').length;")
            if ready and not overlays:
                break
            time.sleep(0.02)

        self.ensure_browser()
        if "/login/" in d.current_url or "login.do" in d.current_url:
            raise RuntimeError("Session expired: sign-in is required again.")

        self.log("Search complete. Scanning device table...", "INFO")

    # ------------------------------------------------------------ clicking
    def safe_click_css(self, css: str, fallback_texts=None) -> bool:
        d = self.driver
        try:
            element_wait = float(self.cfg.get("element_wait_s", 6.0) or 6.0)
            el = WebDriverWait(d, max(1.0, element_wait), poll_frequency=0.1).until(
                lambda drv: drv.find_element(By.CSS_SELECTOR, css)
            )
            self.safe_click(el)
            return True
        except BrowserClosedError:
            raise
        except Exception:
            pass
        for text in fallback_texts or []:
            if self.click_by_text(text):
                return True
        raise RuntimeError("Element could not be clicked: %s" % css)

    def safe_click(self, el) -> None:
        try:
            self.js("arguments[0].scrollIntoView({block:'center'});", el)
            el.click()
        except BrowserClosedError:
            raise
        except Exception:
            self.js("arguments[0].click();", el)

    def click_by_text(self, text: str, root=None, exact: bool = False) -> bool:
        """Click the most specific visible element matching `text`."""
        script = r"""
            var root = arguments[1] || document;
            var wanted = arguments[0];
            var exact = arguments[2];
            var els = root.querySelectorAll(
                'button, a, input[type=button], input[type=submit], span, div'
            );
            var best = null;
            var bestLen = 1e9;
            for (var i = 0; i < els.length; i++) {
                var e = els[i];
                var t = ((e.innerText || e.value || e.textContent || '') + '').trim();
                var hit = exact
                    ? (t.toLowerCase() === wanted.toLowerCase())
                    : (t.toLowerCase().indexOf(wanted.toLowerCase()) >= 0);
                var rect = e.getBoundingClientRect();
                if (!hit || rect.width === 0 || rect.height === 0) continue;
                var score = t.length + (e.tagName === 'A' || e.tagName === 'BUTTON' ? 0 : 200);
                if (score < bestLen) { best = e; bestLen = score; }
            }
            if (best) { best.click(); return true; }
            return false;
            """
        try:
            return bool(self.js(script, text, root, exact))
        except BrowserClosedError:
            raise
        except Exception:
            return False

    # --------------------------------------------------------------- table
    def row_infos(self) -> list[dict]:
        """Return all rows with a Reset Device State link, tagged with an index.

        The index lets us click the correct reset link with one JavaScript call
        instead of repeatedly scanning the whole DOM through Selenium.
        """
        rows = self.js(
            r"""
            var nodes = Array.prototype.slice.call(
                document.querySelectorAll('a, button, span, td')
            );
            var seen = [];
            var out = [];
            for (var i = 0; i < nodes.length; i++) {
                var n = nodes[i];
                var txt = (n.innerText || n.textContent || '').trim();
                if (txt.indexOf('Reset Device State') < 0) continue;
                var rect = n.getBoundingClientRect();
                if (rect.width === 0 || rect.height === 0) continue;
                var tr = n.closest ? n.closest('tr') : null;
                if (!tr) continue;
                if (seen.indexOf(tr) >= 0) continue;
                seen.push(tr);

                var cells = Array.prototype.slice.call(tr.querySelectorAll('td'))
                    .map(function (td) { return (td.innerText || '').trim(); })
                    .filter(Boolean);
                var imei = '';
                for (var c = 0; c < cells.length; c++) {
                    if (/^(?:[0-9a-f]{14,20}|\d{14,20})$/i.test(cells[c])) {
                        imei = cells[c];
                        break;
                    }
                }
                // Table columns are: IMEI, device number, device name, address, ...
                var deviceName = '';
                var address = '';
                for (var a = 0; a < cells.length; a++) {
                    var cell = cells[a];
                    if (cell === imei) continue;
                    if (/^(?:[0-9a-f]{10,20}|\d{10,20})$/i.test(cell)) continue;
                    if (!/[A-Za-z]/.test(cell)) continue;
                    if (!deviceName) {
                        deviceName = cell;
                    } else if (cell.toLowerCase() !== 'haier washing mall') {
                        address = cell;
                        break;
                    }
                }
                var idText = imei || cells[0] || ('row-' + out.length);
                var rowIndex = out.length;
                tr.setAttribute('data-wcr-row', String(rowIndex));
                out.push({
                    id: idText,
                    name: deviceName,
                    address: address,
                    cells: cells.slice(0, 8),
                    rowText: (tr.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 400),
                    rowIndex: rowIndex
                });
            }
            return out;
            """
        ) or []
        return rows

    def click_reset_link(self, device_id: str, row_index=None) -> dict:
        """Click one row's Reset Device State link using a single JS call."""
        result = self.js(
            r"""
            var id = arguments[0];
            var index = arguments[1];
            var tr = (index === null || index === undefined)
                ? null
                : document.querySelector('tr[data-wcr-row="' + index + '"]');
            var rows = tr ? [tr] : Array.prototype.slice.call(document.querySelectorAll('tr'));
            for (var r = 0; r < rows.length; r++) {
                var row = rows[r];
                if (!id || (row.innerText || '').indexOf(id) < 0) continue;
                var candidates = Array.prototype.slice.call(
                    row.querySelectorAll('a, button, span, td')
                );
                var best = null;
                var bestScore = 1e9;
                for (var i = 0; i < candidates.length; i++) {
                    var el = candidates[i];
                    var text = (el.innerText || el.textContent || '').trim();
                    if (text.indexOf('Reset Device State') < 0) continue;
                    var rect = el.getBoundingClientRect();
                    if (rect.width === 0 || rect.height === 0) continue;
                    var score = Math.abs(text.length - 'Reset Device State'.length);
                    var tag = el.tagName.toLowerCase();
                    if (tag === 'a' || tag === 'button') score -= 50;
                    if (score < bestScore) { best = el; bestScore = score; }
                }
                if (best) {
                    best.click();
                    return {ok: true, method: best.tagName.toLowerCase()};
                }
            }
            return {ok: false, error: 'Reset Device State link not found'};
            """,
            device_id,
            row_index,
        )
        return result or {"ok": False, "error": "Reset link click returned no result"}

    # --------------------------------------------------------------- dialogs
    def _tag_dialogs(self) -> list[dict]:
        """Return visible dialogs, tagged with data-wcr-dialog indexes."""
        dialogs = self.js(
            r"""
            var selectors = arguments[0];
            var seen = [];
            var out = [];
            for (var s = 0; s < selectors.length; s++) {
                var els = document.querySelectorAll(selectors[s]);
                for (var i = 0; i < els.length; i++) {
                    var el = els[i];
                    if (seen.indexOf(el) >= 0) continue;
                    var rect = el.getBoundingClientRect();
                    if (rect.width === 0 || rect.height === 0) continue;
                    var style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') continue;
                    if (parseFloat(style.opacity || '1') === 0) continue;
                    seen.push(el);

                    var extra = [];
                    var controls = el.querySelectorAll('input, button, a');
                    for (var c = 0; c < controls.length; c++) {
                        var label = controls[c].value || controls[c].innerText || '';
                        if (label) extra.push(label);
                    }
                    var text = ((el.innerText || el.textContent || '') + ' ' + extra.join(' '))
                        .replace(/\s+/g, ' ')
                        .trim()
                        .slice(0, 700);
                    var index = out.length;
                    el.setAttribute('data-wcr-dialog', String(index));
                    out.push({index: index, text: text, selector: selectors[s]});
                }
            }
            return out;
            """,
            list(self.DIALOG_SELECTORS),
        )
        return dialogs or []

    def wait_for_reset_modal(self, timeout: float | None = None) -> dict | None:
        """Wait for the reset modal and return its tagged info."""
        if timeout is None:
            timeout = float(self.cfg.get("modal_wait_s", 4.0) or 4.0)
        deadline = time.time() + max(0.1, timeout)
        while time.time() < deadline:
            if self.check_stop():
                return None
            for dialog in self._tag_dialogs():
                text = dialog.get("text", "").lower()
                has_save = "save changes" in text
                has_reset = "reset device state" in text or "device name" in text
                if has_save and has_reset:
                    return dialog
            time.sleep(0.02)
        return None

    @staticmethod
    def parse_modal_details(text: str) -> dict:
        text = one_line(text, 700)
        name_match = re.search(r"Device Name\s*:\s*(.*?)(?:\||Device No\.|IMEI|$)", text, re.I)
        address_match = re.search(
            r"Device Address\s*:\s*(.*?)(?:\||Device State|$)", text, re.I
        )
        return {
            "device_name": one_line(name_match.group(1)) if name_match else "",
            "address": one_line(address_match.group(1)) if address_match else "",
        }

    def click_save_changes(self, dialog_index: int) -> dict:
        result = self.js(
            r"""
            var root = document.querySelector('[data-wcr-dialog="' + arguments[0] + '"]');
            if (!root) return {ok: false, error: 'Reset modal not found'};
            var els = Array.prototype.slice.call(root.querySelectorAll('input, button, a'));
            var exact = null;
            var partial = null;
            for (var i = 0; i < els.length; i++) {
                var label = (els[i].value || els[i].innerText || '').trim();
                var lower = label.toLowerCase();
                if (lower === 'save changes') { exact = els[i]; break; }
                if (!partial && lower.indexOf('save') >= 0) { partial = els[i]; }
            }
            var target = exact || partial;
            if (!target) return {ok: false, error: 'Save Changes button not found'};
            target.click();
            return {ok: true, label: (target.value || target.innerText || '').trim()};
            """,
            dialog_index,
        )
        return result or {"ok": False, "error": "Save Changes click returned no result"}

    def handle_confirm_dialog(self, timeout: float | None = None) -> dict:
        """Accept the native or layui confirmation dialog."""
        if timeout is None:
            timeout = float(self.cfg.get("confirm_wait_s", 3.0) or 3.0)
        deadline = time.time() + max(0.1, timeout)
        native_checked = False
        while time.time() < deadline:
            if self.check_stop():
                return {"ok": False, "error": "Stopped by user"}
            self.ensure_browser()

            if not native_checked:
                native_checked = True
                try:
                    alert = self.driver.switch_to.alert
                    text = alert.text or ""
                    self.log("Native dialog: %s" % ascii(text[:120]), "INFO")
                    alert.accept()
                    return {"ok": True, "method": "native alert"}
                except (NoAlertPresentException, Exception):
                    pass

            for dialog in self._tag_dialogs():
                text = dialog.get("text", "").lower()
                if "confirm reset" not in text and "prompt message" not in text:
                    continue
                clicked = self.js(
                    r"""
                    var root = document.querySelector('[data-wcr-dialog="' + arguments[0] + '"]');
                    if (!root) return false;
                    var btn = root.querySelector('.layui-layer-btn0');
                    if (btn) { btn.click(); return true; }
                    var els = Array.prototype.slice.call(root.querySelectorAll('button, a, input'));
                    var wanted = ['ok', '0k', 'confirm'];
                    for (var i = 0; i < els.length; i++) {
                        var label = (els[i].value || els[i].innerText || '').trim().toLowerCase();
                        if (wanted.indexOf(label) >= 0) { els[i].click(); return true; }
                    }
                    return false;
                    """,
                    dialog["index"],
                )
                if clicked:
                    self.log("Confirmation accepted with OK.", "INFO")
                    return {"ok": True, "method": "confirm dialog"}
            time.sleep(0.02)
        return {"ok": False, "error": "Confirmation dialog was not found"}

    def wait_for_dialogs_closed(self, timeout: float | None = None) -> bool:
        if timeout is None:
            timeout = float(self.cfg.get("dialog_close_wait_s", 0.8) or 0.8)
        deadline = time.time() + max(0.0, timeout)
        while time.time() < deadline:
            if self.check_stop():
                return False
            active = []
            for dialog in self._tag_dialogs():
                text = dialog.get("text", "").lower()
                if "reset device state" in text or "confirm reset" in text:
                    active.append(dialog)
            if not active:
                return True
            time.sleep(0.02)
        return False

    # ----------------------------------------------------------- reset flow
    @staticmethod
    def _stopped_result(name: str = "", address: str = "") -> dict:
        return {
            "ok": False,
            "stopped": True,
            "error": "Stopped by user",
            "details": "Run stopped before the operation completed.",
            "device_name": name,
            "address": address,
            "final_state": "Unchanged / stopped",
        }

    def process_device(self, device_id: str, row: dict | None = None) -> dict:
        """Perform one reset attempt and describe exactly what happened."""
        row = row or {}
        name = str(row.get("name", "") or "")
        address = str(row.get("address", "") or "")
        self.ensure_browser()

        if self.check_stop():
            return self._stopped_result(name, address)

        self.log("  Reset click: %s" % device_id, "STEP")
        clicked = self.click_reset_link(device_id, row.get("rowIndex"))
        if not clicked.get("ok"):
            return {
                "ok": False,
                "error": clicked.get("error") or "Reset link not found",
                "details": "The row was found in the table but its Reset Device State link was not clicked.",
                "device_name": name,
                "address": address,
                "final_state": "Unchanged / reset link not clicked",
            }
        if self.check_stop():
            return self._stopped_result(name, address)

        modal = self.wait_for_reset_modal()
        if not modal:
            return {
                "ok": False,
                "error": "Reset modal did not appear"
                if not self.check_stop()
                else "Stopped by user",
                "details": "Save Changes dialog was not displayed after clicking Reset Device State.",
                "device_name": name,
                "address": address,
                "final_state": "Unchanged / no modal",
            }

        modal_text = modal.get("text", "")
        parsed = self.parse_modal_details(modal_text)
        name = parsed["device_name"] or name
        address = parsed["address"] or address
        self.log("  Modal: %s" % one_line(modal_text, 260), "DEBUG")

        if self.check_stop():
            return self._stopped_result(name, address)

        saved = self.click_save_changes(modal["index"])
        if not saved.get("ok"):
            return {
                "ok": False,
                "error": saved.get("error") or "Save Changes not clicked",
                "details": "Reset modal opened, but the Save Changes button was not clicked.",
                "device_name": name,
                "address": address,
                "final_state": "Unchanged / save not clicked",
            }
        self.log("  Save Changes clicked.", "INFO")

        if self.check_stop():
            return self._stopped_result(name, address)

        confirmed = self.handle_confirm_dialog()
        if not confirmed.get("ok"):
            return {
                "ok": False,
                "error": confirmed.get("error") or "Confirmation not accepted",
                "details": "Save Changes was clicked, but the confirmation OK was not clicked.",
                "device_name": name,
                "address": address,
                "final_state": "Unconfirmed / retry required",
            }

        closed = self.wait_for_dialogs_closed()
        details = "Reset request saved and confirmed via %s." % confirmed.get(
            "method", "confirmation dialog"
        )
        if not closed:
            details += " Dialog was still visible after the close-check timeout."

        delay = max(0, int(self.cfg.get("delay_ms", 150) or 0)) / 1000.0
        if delay:
            self._wait(delay)

        return {
            "ok": True,
            "error": "",
            "details": details,
            "device_name": name,
            "address": address,
            "final_state": "Reset confirmed",
        }

    def _wait(self, seconds: float) -> None:
        """Wait in small steps so STOP remains responsive."""
        end = time.time() + seconds
        while time.time() < end:
            if self.check_stop():
                return
            time.sleep(min(0.05, max(0.0, end - time.time())))

    def _process_with_retries(self, device_id: str, row: dict) -> dict:
        max_attempts = max(1, int(self.cfg.get("retry_count", 2) or 0) + 1)
        retry_delay = max(0, int(self.cfg.get("retry_delay_ms", 400) or 0)) / 1000.0
        last = None

        for attempt in range(1, max_attempts + 1):
            if self.check_stop():
                return self._stopped_result(
                    str(row.get("name", "") or ""), str(row.get("address", "") or "")
                )
            self.status(
                "Processing %s (attempt %d/%d)" % (device_id, attempt, max_attempts)
            )
            try:
                result = self.process_device(device_id, row)
            except BrowserClosedError:
                raise
            except Exception as exc:
                result = {
                    "ok": False,
                    "error": one_line(exc, 200),
                    "details": "Unexpected error: %s" % one_line(exc, 200),
                    "device_name": str(row.get("name", "") or ""),
                    "address": str(row.get("address", "") or ""),
                    "final_state": "Unchanged / error",
                }
                self.log(traceback.format_exc(limit=3), "DEBUG")

            result["attempts"] = attempt
            if result.get("ok"):
                if attempt > 1:
                    self.log(
                        "Recovered on attempt %d: %s" % (attempt, device_id), "OK"
                    )
                return result

            last = result
            if self.check_stop() or result.get("stopped"):
                return result
            if attempt < max_attempts:
                self.retries += 1
                self.log(
                    "Retry %d/%d for %s in %.1fs. Reason: %s"
                    % (
                        attempt,
                        max_attempts - 1,
                        device_id,
                        retry_delay,
                        one_line(result.get("error", "unknown error"), 140),
                    ),
                    "WARN",
                )
                self._wait(retry_delay)

        return last or {
            "ok": False,
            "attempts": max_attempts,
            "error": "Unknown failure",
            "details": "No result was produced.",
            "device_name": str(row.get("name", "") or ""),
            "address": str(row.get("address", "") or ""),
            "final_state": "Unchanged / unknown failure",
        }

    def table_state(self) -> dict:
        """Read the site's pagination counters before deciding to move pages."""
        result = self.js(
            r"""
            var text = (document.body ? document.body.innerText : '') || '';
            var tm = text.match(/Total\s+(\d+)\s+items/i);
            var total = tm ? parseInt(tm[1], 10) : -1;
            var pm = text.match(/Page\s+(\d+)\s*\/\s*(\d+)/i);
            var page = pm ? parseInt(pm[1], 10) : 1;
            var pages = pm ? parseInt(pm[2], 10) : 1;
            var links = document.querySelectorAll('.paging_container a[key="next"]');
            var link = links.length ? links[0] : null;
            var nextVisible = false;
            var nextEnabled = false;
            if (link) {
                var rect = link.getBoundingClientRect();
                nextVisible = !(rect.width === 0 && rect.height === 0);
                var cls = (link.className || '').toLowerCase();
                var disabled = cls.indexOf('disabled') >= 0
                    || link.getAttribute('disabled') !== null
                    || link.getAttribute('aria-disabled') === 'true';
                nextEnabled = nextVisible && !disabled;
            }
            var resetCount = 0;
            var nodes = document.querySelectorAll('a, button, span');
            for (var i = 0; i < nodes.length; i++) {
                var t = (nodes[i].innerText || nodes[i].textContent || '').trim();
                if (t.indexOf('Reset Device State') < 0) continue;
                var r = nodes[i].getBoundingClientRect();
                if (r.width === 0 && r.height === 0) continue;
                resetCount++;
            }
            return {
                total: total,
                page: page,
                pages: pages,
                nextVisible: nextVisible,
                nextEnabled: nextEnabled,
                resetCount: resetCount
            };
            """
        )
        if not isinstance(result, dict):
            return {
                "total": -1,
                "page": 1,
                "pages": 1,
                "nextVisible": False,
                "nextEnabled": False,
                "resetCount": 0,
            }
        return result

    def wait_for_rows(self, timeout: float | None = None) -> list[dict]:
        """Wait briefly for a slow table render, but never for an empty list."""
        if timeout is None:
            timeout = float(self.cfg.get("row_wait_s", 1.2) or 1.2)
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if self.check_stop():
                return []
            rows = self.row_infos()
            if rows:
                return rows
            state = self.table_state()
            if state.get("total") == 0:
                return []
            if time.monotonic() >= deadline:
                return []
            time.sleep(0.05)

    def next_page(self) -> bool:
        """Move only when the site says another page with data exists."""
        state = self.table_state()
        if state.get("total") == 0:
            self.log(
                "No device entries are listed (Total 0 items). "
                "Not moving to the next page.",
                "WARN",
            )
            return False
        if state.get("pages", 1) <= 1:
            self.log("Only one page of results. No further page found.", "INFO")
            return False
        if not state.get("nextEnabled"):
            self.log("Next-page link is not available. No further page found.", "INFO")
            return False

        before = self.js(
            r"""
            var table = document.querySelector('table');
            return table ? (table.innerText || '').slice(0, 200) : '';
            """
        )
        result = self.js(
            r"""
            var links = document.querySelectorAll('.paging_container a[key="next"]');
            if (!links.length) return {ok: false, error: 'No next-page link'};
            var link = links[0];
            if ((link.className || '').toLowerCase().indexOf('disabled') >= 0) {
                return {ok: false, error: 'Next-page link is disabled'};
            }
            link.click();
            return {ok: true};
            """
        )
        if not result or not result.get("ok"):
            return False

        page_wait = float(self.cfg.get("page_wait_s", 1.2) or 1.2)
        deadline = time.time() + max(0.0, page_wait)
        advanced = False
        new_state = state
        while time.time() < deadline:
            if self.check_stop():
                return False
            new_state = self.table_state()
            if new_state.get("total") == 0:
                self.log(
                    "Next page is empty (Total 0 items). Stopping pagination.",
                    "WARN",
                )
                return False
            if new_state.get("page", 1) > state.get("page", 1):
                advanced = True
                break
            current = self.js(
                r"""
                var table = document.querySelector('table');
                return table ? (table.innerText || '').slice(0, 200) : '';
                """
            )
            if current != before:
                break
            time.sleep(0.02)

        if advanced:
            self.page_no = max(self.page_no + 1, int(new_state.get("page", 1)))
        else:
            self.page_no += 1
        self.log("Next page: %d" % self.page_no, "STEP")
        self.stats()
        return True

    # ------------------------------------------------------- record/summary
    def _open_record_file(self) -> None:
        os.makedirs(LOG_DIR, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self._record_path = os.path.join(LOG_DIR, "entries_%s.csv" % stamp)
        self._record_file = open(
            self._record_path, "w", encoding="utf-8-sig", newline=""
        )
        self._csv_writer = csv.writer(self._record_file)
        self._csv_writer.writerow(ENTRY_FIELDS)
        self._record_file.flush()
        self.records.clear()
        self.records_by_id.clear()
        self.emit("RECORDFILE", self._record_path)
        self.log("Entry record: %s" % self._record_path, "INFO")

    @staticmethod
    def _count_bucket(status: str) -> str:
        if status == "OK":
            return "ok"
        if status == "Dry run":
            return "skipped"
        if status in ("Failed", "Stopped"):
            return "failed"
        return ""

    def _change_count(self, status: str, delta: int) -> None:
        bucket = self._count_bucket(status)
        if bucket == "ok":
            self.ok = max(0, self.ok + delta)
        elif bucket == "failed":
            self.failed = max(0, self.failed + delta)
        elif bucket == "skipped":
            self.skipped = max(0, self.skipped + delta)

    def _rewrite_record_file(self) -> None:
        """Rebuild the CSV from records so an updated device stays one row."""
        if not self._record_file:
            return
        self._record_file.seek(0)
        self._record_file.truncate(0)
        writer = csv.writer(self._record_file)
        writer.writerow(ENTRY_FIELDS)
        for record in self.records:
            writer.writerow(record.as_row())
        self._record_file.flush()
        self._csv_writer = writer

    def add_record(self, result: dict, device_id: str, status: str) -> bool:
        """Add a new genuine entry, or update the existing one for this device.

        Returns True only for a new row, so progress summaries do not fire again
        when an already-recorded device is refreshed in a later cycle.
        """
        position = self.records_by_id.get(device_id)
        level = "OK" if status == "OK" else ("WARN" if status == "Dry run" else "ERROR")
        if position is not None:
            old = self.records[position]
            self._change_count(old.status, -1)
            record = EntryRecord(
                index=old.index,
                time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                device_id=device_id,
                device_name=one_line(result.get("device_name", ""), 120),
                address=one_line(result.get("address", ""), 160),
                status=status,
                attempts=int(result.get("attempts", 0) or 0),
                details=one_line(result.get("details", ""), 300),
                error=one_line(result.get("error", ""), 200),
                final_state=one_line(result.get("final_state", ""), 120),
            )
            self.records[position] = record
            self._change_count(status, 1)
            self._rewrite_record_file()
            self.log(
                "UPDATED RECORD #%d | %s | %s | attempts=%d | %s%s"
                % (
                    record.index,
                    device_id,
                    record.status,
                    record.attempts,
                    record.details,
                    (" | error: %s" % record.error) if record.error else "",
                ),
                level,
            )
            return False

        self.processed += 1
        record = EntryRecord(
            index=self.processed,
            time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            device_id=device_id,
            device_name=one_line(result.get("device_name", ""), 120),
            address=one_line(result.get("address", ""), 160),
            status=status,
            attempts=int(result.get("attempts", 0) or 0),
            details=one_line(result.get("details", ""), 300),
            error=one_line(result.get("error", ""), 200),
            final_state=one_line(result.get("final_state", ""), 120),
        )
        self.records.append(record)
        self.records_by_id[device_id] = len(self.records) - 1
        self._change_count(status, 1)
        if self._csv_writer:
            self._csv_writer.writerow(record.as_row())
            self._record_file.flush()
        self.log(
            "RECORD #%d | %s | %s | attempts=%d | %s%s"
            % (
                record.index,
                device_id,
                record.status,
                record.attempts,
                record.details,
                (" | error: %s" % record.error) if record.error else "",
            ),
            level,
        )
        return True

    def summary(self, title: str, level: str = "INFO") -> str:
        line = (
            "%s | Processed: %d | OK: %d | Failed: %d | Retries: %d | "
            "Skipped: %d | Page: %d"
            % (
                title,
                self.processed,
                self.ok,
                self.failed,
                self.retries,
                self.skipped,
                self.page_no,
            )
        )
        self.log(line, level)
        self.status(line)
        return line

    # ----------------------------------------------------------- login only
    def login_only(self) -> None:
        os.makedirs(LOG_DIR, exist_ok=True)
        self._log_file = open(
            os.path.join(
                LOG_DIR, "login_test_%s.log" % datetime.now().strftime("%Y%m%d_%H%M%S")
            ),
            "w",
            encoding="utf-8",
        )
        try:
            self.start_browser()
            self.login()
            self.log(
                "Login test successful. Welcome URL: %s" % self.driver.current_url, "OK"
            )
        finally:
            self.close_browser()
            if self._log_file:
                self._log_file.close()
                self._log_file = None
            self.emit("DONE")

    # ----------------------------------------------------------- count only
    def count_only(self) -> None:
        """Log in, read the dashboard Faulted count, and close the browser."""
        os.makedirs(LOG_DIR, exist_ok=True)
        log_path = os.path.join(
            LOG_DIR, "count_%s.log" % datetime.now().strftime("%Y%m%d_%H%M%S")
        )
        self._log_file = open(log_path, "w", encoding="utf-8")
        self.emit("LOGFILE", log_path)
        self.log("Mode: COUNT ONLY - no device state will be changed.", "STEP")
        try:
            self.start_browser()
            self.login()
            result = self.get_faulted_count()
            self.log(
                "COUNT_MODE_DONE Faulted=%s" % result.get("count"),
                "OK",
            )
        finally:
            self.close_browser()
            if self._log_file:
                self._log_file.close()
                self._log_file = None
            self.emit("DONE")

    # ------------------------------------------------------------------ inspect
    def inspect(self) -> None:
        """Login + search + dump page HTML/element info for debugging."""
        os.makedirs(DEBUG_DIR, exist_ok=True)
        self.start_browser()
        try:
            self.login()
            self.apply_filter_and_search()
            rows = self.row_infos()
            html = self.driver.page_source
            html_path = os.path.join(DEBUG_DIR, "device_page.html")
            with open(html_path, "w", encoding="utf-8") as fh:
                fh.write(html)
            json_path = os.path.join(DEBUG_DIR, "device_page_info.json")
            with open(json_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "url": self.driver.current_url,
                        "reset_rows": rows,
                        "dialogs": [d.get("text", "") for d in self._tag_dialogs()],
                    },
                    fh,
                    indent=2,
                    ensure_ascii=False,
                )
            self.log("Inspect HTML: %s" % html_path, "OK")
            self.log("Inspect info: %s" % json_path, "OK")
            self.log("Rows with Reset Device State: %d" % len(rows), "INFO")
            for row in rows[:10]:
                self.log(
                    "  %s | %s" % (row["id"], " / ".join(row.get("cells", []))),
                    "DEBUG",
                )
        finally:
            self.close_browser()
            self.emit("DONE")

    # ------------------------------------------------------------------ run
    def _wait_before_next_cycle(self, delay_ms: int) -> bool:
        """Wait between cycles in small steps so STOP stays responsive."""
        if delay_ms <= 0:
            return not self.check_stop()
        deadline = time.monotonic() + (delay_ms / 1000.0)
        while not self.check_stop():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.1, remaining))
        return False

    def run(self, auto: bool = False) -> None:
        os.makedirs(LOG_DIR, exist_ok=True)
        log_path = os.path.join(
            LOG_DIR, "run_%s.log" % datetime.now().strftime("%Y%m%d_%H%M%S")
        )
        self._log_file = open(log_path, "w", encoding="utf-8")
        self.emit("LOGFILE", log_path)
        self.log("Run log: %s" % log_path, "INFO")
        self.log(
            "Mode: %s"
            % (
                "AUTOMATIC - repeats until STOP is pressed"
                if auto
                else "MANUAL - one pass only"
            ),
            "STEP",
        )
        self.log(
            "Browser view: %s"
            % (
                "VISIBLE (Show Browser is ticked)"
                if as_bool(self.cfg.get("show_browser"))
                else "hidden background mode (Show Browser is off)"
            ),
            "INFO",
        )
        self.log(
            "Speed profile: %s"
            % (
                "FAST (short waits, same safety checks)"
                if as_bool(self.cfg.get("fast_mode", True))
                else "NORMAL (saved waits)"
            ),
            "INFO",
        )

        dry = as_bool(self.cfg.get("dry_run"))
        max_devices = int(self.cfg.get("max_devices", 0) or 0)
        summary_every = max(1, int(self.cfg.get("summary_every", 50) or 50))
        try:
            auto_interval_minutes = max(
                0.0, float(self.cfg.get("auto_interval_minutes", 1.0) or 0)
            )
        except (TypeError, ValueError):
            auto_interval_minutes = 1.0
        auto_interval_ms = int(round(auto_interval_minutes * 60000))
        try:
            empty_wait_ms = max(0, int(self.cfg.get("empty_wait_ms", 60000) or 0))
        except (TypeError, ValueError):
            empty_wait_ms = 60000

        self._open_record_file()

        cycle = 0
        empty_stop = False
        try:
            if dry:
                self.log(
                    "DRY RUN is ON. No device state will be changed.", "WARN"
                )

            while not self.check_stop():
                cycle += 1
                if auto and cycle > 1:
                    wait_ms = empty_wait_ms if empty_stop else auto_interval_ms
                    reason = (
                        "No entries were found; refreshing after the wait"
                        if empty_stop
                        else "Next automatic cycle"
                    )
                    wait_text = (
                        "%.2f minute(s)" % (empty_wait_ms / 60000.0)
                        if empty_stop
                        else "%.2f minute(s)" % auto_interval_minutes
                    )
                    self.status(
                        "%s in %s. Press STOP to end." % (reason, wait_text)
                    )
                    self.log(
                        "%s in %s. Press STOP to end automatic mode."
                        % (reason, wait_text),
                        "STEP",
                    )
                    if not self._wait_before_next_cycle(wait_ms):
                        break
                    empty_stop = False

                if self.check_stop():
                    break

                if auto:
                    self.status("Automatic cycle %d: starting..." % cycle)
                    self.log("=== AUTOMATIC CYCLE %d ===" % cycle, "STEP")
                else:
                    self.status("Manual run: starting...")

                # Every cycle performs a fresh search from page 1.
                self.page_no = 1
                self.stats()
                self.start_browser()
                self.login()
                self.emit_live_count("cycle %d before" % cycle)
                self.apply_filter_and_search()

                processed_ids: set[str] = set()
                no_new_entries = False
                while not self.check_stop():
                    # Wait only for a slow render. An empty list stops immediately.
                    rows = self.wait_for_rows(3.0)
                    if not rows:
                        state = self.table_state()
                        self.log(
                            "No device entries found on page %d "
                            "(Total=%s, Page=%s/%s). Stopping this scan."
                            % (
                                self.page_no,
                                state.get("total", -1),
                                state.get("page", 1),
                                state.get("pages", 1),
                            ),
                            "WARN",
                        )
                        no_new_entries = True
                        break

                    candidates = [
                        row for row in rows if row["id"] not in processed_ids
                    ]
                    if not candidates:
                        self.log(
                            "No new device entries on this page. Already "
                            "recorded devices are not counted again.",
                            "INFO",
                        )
                        no_new_entries = True
                        break

                    page_total = len(candidates)
                    self.emit("PAGE_TOTAL", page_total)
                    self.log(
                        "Page %d: %d device(s) found (recorded: %d)"
                        % (self.page_no, page_total, self.processed),
                        "STEP",
                    )

                    for idx, row in enumerate(candidates, start=1):
                        if self.check_stop():
                            break
                        if max_devices and self.processed >= max_devices:
                            self.log(
                                "Device limit (%d) reached. Only %d faulted device(s) "
                                "were processed. Set Max devices to 0 to process all."
                                % (max_devices, self.processed),
                                "WARN",
                            )
                            self.stop_event.set()
                            break

                        device_id = row["id"]
                        self.emit(
                            "PROGRESS",
                            {"page_done": idx - 1, "page_total": page_total},
                        )
                        self.status(
                            "Page %d: %d/%d | Recorded: %d"
                            % (self.page_no, idx, page_total, self.processed)
                        )

                        if dry:
                            result = {
                                "ok": False,
                                "attempts": 0,
                                "details": "Dry run only. Device was listed but not reset.",
                                "error": "",
                                "device_name": row.get("name", ""),
                                "address": row.get("address", ""),
                                "final_state": "Not changed (dry run)",
                            }
                            is_new = self.add_record(result, device_id, "Dry run")
                        else:
                            result = self._process_with_retries(device_id, row)
                            if result.get("ok"):
                                is_new = self.add_record(result, device_id, "OK")
                                self.log(
                                    "  DONE [%d]: %s" % (self.processed, device_id),
                                    "OK",
                                )
                            else:
                                status = "Stopped" if result.get("stopped") else "Failed"
                                is_new = self.add_record(result, device_id, status)
                                self.log(
                                    "  %s [%d]: %s | %s"
                                    % (
                                        status.upper(),
                                        self.processed,
                                        device_id,
                                        one_line(
                                            result.get("error", "unknown error"), 140
                                        ),
                                    ),
                                    "WARN" if result.get("stopped") else "ERROR",
                                )
                        processed_ids.add(device_id)
                        self.stats()

                        if (
                            is_new
                            and self.processed
                            and self.processed % summary_every == 0
                        ):
                            self.summary(
                                "PROGRESS SUMMARY (%d entries)" % self.processed,
                                "STEP",
                            )

                        if self.check_stop():
                            break
                        if (
                            not dry
                            and not result.get("ok")
                            and not result.get("stopped")
                            and as_bool(self.cfg.get("stop_on_error"))
                        ):
                            self.log(
                                "Stop on repeated failure is enabled. Stopping after "
                                "retries.",
                                "WARN",
                            )
                            self.stop_event.set()
                            break

                    self.emit(
                        "PROGRESS", {"page_done": page_total, "page_total": page_total}
                    )
                    if self.check_stop():
                        break

                    state = self.table_state()
                    if state.get("total", -1) == 0:
                        self.log(
                            "The list is now empty (Total 0 items). "
                            "No further page will be opened.",
                            "WARN",
                        )
                        no_new_entries = True
                        break
                    if not self.next_page():
                        self.log("No further page found. Work complete.", "INFO")
                        break

                self.emit_live_count("cycle %d after" % cycle)

                if self.check_stop():
                    if max_devices and self.processed >= max_devices:
                        reason = (
                            "Device limit (%d) reached; only %d faulted device(s) "
                            "were processed. Set Max devices to 0 for all devices."
                            % (max_devices, self.processed)
                        )
                    else:
                        reason = (
                            "STOP requested; remaining faulted devices were not processed."
                        )
                    self.log(reason, "WARN")

                if auto:
                    self.summary(
                        "CYCLE %d SUMMARY" % cycle,
                        "OK" if not self.failed else "WARN",
                    )
                    if no_new_entries:
                        empty_stop = True

                if not auto:
                    break

                if self.check_stop():
                    self.log(
                        "Automatic mode stopped. No further cycle will start.", "WARN"
                    )
                    break

                # Close before waiting so the next cycle always starts fresh.
                self.close_browser()

        except BrowserClosedError as exc:
            self._abort_reason = str(exc)
            self.stop_event.set()
            self.log(
                "Browser session closed unexpectedly. Stopping safely: %s" % exc,
                "ERROR",
            )
            self.status("Stopped: browser session closed")
        except Exception as exc:
            self._abort_reason = str(exc)
            if self._browser_gone(exc):
                self.stop_event.set()
                self.log(
                    "Browser session closed unexpectedly. Stopping safely: %s" % exc,
                    "ERROR",
                )
                self.status("Stopped: browser session closed")
            else:
                self.log("FATAL: %s" % exc, "ERROR")
                self.log(traceback.format_exc(limit=5), "DEBUG")
                self.emit("ERROR", str(exc))
        finally:
            final_level = "OK" if not self.failed else "WARN"
            self.summary("FINAL SUMMARY", final_level)

            attention = [r for r in self.records if r.status in ("Failed", "Stopped")]
            if attention:
                self.log("Entries needing attention:", "WARN")
            else:
                self.log("No entries failed.", "OK")
            for record in attention:
                self.log(
                    "  %s | %s | attempts=%d | %s"
                    % (
                        record.device_id,
                        record.device_name or "unknown device",
                        record.attempts,
                        record.error or record.details,
                    ),
                    "WARN",
                )

            if self._abort_reason:
                self.log("Run ended early: %s" % self._abort_reason, "WARN")
            self.log("Entry record file: %s" % self._record_path, "INFO")
            self.status(
                "Automatic mode stopped. Full summary is in the log."
                if auto
                else "Finished. Full summary is in the log."
            )

            self.close_browser()
            if self._log_file:
                self._log_file.close()
                self._log_file = None
            if self._record_file:
                self._record_file.close()
                self._record_file = None
            self._csv_writer = None
            self.emit("DONE")


# --------------------------------------------------------------------------- #
# GUI                                                                          #
# --------------------------------------------------------------------------- #

class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("WashCall Device Reset Tool")
        self.root.geometry("1500x960")
        self.root.minsize(1200, 780)

        self.cfg = load_config()
        self.events: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.running_mode: str | None = None
        self.page_total = 1

        self.check_images: dict[str, tk.PhotoImage] = {}
        self._build_ui()
        self._load_cfg_to_ui()
        self.root.after(100, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------- checkbox
    def _make_check_images(self) -> dict[str, tk.PhotoImage]:
        """Create crisp tick indicators so checkboxes never show a cross."""
        size = 18

        def make(checked: bool, disabled: bool = False) -> tk.PhotoImage:
            background = "#f8fafc"
            border = "#8d9cad" if not disabled else "#c9d0d7"
            tick = "#0b57d0" if not disabled else "#b9c1c9"

            matrix = [[background for _ in range(size)] for _ in range(size)]
            for x in range(size):
                matrix[0][x] = border
                matrix[size - 1][x] = border
            for y in range(size):
                matrix[y][0] = border
                matrix[y][size - 1] = border

            if checked:
                # Short stroke: down-right into the corner of the tick.
                for i in range(4):
                    x, y = 5 + i, 9 + i
                    matrix[y][x] = tick
                    matrix[y][x + 1] = tick
                # Long stroke: up-right to the tip of the tick.
                for i in range(7):
                    x, y = 8 + i, 12 - i
                    matrix[y][x] = tick
                    matrix[y + 1][x] = tick

            img = tk.PhotoImage(width=size, height=size)
            img.put(matrix)
            return img

        return {
            "off": make(False),
            "on": make(True),
            "off_disabled": make(False, True),
            "on_disabled": make(True, True),
        }

    def _setup_checkbutton_style(self, style: ttk.Style) -> None:
        self.check_images = self._make_check_images()
        try:
            style.element_create(
                "WCR.Checkbutton.indicator",
                "image",
                self.check_images["off"],
                ("selected", "!disabled", self.check_images["on"]),
                ("disabled", self.check_images["off_disabled"]),
                ("selected", "disabled", self.check_images["on_disabled"]),
                sticky="",
            )
            style.layout(
                "WCR.TCheckbutton",
                [
                    (
                        "Checkbutton.padding",
                        {
                            "children": [
                                (
                                    "WCR.Checkbutton.indicator",
                                    {"side": "left", "sticky": ""},
                                ),
                                ("Checkbutton.label", {"side": "left", "sticky": "w"}),
                            ]
                        },
                    )
                ],
            )
            style.configure(
                "WCR.TCheckbutton",
                background="#f8fafc",
                foreground="#243b53",
                font=("Segoe UI", 10),
                padding=(3, 3),
            )
        except tk.TclError:
            # Keep the native theme if this Tk build rejects a custom element.
            pass

    # --------------------------------------------------------------- build
    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        self._setup_checkbutton_style(style)

        style.configure("App.TFrame", background="#f0f3f7")
        style.configure(
            "Header.TFrame", background="#102a43", padding=(16, 12, 16, 10)
        )
        style.configure(
            "HeaderTitle.TLabel",
            background="#102a43",
            foreground="#ffffff",
            font=("Segoe UI", 16, "bold"),
        )
        style.configure(
            "HeaderSub.TLabel",
            background="#102a43",
            foreground="#b9ccdf",
            font=("Segoe UI", 9),
        )
        style.configure(
            "Card.TLabelframe",
            background="#f8fafc",
            bordercolor="#d5dee8",
            darkcolor="#f8fafc",
            lightcolor="#f8fafc",
        )
        style.configure(
            "Card.TLabelframe.Label",
            background="#f8fafc",
            foreground="#243b53",
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "App.TLabel", background="#f8fafc", foreground="#243b53",
            font=("Segoe UI", 10),
        )
        style.configure(
            "Muted.TLabel", background="#f8fafc", foreground="#6b7a8c",
            font=("Segoe UI", 9),
        )
        style.configure(
            "Status.TLabel",
            background="#f8fafc",
            foreground="#243b53",
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "Accent.TButton",
            background="#0b5cad",
            foreground="#ffffff",
            borderwidth=0,
            focusthickness=0,
            padding=(14, 7),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Accent.TButton",
            background=[("active", "#084b8f"), ("disabled", "#9fb5ca")],
            foreground=[("disabled", "#ffffff")],
        )
        style.configure(
            "Danger.TButton",
            background="#c5221f",
            foreground="#ffffff",
            borderwidth=0,
            focusthickness=0,
            padding=(14, 7),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Danger.TButton",
            background=[("active", "#a61d1a"), ("disabled", "#d6a5a3")],
        )
        style.configure(
            "Neutral.TButton",
            background="#e4eaf1",
            foreground="#243b53",
            borderwidth=0,
            padding=(10, 6),
        )
        style.map("Neutral.TButton", background=[("active", "#d2dce7")])
        style.configure(
            "App.Horizontal.TProgressbar",
            background="#0b5cad",
            troughcolor="#dce4ed",
            bordercolor="#dce4ed",
            lightcolor="#0b5cad",
            darkcolor="#0b5cad",
        )

        root = self.root
        root.configure(bg="#f0f3f7")
        root.columnconfigure(0, weight=1)
        root.rowconfigure(3, weight=1)

        header = ttk.Frame(root, style="Header.TFrame")
        header.grid(row=0, column=0, sticky="ew")
        ttk.Label(
            header,
            text="WashCall Device Reset Tool",
            style="HeaderTitle.TLabel",
        ).pack(side="left")
        ttk.Label(
            header,
            text="   |   Faulted devices  ->  Reset Device State  ->  Save Changes  ->  OK",
            style="HeaderSub.TLabel",
        ).pack(side="left", pady=(6, 0))

        main = ttk.Frame(root, style="App.TFrame", padding=(12, 8, 12, 4))
        main.grid(row=1, column=0, sticky="ew")
        main.columnconfigure(0, weight=1)
        main.columnconfigure(1, weight=1)

        # --- Credentials ----------------------------------------------------
        cred = ttk.LabelFrame(
            main, text="Login / Credentials (saved locally)",
            style="Card.TLabelframe", padding=12,
        )
        cred.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        cred.columnconfigure(1, weight=1)

        self.var_phone = tk.StringVar()
        self.var_password = tk.StringVar()
        self.var_show_pw = tk.BooleanVar(value=False)

        ttk.Label(cred, text="Phone / User ID:", style="App.TLabel").grid(
            row=0, column=0, sticky="w", pady=4
        )
        self.ent_phone = ttk.Entry(cred, textvariable=self.var_phone, width=28)
        self.ent_phone.grid(row=0, column=1, sticky="ew", pady=4)

        ttk.Label(cred, text="Password:", style="App.TLabel").grid(
            row=1, column=0, sticky="w", pady=4
        )
        self.ent_password = ttk.Entry(
            cred, textvariable=self.var_password, show="*", width=28
        )
        self.ent_password.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Checkbutton(
            cred,
            text="Show password",
            variable=self.var_show_pw,
            command=self._toggle_password,
            style="WCR.TCheckbutton",
        ).grid(row=2, column=1, sticky="w", pady=(2, 6))

        btn_row = ttk.Frame(cred, style="App.TFrame")
        btn_row.grid(row=3, column=0, columnspan=2, sticky="ew")
        ttk.Button(
            btn_row, text="Save Credentials",
            command=self._save, style="Accent.TButton",
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btn_row, text="Test Login",
            command=lambda: self._start("login"), style="Neutral.TButton",
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btn_row, text="Inspect / Dump Page",
            command=lambda: self._start("inspect"), style="Neutral.TButton",
        ).pack(side="left", padx=(0, 6))
        ttk.Button(
            btn_row, text="Clear", command=self._clear_credentials,
            style="Neutral.TButton",
        ).pack(side="left")

        ttk.Label(
            cred,
            text="Stored in config.json in this folder. Keep this file private.",
            style="Muted.TLabel",
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        # --- Options --------------------------------------------------------
        opt = ttk.LabelFrame(
            main, text="Run Options", style="Card.TLabelframe", padding=12
        )
        opt.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        opt.columnconfigure(1, weight=1)
        opt.columnconfigure(3, weight=1)

        self.var_state = tk.StringVar()
        self.var_login_url = tk.StringVar()
        self.var_device_url = tk.StringVar()
        self.var_show_browser = tk.BooleanVar()
        self.var_dry = tk.BooleanVar()
        self.var_fast = tk.BooleanVar()
        self.var_stop_err = tk.BooleanVar()
        self.var_delay = tk.IntVar()
        self.var_retry = tk.IntVar()
        self.var_retry_delay = tk.IntVar()
        self.var_summary_every = tk.IntVar()
        self.var_max = tk.IntVar()
        self.var_auto_interval = tk.DoubleVar()
        self.var_empty_wait = tk.IntVar()

        rows = [
            ("State filter:", self.var_state, "entry"),
            ("Delay between devices (ms):", self.var_delay, "spin"),
            ("Retries after failure:", self.var_retry, "spin"),
            ("Retry delay (ms):", self.var_retry_delay, "spin"),
            ("Summary every (entries):", self.var_summary_every, "spin"),
            ("Max devices (0 = all):", self.var_max, "spin"),
            ("Auto scan interval (minutes):", self.var_auto_interval, "floatspin"),
            ("Empty-list wait (ms):", self.var_empty_wait, "spin"),
            ("Login URL:", self.var_login_url, "entry"),
            ("Device URL:", self.var_device_url, "entry"),
        ]
        # Two compact columns keep the terminal tall enough to be useful.
        for i, (label, var, kind) in enumerate(rows):
            row = i // 2
            col = (i % 2) * 2
            ttk.Label(opt, text=label, style="App.TLabel").grid(
                row=row, column=col, sticky="w", pady=2, padx=(0, 6)
            )
            if kind == "floatspin":
                widget = ttk.Spinbox(
                    opt,
                    from_=0,
                    to=1440,
                    increment=0.5,
                    format="%.2f",
                    textvariable=var,
                    width=20,
                )
            elif kind == "spin":
                widget = ttk.Spinbox(
                    opt, from_=0, to=100000, textvariable=var, width=20
                )
            else:
                widget = ttk.Entry(opt, textvariable=var, width=20)
            widget.grid(row=row, column=col + 1, sticky="ew", pady=2, padx=(0, 8))

        flags = ttk.Frame(opt, style="App.TFrame")
        flags.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(10, 2))
        flag_items = [
            ("Show Browser", self.var_show_browser),
            ("Dry run", self.var_dry),
            ("Fast mode (recommended)", self.var_fast),
            ("Stop on repeated failure", self.var_stop_err),
        ]
        for i, (text, var) in enumerate(flag_items):
            ttk.Checkbutton(
                flags, text=text, variable=var, style="WCR.TCheckbutton"
            ).grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 14), pady=3)

        # --- Control / progress --------------------------------------------
        run = ttk.LabelFrame(
            root, text="Control", style="Card.TLabelframe", padding=(12, 10)
        )
        run.grid(row=2, column=0, sticky="ew", padx=12, pady=(10, 2))
        run.columnconfigure(6, weight=1)

        self.btn_start = ttk.Button(
            run, text="START MANUAL", command=self._start_manual,
            style="Accent.TButton",
        )
        self.btn_start.grid(row=0, column=0, padx=(0, 6))
        self.btn_start_auto = ttk.Button(
            run, text="START AUTO", command=self._start_auto,
            style="Accent.TButton",
        )
        self.btn_start_auto.grid(row=0, column=1, padx=(0, 6))
        self.btn_stop = ttk.Button(
            run, text="STOP", command=self._stop, style="Danger.TButton"
        )
        self.btn_stop.grid(row=0, column=2, padx=(0, 6))
        ttk.Button(
            run, text="Close Old Browser", command=self._close_old_browser,
            style="Neutral.TButton",
        ).grid(row=0, column=3, padx=(0, 6))
        ttk.Button(
            run, text="Web Remote (Phone)",
            command=self._start_web_remote, style="Neutral.TButton",
        ).grid(row=0, column=4, padx=(0, 12))

        self.var_status = tk.StringVar(
            value="Ready. Save credentials, then run a dry test first."
        )
        ttk.Label(run, textvariable=self.var_status, style="Status.TLabel").grid(
            row=0, column=6, sticky="w"
        )

        self.progress = ttk.Progressbar(
            run, orient="horizontal", mode="determinate", maximum=100, value=0,
            style="App.Horizontal.TProgressbar",
        )
        self.progress.grid(row=1, column=0, columnspan=7, sticky="ew", pady=(10, 4))

        self.var_stats = tk.StringVar(
            value=(
                "Processed: 0 | OK: 0 | Failed: 0 | Retries: 0 | "
                "Skipped: 0 | Page: 1"
            )
        )
        ttk.Label(run, textvariable=self.var_stats, font=("Consolas", 10)).grid(
            row=2, column=0, columnspan=7, sticky="w"
        )
        self.var_record = tk.StringVar(value="Entry record: not started yet")
        ttk.Label(run, textvariable=self.var_record, style="Muted.TLabel").grid(
            row=3, column=0, columnspan=7, sticky="w", pady=(2, 0)
        )

        # --- Terminal -------------------------------------------------------
        term_frame = ttk.LabelFrame(
            root, text="Terminal / Live Log",
            style="Card.TLabelframe", padding=(8, 6),
        )
        term_frame.grid(
            row=3, column=0, sticky="nsew", padx=12, pady=(8, 12)
        )
        term_frame.columnconfigure(0, weight=1)
        term_frame.rowconfigure(0, weight=1)

        self.terminal = scrolledtext.ScrolledText(
            term_frame,
            height=16,
            font=("Consolas", 11),
            bg="#101820",
            fg="#f2f6fa",
            insertbackground="#f2f6fa",
            wrap="word",
            borderwidth=0,
            highlightthickness=0,
            padx=8,
            pady=6,
        )
        self.terminal.grid(row=0, column=0, sticky="nsew")
        self.terminal.configure(state="disabled")
        for tag, (_label, color) in LOG_TAGS.items():
            self.terminal.tag_configure(tag, foreground=color)

        bar = ttk.Frame(term_frame, style="App.TFrame")
        bar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(
            bar, text="Clear Log", command=self._clear_log,
            style="Neutral.TButton",
        ).pack(side="left")
        ttk.Button(
            bar, text="Open Folder", command=self._open_folder,
            style="Neutral.TButton",
        ).pack(side="left", padx=(6, 0))
        self.var_logpath = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.var_logpath, style="Muted.TLabel").pack(
            side="left", padx=(12, 0)
        )

        self._log(
            "Tool ready. Save credentials, then run a dry test before resetting "
            "live devices.",
            "INFO",
        )

    # ------------------------------------------------------------ cfg <-> ui
    def _load_cfg_to_ui(self) -> None:
        c = self.cfg
        self.var_phone.set(str(c.get("phone", "")))
        self.var_password.set(str(c.get("password", "")))
        self.var_state.set(str(c.get("state_filter", "Faulted")))
        self.var_login_url.set(str(c.get("login_url", "")))
        self.var_device_url.set(str(c.get("device_url", "")))
        self.var_show_browser.set(as_bool(c.get("show_browser")))
        self.var_dry.set(as_bool(c.get("dry_run")))
        self.var_fast.set(as_bool(c.get("fast_mode", True)))
        self.var_stop_err.set(as_bool(c.get("stop_on_error")))
        self.var_delay.set(int(c.get("delay_ms", 150) or 0))
        self.var_retry.set(int(c.get("retry_count", 2) or 0))
        self.var_retry_delay.set(int(c.get("retry_delay_ms", 400) or 0))
        self.var_summary_every.set(int(c.get("summary_every", 50) or 50))
        self.var_max.set(int(c.get("max_devices", 0) or 0))
        self.var_auto_interval.set(float(c.get("auto_interval_minutes", 1.0) or 0))
        self.var_empty_wait.set(int(c.get("empty_wait_ms", 60000) or 0))

    def _ui_to_cfg(self) -> dict:
        c = dict(self.cfg)
        c.update(
            {
                "phone": self.var_phone.get().strip(),
                "password": self.var_password.get(),
                "state_filter": self.var_state.get().strip() or "Faulted",
                "login_url": self.var_login_url.get().strip(),
                "device_url": self.var_device_url.get().strip(),
                "show_browser": self.var_show_browser.get(),
                "dry_run": self.var_dry.get(),
                "fast_mode": self.var_fast.get(),
                "stop_on_error": self.var_stop_err.get(),
                "delay_ms": int(self.var_delay.get() or 0),
                "retry_count": int(self.var_retry.get() or 0),
                "retry_delay_ms": int(self.var_retry_delay.get() or 0),
                "summary_every": max(1, int(self.var_summary_every.get() or 50)),
                "max_devices": int(self.var_max.get() or 0),
                "auto_interval_minutes": round(
                    max(0.0, float(self.var_auto_interval.get() or 0)), 3
                ),
                "empty_wait_ms": max(0, int(self.var_empty_wait.get() or 0)),
            }
        )
        return c

    # --------------------------------------------------------------- actions
    def _save(self) -> None:
        self.cfg = self._ui_to_cfg()
        try:
            save_config(self.cfg)
            self._log("Credentials and options saved to %s" % CONFIG_PATH, "OK")
            messagebox.showinfo(
                "Saved", "Credentials and options were saved to config.json in this folder."
            )
        except Exception as exc:
            self._log("Save failed: %s" % exc, "ERROR")
            messagebox.showerror("Error", str(exc))

    def _clear_credentials(self) -> None:
        self.var_phone.set("")
        self.var_password.set("")
        self.cfg = self._ui_to_cfg()
        save_config(self.cfg)
        self._log("Credentials cleared from the local configuration.", "WARN")

    def _toggle_password(self) -> None:
        self.ent_password.configure(show="" if self.var_show_pw.get() else "*")

    def _start(self, mode: str) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("Busy", "A task is already running.")
            return

        cfg = self._ui_to_cfg()
        if mode in ("manual", "auto", "login", "inspect") and (
            not cfg["phone"] or not cfg["password"]
        ):
            messagebox.showwarning(
                "Credentials missing",
                "Enter Phone/User ID and Password, then click Save Credentials.",
            )
            return

        self.cfg = cfg
        save_config(cfg)
        self.stop_event = threading.Event()
        self.running_mode = mode
        self.btn_start.configure(state="disabled")
        self.btn_start_auto.configure(state="disabled")
        self.btn_stop.configure(state="normal")  # always clickable during a run
        determinate = mode in ("manual", "auto")
        self.progress.configure(
            value=0, mode="determinate" if determinate else "indeterminate"
        )
        if not determinate:
            self.progress.start(12)
        self.var_status.set("Running: %s..." % mode)

        # Close a browser left open by a previous completed run before starting.
        ResetAutomation.close_previous_browser(log=self._log)

        worker = ResetAutomation(cfg, self._emit_threadsafe, self.stop_event)
        targets = {
            "manual": worker.run,
            "auto": lambda: worker.run(auto=True),
            "login": worker.login_only,
            "inspect": worker.inspect,
        }
        target = targets.get(mode, worker.inspect)
        self.worker = threading.Thread(
            target=self._safe_worker, args=(target,), daemon=True
        )
        self.worker.start()

    def _safe_worker(self, target) -> None:
        try:
            target()
        except Exception as exc:
            self._emit_threadsafe("ERROR", str(exc), "ERROR")
            self._emit_threadsafe("DONE", None, None)

    def _start_manual(self) -> None:
        if not as_bool(self.var_dry.get()):
            ok = messagebox.askyesno(
                "Confirm manual reset",
                "This will RESET DEVICE STATE once for all devices matching '%s'.\n\n"
                "A dry run is recommended first. Continue?"
                % (self.var_state.get() or "Faulted"),
            )
            if not ok:
                return
        self._start("manual")

    def _start_auto(self) -> None:
        interval = int(self.var_auto_interval.get() or 0)
        if not as_bool(self.var_dry.get()):
            ok = messagebox.askyesno(
                "Confirm automatic reset",
                "This will REPEAT the reset cycle for devices matching '%s' every "
                "%d ms until you press STOP.\n\n"
                "Make sure Max devices is 0 for continuous operation. Continue?"
                % (self.var_state.get() or "Faulted", interval),
            )
            if not ok:
                return
        self._log(
            "Automatic mode requested. Press STOP at any time to end the loop.",
            "STEP",
        )
        self._start("auto")

    def _stop(self) -> None:
        if not (self.worker and self.worker.is_alive()):
            self._log("No active task to stop.", "WARN")
            return
        self.stop_event.set()
        # STOP stays enabled so it can be pressed again if needed.
        self._log(
            "STOP requested. The current device will finish safely and no further "
            "automatic cycle will start.",
            "WARN",
        )

    def _close_old_browser(self) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning(
                "Busy", "A task is running. Use STOP first, then close the browser."
            )
            return
        if ResetAutomation.close_previous_browser(log=self._log):
            self._log("Old browser session closed.", "OK")
        else:
            self._log("No old browser session is open.", "INFO")

    def _start_web_remote(self) -> None:
        """Launch web_app.py in a separate console for phone/remote control."""
        web_app = os.path.join(BASE_DIR, "web_app.py")
        if not os.path.exists(web_app):
            messagebox.showerror("Web remote", "web_app.py was not found in this folder.")
            return
        try:
            flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            subprocess.Popen(
                [sys.executable, web_app],
                cwd=BASE_DIR,
                creationflags=flags,
            )
            self._log(
                "Web remote starting. Open the URL shown in its window on your phone.",
                "STEP",
            )
            messagebox.showinfo(
                "Web remote",
                "Web remote server is starting in a new window.\n\n"
                "Open the printed URL on your phone (same Wi-Fi), or the public "
                "URL if this tool is running on a server.",
            )
        except Exception as exc:
            self._log("Web remote could not start: %s" % exc, "ERROR")
            messagebox.showerror("Web remote", str(exc))

    def _emit_threadsafe(self, kind, data=None, level=None) -> None:
        self.events.put((kind, data, level))

    # ------------------------------------------------------------- events
    def _poll_events(self) -> None:
        try:
            while True:
                kind, data, level = self.events.get_nowait()
                self._handle_event(kind, data, level)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _handle_event(self, kind, data, level) -> None:
        if kind == "LOG":
            self._log(str(data), level or "INFO")
        elif kind == "STATUS":
            self.var_status.set(str(data))
        elif kind == "STATS":
            total = int(data.get("processed", 0))
            self.var_stats.set(
                "Processed: %d | OK: %d | Failed: %d | Retries: %d | "
                "Skipped: %d | Page: %d"
                % (
                    total,
                    int(data["ok"]),
                    int(data["failed"]),
                    int(data["retries"]),
                    int(data["skipped"]),
                    int(data["page"]),
                )
            )
        elif kind == "PAGE_TOTAL":
            self.page_total = max(1, int(data or 1))
            self.progress.configure(
                mode="determinate", maximum=self.page_total, value=0
            )
        elif kind == "PROGRESS":
            self.progress.configure(
                value=int(data.get("page_done", 0)),
                maximum=max(1, int(data.get("page_total", 1))),
            )
        elif kind == "ERROR":
            messagebox.showerror("Automation error", str(data))
        elif kind == "DONE":
            self.progress.stop()
            self.btn_start.configure(state="normal")
            self.btn_start_auto.configure(state="normal")
            self.btn_stop.configure(state="normal")  # remain usable
            self.worker = None
        elif kind == "LOGFILE":
            self.var_logpath.set(str(data))
        elif kind == "RECORDFILE":
            self.var_record.set("Entry record: %s" % data)

    def _log(self, text: str, level: str = "INFO") -> None:
        tag = level if level in LOG_TAGS else "INFO"
        self.terminal.configure(state="normal")
        self.terminal.insert("end", text + "\n", tag)
        self.terminal.see("end")
        self.terminal.configure(state="disabled")

    def _clear_log(self) -> None:
        self.terminal.configure(state="normal")
        self.terminal.delete("1.0", "end")
        self.terminal.configure(state="disabled")

    def _open_folder(self) -> None:
        try:
            os.startfile(BASE_DIR)  # noqa: S606 - Windows only
        except Exception as exc:
            messagebox.showerror("Error", str(exc))

    def _on_close(self) -> None:
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(
                "Exit", "A task is running. Stop it and exit?"
            ):
                return
            self.stop_event.set()
            self._log("Exit requested after the current device.", "WARN")
        try:
            ResetAutomation.close_previous_browser()
        except Exception:
            pass
        self.root.destroy()


# --------------------------------------------------------------------------- #

def main() -> None:
    enable_dpi_awareness()
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(DEBUG_DIR, exist_ok=True)
    root = tk.Tk()
    # Match Tk's point-based fonts to the real monitor DPI for crisp text.
    try:
        dpi = float(root.winfo_fpixels("1i"))
        if dpi > 0:
            root.tk.call("tk", "scaling", dpi / 72.0)
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
