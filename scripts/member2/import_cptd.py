"""Audit or import China Plant Trait Database V2 field observations."""

import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from import_member2_bulk import FIELDS, jsonl
from import_regional_traits import export, species
from member2_normalize import normalize
from process_member2 import read_master


FILES = {
    "species": (38095881, "2c1285a6bf78112c855f0ce735685343"),
    "morph": (38095836, "ca21286257508e05cd2e102cbfbac748"),
    "pft": (38095854, "f8a56a60edee7ba178c69008f2e82f1a"),
}
ARTICLE = "https://doi.org/10.1038/s41597-022-01884-4"
DATASET = "https://doi.org/10.6084/m9.figshare.19448219.v7"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
MISSING = {"", "na", "n/a", "unknown", "non-distinctive"}
MORPH = {"Leaf colour - adaxial": "leaf_color", "Leaf colour - abaxial": "leaf_color",
         "Leaf shape": "leaf_shape", "Leaf margin": "leaf_margin", "Stem colour": "stem_color"}
STEM_FORMS = {"triangular", "quadrangular", "corky", "ridged", "winged"}
ARMATURE = {"Leaf spines": "leaf spines", "Leaf thorns": "leaf thorns",
            "Stem spines": "stem spines", "Stem thorns": "stem thorns", "Spines elsewhere": "spines"}


def rows(cache, key):
    path = cache / f"cptd_{key}.csv"
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "md5").hexdigest() != FILES[key][1]:
            raise ValueError(f"Unexpected CPTD version or incomplete download: {path}")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from enumerate(csv.DictReader(stream), 2)


def traits(key, row):
    def raw(column):
        return row[column].strip().casefold()

    if key == "pft":
        for column, field in (("Life form", "biological_form"), ("Plant phenology", "biological_form"),
                              ("Leaf type", "leaf_type")):
            value = raw(column)
            if value not in MISSING:
                yield field, {"broad": "broadleaved", "needle": "needle-leaved", "scale": "scale-like"}.get(value, value), column
        return
    for column, field in MORPH.items():
        if raw(column) not in MISSING:
            yield field, raw(column), column
    for column, label in (("Leaf aromatic", "aromatic"), ("Leaf fetid", "fetid"), ("Stem succulent", "succulent")):
        if raw(column) == "yes":
            yield ("leaf_scent" if column.startswith("Leaf") else "stem_type"), label, column
    for column, label in (("Leaf hairs", "hairy"), ("Leaf pubescence", "pubescent")):
        if raw(column) not in MISSING | {"no"}:
            yield "leaf_hairs", label, column
    if raw("Leaf hairs") == raw("Leaf pubescence") == "no":
        yield "leaf_hairs", "glabrous", "Leaf hairs|Leaf pubescence"
    if raw("Stem form") in STEM_FORMS:
        yield "stem_type", raw("Stem form"), "Stem form"
    for column, structure in ARMATURE.items():
        if raw(column) not in MISSING | {"no"}:
            yield "thorns_or_prickles", {"structure": structure, "reported": "present"}, column


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    parser.add_argument("--targets", type=Path, default=Path("data/target14/ranked_targets.csv"))
    parser.add_argument("--audit", action="store_true", help="Calculate gains without publishing an export")
    args = parser.parse_args()
    names = set(read_master(Path("list.txt")))
    with args.targets.open(encoding="utf-8-sig", newline="") as stream:
        ranking = {r["scientific_name"]: int(r["rank"]) for r in csv.DictReader(stream)}
    by_id = defaultdict(set)
    for _, row in rows(args.cache, "species"):
        name = f'{row["ACCEPTED GENUS"].strip()} {row["ACCEPTED SPECIES"].strip()}'
        sample = row["SAMPLE ID"].strip()
        if sample:
            by_id[sample].add(name)
    matched = {sample: next(iter(matches)) for sample, matches in by_id.items()
               if len(matches) == 1 and next(iter(matches)) in names
               and species(next(iter(matches))) == next(iter(matches))}
    team = set(matched.values())
    covered = {row["scientific_name"]: {f: row[f] for f in FIELDS if row[f] is not None}
               for row in jsonl(args.baseline) if row["scientific_name"] in team}
    claims = defaultdict(list)
    for key in ("morph", "pft"):
        for line, row in rows(args.cache, key):
            sample = row["SAMPLE ID"].strip()
            name = matched.get(sample)
            if name is None:
                continue
            for field, raw, column in traits(key, row):
                if field in covered.get(name, {}):
                    continue
                for value in normalize(field, raw)[0]:
                    claims[name, field].append((name, field, value, {
                        "source_url": f"https://ndownloader.figshare.com/files/{FILES[key][0]}",
                        "dataset": DATASET, "attribution": "Wang et al., China Plant Trait Database v2",
                        "citation": ARTICLE, "license": LICENSE, "sample_id": sample, "source_row": line,
                        "source_columns": {c: row[c] for c in column.split("|")},
                        "source_scientific_name": name, "evidence_type": "extracted",
                    }))
    top = Counter(name for name, _ in claims if name in ranking and len(covered.get(name, {})) < 14)
    reduction = sum(min(n, 14 - len(covered.get(name, {}))) for name, n in top.items())
    print(json.dumps({"team_species_matched": len(team), "top10000_species_matched": len(team & ranking.keys()),
                      "new_team_slots": len(claims), "new_slots_for_targets_below_14": sum(top.values()),
                      "projected_shortfall_reduction": reduction,
                      "projected_additional_species_at_14": sum(len(covered.get(name, {})) + n >= 14
                                                               for name, n in top.items()),
                      "new_team_slots_by_field": Counter(field for _, field in claims)}, indent=2))
    if not args.audit:
        export("cptd", (claim for slot in sorted(claims, key=lambda x: (ranking.get(x[0], float("inf")), x))
                        for claim in claims[slot]), covered, Path("data/bulk"))


if __name__ == "__main__":
    main()
