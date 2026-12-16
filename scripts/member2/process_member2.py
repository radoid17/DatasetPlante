"""Build the final Member 2 snapshot and quality reports without stopping collectors."""
import argparse
import csv
import json
import random
import sqlite3
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from itertools import combinations_with_replacement
from pathlib import Path
from xml.sax.saxutils import escape

from import_member2_bulk import COLUMNS, FIELDS, Exports, dumps, present
from member2_normalize import AUDIENCES, conflicts, normalize, text, unique

SOURCE_FILES = {
    "nc_state": "targets.jsonl", "rhs": "rhs_targets.jsonl", "trefle": "trefle_targets.jsonl",
    "kpu": "kpu_targets.jsonl", "aspca": "aspca_targets.jsonl",
}
BULK = ("austraits", "nhm", "gift", "flore", "final_pass", "wfo_morphology", "usda_plants",
        "wfo_regional", "tppt", "palmtraits", "grassbase", "eol", "try_ccby", "plazi", "wikipedia", "flore_presentation",
        "targeted14", "cptd")
NONCOMMERCIAL = ("wfo_noncommercial_morphology", "powo_noncommercial", "eol_noncommercial")
RESTRICTED = ("try_local", "eol_local")
BULK_SOURCES = frozenset((*BULK, *NONCOMMERCIAL, *RESTRICTED))
THRESHOLDS = (1, 5, 10, 15, 20)
LABELS = {"nc_state": "NC State", "rhs": "RHS", "trefle": "Trefle", "kpu": "KPU",
          "aspca": "ASPCA", "austraits": "AusTraits", "nhm": "NHM", "gift": "GIFT", "flore": "Flore",
          "final_pass": "Trait audit", "wfo_morphology": "WFO floras", "usda_plants": "USDA PLANTS",
          "wfo_regional": "WFO regional", "tppt": "Agroscope TPPT", "palmtraits": "PalmTraits",
          "grassbase": "GrassBase", "wfo_noncommercial_morphology": "WFO (NC)", "powo_noncommercial": "POWO (NC)",
          "eol": "EOL", "eol_noncommercial": "EOL (NC)", "eol_local": "EOL (local)", "try_local": "TRY (local)",
          "try_ccby": "TRY CC BY", "plazi": "Plazi", "wikipedia": "Wikipedia", "flore_presentation": "Flore supplement",
          "targeted14": "Targeted morphology", "cptd": "China Plant Traits"}


class SourceChanged(Exception):
    pass


def read_master(path):
    names = list(dict.fromkeys(name for name in path.read_text(encoding="utf-8-sig").splitlines() if name.strip()))
    if not names:
        raise ValueError(f"No team names in {path}")
    return names


def snapshot_rows(path, counters):
    """Read the fixed-length, complete prefix and check for a concurrent rewrite."""
    with path.open("rb") as file:
        size = file.seek(0, 2)
        edge_size = min(size, 4096)
        file.seek(0)
        head = file.read(edge_size)
        file.seek(size - edge_size)
        tail = file.read(edge_size)
        marker = path.stat()
        file.seek(0)
        while file.tell() < size:
            line = file.readline(size - file.tell())
            if not line.endswith(b"\n"):
                counters["partial_tail_lines"] += bool(line)
                break
            if not line.strip():
                continue
            try:
                row = json.loads(line.decode("utf-8-sig" if counters["lines"] == 0 else "utf-8"))
            except (UnicodeError, json.JSONDecodeError):
                counters["invalid_json_lines"] += 1
                continue
            counters["lines"] += 1
            if isinstance(row, dict):
                yield row
            else:
                counters["invalid_json_lines"] += 1
        final = path.stat()
        file.seek(0)
        new_head = file.read(edge_size)
        file.seek(size - edge_size)
        if (final.st_size < size or new_head != head or file.read(edge_size) != tail
                or (marker.st_dev, marker.st_ino) != (final.st_dev, final.st_ino)):
            raise SourceChanged(path)


