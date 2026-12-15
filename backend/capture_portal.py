#!/usr/bin/env python3
"""Log into Beacon LiVE and scrape the LiVE Dashboard "Show All" (page 1) — region, 8 areas,
62 territories with Today Cash/Credit/Total + Upto Total + Target + Ach% + LM Ason Date + LM Final.
Writes data/dashboard_capture.json in the exact shape apply_dashboard_capture.py expects.

Runs on the USER'S machine (needs network to the portal). Uses a PERSISTENT browser profile so
the login session survives between runs — it only re-enters credentials when the session expired.
Credentials come from the OS keychain (setup_credentials.py) or BEACON_USER/BEACON_PASS env vars;
they are never hardcoded, printed, or logged. It never bypasses CAPTCHA/MFA.

NOTE: this module has NOT been verified against the live portal from the build environment
(no portal access there). Run `python scheduler_hourly.py --once` on your machine to confirm.
"""
import os, sys, json, datetime, re
HERE=os.path.dirname(os.path.abspath(__file__)); ROOT=os.path.dirname(HERE)
BASE="https://sales.beaconpharma.com.bd/ords/f?p=978"
PROFILE=os.path.join(HERE,".browser_profile")   # persistent login session

def get_credentials():
    try:
        import keyring
        u=keyring.get_password("beacon-live","username"); p=keyring.get_password("beacon-live","password")
        if u and p: return u,p
    except Exception: pass
    return os.environ.get("BEACON_USER"), os.environ.get("BEACON_PASS")

# JS that scrapes the three Show-All reports as arrays of cell-text (handles territory pagination).
SCRAPE_JS = r"""
async () => {
  const sleep = ms => new Promise(r=>setTimeout(r,ms));
  const rowsNow = () => [...document.querySelectorAll('tr')]
      .map(tr=>[...tr.querySelectorAll('td')].map(td=>td.textContent.trim()))
      .filter(a=>a.length>=5);
  const region = rowsNow().filter(r=>r.some(c=>/^R\d{4}$/.test(c)));
  const areas  = rowsNow().filter(r=>r.some(c=>/^A\d{4}$/.test(c)));
  // territories: page through until no new codes appear
  const seen=new Set(); let terr=[];
  for(let guard=0; guard<6; guard++){
    rowsNow().filter(r=>r.some(c=>/^T\d{4}$/.test(c))).forEach(r=>{
      const code=r.find(c=>/^T\d{4}$/.test(c));
      if(!seen.has(code)){ seen.add(code); terr.push(r); }
    });
    // find the territory pagination label and click its Next
    const label=[...document.querySelectorAll('.a-IRR-pagination-label')].find(l=>/\bT|Territory/i.test(l.closest('*')?.textContent||'') || /\d+\s*-\s*\d+/.test(l.textContent));
    const terrLabel=[...document.querySelectorAll('.a-IRR-pagination-label')].reverse()
        .find(l=>/\d+\s*-\s*\d+/.test(l.textContent));
    let clicked=false;
    if(terrLabel){
      const pagi=terrLabel.closest('.a-IRR-pagination');
      const next=pagi && [...pagi.querySelectorAll('button,a')].find(b=>(b.getAttribute('title')||'')==='Next');
      if(next && !next.disabled){ next.click(); clicked=true; await sleep(1300); }
    }
    if(!clicked) break;
  }
  return {region, areas, terr};
}
"""

