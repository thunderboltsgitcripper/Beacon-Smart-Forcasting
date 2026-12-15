#!/usr/bin/env python3
"""Apply a LiVE-dashboard capture (data/dashboard_capture.json) to data.js:
updates MTD (Upto Total), TODAY'S sales (Today Total), target, current achievement,
last-month same-date (LM Ason Date) and last-month final per unit, and recomputes the
within-month pace estimate = MTD x (LM Final / LM Ason) [last-month shape].
Matched by unit CODE (region/area/territory). Forecasts get recomputed afterwards."""
import json,os,datetime
HERE=os.path.dirname(os.path.abspath(__file__)); ROOT=os.path.dirname(HERE)
cap=json.load(open(os.path.join(ROOT,"data","dashboard_capture.json")))
raw=open(os.path.join(ROOT,"app","data.js")).read()
head=raw.split("window.BEACON=",1)[0]
B=json.loads(raw.split("window.BEACON=",1)[1].rstrip().rstrip(";"))
n=lambda s: float(str(s).replace(",","").strip() or 0)

def pace(mtd,lm_ason,lm_final):
    return round(mtd*(lm_final/lm_ason)) if lm_ason>0 else None

def apply_unit(u,today,mtd,tgt,ach,lm_ason,lm_final,cm,lm,today_cash=0,today_credit=0):
    u["_mtd"]=mtd; u["upto_total"]=mtd
    u["today_total"]=today; u["today_cash"]=today_cash; u["today_credit"]=today_credit
    u["target"]=tgt; u["ach_now_pct"]=ach
    u["lm_ason_date"]=lm_ason; u["lm_final_sales"]=lm_final
    u["cm_customers"]=cm; u["lm_customers"]=lm
    fc=u.get("forecast") or {}
    p=pace(mtd,lm_ason,lm_final)
    if p: fc["ensemble"]=p; fc["pace_estimate"]=p    # recompute_forecasts blends this with history
    u["forecast"]=fc

# region (cols: Today=5,Target=10,Ach=11,LMAson=12,CMCust=15,LMCust=16,LMFinal=17,Upto=20)
r=cap["region"]
apply_unit(B["region"], n(r[5]), n(r[20]), n(r[10]), n(r[11]), n(r[12]), n(r[17]), n(r[15]), n(r[16]), n(r[3]), n(r[4]))

# areas by code (Today=4,Upto=9,Target=10,Ach=11,LMAson=12,CMCust=15,LMCust=16,LMFinal=17)
abycode={a.get("area_code"):a for a in B["areas"]}
amiss=0
for row in cap["areas"]:
    a=abycode.get(row[0])
    if not a: amiss+=1; continue
    apply_unit(a, n(row[4]), n(row[9]), n(row[10]), n(row[11]), n(row[12]), n(row[17]), n(row[15]), n(row[16]), n(row[2]), n(row[3]))

# territories by code (Today=5,Upto=10,Target=11,Ach=12,LMAson=13,CMCust=16,LMCust=17,LMFinal=18)
tbycode={t.get("territory_code"):t for t in B["territories"]}
tmiss=0
for row in cap["territories"]:
    t=tbycode.get(row[1])
    if not t: tmiss+=1; continue
    apply_unit(t, n(row[5]), n(row[10]), n(row[11]), n(row[12]), n(row[13]), n(row[18]), n(row[16]), n(row[17]), n(row[3]), n(row[4]))

# meta: fresh capture
M=B["meta"]
M["as_on_day"]=cap["as_on_day"]
M["snapshot_date"]=cap["captured_at"][:10]
M["captured_at"]=cap["captured_at"]
M["source"]=cap["source"]

open(os.path.join(ROOT,"app","data.js"),"w").write(head+"window.BEACON="+json.dumps(B)+";\n")
print(f"applied. area miss={amiss} terr miss={tmiss}")
print("region: MTD",round(B['region']['_mtd']),"today",round(B['region']['today_total']),
      "ach_now",B['region']['ach_now_pct'],"pace",B['region']['forecast']['pace_estimate'],
      "lm_ason",round(B['region']['lm_ason_date']))
print("same-date diff (should match portal growth -2486501):",round(B['region']['_mtd']-B['region']['lm_ason_date']))
