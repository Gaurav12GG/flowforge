"""Logic tests that need NO database and NO network:  python -m unittest discover -s tests -v
(engine durability, expressions, cron, OAuth2 flow, Google nodes, SSRF guard)."""
import base64
import hashlib
import json
import os
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

os.environ.setdefault("FLOWFORGE_SECRET", "test-secret")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import config, google, nodes, oauth, scheduler  # noqa: E402
from app.engine import Engine, validate  # noqa: E402
from app.expr import ExprError, resolve  # noqa: E402
from app.store import MemoryStore  # noqa: E402


def wf(nodes_, edges, name="t"):
    ns = [{"id": k, "type": t, "name": k, "params": p, "settings": s} for k, t, p, s in [(n + ({},) if len(n) == 3 else n) for n in nodes_]]
    es = [{"id": f"e{i}", "source": a, "sourcePort": sp, "target": b, "targetPort": tp} for i, (a, sp, b, tp) in enumerate([(e + (0,) if len(e) == 3 else e) for e in edges])]
    return {"id": "w", "name": name, "nodes": ns, "edges": es}


class FakeServices:
    creds, flows = {}, {}
    def get_workflow(self, u, wid): return self.flows.get(wid)
    def get_credential(self, u, cid): return self.creds.get(cid)


def run(w, items=None, mode="manual", store=None, **kw):
    e = Engine(w, "u", FakeServices(), mode, items, store=store, **kw)
    return e, e.run()


class ExprTests(unittest.TestCase):
    sc = {"_json": {"a": 2, "s": "hi", "l": [1, 2]}, "_node": {"X": {"json": {"v": 9}}}}

    def test_basic(self):
        self.assertEqual(resolve("{{ $json.a * 3 }}", self.sc), 6)
        self.assertEqual(resolve("x{{ $json.s | upper }}y", self.sc), "xHIy")
        self.assertEqual(resolve('{{ $node["X"].json.v }}', self.sc), 9)

    def test_blocked(self):
        for bad in ["{{ __import__('os').system('id') }}", "{{ $json.__class__ }}", "{{ ().__class__.__mro__ }}", "{{ [i for i in range(3)] }}",
                    "{{ open('/etc/passwd') }}", "{{ 9**9**9 }}", "{{ 'a'*99999999 }}"]:
            with self.assertRaises(ExprError, msg=bad):
                resolve(bad, self.sc)


