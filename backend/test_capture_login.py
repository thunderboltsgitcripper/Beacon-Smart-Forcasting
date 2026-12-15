#!/usr/bin/env python3
"""Focused tests for capture_portal.py authentication.

Runs against a LOCAL MOCK of the Beacon APEX 21.2 login page (synthetic, NOT the real portal).
The mock copies the mechanics read off the live login page on 2026-12-15:
  - #P101_USERNAME / #P101_PASSWORD, form #wwvFlowForm, hidden p_reload_on_submit = "S"
  - Log In button: onclick="apex.submit({request:'LOGIN',validate:true})"
  - apex.submit does an AJAX POST to wwv_flow.accept and gets back JSON:
    {"redirectURL": ...} on success, {"errors":[{"message":"Invalid Login Credentials"}]} on failure
  - APEX's JS becomes available after a short delay, and the server takes a moment to answer
"""
import io, os, sys, json, re, time, threading, contextlib, importlib.util
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("cp", os.path.join(HERE, "capture_portal.py"))
cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)

GOOD_USER, GOOD_PASS = "tester", "s3cr3t-pw"
SESSION = "555000111"
MODE = {"apex_delay_ms": 700, "no_apex": False}

LOGIN_HTML = """<!doctype html><html><head><title>Beacon</title></head><body>
<form id="wwvFlowForm" action="/ords/wwv_flow.accept?p_context=978:101:%(s)s" method="post">
 <input type="hidden" name="p_flow_id" value="978"><input type="hidden" name="p_flow_step_id" value="101">
 <input type="hidden" name="p_reload_on_submit" value="S">
 <div id="t_Alert_Notification"></div>
 <input type="text" id="P101_USERNAME" name="P101_USERNAME" placeholder="username">
 <input type="password" id="P101_PASSWORD" name="P101_PASSWORD" placeholder="password"
        onkeypress="return apex.submit({request:'P101_PASSWORD',submitIfEnter:event})">
 <button class="t-Button t-Button--success" type="button" id="B1405647997826145122"
        onclick="apex.submit({request:'LOGIN',validate:true});"><span>Log In</span></button>
</form>
<script>
 function defineApex(){
  window.apex = { item: id => ({getValue: () => document.getElementById(id).value}),
   submit: function(o){
     if (o && o.submitIfEnter && o.submitIfEnter.key !== 'Enter') return true;
     var note=document.getElementById('t_Alert_Notification'); note.textContent='';   // APEX clears messages
     var body=new URLSearchParams();
     body.append('P101_USERNAME',document.getElementById('P101_USERNAME').value);
     body.append('P101_PASSWORD',document.getElementById('P101_PASSWORD').value);
     body.append('p_request',(o&&o.request)||o);
     fetch(document.getElementById('wwvFlowForm').action,{method:'POST',body:body,
           headers:{'Content-Type':'application/x-www-form-urlencoded'}})
      .then(r=>r.json()).then(d=>{
        if(d.redirectURL){ location.href=d.redirectURL; }
        else if(d.errors){ note.textContent=d.errors.map(e=>e.message).join(' '); }
      });
     return false;
   }};
 }
 %(apex_boot)s
</script></body></html>"""

DASH_HTML = """<!doctype html><html><head><title>Beacon LiVE</title></head><body><table>
<tr><td>Zone-5</td><td>R0028</td><td>B.BARIA</td><td>1,19,652</td><td>13,070</td><td>1,32,722</td></tr>
<tr><td>A0024</td><td>Bhairab</td><td>0</td><td>0</td><td>0</td><td>0</td></tr>
<tr><td>B. Baria-A</td><td>T1632</td><td>B.Baria-11</td><td>0</td><td>0</td><td>0</td></tr>
</table></body></html>"""

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="text/html", headers=None):
        b = body.encode(); self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        for k, v in (headers or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if "p=978:LOGIN" in self.path:
            boot = "" if MODE["no_apex"] else "setTimeout(defineApex,%d);" % MODE["apex_delay_ms"]
            return self._send(200, LOGIN_HTML % {"s": SESSION, "apex_boot": boot})
        if "p=978:1" in self.path:
            if "AUTH=ok" in (self.headers.get("Cookie") or ""):
                return self._send(200, DASH_HTML)
            self.send_response(302)
            self.send_header("Location", f"/ords/f?p=978:LOGIN_DESKTOP:{SESSION}:::::"); self.end_headers(); return
        self._send(404, "nf")
    def do_POST(self):
        if "wwv_flow.accept" in self.path:
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(n).decode())
            time.sleep(0.7)                                   # the portal takes a moment to answer
            u = (form.get("P101_USERNAME") or [""])[0]; p = (form.get("P101_PASSWORD") or [""])[0]
            if u == GOOD_USER and p == GOOD_PASS:
                return self._send(200, json.dumps({"redirectURL": f"/ords/f?p=978:1:{SESSION}"}),
                                  "application/json", {"Set-Cookie": "AUTH=ok; Path=/"})
            return self._send(200, json.dumps({"errors": [{"message": "Invalid Login Credentials"}]}),
                              "application/json")
        self._send(404, "nf")

def start_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv

