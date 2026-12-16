"""Import Agroscope plant-level toxicity and documented PalmTraits morphology."""

import argparse
import csv
import hashlib
import io
import json
import re
import sqlite3
import zipfile
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from import_member2_bulk import COLUMNS, Exports, dumps, jsonl
from import_usda_traits import COLORS
from member2_normalize import normalize
from process_member2 import read_master


TPPT_URL = "https://opendata.swiss/en/dataset/giftpflanzen-phytotoxin-datenbank"
TPPT_TERMS = "https://opendata.swiss/en/terms-of-use#terms_by"
PALM_URL = "https://doi.org/10.5061/dryad.ts45225"
PALM_ARCHIVE = "https://zenodo.org/records/16817406"
PALM_LICENSE = "https://creativecommons.org/publicdomain/zero/1.0/"
PALM_COLORS = {**COLORS, "PATO_0000317": "black", "PATO_0000954": "pink", "PATO_0000950": "grey", "cream": "cream"}
AUDIENCE = {"cat": "cats", "dog": "dogs", "horse": "horses", "horses": "horses"}


def species(supplied):
    match = re.match(r"^([A-Z][a-z-]+ [a-z][a-z-]+)(?=\s|$)", supplied.strip())
    if match and not re.search(r"\b(?:subsp\.|ssp\.|var\.|agg\.|s\.l\.|sensu lato|cv\.)|[×‘“]|\s['\x22]",
                               supplied, re.I):
        return match[1]
    return None


def toxicity_claims(human, animal):
    if human and human.casefold() not in {"unknown", "infested plants only"}:
        yield "human", human, "Human_toxicity"
    if animal:
        named = re.fullmatch(r"(.+) \((cat|dog|horses?)\)", animal, re.I)
        if named:
            yield AUDIENCE[named[2].casefold()], named[1], "Animal_toxicity"
        elif animal.casefold() != "unknown":
            yield "unspecified", f"animal toxicity: {animal}", "Animal_toxicity"


def tppt_rows(path, names, baseline):
    # Only plant-level statements are used. Chemical and modeled toxicity tables are skipped.
    with zipfile.ZipFile(path) as archive, closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(archive.read("tppt-db.db"))
        db.execute("PRAGMA query_only=ON")
        for id_, supplied, part, human, animal in db.execute(
                "SELECT Plant_number, Latin_plant_name, Toxic_plant_part, Human_toxicity, Animal_toxicity "
                "FROM Toxic_plant_species"):
            name = species(supplied)
            if name not in names:
                continue
            audiences = baseline.get(name, {}).get("toxicity") or {}
            for audience, rating, column in toxicity_claims(human, animal):
                if audiences.get(audience):
                    continue
                label = normalize("toxicity", {audience: [rating]})[0].get(audience, [])
                if label:
                    yield name, "toxicity", label[0], {
                        "audience": audience, "source_url": TPPT_URL, "license": TPPT_TERMS,
                        "attribution": "Agroscope, Toxic Plants – Phytotoxin (TPPT) Database, Günthardt et al.",
                        "publication": "https://doi.org/10.1021/acs.jafc.8b01639",
                        "table": "Toxic_plant_species", "record_id": id_, "source_scientific_name": supplied,
                        "reported_toxic_plant_part": part.strip() or None if part else None,
                        "source_column": column, "original_value": human if column == "Human_toxicity" else animal,
                        "evidence_type": "extracted",
                    }


def palm_rows(path, names, baseline):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "md5").hexdigest() != "f7edbb7d59f3083cc3d79634af3c2588":
            raise ValueError(f"PalmTraits archive checksum mismatch: {path}")
    with zipfile.ZipFile(path) as archive, archive.open("measurementsorfacts.tsv") as stream:
        for row in csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig"), delimiter="\t"):
            name = row["occurrenceID"]
            if name not in names or species(name) != name or row["measurementOfTaxon"].casefold() != "true":
                continue
            trait = row["measurementType"].rsplit("/", 1)[-1]
            if trait == "FLOPO_0001133" and row["unit"].endswith("/UO_0000008") and row["statisticalMethod"].endswith("/SIO_001114"):
                field, raw = "leaf_length", {"value": row["measurementValue"], "unit": "m", "dimension": "length",
                                             "statistic": "maximum"}
            elif trait == "FLOPO_0000147":
                field, raw = "fruit_color", PALM_COLORS.get(row["measurementValue"].rsplit("/", 1)[-1])
            else:
                continue
            if raw is None or baseline.get(name, {}).get(field) is not None:
                continue
            values, _ = normalize(field, raw)
            for value in values:
                yield name, field, value, {
                    "source_url": PALM_URL, "archive": PALM_ARCHIVE, "license": PALM_LICENSE,
                    "attribution": "Kissling et al., PalmTraits 1.0, via Encyclopedia of Life",
                    "measurement_id": row["measurementID"], "trait_term": row["measurementType"],
                    "original_value": row["measurementValue"], "original_unit": row["unit"] or None,
                    "source_note": row["measurementRemarks"] or None, "reference_ids": row["referenceID"],
                    "evidence_type": "extracted",
                }


def export(source, observations, baseline, directory, retain_prior=True):
    output = directory / f"{source}_targets"
    prior = output.with_suffix(".jsonl")
    evidence = defaultdict(lambda: defaultdict(dict))
    if retain_prior and prior.exists():
        for row in jsonl(prior):
            for field, claims in row["field_provenance"].items():
                evidence[row["scientific_name"]][field].update({dumps(c): c for c in claims})
    for name, field, value, claim in observations:
        proof = dict(claim, value=value)
        evidence[name][field][dumps(proof)] = proof
    counts = Counter()
    audiences = Counter()
    with Exports(output) as writer:
        for name, fields in evidence.items():
            provenance = {f: list(claims.values()) for f, claims in fields.items()}
            row = dict.fromkeys(COLUMNS)
            row.update(scientific_name=name, field_provenance=provenance,
                       source_url=sorted({c["source_url"] for claims in provenance.values() for c in claims}))
            for field, claims in provenance.items():
                if baseline.get(name, {}).get(field) is None:
                    counts[field] += 1
                if field == "toxicity":
                    grouped = defaultdict(list)
                    for claim in claims:
                        grouped[claim["audience"]].append(claim["value"])
                    audiences.update(k for k in grouped if not (baseline.get(name, {}).get(field) or {}).get(k))
                    row[field] = {k: list(dict.fromkeys(v)) for k, v in grouped.items()}
                else:
                    row[field] = list({dumps(c["value"]): c["value"] for c in claims}.values())
            writer.emit(row)
    stats = {"new_slots": counts.total(), "new_slots_by_field": dict(counts), "new_toxicity_audiences": dict(audiences)}
    (directory / f"{source}_coverage.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    print(source, stats)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk"))
    parser.add_argument("--source", choices=("all", "tppt", "palmtraits"), default="all")
    args = parser.parse_args()
    names = set(read_master(args.master))
    fields = ("toxicity", "leaf_length", "fruit_color")
    baseline = {r["scientific_name"]: {f: r[f] for f in fields if r[f] is not None} for r in jsonl(args.baseline)}
    if args.source in ("all", "tppt"):
        export("tppt", tppt_rows(args.cache / "tppt-db.zip", names, baseline), baseline, args.out)
    if args.source in ("all", "palmtraits"):
        export("palmtraits", palm_rows(args.cache / "palmtraits.zip", names, baseline), baseline, args.out)


if __name__ == "__main__":
    main()