class EngineTests(unittest.TestCase):
    def test_branching_and_skip(self):
        w = wf([("t", "manual", {"sample": '{"n": 5}'}), ("i", "if", {"conditions": [{"left": "{{ $json.n }}", "op": "gt", "right": "3"}]}),
                ("a", "set", {"values": [{"name": "r", "value": "big"}]}), ("b", "set", {"values": [{"name": "r", "value": "small"}]})],
               [("t", 0, "i"), ("i", 0, "a"), ("i", 1, "b")])
        _, r = run(w)
        self.assertEqual(r["status"], "success")
        self.assertEqual(r["runs"]["a"]["output"][0][0]["r"], "big")
        self.assertEqual(r["runs"]["b"]["status"], "skipped")

    def test_lists(self):
        w = wf([("t", "manual", {"sample": '{"rows": [{"v": 3}, {"v": 1}, {"v": 2}]}'}), ("s", "split_out", {"field": "rows"}),
                ("o", "sort", {"field": "v"}), ("l", "limit", {"max": 2}), ("g", "aggregate", {"field": "v", "destination": "vals"})],
               [("t", 0, "s"), ("s", 0, "o"), ("o", 0, "l"), ("l", 0, "g")])
        self.assertEqual(run(w)[1]["lastOutput"], [{"vals": [1, 2]}])

    def test_merge_by_key(self):
        w = wf([("t", "manual", {"sample": '[{"id": 1, "a": "x"}, {"id": 2, "a": "y"}]'}), ("s", "set", {"values": [{"name": "b", "value": "{{ $json.a | upper }}"}]}),
                ("m", "merge", {"mode": "key", "keyA": "id", "keyB": "id"})], [("t", 0, "m", 0), ("t", 0, "s"), ("s", 0, "m", 1)])
        self.assertEqual([x["b"] for x in run(w)[1]["lastOutput"]], ["X", "Y"])

    def test_errors_retries_disabled(self):
        w = wf([("t", "manual", {"sample": '{"n": 1}'}), ("x", "stop_error", {"message": "boom {{ $json.n }}"}), ("after", "noop", {})], [("t", 0, "x"), ("x", 0, "after")])
        _, r = run(w)
        self.assertEqual(r["status"], "error")
        self.assertIn("boom 1", r["error"])
        w = wf([("t", "manual", {}), ("x", "stop_error", {"message": "no"}, {"retries": 2, "retryDelay": 5})], [("t", 0, "x")])
        self.assertEqual(run(w)[1]["runs"]["x"]["attempts"], 3)
        w = wf([("t", "manual", {"sample": '{"n": 1}'}), ("x", "stop_error", {}, {"disabled": True})], [("t", 0, "x")])
        self.assertEqual(run(w)[1]["lastOutput"], [{"n": 1}])
        w = wf([("t", "manual", {}), ("x", "stop_error", {"message": "b"}, {"onError": "continue"}), ("a", "noop", {})], [("t", 0, "x"), ("x", 0, "a")])
        r = run(w)[1]
        self.assertEqual(r["status"], "success")
        self.assertTrue(r["lastOutput"][0]["failed"])

    def test_validation(self):
        w = wf([("a", "noop", {}), ("b", "noop", {})], [("a", 0, "b"), ("b", 0, "a")])
        self.assertTrue(any("loop" in e for e in validate(w["nodes"], w["edges"])[1]))

    def test_cancel(self):
        ev = threading.Event()
        threading.Timer(0.3, ev.set).start()
        t0 = time.time()
        _, r = run(wf([("t", "manual", {}), ("w", "wait", {"seconds": 25})], [("t", 0, "w")]), cancel=ev)
        self.assertEqual(r["status"], "canceled")
        self.assertLess(time.time() - t0, 5)


class DurabilityTests(unittest.TestCase):
    """The core promise: a crash mid-workflow loses nothing, finished nodes never run twice."""
    calls = {}

    class Crash(BaseException):  # simulates the whole process being killed (not catchable as Exception)
        pass

    @classmethod
    def setUpClass(cls):
        def mk(name, crash_once=False):
            def fn(ctx):
                cls.calls[name] = cls.calls.get(name, 0) + 1
                if crash_once and cls.calls[name] == 1:
                    raise cls.Crash()
                return [[{**it, name: cls.calls[name]} for it in ctx.items]]
            nodes.NODES["t_" + name] = dict(type="t_" + name, label=name, group="core", icon="", description="", fields=[], inputs=1, outputs=["o"],
                                            credential=None, cred_required=False, run=fn)
        mk("a"); mk("b", crash_once=True); mk("c")

    def setUp(self):
        self.calls.clear()

    def test_resume_after_crash(self):
        w = wf([("t", "manual", {"sample": '{"x": 1}'}), ("a", "t_a", {}), ("b", "t_b", {}), ("c", "t_c", {})], [("t", 0, "a"), ("a", 0, "b"), ("b", 0, "c")])
        store = MemoryStore()
        with self.assertRaises(self.Crash):
            run(w, store=store)                                       # worker dies inside node b
        self.assertEqual(store.nodes["b"]["run"]["status"], "running")   # checkpoint says: in flight
        _, r = run(w, store=store)                                    # another worker re-claims the execution
        self.assertEqual(r["status"], "success")
        self.assertEqual(self.calls, {"a": 1, "b": 2, "c": 1})        # a NOT repeated; b re-run (at-least-once); c ran once
        self.assertEqual(r["lastOutput"], [{"x": 1, "a": 1, "b": 2, "c": 1}])

    def test_long_wait_is_parked_then_resumed(self):
        w = wf([("t", "manual", {"sample": '{"x": 1}'}), ("a", "t_a", {}), ("w", "wait", {"seconds": 3600}), ("c", "t_c", {})], [("t", 0, "a"), ("a", 0, "w"), ("w", 0, "c")])
        store = MemoryStore()
        _, r = run(w, store=store)
        self.assertEqual(r["status"], "waiting")
        self.assertGreater(r["resumeAt"], time.time() + 3000)
        self.assertNotIn("c", self.calls)                             # nothing after the wait has run
        _, r = run(w, store=store)                                    # an hour later (scheduler re-queued it)
        self.assertEqual(r["status"], "success")
        self.assertEqual(self.calls, {"a": 1, "c": 1})
        self.assertEqual(r["lastOutput"][0]["c"], 1)

    def test_error_is_not_retried_on_restore(self):
        w = wf([("t", "manual", {}), ("x", "stop_error", {"message": "m"}, {"onError": "continue"}), ("c", "t_c", {})], [("t", 0, "x"), ("x", 0, "c")])
        store = MemoryStore()
        run(w, store=store)
        _, r = run(w, store=store)
        self.assertEqual(self.calls["c"], 1)  # the continued error was restored, c not re-run
        self.assertEqual(r["status"], "success")


