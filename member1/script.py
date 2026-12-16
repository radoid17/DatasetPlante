"""Collect plant names, taxonomy and health information."""
import argparse
from collections import Counter, deque
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import hashlib
import json
import os
import sqlite3
import threading
from queue import SimpleQueue, Empty
import time

import catalog
from catalog import ROOT, INDEX, FIELDS, MINIMUM, HIGH, read_names
import eppo
from photos import prefetch
from management import monitoring
from sources import HTTP, SourceError, gbif_query, wikipedia

OUT = ROOT / "output"
ORDER = ("EPPO", "GBIF observations", "Wikipedia", "GBIF names", "GBIF photos")
EXPORTS = ("allplants.jsonl", "plants_10_14.jsonl", "plants.jsonl")


def merge(name, sources):
    """Keep the first value for each field and combine alternative names."""
    values = dict.fromkeys(FIELDS.values())
    kept = []
    for src in sources:
        if not src:
            continue
        additions = {}
        for key, value in src["fields"].items():
            if key not in values or not value:
                continue
            if key == "scientific_name" and value != name:
                raise ValueError(f"Incorrect identity for {name}")
            previous = values[key]
            if previous is None:
                values[key] = value
                additions[key] = value
            elif isinstance(previous, list) and isinstance(value, list):
                if key == "images" or key.endswith(("_diseases", "_pests")):
                    continue
                new_items = [item for item in value if item not in previous]
                if new_items:
                    values[key] = previous + new_items
                    additions[key] = new_items
        if additions:
            kept.append({**src, "fields": additions})

    return {
        "scientific_name": name,
        "field_count": sum(bool(value) for value in values.values()),
        "fields": values,
        "sources": kept,
    }


def supplement(row):
    notes = monitoring(row)
    if notes:
        return merge(row["scientific_name"],row["sources"]+notes)
    return row


def local(index,name):
    hit = index.execute("SELECT gbif,evidence FROM plants WHERE name=?",(name,)).fetchone()
    if not hit:
        raise ValueError("Index and list.txt differ. Rebuild with py catalog.py.")
    return hit[0],json.loads(hit[1])


