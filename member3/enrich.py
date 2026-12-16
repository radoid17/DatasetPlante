"""Upgrade completed batches without scanning new RHS candidates."""
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone

from script import ROOT, LIST, TARGET, read_output, export, merge, log, banner, stats
from sources import Client, Blocked, AccessDenied, Unavailable, lookup

def enrich(db,folder,allowed,client,offline=False):
    if db.execute("SELECT 1 FROM cache WHERE key='active'").fetchone():
        raise ValueError("Finish the interrupted batch with script.py first.")
    saved=read_output(folder/"plants.jsonl")
    records={}
    checked=set()
    # Row order preserves the priority of the original run.
    for name,source,url,raw,stamp in db.execute("""
        SELECT name,source,url,fields,checked FROM checks
        WHERE name IN (SELECT name FROM finished) ORDER BY rowid
    """):
        if name in saved or name not in allowed:
            continue
        r=records.setdefault(name,{"values":{},"sources":[]})
        checked.add((name,source))
        if url:
            merge(r,source,url,stamp,json.loads(raw))
    export(folder,saved,records,rebuild=True)
    if offline:
        return
    for source in ("NC State","Oregon State","Gardeners World","Plant Care Book"):
        work=[]
        for name,r in records.items():
            if name in saved or len(r["values"])>=TARGET:
                continue
            if (name,source) in checked:
                # The original NC State adapter missed all 50 profiles.
                if source!="NC State" or (name,"NC retry") in checked:
                    continue
                if db.execute("SELECT url FROM checks WHERE name=? AND source=?",(name,source)).fetchone()[0]:
                    continue
            work.append(name)
        if not work:
            continue
        banner(f"{source}   |   {len(work)} missing lookups")
        additions=[]
        for i,name in enumerate(work,1):
            r=records[name]
            try:
                url,fields=lookup(client,source,name,{},r["values"])
            except (AccessDenied,Unavailable) as exc:
                log(f"Skipping {source} | {exc}")
                break
            stamp=datetime.now(timezone.utc).isoformat(timespec="seconds")
            with db:
                db.execute("INSERT OR REPLACE INTO checks VALUES(?,?,?,?,?)",
                           (name,source,url,json.dumps(fields),stamp))
                if source=="NC State":
                    db.execute("INSERT OR IGNORE INTO checks VALUES(?,?,?,?,?)",
                               (name,"NC retry",None,"{}",stamp))
            new=merge(r,source,url,stamp,fields)
            if url:
                additions.append({"values":new})
            if client.verbose or i%10==0 or i==len(work):
                log(f"{i}/{len(work)}   {name}   +{len(new)}   {len(r['values'])}/20   "+(", ".join(new) if url else "no exact match"))
        print("\n  Coverage                  Profiles     20/20    >=15/20    >=10/20")
        stats("New fields only",additions)
        stats("Combined",records.values())
        export(folder,saved,records)
    log("Upgrade complete. Use script.py for new names.")

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export-only",action="store_true",help="Rebuild output from the checkpoint without network requests")
    parser.add_argument("--verbose",action="store_true")
    args=parser.parse_args()
    folder=ROOT/"output"
    path=folder/"progress.sqlite3"
    if not path.exists():
        parser.error("No checkpoint found. Start with script.py.")
    db=sqlite3.connect(path)
    try:
        client=Client(2)
        client.verbose=args.verbose
        enrich(db,folder,set(LIST.read_text(encoding="utf-8-sig").splitlines()),client,args.export_only)
    finally:
        db.close()

if __name__=="__main__":
    try:
        main()
    except (Blocked,OSError,ValueError,sqlite3.Error,KeyboardInterrupt) as exc:
        log(f"Paused | {exc} | Run enrich.py again to resume.")
        sys.exit(1)
