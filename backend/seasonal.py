#!/usr/bin/env python3
"""
Seasonal analysis over MONTHLY historical sales (runs on the `monthly` table, or derives
month finals from daily `observations`). Pure-python. Nothing is fabricated: every output is
computed from stored observations, and empty history yields an explicit 'insufficient' verdict.

Monthly totals reveal which months are strong/weak and how annual distributions shift — but
NOT within-month daily timing. This module keeps strictly to monthly behaviour and never
invents daily curves from monthly totals.
"""
import datetime, calendar
from statistics import mean, pstdev

MONTHS=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]

def monthly_series(con, level, unit):
    """{(year,month): value}. Prefer the monthly table; else derive each month's final
    (max cumulative) from reported daily observations. Current incomplete month excluded."""
    out={}
    rows=con.execute("SELECT ym,value FROM monthly WHERE level=? AND unit_code=? AND metric='upto_total' AND kind='reported'",(level,unit)).fetchall()
    for ym,v in rows:
        y,m=map(int,ym.split("-")); out[(y,m)]=v
    if not out:
        obs=con.execute("""SELECT o.business_date,o.value FROM observations o JOIN snapshots s ON s.id=o.snapshot_id AND s.superseded=0
            WHERE o.level=? AND o.unit_code=? AND o.metric='upto_total' AND o.kind='reported' ORDER BY o.business_date""",(level,unit)).fetchall()
        bym={}
        for bd,v in obs:
            d=datetime.date.fromisoformat(bd); bym.setdefault((d.year,d.month),{})[d.day]=v
        today=datetime.date.today()
        for (y,m),days in bym.items():
            dim=calendar.monthrange(y,m)[1]
            complete = max(days)>=dim-1 and not (y==today.year and m==today.month)
            if complete: out[(y,m)]=days.get(dim) or days[max(days)]
    return out

def calendar_month_stats(series):
    """Per calendar month (1-12): values by year, mean, coefficient of variation, YoY growths."""
    by={m:[] for m in range(1,13)}
    for (y,m),v in sorted(series.items()): by[m].append((y,v))
    stats={}
    for m,pts in by.items():
        vals=[v for _,v in pts]
        if not vals: continue
        mu=mean(vals); cv=(pstdev(vals)/mu) if mu else None
        yoy=[(b[1]/a[1]-1) for a,b in zip(pts,pts[1:]) if a[1]]
        stats[m]={"n_years":len(vals),"years":[y for y,_ in pts],"values":vals,"mean":round(mu,1),
                  "cv":round(cv,3) if cv is not None else None,
                  "avg_yoy_pct":round(100*mean(yoy),2) if yoy else None}
    return stats

def month_strength(stats):
    """Rank calendar months by average level; strongest/weakest, with consistency (low cv = consistent)."""
    ranked=sorted([(m,s["mean"]) for m,s in stats.items()], key=lambda x:-x[1])
    return {"strongest":[(MONTHS[m-1],v) for m,v in ranked[:3]],
            "weakest":[(MONTHS[m-1],v) for m,v in ranked[-3:]],
            "most_consistent":sorted([(MONTHS[m-1],s["cv"]) for m,s in stats.items() if s["cv"] is not None],key=lambda x:x[1])[:3],
            "most_volatile":sorted([(MONTHS[m-1],s["cv"]) for m,s in stats.items() if s["cv"] is not None],key=lambda x:-x[1])[:3]}

