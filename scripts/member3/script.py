"""Collect plant care instructions and keep track of their sources."""
import argparse
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import redirect_stdout
from copy import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from datetime import datetime, timezone
from xml.etree.ElementTree import ParseError

from profiles import FIELDS, valid_evidence, fertilizer_timing
from sources import Client, SOURCES, Blocked, AccessDenied, Unavailable, RateLimited, lookup, rhs_index

ROOT = Path(__file__).resolve().parent
LIST = ROOT.parent / "list.txt"
TARGET = 15

def log(msg):
    print(time.strftime("%H:%M:%S")," | ",msg,sep="",flush=True)

def banner(title):
    print("\n"+"="*78+"\n  "+title+"\n"+"="*78,flush=True)

def read_output(path,minimum=TARGET):
    saved={}
    if path.exists():
        with path.open(encoding="utf-8-sig") as f:
            for i,line in enumerate(f,1):
                if not line.strip():
                    continue
                row=json.loads(line)
                name=row["scientific_name"]
                if name in saved or sum(bool(row["fields"].get(k)) for k in FIELDS.values())<minimum:
                    raise ValueError(f"Invalid or duplicate record at {path}:{i}")
                saved[name]=row
    return saved

def write_output(path,saved):
    tmp=path.with_suffix(".tmp")
    with tmp.open("w",encoding="utf-8") as f:
        for record in saved.values():
            f.write(json.dumps(record,ensure_ascii=False)+"\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)

def merge(record, source, url, checked, fields):
    # Some profiles mention when to fertilize in the general feeding instructions.
    feeding = fields.get(FIELDS[59])
    period = FIELDS[61]
    known = record["values"]
    if feeding and period not in known and fertilizer_timing(feeding):
        fields = {period: feeding, **fields}

    fresh = {}
    for key, value in fields.items():
        if not value or key not in FIELDS.values() or key in known:
            continue
        if valid_evidence(key, value):
            fresh[key] = value

    if fresh:
        record["sources"].append({
            "source": source, "url": url, "accessed_utc": checked, "fields": fresh
        })
        known.update(fresh)
    return fresh

def export(folder,saved,records,rebuild=False):
    partial=read_output(folder/"plants_10_14.jsonl",10)
    for name,r in records.items():
        if rebuild:
            partial.pop(name,None)
        count=len(r["values"])
        if count<10 or name in saved:
            continue
        row=dict(scientific_name=name,field_count=count,
                 fields={k:r["values"].get(k) for k in FIELDS.values()},sources=r["sources"])
        if count>=TARGET:
            saved[name]=row
        elif count>=partial.get(name,{}).get("field_count",0):
            partial[name]=row
    for name in saved:
        partial.pop(name,None)
    write_output(folder/"plants.jsonl",saved)
    write_output(folder/"plants_10_14.jsonl",partial)
    log(f"All batches   |   15-20: {len(saved):,}   |   10-14: {len(partial):,}")

def stats(label,rows):
    totals=[len(v["values"]) for v in rows]
    print(f"  {label:<25} {len(totals):>8,}  "+"  ".join(f"{sum(x>=n for x in totals):>8,}" for n in (20,15,10)),flush=True)

def execute(db,folder,names,args,client):
    client.verbose=args.verbose
    out=folder/"plants.jsonl"
    saved=read_output(out)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, payload TEXT);
    CREATE TABLE IF NOT EXISTS checks(name TEXT, source TEXT, url TEXT, fields TEXT, checked TEXT,
        PRIMARY KEY(name,source));
    CREATE TABLE IF NOT EXISTS finished(name TEXT PRIMARY KEY);
    """)
    def cached(k):
        row=db.execute("SELECT payload FROM cache WHERE key=?",(k,)).fetchone()
        return json.loads(row[0]) if row else None
    def save(k,v):
        with db:
            db.execute("INSERT OR REPLACE INTO cache VALUES (?,?)",(k,json.dumps(v)))
    signature=hashlib.sha256("\n".join(names).encode()).hexdigest()
    active=cached("active")
    overnight=getattr(args,"overnight",False)
    if overnight:
        client.denied=set(cached("run_disabled") or []) | set((active or {}).get("denied",[]))
        if client.denied:
            save("run_disabled",sorted(client.denied))
            log("Disabled for this run: "+", ".join(sorted(client.denied)))
    if active and active["list"]!=signature:
        raise ValueError("list.txt changed during an unfinished batch. Restore it to resume.")
    if active:
        log(f"Resuming interrupted batch of {active['target']:,} matches.")
    target=active["target"] if active else args.min_plants
    finished={r[0] for r in db.execute("SELECT name FROM finished")}
    previous=set(saved) if not active else set(saved)-set(active.get("selected",[]))
    remaining=[n for n in names if n not in previous and n not in finished]
    banner("MEMBER 3   /   Cultivation & care   /   15 of 20 fields required")
    log(f"List {len(names):,}   |   Saved {len(saved):,}   |   Untried {len(remaining):,}   |   Batch {target:,}")
    if not remaining:
        log("No new names remain in this list.")
        return
    index=cached("rhs-"+signature)
    if index is None or (args.refresh_index and not active):
        index=rhs_index(client,names,log)
        save("rhs-"+signature,index)
    misses={r[0] for r in db.execute("SELECT name FROM checks WHERE source='RHS' AND url IS NULL")}
    candidates=[n for n in remaining if n in index and n not in misses]
    log(f"RHS links for {len(index):,} list names   |   {len(candidates):,} eligible for this batch")
    if not candidates:
        log("RHS index exhausted. No new RHS profiles available for this list.")
        return
    if not active:
        active={"target":target,"list":signature,"denied":list(getattr(client,"denied",()))}
        save("active",active)
    selected=[]
    records={}
    initial=len(saved)
    # Each source has a FIFO queue and at most one lookup in flight. Only the
    # coordinator touches SQLite, records and exports. A name enters the next
    # queue after the preceding evidence is committed and merged.
    parallel=not getattr(args,"serial",False)
    workers=len(SOURCES) if parallel else 1
    banner(f"Up to {workers} sites at once | {target:,} RHS profiles requested")
    log("Per-plant source order: "+" > ".join(SOURCES))
    queues=[deque() for _ in SOURCES]
    queues[0].extend(candidates)
    running={}
    counts=[Counter() for _ in SOURCES]
    supplied=[[] for _ in SOURCES]
    coverage=[[] for _ in SOURCES]
    start=time.monotonic()
    locked=False
    exported=False
    completed=qualified=0

    def accept(stage,name,url,fields,checked):
        nonlocal completed,qualified
        source=SOURCES[stage]
        tally=counts[stage]
        tally["checked"]+=1
        fresh={}
        if not stage and url:
            selected.append(name)
            records[name]={"values":{},"sources":[]}
            if len(selected)>=target:
                queues[0].clear()
        if url:
            fresh=merge(records[name],source,url,checked,fields)
            tally["hits"]+=1
            tally["added"]+=len(fresh)
            supplied[stage].append({"values":fresh})
        if stage==1:
            legacy=db.execute("SELECT url,fields,checked FROM checks WHERE name=? AND source='Floraisia' AND url IS NOT NULL",(name,)).fetchone()
            if legacy:
                recovered=merge(records[name],"Floraisia",legacy[0],legacy[2],json.loads(legacy[1]))
                tally["recovered"]+=len(recovered)
        if name in records:
            values=records[name]["values"]
            # Keep each stage's totals independent of how fast other sites run.
            coverage[stage].append({"values":tuple(values)})
            if len(values)<TARGET and stage+1<len(SOURCES):
                queues[stage+1].append(name)
            else:
                completed+=1
                qualified+=int(len(values)>=TARGET)
                for later in coverage[stage+1:]:
                    later.append({"values":tuple(values)})
                if completed%args.every==0 or completed==target:
                    size=int(20*completed/target)
                    log(f"[{'#'*size}{'-'*(20-size)}] {completed/target:6.1%} | finished {completed:,}/{target:,} | qualified {qualified:,} | {(time.monotonic()-start)/60:.1f} min")
        if args.verbose or tally["checked"]==1 or tally["checked"]%args.every==0:
            score=len(records[name]["values"]) if name in records else 0
            log(f"{source:<16} | checked {tally['checked']:,} | matched {tally['hits']:,} | cached {tally['cached']:,} | HTTP {client.requests:,} | {name} | {score}/20")
            if args.verbose and fresh:
                log(", ".join(fresh))
        if not stage and tally["checked"]==25 and not selected:
            raise Blocked("First 25 RHS URLs had no exact species matches. Verify the page format and retry with --retry-misses.")

    def receive(stage):
        name,future=running.pop(stage)
        source=SOURCES[stage]
        try:
            url,fields=future.result()
        except Exception as exc:
            if not stage or isinstance(exc,(MemoryError,sqlite3.Error)):
                raise
            if not overnight and not isinstance(exc,(AccessDenied,Unavailable)):
                raise
            active.setdefault("denied",[]).append(source)
            if overnight or isinstance(exc,AccessDenied):
                client.denied=set(getattr(client,"denied",())) | {source}
            if overnight:
                save("run_disabled",sorted(client.denied))
            save("active",active)
            scope="rest of run" if overnight else "batch"
            log(f"Skipping {source} for {scope} | {name} | {type(exc).__name__}: {exc}")
            counts[stage]["skipped"]+=1
            accept(stage,name,None,{},None)
            return
        checked=datetime.now(timezone.utc).isoformat(timespec="seconds")
        with db:
            db.execute("INSERT INTO checks VALUES(?,?,?,?,?)",(name,source,url,json.dumps(fields),checked))
        accept(stage,name,url,fields,checked)

    pool=ThreadPoolExecutor(max_workers=workers)
    try:
        while not locked or running or any(queues):
            for stage,source in enumerate(SOURCES):
                if len(running)>=workers:
                    break
                if stage in running:
                    continue
                while queues[stage]:
                    name=queues[stage].popleft()
                    old=db.execute("SELECT url,fields,checked FROM checks WHERE name=? AND source=?",(name,source)).fetchone()
                    if old:
                        counts[stage]["cached"]+=1
                        accept(stage,name,old[0],json.loads(old[1]),old[2])
                    elif source in active.get("denied",[]) or source in getattr(client,"denied",()):
                        counts[stage]["skipped"]+=1
                        accept(stage,name,None,{},None)
                    else:
                        if name in saved:
                            raise ValueError(f"Missing checkpoint for saved plant {name}. No request sent.")
                        known=dict(records[name]["values"]) if stage else {}
                        running[stage]=(name,pool.submit(lookup,client,source,name,index,known))
                        break
                if stage==0 and not locked and not queues[0] and 0 not in running:
                    if not selected:
                        raise Blocked("No verified RHS species. Check the page layout before retrying with --retry-misses.")
                    active["selected"]=selected
                    save("active",active)
                    locked=True
                    if not counts[0]["added"]:
                        raise Blocked("RHS profiles returned no usable fields. Check the HTML before continuing.")
                    if len(selected)<target:
                        log(f"RHS exhausted after {len(selected):,} profiles. Continuing with the smaller batch.")
            if locked and not exported and not queues[1] and 1 not in running:
                export(folder,saved,records)
                exported=True
            if running:
                wait([f for _,f in running.values()],timeout=0.25,return_when=FIRST_COMPLETED)
                for stage in list(running):
                    if running[stage][1].done():
                        receive(stage)
    finally:
        if hasattr(client,"cancel"):
            client.cancel.set()
        pool.shutdown(wait=True,cancel_futures=True)
        if hasattr(client,"cancel"):
            client.cancel.clear()

    for stage,source in enumerate(SOURCES):
        tally=counts[stage]
        if not tally["checked"]:
            continue
        banner(f"{stage+1}/{len(SOURCES)}   {source}   |   {tally['checked']:,} candidates")
        print("\n  Coverage                  Profiles     20/20    >=15/20    >=10/20")
        stats("New fields only",supplied[stage])
        stats("Combined batch",coverage[stage])
        log(f"New field values {tally['added']:,} | no match {tally['checked']-tally['hits']-tally['skipped']:,} | cached {tally['cached']:,} | skipped {tally['skipped']:,}")
        if tally["recovered"]:
            log(f"Recovered {tally['recovered']} field values from previous Floraisia lookups (cache only).")
    log(f"Batch lookups took {(time.monotonic()-start)/60:.1f} min")
    export(folder,saved,records)
    with db:
        db.executemany("INSERT OR IGNORE INTO finished VALUES (?)",[(n,) for n in selected])
        db.execute("DELETE FROM cache WHERE key='active'")
    banner("BATCH COMPLETE")
    log(f"Newly saved this invocation {len(saved)-initial:,}   |   total {len(saved):,}   |   output {out}")
    log(f"Below 10/20: {sum(len(r['values'])<10 for r in records.values()):,} in checkpoint only.")
    return len(selected)

def run_batches(db,folder,names,args,client):
    """Track a single goal across interruptions using the committed finished count."""
    db.executescript("""
        CREATE TABLE IF NOT EXISTS finished(name TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, payload TEXT);
        CREATE TABLE IF NOT EXISTS run_goal(id INTEGER PRIMARY KEY, signature TEXT, baseline INTEGER, target INTEGER);
    """)
    signature=hashlib.sha256("\n".join(names).encode()).hexdigest()
    def completed():
        return db.execute("SELECT count(*) FROM finished").fetchone()[0]
    prior=db.execute("SELECT signature,baseline,target FROM run_goal WHERE id=1").fetchone()
    if prior and prior[0]!=signature:
        raise ValueError("Restore the original list.txt to resume this run.")
    if prior:
        _,base,goal=prior
        if getattr(args,"explicit_target",False) and args.min_plants>goal:
            goal=args.min_plants
            with db:
                db.execute("UPDATE run_goal SET target=? WHERE id=1",(goal,))
            log(f"Extended the interrupted run to {goal:,} including its current batch.")
        log(f"Resuming {goal:,}-plant run. Previous batches count toward this target.")
    else:
        base,goal=completed(),args.min_plants
        with db:
            db.execute("DELETE FROM cache WHERE key='run_disabled'")
            db.execute("INSERT INTO run_goal VALUES(1,?,?,?)",(signature,base,goal))
    opts=copy(args)
    start=time.monotonic()
    done=completed()-base
    initial=done
    while done<goal:
        opts.min_plants=min(args.batch_size,goal-done)
        banner(f"RUN   {done:,} / {goal:,} completed   |   {done/goal:.1%}   |   next {opts.min_plants:,}")
        wait=60
        while True:
            try:
                count=execute(db,folder,names,opts,client)
                break
            except (Unavailable,RateLimited) as exc:
                if not getattr(opts,"overnight",False):
                    raise
                pause=max(wait,getattr(exc,"seconds",0))
                log(f"RHS temporarily unavailable | {exc} | resuming from checkpoint in {pause:.0f}s")
                time.sleep(pause)
                wait=min(wait*2,900)
        opts.refresh_index=False
        if not count:
            break
        done=completed()-base
        elapsed=time.monotonic()-start
        rate=(done-initial)*3600/max(elapsed,0.001)
        log(f"Completed {done:,}/{goal:,}   |   {rate:.1f} plants/hour   |   estimated hours left {max(0,goal-done)/rate:.1f}")

    with db:
        db.execute("DELETE FROM run_goal WHERE id=1")
        db.execute("DELETE FROM cache WHERE key='run_disabled'")
    if getattr(client,"denied",None):
        log("Sources skipped during this run: "+", ".join(sorted(client.denied)))
        client.denied.clear()
    banner(f"RUN COMPLETE   |   {done:,} / {goal:,} new RHS profiles processed")

class RunLog:
    def __init__(self,terminal,file):
        self.terminal=terminal
        self.file=file

    def write(self,text):
        self.file.write(text)
        return self.terminal.write(text)

    def flush(self):
        self.file.flush()
        self.terminal.flush()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min_plants","--min-plants",type=int,default=None,help="total new RHS matches (default 10000). A larger explicit target extends a paused run")
    parser.add_argument("--batch_size","--batch-size",type=int,default=100,help="process all stages per group (default 100)")
    parser.add_argument("--every",type=int,default=10,help="progress interval")
    parser.add_argument("--verbose",action="store_true",help="show every lookup")
    parser.add_argument("--serial",action="store_true",help="process one website at a time instead of overlapping independent sites")
    parser.add_argument("--overnight",action="store_true",help="skip failing secondary sources for this run and retry temporary RHS outages automatically")
    parser.add_argument("--delay",type=float,default=2.0,help="minimum seconds between requests per host")
    parser.add_argument("--refresh-index",action="store_true",help="refresh RHS index before a new batch")
    parser.add_argument("--retry-misses",action="store_true",help="clear cached nonmatches, retaining completed batches")
    args=parser.parse_args()
    args.explicit_target=args.min_plants is not None
    if not args.explicit_target:
        args.min_plants=10000
    if args.min_plants<1 or args.batch_size<1 or args.every<1 or not 1<=args.delay<=3600:
        parser.error("Use positive counts and a delay between 1 and 3600 seconds.")
    names=list(dict.fromkeys(n.strip() for n in LIST.read_text(encoding="utf-8-sig").splitlines() if n.strip()))
    folder=ROOT/"output"
    folder.mkdir(exist_ok=True)
    db=sqlite3.connect(folder/"progress.sqlite3")
    try:
        if args.retry_misses and db.execute("SELECT 1 FROM sqlite_master WHERE name='checks'").fetchone():
            with db:
                db.execute("""DELETE FROM checks WHERE url IS NULL AND name NOT IN (SELECT name FROM finished)
                           AND NOT EXISTS (SELECT 1 FROM cache WHERE key='active' AND
                           json_array_length(payload,'$.selected')>0)""")
        with (folder/"run.log").open("a",encoding="utf-8",buffering=1) as file:
            with redirect_stdout(RunLog(sys.stdout,file)):
                log(f"Starting {datetime.now().astimezone().isoformat(timespec='seconds')}")
                try:
                    run_batches(db,folder,names,args,Client(args.delay))
                except (Blocked,OSError,ParseError,ValueError,sqlite3.Error,KeyboardInterrupt) as exc:
                    file.write(f"Paused | {type(exc).__name__} {exc}\n")
                    raise
    finally:
        db.close()

if __name__=="__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Paused. Repeat the command to resume.")
        sys.exit(130)
    except (Blocked,OSError,ParseError,ValueError,sqlite3.Error) as exc:
        log(f"STOPPED | {exc} | Existing results retained. Repeat to resume.")
        sys.exit(1)
