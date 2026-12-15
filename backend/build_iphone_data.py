#!/usr/bin/env python3
"""Build app/iphone_data.js: per-unit enriched figures (MTD, month-end blend, monthly &
quarterly targets/achievement, surplus, status colour) from REAL data. Honest freshness:
no fake timestamps; fields that need daily data are marked unavailable, not fabricated."""
import json,re,importlib.util,os,datetime
HERE=os.path.dirname(os.path.abspath(__file__)); ROOT=os.path.dirname(HERE)
def L(n):
    s=importlib.util.spec_from_file_location(n,os.path.join(HERE,n+".py"));m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
bc=L("beacon_core");con=bc.connect(os.path.join(HERE,"beacon.db"))
norm=lambda s:re.sub(r'[^a-z0-9]','',(s or '').lower())
num=lambda x:float(x) if x not in (None,'') else 0.0
B=json.loads(open(os.path.join(ROOT,"app","data.js")).read().split("window.BEACON=",1)[1].rstrip().rstrip(";"))
A=json.loads(open(os.path.join(ROOT,"app","analysis.js")).read().split("window.REAL_ANALYSIS=",1)[1].rstrip().rstrip(";"))

def q4store(level):
    d={};key="unit_code" if level=="region" else "unit_name"
    for nm,ym,metric,v in con.execute(f"SELECT {key},ym,metric,value FROM monthly WHERE level=? AND ym IN ('2026-10','2026-11','2026-12')",(level,)):
        k=nm if level=="region" else norm(nm); d.setdefault(k,{}).setdefault(ym,{})[metric]=v
    return d
QR,QA,QT=q4store("region"),q4store("area"),q4store("territory")

def quarterly(store,key,dec_mtd):
    r=store.get(key)
    if not r: return None
    g=lambda ym,m:(r.get(ym) or {}).get(m)
    oa,na=g('2026-10','upto_total'),g('2026-11','upto_total')
    ot,nt,dt=g('2026-10','target'),g('2026-11','target'),g('2026-12','target')
    if None in (oa,na,ot,nt,dt): return None
    qa=oa+na+dec_mtd; qt=ot+nt+dt
    return {"q_actual":round(qa),"q_target":round(qt),"q_ach":round(qa/qt*100,1) if qt else None}

def status(month_end,lo,target,q):
    if q and q["q_ach"] is not None and q["q_ach"]>=100: return "purple"   # quarterly achieved
    if not target: return "neutral"
    if month_end>=target: return "green"                                   # on track monthly
    return "red"                                                            # forecast miss

def enrich(u,store,key):
    fc=u.get("forecast") or {}
    me=num(fc.get("ensemble")); lo=num(fc.get("lo")); mtd=num(u.get("_mtd")); tgt=num(u.get("target"))
    lm_ason=num(u.get("lm_ason_date"))          # last month cumulative through the SAME calendar day (real, from portal as-on-date)
    q=quarterly(store,key,mtd)
    st=status(me,lo,tgt,q)
    # same-date MoM: current MTD vs previous month cumulative on the equivalent calendar date
    same_diff = round(mtd-lm_ason) if lm_ason else None
    same_pct  = round((mtd-lm_ason)/lm_ason*100,1) if lm_ason else None
    # current (actual) achievement, as of latest capture
    cur_ach = round(mtd/tgt*100,1) if tgt else None
    target_met = (tgt>0 and mtd>=tgt)
    remaining = round(max(0.0, tgt-mtd)) if tgt else None
    over_amt  = round(max(0.0, mtd-tgt)) if tgt else None
    return {
      # --- ACTUAL (as of latest capture) ---
      "mtd":round(mtd),                               # current-month actual sales so far
      "current_ach":cur_ach,                          # MTD actual / monthly target
      "lm_ason":round(lm_ason) if lm_ason else None,  # prev month, same calendar date
      "same_date_diff":same_diff,"same_date_pct":same_pct,
      "remaining_to_target":remaining,"target_met":target_met,"over_amount":over_amt,
      # --- FORECAST (clearly separate) ---
      "expected_month_end":round(me),"expected_ach":round(me/tgt*100,1) if tgt else None,
      "lo":round(lo),"hi":round(num(fc.get("hi"))),
      "history_matched":fc.get("history_matched"),"yoy_factor":fc.get("yoy_factor"),
      # --- targets / status ---
      "m_target":round(tgt),"quarterly":q,"status":st,
      # --- today's actual sales (reported directly by the portal "Today Total") ---
      "today":round(num(u.get("today_total"))) if u.get("today_total") is not None else None,
      "today_cash":round(num(u.get("today_cash"))),"today_credit":round(num(u.get("today_credit"))),
      # --- daily actual sales: today's reported figure now; hourly collector appends more days ---
      "daily":( ([{"date":datetime.date.today().isoformat(),"sales":round(num(u.get("today_total"))),"derived":False,"flag":False}]
                 if num(u.get("today_total"))>0 else []) + (u.get("daily") or []) ),
      "daily_available":num(u.get("today_total"))>0 or bool(u.get("daily"))}

