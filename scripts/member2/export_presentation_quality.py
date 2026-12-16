"""Publish nested quality subsets and a presentation-ready completeness chart."""

import argparse
import csv
import json
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from import_member2_bulk import COLUMNS, FIELDS, Exports, jsonl
from process_member2 import read_master


THRESHOLDS = (10, 12, 14)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=Path("data/member2_final"))
    parser.add_argument("--out", type=Path, default=Path("data/presentation"))
    parser.add_argument("--team-list", type=Path)
    args = parser.parse_args()
    team = set(read_master(args.team_list)) if args.team_list else set()
    args.out.mkdir(parents=True, exist_ok=True)
    totals, shared, histogram, counts = Counter(), Counter(), Counter(), Counter()
    fields = [*COLUMNS, "conflict_fields", "attributes_completed", "shared_with_teammates"]
    with ExitStack() as stack:
        outputs = {n: stack.enter_context(Exports(args.out / f"at_least_{n}_attributes", fields)) for n in THRESHOLDS}
        for row in jsonl(args.snapshot / "member2_unified.jsonl"):
            populated = [field for field in FIELDS if row[field] is not None]
            completed = len(populated)
            histogram[completed] += 1
            counts.update(populated)
            overlap = row["scientific_name"] in team
            for n in THRESHOLDS:
                if completed >= n:
                    totals[n] += 1
                    shared[n] += overlap
                    outputs[n].emit({k: row[k] for k in fields[:-2]} |
                                    {"attributes_completed": completed, "shared_with_teammates": overlap})
    species = histogram.total()
    slots = counts.total()
    summary = {"species": species, "species_with_attributes": species - histogram[0], "populated_attributes": slots,
               "completeness_percent": round(100 * slots / (len(FIELDS) * species), 2) if species else 0,
               "subsets": {n: {"species": totals[n], "shared_with_teammates": shared[n]} for n in THRESHOLDS},
               "populated_by_attribute": dict(counts)}
    with (args.out / "thresholds.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("minimum_attributes", "species", "shared_with_teammates"))
        writer.writerows((n, totals[n], shared[n]) for n in THRESHOLDS)
    (args.out / "presentation_quality.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    chart = ['<svg xmlns="http://www.w3.org/2000/svg" width="760" height="300" viewBox="0 0 760 300">',
             '<title>Member 2 species by completed attributes</title><rect width="760" height="300" fill="#ffffff"/>',
             '<text x="32" y="46" font-family="sans-serif" font-size="26" fill="#142e29">Species by completed attributes</text>']
    maximum = max(1, *totals.values())
    for i, n in enumerate(THRESHOLDS):
        y = 81 + i * 63
        width = round(425 * totals[n] / maximum)
        chart.extend((
            f'<text x="32" y="{y+25}" font-family="sans-serif" font-size="19" fill="#142e29">At least {n}</text>',
            f'<rect x="160" y="{y}" width="{width}" height="34" fill="#257468"/>',
            f'<text x="{175+width}" y="{y+25}" font-family="sans-serif" font-size="19" fill="#142e29">{totals[n]:,}</text>',
        ))
    (args.out / "completeness_thresholds.svg").write_text("\n".join([*chart, "</svg>"]), encoding="utf-8")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