def scrape(page):
    data=page.evaluate(SCRAPE_JS)
    r=data["region"]; a=data["areas"]; t=data["terr"]
    if not r or len(a)<1 or len(t)<1:
        raise RuntimeError(f"scrape returned too little (region={len(r)} areas={len(a)} terr={len(t)}) — not on the dashboard?")
    now=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=6)))
    strip=lambda row:[c.replace(",","") if isinstance(c,str) else c for c in row]  # keep raw; apply script also strips
    return {
      "captured_at":now.isoformat(timespec="seconds"),
      "as_on_day":now.day,
      "source":"Beacon LiVE > LiVE Dashboard (page 1) > Region/Area/Territory Sales (Show All)",
      "region":r[0],
      "area_cols":["AreaCode","AreaName","TodayCash","TodayCredit","TodayTotal","TodayReturn","UptoReturn","UptoCash","UptoCredit","UptoTotal","Target","Ach","LMAson","Growth","SalesOpen","CMCust","LMCust","LMFinal","HMSales","HM"],
      "areas":a,
      "terr_cols":["AreaName","TerrCode","TerrName","TodayCash","TodayCredit","TodayTotal","TodayReturn","UptoReturn","UptoCash","UptoCredit","UptoTotal","Target","Ach","LMAson","Growth","SalesOpen","CMCust","LMCust","LMFinal","HMSales","HM"],
      "territories":t,
    }

# ---------------------------------------------------------------------------------------------
# Authentication — Oracle APEX 21.2, login page 101 (alias LOGIN_DESKTOP)
#
# ROOT CAUSE of the earlier "fills the form but stays on the login page" failure:
#   The login page has p_reload_on_submit = "S" ("reload only on success"). On such pages
#   the Log In button (onclick="apex.submit({request:'LOGIN',validate:true})") does NOT
#   post the form as a normal navigation. apex.submit sends an AJAX POST to wwv_flow.accept,
#   waits for a JSON reply, and only then (a) redirects to the app on success or (b) renders
#   the error into the page on failure. The old code waited with wait_for_load_state(), which
#   returns at once because the page is already "loaded", read the URL while the AJAX
#   request was still in flight, saw LOGIN, and then fired extra submits that cleared APEX's
#   error banner. Result: a clean login page and no error text, whatever the outcome.
#
# Fix: wait until APEX's JS is ready, click Log In ONCE, wait for the wwv_flow.accept
# response and read it, then wait for the real redirect off the login page.
# ---------------------------------------------------------------------------------------------
class PortalError(Exception):          kind = "PortalError"
class MissingCredentials(PortalError): kind = "MissingCredentials"
class CredentialsRejected(PortalError): kind = "CredentialsRejected"
class PortalRejected(PortalError):     kind = "PortalRejected"        # portal error that isn't about credentials
class SubmitNotTriggered(PortalError): kind = "SubmitNotTriggered"    # clicking Log In sent nothing
class NotAuthenticated(PortalError):   kind = "NotAuthenticated"      # no error, but never got into the app
class PortalUnreachable(PortalError):  kind = "PortalUnreachable"     # network / DNS / TLS

EXIT_CODES = {"MissingCredentials":3, "CredentialsRejected":4, "SubmitNotTriggered":5,
              "NotAuthenticated":6, "PortalUnreachable":7, "PortalRejected":8, "PortalError":9}

LOGIN_BUTTONS = ["button[onclick*=\"request:'LOGIN'\"]",        # the exact Beacon button
                 "#wwvFlowForm button.t-Button--success",
                 "button:has-text('Log In')"]
CRED_WORDS = ("invalid", "incorrect", "credential", "password", "does not match",
              "not authorized", "locked", "denied")
NOTIFY_SELECTORS = ["#t_Alert_Notification", ".t-Alert--danger", ".a-Notification",
                    "#APEX_ERROR_MESSAGE", ".t-Form-error"]

_SESSION_RE = re.compile(r"(f\?p=\d+:[A-Za-z0-9_]+:)\d+")
_CONTEXT_RE = re.compile(r"(p_context=\d+:\d+:)\d+")
def redact(text):
    """Hide APEX session ids in anything we log (Actions logs on a public repo are public)."""
    return _CONTEXT_RE.sub(r"\1<session>", _SESSION_RE.sub(r"\1<session>", str(text)))

