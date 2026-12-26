from __future__ import annotations

import base64
import hashlib
import json
import sys
import threading
import unittest
import urllib.parse
import urllib.request
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import claude_live as cl  # noqa: E402

USAGE_DOC = {
    "five_hour": {"utilization": 32.0, "resets_at": "2026-12-09T13:10:00.360644+00:00"},
    "seven_day": {"utilization": 80.9, "resets_at": "2026-12-11T06:00:00+00:00"},
    "seven_day_opus": None,
}


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, json.loads(body) if body else None))
        if not self.responses:
            raise AssertionError(f"unexpected call {method} {url}")
        status, doc = self.responses.pop(0)
        return status, json.dumps(doc).encode("utf-8")


def _signed_in_store(now, expires_in=3600):
    store = cl.MemoryCredentialStore()
    store.write(json.dumps({"access_token": "AT1", "refresh_token": "RT1", "expires_at": now + expires_in, "email": "me@example.com", "plan": "Pro"}))
    return store


class PureFunctionTests(unittest.TestCase):
    def test_pkce_pair_is_s256(self):
        v, c = cl.make_pkce_pair()
        expect = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(c, expect)
        self.assertGreaterEqual(len(v), 43)

    def test_authorize_url(self):
        url = cl.build_authorize_url("http://localhost:5555/callback", "CH", "ST")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertTrue(url.startswith(cl.AUTHORIZE_URL + "?"))
        self.assertNotIn("code", q)
        self.assertEqual(q["response_type"], ["code"])
        self.assertEqual(q["client_id"], [cl.CLIENT_ID])
        self.assertEqual(q["redirect_uri"], ["http://localhost:5555/callback"])
        self.assertEqual(q["code_challenge"], ["CH"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertEqual(q["scope"], [cl.SCOPES])
        self.assertEqual(q["state"], ["ST"])

    def test_parse_usage(self):
        u = cl.parse_usage_response(USAGE_DOC)
        self.assertAlmostEqual(u["5h"]["used_percent"], 32.0)
        self.assertAlmostEqual(u["7d"]["used_percent"], 80.9)
        self.assertAlmostEqual(u["7d"]["resets_at"], 1796968800.0)
        self.assertEqual(cl.parse_usage_response({"five_hour": None}), {})
        self.assertEqual(cl.parse_usage_response("nope"), {})
        u2 = cl.parse_usage_response({"five_hour": {"utilization": 150, "resets_at": None}})
        self.assertEqual(u2["5h"]["used_percent"], 100.0)
        self.assertIsNone(u2["5h"]["resets_at"])
        u3 = cl.parse_usage_response({"seven_day": {"utilization": 0.5, "utilization_precise": 0.54}})
        self.assertAlmostEqual(u3["7d"]["used_percent"], 0.54)

    def test_usage_to_quota_sync_matches_manual_shape(self):
        u = cl.parse_usage_response(USAGE_DOC)
        entry = cl.usage_to_quota_sync(u, 1000.0, existing={"note": "kept"})
        self.assertEqual(entry["note"], "kept")
        self.assertEqual(entry["5h"]["left_percent"], 68.0)
        self.assertEqual(entry["7d"]["left_percent"], 19.1)
        self.assertEqual(entry["5h"]["anchored_at"], 1000.0)
        self.assertEqual(entry["5h"]["source"], "live")
        self.assertIn("resets_at", entry["7d"])

    def test_status_line(self):
        st = cl.ClaudeLiveStatus()
        self.assertEqual(st.short_line(), "Sign in with Claude...")
        st.signed_in = True
        st.usage = cl.parse_usage_response(USAGE_DOC)
        self.assertEqual(st.short_line(), "Claude Pro: 5h 32% / week 81% used")


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.now = [1_797_000_000.0]
        self.got = []

    def _client(self, store, http):
        return cl.ClaudeLiveClient(
            on_usage=lambda u, t: self.got.append((u, t)),
            store=store,
            http=http,
            clock=lambda: self.now[0],
        )

    def test_poll_success(self):
        http = FakeHttp([(200, USAGE_DOC)])
        c = self._client(_signed_in_store(self.now[0]), http)
        self.assertTrue(c.status.signed_in)
        self.assertTrue(c.poll_once())
        self.assertEqual(len(self.got), 1)
        method, url, headers, _ = http.calls[0]
        self.assertEqual(url, cl.USAGE_URL)
        self.assertEqual(headers["Authorization"], "Bearer AT1")
        self.assertEqual(headers["anthropic-beta"], cl.OAUTH_BETA)
        self.assertEqual(c.status.last_error, "")

    def test_renews_before_expiry_and_saves_rotated_token(self):
        store = _signed_in_store(self.now[0], expires_in=60)
        http = FakeHttp([(200, {"access_token": "AT2", "refresh_token": "RT2", "expires_in": 28800}), (200, USAGE_DOC)])
        c = self._client(store, http)
        self.assertTrue(c.poll_once())
        self.assertEqual(http.calls[0][1], cl.TOKEN_URL)
        self.assertEqual(http.calls[0][3]["grant_type"], "refresh_token")
        self.assertEqual(http.calls[0][3]["refresh_token"], "RT1")
        saved = json.loads(store.read())
        self.assertEqual(saved["access_token"], "AT2")
        self.assertEqual(saved["refresh_token"], "RT2")
        self.assertEqual(saved["email"], "me@example.com")
        self.assertEqual(http.calls[1][2]["Authorization"], "Bearer AT2")

    def test_401_then_renew_then_ok(self):
        http = FakeHttp([(401, {"error": {"message": "expired"}}), (200, {"access_token": "AT3", "expires_in": 3600}), (200, USAGE_DOC)])
        store = _signed_in_store(self.now[0])
        c = self._client(store, http)
        self.assertTrue(c.poll_once())
        self.assertEqual(json.loads(store.read())["refresh_token"], "RT1")  # kept when not rotated

    def test_refresh_rejected_signs_out(self):
        http = FakeHttp([(401, {}), (400, {"error": "invalid_grant"})])
        store = _signed_in_store(self.now[0])
        c = self._client(store, http)
        self.assertFalse(c.poll_once())
        self.assertIsNone(store.read())
        self.assertFalse(c.status.signed_in)
        self.assertIn("reconnect", c.status.last_error.lower())

    def test_429_keeps_sign_in_and_backs_off(self):
        http = FakeHttp([(429, {"error": {"message": "rate limited"}})])
        store = _signed_in_store(self.now[0])
        c = self._client(store, http)
        self.assertFalse(c.poll_once())
        self.assertIsNotNone(store.read())
        self.assertTrue(c.status.signed_in)
        self.assertIn("429", c.status.last_error)
        self.assertGreater(c._backoff_until, self.now[0])

    def test_403_keeps_sign_in(self):
        http = FakeHttp([(403, {})])
        store = _signed_in_store(self.now[0])
        c = self._client(store, http)
        self.assertFalse(c.poll_once())
        self.assertIsNotNone(store.read())

    def test_not_signed_in_poll_is_noop(self):
        c = self._client(cl.MemoryCredentialStore(), FakeHttp([]))
        self.assertFalse(c.status.signed_in)
        self.assertFalse(c.poll_once())

    def test_sign_in_exchange(self):
        http = FakeHttp([
            (200, {"access_token": "AT9", "refresh_token": "RT9", "expires_in": 28800, "account": {"email_address": "eu@example.com"}}),
            (200, {"account": {"has_claude_pro": True}}),
        ])
        store = cl.MemoryCredentialStore()
        c = self._client(store, http)
        seen = {}

        def get_code(challenge, state):
            seen["state"] = state
            return f"CODE123#{state}", "http://localhost:4444/callback"

        c.complete_sign_in(get_code)
        body = http.calls[0][3]
        self.assertEqual(body["grant_type"], "authorization_code")
        self.assertEqual(body["code"], "CODE123")
        self.assertEqual(body["redirect_uri"], "http://localhost:4444/callback")
        self.assertEqual(body["state"], seen["state"])
        self.assertTrue(c.status.signed_in)
        self.assertEqual(c.status.email, "eu@example.com")
        self.assertEqual(c.status.plan, "Pro")
        self.assertEqual(json.loads(store.read())["refresh_token"], "RT9")

    def test_sign_in_state_mismatch(self):
        c = self._client(cl.MemoryCredentialStore(), FakeHttp([]))
        with self.assertRaises(cl.ClaudeAuthError):
            c.complete_sign_in(lambda ch, st: ("CODE#other", "http://localhost:1/callback"))

    def test_browser_callback_server(self):
        """The localhost server catches the redirect that the browser would make."""
        c = self._client(cl.MemoryCredentialStore(), FakeHttp([]))
        pages = []

        def fake_browser(url):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            redirect = q["redirect_uri"][0].replace("localhost", "127.0.0.1")
            target = redirect + "?" + urllib.parse.urlencode({"code": "XYZ", "state": q["state"][0]})

            def hit():
                with urllib.request.urlopen(target, timeout=5) as r:
                    pages.append(r.read().decode())
            threading.Thread(target=hit, daemon=True).start()

        c._open_browser = fake_browser
        code, redirect_uri = c._wait_for_browser_code("CH", "STATE1")
        self.assertEqual(code, "XYZ")
        self.assertTrue(redirect_uri.startswith("http://localhost:"))
        for _ in range(50):
            if pages:
                break
            threading.Event().wait(0.05)
        self.assertIn("Signed in", pages[0])

    def test_sign_out_clears(self):
        store = _signed_in_store(self.now[0])
        c = self._client(store, FakeHttp([]))
        c.sign_out()
        self.assertIsNone(store.read())
        self.assertFalse(c.status.signed_in)

    def test_cancel_sign_in_and_reopen_browser(self):
        opened = []
        started = threading.Event()
        store = cl.MemoryCredentialStore()
        c = self._client(store, FakeHttp([]))

        def fake_open(url):
            opened.append(url)
            started.set()

        c._open_browser = fake_open
        c.sign_in()
        self.assertTrue(started.wait(timeout=3.0))
        pending = c.status.pending_authorize_url
        self.assertTrue(pending.startswith(cl.AUTHORIZE_URL + "?"))
        self.assertNotIn("code=true", pending)
        self.assertTrue(c.status.signing_in)

        # Reopening reuses the exact active authorize URL without restarting the server
        self.assertTrue(c.reopen_sign_in())
        self.assertEqual(len(opened), 2)
        self.assertEqual(opened[0], opened[1])

        # Cancelling cleanly unblocks the background thread with no timeout error
        c.cancel_sign_in()
        for _ in range(60):
            if not c.status.signing_in and c._done_event is None:
                break
            threading.Event().wait(0.05)
        self.assertFalse(c.status.signing_in)
        self.assertEqual(c.status.pending_authorize_url, "")
        self.assertEqual(c.status.last_error, "")

    def test_pool_remove_and_restore_account(self):
        stores = {}
        now_t = self.now[0]

        def _factory(aid):
            s = cl.MemoryCredentialStore()
            s.target = cl.credential_target_for_account(aid)
            if aid == "work":
                s.write(json.dumps({
                    "access_token": "AT_W",
                    "refresh_token": "RT_W",
                    "expires_at": now_t + 3600,
                    "email": "work@example.com",
                    "plan": "Pro",
                }))
            stores[aid] = s
            return s

        pool = cl.ClaudeLivePool(store_factory=_factory, clock=lambda: now_t, account_ids=["primary", "work"])
        self.assertEqual(set(pool.get_all_statuses().keys()), {"primary", "work"})

        snap = pool.remove_account("work")
        self.assertIsNotNone(snap)
        self.assertEqual(set(pool.get_all_statuses().keys()), {"primary"})
        self.assertIsNone(stores["work"].read())

        self.assertTrue(pool.restore_removed_account("work", snap))
        self.assertEqual(set(pool.get_all_statuses().keys()), {"primary", "work"})
        self.assertTrue(pool.get_all_statuses()["work"].signed_in)
        self.assertIn("RT_W", stores["work"].read() or "")


if __name__ == "__main__":
    unittest.main()
