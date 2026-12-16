"""Merge available Member 2 exports and report gains over the collectors."""
import argparse
import json
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from import_member2_bulk import (
    COLLECTORS, COLUMNS, FIELDS, Exports, dumps, jsonl, master_names, name_key, present,
)

# Prefer the existing species profiles, then curated or measured bulk records,
# literature NLP and GIFT aggregates. Alternative source records remain accessible.
ORDER = ("nc_state", "rhs", "trefle", "nc_state_legacy", "austraits", "nhm", "gift")
LOCAL_ONLY = {"try"}
MERGED_COLUMNS = [*COLUMNS, "other_sources_by_field"]


def read_sources(db, collector_dir, bulk_dir, master):
    files = {source: collector_dir / filename for source, filename in COLLECTORS.items()}
    files["nc_state_legacy"] = collector_dir / "plants.jsonl"
    files.update({source: bulk_dir / f"{source}_targets.jsonl" for source in ("austraits", "nhm", "gift")})
    included = []
    for order, source in enumerate(ORDER):
        path = files[source]
        if not path.is_file():
            continue
        def rows():
            for record in jsonl(path):
                key = name_key(record.get("scientific_name") or "")
                if key in master:
                    yield key, order, dumps(record)
        with db:
            db.executemany("INSERT OR IGNORE INTO input VALUES (?, ?, ?)", rows())
        included.append(source)
    return included


def merge_one(name, sources):
    row = dict.fromkeys(COLUMNS)
    row["scientific_name"] = name
    row["source_url"] = []
    row["field_provenance"] = {}
    row["other_sources_by_field"] = {}
    choices = ("common_name_en", *FIELDS)
    for position, source_record in sources:
        source = ORDER[position]
        url = source_record.get("source_url")
        raw_provenance = source_record.get("field_provenance") or {}
        for field in choices:
            value = source_record.get(field)
            provenance_key = field
            if field == "common_name_en" and not present(value):
                provenance_key = "english_common_name"
                value = source_record.get(provenance_key)
            if not present(value):
                continue
            if row[field] is not None:
                if value != row[field]:
                    other = row["other_sources_by_field"].setdefault(field, [])
                    other.append({"source": source, "source_url": url,
                                  "source_scientific_name": source_record["scientific_name"]})
                continue
            row[field] = value
            evidence = raw_provenance.get(provenance_key)
            row["field_provenance"][field] = {
                "source": source, "source_url": url,
                "source_scientific_name": source_record["scientific_name"],
                "details": evidence,
                **({} if evidence else {"evidence_type": "extracted" if position != 2 else "unspecified"}),
            }
            if url and url not in row["source_url"]:
                row["source_url"].append(url)
    return row


def merge(master, collector_dir, bulk_dir, out):
    counts = Counter()
    selected = Counter()
    baseline_total = new_species = added_slots = with_traits = keys_written = 0
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out, prefix="merge-") as work, \
            closing(sqlite3.connect(Path(work) / "sources.sqlite3")) as db:
        db.execute("""CREATE TABLE input(key TEXT, source INTEGER, raw TEXT,
                                         PRIMARY KEY(key, source)) WITHOUT ROWID""")
        included = read_sources(db, collector_dir, bulk_dir, master)
        if not included:
            raise ValueError("No matching input export paths found")
        with Exports(out / "member2_unified", MERGED_COLUMNS) as exports:
            for key, names in master.items():
                sources = [(order, json.loads(raw)) for order, raw in db.execute(
                    "SELECT source, raw FROM input WHERE key=? ORDER BY source", (key,))]
                if not sources:
                    continue
                row = merge_one(names[0], sources)
                fields = {field for field in FIELDS if present(row[field])}
                if not fields and row["common_name_en"] is None:
                    continue
                old = {field for order, raw in sources if order < 4
                       for field in FIELDS if present(raw.get(field))}
                baseline_total += bool(old)
                new_species += bool(fields and not old)
                added_slots += len(fields - old)
                with_traits += bool(fields)
                counts.update(fields)
                selected.update(row["field_provenance"][f]["source"] for f in fields)
                for name in names:
                    exports.emit(dict(row, scientific_name=name))
                    keys_written += 1
    total = len(master)
    result = {
        "input_sources": included, "policy_excluded": sorted(LOCAL_ONLY), "master_unique_normalized_names": total,
        "unique_species_with_attributes": with_traits, "team_keys_exported": keys_written,
        "existing_species_with_attributes": baseline_total, "additional_species": new_species,
        "populated_attribute_slots": counts.total(), "additional_attribute_slots": added_slots,
        "completeness_on_covered_species_percent": round(100 * counts.total() / (len(FIELDS) * with_traits), 2)
        if with_traits else 0,
        "completeness_across_master_percent": round(100 * counts.total() / (len(FIELDS) * total), 2),
        "per_attribute": {field: counts[field] for field in FIELDS},
        "selected_slots_by_source": dict(selected),
    }
    (out / "member2_coverage.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--collectors", type=Path, default=Path("data"))
    parser.add_argument("--bulk", type=Path, default=Path("data/bulk"))
    parser.add_argument("--out", type=Path, default=Path("data/member2"))
    args = parser.parse_args()
    merge(master_names(args.master), args.collectors, args.bulk, args.out)


if __name__ == "__main__":
    main()
