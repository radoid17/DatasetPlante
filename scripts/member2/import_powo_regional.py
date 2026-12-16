"""Audit cached POWO contributors and export verified noncommercial morphology gaps."""

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from import_member2_bulk import FIELDS, jsonl
from import_regional_traits import export, species
from import_wfo_morphology import NC_SA, morphology
from member2_normalize import normalize
from process_member2 import read_master


SOURCE = "https://github.com/Flora-of-the-World/FotW-POWO-distribution"
VERIFIED = {
    "FSOM": ("Flora of Somalia", "699372-1", "flora of somalia"),
    "FIQ": ("Flora of Iraq", "812416-1", "flora of iraq"),
    "Cayman": ("Flora of the Cayman Islands", "90857-2", "flora of the cayman is"),
    "TONG": ("Trees of New Guinea", "26849-1", "trees of new guinea"),
}
WFO_DUPLICATES = {"FZ", "FTEA", "FWTA"}
KINDS = {
    "morphologyGeneralHabit": None, "morphologyLeaf": "leaf_", "morphologyStem": "stem_",
    "morphologyReproductiveFruit": "fruit_", "morphologyReproductiveFlower": "flower_",
    "morphologyReproductiveFlowerCorolla": "flower_", "morphologyReproductiveFlowerPetals": "flower_",
}


def taxon_url(id_):
    return f"https://powo.science.kew.org/taxon/urn:lsid:ipni.org:names:{id_}/general-information"


def audit(args, names, baseline):
    counts = defaultdict(Counter)
    findings = defaultdict(lambda: defaultdict(list))
    with args.input.open(encoding="utf-8-sig", newline="") as stream:
        for line, row in enumerate(csv.DictReader(stream), 2):
            code, kind, name = (row[k] for k in ("source_code", "description_kind", "accepted_name"))
            stats = counts[code]
            stats["all_rows"] += 1
            stats["compatible_types"] += kind in KINDS
            if (name not in names or species(row["scientificName"]) != name or species(name) != name
                    or row["from_synonym"].casefold() != "false"):
                continue
            stats["exact_team_rows"] += 1
            if kind not in KINDS:
                continue
            stats["exact_team_compatible_rows"] += 1
            if code not in VERIFIED:
                continue
            title, license_example, citation_pattern = VERIFIED[code]
            citation = row["description_citation"]
            if citation_pattern not in citation.casefold() or not re.fullmatch(r"\d+-\d+", row["accepted_ipni_id"]):
                stats["citation_or_id_unverified"] += 1
                continue
            prefix = KINDS[kind]
            for field, raw in morphology(row["description_text"], name, "en"):
                if (prefix and not field.startswith(prefix)) or baseline.get(name, {}).get(field) is not None:
                    continue
                values, _ = normalize(field, raw)
                for value in values:
                    findings[code][name, field].append((name, field, value, {
                        "source_url": taxon_url(row["accepted_ipni_id"]), "license": NC_SA,
                        "license_source": taxon_url(license_example), "attribution": f"{title}, via Royal Botanic Gardens, Kew",
                        "citation": citation, "cache_source": SOURCE, "csv_line": line, "source_code": code,
                        "description_kind": kind, "source_scientific_name": row["scientificName"],
                        "original_value": raw, "evidence_type": "extracted",
                        "transformation": "deterministic extraction and normalization",
                    }))
    selected = set()
    observations = []
    for code in sorted(findings, key=lambda source: -len(findings[source])):
        found = findings[code]
        counts[code]["candidate_new_slots"] = len(found)
        novel = found.keys() - selected
        counts[code]["marginal_new_slots"] = len(novel)
        for slot in sorted(novel):
            observations.extend(found[slot])
        selected.update(novel)
    export("powo_noncommercial", observations, baseline, args.out)
    report = {}
    for code, stats in sorted(counts.items()):
        if code in WFO_DUPLICATES:
            status = "source already available through WFO"
        elif code in VERIFIED:
            status = "CC BY-NC-SA 3.0 source verified for separate supplement"
        elif stats["compatible_types"] == 0:
            status = "no compatible morphology types in cached rows"
        else:
            status = "source-specific redistribution permission unverified in cache"
        report[code] = {"status": status, **stats}
    (args.out / "powo_contributor_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--input", type=Path, default=Path("data/bulk_inputs/powo_descriptions.csv"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk/noncommercial"))
    args = parser.parse_args()
    names = set(read_master(args.master))
    filled = {row["scientific_name"]: {f: True for f in FIELDS if row[f] is not None} for row in jsonl(args.baseline)}
    for row in jsonl(args.out / "wfo_noncommercial_morphology_targets.jsonl"):
        filled[row["scientific_name"]].update({f: True for f in row["field_provenance"]})
    audit(args, names, filled)


if __name__ == "__main__":
    main()