class FakeProvider(BaseHTTPRequestHandler):
    challenge, issued, mode = "", 0, "ok"

    def do_POST(self):
        form = {k: v[0] for k, v in urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        cls = type(self)
        if form["grant_type"] == "authorization_code":
            ok = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode() == cls.challenge and form["code"] == "CODE"
            body = {"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600} if ok else {"error": "invalid_grant", "error_description": "bad pkce"}
        elif cls.mode == "revoked":
            body = {"error": "invalid_grant", "error_description": "Token has been revoked"}
        else:
            cls.issued += 1
            body = {"access_token": f"AT-refreshed-{cls.issued}", "expires_in": 3600}
        raw = json.dumps(body).encode()
        self.send_response(400 if "error" in body else 200)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a): pass


class MemRepo:
    def __init__(self, data): self.creds, self.states = {"c1": {"type": "oauth2_generic", "data": data}}, {}
    def get_credential_row(self, u, cid): return self.creds.get(cid)
    def save_state(self, state, u, cid, verifier): self.states[state] = {"user_id": u, "credential_id": cid, "verifier": verifier, "created": time.time()}
    def pop_state(self, state): return self.states.pop(state, None)
    def save_credential_data(self, u, cid, data): self.creds[cid]["data"] = data


class OAuthTests(unittest.TestCase):
    def setUp(self):
        self.srv = HTTPServer(("127.0.0.1", 0), FakeProvider)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.repo = MemRepo({"authUrl": base + "/auth", "tokenUrl": base + "/token", "clientId": "cid", "clientSecret": "sec", "scope": "a b"})
        config.ALLOW_PRIVATE_NETWORK = True
        FakeProvider.mode, FakeProvider.issued = "ok", 0

    def tearDown(self):
        config.ALLOW_PRIVATE_NETWORK = False
        self.srv.shutdown()

    def test_full_flow_pkce_state_and_refresh(self):
        url = oauth.start(self.repo, "u1", "c1", "http://app/api/oauth/callback")
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
        self.assertEqual((q["client_id"], q["scope"], q["code_challenge_method"]), ("cid", "a b", "S256"))
        FakeProvider.challenge = q["code_challenge"]
        with self.assertRaises(nodes.NodeError):
            oauth.finish(self.repo, "CODE", "forged-state", "http://app/api/oauth/callback")     # unknown state is rejected
        oauth.finish(self.repo, "CODE", q["state"], "http://app/api/oauth/callback")
        d = self.repo.creds["c1"]["data"]
        self.assertEqual((d["accessToken"], d["refreshToken"]), ("AT1", "RT1"))
        with self.assertRaises(nodes.NodeError):
            oauth.finish(self.repo, "CODE", q["state"], "http://app/api/oauth/callback")         # state is single-use
        self.assertEqual(oauth.ensure_fresh("oauth2_generic", d, None)["accessToken"], "AT1")    # still valid: no refresh
        d["expiresAt"] = time.time() - 10
        saved = []
        fresh = oauth.ensure_fresh("oauth2_generic", d, saved.append)
        self.assertEqual(fresh["accessToken"], "AT-refreshed-1")
        self.assertEqual(fresh["refreshToken"], "RT1")
        self.assertEqual(len(saved), 1)                                                          # new token persisted
        fresh["expiresAt"] = 0
        FakeProvider.mode = "revoked"
        with self.assertRaisesRegex(nodes.NodeError, "reconnect"):
            oauth.ensure_fresh("oauth2_generic", fresh, None)

    def test_google_scopes(self):
        p = oauth.provider("google_oauth2", {"scopeSet": "sheets"})
        self.assertIn("https://www.googleapis.com/auth/spreadsheets", p["scopes"])
        self.assertEqual(p["extra"]["access_type"], "offline")


def fake_google(routes):
    calls = []

    def http(method, url, headers=None, body=None, timeout=30):
        calls.append((method, url, headers, json.loads(body) if body else None))
        for key, resp in routes.items():
            if key in url:
                return 200, {}, json.dumps(resp(url) if callable(resp) else resp).encode()
        return 404, {}, b'{"error": {"message": "no route"}}'
    return http, calls


class GoogleNodeTests(unittest.TestCase):
    cred = {"accessToken": "TOK"}

    def setUp(self):
        FakeServices.creds = {"g": {"type": "google_oauth2", "data": self.cred}}

    def node(self, ntype, params, items=None):
        w = wf([("t", "manual", {"sample": json.dumps(items or {})}), ("g", ntype, params)], [("t", 0, "g")])
        w["nodes"][1]["credentialId"] = "g"
        return run(w)[1]

    def test_gmail_send_builds_mime(self):
        h, calls = fake_google({"messages/send": {"id": "m1", "threadId": "t1"}})
        with mock.patch.object(nodes, "http", h):
            r = self.node("gmail", {"operation": "send", "to": "{{ $json.who }}", "subject": "Hi", "body": "Hello {{ $json.who }}"}, {"who": "a@b.co"})
        self.assertEqual(r["status"], "success", r["error"])
        method, url, headers, payload = calls[0]
        self.assertEqual(headers["Authorization"], "Bearer TOK")
        raw = base64.urlsafe_b64decode(payload["raw"] + "==").decode()
        self.assertIn("To: a@b.co", raw)
        self.assertIn("Hello a@b.co", raw)
        self.assertEqual(r["lastOutput"][0]["id"], "m1")

    def test_gmail_search_parses_messages(self):
        body = base64.urlsafe_b64encode(b"Dear Shekhar, ...").decode().rstrip("=")
        msg = {"id": "m9", "threadId": "t", "snippet": "snip", "labelIds": ["INBOX"], "payload": {"headers": [{"name": "Subject", "value": "Offer"}, {"name": "From", "value": "hr@x.com"}],
               "parts": [{"mimeType": "text/plain", "body": {"data": body}}]}}
        h, _ = fake_google({"messages?": {"messages": [{"id": "m9"}]}, "messages/m9": msg})
        with mock.patch.object(nodes, "http", h):
            r = self.node("gmail", {"operation": "search", "query": "is:unread", "limit": 5})
        out = r["lastOutput"][0]
        self.assertEqual((out["subject"], out["from"], out["text"]), ("Offer", "hr@x.com", "Dear Shekhar, ..."))

    def test_sheets_read_and_append(self):
        h, calls = fake_google({":append": {"updates": {"updatedRange": "Sheet1!A2:B2"}}, "values/Sheet1%211%3A1": {"values": [["name", "score"]]},
                                "values/Sheet1": {"values": [["name", "score"], ["Asha", "9"], ["Ravi"]]}})
        with mock.patch.object(nodes, "http", h):
            r = self.node("google_sheets", {"operation": "read", "spreadsheetId": "S1", "range": "Sheet1"})
            self.assertEqual(r["lastOutput"], [{"name": "Asha", "score": "9"}, {"name": "Ravi", "score": ""}])
            r = self.node("google_sheets", {"operation": "append", "spreadsheetId": "S1", "range": "Sheet1"}, {"name": "Zoya", "score": 7})
        self.assertEqual(r["status"], "success", r["error"])
        self.assertEqual(calls[-1][3], {"values": [["Zoya", 7]]})

    def test_calendar_create_requires_times(self):
        h, _ = fake_google({"events": {"id": "e1", "htmlLink": "http://cal"}})
        with mock.patch.object(nodes, "http", h):
            r = self.node("google_calendar", {"operation": "create", "summary": "Interview"})
        self.assertEqual(r["status"], "error")
        self.assertIn("required", r["error"])


class Echo(BaseHTTPRequestHandler):
    def do_GET(self):
        b = json.dumps([{"id": 1, "path": self.path}, {"id": 2}]).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def log_message(self, *a): pass


class SSRFTests(unittest.TestCase):
    def test_blocked_then_allowed(self):
        echo = HTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=echo.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{echo.server_address[1]}/x"
        w = wf([("t", "manual", {}), ("h", "http_request", {"url": url, "query": [{"name": "q", "value": "1"}]})], [("t", 0, "h")])
        _, r = run(w)
        self.assertEqual(r["status"], "error")
        self.assertIn("private", r["error"])
        config.ALLOW_PRIVATE_NETWORK = True
        try:
            _, r = run(w)
        finally:
            config.ALLOW_PRIVATE_NETWORK = False
        self.assertEqual(len(r["lastOutput"]), 2)
        self.assertEqual(r["lastOutput"][0]["path"], "/x?q=1")
        echo.shutdown()


class CronTests(unittest.TestCase):
    def test_cron(self):
        from datetime import datetime, timezone
        base = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc).timestamp()   # a Saturday
        f = lambda e, tz="UTC": datetime.fromtimestamp(scheduler.next_cron(e, base, tz), timezone.utc).strftime("%a %H:%M:%S")
        self.assertEqual(f("*/15 * * * *"), "Sat 10:15:00")
        self.assertEqual(f("0 9 * * 1-5"), "Mon 09:00:00")
        self.assertEqual(f("*/10 * * * * *"), "Sat 10:00:10")
        self.assertEqual(f("@daily"), "Sun 00:00:00")
        self.assertEqual(f("0 9 * * *", "Asia/Kolkata"), "Sun 03:30:00")
        self.assertEqual(datetime.fromtimestamp(scheduler.next_cron("0 0 29 2 *", base), timezone.utc).year, 2028)
        for bad in ("61 * * * *", "* * *", "*/0 * * * *"):
            with self.assertRaises(ValueError):
                scheduler.parse_cron(bad)
        with self.assertRaises(ValueError):
            scheduler.next_cron("0 9 * * *", base, "Mars/Phobos")

    def test_interval_is_anchored(self):
        p = {"mode": "interval", "every": 10, "unit": "seconds"}
        self.assertEqual(scheduler.next_fire(p, 1000, anchor=995), 1005)   # no drift when the tick is late... (995+10=1005>1000)
        self.assertEqual(scheduler.next_fire(p, 1100, anchor=995), 1110)   # far behind: skip missed runs, continue from now

    def test_trigger_specs(self):
        w = wf([("w", "webhook", {"path": "/Hello/", "method": "post"}), ("s", "schedule", {"mode": "cron", "cron": "@hourly"})], [])
        specs = scheduler.trigger_specs(w)
        self.assertEqual((specs[0]["path"], specs[0]["method"]), ("Hello", "POST"))
        self.assertEqual(specs[1]["kind"], "schedule")


if __name__ == "__main__":
    unittest.main()