def daily_for(level,code):
    """Per-day actual sales from the daily table (filled by the hourly collector).
    kind 'reconstructed' => derived from cumulative; negative => flagged for review."""
    out=[]
    for bdate,val,kind in con.execute(
        "SELECT business_date,value,kind FROM daily WHERE level=? AND unit_code=? AND metric='daily_sales' ORDER BY business_date",(level,code)):
        out.append({"date":bdate,"sales":round(val),"derived":kind!="reported","flag":val<0})
    return out

reg=B["region"]
reg_code=reg.get("region_code","R0028")
region={"name":"Beacon Pharma — B.BARIA","code":reg_code,**enrich(reg,QR,reg_code)}
_dbd=daily_for("region",reg_code)
if _dbd: region["daily"]=_dbd  # prefer the collector's reconstructed series once it exists
region["daily_available"]=bool(region["daily"])
areas=[]
for a in B["areas"]:
    areas.append({"name":a["area_name"],"code":a.get("area_code"),**enrich(a,QA,norm(a["area_name"]))})
territories=[]
for t in B["territories"]:
    territories.append({"name":t["territory_name"],"code":t.get("territory_code"),
        "area":t.get("area_name"),**enrich(t,QT,norm(t["territory_name"]))})

M=B["meta"]
out={"meta":{
       "region_label":"REGION — BEACON PHARMA","month":M.get("month"),
       "as_on_day":M.get("as_on_day"),"days_in_month":M.get("days_in_month"),
       "quarter":"Q4 2026 (Oct–Dec)",
       # HONEST freshness — the published app is a static snapshot unless the backend feeds it
       "last_actual_update":M.get("captured_at",M.get("snapshot_date")),  # actual portal capture time
       "last_forecast_calc":datetime.date.today().isoformat(),# when the blend was recomputed
       "source":M.get("source"),
       "backend_connected":False,
       "connection":("auto-collected hourly · GitHub Actions" if os.environ.get("GITHUB_ACTIONS")=="true"
                     else "manual capture · hourly collector not yet running"),
       "next_refresh":"when the hourly collector runs on an always-on host (see README_AUTONOMOUS.md)",
       "daily_data":"not exposed by portal — today/per-day fields await daily capture"},
     "region":region,"areas":areas,"territories":territories,
     "seasonality":A.get("region_seasonality"),"region_monthly":A.get("region_monthly"),
     "annual":A.get("annual_totals"),"yoy":A.get("yoy_like_for_like_11mo")}
open(os.path.join(ROOT,"app","iphone_data.js"),"w").write("window.BEACON_IOS="+json.dumps(out,separators=(',',':'))+";\n")
json.dump(out,open(os.path.join(ROOT,"app","iphone_data.json"),"w"),indent=1)  # for GET /api/iphone (widget/PWA fetch)
# summary
sc={"green":0,"purple":0,"red":0,"neutral":0}
for x in [region]+areas+territories: sc[x["status"]]+=1
print("iphone_data.js written. status counts:",sc)
print("region:",region["status"],"cur_ach",region["current_ach"],"q_ach",region["quarterly"]["q_ach"],"exp_ach",region["expected_ach"])
print("areas:",[(a["name"],a["status"],a["current_ach"]) for a in areas])
PYEOF2=0
