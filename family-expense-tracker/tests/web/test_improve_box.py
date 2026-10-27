"""Browser test of the "Improve Hearth" box against a mocked Supabase.

Serves web/ from a local static server, signs a fake user in (session in localStorage),
answers every Supabase REST/Auth call from an in-memory mock, then drives the box the
way someone would on their phone: open it, send a request, watch it go Received → Working on
it → Done ✓ live, reload, undo, answer a question, and check the online/offline/paused
line and the badge. Screenshots land in tests/web/out/.

Needs: pip install playwright && playwright install chromium   (optional on the Mac)
Usage: python3 tests/web/test_improve_box.py
"""
import functools
import http.server
import json
import os
import socketserver
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("SKIP: playwright is not installed")
    sys.exit(0)

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.normpath(os.path.join(HERE, "..", "..", "web"))
OUT = os.path.join(HERE, "out")
os.makedirs(OUT, exist_ok=True)
SB = "https://hearthtest.supabase.co"
USER = {"id": "0f6c1b2e-1111-4a7e-9c55-0000000000a1", "email": "alex@example.test", "aud": "authenticated",
        "role": "authenticated", "app_metadata": {}, "user_metadata": {}, "created_at": "2026-07-01T00:00:00Z"}
WIFE = "0f6c1b2e-2222-4a7e-9c55-0000000000b1"
HH = {"id": "7d3f0000-0000-4000-8000-00000000000a", "name": "Test family", "invite_code": "AB12CD34",
      "created_by": USER["id"], "created_at": "2026-07-01T00:00:00Z"}

fails = []


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def now_iso(delta_s=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


class Mock:
    def __init__(self):
        self.feedback = [  # newest first, like the app expects
            {"id": str(uuid.uuid4()), "user_id": WIFE, "author_name": "Sam", "kind": "data",
             "message": "The kids' swimming fee shows up under Shopping.", "status": "shipped",
             "resolution_note": "Moved both swimming payments to Kids and added a rule so future ones go there too.",
             "created_at": now_iso(-86400 * 2), "updated_at": now_iso(-86400 * 2 + 600)},
        ]
        self.hb = {"last_seen": now_iso(), "detail": {"version": "1.0.0", "busy": False}}
        self.posts = []

    def handle(self, route):
        req = route.request
        u = urlparse(req.url)
        q = parse_qs(u.query)
        accept_obj = "vnd.pgrst.object+json" in (req.headers.get("accept") or "")

        def reply(body, status=200):
            route.fulfill(status=status, content_type="application/json",
                          headers={"access-control-allow-origin": "*"}, body=json.dumps(body))

        def rows(data):
            if accept_obj:
                if len(data) != 1:
                    return reply({"code": "PGRST116", "details": f"The result contains {len(data)} rows",
                                  "message": "JSON object requested, multiple (or no) rows returned"}, 406)
                return reply(data[0])
            return reply(data)

        if req.method == "OPTIONS":
            return route.fulfill(status=200, headers={"access-control-allow-origin": "*",
                                                      "access-control-allow-headers": "*",
                                                      "access-control-allow-methods": "*"})
        path = u.path
        if path == "/auth/v1/user":
            return reply(USER)
        if path.startswith("/rest/v1/"):
            table = path.split("/")[-1]
            if table == "household_members":
                if "households" in (q.get("select") or [""])[0]:
                    return rows([{"role": "owner", "display_name": "Alex", "households": HH}])
                return rows([{"user_id": USER["id"], "role": "owner", "display_name": "Alex"},
                             {"user_id": WIFE, "role": "member", "display_name": "Sam"}])
            if table == "categories":
                return rows([{"id": "c1", "household_id": HH["id"], "name": "Dining Out", "icon": "🍽️", "color": "#f97316", "sort_order": 20},
                             {"id": "c2", "household_id": HH["id"], "name": "Groceries", "icon": "🛒", "color": "#16a34a", "sort_order": 10}])
            if table == "transactions":
                d = datetime.now().strftime("%Y-%m-%d")
                return rows([
                    {"id": "t1", "txn_date": d, "merchant": "ACME CANTEEN", "description": "Kartenzahlung", "amount": 6.4,
                     "direction": "debit", "currency": "EUR", "category_id": "c1", "source": "bank_feed",
                     "categories": {"name": "Dining Out", "icon": "🍽️", "color": "#f97316"}},
                    {"id": "t2", "txn_date": d, "merchant": "REWE", "description": "REWE Markt", "amount": 54.2,
                     "direction": "debit", "currency": "EUR", "category_id": "c2", "source": "bank_feed",
                     "categories": {"name": "Groceries", "icon": "🛒", "color": "#16a34a"}}])
            if table == "service_heartbeats":
                return rows([self.hb] if self.hb else [])
            if table == "feedback":
                if req.method == "POST":
                    body = json.loads(req.post_data or "{}")
                    row = {"id": str(uuid.uuid4()), "user_id": body.get("user_id"), "author_name": body.get("author_name"),
                           "kind": body.get("kind"), "message": body.get("message"), "status": "new",
                           "resolution_note": None, "created_at": now_iso(), "updated_at": now_iso()}
                    self.posts.append(body)
                    self.feedback.insert(0, row)
                    route.fulfill(status=201, content_type="application/json",
                                  headers={"access-control-allow-origin": "*"},
                                  body=json.dumps(row if accept_obj else [row]))
                    return
                limit = int((q.get("limit") or ["50"])[0])
                return rows(self.feedback[:limit])
        return reply({"message": f"unmocked {req.method} {path}"}, 404)

    def set_status(self, idx, status, note=None):
        f = self.feedback[idx]
        f["status"] = status
        if note is not None:
            f["resolution_note"] = note
        f["updated_at"] = now_iso()


def serve_web():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=WEB)

    class Quiet(handler.func):  # type: ignore[misc]
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.split("?")[0] == "/config.js":
                body = (f"window.APP_CONFIG = {{ SUPABASE_URL: '{SB}', SUPABASE_ANON_KEY: 'anon-test-key',"
                        f" DEFAULT_CURRENCY: 'EUR' }};").encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            return super().do_GET()

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=WEB))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def session_js():
    exp = int(time.time()) + 3600 * 24
    sess = {"access_token": "test.jwt.token", "token_type": "bearer", "expires_in": 86400, "expires_at": exp,
            "refresh_token": "refresh-test", "user": USER}
    return f"localStorage.setItem('sb-hearthtest-auth-token', {json.dumps(json.dumps(sess))});"


