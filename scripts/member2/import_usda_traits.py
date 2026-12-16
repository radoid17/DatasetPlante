"""Import explicit USDA PLANTS foliage and flower colors from the EOL bulk archive."""

import argparse
import csv
import hashlib
import io
import json
import re
import tarfile
from collections import Counter, defaultdict
from pathlib import Path

from import_member2_bulk import COLUMNS, Exports, jsonl
from process_member2 import read_master


ARCHIVE = "https://zenodo.org/records/15576860"
ARCHIVE_MD5 = "48ab6e908418d370f4340fe5a8eeedb6"
TERMS = "https://plants.sc.egov.usda.gov/DocumentLibrary/Pdf/PLANTS_Help_Document.pdf#page=3"
COLORS = {
    "PATO_0000318": "blue", "PATO_0000320": "green", "PATO_0000322": "red",
    "PATO_0000323": "white", "PATO_0000324": "yellow", "PATO_0000951": "purple",
    "PATO_0000952": "brown", "PATO_0000953": "orange", "darkGreen": "dark green",
    "grayGreen": "grey-green", "yellowGreen": "yellow-green", "whiteGrey": "white-grey",
}
FIELDS = {"leaf_color", "flower_color"}


def species_name(row):
    if row["taxonRank"] != "species" or row["taxonomicStatus"] != "valid":
        return None
    name = row["scientificName"]
    matched = re.match(r"^([A-Z][a-z-]+ [a-z][a-z-]+)(?=\s|$)", name)
    if matched and not re.search(r"\s(?:cv\.|[\x22'‘“×]|(?:subsp|var|f)\.)", name, re.I):
        return matched[1]
    return None


def rows(archive, table):
    with archive.extractfile(f"./{table}.tab") as file:
        yield from csv.DictReader(io.TextIOWrapper(file, encoding="utf-8-sig", newline=""), delimiter="\t")


def run(args):
    master = set(read_master(args.master))
    filled = {row["scientific_name"]: {f for f in FIELDS if row[f] is not None} for row in jsonl(args.baseline)}
    with args.archive.open("rb") as file:
        if hashlib.file_digest(file, "md5").hexdigest() != ARCHIVE_MD5:
            raise ValueError(f"Unexpected checksum for {args.archive}")
    output = args.out / "usda_plants_targets"
    prior = output.with_suffix(".jsonl")
    saved = {row["scientific_name"]: row["field_provenance"] for row in jsonl(prior)} if prior.exists() else {}
    found = defaultdict(lambda: defaultdict(dict))
    counts = Counter()
    with tarfile.open(args.archive) as source:
        taxa = {row["taxonID"]: (name, row["scientificName"]) for row in rows(source, "taxon")
                if (name := species_name(row)) in master}
        occurrences = {row["occurrenceID"]: row["taxonID"] for row in rows(source, "occurrence_specific")
                       if row["taxonID"] in taxa and not row["bodyPart"]}
        for row in rows(source, "measurement_or_fact_specific"):
            taxon_id = occurrences.get(row["occurrenceID"])
            if taxon_id is None or row["measurementOfTaxon"] != "true":
                continue
            value = COLORS.get(row["measurementValue"].rsplit("/", 1)[-1])
            if value is None:
                continue
            if row["measurementType"] == "http://purl.obolibrary.org/obo/TO_0000537":
                field = "flower_color"
            elif row["measurementRemarks"].startswith("Source term: Foliage Color."):
                field = "leaf_color"
            else:
                continue
            name, source_name = taxa[taxon_id]
            if field in filled.get(name, ()) or field in saved.get(name, {}):
                continue
            found[name][field].setdefault(value, {
                "value": value, "source_url": f"https://plants.sc.egov.usda.gov/plant-profile/{taxon_id}/characteristics",
                "source_scientific_name": source_name, "archive": ARCHIVE, "archive_source_url": row["source"],
                "measurement_id": row["measurementID"], "occurrence_id": row["occurrenceID"], "usda_symbol": taxon_id,
                "trait_term": row["measurementType"], "value_term": row["measurementValue"],
                "evidence_type": "extracted", "attribution": "USDA NRCS National Plant Data Team, via EOL TraitBank",
                "license": "USDA PLANTS plant data, free for any use", "license_source": TERMS,
            })
    for name, fields in found.items():
        counts.update(fields.keys())
        saved.setdefault(name, {}).update({field: list(values.values()) for field, values in fields.items()})
    with Exports(output) as exports:
        for name, evidence in sorted(saved.items()):
            row = dict.fromkeys(COLUMNS)
            row.update(scientific_name=name, field_provenance=evidence,
                       source_url=sorted({c["source_url"] for claims in evidence.values() for c in claims}))
            for field, claims in evidence.items():
                row[field] = [c["value"] for c in claims]
            exports.emit(row)
    report = {"new_slots": counts.total(), "new_slots_by_field": dict(counts), "archive": ARCHIVE}
    path = args.out / "usda_plants_coverage.json"
    temp = path.with_suffix(".json.part")
    temp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--archive", type=Path, default=Path("data/bulk_inputs/usda_plant_traits.tar.gz"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    run(parser.parse_args())
