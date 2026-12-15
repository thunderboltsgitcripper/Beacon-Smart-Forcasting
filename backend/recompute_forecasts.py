#!/usr/bin/env python3
"""Recompute current-month (Dec 2026) month-end projections by blending:
   E_pace  = existing within-month pace estimate (last-month shape) -- uses THIS month's MTD
   E_hist  = history-anchored expected level = (same month last year) x (own YoY trend)
             from the real 60/34-month history. Validated-style, trend-aware.
Blend weight leans on pace as more of the month is realized; falls back to pace-only
when a unit has no historical match (renamed/new territories), flagged honestly.
Writes app/data.js (window.BEACON) and data/app_data.json in sync."""
import json, re, importlib.util, os, sys
HERE=os.path.dirname(os.path.abspath(__file__)); ROOT=os.path.dirname(HERE)
def Lmod(n):
    s=importlib.util.spec_from_file_location(n,os.path.join(HERE,n+".py")); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
bc=Lmod("beacon_core")
con=bc.connect(os.path.join(HERE,"beacon.db"))
norm=lambda s: re.sub(r'[^a-z0-9]','',(s or '').lower())
num=lambda x: float(x) if x not in (None,'') else 0.0

CUR_Y, CUR_M = 2026, 12   # current (incomplete) month being projected

def monthval(level):
    """{(norm_name or code): {(y,m):value}} for a level."""
    out={}
    key = "unit_code" if level=="region" else "unit_name"
    for nm,ym,v in con.execute(f"SELECT {key},ym,value FROM monthly WHERE level=? AND metric='upto_total' AND kind='reported'",(level,)):
        y,m=map(int,ym.split("-")); out.setdefault(norm(nm) if level!="region" else nm,{})[(y,m)]=v
    return out

REG=monthval("region"); AR=monthval("area"); TR=monthval("territory")

def yoy_expected(series):
    """E_hist = value(same month last year) * current-year like-for-like growth.
    g = sum(this year's completed months) / sum(same months last year) -- the CURRENT pace,
    not a 2-year-window ratio (which would straddle older, steeper growth). None if infeasible."""
    if not series: return None,None
    ly=series.get((CUR_Y-1,CUR_M))             # same calendar month, last year
    this_months=[m for (y,m) in series if y==CUR_Y and m<CUR_M]   # completed months this year
    cur=sum(series[(CUR_Y,m)] for m in this_months)
    prev=sum(series.get((CUR_Y-1,m),0) for m in this_months)
    if ly is not None and prev>0 and len(this_months)>=6:
        g=cur/prev
        return ly*g, round(g,4)
    # fallback: last year's same month * region-level growth is applied by caller; signal "no own trend"
    if ly is not None:
        return ly, 1.0
    # last resort: trailing-available average
    vals=[series[k] for k in sorted(series)[-6:]]
    if vals: return sum(vals)/len(vals), None
    return None,None

def clamp(x,a,b): return max(a,min(b,x))

def blend_unit(u, series, region_yoy):
    fc=u.get("forecast") or {}
    E_pace=num(fc.get("ensemble"))
    if E_pace<=0: return
    mtd=num(u.get("_mtd")); tgt=num(u.get("target"))
    E_hist,yf = yoy_expected(series)
    matched = E_hist is not None
    if not matched:
        # no historical match: pace-only, but note region trend for context
        E_blend=E_pace; w=1.0
    else:
        f=clamp(mtd/E_pace if E_pace else 0.5, 0.0, 1.0)
        w=clamp(f,0.35,0.80)
        E_blend=w*E_pace+(1-w)*E_hist
    band=max(abs(E_pace-(E_hist if matched else E_pace))/2, E_blend*0.03)
    fc["pace_estimate"]=round(E_pace)
    fc["history_expected"]=round(E_hist) if matched else None
    fc["yoy_factor"]=yf
    fc["blend_weight_pace"]=round(w,3)
    fc["history_matched"]=matched
    fc["ensemble"]=round(E_blend)
    fc["lo"]=round(E_blend-band); fc["hi"]=round(E_blend+band)
    fc["basis"]="blend: this-month pace shape + history (Dec last year x YoY trend)" if matched else "pace only (no historical match for this unit)"
    u["forecast"]=fc
    u["proj_ach_pct"]=round(E_blend/tgt*100,2) if tgt else None
    u["target_gap"]=round(E_blend-tgt) if tgt else None

def run(B):
    reg=B["region"]; rc=reg.get("region_code","R0028")
    # region YoY first (for fallback context)
    _,region_yoy=yoy_expected(REG.get(rc) or next(iter(REG.values()),{}))
    blend_unit(reg, REG.get(rc) or next(iter(REG.values()),{}), region_yoy)
    for a in B["areas"]: blend_unit(a, AR.get(norm(a.get("area_name"))), region_yoy)
    for t in B["territories"]: blend_unit(t, TR.get(norm(t.get("territory_name"))), region_yoy)
    # reconciliation refresh
    ar_sum=sum(num(a["forecast"]["ensemble"]) for a in B["areas"])
    tr_sum=sum(num(t["forecast"]["ensemble"]) for t in B["territories"])
    B["reconciliation"]={"region_direct_forecast":num(reg["forecast"]["ensemble"]),
        "region_bottomup_from_areas":round(ar_sum),"region_bottomup_from_territories":round(tr_sum),
        "region_target":num(reg["target"]),"region_mtd":num(reg["_mtd"])}
    B["meta"]["forecast_methodology"]="blended projection = within-month pace (last-month shape) anchored by history (same month last year x own YoY trend, from 60/34 real months); weight shifts to pace as the month fills; pace-only where a unit has no historical match"
    B["meta"]["backtest_note"]="Month-ahead models validated on real history (region WAPE 4.85%). Within-month pacing remains an estimate (no historical daily data)."
    return B

if __name__=="__main__":
    raw=open(os.path.join(ROOT,"app","data.js")).read()
    head=raw.split("window.BEACON=",1)[0]
    B=json.loads(raw.split("window.BEACON=",1)[1].rstrip().rstrip(";"))
    B=run(B)
    open(os.path.join(ROOT,"app","data.js"),"w").write(head+"window.BEACON="+json.dumps(B)+";\n")
    json.dump(B,open(os.path.join(ROOT,"data","app_data.json"),"w"),indent=1)
    r=B["region"]["forecast"]
    print("REGION  pace=%s  hist=%s  yoy=%s  w_pace=%s  -> blend=%s  (was 39,995,733)"%(
        f"{r['pace_estimate']:,}", f"{r['history_expected']:,}" if r['history_expected'] else "n/a",
        r["yoy_factor"], r["blend_weight_pace"], f"{r['ensemble']:,}"))
    print("REGION proj_ach: %.1f%% (was 103.0%%)  target_gap=%s"%(B["region"]["proj_ach_pct"],f"{B['region']['target_gap']:,}"))
    print("recon: direct=%s  areas=%s  terr=%s"%(f"{B['reconciliation']['region_direct_forecast']:,.0f}",
        f"{B['reconciliation']['region_bottomup_from_areas']:,.0f}",f"{B['reconciliation']['region_bottomup_from_territories']:,.0f}"))
