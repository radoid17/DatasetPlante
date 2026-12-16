"""Import exact species matches from local TRY File Archive and EOL TraitBank files."""

import argparse
import csv
import io
import json
import re
import zipfile
from pathlib import Path

from import_member2_bulk import FIELDS, jsonl
from import_regional_traits import export, species
from member2_normalize import normalize
from process_member2 import read_master


TRY = "https://www.try-db.org/TryWeb/Data.php"
EOL = "https://eol.org/traitbank"
PREDICATES = {
    "FLOPO_0000147": "fruit_color", "FLOPO_0001133": "leaf_length",
    "FLOPO_0004627": "leaf_width", "FLOPO_0007484": "leaf_type",
    "TO_0000492": "leaf_shape", "TO_0000537": "flower_color",
    "TO_0000850": "fruit_type", "TO_0006014": "leaf_arrangement", "growthHabit": "biological_form",
}
UNITS = {"UO_0000016": "mm", "UO_0000015": "cm", "UO_0000008": "m"}
MISSING = {"", "na", "n/a", "unknown", "unclassified", "not applicable", "other", "none"}


CATEGORICAL = "TRY_Categorical_Traits_Lookup_Table_2012_03_17_TestRelease.xlsx"


def try_rows(directory, covered, open_only=False, categorical_only=False):
    archives = sorted(directory.glob("*.zip"))
    if not archives:
        raise FileNotFoundError(f"No TRY archives in {directory}")
    for path in archives:
        with zipfile.ZipFile(path) as archive:
            for member in archive.namelist():
                categorical = (member == CATEGORICAL and path.name.endswith(CATEGORICAL.replace(".xlsx", ".zip")))
                spectrum = path.name.endswith("480_Dataset.zip") and member == "Dataset/Species_mean_traits.xlsx"
                if open_only != (categorical or spectrum) or (categorical_only and not categorical):
                    continue
                if categorical:
                    sheet, key, growth = "Categorical Trait Data", "AccSpeciesName", "PlantGrowthForm"
                    citation = "Kattge et al., TRY Categorical Traits Dataset v1.0, File Archive ID 3; Kattge et al. (2011)"
                    source_url, license_version = TRY + "#3", "3.0"
                elif spectrum:
                    sheet, key, growth = "Species mean traits", "Species name standardized against TPL", "Growth Form"
                    citation = "Díaz et al. (2021), The global spectrum of plant form and function: enhanced species-level trait dataset"
                    source_url, license_version = "https://doi.org/10.1038/s41597-022-01774-9", "4.0"
                else:
                    continue
                with closing_workbook(archive, member) as book:
                    rows = book[sheet].values
                    header = next(rows)
                    for line, values in enumerate(rows, 2):
                        row = dict(zip(header, values))
                        name = row.get(key)
                        if name not in covered or row.get("Taxonomic level", "species") != "species":
                            continue
                        if row.get("Status according to TPL", "accepted") != "accepted":
                            continue
                        for column, field in ((growth, "biological_form"), ("LeafCompoundness", "leaf_type"),
                                              ("LeafType" if sheet == "Categorical Trait Data" else "Leaf type", "leaf_type")):
                            raw = row.get(column)
                            if field in covered[name] or not isinstance(raw, str) or raw.strip().casefold() in MISSING:
                                continue
                            for value in normalize(field, raw)[0]:
                                yield name, field, value, {
                                    "source_url": source_url, "attribution": citation, "archive": path.name,
                                    "member": member, "worksheet": sheet, "record_line": line,
                                    "source_column": column, "original_value": raw,
                                    "source_scientific_name": name, "evidence_type": "extracted",
                                    "license": f"https://creativecommons.org/licenses/by/{license_version}/",
                                    "license_source": source_url, "license_status": "verified CC BY",
                                    "original_source": row.get(column + "Source"),
                                }


def closing_workbook(archive, member):
    from contextlib import closing
    from openpyxl import load_workbook

    return closing(load_workbook(io.BytesIO(archive.read(member)), read_only=True, data_only=True))


def records(archive, member):
    with archive.open(f"trait_bank/{member}.csv") as stream:
        yield from csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""))


