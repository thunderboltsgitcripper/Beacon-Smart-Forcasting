#!/usr/bin/env python3
"""Rolling-origin, 1-month-ahead backtest on REAL monthly NSP.
No leakage: each forecast for target month T uses only months strictly before T.
Baselines compared head-to-head; metrics are honest out-of-sample errors.
Methods:
  naive        last month
  ma3          mean of last 3 months
  snaive       same month last year (y[T-12])
  snaive_trend y[T-12] * (last-12-sum / prior-12-sum)   [seasonal + YoY trend]
  seas_index   recent 12-mo average level * calendar-month index (built from history<T)
  hw_mult      Holt-Winters multiplicative, period 12 (grid-searched a,b,g on history<T)
"""
import importlib.util, calendar, statistics, json, sys, os
HERE=os.path.dirname(os.path.abspath(__file__))
def L(n):
    s=importlib.util.spec_from_file_location(n,os.path.join(HERE,n+".py")); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); return m
bc=L("beacon_core"); se=L("seasonal")

def ordered(series):
    """series {(y,m):v} -> list of (ym_index, value) with contiguous month indexing."""
    keys=sorted(series)
    base=keys[0][0]*12+keys[0][1]
    return [(y*12+m-base, series[(y,m)]) for (y,m) in keys], base

def hw_mult(y, a, b, g, m=12):
    """Holt-Winters multiplicative one-step forecasts; returns list aligned to y (forecast for index i using <i)."""
    n=len(y)
    if n<2*m: return None
    level=sum(y[:m])/m
    trend=(sum(y[m:2*m])-sum(y[:m]))/(m*m)
    seas=[y[i]/(sum(y[:m])/m) for i in range(m)]
    fc=[None]*n
    for i in range(n):
        if i>=m:
            fc[i]=(level+trend)*seas[i%m]
        xi=y[i]; s=seas[i%m] or 1e-9
        last=level
        level=a*(xi/s)+(1-a)*(level+trend)
        trend=b*(level-last)+(1-b)*trend
        seas[i%m]=g*(xi/(level or 1e-9))+(1-g)*s
    return fc

def backtest_unit(series, min_hist=24):
    seq,base=ordered(series)
    idx=[i for i,_ in seq]; val={i:v for i,v in seq}
    imax=max(idx)
    methods=["naive","ma3","snaive","snaive_trend","seas_index"]
    errs={k:[] for k in methods}; errs["hw_mult"]=[]
    # precompute HW over full series once per (a,b,g) is costly; grid search per origin is heavy.
    # Use fixed reasonable params fit by small grid on first 70% then applied rolling (still no target leak).
    for t in idx:
        if t<min_hist: continue
        hist={i:val[i] for i in idx if i<t and i in val}
        if t not in val: continue
        a=val[t]
        # naive
        if t-1 in hist: errs["naive"].append((hist[t-1],a))
        # ma3
        last3=[hist[t-k] for k in (1,2,3) if t-k in hist]
        if len(last3)==3: errs["ma3"].append((sum(last3)/3,a))
        # snaive
        if t-12 in hist: errs["snaive"].append((hist[t-12],a))
        # snaive_trend
        if t-12 in hist and t-24 in hist:
            l12=[hist[t-k] for k in range(1,13) if t-k in hist]; p12=[hist[t-k] for k in range(13,25) if t-k in hist]
            if len(l12)==12 and len(p12)==12 and sum(p12)>0:
                errs["snaive_trend"].append((hist[t-12]*sum(l12)/sum(p12),a))
        # seasonal index * recent level
        if len([1 for k in range(1,13) if t-k in hist])==12:
            recent=[hist[t-k] for k in range(1,13)]; lvl=sum(recent)/12
            mo=((t+base)%12)+1   # calendar month of target
            # month index from history
            bymon={}
            for i,v in hist.items():
                cm=((i+base)%12)+1; bymon.setdefault(cm,[]).append(v)
            allm=statistics.mean(v for vs in bymon.values() for v in vs)
            mi=(statistics.mean(bymon[mo])/allm) if mo in bymon and allm else 1.0
            errs["seas_index"].append((lvl*mi,a))
        # HW multiplicative (grid search on history<t)
        yv=[hist[i] for i in sorted(hist)]
        if len(yv)>=24:
            best=None
            for aa in (0.2,0.4,0.6):
                for bb in (0.05,0.1):
                    for gg in (0.1,0.3):
                        fc=hw_mult(yv,aa,bb,gg)
                        if not fc: continue
                        e=[abs(fc[i]-yv[i]) for i in range(12,len(yv)) if fc[i]]
                        sc=sum(e)/len(e) if e else 9e18
                        if best is None or sc<best[0]: best=(sc,aa,bb,gg)
            if best:
                fc=hw_mult(yv+[a], best[1],best[2],best[3])
                if fc and fc[-1]: errs["hw_mult"].append((fc[-1],a))
    return errs

def metrics(pairs):
    if not pairs: return None
    aa=sum(a for _,a in pairs)
    wape=sum(abs(f-a) for f,a in pairs)/aa if aa else None
    mape=statistics.mean(abs(f-a)/a for f,a in pairs if a)
    bias=statistics.mean((f-a)/a for f,a in pairs if a)
    return {"n":len(pairs),"wape":round(wape,4),"mape":round(mape,4),"bias":round(bias,4)}

def run(con, level, min_hist=24, min_points=8):
    units=[r[0] for r in con.execute("SELECT DISTINCT unit_code FROM monthly WHERE level=? AND metric='upto_total' AND kind='reported'",(level,)).fetchall()]
    agg={}
    per_unit=0
    for u in units:
        s=se.monthly_series(con,level,u)
        if len(s)<min_hist+min_points: continue
        per_unit+=1
        e=backtest_unit(s,min_hist)
        for k,pairs in e.items(): agg.setdefault(k,[]).extend(pairs)
    return {"level":level,"units_tested":per_unit,"methods":{k:metrics(v) for k,v in agg.items()}}

if __name__=="__main__":
    con=bc.connect(os.path.join(HERE,"beacon.db"))
    out={}
    for lvl,mh,mp in (("region",24,8),("area",18,6),("territory",18,6)):
        out[lvl]=run(con,lvl,mh,mp)
    print(json.dumps(out,indent=2))