def source_paths(collectors, bulk, include_noncommercial=False, include_restricted=False):
    for source, file in SOURCE_FILES.items():
        yield source, collectors / file
        if source == "nc_state":
            yield source, collectors / "plants.jsonl"
    for source in BULK:
        file = {"wfo_regional": "regional/wfo_morphology_targets.jsonl",
                "flore_presentation": "presentation/flore_targets.jsonl"}.get(source, f"{source}_targets.jsonl")
        yield source, bulk / file
    if include_noncommercial:
        for source in NONCOMMERCIAL:
            yield source, bulk / "noncommercial" / f"{source}_targets.jsonl"
    if include_restricted:
        for source in RESTRICTED:
            yield source, bulk / "restricted" / f"{source}_targets.jsonl"


def stage_sources(db, names, collectors, bulk, include_noncommercial=False, include_restricted=False):
    db.execute("""CREATE TABLE inputs(team TEXT, source TEXT, file TEXT, raw TEXT,
                                       PRIMARY KEY(team, source, raw)) WITHOUT ROWID""")
    files = []
    for source, path in source_paths(collectors, bulk, include_noncommercial, include_restricted):
        if not path.is_file():
            continue
        if path.stat().st_size == 0:
            files.append({"source": source, "file": str(path), "empty_snapshot": True})
            continue
        for attempt in range(3):
            counters = Counter()
            def rows():
                for row in snapshot_rows(path, counters):
                    name = row.get("scientific_name")
                    if not isinstance(name, str) or name not in names:
                        counters["unmatched_names"] += 1
                        continue
                    counters["matched_input_rows"] += 1
                    # Keep only Member 2 and origin information. A second collector
                    # export of the same plant can differ in unrelated metadata.
                    raw = {k: row[k] for k in (*COLUMNS, "english_common_name", "nc_state_scientific_name",
                                               "rhs_scientific_name", "trefle_scientific_name", "match_type")
                           if k in row}
                    if source == "nc_state" and raw.get("nc_state_scientific_name") == name:
                        raw.pop("nc_state_scientific_name")
                        if raw.get("match_type") == "exact":
                            raw.pop("match_type")
                    yield name, source, str(path), dumps(raw)
            try:
                with db:
                    cursor = db.executemany("INSERT OR IGNORE INTO inputs VALUES (?, ?, ?, ?)", rows())
                counters["staged_rows"] = cursor.rowcount
                counters["duplicate_input_rows"] = counters["matched_input_rows"] - cursor.rowcount
                break
            except SourceChanged:
                if attempt == 2:
                    raise
                time.sleep(0.5)
        files.append({"source": source, "file": str(path), **dict(counters)})
        print(f"Read {path} | {counters['staged_rows']:,} exact matches staged", flush=True)
    return files


def finalize_field(team, field, groups):
    observations = []
    by_source = defaultdict(list)
    toxin_groups = defaultdict(lambda: defaultdict(list))
    skipped = 0
    for source, file, row in groups:
        raw = row.get(field)
        raw_field = field
        if field == "common_name_en" and not present(raw):
            raw_field = "english_common_name"
            raw = row.get(raw_field)
        if not present(raw):
            continue
        if field == "common_name_en":
            items = raw if isinstance(raw, list) else [raw]
            normalized = unique(text(v) for v in items if isinstance(v, str) and text(v))
            ignored = 0
        else:
            normalized, ignored = normalize(field, raw)
        skipped += ignored
        evidence = (row.get("field_provenance") or {}).get(raw_field)
        record = {"source": source, "input_file": file, "source_url": row.get("source_url"),
                  "source_scientific_name": (row.get(f"{source}_scientific_name") or team),
                  "normalized_values": normalized or None}
        if row.get("match_type"):
            record["match_type"] = row["match_type"]
        if evidence:
            record["source_evidence"] = evidence
        else:
            record["evidence_type"] = "extracted" if source in ("nc_state", "rhs", "aspca", "kpu") else "unspecified"
        # Bulk claims already contain the original values paired with evidence.
        if source not in BULK_SOURCES or not evidence:
            record["original_value"] = raw
        observations.append(record)
        if field == "toxicity":
            for audience, claims in normalized.items():
                toxin_groups[source][audience].extend(claims)
        else:
            by_source[source].extend(normalized)
    if field == "toxicity":
        value = {audience: unique(v for claims in toxin_groups.values() for v in claims.get(audience, [])) or None
                 for audience in AUDIENCES}
        merged = value if any(value.values()) else None
        flagged = conflicts(field, toxin_groups)
    else:
        all_values = (item for claims in by_source.values() for item in claims)
        if field == "common_name_en":
            merged = list({v.casefold(): v for v in all_values}.values()) or None
            flagged = []
        else:
            merged = unique(all_values) or None
            flagged = conflicts(field, by_source)
    return merged, unique(observations), flagged, skipped