def eol_claims(path, covered, licenses, limit=None):
    from itertools import islice

    with zipfile.ZipFile(path) as archive:
        terms = {r["uri"]: r["name"] for r in records(archive, "terms")}
        pages = {r["page_id"]: r["canonical"] for r in records(archive, "pages")
                 if r["rank"].casefold() == "species" and r["canonical"] in covered}
        for row in islice(records(archive, "traits"), limit):
            name = pages.get(row["page_id"])
            if name is None or species(row["scientific_name"]) != name:
                continue
            predicate = row["predicate"]
            if not predicate.startswith(("http://purl.obolibrary.org/obo/", "http://eol.org/schema/terms/")):
                continue
            field = PREDICATES.get(predicate.rsplit("/", 1)[-1])
            if field is None or field in covered[name]:
                continue
            if re.search(r"\b(?:inferred|predicted|imputed|modelled|modeled)\b", row["method"], re.I):
                continue
            if field in ("leaf_length", "leaf_width"):
                unit = UNITS.get(row["normal_units_uri"].rsplit("/", 1)[-1], row["normal_units"])
                raw = {"value": row["normal_measurement"], "unit": unit,
                       "dimension": "length" if field == "leaf_length" else "width"}
            else:
                raw = terms.get(row["value_uri"]) or row["literal"].strip()
                if (not raw or raw.casefold() in MISSING or len(raw) > 80 or "://" in raw
                        or row["object_page_id"]):
                    continue
            resource = row["resource_id"]
            review = licenses.get(resource, {})
            license_url = review.get("license_url", "")
            match = re.fullmatch(r"https://creativecommons\.org/(licenses/(by|by-sa|by-nc|by-nc-sa)/[34]\.0|publicdomain/zero/1\.0)/?", license_url)
            category = "local"
            if match and review.get("evidence_url") and review.get("attribution"):
                category = "noncommercial" if match[2] in ("by-nc", "by-nc-sa") else "standard"
            for value in normalize(field, raw)[0]:
                yield category, name, field, value, {
                    "source_url": row["source"] or f"https://eol.org/pages/{row['page_id']}",
                    "resource_url": f"https://eol.org/resources/{resource}", "resource_id": resource,
                    "record_id": row["eol_pk"], "source_scientific_name": row["scientific_name"],
                    "predicate": predicate, "value_uri": row["value_uri"], "original_value": raw,
                    "citation": row["citation"], "method": row["method"], "remarks": row["remarks"],
                    "license": license_url if category != "local" else None,
                    "license_source": review.get("evidence_url"), "attribution": review.get("attribution"),
                    "reuse_category": category, "evidence_type": "extracted",
                }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=("try", "eol"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    parser.add_argument("--eol-licenses", type=Path, help="JSON mapping resource IDs to license_url, evidence_url and attribution")
    args = parser.parse_args()
    covered = {name: {} for name in read_master(Path("list.txt"))}
    for row in jsonl(args.baseline):
        name = row["scientific_name"]
        if name in covered:
            covered[name] = {field: True for field in FIELDS if row[field] is not None}
    bulk = Path("data/bulk")
    if args.source == "try":
        export("try_ccby", try_rows(Path("data/raw/try"), covered, open_only=True), covered, bulk)
        export("try_local", try_rows(Path("data/raw/try"), covered), covered, bulk / "restricted", retain_prior=False)
    else:
        licenses = json.loads(args.eol_licenses.read_text(encoding="utf-8-sig")) if args.eol_licenses else {}
        # Spool each reuse category independently without holding the archive in memory.
        from tempfile import TemporaryDirectory
        from contextlib import ExitStack

        with TemporaryDirectory(dir=bulk) as staging:
            paths = {key: Path(staging) / key for key in ("standard", "noncommercial", "local")}
            with ExitStack() as stack:
                streams = {key: stack.enter_context(path.open("w", encoding="utf-8")) for key, path in paths.items()}
                for category, *claim in eol_claims(Path("data/raw/eol/traits_all.zip"), covered, licenses):
                    streams[category].write(json.dumps(claim, ensure_ascii=False) + "\n")
            for category, directory, source in (
                ("standard", bulk, "eol"), ("noncommercial", bulk / "noncommercial", "eol_noncommercial"),
                ("local", bulk / "restricted", "eol_local"),
            ):
                # Reclassify from current license evidence on every successful run.
                export(source, jsonl_claims(paths[category]), covered, directory, retain_prior=False)


def jsonl_claims(path):
    with path.open(encoding="utf-8") as stream:
        yield from map(json.loads, stream)


if __name__ == "__main__":
    main()
