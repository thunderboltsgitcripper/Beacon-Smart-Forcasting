#!/usr/bin/env python3
"""
Beacon LiVE — autonomous data core (self-hosted).
SQLite history with versioning, idempotent ingestion, month-aware daily reconstruction,
adaptive forecasting, rolling-origin backtesting, and an event log.

Honest scope: builds true history ONLY from the daily snapshots it ingests. It never
fabricates history and never derives product/territory daily values from a regional
aggregate. Product-level history stays blocked until Beacon restores the detailed-sales
DB link (ORA-12170 / ORA-02019); the schema already has room for it.
"""
import sqlite3, json, os, calendar, datetime, hashlib

DB_DEFAULT = os.path.join(os.path.dirname(__file__), "beacon.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots(
  id INTEGER PRIMARY KEY, business_date TEXT, captured_at TEXT, portal_header TEXT,
  source TEXT, content_hash TEXT, superseded INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS observations(
  id INTEGER PRIMARY KEY, snapshot_id INTEGER, business_date TEXT,
  level TEXT, unit_code TEXT, unit_name TEXT, parent_code TEXT,
  metric TEXT, value REAL, kind TEXT,           -- reported | reconstructed
  source_report TEXT, granularity TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS daily(
  id INTEGER PRIMARY KEY, business_date TEXT, level TEXT, unit_code TEXT,
  metric TEXT, value REAL, kind TEXT, snapshot_id INTEGER, created_at TEXT,
  UNIQUE(business_date, level, unit_code, metric));
CREATE TABLE IF NOT EXISTS forecasts(
  id INTEGER PRIMARY KEY, run_at TEXT, business_date TEXT, level TEXT, unit_code TEXT,
  unit_name TEXT, mtd REAL, ensemble REAL, lo REAL, hi REAL, target REAL,
  proj_ach REAL, basis TEXT, n_history_days INTEGER, months_used INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS model_versions(
  id INTEGER PRIMARY KEY, created_at TEXT, method TEXT, train_range TEXT,
  metrics TEXT, promoted INTEGER DEFAULT 0, note TEXT);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, ts TEXT, type TEXT, severity TEXT, message TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS sync_log(
  id INTEGER PRIMARY KEY, ts TEXT, outcome TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_obs ON observations(level,unit_code,metric,business_date);
CREATE INDEX IF NOT EXISTS ix_daily ON daily(level,unit_code,metric,business_date);
"""

NUM = lambda x: None if x in (None, "", "-") else (x if isinstance(x,(int,float)) else float(str(x).replace(",","")))
NOW = lambda: datetime.datetime.now().isoformat(timespec="seconds")

# map the snapshot's table-header names -> internal metric keys
COLMAP = {
  "Upto Total":"upto_total","Upto Cash":"upto_cash","Upto Credit":"upto_credit","Upto Return":"upto_return",
  "Target":"target","Ach %":"ach_pct","LM Ason Date":"lm_ason_date","Growth":"growth",
  "LM Final Sales":"lm_final_sales","CM Total Customer":"cm_customers","LM Total Customer":"lm_customers",
}

MONTHLY_SCHEMA = """
CREATE TABLE IF NOT EXISTS monthly(
  id INTEGER PRIMARY KEY, ym TEXT, level TEXT, unit_code TEXT, unit_name TEXT,
  metric TEXT, value REAL, kind TEXT, source_file TEXT, source_row INTEGER,
  created_at TEXT, UNIQUE(ym, level, unit_code, metric));
"""

def _migrate(con):
    """Non-destructive: add lineage columns / monthly table if missing. Never drops data."""
    con.executescript(MONTHLY_SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(observations)").fetchall()}
    for name,decl in (("source_file","TEXT"),("source_row","INTEGER"),("raw_value","TEXT")):
        if name not in cols:
            con.execute(f"ALTER TABLE observations ADD COLUMN {name} {decl}")
    dcols = {r[1] for r in con.execute("PRAGMA table_info(daily)").fetchall()}
    for name,decl in (("source_file","TEXT"),):
        if name not in dcols:
            con.execute(f"ALTER TABLE daily ADD COLUMN {name} {decl}")

def connect(db=DB_DEFAULT):
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    _migrate(con)
    con.commit()
    return con

def log_event(con, type, message, severity="info", data=None):
    con.execute("INSERT INTO events(ts,type,severity,message,data) VALUES(?,?,?,?,?)",
                (NOW(), type, severity, message, json.dumps(data) if data else None))

# ---------------- INGESTION ----------------
def _rows_from_snapshot(snap):
    """Yield (level, unit_code, unit_name, parent_code, {metric:value}) from a capture JSON."""
    reg = snap.get("region") or {}
    rcode = reg.get("Region Code") or reg.get("region_code") or "R0028"
    rname = reg.get("Region Name") or reg.get("region_name") or "B.BARIA"
    def metrics(d):
        out = {}
        for k,v in d.items():
            key = COLMAP.get(k.strip()) if isinstance(k,str) else None
            if key: out[key] = NUM(v)
        # also accept already-normalized keys
        for k in ("upto_total","upto_cash","upto_credit","upto_return","target","ach_pct",
                  "lm_ason_date","growth","lm_final_sales","cm_customers","lm_customers"):
            if k in d and k not in out: out[k]=NUM(d[k])
        return out
    yield ("region", rcode, rname, None, metrics(reg))
    for a in snap.get("areas", []):
        yield ("area", a.get("Area Code") or a.get("area_code"), a.get("Area Name") or a.get("area_name"),
               rcode, metrics(a))
    # territories carry Area Name; resolve to area_code via the areas list
    acode_by_name = {(a.get("Area Name") or a.get("area_name")): (a.get("Area Code") or a.get("area_code"))
                     for a in snap.get("areas", [])}
    for t in snap.get("territories", []):
        an = t.get("Area Name") or t.get("area_name")
        yield ("territory", t.get("Territory Code") or t.get("territory_code"),
               t.get("Territory Name") or t.get("territory_name"), acode_by_name.get(an), metrics(t))
    # OPTIONAL brand rows (region-level brand MTD). Enables brand-level daily history once
    # the capture includes brands. SKU / product-by-territory stay unavailable (DB link down).
    for b in snap.get("brands", []):
        bc_code = b.get("Brand Code") or b.get("brand_code")
        if not bc_code: continue
        m = {}
        if b.get("Cm Sales") is not None or b.get("cm_sales") is not None:
            m["cm_sales"] = NUM(b.get("Cm Sales", b.get("cm_sales")))
        yield ("brand", bc_code, b.get("Brand Name") or b.get("brand_name"), rcode, m)

def ingest_snapshot(con, snap, source="snapshot"):
    """Idempotent. Returns dict(summary). Preserves versions; reconstructs daily deltas."""
    bdate = snap.get("snapshot_date") or snap.get("business_date") or datetime.date.today().isoformat()
    captured = snap.get("captured_at") or NOW()
    header = snap.get("portal_header","")
    rows = list(_rows_from_snapshot(snap))
    chash = hashlib.sha256(json.dumps([(l,u,m) for l,u,_,_,m in rows], sort_keys=True).encode()).hexdigest()[:16]

    prior = con.execute("SELECT id,content_hash FROM snapshots WHERE business_date=? AND superseded=0", (bdate,)).fetchone()
    if prior and prior[1] == chash:
        con.execute("INSERT INTO sync_log(ts,outcome,detail) VALUES(?,?,?)",(NOW(),"skip","identical snapshot for "+bdate))
        con.commit(); return {"outcome":"duplicate","business_date":bdate}
    correction = bool(prior)
    if prior:
        con.execute("UPDATE snapshots SET superseded=1 WHERE id=?", (prior[0],))
        log_event(con,"correction","Values changed for "+bdate+"; stored as a new version.","warn")

    cur = con.execute("INSERT INTO snapshots(business_date,captured_at,portal_header,source,content_hash,created_at) VALUES(?,?,?,?,?,?)",
                      (bdate,captured,header,source,chash,NOW()))
    sid = cur.lastrowid
    for level,ucode,uname,pcode,mets in rows:
        if not ucode: continue
        for metric,val in mets.items():
            if val is None: continue
            con.execute("""INSERT INTO observations(snapshot_id,business_date,level,unit_code,unit_name,parent_code,
                           metric,value,kind,source_report,granularity,created_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (sid,bdate,level,ucode,uname,pcode,metric,val,"reported","dashboard","month_to_date",NOW()))
    recon = _reconstruct_daily(con, bdate, sid, rows)
    con.execute("INSERT INTO sync_log(ts,outcome,detail) VALUES(?,?,?)",
                (NOW(), "correction" if correction else "ingested", f"{bdate}: {len(rows)} units, {recon} daily points"))
    log_event(con,"new_data",f"Ingested {bdate}: {len(rows)} units, {recon} daily points derived.","info",
              {"business_date":bdate,"units":len(rows)})
    con.commit()
    return {"outcome":"correction" if correction else "ingested","business_date":bdate,"units":len(rows),"daily_points":recon}

CUM_METRICS = ("upto_total","upto_cash","upto_credit","upto_return","cm_sales")

def rebuild_daily(con):
    """Deterministically rebuild the ENTIRE daily table from non-superseded reported
    cumulative observations. Idempotent. Month-boundary aware. Labels first-in-month 'seed'.
    Use after bulk historical imports (the live single-snapshot path uses _reconstruct_daily)."""
    con.execute("DELETE FROM daily")
    series = con.execute("""SELECT o.level,o.unit_code,o.metric,o.business_date,o.value,o.snapshot_id
        FROM observations o JOIN snapshots s ON s.id=o.snapshot_id AND s.superseded=0
        WHERE o.kind='reported' AND o.metric IN (%s)
        ORDER BY o.level,o.unit_code,o.metric,o.business_date""" % ",".join("?"*len(CUM_METRICS)), CUM_METRICS)
    made=0; prev_key=None; prev_date=None; prev_val=None
    for level,unit,metric,bd,val,sid in series.fetchall():
        key=(level,unit,metric); d=datetime.date.fromisoformat(bd)
        if key!=prev_key:
            prev_key=key; prev_date=None; prev_val=None
        if prev_date and prev_date.year==d.year and prev_date.month==d.month:
            daily_val=val-prev_val; kind="reconstructed"
        else:
            daily_val=val; kind="seed"
        if kind=="reconstructed" and daily_val<0:
            log_event(con,"negative_daily",f"{level} {unit} {metric} fell on {bd} ({daily_val:.0f}) — return/correction, kept.","warn")
        con.execute("""INSERT OR REPLACE INTO daily(business_date,level,unit_code,metric,value,kind,snapshot_id,created_at)
                       VALUES(?,?,?,?,?,?,?,?)""",(bd,level,unit,metric,daily_val,kind,sid,NOW()))
        prev_date=d; prev_val=val; made+=1
    con.commit(); return made

def _reconstruct_daily(con, bdate, sid, rows):
    """daily[d] = cumulative[d] - cumulative[d-1] within the same month.
    kind='reconstructed' only when a true consecutive prior day exists; the first capture
    of a month (no comparable prior) is kind='seed' — it holds cumulative-to-date, NOT one
    day's sales, and must never be read as a daily delta.
    Prior lookup ignores superseded snapshot versions so corrections don't poison deltas."""
    d = datetime.date.fromisoformat(bdate)
    made = 0
    for level,ucode,uname,pcode,mets in rows:
        if not ucode: continue
        for metric in ("upto_total","upto_cash","upto_credit","upto_return","cm_sales"):
            cum = mets.get(metric)
            if cum is None: continue
            prev = con.execute("""SELECT o.business_date,o.value FROM observations o
                 JOIN snapshots s ON s.id=o.snapshot_id AND s.superseded=0
                 WHERE o.level=? AND o.unit_code=? AND o.metric=? AND o.kind='reported' AND o.business_date<?
                 ORDER BY o.business_date DESC LIMIT 1""",(level,ucode,metric,bdate)).fetchone()
            same_month = False
            if prev:
                pd = datetime.date.fromisoformat(prev[0])
                same_month = (pd.year==d.year and pd.month==d.month)
            if prev and same_month:
                daily_val = cum - prev[1]; kind = "reconstructed"
            else:
                daily_val = cum; kind = "seed"   # cumulative baseline, not a single day's sales
            if kind=="reconstructed" and daily_val is not None and daily_val < 0:
                log_event(con,"negative_daily",
                          f"{level} {ucode} {metric} fell on {bdate} ({daily_val:.0f}) — likely a return/correction, kept as-is.","warn",
                          {"unit":ucode,"metric":metric,"value":daily_val})
            con.execute("""INSERT OR REPLACE INTO daily(business_date,level,unit_code,metric,value,kind,snapshot_id,created_at)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (bdate,level,ucode,metric,daily_val,kind,sid,NOW()))
            made += 1
    return made

# ---------------- FORECASTING (adaptive) ----------------
def _month_days(d): return calendar.monthrange(d.year,d.month)[1]

def forecast_unit(con, level, ucode, bdate):
    """Adaptive: day-of-month profile from accumulated history if available, else last-month shape, else run-rate."""
    d = datetime.date.fromisoformat(bdate); dom = d.day; dim = _month_days(d)
    o = {m: con.execute("""SELECT value FROM observations WHERE level=? AND unit_code=? AND metric=? AND business_date=? AND kind='reported'
         ORDER BY id DESC LIMIT 1""",(level,ucode,m,bdate)).fetchone() for m in
         ("upto_total","target","lm_ason_date","lm_final_sales")}
    g = lambda m: (o[m][0] if o[m] else None)
    mtd, target, lma, lmf = g("upto_total"), g("target"), g("lm_ason_date"), g("lm_final_sales")
    if mtd is None: return None
    methods = {}; basis = "last_month_shape"; months_used = 0
    # how many prior complete-month daily curves do we have for this unit?
    hist_days = con.execute("SELECT COUNT(*) FROM daily WHERE level=? AND unit_code=? AND metric='upto_total'",(level,ucode)).fetchone()[0]
    # --- day-of-month profile (needs >=1 prior month of reconstructed daily) ---
    prof = _dom_profile(con, level, ucode)
    if prof and prof.get(dom):
        methods["dom_profile"] = mtd / prof[dom]   # prof[dom]=avg fraction of final reached by this day
        basis = "day_of_month_profile"; months_used = prof["_months"]
    # --- last-month shape (always available from the snapshot) ---
    if lma not in (None,0) and lmf is not None:
        methods["lm_ratio"] = mtd * (lmf/lma)
        rem_prev = _month_days(_prev_month(d)) - dom
        if rem_prev > 0: methods["lm_pace"] = mtd + ((lmf-lma)/rem_prev)*(dim-dom)
    naive = mtd/dom*dim if dom>0 else None
    vals = [v for v in methods.values() if v and v>=0]
    if not vals:
        if naive is None: return None
        ens, lo, hi, basis = naive, naive*0.8, naive*1.2, "run_rate_only"
    else:
        ens = sum(vals)/len(vals); lo, hi = min(vals), max(vals)
        if hi-lo < 0.04*ens: lo, hi = ens*0.93, ens*1.07
    return {"level":level,"unit_code":ucode,"mtd":mtd,"ensemble":round(ens,2),"lo":round(lo,2),"hi":round(hi,2),
            "target":target,"proj_ach":round(ens/target*100,2) if target else None,
            "naive_run_rate":round(naive,2) if naive else None,"basis":basis,
            "n_history_days":hist_days,"months_used":months_used,
            "methods":{k:round(v,2) for k,v in methods.items()}}

def _prev_month(d):
    return (d.replace(day=1) - datetime.timedelta(days=1))

def _dom_profile(con, level, ucode):
    """Average cumulative fraction-of-final reached by each day-of-month, over complete prior months."""
    rows = con.execute("""SELECT business_date,value FROM observations
       WHERE level=? AND unit_code=? AND metric='upto_total' AND kind='reported' ORDER BY business_date""",(level,ucode)).fetchall()
    bymonth = {}
    for bd,val in rows:
        dt = datetime.date.fromisoformat(bd); bymonth.setdefault((dt.year,dt.month),{})[dt.day]=val
    today = datetime.date.today()
    fracs = {}; months = 0
    for (y,m),days in bymonth.items():
        if (y,m) >= (today.year,today.month): continue      # skip current (incomplete) month
        dim = calendar.monthrange(y,m)[1]
        if max(days) < dim-1: continue                      # require coverage to (near) month end; else not complete
        final = days.get(dim) or days.get(max(days))        # final = last available day's cumulative
        if not final: continue
        months += 1
        for dd,val in days.items(): fracs.setdefault(dd,[]).append(val/final)
    if months < 1: return None
    prof = {dd: sum(xs)/len(xs) for dd,xs in fracs.items()}; prof["_months"]=months
    return prof

def _load_mm():
    import importlib.util, os
    p=os.path.join(os.path.dirname(os.path.abspath(__file__)),"month_models.py")
    s=importlib.util.spec_from_file_location("month_models",p); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); return m

def _month_aware_override(con, level, ucode, bdate, base):
    """If >=2 complete months exist, use the backtest-selected month-aware model for the
    live origin; else return base unchanged. Never activates without real history."""
    try:
        mm=_load_mm(); sel=mm.select(con, level, ucode)
        if sel.get("status")!="ready": return base
        d=datetime.date.fromisoformat(bdate); dim=_month_days(d)
        curves=mm.monthly_curves(con, level, ucode)
        prior=[c for c in curves if (c["year"],c["month"])<(d.year,d.month)]
        mtd=base.get("mtd")
        ests=mm.estimates(prior, d.month, d.year, d.day, mtd, dim)
        chosen=sel["chosen_model"]
        if chosen not in ests: return base
        vals=[v for v in ests.values() if v and v>=0]
        ens=ests[chosen]; lo,hi=(min(vals),max(vals)) if len(vals)>1 else (ens*0.93,ens*1.07)
        out=dict(base); out["ensemble"]=round(ens,2); out["lo"]=round(lo,2); out["hi"]=round(hi,2)
        out["basis"]="month_aware:"+chosen; out["months_used"]=sel["complete_months"]
        out["methods"]={k:round(v,2) for k,v in ests.items()}
        if base.get("target"): out["proj_ach"]=round(ens/base["target"]*100,2)
        return out
    except Exception as e:
        log_event(con,"forecast_note",f"month-aware override skipped for {level} {ucode}: {e}","info")
        return base

def run_forecasts(con, bdate=None):
    bdate = bdate or con.execute("SELECT MAX(business_date) FROM snapshots WHERE superseded=0").fetchone()[0]
    if not bdate: return 0
    con.execute("DELETE FROM forecasts WHERE business_date=?", (bdate,))
    units = con.execute("""SELECT DISTINCT level,unit_code,unit_name FROM observations WHERE business_date=?""",(bdate,)).fetchall()
    n=0
    for level,ucode,uname in units:
        f = forecast_unit(con, level, ucode, bdate)
        if not f: continue
        f = _month_aware_override(con, level, ucode, bdate, f)
        con.execute("""INSERT INTO forecasts(run_at,business_date,level,unit_code,unit_name,mtd,ensemble,lo,hi,target,
                       proj_ach,basis,n_history_days,months_used,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (NOW(),bdate,level,ucode,uname,f["mtd"],f["ensemble"],f["lo"],f["hi"],f["target"],
                     f["proj_ach"],f["basis"],f["n_history_days"],f["months_used"],json.dumps(f["methods"])))
        n+=1
    log_event(con,"forecast_run",f"Recomputed {n} forecasts for {bdate}.","info")
    con.commit(); return n

# ---------------- BACKTEST (rolling-origin) ----------------
def _monthly_cumulative(con, level, unit):
    """{ 'YYYY-MM': {day:cumulative_upto_total} } from non-superseded reported observations."""
    rows = con.execute("""SELECT o.business_date,o.value FROM observations o
        JOIN snapshots s ON s.id=o.snapshot_id AND s.superseded=0
        WHERE o.level=? AND o.unit_code=? AND o.metric='upto_total' AND o.kind='reported'
        ORDER BY o.business_date""",(level,unit)).fetchall()
    out={}
    for bd,val in rows:
        d=datetime.date.fromisoformat(bd); out.setdefault(f"{d.year:04d}-{d.month:02d}",{})[d.day]=val
    return out

def _complete_months(bymonth):
    comp={}
    for ym,days in bymonth.items():
        y,m=map(int,ym.split("-")); dim=calendar.monthrange(y,m)[1]
        if days and max(days) >= dim-1:
            comp[ym]={"days":days,"dim":dim,"final":days.get(dim) or days[max(days)]}
    return comp

def _at(days,k):
    """cumulative at day<=k that is actually observed (nearest prior); None if none."""
    ks=[d for d in days if d<=k]
    return days[max(ks)] if ks else None

def backtest(con, level="region", unit="R0028", checkpoints=(5,7,10,12,15,20,25)):
    """Chronological rolling-origin backtest with four baselines. Needs >=2 complete months.
    Uses ONLY months strictly before the one being predicted (no future leakage)."""
    bymonth=_monthly_cumulative(con, level, unit)
    comp=_complete_months(bymonth)
    order=sorted(comp)
    if len(order) < 2:
        return {"status":"insufficient_history","level":level,"unit":unit,
                "complete_months":len(order),"months":order,
                "note":"Need >=2 complete months of daily captures to backtest honestly. Keep capturing."}
    methods=["prev_month_prop","dom_profile","avg_remaining_daily","seasonal_naive","moving_average"]
    acc={cp:{mth:{"err":[],"abs":[],"act":[]} for mth in methods} for cp in checkpoints}
    cover={cp:{"in":0,"n":0} for cp in checkpoints}
    for i,ym in enumerate(order):
        if i==0: continue                       # need a prior month
        prior=order[:i]                         # strictly earlier = rolling origin
        cur=comp[ym]; dim=cur["dim"]; actual=cur["final"]
        prof_src=[comp[p] for p in prior]
        # history-only baselines (MTD-independent): previous-year same month, and moving average of finals
        y,m=map(int,ym.split("-")); py=f"{y-1:04d}-{m:02d}"
        seasonal = comp[py]["final"] if py in comp else None
        mavg = sum(p["final"] for p in prof_src)/len(prof_src) if prof_src else None
        for cp in checkpoints:
            if cp>=dim: continue
            mtd=_at(cur["days"],cp)
            if mtd is None: continue
            ests={}
            pm=comp[prior[-1]]; pm_k=_at(pm["days"],cp)
            if pm_k: ests["prev_month_prop"]=mtd*(pm["final"]/pm_k)
            fr=[_at(p["days"],cp)/p["final"] for p in prof_src if _at(p["days"],cp) and p["final"]]
            if fr: ests["dom_profile"]=mtd/(sum(fr)/len(fr))
            rem=[(p["final"]-_at(p["days"],cp))/(p["dim"]-cp) for p in prof_src if _at(p["days"],cp)]
            if rem: ests["avg_remaining_daily"]=mtd+(sum(rem)/len(rem))*(dim-cp)
            if seasonal: ests["seasonal_naive"]=seasonal          # prev-year same month (needs YoY history)
            if mavg: ests["moving_average"]=mavg                  # mean of prior months' finals
            for mth,e in ests.items():
                acc[cp][mth]["err"].append(e-actual); acc[cp][mth]["abs"].append(abs(e-actual)); acc[cp][mth]["act"].append(actual)
            if ests:
                lo,hi=min(ests.values()),max(ests.values()); cover[cp]["n"]+=1; cover[cp]["in"]+= (lo<=actual<=hi)
    # aggregate
    res={}
    for cp in checkpoints:
        res[cp]={}
        for mth in methods:
            a=acc[cp][mth]
            if a["abs"]:
                res[cp][mth]={"n":len(a["abs"]),"MAE":round(sum(a["abs"])/len(a["abs"]),1),
                    "WAPE_pct":round(100*sum(a["abs"])/sum(a["act"]),2) if sum(a["act"]) else None,
                    "bias":round(sum(a["err"])/len(a["err"]),1)}
        if cover[cp]["n"]: res[cp]["interval_coverage_pct"]=round(100*cover[cp]["in"]/cover[cp]["n"],1)
    return {"status":"ready","level":level,"unit":unit,"complete_months":len(order),"months":order,
            "eligible_predictions":len(order)-1,"checkpoints":list(checkpoints),"metrics":res,
            "note":"Rolling-origin; each month predicted using only strictly-earlier months."}

def freshness(con):
    last = con.execute("SELECT business_date,captured_at FROM snapshots WHERE superseded=0 ORDER BY business_date DESC LIMIT 1").fetchone()
    nsnap = con.execute("SELECT COUNT(*) FROM snapshots WHERE superseded=0").fetchone()[0]
    dates = [r[0] for r in con.execute("SELECT DISTINCT business_date FROM snapshots WHERE superseded=0 ORDER BY business_date").fetchall()]
    missing = _missing_days(dates)
    return {"last_business_date": last[0] if last else None, "last_captured_at": last[1] if last else None,
            "snapshots": nsnap, "distinct_days": len(dates), "missing_days": missing}

def _missing_days(dates):
    if len(dates) < 2: return []
    ds = [datetime.date.fromisoformat(x) for x in dates]; miss=[]
    cur=ds[0]
    while cur < ds[-1]:
        cur += datetime.timedelta(days=1)
        if cur not in ds and cur.day!=1:  # ignore month boundaries
            miss.append(cur.isoformat())
    return miss