def old_login_v2(page, user, pw):
    """The pre-fix logic (one click, wait_for_load_state, check the URL), kept here to reproduce the bug."""
    page.wait_for_selector("#P101_USERNAME", timeout=20000)
    page.fill("#P101_USERNAME", user); page.fill("#P101_PASSWORD", pw)
    try: page.get_by_role("button", name=re.compile("log ?in", re.I)).first.click(timeout=4000)
    except Exception: page.press("#P101_PASSWORD", "Enter")
    page.wait_for_load_state("networkidle", timeout=30000)
    return "LOGIN" not in page.url.upper()

P = F = 0
def check(name, cond, detail=""):
    global P, F
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))
    P += bool(cond); F += (not cond)

def main():
    from playwright.sync_api import sync_playwright
    srv = start_server(); port = srv.server_address[1]
    cp.BASE = f"http://127.0.0.1:{port}/ords/f?p=978"

    # pure unit checks
    check("redact hides session in f?p URL", cp.redact("f?p=978:1:12458654944939") == "f?p=978:1:<session>")
    check("redact hides session in p_context",
          cp.redact("wwv_flow.accept?p_context=978:101:7815382366818") == "wwv_flow.accept?p_context=978:101:<session>")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        def fresh():
            ctx = browser.new_context(); page = ctx.new_page()
            page.goto(cp.BASE + ":1", wait_until="networkidle"); return ctx, page

        # 1. reproduce the original bug
        ctx, page = fresh()
        ok = old_login_v2(page, GOOD_USER, GOOD_PASS)
        check("OLD logic fails with CORRECT credentials (bug reproduced)", ok is False)
        check("OLD logic: page shows no error text, just like the GitHub log",
              page.inner_text("#t_Alert_Notification").strip() == "")
        ctx.close()

        # 2. fixed logic, correct credentials → authenticated + data reachable
        ctx, page = fresh(); err = io.StringIO()
        with contextlib.redirect_stderr(err):
            cp.login_if_needed(page, GOOD_USER, GOOD_PASS)
            cp.verify_authenticated(page)
            cap = cp.scrape(page)
        logs = err.getvalue()
        check("NEW logic leaves the login page", not cp.on_login_page(page), page.url)
        check("NEW logic: dashboard sales table verified", "authenticated" in logs)
        check("NEW logic: scrape reads region R0028 after login", cap["region"][1] == "R0028")
        check("NEW logic: waited for and logged the portal's login reply", "reply status=200" in logs, logs)
        check("NEW logic: success decided by the real redirect, not the click", "left the login page" in logs, logs)
        success_logs = logs
        ctx.close()

        # 3. wrong password → specific CredentialsRejected with the portal's own message
        ctx, page = fresh(); err = io.StringIO(); raised = None
        with contextlib.redirect_stderr(err):
            try: cp.login_if_needed(page, GOOD_USER, "wrong-pass")
            except cp.PortalError as e: raised = e
        check("wrong password → CredentialsRejected", isinstance(raised, cp.CredentialsRejected), repr(raised))
        check("…with the portal's message", raised is not None and "Invalid Login Credentials" in str(raised))
        fail_logs = err.getvalue()
        ctx.close()

        # 4. missing credentials → MissingCredentials (before touching the form)
        ctx, page = fresh(); raised = None
        with contextlib.redirect_stderr(io.StringIO()):
            try: cp.login_if_needed(page, "", "")
            except cp.PortalError as e: raised = e
        check("missing credentials → MissingCredentials", isinstance(raised, cp.MissingCredentials), repr(raised))
        ctx.close()

        # 5. APEX JS never loads → SubmitNotTriggered (instead of a silent stay on the login page)
        MODE["no_apex"] = True
        ctx, page = fresh(); raised = None
        with contextlib.redirect_stderr(io.StringIO()):
            try: cp.login_if_needed(page, GOOD_USER, GOOD_PASS)
            except cp.PortalError as e: raised = e
        check("APEX JS never loads → SubmitNotTriggered", isinstance(raised, cp.SubmitNotTriggered), repr(raised))
        MODE["no_apex"] = False
        ctx.close()

        # 6. portal unreachable → PortalUnreachable
        real_base = cp.BASE; cp.BASE = "http://127.0.0.1:9/ords/f?p=978"
        ctx = browser.new_context(); page = ctx.new_page(); raised = None
        try: cp.open_portal(page)
        except cp.PortalError as e: raised = e
        check("unreachable portal → PortalUnreachable", isinstance(raised, cp.PortalUnreachable), repr(raised))
        cp.BASE = real_base; ctx.close()

        # 7. logs never expose secrets or session ids
        all_logs = success_logs + fail_logs
        check("logs never contain the password", GOOD_PASS not in all_logs and "wrong-pass" not in all_logs)
        check("logs never contain the username", GOOD_USER not in all_logs)
        check("logs never print credential lengths", "_len" not in all_logs)
        check("logs never contain a raw session id", SESSION not in all_logs)
        browser.close()
    srv.shutdown()
    print(f"\n{P} passed, {F} failed")
    sys.exit(1 if F else 0)

if __name__ == "__main__":
    main()
