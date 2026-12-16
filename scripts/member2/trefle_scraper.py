"""Collect Member 2 records from the official Trefle API."""
import argparse
import csv
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import requests
from collector_target14 import target_gaps

ORIGIN = "https://trefle.io"
SPECIES = "/api/v1/species"
FIELDS = """biological_form leaf_color leaf_shape leaf_type leaf_margin leaf_arrangement
leaf_length leaf_width leaf_hairs leaf_scent stem_type stem_color thorns_or_prickles
flower_color flower_shape flower_size flower_scent fruit_type fruit_color toxicity""".split()
COLUMNS = ["scientific_name", "trefle_scientific_name", "common_name_en", *FIELDS,
           "source_url", "field_provenance", "trefle_sources"]
# Documented species detail paths and their corresponding facts attributes.
MAPPINGS = {
    "biological_form": ("specifications.biological_type", "biological_type"),
    "leaf_color": ("foliage.color", "foliage_color"),
    "flower_color": ("flower.color", "flower_color"),
    "fruit_type": ("fruit_or_seed.shape", "fruit_shape"),
    "fruit_color": ("fruit_or_seed.color", "fruit_color"),
    "toxicity": ("specifications.toxicity", "toxicity"),
}


class CollectionError(Exception):
    pass


def normalized_name(name):
    name = " ".join(unicodedata.normalize("NFC", name).split())
    return re.sub(r" (?:[xX] |×\s*)", " × ", name)


def key(name):
    return normalized_name(name).casefold()


def read_master(path):
    names = defaultdict(list)
    for name in dict.fromkeys(path.read_text(encoding="utf-8-sig").splitlines()):
        if name.strip():
            names[key(name)].append(name)
    if not names:
        raise CollectionError("The master list is empty")
    return names


def read_token(path):
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(r"\s*(?:export\s+)?TREFLE_TOKEN\s*=\s*(.*?)\s*", line)
            if match:
                value = match[1]
                if value.startswith(("'", '"')) and value[-1:] == value[0]:
                    value = value[1:-1]
                else:
                    value = value.partition(" #")[0].strip()
                if value and not any(char.isspace() for char in value):
                    return value
    raise CollectionError("Set TREFLE_TOKEN in the local .env file")


def api_ref(ref):
    parts = urlsplit(ref)
    if (parts.scheme, parts.netloc) not in (("", ""), ("https", "trefle.io")):
        raise CollectionError("Unexpected Trefle link origin")
    if not parts.path.startswith(SPECIES) or not re.fullmatch(r"/api/v1/species(?:/[\w%.-]+(?:/facts)?)?", parts.path):
        raise CollectionError("Unexpected Trefle API path")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() != "token"]
    return parts.path + ("?" + urlencode(query) if query else "")


def seconds(value):
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return 0


class API:
    def __init__(self, session, token):
        self.session = session
        self.token = token
        self.ready = 0

    def get(self, ref, optional=False):
        ref = api_ref(ref)
        url = ORIGIN + ref
        for attempt in range(5):
            time.sleep(max(0, self.ready - time.monotonic()))
            self.ready = time.monotonic() + 1.1
            wait = 2 ** (attempt + 1)
            try:
                response = self.session.get(url, params={"token": self.token}, timeout=(10, 40),
                                            allow_redirects=False)
            except requests.RequestException:
                # Request exceptions and server bodies may expose the query token.
                status = "network error"
            else:
                status = response.status_code
                retry_after = seconds(response.headers.get("Retry-After"))
                wait = max(wait, retry_after)
                if response.headers.get("RateLimit-Remaining") == "0" or status == 429:
                    reset = seconds(response.headers.get("RateLimit-Reset"))
                    reset_wait = max(0, reset - time.time())
                    delay = max(retry_after, reset_wait, 60 if not (retry_after or reset_wait) else 0)
                    self.ready = max(self.ready, time.monotonic() + delay + 1)
                if status == 404 and optional:
                    return None
                if status == 200:
                    try:
                        payload = response.json()
                    except ValueError:
                        status = "invalid JSON"
                    else:
                        if isinstance(payload, dict) and "data" in payload:
                            return payload
                        raise CollectionError(f"Unexpected API response at {urlsplit(ref).path}")
                if isinstance(status, int) and status not in (408, 429) and status < 500:
                    raise CollectionError(f"Trefle HTTP {status} at {urlsplit(ref).path}")
            if attempt < 4:
                self.ready = max(self.ready, time.monotonic() + wait)
                print(f"Trefle {status}; retrying in {max(0, self.ready - time.monotonic()):.0f}s", flush=True)
        raise CollectionError(f"Trefle retry limit reached ({status}) at {urlsplit(ref).path}")


def next_page(payload):
    value = (payload.get("links") or {}).get("next")
    return api_ref(value) if value else None


def get_value(data, path):
    for part in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data if data not in (None, "", [], {}) else None


