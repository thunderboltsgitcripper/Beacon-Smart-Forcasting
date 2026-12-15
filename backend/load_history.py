#!/usr/bin/env python3
"""Load the extracted Region Field Structure Achievement monthly data into the monthly table,
with lineage. NSP (net sales) -> metric 'upto_total'; Target -> 'target'. The current partial
month (today's month) is marked kind='reported_incomplete' so seasonal/backtest exclude it.
Missing month cells (empty nsp) are skipped, never zero-filled."""
import csv, os, datetime, importlib.util, sys
HERE=os.path.dirname(os.path.abspath(__file__))
spec=importlib.util.spec_from_file_location("bc",os.path.join(HERE,"beacon_core.py")); bc=importlib.util.module_from_spec(spec); spec.loader.exec_module(bc)

HIST=os.path.join(HERE,"..","history")
CUR_YM=datetime.date.today().strftime("%Y-%m")

def load(con, files):
    n=0; skipped=0; incomplete=0
    for fn in files:
        path=os.path.join(HIST,fn)
        for r in csv.DictReader(open(path,encoding="utf-8")):
            level=r["level"]; code=r["unit_code"] or r["unit_name"]; name=r["unit_name"]; ym=r["ym"]
            nsp=r["nsp"].strip(); tgt=r["target"].strip()
            if nsp=="":                      # genuinely missing month -> do not fabricate
                skipped+=1; continue
            kind="reported_incomplete" if ym==CUR_YM else "reported"
            if kind=="reported_incomplete": incomplete+=1
            con.execute("""INSERT OR REPLACE INTO monthly(ym,level,unit_code,unit_name,metric,value,kind,source_file,source_row,created_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?)""",(ym,level,code,name,"upto_total",float(nsp),kind,"RegionFieldStructureAchievement/"+fn,0,bc.NOW()))
            if tgt not in ("",):
                con.execute("""INSERT OR REPLACE INTO monthly(ym,level,unit_code,unit_name,metric,value,kind,source_file,source_row,created_at)
                               VALUES(?,?,?,?,?,?,?,?,?,?)""",(ym,level,code,name,"target",float(tgt),kind,"RegionFieldStructureAchievement/"+fn,0,bc.NOW()))
            n+=1
    con.commit()
    return {"loaded_nsp_rows":n,"skipped_missing":skipped,"incomplete_current_month_rows":incomplete,"current_month":CUR_YM}

if __name__=="__main__":
    db=sys.argv[1] if len(sys.argv)>1 else os.path.join(HERE,"beacon.db")
    con=bc.connect(db)
    res=load(con,["region_area.csv","territory.csv"])
    import json; print(json.dumps(res,indent=2))
    # quick coverage
    for lvl in ("region","area","territory"):
        rows=con.execute("SELECT COUNT(*),COUNT(DISTINCT unit_code),COUNT(DISTINCT ym) FROM monthly WHERE level=? AND metric='upto_total'",(lvl,)).fetchone()
        print(f"{lvl}: {rows[0]} month-rows, {rows[1]} units, {rows[2]} months")