def log(msg):
    print(f"[login] {redact(msg)}", file=sys.stderr, flush=True)

def on_login_page(page):
    return "LOGIN" in page.url.upper()

def notification_text(page):
    for sel in NOTIFY_SELECTORS:
        try:
            t = page.inner_text(sel, timeout=800).strip()
            if t: return t[:300]
        except Exception:
            continue
    return ""

def parse_submit_response(resp):
    """Read APEX's AJAX page-submit reply: {"redirectURL": ...} on success, {"errors":[...]} on failure.
    Never returns the redirect URL itself (it contains the session id)."""
    info = {"status": resp.status, "json": False, "redirect": False, "messages": [], "body": "read"}
    ctype = (resp.headers.get("content-type") or "").lower()
    if "json" in ctype:
        info["json"] = True
        try: data = resp.json()
        except Exception:
            # on success APEX's JS navigates away at once, after which the browser may no longer
            # hand us the reply body — not an error; the redirect check below decides
            data = None; info["body"] = "unavailable (page already navigating)"
        if isinstance(data, dict):
            info["redirect"] = bool(data.get("redirectURL"))
            for e in data.get("errors") or []:
                if isinstance(e, dict) and e.get("message"):
                    info["messages"].append(str(e["message"]))
            if isinstance(data.get("error"), str):
                info["messages"].append(data["error"])
    return info

def login_if_needed(page, user, pw, attempts=2):
    from playwright.sync_api import TimeoutError as PWTimeout
    if not on_login_page(page):
        log("session still valid — no login needed")
        return
    if not user or not pw:
        raise MissingCredentials("BEACON_USER / BEACON_PASS are not set (check the repo's Actions secrets "
                                 "and the workflow's env block)")
    log("credentials present: username=yes password=yes")      # never values, never lengths
    last = None
    for attempt in range(1, attempts + 1):                       # bounded: no infinite retries
        page.wait_for_selector("#P101_USERNAME", state="visible", timeout=20000)
        try:   # the Log In button calls apex.submit — clicking before APEX's JS is loaded does nothing
            page.wait_for_function("() => !!(window.apex && apex.submit && apex.item)", timeout=20000)
        except PWTimeout:
            raise SubmitNotTriggered("APEX JavaScript never finished loading on the login page")
        page.fill("#P101_USERNAME", user)
        page.fill("#P101_PASSWORD", pw)
        if not page.input_value("#P101_USERNAME") or not page.input_value("#P101_PASSWORD"):
            raise SubmitNotTriggered("the login fields did not accept the typed values")
        button = next((s for s in LOGIN_BUTTONS if page.locator(s).count()), None)
        if not button:
            raise SubmitNotTriggered("Log In button not found on the login page")
        log(f"attempt {attempt}: clicking Log In and waiting for the portal's reply")
        try:   # APEX page submits POST to wwv_flow.accept (match any wwv_flow POST to be safe)
            with page.expect_response(lambda r: r.request.method == "POST" and "wwv_flow" in r.url,
                                      timeout=30000) as reply:
                page.click(button)
            info = parse_submit_response(reply.value)
        except PWTimeout:
            if not on_login_page(page):          # navigated by some other route — that's a success
                log("left the login page"); return
            last = SubmitNotTriggered("clicking Log In sent no login request within 30 s")
            log(f"attempt {attempt}: no login request observed — reloading the login page")
            page.reload(wait_until="networkidle")
            continue
        log(f"attempt {attempt}: reply status={info['status']} json={info['json']} body={info['body']} "
            f"success_redirect={info['redirect']} messages={[m[:120] for m in info['messages']]}")
        if info["messages"] and not info["redirect"]:
            joined = "; ".join(info["messages"])
            if any(w in joined.lower() for w in CRED_WORDS):
                raise CredentialsRejected(f"Beacon rejected the login: {joined}")
            raise PortalRejected(f"Beacon returned an error on login: {joined}")
        if info["status"] >= 400:
            raise PortalRejected(f"Beacon answered the login request with HTTP {info['status']}")
        try:   # success reply → APEX's JS now navigates; wait for that real redirect
            page.wait_for_url(lambda u: "LOGIN" not in u.upper(), timeout=30000)
            log("left the login page")
            return
        except PWTimeout:
            note = notification_text(page)
            if note and any(w in note.lower() for w in CRED_WORDS):
                raise CredentialsRejected(f"Beacon rejected the login: {note}")
            last = NotAuthenticated(f"login reply was HTTP {info['status']} but the page never left the "
                                    f"login screen" + (f"; page shows: {note}" if note else ""))
            log(f"attempt {attempt}: still on the login page after the reply")
    raise last or NotAuthenticated("login did not complete")