def init(db,names):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, payload TEXT);
        CREATE TABLE IF NOT EXISTS checks(name TEXT, source TEXT, evidence TEXT, PRIMARY KEY(name,source));
        CREATE TABLE IF NOT EXISTS finished(name TEXT PRIMARY KEY, score INTEGER, payload TEXT);
    """)
    sig = hashlib.sha256("\n".join(names).encode()).hexdigest()
    with db:
        db.execute("INSERT OR IGNORE INTO meta VALUES('list',?)",(sig,))
        if db.execute("SELECT payload FROM meta WHERE key='list'").fetchone()[0]!=sig:
            raise ValueError("Restore the list used for this checkpoint.")
        if not db.execute("SELECT 1 FROM meta WHERE key='photos_v2'").fetchone():
            db.execute("DELETE FROM checks WHERE source='GBIF photos' AND evidence='null'")
            db.execute("INSERT INTO meta VALUES('photos_v2','1')")
        db.execute("UPDATE meta SET key='repair' WHERE key='run' AND json_extract(payload,'$.repair')=1")


def store(db,run):
    db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)",("repair" if run["repair"] else "run",json.dumps(run)))


def export(db,folder,log,after=None):
    """Rebuild on startup and repair. Append newly committed rows in normal batches."""
    paths = [folder/name for name in EXPORTS]
    append = after is not None and all(path.exists() for path in paths)
    outputs = paths if append else [path.with_suffix(".tmp") for path in paths]
    query = "SELECT name,score,payload FROM finished WHERE rowid>? AND score>=? ORDER BY rowid"
    chunks = [[],[],[]]
    with ExitStack() as stack:
        files = [stack.enter_context(path.open("a" if append else "w",encoding="utf-8",newline="\n")) for path in outputs]
        for name,score,payload in db.execute(query,(after if append else 0,MINIMUM)):
            row = json.loads(payload)
            actual = sum(bool(v) for v in row["fields"].values())
            if (actual!=score or row["field_count"]!=actual or set(row["fields"])!=set(FIELDS.values())
                    or row["scientific_name"]!=name or row["fields"]["scientific_name"]!=name):
                raise ValueError("Invalid checkpoint record. Preserving previous export.")
            line = payload+"\n"
            for idx in (0,2 if actual>=HIGH else 1):
                if append:
                    chunks[idx].append(line)
                else:
                    files[idx].write(line)
        for out,chunk in zip(files,chunks):
            out.writelines(chunk)
            out.flush()
            os.fsync(out.fileno())
    if not append:
        for tmp,path in zip(outputs,paths):
            tmp.replace(path)
    total,high = db.execute("SELECT count(*),coalesce(sum(score>=?),0) FROM finished WHERE score>=?",(HIGH,MINIMUM)).fetchone()
    log(f"Exported | 10+ {total:,} | 10-14 {total-high:,} | 15+ {high:,}")


def batch(db,index,names,run,options,http,health,log):
    lookup = {}
    evidence = {}
    prior = {}
    for name in names:
        key,base = local(index,name)
        lookup[name] = key,base
        evidence[name] = {src:json.loads(data) for src,data in
                          db.execute("SELECT source,evidence FROM checks WHERE name=?",(name,))}
        if name in health:
            evidence[name]["EPPO"] = health[name]
        if run["repair"]:
            prior[name] = json.loads(db.execute("SELECT payload FROM finished WHERE name=?",(name,)).fetchone()[0])

    def record(name):
        incoming = [evidence[name].get(k) for k in ORDER]
        sources = prior.get(name,{}).get("sources",[]) + lookup[name][1] + incoming
        return merge(name,sources)

    def save_photos(hits):
        with db:
            for name,hit in hits.items():
                db.execute("INSERT INTO checks VALUES(?,?,?)",(name,"GBIF photos",json.dumps(hit,ensure_ascii=False)))
                evidence[name]["GBIF photos"] = hit

    pending = [(n,lookup[n][0]) for n in names if lookup[n][0] and
               "GBIF photos" not in evidence[n] and not record(n)["fields"]["images"]]
    reuse_countries = not run["repair"]
    groups = SimpleQueue()

    def flush_groups():
        while True:
            try:
                hits = groups.get_nowait()
            except Empty:
                return
            save_photos(hits)

    # At most one active request to each site. The coordinator handles every
    # SQLite operation. Per-host queues retain list order across restarts.
    work = {"GBIF":deque((n,src) for n in names for src in ("GBIF observations","GBIF names","GBIF photos")),
            "Wikipedia":deque((n,"Wikipedia") for n in names)}
    running = {}
    counters = Counter()
    usable = set()
    if any(evidence[name].get("EPPO") for name in names):
        usable.add("EPPO")
    log(f"EPPO matched {sum(n in health for n in names):,}/{len(names):,} | local evidence loaded")
    pool = ThreadPoolExecutor(max_workers=2)
    try:
        if len(pending)>=5 and "GBIF" not in run["disabled"]:
            future = pool.submit(prefetch,http["GBIF"],pending,groups.put,log,reuse_countries)
            running["GBIF"] = ("batch","GBIF groups",future)
        while any(work.values()) or running:
            flush_groups()
            for host,q in work.items():
                if host in running:
                    continue
                if host in run["disabled"]:
                    q.clear()
                while q:
                    name,src = q.popleft()
                    if src in evidence[name]:
                        counters["cached"] += 1
                        usable.add(host)
                        continue
                    fields = record(name)["fields"]
                    if src=="GBIF observations" and reuse_countries and fields["observed_countries"]:
                        counters["sampled"] += 1
                        continue
                    if src=="GBIF names" and fields["common_name_ro"] and fields["common_name_en"]:
                        continue
                    if src=="GBIF photos" and fields["images"]:
                        continue
                    if src.startswith("GBIF") and not lookup[name][0]:
                        continue
                    if src=="Wikipedia":
                        future = pool.submit(wikipedia,http[host],name)
                    else:
                        future = pool.submit(gbif_query,http[host],src,name,lookup[name][0])
                    running[host] = (name,src,future)
                    break
            if not running:
                break
            wait([item[2] for item in running.values()],timeout=.25,return_when=FIRST_COMPLETED)
            for host,(name,src,future) in list(running.items()):
                if not future.done():
                    continue
                del running[host]
                if src=="GBIF groups":
                    flush_groups()
                try:
                    result = future.result()
                except (MemoryError,sqlite3.Error,PermissionError):
                    raise
                except Exception as exc:
                    counters[host+" errors"] += 1
                    log(f"{src} | {name} | {type(exc).__name__} | {exc}")
                    if isinstance(exc,SourceError) or counters[host+" errors"]>=3:
                        if not options.overnight:
                            raise
                        run["disabled"].append(host)
                        with db:
                            store(db,run)
                        log(f"Skipping {host} for the rest of the run. Use --repair later.")
                    continue
                usable.add(host)
                if src=="GBIF groups":
                    continue
                evidence[name][src] = result
                with db:
                    db.execute("INSERT INTO checks VALUES(?,?,?)",(name,src,json.dumps(result,ensure_ascii=False)))
                counters[src] += 1
                counters[src+" hits"] += int(bool(result))
                if options.verbose or counters[src]==1 or counters[src]%options.every==0:
                    row = record(name)
                    log(f"{src:<18} {counters[src]:,} checked | {counters[src+' hits']:,} matched | {name} | {row['field_count']}/20 | HTTP {http[host].count:,}")
    finally:
        if running:
            for client in http.values():
                client.stop.set()
        pool.shutdown(wait=True,cancel_futures=True)
        flush_groups()

    rows = [supplement(record(name)) for name in names]
    if reuse_countries:
        log(f"GBIF | {counters['sampled']:,} individual country requests saved using verified samples")
    if not usable or {"GBIF","Wikipedia"}.issubset(run["disabled"]):
        raise SourceError("No usable online progress. Resume with --retry-sources after checking connectivity.")
    if not health and not any(r["field_count"]>=MINIMUM for r in rows) and "Wikipedia" in run["disabled"]:
        raise SourceError("No plant-health source available. Resume with --retry-sources.")
    with db:
        db.executemany("""INSERT INTO finished VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET
                          score=excluded.score,payload=excluded.payload WHERE excluded.score>=finished.score""",
                       [(r["scientific_name"],r["field_count"],json.dumps(r,ensure_ascii=False)) for r in rows])
        run["position"] += len(names)
        store(db,run)
    log(f"Batch complete | {len(rows):,} checked | 10+ {sum(r['field_count']>=MINIMUM for r in rows):,} | 15+ {sum(r['field_count']>=HIGH for r in rows):,} | {counters['cached']:,} cached lookups")
    return rows


def collect(db,index,names,options,folder,log):
    init(db,names)
    if options.export_only:
        export(db,folder,log)
        return
    mode = "repair" if options.repair else "run"
    row = db.execute("SELECT payload FROM meta WHERE key=?",(mode,)).fetchone()
    done = db.execute("SELECT count(*) FROM finished").fetchone()[0]
    target = getattr(options,"target",None)
    if target is not None and (target>len(names) or options.repair or target<1):
        raise ValueError(f"Use --target 1 to {len(names)} for normal collection only.")
    if done:
        export(db,folder,log)
    if row:
        run = json.loads(row[0])
        if target is not None:
            if target<run["end"]:
                raise ValueError("An active run can only be extended.")
            run["end"] = target
        if options.retry_sources:
            run["disabled"] = []
        log(f"Resuming {run['position']-run['start']:,}/{run['end']-run['start']:,}")
    else:
        start = 0 if options.repair else done
        end = done if options.repair else (max(done,target) if target else min(start+options.min_plants,len(names)))
        run = dict(position=start,start=start,end=end,repair=options.repair,size=options.batch_size,disabled=[])
    run.pop("fast",None)  # Discard the obsolete setting in older checkpoints.
    if not options.repair:
        log(f"Total target {run['end']:,} | completed {done:,}")
    with db:
        store(db,run)
    stop = threading.Event()
    http = {host:HTTP(options.delay,stop,options.contact) for host in ("EPPO","GBIF","Wikipedia")}
    for client in http.values():
        client.log = log
    health = {}
    started = time.monotonic()
    initial = run["position"]
    try:
        if initial<run["end"] and "EPPO" not in run["disabled"]:
            try:
                health = eppo.load(http["EPPO"],names,log)
                log(f"EPPO | {len(health):,} species in local index")
            except (SourceError,ValueError,KeyError,TypeError) as exc:
                if not options.overnight:
                    raise
                log(f"EPPO unavailable | {exc} | continuing with other sources")
                run["disabled"].append("EPPO")
                with db:
                    store(db,run)
        while run["position"]<run["end"]:
            pos = run["position"]
            subset = names[pos:min(pos+run["size"],run["end"])]
            log(f"RUN {pos-run['start']:,}/{run['end']-run['start']:,} | {len(subset)} names | {subset[0]} ... {subset[-1]}")
            last = db.execute("SELECT max(rowid) FROM finished").fetchone()[0]
            batch(db,index,subset,run,options,http,health,log)
            export(db,folder,log,after=None if run["repair"] else last)
            rate = 3600*(run["position"]-initial)/max(.001,time.monotonic()-started)
            log(f"{rate:.1f} species/hour | {(run['end']-run['position'])/rate:.1f} h remaining")
        if not done and initial==run["end"]:
            export(db,folder,log)
        with db:
            db.execute("DELETE FROM meta WHERE key=?",(mode,))
        log(f"Complete | {run['end']-run['start']:,} processed | skipped {run['disabled']}")
    finally:
        for client in http.values():
            client.session.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    limits = parser.add_mutually_exclusive_group()
    limits.add_argument("--min_plants","--min-plants",type=int,default=500,help="new list names to check, default 500")
    limits.add_argument("--target",type=int,help="total names including previously completed names, extends paused runs")
    parser.add_argument("--batch_size","--batch-size",type=int,default=100)
    parser.add_argument("--delay",type=float,default=2)
    parser.add_argument("--contact",default=os.getenv("PLANT_CONTACT",""),help="optional contact for HTTP User-Agent")
    parser.add_argument("--every",type=int,default=10)
    parser.add_argument("--verbose",action="store_true")
    parser.add_argument("--overnight",action="store_true")
    parser.add_argument("--retry-sources",action="store_true")
    parser.add_argument("--repair",action="store_true",help="revisit completed species for skipped lookups")
    parser.add_argument("--export-only",action="store_true")
    parser.add_argument("--offline",action="store_true",help="measure local coverage without changing the run")
    options = parser.parse_args()
    if min(options.min_plants,options.batch_size,options.every)<1 or not 1<=options.delay<=3600:
        parser.error("Use positive counts and delay from 1 to 3600 seconds.")
    names = read_names()
    if not INDEX.exists() and not options.export_only:
        catalog.build()
    if options.offline:
        from stats import report
        index = sqlite3.connect(INDEX.as_uri()+"?mode=ro",uri=True)
        try:
            print("Local archives only. No run progress recorded.")
            report(merge(n,local(index,n)[1]) for n in names[:options.min_plants])
        finally:
            index.close()
        return 0
    OUT.mkdir(exist_ok=True)
    path = OUT/"progress.sqlite3"
    if not path.exists() and (any((OUT/name).exists() for name in EXPORTS) or options.export_only):
        parser.error("No matching checkpoint. Restore output/progress.sqlite3.")
    db = sqlite3.connect(path)
    index = None if options.export_only else sqlite3.connect(INDEX.as_uri()+"?mode=ro",uri=True)
    try:
        with (OUT/"run.log").open("a",encoding="utf-8",buffering=1) as file:
            def log(msg):
                line = time.strftime("%H:%M:%S")+" | "+msg
                file.write(line+"\n")
                print(line,flush=True)
            log("Member 1 | "+catalog.timestamp()+f" | minimum {MINIMUM}/20")
            try:
                collect(db,index,names,options,OUT,log)
            except KeyboardInterrupt:
                log("Paused by keyboard. Repeat the command to resume.")
                return 130
            except Exception as exc:
                log(f"Paused | {type(exc).__name__}: {exc}")
                return 1
    finally:
        db.close()
        if index:
            index.close()
    return 0


if __name__=="__main__":
    raise SystemExit(main())
