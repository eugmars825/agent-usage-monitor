"""Live Claude Pro usage for Headroom.

Signs in to your Claude account with the same browser sign-in Claude Code uses
(OAuth with PKCE, answered on a one-off localhost port), keeps the sign-in in
Windows Credential Manager, renews it on its own, and reads the 5-hour and
weekly limits that claude.ai shows under Settings > Usage.

The usage endpoint is not a public, documented API. If Anthropic changes it,
this module reports the error and the manual "Sync Claude Pro" dialog still
works as before.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

# --- Claude endpoints (the same ones Claude Code and SessionWatcher use) ---
CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
AUTHORIZE_URL = "https://claude.ai/oauth/authorize"
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
PROFILE_URL = "https://api.anthropic.com/api/oauth/profile"
SCOPES = "org:create_api_key user:profile user:inference"
OAUTH_BETA = "oauth-2025-04-20"
USER_AGENT = "claude-cli/2.1.300 (external, cli)"

CRED_TARGET = "AIAgentUsageMonitor:ClaudePro"
SYNC_KEY = "claude_pro::primary"
PRIMARY_ACCOUNT_ID = "primary"

POLL_INTERVAL_SEC = 120          # how often usage is read while signed in
MIN_MANUAL_GAP_SEC = 20          # "Refresh now" is ignored if the last read is this fresh
RENEW_MARGIN_SEC = 300           # renew the sign-in this long before it expires
SIGN_IN_TIMEOUT_SEC = 300        # how long the browser sign-in may take
HTTP_TIMEOUT_SEC = 15


def normalize_account_id(account_id: str | None) -> str:
    raw = str(account_id or "").strip()
    if not raw or raw.lower() == PRIMARY_ACCOUNT_ID:
        return PRIMARY_ACCOUNT_ID
    cleaned = "".join(ch for ch in raw if ch.isalnum() or ch in ("_", "-"))
    return cleaned or PRIMARY_ACCOUNT_ID


def credential_target_for_account(account_id: str | None = PRIMARY_ACCOUNT_ID) -> str:
    """Return Windows Credential Manager target name for a Claude Pro/Max account.

    Legacy single-account target 'AIAgentUsageMonitor:ClaudePro' is preserved for 'primary'.
    """
    acct = normalize_account_id(account_id)
    if acct == PRIMARY_ACCOUNT_ID:
        return CRED_TARGET
    return f"{CRED_TARGET}:{acct}"


def sync_key_for_account(account_id: str | None = PRIMARY_ACCOUNT_ID) -> str:
    acct = normalize_account_id(account_id)
    return f"claude_pro::{acct}"


class ClaudeAuthError(Exception):
    """The sign-in is no longer valid (needs a new browser sign-in)."""


class _SignInCancelled(Exception):
    """Internal sentinel raised when the user cancels a pending browser sign-in."""


class ClaudeHttpError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# Credential storage
class MemoryCredentialStore:
    """Used for tests and on non-Windows systems. Nothing touches disk."""

    def __init__(self) -> None:
        self._value: str | None = None

    def read(self) -> str | None:
        return self._value

    def write(self, value: str) -> None:
        self._value = value

    def delete(self) -> None:
        self._value = None


class WindowsCredentialStore:
    """Generic credential in Windows Credential Manager (per user, this PC)."""

    def __init__(self, target: str = CRED_TARGET) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self.target = target

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        self._CRED = CREDENTIALW
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self._read = adv.CredReadW
        self._read.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
        self._read.restype = wintypes.BOOL
        self._write = adv.CredWriteW
        self._write.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
        self._write.restype = wintypes.BOOL
        self._delete = adv.CredDeleteW
        self._delete.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._delete.restype = wintypes.BOOL
        self._free = adv.CredFree
        self._free.argtypes = [ctypes.c_void_p]
        self._free.restype = None

    def read(self) -> str | None:
        ct = self._ctypes
        pcred = ct.POINTER(self._CRED)()
        if not self._read(self.target, 1, 0, ct.byref(pcred)):
            return None
        try:
            cred = pcred.contents
            raw = ct.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
            return raw.decode("utf-8")
        finally:
            self._free(pcred)

    def write(self, value: str) -> None:
        ct = self._ctypes
        blob = value.encode("utf-8")
        if len(blob) > 2560:
            raise ValueError("Claude sign-in is too large for Credential Manager")
        buf = (ct.c_ubyte * len(blob)).from_buffer_copy(blob)
        cred = self._CRED()
        cred.Type = 1  # CRED_TYPE_GENERIC
        cred.TargetName = self.target
        cred.Comment = "Headroom - Claude Pro sign-in"
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ct.cast(buf, ct.POINTER(ct.c_ubyte))
        cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE (this user, this PC)
        cred.UserName = "claude"
        if not self._write(ct.byref(cred), 0):
            raise OSError(ct.get_last_error(), "CredWriteW failed")

    def delete(self) -> None:
        self._delete(self.target, 1, 0)


def default_credential_store(target: str = CRED_TARGET) -> Any:
    if sys.platform == "win32":
        try:
            return WindowsCredentialStore(target=target)
        except Exception:
            pass
    return MemoryCredentialStore()


# Small HTTP helpers
HttpFn = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


def _urllib_http(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as exc:
        try:
            data = exc.read()
        except Exception:
            data = b""
        return int(exc.code), data
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ClaudeHttpError(0, "Offline or could not reach Claude. Check your connection and retry.") from None


def _short_error(status: int, body: bytes) -> str:
    msg = ""
    try:
        doc = json.loads(body.decode("utf-8", "ignore"))
        if isinstance(doc, dict):
            err = doc.get("error")
            if isinstance(err, dict):
                msg = str(err.get("message") or err.get("type") or "")
            elif err:
                msg = str(doc.get("error_description") or err)
    except Exception:
        msg = ""
    msg = msg.strip()[:120]
    return f"Claude returned HTTP {status}" + (f": {msg}" if msg else "")


# PKCE + parsing (pure functions, unit tested)
def make_pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def find_alternate_browser() -> tuple[str, str] | None:
    """Return (label, exe_path) for an installed Chromium browser different from the default."""
    prog_id = ""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice",
            ) as key:
                prog_id = str(winreg.QueryValueEx(key, "ProgId")[0] or "").lower()
        except Exception:
            prog_id = ""
    candidates = (
        ("Edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "msedge"),
        ("Edge", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", "msedge"),
        ("Chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe", "chrome"),
        ("Chrome", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe", "chrome"),
        ("Chrome", str(Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "Application" / "chrome.exe"), "chrome"),
    )
    for label, exe_path, match_token in candidates:
        if match_token in prog_id:
            continue
        if Path(exe_path).is_file():
            return (label, exe_path)
    return None


def open_url_in_browser(
    url: str,
    browser_exe: str | None = None,
    fallback_open: Callable[[str], Any] = webbrowser.open,
) -> None:
    """Open url in a specific browser executable if provided, else the default browser."""
    if browser_exe and Path(browser_exe).is_file():
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(
            [browser_exe, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
        return
    fallback_open(url)


def build_authorize_url(redirect_uri: str, challenge: str, state: str) -> str:
    params = {
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
    }
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def _parse_ts(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        if num <= 0:
            return None
        return num / 1000.0 if num > 1e12 else num
    try:
        txt = str(val).strip().replace("Z", "+00:00")
        return datetime.fromisoformat(txt).timestamp()
    except Exception:
        return None


def _parse_window(win: Any) -> dict[str, float | None] | None:
    if not isinstance(win, dict):
        return None
    raw = win.get("utilization_precise", win.get("utilization"))
    if raw is None:
        return None
    try:
        used = float(raw)
    except (TypeError, ValueError):
        return None
    used = max(0.0, min(100.0, used))
    return {"used_percent": used, "resets_at": _parse_ts(win.get("resets_at"))}


def parse_usage_response(doc: Any) -> dict[str, dict[str, float | None]]:
    """Return {"5h": {...}, "7d": {...}} from /api/oauth/usage (either may be missing)."""
    out: dict[str, dict[str, float | None]] = {}
    if not isinstance(doc, dict):
        return out
    five = _parse_window(doc.get("five_hour"))
    if five is not None:
        out["5h"] = five
    seven = _parse_window(doc.get("seven_day"))
    if seven is not None:
        out["7d"] = seven
    return out


def usage_to_quota_sync(
    usage: dict[str, dict[str, float | None]],
    now: float,
    existing: dict[str, Any] | None = None,
    plan: str = "",
) -> dict[str, Any]:
    """Convert parsed usage into the app's quota_sync entry (same shape as the manual sync)."""
    entry: dict[str, Any] = dict(existing or {})
    plan_clean = str(plan or "").strip()
    for key in ("5h", "7d"):
        win = usage.get(key)
        if not win:
            continue
        used = float(win.get("used_percent") or 0.0)
        item: dict[str, Any] = {
            "left_percent": round(max(0.0, 100.0 - used), 2),
            "anchored_at": float(now),
            "source": "live",
        }
        if plan_clean:
            item["plan"] = plan_clean
        if win.get("resets_at"):
            item["resets_at"] = float(win["resets_at"])  # type: ignore[arg-type]
        entry[key] = item
    return entry