def open_portal(page):
    """First navigation, with network failures reported as such."""
    from playwright.sync_api import Error as PWError
    try:
        page.goto(BASE + ":1", wait_until="networkidle", timeout=45000)
    except PWError as e:
        msg = str(e).splitlines()[0]
        if "net::" in msg or "ERR_" in msg or "Timeout" in msg:
            raise PortalUnreachable(f"cannot reach the Beacon portal: {redact(msg)[:200]}")
        raise

DASHBOARD_RE = re.compile(r"f\?p=978:1(?::|$)")
def verify_authenticated(page):
    """Logged in means: off the login page, on the LiVE dashboard, and its sales table is there."""
    from playwright.sync_api import TimeoutError as PWTimeout
    if not DASHBOARD_RE.search(page.url):
        page.goto(BASE + ":1", wait_until="networkidle", timeout=45000)
    if on_login_page(page):
        raise NotAuthenticated("opening the dashboard sent us back to the login page (session not kept)")
    try:
        page.wait_for_function(
            "() => [...document.querySelectorAll('td')].some(td => /^R\\d{4}$/.test(td.textContent.trim()))",
            timeout=30000)
    except PWTimeout:
        raise NotAuthenticated("logged in, but the LiVE dashboard sales table did not appear")
    log("authenticated: LiVE dashboard sales table is present")

def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("ERROR: Playwright not installed. Run: pip install playwright && playwright install chromium", file=sys.stderr); sys.exit(1)
    user,pw=get_credentials()
    diag = {"console": [], "pageerror": [], "requestfailed": []}
    with sync_playwright() as pw_api:
        ctx=pw_api.chromium.launch_persistent_context(PROFILE, headless=True)
        page=ctx.new_page()
        # sanitized diagnostics only (no request bodies, no cookies)
        page.on("console", lambda m: diag["console"].append(m.text[:200])
                if m.type == "error" and len(diag["console"]) < 8 else None)
        page.on("pageerror", lambda e: diag["pageerror"].append(str(e)[:200])
                if len(diag["pageerror"]) < 8 else None)
        page.on("requestfailed", lambda r: diag["requestfailed"].append(
                f"{r.method} {r.url.split('?')[0]} {r.failure}")
                if len(diag["requestfailed"]) < 8 else None)
        try:
            open_portal(page)
            login_if_needed(page, user, pw)
            verify_authenticated(page)
            cap=scrape(page)
        except PortalError as e:
            print(f"ERROR [{e.kind}]: {redact(e)}", file=sys.stderr)
            for k, v in diag.items():
                for line in v: print(f"  {k}: {redact(line)}", file=sys.stderr)
            ctx.close()
            sys.exit(EXIT_CODES.get(e.kind, 9))
        finally:
            try: ctx.close()
            except Exception: pass
    out=os.path.join(ROOT,"data","dashboard_capture.json")
    json.dump(cap, open(out,"w"), indent=1)
    print(f"captured {len(cap['areas'])} areas, {len(cap['territories'])} territories, as-on day {cap['as_on_day']} -> {out}")

if __name__=="__main__":
    main()
