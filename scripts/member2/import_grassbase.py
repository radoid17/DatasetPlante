"""Import explicit GrassBase character states and measurements for team species."""

import argparse
import csv
import hashlib
import re
from pathlib import Path

from import_member2_bulk import jsonl
from import_regional_traits import export, species
from member2_normalize import normalize
from process_member2 import read_master


URL = "https://zenodo.org/records/22302582"
CHECKSUMS = {
    "complete": "2c1900fa71f4244d0c0444e45451bcaf", "species": "41473452c5b65faed6fe9b36149a7cc8",
    "characters": "795a2eade29764067c8fa3aa67a153c4", "character_states": "05c873c87980f23e7b726577d930ee2e",
}
TRAITS = {
    "plantDuration": "biological_form", "culms_habit": "stem_type", "culms_consistency": "stem_type",
    "culmInternodes_colour": "stem_color", "culmNodes_colour": "stem_color",
    "leafBlades_outline": "leaf_shape", "leafBlades_colour": "leaf_color",
    "leafBladeSurface_indumentum": "leaf_hairs", "leafBladeMargins_hairiness": "leaf_hairs",
    "leafBladeMargins_indentation": "leaf_margin", "leafBladeMargins_roughness": "leaf_margin",
    "leafBlades_length": "leaf_length", "leafBlades_width": "leaf_width",
    "caryopsis_colour": "fruit_color", "caryopsis_outline": "fruit_type",
}
DIMENSIONS = {"leafBlades_length": ("cm", "long"), "leafBlades_width": ("mm", "wide")}
DOCUMENTED_NUMBER = re.compile(r"(?:\(\d+(?:\.\d+)?-\)\s*)?(\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?)(?:\s*\(-\d+(?:\.\d+)?\))?")


def files(cache):
    results = {}
    for key, expected in CHECKSUMS.items():
        path = cache / f"grassbase_{key}.tsv"
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "md5").hexdigest() != expected:
                raise ValueError(f"GrassBase checksum mismatch: {path}")
        results[key] = path
    return results


def metadata(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream, delimiter="\t")


def explicit_values(key, raw, states):
    if "<i>" in raw:
        return
    if key in DIMENSIONS:
        number = DOCUMENTED_NUMBER.fullmatch(raw.strip())
        if number:
            yield " ".join((number[1], *DIMENSIONS[key]))
        return
    for token in re.split(r"[/&]", raw):
        state = states.get((key, token.strip()))
        if state is None:
            continue
        if key == "caryopsis_outline":
            # The explicit outline state is attached to a structure identified as a caryopsis.
            yield "caryopsis"
        elif key == "leafBladeMargins_hairiness" and state.startswith("tuberculate <without hair>"):
            continue
        else:
            yield re.sub(r"\s*<+[^<>]+>+", "", state).strip()


def observations(paths, names, baseline):
    taxa = {row["speciesGrassBase"]: row for row in metadata(paths["species"])
            if row["scientificName"] in names and species(row["scientificName"]) == row["scientificName"]
            and species(row["speciesGrassBase"]) == row["speciesGrassBase"]
            and re.fullmatch(r"wfo-\d{10}", row["worldFloraOnlineID"])}
    states = {(row["characterName"], row["stateNo"]): row["stateDescription"]
              for row in metadata(paths["character_states"])}
    chars = {row["characterName"]: row for row in metadata(paths["characters"])}
    with paths["complete"].open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, delimiter="\t")
        # R writes row names without a heading in this tabular release.
        header = ["speciesGrassBase", *next(rows)]
        indices = {key: header.index(key) for key in TRAITS}
        literature_index = header.index("sourceAndYearOfCodingOrRevision")
        for line, row in enumerate(rows, 2):
            if len(row) != len(header):
                raise ValueError(f"Unexpected GrassBase row width on line {line}")
            taxon = taxa.get(row[0])
            if taxon is None:
                continue
            name, wfo_id = taxon["scientificName"], taxon["worldFloraOnlineID"]
            for key, field in TRAITS.items():
                if baseline.get(name, {}).get(field) is not None:
                    continue
                raw = row[indices[key]]
                for value in explicit_values(key, raw, states):
                    normalized, _ = normalize(field, value)
                    for item in normalized:
                        yield name, field, item, {
                            "source_url": URL, "license": "https://creativecommons.org/licenses/by/4.0/",
                            "attribution": "Royal Botanic Gardens, Kew; Vorontsova et al., GrassBase v2, 2026",
                            "record_line": line, "trait": key, "trait_definition": chars[key]["characterOriginalDescription"],
                            "original_value": raw, "source_scientific_name": row[0],
                            "accepted_scientific_name": name, "wfo_taxon_url": f"https://www.worldfloraonline.org/taxon/{wfo_id}",
                            "taxonomic_match": "exact" if row[0] == name else "published accepted-name mapping",
                            "literature_source": row[literature_index] if row[literature_index] not in ("", "NA") else None,
                            "evidence_type": "extracted",
                        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk"))
    args = parser.parse_args()
    names = set(read_master(args.master))
    fields = set(TRAITS.values())
    covered = {row["scientific_name"]: {f: True for f in fields if row[f] is not None} for row in jsonl(args.baseline)}
    export("grassbase", observations(files(args.cache), names, covered), covered, args.out)


if __name__ == "__main__":
    main()