def extract(detail, facts, path):
    source_url = ORIGIN + path
    record = dict.fromkeys(FIELDS)
    name = detail["scientific_name"]
    record.update(trefle_scientific_name=name, common_name_en=None, source_url=source_url,
                  field_provenance={}, trefle_sources=detail.get("sources") or [])
    provenance = record["field_provenance"]
    provenance["scientific_name"] = {"team_key": "list.txt", "api_path": "data.scientific_name",
                                      "source_url": source_url}
    if value := get_value(detail, "common_names.en"):
        record["common_name_en"] = value if isinstance(value, list) else [value]
        provenance["common_name_en"] = {"api_path": "data.common_names.en", "source_url": source_url}
    elif value := get_value(detail, "common_name"):
        record["common_name_en"] = [value]
        provenance["common_name_en"] = {"api_path": "data.common_name", "source_url": source_url}
    for field, (api_path, fact_name) in MAPPINGS.items():
        value = get_value(detail, api_path)
        if value is None:
            continue
        claims = [fact for fact in facts if fact.get("attribute_name") == fact_name
                  and fact.get("status") == "active"]
        record[field] = value
        provenance[field] = {"api_path": "data." + api_path, "source_url": source_url,
                             "facts_url": source_url + "/facts", "active_claims": claims}
    return record


def dumps(value):
    return json.dumps(value, ensure_ascii=False)


def first_page(names):
    return SPECIES + "?" + urlencode({"filter[scientific_name]": ",".join(names), "per_page": 100})


def discover_batch(db, api, names):
    start = first_page(names)
    batch = hashlib.sha256(start.encode()).hexdigest()
    saved = db.execute("SELECT next FROM batches WHERE id=?", (batch,)).fetchone()
    ref = saved[0] if saved else start
    seen = set()
    while ref:
        if ref in seen:
            raise CollectionError("Trefle pagination returned a loop")
        seen.add(ref)
        page = api.get(ref)
        if not isinstance(page["data"], list):
            raise CollectionError("Expected a Trefle species collection")
        expected = {key(name) for name in names}
        candidates = []
        for item in page["data"]:
            name = key(item.get("scientific_name") or "")
            if name not in expected:
                continue
            path = urlsplit(api_ref(item["links"]["self"])).path
            if path == SPECIES or path.endswith("/facts"):
                raise CollectionError("Invalid species detail link")
            score = item.get("completion_ratio")
            score = score if isinstance(score, (int, float)) else 0
            candidates.append((batch, name, path, score, item.get("status") == "accepted"))
        ref = next_page(page)
        with db:
            db.executemany("INSERT OR REPLACE INTO candidates VALUES (?, ?, ?, ?, ?)", candidates)
            db.execute("INSERT OR REPLACE INTO batches VALUES (?, ?)", (batch, ref))
    return db.execute("""
        SELECT name, path FROM candidates WHERE batch=?
        ORDER BY accepted DESC, score DESC, path
    """, (batch,)).fetchall()


def load_detail(api, path, name):
    payload = api.get(path, optional=True)
    if payload is None:
        return None
    detail = payload["data"]
    if key(detail.get("scientific_name") or "") != name:
        raise CollectionError("Species detail differs from the verified listing name")
    facts = []
    has_traits = any(get_value(detail, mapping[0]) is not None for mapping in MAPPINGS.values())
    ref = path + "/facts?per_page=100" if has_traits else None
    seen = set()
    while ref:
        if ref in seen:
            raise CollectionError("Trefle facts pagination returned a loop")
        seen.add(ref)
        page = api.get(ref, optional=True)
        if page is None:
            break
        facts.extend(page["data"])
        ref = next_page(page)
    return extract(detail, facts, path)


def emit(writer, lines, record, names):
    for name in names:
        row = dict(record, scientific_name=name)
        writer.writerow({k: v if isinstance(v, str) else dumps(v) for k, v in row.items()})
        lines.write(dumps(row) + "\n")


def report(records, master, nc_path):
    keys = {name for normalized in records for name in master[normalized]}
    print(f"{len(keys):,}/{sum(map(len, master.values())):,} team keys collected from Trefle")
    nc = {}
    if nc_path.is_file():
        # NC State may append or rebuild this export while we read it.
        for line in nc_path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            nc[row["scientific_name"]] = row
        overlap = keys & nc.keys()
        enriched = sum(
            any(records[normalized][field] is not None and nc[name].get(field) is None for field in FIELDS)
            for normalized in records for name in master[normalized] if name in overlap
        )
        print(f"{len(keys - overlap):,} Trefle keys absent from the current NC State export, "
              f"{len(overlap):,} overlap, {enriched:,} overlapping keys fill at least one gap")
    else:
        print("NC State overlap unavailable (no target JSONL found)")
    counts = Counter(field for record in records.values() for field in FIELDS if record[field] is not None)
    if records:
        populated = sum(counts.values())
        print(f"Completeness across all 20 fields: {populated / (len(FIELDS) * len(records)):.1%}")
        print(f"Completeness across {len(MAPPINGS)} mapped fields: "
              f"{populated / (len(MAPPINGS) * len(records)):.1%}")
        for field in FIELDS:
            print(f"{field:22} {counts[field]:,} present, {len(records) - counts[field]:,} missing")