def run(scheme):
    mock = Mock()
    srv, port = serve_web()
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2,
                                  color_scheme=scheme, is_mobile=True, has_touch=True)
        ctx.add_init_script(session_js())
        page = ctx.new_page()
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("dialog", lambda d: d.accept())
        page.route(f"{SB}/**", mock.handle)
        page.goto(f"http://127.0.0.1:{port}/index.html")
        page.wait_for_selector("#fb-open", timeout=15000)
        check(page.inner_text("#fb-open").strip() == "🛠️ Improve", f"[{scheme}] top bar shows the Improve button")

        # The rest of the app still works with the new sheet helpers.
        page.wait_for_selector(".stat[data-flow=debit]", timeout=10000)
        page.click(".stat[data-flow=debit]")
        page.wait_for_selector(".sheet h2", timeout=5000)
        check("Spent" in page.inner_text(".sheet h2") and "ACME CANTEEN" in page.inner_text(".sheet"),
              f"[{scheme}] Spent tile still opens its transactions")
        page.mouse.click(195, 40)   # backdrop
        check(page.locator(".sheet").count() == 0, f"[{scheme}] backdrop tap closes an ordinary sheet")
        page.click(".leg[data-cat=c1]")
        check("Dining Out" in page.inner_text(".sheet h2"), f"[{scheme}] category sheet still opens")
        page.mouse.click(195, 40)

        page.click("#fb-open")
        page.wait_for_selector(".sheet.improve .imp-thread .turn", timeout=10000)
        check("Claude is online" in page.inner_text("#imp-live"), f"[{scheme}] online line from a fresh heartbeat")
        check("Sam" in page.inner_text("#imp-thread") and "Moved both swimming" in page.inner_text("#imp-thread"),
              f"[{scheme}] thread shows the household's earlier request and Claude's reply")
        check(page.locator("[data-act=reload]").count() == 0, f"[{scheme}] no reload button for a change shipped before this page loaded")

        # Send a request.
        page.fill("#imp-msg", "Show the canteen lunches as their own line on Home.")
        page.click("#imp-send")
        page.wait_for_function("document.querySelectorAll('#imp-thread .turn').length === 2", timeout=8000)
        posted = mock.posts[-1] if mock.posts else {}
        check(posted.get("kind") == "idea" and posted.get("user_id") == USER["id"] and posted.get("household_id") == HH["id"],
              f"[{scheme}] insert carries kind=idea, the user and the household")
        ctxt = posted.get("context") or {}
        check(ctxt.get("app_version") == "2026-10-27.1" and "view" in ctxt and "amount" not in json.dumps(ctxt),
              f"[{scheme}] context has screen + version, no financial data")
        last = page.locator("#imp-thread .turn").last
        check("Received" in last.inner_text() and "picks this up in a moment" in last.inner_text(),
              f"[{scheme}] new message shows Received + what happens next")
        check(page.input_value("#imp-msg") == "", f"[{scheme}] composer cleared after sending")
        page.screenshot(path=os.path.join(OUT, f"improve-{scheme}-1-sent.png"))

        # The worker claims it: live update without touching anything.
        mock.set_status(0, "in_progress", "On it — reading the Home screen code.")
        mock.hb = {"last_seen": now_iso(), "detail": {"version": "1.0.0", "busy": True}}
        page.wait_for_function("document.querySelector('#imp-thread .turn:last-child').innerText.includes('Working on it')", timeout=9000)
        check(page.locator("#imp-thread .turn:last-child .spinner.tiny").count() == 1, f"[{scheme}] spinner while working")
        check("working on a request" in page.inner_text("#imp-live"), f"[{scheme}] online line says busy")

        # Shipped: reply, reload + undo buttons.
        mock.set_status(0, "shipped", "Done — Home now shows a “Canteen” line under Dining Out with this month's total. "
                                      "Tap Reload to see it.")
        mock.hb = {"last_seen": now_iso(), "detail": {"version": "1.0.0", "busy": False}}
        page.wait_for_function("document.querySelector('#imp-thread .turn:last-child').innerText.includes('Done')", timeout=9000)
        check(page.locator("#imp-thread .turn:last-child [data-act=reload]").count() == 1, f"[{scheme}] Reload button on a fresh change")
        check(page.locator("#imp-thread .turn:last-child [data-act=undo]").count() == 1, f"[{scheme}] Undo on a shipped change")
        page.screenshot(path=os.path.join(OUT, f"improve-{scheme}-2-shipped.png"))

        # Undo sends a follow-up request that names the original.
        n = len(mock.posts)
        page.click("#imp-thread .turn:nth-last-child(1) [data-act=undo]")
        page.wait_for_function(f"document.querySelectorAll('#imp-thread .turn').length === 3", timeout=8000)
        check(len(mock.posts) == n + 1 and mock.posts[-1]["message"].startswith("Undo, please: revert what you shipped for request ")
              and mock.posts[-1]["kind"] == "other", f"[{scheme}] Undo posts a revert request")

        # A question from Claude: Answer prefills the composer.
        mock.set_status(0, "needs_info", "Should the undo also remove the new Home line, or only the colour change?")
        page.wait_for_function("document.querySelector('#imp-thread .turn:last-child').innerText.includes('Question for you')", timeout=9000)
        page.click("#imp-thread .turn:last-child [data-act=answer]")
        v = page.input_value("#imp-msg")
        check(v.startswith("Re: “Undo, please") and v.endswith("” — "), f"[{scheme}] Answer quotes the request in the composer")
        check(page.get_attribute("#imp-kinds [data-kind=other]", "aria-checked") == "true", f"[{scheme}] Answer switches kind to Question")
        page.fill("#imp-msg", "")

        # Paused / offline states.
        mock.hb = {"last_seen": now_iso(), "detail": {"busy": False, "paused_until": now_iso(3600), "reason": "usage_limit"}}
        page.fill("#imp-msg", "Bigger month arrows, please.")
        page.click("#imp-send")
        page.wait_for_function("document.querySelector('#imp-live').innerText.includes('paused until')", timeout=9000)
        check("usage limit" in page.inner_text("#imp-live"), f"[{scheme}] paused line names the usage limit")
        check("Claude resumes at" in page.locator("#imp-thread .turn").last.inner_text(), f"[{scheme}] queued message says when it runs")
        mock.hb = {"last_seen": now_iso(-900), "detail": {"busy": False}}
        page.wait_for_function("document.querySelector('#imp-live').innerText.includes('offline')", timeout=9000)
        check("waiting for the Mac" in page.locator("#imp-thread .turn").last.inner_text(), f"[{scheme}] offline: message waits for the Mac")
        page.screenshot(path=os.path.join(OUT, f"improve-{scheme}-3-offline.png"))

        # Validation.
        page.fill("#imp-msg", "ok")
        page.click("#imp-send")
        check("Add a few words" in page.inner_text("#imp-err"), f"[{scheme}] too-short message is refused in place")

        # Close: badge appears when a reply lands while the box is closed (slow poll, 30 s).
        page.click("#imp-close")
        check(page.locator(".sheet.improve").count() == 0, f"[{scheme}] close button closes the box")
        mock.hb = {"last_seen": now_iso(), "detail": {"busy": False}}
        mock.set_status(0, "shipped", "Done — the month arrows are bigger now.")
        page.wait_for_selector("#fb-open .dot", timeout=40000)
        check(page.locator("#fb-open .dot").count() == 1, f"[{scheme}] badge dot after a reply while closed")
        page.click("#fb-open")
        check(page.locator("#fb-open .dot").count() == 0, f"[{scheme}] opening the box clears the badge")
        page.click("#imp-close")

        # Settings card + version.
        page.click(".tabbar [data-view=settings]")
        page.wait_for_selector("#fb-new", timeout=8000)
        txt = page.inner_text("#view")
        check("Improve Hearth" in txt and "2026-10-27.1" in txt, f"[{scheme}] Settings shows the Improve card and app version")
        page.screenshot(path=os.path.join(OUT, f"improve-{scheme}-4-settings.png"), full_page=True)

        # Reload button reloads (and the app comes back up).
        page.click("#fb-new")
        page.wait_for_selector(".sheet.improve .turn", timeout=8000)
        with page.expect_navigation(timeout=10000):
            page.locator("[data-act=reload]").first.click()
        page.wait_for_selector("#fb-open", timeout=15000)
        check(True, f"[{scheme}] Reload reloads the app")

        bad = [e for e in errors if "favicon" not in e]
        check(not bad, f"[{scheme}] no console errors: {bad[:3]}")
        browser.close()
    srv.shutdown()


if __name__ == "__main__":
    for scheme in ("light", "dark"):
        run(scheme)
    print(f"\n{len(fails)} failure(s)")
    sys.exit(1 if fails else 0)
