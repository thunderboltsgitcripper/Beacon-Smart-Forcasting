#!/usr/bin/env python3
"""
Month-aware forecasting models + a rolling-origin SELECTOR.

Beacon's months are NOT assumed interchangeable — but that is a HYPOTHESIS to be tested,
not hardcoded. This module implements four competing models and a backtest that picks the
winner from real out-of-sample error, and only adopts a more complex model when it beats the
pooled baseline by a margin.

Models (all pure-python; operate on monthly cumulative daily curves from the DB):
  M1 pooled            : within-month shape averaged over ALL prior months (months interchangeable)
  M2 calmonth_shape    : within-month shape from the SAME calendar month across prior years,
                         shrunk toward pooled when few years exist (overfit safeguard)
  M3 seasonal_level    : same-calendar-month prior-year finals, YoY-growth adjusted (ignores current MTD)
  M4 month_plus_moment : blend of M2 (uses current MTD) and M3, plus recent-month momentum

Within-month sub-periods (days 1-7 / 8-14 / 15-21 / 22+) and weekday effects are summarised by
`month_profile()` and only inform models when the data actually supports them.
"""
import datetime, calendar
from statistics import mean

# ---- history extraction ----
def monthly_curves(con, level, unit):
    """[{ym,year,month,dim,days:{d:cum},final}] for complete months (coverage to >= dim-1), ordered."""
    rows = con.execute("""SELECT o.business_date,o.value FROM observations o
        JOIN snapshots s ON s.id=o.snapshot_id AND s.superseded=0
        WHERE o.level=? AND o.unit_code=? AND o.metric='upto_total' AND o.kind='reported'
        ORDER BY o.business_date""",(level,unit)).fetchall()
    bym={}
    for bd,val in rows:
        d=datetime.date.fromisoformat(bd); bym.setdefault((d.year,d.month),{})[d.day]=val
    out=[]
    for (y,m),days in sorted(bym.items()):
        dim=calendar.monthrange(y,m)[1]
        if max(days) < dim-1: continue
        out.append({"ym":f"{y:04d}-{m:02d}","year":y,"month":m,"dim":dim,"days":days,
                    "final":days.get(dim) or days[max(days)]})
    return out

def at(days,k):
    ks=[d for d in days if d<=k]; return days[max(ks)] if ks else None

def _frac_profile(months, k):
    """avg cumulative fraction reached by day k across the given months."""
    fr=[at(m["days"],k)/m["final"] for m in months if at(m["days"],k) and m["final"]]
    return mean(fr) if fr else None

def month_profile(con, level, unit, month):
    """Summary for one calendar month across years: n_years, sub-period shares, final trend."""
    curves=[c for c in monthly_curves(con,level,unit) if c["month"]==month]
    if not curves: return {"month":month,"n_years":0}
    buckets={"d1_7":[], "d8_14":[], "d15_21":[], "d22_end":[]}
    for c in curves:
        f=c["final"] or 1
        def cum(day):
            v=at(c["days"],day); return v if v is not None else (0 if day<min(c["days"]) else c["final"])
        buckets["d1_7"].append((cum(7))/f)
        buckets["d8_14"].append((cum(14)-cum(7))/f)
        buckets["d15_21"].append((cum(21)-cum(14))/f)
        buckets["d22_end"].append((c["final"]-cum(21))/f)
    return {"month":month,"n_years":len(curves),
            "subperiod_share":{k:round(mean(v),3) for k,v in buckets.items() if v},
            "finals":[(c["year"],c["final"]) for c in curves]}

# ---- YoY growth from same-month finals ----
def _yoy_growth(curves_same_month):
    finals=[c["final"] for c in sorted(curves_same_month,key=lambda c:c["year"])]
    if len(finals)<2: return None
    rates=[(b/a-1) for a,b in zip(finals,finals[1:]) if a]
    return mean(rates) if rates else None