def steep_changes(series, min_base_frac=0.25):
    """MoM & YoY changes. Small-base guard: ignore % changes where the base is < min_base_frac
    of the unit's median monthly sales (a big % on a tiny base is not meaningful)."""
    s=sorted(series.items()); vals=[v for _,v in s]
    med=sorted(vals)[len(vals)//2] if vals else 0
    guard=med*min_base_frac
    mom=[];
    for (ya,va),(yb,vb) in zip(s,s[1:]):
        if va and va>=guard:
            mom.append({"from":f"{ya[0]}-{ya[1]:02d}","to":f"{yb[0]}-{yb[1]:02d}","abs":round(vb-va,1),"pct":round(100*(vb/va-1),2)})
    yoy=[]
    bym={ym:v for ym,v in series.items()}
    for (y,m),v in series.items():
        prev=bym.get((y-1,m))
        if prev and prev>=guard:
            yoy.append({"month":f"{y}-{m:02d}","abs":round(v-prev,1),"pct":round(100*(v/prev-1),2)})
    biggest_up=sorted(mom,key=lambda x:-x["pct"])[:3]; biggest_down=sorted(mom,key=lambda x:x["pct"])[:3]
    return {"n_mom":len(mom),"largest_increases":biggest_up,"largest_declines":biggest_down,
            "yoy_points":len(yoy),"guard_base":round(guard,1)}

def annual_curves(series):
    years={}
    for (y,m),v in series.items(): years.setdefault(y,{})[m]=v
    out={}
    for y,mv in sorted(years.items()):
        if not mv: continue
        strongest=max(mv,key=mv.get); weakest=min(mv,key=mv.get)
        out[y]={"months":{MONTHS[m-1]:round(v,1) for m,v in sorted(mv.items())},
                "strongest":MONTHS[strongest-1],"weakest":MONTHS[weakest-1],"total":round(sum(mv.values()),1),
                "n_months":len(mv)}
    return out

def level_follows_region(con, level, unit, region_code="R0028"):
    """Correlation of a unit's calendar-month shape vs the region's (does it follow regional seasonality?)."""
    def shape(l,u):
        s=monthly_series(con,l,u); st=calendar_month_stats(s)
        return {m:st[m]["mean"] for m in st}
    reg=shape("region",region_code); un=shape(level,unit)
    common=[m for m in range(1,13) if m in reg and m in un]
    if len(common)<4: return None
    rv=[reg[m] for m in common]; uv=[un[m] for m in common]
    rm=mean(rv); um=mean(uv)
    num=sum((a-rm)*(b-um) for a,b in zip(rv,uv))
    den=(sum((a-rm)**2 for a in rv)*sum((b-um)**2 for b in uv))**0.5
    return round(num/den,3) if den else None

def analyze(con, level, unit):
    series=monthly_series(con,level,unit)
    if len(series)<4:
        return {"status":"insufficient","months_available":len(series),
                "note":"Need several months of history for seasonal analysis. None/insufficient ingested yet."}
    stats=calendar_month_stats(series)
    return {"status":"ok","level":level,"unit":unit,"months_available":len(series),
            "years":sorted(set(y for y,_ in series)),
            "calendar_month_stats":{MONTHS[m-1]:stats[m] for m in stats},
            "strength":month_strength(stats),"steep_changes":steep_changes(series),
            "annual_curves":annual_curves(series),
            "follows_region_corr": None if level=="region" else level_follows_region(con,level,unit)}

def final_report(con, region_code="R0028"):
    """Answers the brief's 'final questions' from live data. Honest counts; no fabrication."""
    def count(level): return con.execute("SELECT COUNT(*) FROM monthly WHERE level=? AND metric='upto_total'",(level,)).fetchone()[0] \
        or con.execute("SELECT COUNT(DISTINCT substr(business_date,1,7)||unit_code) FROM observations WHERE level=? AND metric='upto_total'",(level,)).fetchone()[0]
    reg=analyze(con,"region",region_code)
    months=reg.get("months_available",0)
    target_set={f"{y}-{m:02d}" for y in range(2022,2027) for m in range(1,13)}
    have=set()
    s=monthly_series(con,"region",region_code)
    for (y,m) in s: have.add(f"{y}-{m:02d}")
    missing=sorted(target_set-have)
    return {
      "retrieved_60_months": months>=59,   # 60 minus incomplete current
      "region_month_count":months,
      "region_observations":count("region"),"area_observations":count("area"),"territory_observations":count("territory"),
      "missing_or_incomplete_months":missing if months else "all (none extracted yet)",
      "strongest_weakest": reg.get("strength",{}).get("strongest") and {
          "strongest":reg["strength"]["strongest"],"weakest":reg["strength"]["weakest"]} or "unknown — no data",
      "verdict": "No historical months ingested yet — extraction from the portal is pending (site reachable only intermittently)."
                 if months<4 else f"{months} months analysed; see calendar_month_stats + strength.",
    }