# Status shown in Settings, menus, etc.
@dataclass
class ClaudeLiveStatus:
    signed_in: bool = False
    signing_in: bool = False
    email: str = ""
    plan: str = ""
    last_ok_at: float | None = None
    last_error: str = ""
    usage: dict[str, dict[str, float | None]] = field(default_factory=dict)
    account_id: str = PRIMARY_ACCOUNT_ID
    display_name: str = ""
    pending_authorize_url: str = ""  # in-memory only; never written to disk or logs

    def short_line(self) -> str:
        plan_lbl = f"Claude {self.plan}" if self.plan else "Claude Pro"
        if self.signing_in:
            return "Claude: finishing sign-in in your browser..."
        if not self.signed_in:
            return "Sign in with Claude..."
        five = self.usage.get("5h") or {}
        week = self.usage.get("7d") or {}
        if five or week:
            parts = []
            if five:
                parts.append(f"5h {float(five.get('used_percent') or 0):.0f}%")
            if week:
                parts.append(f"week {float(week.get('used_percent') or 0):.0f}%")
            return f"{plan_lbl}: " + " / ".join(parts) + " used"
        if self.last_error:
            return f"{plan_lbl}: " + self.last_error[:48]
        return f"{plan_lbl}: reading usage..."


# The live client
class ClaudeLiveClient:
    def __init__(
        self,
        on_usage: Callable[[dict[str, dict[str, float | None]], float], None],
        on_status: Callable[[ClaudeLiveStatus], None] | None = None,
        store: Any = None,
        http: HttpFn | None = None,
        open_browser: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.time,
        account_id: str = PRIMARY_ACCOUNT_ID,
        display_name: str = "",
    ) -> None:
        self.account_id = normalize_account_id(account_id)
        self.display_name = str(display_name or "").strip()
        self.credential_target = getattr(store, "target", credential_target_for_account(self.account_id))
        self._on_usage = on_usage
        self._on_status = on_status
        self._store = store if store is not None else default_credential_store(credential_target_for_account(self.account_id))
        self._http: HttpFn = http or _urllib_http
        self._open_browser = open_browser or webbrowser.open
        self._clock = clock
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._cancel_event = threading.Event()
        self._done_event: threading.Event | None = None
        self._sign_in_browser_exe: str | None = None
        self._thread: threading.Thread | None = None
        self._backoff_until = 0.0
        self._last_poll = 0.0
        self.status = ClaudeLiveStatus(account_id=self.account_id, display_name=self.display_name)
        creds = self._load_creds()
        if creds:
            self.status.signed_in = True
            self.status.email = str(creds.get("email") or "")
            self.status.plan = str(creds.get("plan") or "")

    # Credentials
    def _load_creds(self) -> dict[str, Any] | None:
        try:
            raw = self._store.read()
        except Exception:
            return None
        if not raw:
            return None
        try:
            doc = json.loads(raw)
        except Exception:
            return None
        if not isinstance(doc, dict) or not doc.get("refresh_token"):
            return None
        return doc

    def _save_creds(self, doc: dict[str, Any]) -> None:
        self._store.write(json.dumps(doc, separators=(",", ":")))

    def _creds_from_token_response(self, tok: dict[str, Any], prev: dict[str, Any] | None) -> dict[str, Any]:
        now = self._clock()
        access = str(tok.get("access_token") or "")
        if not access:
            raise ClaudeAuthError("Claude did not return a sign-in token")
        refresh = str(tok.get("refresh_token") or (prev or {}).get("refresh_token") or "")
        try:
            expires_in = float(tok.get("expires_in") or 3600)
        except (TypeError, ValueError):
            expires_in = 3600.0
        email = ""
        acct = tok.get("account")
        if isinstance(acct, dict):
            email = str(acct.get("email_address") or acct.get("email") or "")
        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": now + expires_in,
            "email": email or str((prev or {}).get("email") or ""),
            "plan": str((prev or {}).get("plan") or ""),
        }

    # Status
    def _emit_status(self) -> None:
        if self._on_status is not None:
            try:
                self._on_status(self.status)
            except Exception:
                pass

    # Lifecycle
    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="ClaudeLiveThread", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh_now(self, force: bool = False) -> None:
        if force or self._clock() - self._last_poll >= MIN_MANUAL_GAP_SEC:
            self._backoff_until = 0.0
            self._last_poll = 0.0
            self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            if self.status.signed_in and self._clock() >= self._backoff_until:
                self.poll_once()
            self._wake.wait(timeout=POLL_INTERVAL_SEC)
            self._wake.clear()

    # Sign in / out
    def sign_in(self, browser_exe: str | None = None) -> None:
        """Start the browser sign-in on a background thread (or reopen if already waiting)."""
        reopen_url = ""
        with self._lock:
            if self.status.signing_in:
                reopen_url = self.status.pending_authorize_url
                if not reopen_url:
                    return
            else:
                self._cancel_event.clear()
                self._sign_in_browser_exe = browser_exe
                self.status.signing_in = True
                self.status.last_error = ""
                self.status.pending_authorize_url = ""
        if reopen_url:
            try:
                open_url_in_browser(reopen_url, browser_exe=browser_exe, fallback_open=self._open_browser)
            except Exception:
                pass
            return
        self._emit_status()
        threading.Thread(target=self._sign_in_worker, name="ClaudeSignInThread", daemon=True).start()

    def cancel_sign_in(self) -> None:
        """Cancel a pending browser sign-in and unblock its local callback server."""
        self._cancel_event.set()
        done_ev = self._done_event
        if done_ev is not None:
            done_ev.set()
        with self._lock:
            self.status.signing_in = False
            self.status.pending_authorize_url = ""
            self.status.last_error = ""
        self._emit_status()

    def reopen_sign_in(self, browser_exe: str | None = None) -> bool:
        """Reopen the active authorize URL (optionally in another browser) or start a new sign-in."""
        with self._lock:
            pending_url = self.status.pending_authorize_url if self.status.signing_in else ""
        if pending_url:
            open_url_in_browser(pending_url, browser_exe=browser_exe, fallback_open=self._open_browser)
            return True
        self.sign_in(browser_exe=browser_exe)
        return True

    def _sign_in_worker(self) -> None:
        try:
            self.complete_sign_in(self._wait_for_browser_code)
            with self._lock:
                self.status.signing_in = False
                self.status.pending_authorize_url = ""
            self._emit_status()
            self.refresh_now(force=True)
        except _SignInCancelled:
            with self._lock:
                self.status.signing_in = False
                self.status.pending_authorize_url = ""
                self.status.last_error = ""
            self._emit_status()
        except Exception as exc:
            with self._lock:
                self.status.signing_in = False
                self.status.pending_authorize_url = ""
                self.status.last_error = str(exc)[:160] or "Sign-in failed"
            self._emit_status()

    def complete_sign_in(self, get_code: Callable[[str, str], tuple[str, str]]) -> None:
        """Run the PKCE exchange. get_code(challenge, state) returns (code, redirect_uri)."""
        verifier, challenge = make_pkce_pair()
        state = secrets.token_urlsafe(24)
        code, redirect_uri = get_code(challenge, state)
        if "#" in code:  # Claude can append "#state" to the code
            code, _, returned_state = code.partition("#")
            if returned_state and returned_state != state:
                raise ClaudeAuthError("Sign-in answer did not match (state mismatch)")
        body = json.dumps({
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": CLIENT_ID,
            "code_verifier": verifier,
            "state": state,
        }).encode("utf-8")
        status, data = self._http("POST", TOKEN_URL, self._json_headers(), body)
        if status != 200:
            raise ClaudeAuthError(_short_error(status, data))
        tok = json.loads(data.decode("utf-8"))
        creds = self._creds_from_token_response(tok, None)
        creds["plan"] = self._read_plan(creds["access_token"]) or creds.get("plan", "")
        self._save_creds(creds)
        with self._lock:
            self.status.signed_in = True
            self.status.email = creds.get("email", "")
            self.status.plan = creds.get("plan", "")
            self.status.last_error = ""
        self._emit_status()

    def _wait_for_browser_code(self, challenge: str, state: str) -> tuple[str, str]:
        result: dict[str, str] = {}
        done = threading.Event()

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:  # keep the console quiet
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/callback":
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("error"):
                    result["error"] = (qs.get("error_description") or qs["error"])[0]
                elif qs.get("state", [""])[0] != state:
                    result["error"] = "state mismatch"
                else:
                    result["code"] = qs.get("code", [""])[0]
                ok = "code" in result and result["code"]
                msg = (
                    "Signed in. You can close this tab and go back to AI Usage Monitor."
                    if ok
                    else "Sign-in did not finish: " + html.escape(result.get("error", "no code"))
                )
                page = (
                    "<!doctype html><meta charset=utf-8><title>AI Usage Monitor</title>"
                    "<body style='font-family:Segoe UI,sans-serif;background:#1C1C1E;color:#F5F5F7;"
                    "display:flex;align-items:center;justify-content:center;height:100vh;margin:0'>"
                    f"<div style='text-align:center'><div style='font-size:42px'>{'&#10003;' if ok else '&#9888;'}</div>"
                    f"<p style='font-size:16px'>{msg}</p></div></body>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                done.set()

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        server_v6: ThreadingHTTPServer | None = None
        try:
            class _IPv6HTTPServer(ThreadingHTTPServer):
                address_family = socket.AF_INET6

            server_v6 = _IPv6HTTPServer(("::1", port), _Handler)
        except OSError:
            server_v6 = None
        redirect_uri = f"http://localhost:{port}/callback"
        auth_url = build_authorize_url(redirect_uri, challenge, state)
        t = threading.Thread(target=server.serve_forever, name="ClaudeSignInServer", daemon=True)
        t.start()
        if server_v6 is not None:
            threading.Thread(target=server_v6.serve_forever, name="ClaudeSignInServerV6", daemon=True).start()
        self._done_event = done
        with self._lock:
            self.status.pending_authorize_url = auth_url
        self._emit_status()
        try:
            if self._cancel_event.is_set():
                raise _SignInCancelled()
            open_url_in_browser(auth_url, browser_exe=self._sign_in_browser_exe, fallback_open=self._open_browser)
            if not done.wait(timeout=SIGN_IN_TIMEOUT_SEC):
                raise ClaudeAuthError("Sign-in timed out (no answer from the browser)")
        finally:
            self._done_event = None
            with self._lock:
                self.status.pending_authorize_url = ""
            server.shutdown()
            server.server_close()
            if server_v6 is not None:
                try:
                    server_v6.shutdown()
                    server_v6.server_close()
                except Exception:
                    pass
        if self._cancel_event.is_set():
            raise _SignInCancelled()
        if result.get("error") or not result.get("code"):
            raise ClaudeAuthError("Sign-in did not finish: " + result.get("error", "no code"))
        return result["code"], redirect_uri

    def sign_out(self) -> None:
        try:
            self._store.delete()
        except Exception:
            pass
        with self._lock:
            self.status = ClaudeLiveStatus(account_id=self.account_id, display_name=self.display_name)
        self._emit_status()

    def export_undo_snapshot(self) -> dict[str, Any] | None:
        """Capture an IN-MEMORY ONLY snapshot for sign-out undo. Never write to disk or logs."""
        raw: str | None = None
        try:
            raw = self._store.read()
        except Exception:
            raw = None
        with self._lock:
            st = self.status
            if not raw and not st.signed_in:
                return None
            return {
                "account_id": self.account_id,
                "display_name": self.display_name,
                "target": self.credential_target,
                "raw_creds": raw,
                "email": st.email,
                "plan": st.plan,
                "last_ok_at": st.last_ok_at,
                "usage": {k: dict(v) for k, v in st.usage.items()},
                "signed_in": st.signed_in,
            }

    def restore_undo_snapshot(self, snapshot: dict[str, Any] | None) -> bool:
        """Restore an in-memory sign-out snapshot back into Credential Manager."""
        if not isinstance(snapshot, dict):
            return False
        raw = snapshot.get("raw_creds")
        if not raw or not isinstance(raw, str):
            return False
        try:
            self._store.write(raw)
        except Exception:
            return False
        usage_copy = {
            str(k): dict(v)
            for k, v in (snapshot.get("usage") or {}).items()
            if isinstance(v, dict)
        }
        with self._lock:
            self.display_name = str(snapshot.get("display_name") or self.display_name)
            self.status = ClaudeLiveStatus(
                signed_in=True,
                signing_in=False,
                email=str(snapshot.get("email") or ""),
                plan=str(snapshot.get("plan") or ""),
                last_ok_at=snapshot.get("last_ok_at"),
                last_error="",
                usage=usage_copy,
                account_id=self.account_id,
                display_name=self.display_name,
            )
        if usage_copy and snapshot.get("last_ok_at") is not None:
            try:
                self._on_usage(usage_copy, float(snapshot["last_ok_at"]))
            except Exception:
                pass
        self._emit_status()
        return True

    # Polling
    def _json_headers(self) -> dict[str, str]:
        return {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT}

    def _api_headers(self, access: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {access}",
            "anthropic-beta": OAUTH_BETA,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }

    def _renew(self, creds: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps({
            "grant_type": "refresh_token",
            "refresh_token": creds.get("refresh_token", ""),
            "client_id": CLIENT_ID,
        }).encode("utf-8")
        status, data = self._http("POST", TOKEN_URL, self._json_headers(), body)
        if status in (400, 401):
            raise ClaudeAuthError("Sign-in expired. Click Sign in with Claude to reconnect.")
        if status != 200:
            raise ClaudeHttpError(status, _short_error(status, data))
        new = self._creds_from_token_response(json.loads(data.decode("utf-8")), creds)
        self._save_creds(new)
        return new

    def _read_plan(self, access: str) -> str:
        try:
            status, data = self._http("GET", PROFILE_URL, self._api_headers(access), None)
            if status != 200:
                return ""
            doc = json.loads(data.decode("utf-8"))
        except Exception:
            return ""
        org = doc.get("organization") if isinstance(doc, dict) else None
        acct = doc.get("account") if isinstance(doc, dict) else None
        if isinstance(acct, dict) and acct.get("has_claude_max"):
            return "Max"
        if isinstance(acct, dict) and acct.get("has_claude_pro"):
            return "Pro"
        if isinstance(org, dict) and org.get("organization_type"):
            return str(org["organization_type"]).replace("claude_", "").title()
        return ""

    def poll_once(self) -> bool:
        """Read usage once. Returns True on success. Safe to call from any thread."""
        self._last_poll = self._clock()
        creds = self._load_creds()
        if not creds:
            with self._lock:
                self.status.signed_in = False
            self._emit_status()
            return False
        try:
            if float(creds.get("expires_at") or 0) - self._clock() < RENEW_MARGIN_SEC:
                creds = self._renew(creds)
            status, data = self._http("GET", USAGE_URL, self._api_headers(creds["access_token"]), None)
            if status == 401:
                creds = self._renew(creds)
                status, data = self._http("GET", USAGE_URL, self._api_headers(creds["access_token"]), None)
            if status == 401:
                raise ClaudeAuthError("Sign-in expired. Click Sign in with Claude to reconnect.")
            if status != 200:
                raise ClaudeHttpError(status, _short_error(status, data))
            usage = parse_usage_response(json.loads(data.decode("utf-8")))
            if not usage:
                raise ClaudeHttpError(200, "Claude returned no 5-hour or weekly quota numbers. Try Retry or Manual entry.")
        except ClaudeAuthError as exc:
            try:
                self._store.delete()
            except Exception:
                pass
            with self._lock:
                self.status = ClaudeLiveStatus(
                    last_error=str(exc),
                    account_id=self.account_id,
                    display_name=self.display_name,
                )
            self._emit_status()
            return False
        except ClaudeHttpError as exc:
            # 403/429/5xx/network: keep the sign-in, back off and try again later.
            delay = 600 if exc.status == 429 else (300 if exc.status in (0, 403) else 180)
            self._backoff_until = self._clock() + delay
            with self._lock:
                self.status.last_error = str(exc)
            self._emit_status()
            return False
        except Exception as exc:  # malformed JSON etc.
            self._backoff_until = self._clock() + 180
            with self._lock:
                self.status.last_error = f"Unexpected answer from Claude ({type(exc).__name__})"
            self._emit_status()
            return False

        now = self._clock()
        with self._lock:
            self.status.signed_in = True
            self.status.usage = usage
            self.status.last_ok_at = now
            self.status.last_error = ""
            self.status.email = str(creds.get("email") or self.status.email)
            self.status.plan = str(creds.get("plan") or self.status.plan)
        try:
            self._on_usage(usage, now)
        except Exception:
            pass
        self._emit_status()
        return True


# Multi-account OAuth pool
class ClaudeLivePool:
    """Manages N Claude Pro/Max accounts using isolated Credential Manager targets.

    - 'primary' uses legacy target 'AIAgentUsageMonitor:ClaudePro'.
    - Additional accounts use 'AIAgentUsageMonitor:ClaudePro:<acct_id>'.
    - Tokens live strictly in Windows Credential Manager (never in config.json or logs).
    """

    def __init__(
        self,
        on_usage: Callable[[str, dict[str, dict[str, float | None]], float], None] | None = None,
        on_status: Callable[[str, ClaudeLiveStatus], None] | None = None,
        store_factory: Callable[[str], Any] | None = None,
        http: HttpFn | None = None,
        open_browser: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.time,
        account_ids: list[str] | tuple[str, ...] | None = None,
        display_names: dict[str, str] | None = None,
    ) -> None:
        self._on_usage = on_usage
        self._on_status = on_status
        self._store_factory = store_factory or (
            lambda acct_id: default_credential_store(credential_target_for_account(acct_id))
        )
        self._http: HttpFn = http or _urllib_http
        self._open_browser = open_browser or webbrowser.open
        self._clock = clock
        self._lock = threading.RLock()
        self._started = False
        self._clients: dict[str, ClaudeLiveClient] = {}
        names = dict(display_names or {})
        initial_ids = list(account_ids) if account_ids is not None else [PRIMARY_ACCOUNT_ID]
        for raw_id in initial_ids:
            aid = normalize_account_id(raw_id)
            self._ensure_client_locked(aid, display_name=names.get(aid, ""))

    def _ensure_client_locked(self, account_id: str, display_name: str = "") -> ClaudeLiveClient:
        aid = normalize_account_id(account_id)
        existing = self._clients.get(aid)
        if existing is not None:
            if display_name:
                existing.display_name = display_name
                existing.status.display_name = display_name
            return existing
        store = self._store_factory(aid)

        def _usage_cb(usage: dict[str, dict[str, float | None]], ts: float, _aid: str = aid) -> None:
            if self._on_usage is not None:
                self._on_usage(_aid, usage, ts)

        def _status_cb(status: ClaudeLiveStatus, _aid: str = aid) -> None:
            if self._on_status is not None:
                self._on_status(_aid, status)

        client = ClaudeLiveClient(
            on_usage=_usage_cb,
            on_status=_status_cb,
            store=store,
            http=self._http,
            open_browser=self._open_browser,
            clock=self._clock,
            account_id=aid,
            display_name=display_name,
        )
        self._clients[aid] = client
        if self._started:
            client.start()
        return client

    def _allocate_account_id_locked(self) -> str:
        primary = self._clients.get(PRIMARY_ACCOUNT_ID)
        if primary is None or (not primary.status.signed_in and not primary.status.signing_in):
            return PRIMARY_ACCOUNT_ID
        idx = 2
        while f"acct_{idx}" in self._clients:
            idx += 1
        return f"acct_{idx}"

    def add_account(self, account_id: str, display_name: str = "") -> ClaudeLiveClient:
        with self._lock:
            return self._ensure_client_locked(account_id, display_name=display_name)

    def get_client(self, account_id: str) -> ClaudeLiveClient | None:
        aid = normalize_account_id(account_id)
        with self._lock:
            return self._clients.get(aid)

    def start(self) -> None:
        with self._lock:
            self._started = True
            clients = list(self._clients.values())
        for client in clients:
            client.start()

    def stop(self) -> None:
        with self._lock:
            self._started = False
            clients = list(self._clients.values())
        for client in clients:
            client.stop()

    def sign_in_account(
        self,
        account_id: str | None = None,
        display_name: str = "",
        browser_exe: str | None = None,
    ) -> str:
        """Start user-initiated browser PKCE sign-in for an account and return its account_id."""
        with self._lock:
            if account_id is None or not str(account_id).strip():
                aid = self._allocate_account_id_locked()
            else:
                aid = normalize_account_id(account_id)
            client = self._ensure_client_locked(aid, display_name=display_name)
        client.sign_in(browser_exe=browser_exe)
        return aid

    def cancel_sign_in_account(self, account_id: str) -> bool:
        """Cancel a pending browser sign-in for one account."""
        aid = normalize_account_id(account_id)
        with self._lock:
            client = self._clients.get(aid)
        if client is None:
            return False
        client.cancel_sign_in()
        return True

    def reopen_sign_in_account(self, account_id: str, browser_exe: str | None = None) -> bool:
        """Reopen the pending authorize URL (optionally in another browser) for one account."""
        aid = normalize_account_id(account_id)
        with self._lock:
            client = self._ensure_client_locked(aid)
        return client.reopen_sign_in(browser_exe=browser_exe)

    def remove_account(self, account_id: str) -> dict[str, Any] | None:
        """Remove an account from the pool, clear its credential, and return an in-memory undo snapshot."""
        aid = normalize_account_id(account_id)
        with self._lock:
            client = self._clients.get(aid)
            if client is None:
                return None
            snapshot = client.export_undo_snapshot() or {
                "account_id": aid,
                "display_name": client.display_name,
                "signed_in": False,
                "raw_creds": None,
            }
            self._clients.pop(aid, None)
        client.cancel_sign_in()
        client.sign_out()
        client.stop()
        return snapshot

    def restore_removed_account(self, account_id: str, snapshot: dict[str, Any] | None) -> bool:
        """Recreate a removed account in the pool and restore credentials if present in snapshot."""
        if not isinstance(snapshot, dict):
            return False
        aid = normalize_account_id(account_id or snapshot.get("account_id"))
        with self._lock:
            display_name = str(snapshot.get("display_name") or "")
            client = self._ensure_client_locked(aid, display_name=display_name)
        if snapshot.get("raw_creds"):
            return client.restore_undo_snapshot(snapshot)
        client._emit_status()
        return True

    def sign_out_account(self, account_id: str) -> dict[str, Any] | None:
        """Sign out an account and return an in-memory undo snapshot (never written to disk/logs)."""
        aid = normalize_account_id(account_id)
        with self._lock:
            client = self._clients.get(aid)
        if client is None:
            return None
        snapshot = client.export_undo_snapshot()
        client.sign_out()
        return snapshot

    def restore_signed_out_account(self, account_id: str, snapshot: dict[str, Any] | None) -> bool:
        """Restore a signed-out account from its in-memory undo snapshot."""
        if not isinstance(snapshot, dict):
            return False
        aid = normalize_account_id(account_id or snapshot.get("account_id"))
        with self._lock:
            display_name = str(snapshot.get("display_name") or "")
            client = self._ensure_client_locked(aid, display_name=display_name)
        return client.restore_undo_snapshot(snapshot)

    def poll_all(self) -> dict[str, bool]:
        """Synchronously poll all registered accounts once; return {account_id: ok}."""
        with self._lock:
            items = list(self._clients.items())
        results: dict[str, bool] = {}
        for aid, client in items:
            results[aid] = client.poll_once() if client.status.signed_in else False
        return results

    def refresh_account(self, account_id: str, force: bool = True) -> bool:
        """Request an immediate background refresh for one account."""
        aid = normalize_account_id(account_id)
        with self._lock:
            client = self._clients.get(aid)
        if client is None:
            return False
        client.refresh_now(force=force)
        return True

    def get_all_statuses(self) -> dict[str, ClaudeLiveStatus]:
        with self._lock:
            return {aid: client.status for aid, client in self._clients.items()}