# ---- the four models: each returns an estimate of month M's final at checkpoint k ----
def estimates(prior, target_month, target_year, k, mtd, dim):
    """prior = complete months strictly before target. Returns {model:est}."""
    est={}
    same=[c for c in prior if c["month"]==target_month]
    # shapes
    pooled_frac=_frac_profile(prior,k)
    same_frac=_frac_profile(same,k)
    # M1 pooled
    if pooled_frac and mtd is not None: est["M1_pooled"]=mtd/pooled_frac
    # M2 calmonth_shape with shrinkage toward pooled (w=n/(n+1))
    if mtd is not None and (same_frac or pooled_frac):
        n=len(same);
        if same_frac and pooled_frac:
            w=n/(n+1.0); blend=w*same_frac+(1-w)*pooled_frac
        else:
            blend=same_frac or pooled_frac
        if blend: est["M2_calmonth_shape"]=mtd/blend
    # M3 seasonal_level: same-month prior-year finals, YoY adjusted (ignores mtd)
    if same:
        g=_yoy_growth(same); last=sorted(same,key=lambda c:c["year"])[-1]["final"]
        est["M3_seasonal_level"]=last*(1+g) if g is not None else last
    # M4 month + momentum: blend M2 (if present) with M3 and recent momentum
    parts=[]
    if "M2_calmonth_shape" in est: parts.append(est["M2_calmonth_shape"])
    if "M3_seasonal_level" in est: parts.append(est["M3_seasonal_level"])
    # recent momentum: last month's final scaled by this-month pace vs that month's pace at k
    if prior and mtd is not None:
        lastm=prior[-1]; lk=at(lastm["days"],k)
        if lk: parts.append(mtd*(lastm["final"]/lk))
    if parts: est["M4_month_plus_momentum"]=mean(parts)
    return est

# ---- rolling-origin model SELECTION ----
def select(con, level, unit, checkpoints=(5,7,10,12,15,20,25), ref_k=12, margin=0.02):
    curves=monthly_curves(con,level,unit)
    order=curves
    if len(order)<2:
        return {"status":"insufficient_history","complete_months":len(order),
                "note":"Need >=2 complete months; with <1 year per calendar month, month-specific effects cannot be verified."}
    models=["M1_pooled","M2_calmonth_shape","M3_seasonal_level","M4_month_plus_momentum"]
    acc={cp:{m:{"abs":[],"err":[],"act":[]} for m in models} for cp in checkpoints}
    origins=0
    for i in range(1,len(order)):
        prior=order[:i]; cur=order[i]; dim=cur["dim"]; actual=cur["final"]; origins+=1
        for cp in checkpoints:
            if cp>=dim: continue
            mtd=at(cur["days"],cp)
            if mtd is None: continue
            for mdl,e in estimates(prior,cur["month"],cur["year"],cp,mtd,dim).items():
                acc[cp][mdl]["abs"].append(abs(e-actual)); acc[cp][mdl]["err"].append(e-actual); acc[cp][mdl]["act"].append(actual)
    metrics={}
    for cp in checkpoints:
        metrics[cp]={}
        for m in models:
            a=acc[cp][m]
            if a["abs"]:
                metrics[cp][m]={"n":len(a["abs"]),"WAPE_pct":round(100*sum(a["abs"])/sum(a["act"]),2) if sum(a["act"]) else None,
                                "MAE":round(mean(a["abs"]),1),"bias":round(mean(a["err"]),1)}
    # choose winner at ref checkpoint by WAPE; adopt complexity only if it beats pooled by margin
    ref=metrics.get(ref_k) or next((metrics[c] for c in checkpoints if metrics.get(c)),{})
    def wape(m): return ref.get(m,{}).get("WAPE_pct")
    pooled=wape("M1_pooled")
    best=min([m for m in models if wape(m) is not None], key=lambda m:wape(m), default=None)
    chosen="M1_pooled"
    if best and pooled is not None and wape(best) is not None:
        chosen = best if (pooled-wape(best))>=margin*pooled else "M1_pooled"
    elif best:
        chosen=best
    return {"status":"ready","level":level,"unit":unit,"complete_months":len(order),"origins":origins,
            "ref_checkpoint":ref_k,"metrics":metrics,"chosen_model":chosen,
            "pooled_wape":pooled,"chosen_wape":wape(chosen),
            "note":"Winner adopted only if it beats the pooled all-months baseline by >= %d%%."%(int(margin*100))}
