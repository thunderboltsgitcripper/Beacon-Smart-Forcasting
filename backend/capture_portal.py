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

def login_if_needed(page, user, pw):
    if "LOGIN" not in page.url.upper():
        return
    if not (user and pw):
        raise PermissionError("Beacon session expired and no stored credentials — set BEACON_USER / BEACON_PASS")
    # Beacon APEX login page (page 101): #P101_USERNAME, #P101_PASSWORD, a <button> "Log In" that submits via JS.
    page.wait_for_selector("#P101_USERNAME", timeout=20000)
    page.fill("#P101_USERNAME", user)
    page.fill("#P101_PASSWORD", pw)
    # confirm the fields actually received the values (length only — never print secrets)
    try:
        ul=len(page.input_value("#P101_USERNAME")); pl=len(page.input_value("#P101_PASSWORD"))
        print(f"[login] filled username_len={ul} password_len={pl}", file=sys.stderr)
    except Exception: pass
    # submit: click the real Log In button, then escalate if still on the login page
    def submit_try():
        for sel in ["#wwvFlowForm button.t-Button--success","button.t-Button--success",
                    "button:has-text('Log In')","#wwvFlowForm button"]:
            try: page.click(sel, timeout=4000); return True
            except Exception: continue
        return False
    submit_try()
    try: page.wait_for_load_state("networkidle", timeout=20000)
    except Exception: pass
    if "LOGIN" in page.url.upper():
        try: page.evaluate("() => { if (window.apex && apex.submit) apex.submit('LOGIN'); else document.getElementById('wwvFlowForm').submit(); }")
        except Exception: pass
        try: page.wait_for_load_state("networkidle", timeout=20000)
        except Exception: pass
    if "LOGIN" in page.url.upper():
        try: page.press("#P101_PASSWORD","Enter"); page.wait_for_load_state("networkidle", timeout=15000)
        except Exception: pass
    if "LOGIN" in page.url.upper():
        # dump what the runner actually sees, so we can tell creds-wrong vs. form/bot-block vs. selector
        title=url=body=""
        try: title=page.title()
        except Exception: pass
        try: url=page.url
        except Exception: pass
        try: body=page.inner_text("body")[:1500]
        except Exception: pass
        print("---- LOGIN DEBUG (still on login page) ----", file=sys.stderr)
        print("url:", url, file=sys.stderr)
        print("title:", title, file=sys.stderr)
        print("page text:", repr(body), file=sys.stderr)
        print("---- END LOGIN DEBUG ----", file=sys.stderr)
        low=body.lower()
        if any(w in low for w in ["invalid","incorrect","does not match","wrong","not authorized","locked"]):
            raise PermissionError("login failed — the portal rejected the credentials. Fix BEACON_USER / BEACON_PASS and re-run. (see LOGIN DEBUG above)")
        raise PermissionError("login failed — still on the login page, portal showed no obvious error. See the LOGIN DEBUG block above and send it to me.")

def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("ERROR: Playwright not installed. Run: pip install playwright && playwright install chromium", file=sys.stderr); sys.exit(1)
    user,pw=get_credentials()
    with sync_playwright() as pw_api:
        ctx=pw_api.chromium.launch_persistent_context(PROFILE, headless=True)
        page=ctx.new_page()
        try:
            page.goto(BASE+":1", wait_until="networkidle", timeout=30000)
            login_if_needed(page, user, pw)
            if "978:1" not in page.url:
                page.goto(BASE+":1", wait_until="networkidle", timeout=30000)
            cap=scrape(page)
        finally:
            ctx.close()
    out=os.path.join(ROOT,"data","dashboard_capture.json")
    json.dump(cap, open(out,"w"), indent=1)
    print(f"captured {len(cap['areas'])} areas, {len(cap['territories'])} territories, as-on day {cap['as_on_day']} -> {out}")

if __name__=="__main__":
    main()