def combine(team, rows):
    fields = (*FIELDS, "common_name_en")
    result = {"scientific_name": team}
    provenance = {}
    flags = {}
    skipped = Counter()
    sources = defaultdict(set)
    for field in fields:
        value, observations, issues, ignored = finalize_field(team, field, rows)
        result[field] = value
        if observations:
            provenance[field] = observations
        if issues:
            flags[field] = issues
        if ignored:
            skipped[field] += ignored
        if field in FIELDS:
            for obs in observations:
                if obs["normalized_values"]:
                    sources[obs["source"]].add(field)
    result["source_url"] = unique(
        url for _, _, row in rows if row.get("source_url")
        for url in (row["source_url"] if isinstance(row["source_url"], list) else [row["source_url"]])
    ) or None
    result["field_provenance"] = provenance or None
    result["conflict_fields"] = list(flags) or None
    return result, flags, sources, skipped


def make_charts(directory, counts, thresholds, overlap, sources, total):
    directory.mkdir()
    def svg(path, title, caption, body, height):
        output = [f'<svg xmlns="http://www.w3.org/2000/svg" width="1040" height="{height}" viewBox="0 0 1040 {height}">',
                  '<rect width="100%" height="100%" fill="#f8fafc"/>',
                  '<style>text{font-family:Arial,sans-serif;fill:#17304a}.title{font-size:30px;font-weight:bold}'
                  '.note{font-size:16px;fill:#45617a}.label{font-size:17px}.value{font-size:15px;font-weight:bold}'
                  '</style>',
                  f'<title>{escape(title)}</title><text x="40" y="52" class="title">{escape(title)}</text>',
                  f'<text x="40" y="81" class="note">{escape(caption)}</text>',
                  *body, '</svg>']
        (directory / path).write_text("\n".join(output), encoding="utf-8")

    def bars(path, title, caption, rows, maximum, fmt):
        body = []
        for i, (label, value) in enumerate(rows):
            y = 116 + 32 * i
            width = 620 * value / max(1, maximum)
            body.append(f'<text x="40" y="{y+16}" class="label">{escape(label)}</text>')
            body.append(f'<rect x="260" y="{y}" width="620" height="22" rx="4" fill="#e1e9ee"/>')
            if width:
                body.append(f'<rect x="260" y="{y}" width="{width:.2f}" height="22" rx="4" fill="#127d78"/>')
            body.append(f'<text x="900" y="{y+16}" class="value">{fmt(value)}</text>')
        svg(path, title, caption, body, 154 + 32 * len(rows))

    bars("coverage_thresholds.svg", "How many species meet each coverage threshold?",
         f"Completed Member 2 attributes per species · {total:,} team names",
         [(f"At least {k} of 20", thresholds[str(k)]) for k in THRESHOLDS],
         total, lambda n: f"{n:,}")
    bars("attribute_completeness.svg", "Coverage by Member 2 attribute",
         "Share of all team names with at least one normalized value",
         [(field.replace("_", " ").capitalize(), counts[field]) for field in FIELDS],
         total, lambda n: f"{100 * n / total:.1f}%")
    count = len(sources)
    spacing = min(108, 780 // max(1, count))
    max_cell = max((overlap[s][s] for s in sources), default=1)
    body = []
    for i, source in enumerate(sources):
        y = 147 + i * 55
        body.append(f'<text x="42" y="{y+24}" class="label">{LABELS[source]}</text>')
        for j, other in enumerate(sources):
            x = 172 + j * spacing
            if i == 0:
                body.append(f'<text x="{x + spacing/2}" y="132" text-anchor="middle" class="label">{LABELS[other]}</text>')
            n = overlap[source][other]
            opacity = 0.13 + 0.87 * n / max(1, max_cell)
            color = "#ffffff" if opacity > .64 else "#17304a"
            body.append(f'<rect x="{x}" y="{y}" width="{spacing-5}" height="46" rx="4" fill="#127d78" fill-opacity="{opacity:.2f}"/>')
            body.append(f'<text x="{x+spacing/2}" y="{y+29}" text-anchor="middle" style="fill:{color}" class="value">{n:,}</text>')
    svg("source_overlap.svg", "Species overlap by source",
        "Shared exact team keys with normalized traits · diagonal shows each source’s coverage",
        body, 180 + 55 * count)


def run(args):
    master = read_master(args.master)
    total = len(master)
    args.out.mkdir(parents=True, exist_ok=True)
    counts, histogram, source_counts, source_slots = Counter(), Counter(), Counter(), Counter()
    conflict_fields, skipped, pairs, occupied = Counter(), Counter(), Counter(), Counter()
    flore_only_fields = Counter()
    flore_only_species = 0
    seed = args.seed
    rng = random.Random(seed)
    sample = []
    reviewed = 0
    conflict_species = 0
    with tempfile.TemporaryDirectory(dir=args.out, prefix="quality-") as work:
        stage = Path(work)
        with closing(sqlite3.connect(stage / "inputs.sqlite")) as db:
            files = stage_sources(db, set(master), args.collectors, args.bulk,
                                  args.include_noncommercial, args.include_restricted)
            if not any(f.get("staged_rows", 0) for f in files):
                raise ValueError("No matching source records. Previous outputs were retained.")
            with Exports(stage / "member2_unified", [*COLUMNS, "conflict_fields"]) as unified, \
                    (stage / "member2_conflicts.jsonl").open("w", encoding="utf-8") as conflict_file:
                for team in master:
                    rows = [(source, file, json.loads(raw)) for source, file, raw in db.execute(
                        "SELECT source,file,raw FROM inputs WHERE team=? ORDER BY source,raw", (team,))]
                    for source in {x[0] for x in rows}:
                        occupied[source] += 1
                    record, flags, supplied, unmapped = combine(team, rows)
                    normalized_fields = [field for field in FIELDS if present(record[field])]
                    completed = len(normalized_fields)
                    counts.update(normalized_fields)
                    skipped.update(unmapped)
                    histogram[completed] += 1
                    conflict_fields.update(flags.keys())
                    if flags:
                        conflict_species += 1
                        conflict_file.write(dumps({"scientific_name": team, "fields": flags}) + "\n")
                    source_counts.update(supplied.keys())
                    flore = supplied.get("flore", set())
                    if flore:
                        elsewhere = set().union(*(fields for src, fields in supplied.items() if src != "flore"))
                        flore_only_fields.update(flore - elsewhere)
                        flore_only_species += not elsewhere
                    for source, fields in supplied.items():
                        source_slots[source] += len(fields)
                    pairs.update(combinations_with_replacement(sorted(supplied), 2))
                    unified.emit(record)
                    if completed:
                        reviewed += 1
                        pick = rng.randrange(reviewed)
                        if len(sample) < 50:
                            sample.append(record)
                        elif pick < 50:
                            sample[pick] = record
        columns = [*COLUMNS, "conflict_fields", "attributes_completed", "validation_status", "reviewer_notes"]
        with Exports(stage / "quality_sample_50", columns) as validation:
            for record in sample:
                validation.emit(dict(record, attributes_completed=sum(present(record[f]) for f in FIELDS),
                                     validation_status=None, reviewer_notes=None))
        thresholds = {str(k): sum(histogram[n] for n in range(k, len(FIELDS) + 1)) for k in THRESHOLDS}
        sources = [source for source in LABELS if source in occupied]
        overlap = {a: {b: pairs[tuple(sorted((a, b)))] for b in sources} for a in sources}
        report = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "unique_team_species": total, "species_with_attributes": reviewed,
            "species_with_no_attributes": histogram[0], "completed_attribute_slots": counts.total(),
            "percent_complete_all_slots": round(100 * counts.total() / (total * len(FIELDS)), 2),
            "species_at_least_n_attributes": thresholds,
            "completion_histogram": {str(n): histogram[n] for n in range(len(FIELDS) + 1)},
            "attributes": {field: {"completed": counts[field], "missing": total - counts[field],
                                   "percent": round(100 * counts[field] / total, 2)} for field in FIELDS},
            "sources": {source: {"matched_species": occupied[source], "with_normalized_attributes": source_counts[source],
                                 "attribute_slots": source_slots[source]} for source in sources},
            "source_overlap_with_attributes": overlap, "species_with_potential_conflicts": conflict_species,
            "flore_incremental_coverage": {
                "new_species": flore_only_species, "new_attribute_slots": flore_only_fields.total(),
                "new_slots_by_field": {f: flore_only_fields[f] for f in FIELDS},
            },
            "species_with_potential_conflicts_by_field": {f: conflict_fields[f] for f in FIELDS},
            "unparsed_measurement_values": dict(skipped),
            "sample": {"size": len(sample), "seed": seed, "population": "team species with normalized attributes"},
            "restricted_local_snapshot": args.include_restricted,
            "noncommercial_supplement": {
                "included": args.include_noncommercial,
                "license": "https://creativecommons.org/licenses/by-nc-sa/3.0/" if args.include_noncommercial else None,
                "scope": "The listed license applies to WFO and POWO claims. EOL licenses are recorded per claim.",
            },
            "inputs": files,
        }
        (stage / "member2_quality.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        with (stage / "attribute_quality.csv").open("w", encoding="utf-8-sig", newline="") as file:
            table = csv.writer(file)
            table.writerow(("attribute", "completed", "missing", "percent", "potential_conflicts"))
            for key, metrics in report["attributes"].items():
                table.writerow((key, *metrics.values(), conflict_fields[key]))
        make_charts(stage / "charts", counts, thresholds, overlap, sources, total)
        published = [p for p in stage.iterdir() if p.is_file() and p.suffix in (".csv", ".jsonl", ".json")]
        # Publish each finished artifact atomically and publish the quality index last.
        for path in sorted(published, key=lambda p: p.name == "member2_quality.json"):
            if path.name != "member2_quality.json":
                path.replace(args.out / path.name)
        charts = args.out / "charts"
        charts.mkdir(exist_ok=True)
        for chart in (stage / "charts").iterdir():
            chart.replace(charts / chart.name)
        if args.include_noncommercial:
            notice = stage / "REUSE.md"
            notice.write_text(
                "# Member 2 noncommercial research snapshot\n\n"
                "The WFO and POWO noncommercial claims are adaptations made by deterministic trait extraction "
                "and normalization. They are licensed for noncommercial reuse under "
                "[CC BY-NC-SA 3.0](https://creativecommons.org/licenses/by-nc-sa/3.0/).\n\n"
                "Keep the attribution, original work links, transformations and applicable terms recorded "
                "in the field provenance. Other sources retain their own terms.\n",
                encoding="utf-8",
            )
            notice.replace(args.out / notice.name)
        (stage / "member2_quality.json").replace(args.out / "member2_quality.json")
    print(f"{reviewed:,}/{total:,} species with attributes, {counts.total():,} populated slots, "
          f"{conflict_species:,} species flagged, {len(sample)} sampled", flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--collectors", type=Path, default=Path("data"))
    parser.add_argument("--bulk", type=Path, default=Path("data/bulk"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--seed", type=int, default=20261215)
    parser.add_argument("--include-noncommercial", action="store_true",
                        help="Include the attributed CC BY-NC-SA supplements in a separate local snapshot")
    parser.add_argument("--include-restricted", action="store_true", help="Build a private snapshot with local-only inputs")
    args = parser.parse_args()
    standard = Path("data/member2_final")
    noncommercial = Path("data/member2_final_noncommercial")
    if args.include_restricted and (args.include_noncommercial or
            (args.out and args.out.resolve() in {standard.resolve(), noncommercial.resolve()})):
        parser.error("Use a separate private output for restricted data")
    if args.out is None:
        args.out = (Path("data/member2_final_private") if args.include_restricted
                    else noncommercial if args.include_noncommercial else standard)
    elif args.include_noncommercial and args.out.resolve() == standard.resolve():
        parser.error("Choose a separate output directory for the noncommercial snapshot")
    try:
        run(args)
    except (OSError, ValueError, sqlite3.Error, SourceChanged) as exc:
        parser.exit(1, f"Pipeline stopped: {exc}\n")


if __name__ == "__main__":
    main()