def collect(args, db, api):
    master = read_master(args.master)
    targeted = getattr(args, "target14", False)
    gaps = target_gaps(master, MAPPINGS.keys()) if targeted else None
    db.executescript("""
        CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, next TEXT);
        CREATE TABLE IF NOT EXISTS candidates(batch TEXT, name TEXT, path TEXT, score REAL,
                                               accepted INTEGER, PRIMARY KEY(batch, name, path));
        CREATE TABLE IF NOT EXISTS results(name TEXT PRIMARY KEY, record TEXT);
        CREATE TABLE IF NOT EXISTS missing_details(path TEXT PRIMARY KEY);
    """)
    records = {}
    finished = set()
    added = 0
    with (args.out / "trefle_targets.csv").open("w", newline="", encoding="utf-8-sig") as out, \
            (args.out / "trefle_targets.jsonl").open("w", encoding="utf-8") as lines:
        writer = csv.DictWriter(out, COLUMNS)
        writer.writeheader()
        for name, raw in db.execute("SELECT name, record FROM results ORDER BY rowid"):
            if name in master:
                finished.add(name)
                if raw:
                    records[name] = json.loads(raw)
                    emit(writer, lines, records[name], master[name])
        out.flush()
        lines.flush()
        ordered = list(gaps if targeted else master)
        chunks = [ordered[i:i + 40] for i in range(0, len(ordered), 40)]
        previously_searched = set()
        cached_candidates = defaultdict(list)

        def query_names(chunk):
            return [normalized_name(master[name][0]) for name in chunk]

        if targeted and args.limit != 0:
            # Recover completed discovery, including empty results, from normal-mode batches.
            master_order = list(master)
            for i in range(0, len(master_order), 40):
                group = master_order[i:i + 40]
                if not any(name in gaps for name in group):
                    continue
                batch = hashlib.sha256(first_page(query_names(group)).encode()).hexdigest()
                if db.execute("SELECT next FROM batches WHERE id=?", (batch,)).fetchone() == (None,):
                    previously_searched.update(group)
                    for name, path in db.execute(
                        "SELECT name, path FROM candidates WHERE batch=? ORDER BY accepted DESC, score DESC, path",
                        (batch,),
                    ):
                        cached_candidates[name].append((name, path))
        print(f"{len(ordered):,} normalized master names, {len(records):,} Trefle records already saved",
              flush=True)
        for chunk in chunks:
            if args.limit is not None and added >= args.limit:
                break
            if all(name in finished for name in chunk):
                continue
            query = [name for name in chunk if name not in previously_searched]
            candidates = ([item for name in chunk for item in cached_candidates[name]] if targeted else [])
            if any(name not in finished for name in query):
                candidates.extend(discover_batch(db, api, query_names(query)))
            if targeted:
                order = {name: i for i, name in enumerate(chunk)}
                candidates.sort(key=lambda item: order[item[0]])
            for name, path in candidates:
                if args.limit is not None and added >= args.limit:
                    break
                if name in finished:
                    continue
                if targeted and db.execute("SELECT 1 FROM missing_details WHERE path=?", (path,)).fetchone():
                    continue
                record = load_detail(api, path, name)
                if record is None:
                    if targeted:
                        with db:
                            db.execute("INSERT OR IGNORE INTO missing_details VALUES (?)", (path,))
                    continue
                with db:
                    db.execute("INSERT INTO results VALUES (?, ?)", (name, dumps(record)))
                finished.add(name)
                records[name] = record
                emit(writer, lines, record, master[name])
                out.flush()
                lines.flush()
                added += 1
                print(f"[{len(records):,}] {master[name][0]} | "
                      f"{sum(record[f] is not None for f in FIELDS)}/20 attributes", flush=True)
    print(f"{added:,} new Trefle records this run")
    report(records, master, args.nc_state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--out", type=Path, default=Path("data"))
    parser.add_argument("--nc-state", type=Path, default=Path("data/targets.jsonl"))
    parser.add_argument("--limit", type=int, help="cap new Trefle records this run (0 rebuilds exports offline)")
    parser.add_argument("--target14", action="store_true", help="collect ranked species below 14 with Trefle-compatible gaps")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be nonnegative")
    try:
        token = read_token(args.env_file) if args.limit != 0 else None
        args.out.mkdir(parents=True, exist_ok=True)
        with requests.Session() as session, closing(sqlite3.connect(args.out / "trefle_checkpoint.sqlite3")) as db:
            collect(args, db, API(session, token))
    except KeyboardInterrupt:
        print("Interrupted. Run the same command to resume.")
        return 130
    except (CollectionError, OSError, sqlite3.Error) as exc:
        print(f"Stopped: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
