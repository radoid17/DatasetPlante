"""Import bulk plant traits with explicit field mappings and source evidence."""
import argparse
import csv
import io
import json
import re
import sys
import unicodedata
import zipfile
from collections import Counter, defaultdict
from contextlib import contextmanager, ExitStack
from pathlib import Path
from urllib.parse import urlencode

from download_member2_bulk import GIFT_API, GIFT_IDS, NHM_DIR, NHM_FILES, read_array

FIELDS = """biological_form leaf_color leaf_shape leaf_type leaf_margin leaf_arrangement
leaf_length leaf_width leaf_hairs leaf_scent stem_type stem_color thorns_or_prickles
flower_color flower_shape flower_size flower_scent fruit_type fruit_color toxicity""".split()
COLUMNS = ["scientific_name", "common_name_en", *FIELDS, "source_url", "field_provenance"]
COLLECTORS = {"nc_state": "targets.jsonl", "rhs": "rhs_targets.jsonl", "trefle": "trefle_targets.jsonl"}
SOURCE_URL = {
    "nhm": "https://github.com/NaturalHistoryMuseum/plant-traits",
    "austraits": "https://doi.org/10.5281/zenodo.24543275",
    "gift": "https://gift.uni-goettingen.de/about",
    "try": "https://www.try-db.org/TryWeb/DataUsePolicy.php",
}
GIFT_FIELDS = {
    "1.2.1": ("biological_form", "growth_form_coarse", None),
    "1.2.2": ("biological_form", "growth_form_detailed", None),
    "3.16.1": ("fruit_type", None, None),
    "4.12.1": ("leaf_margin", None, None),
    "4.13.1": ("thorns_or_prickles", "leaf_spines", None),
    "4.14.1": ("thorns_or_prickles", "leaf_thorns", None),
    **{f"4.{axis}.{variant}": (field, kind, "cm")
       for axis, field in ((6, "leaf_length"), (7, "leaf_width"))
       for variant, kind in ((1, "min"), (2, "max"), (3, "mean"))},
}
AUS_FIELDS = {
    "plant_growth_form": "biological_form", "life_history": "biological_form",
    "leaf_colour": "leaf_color", "leaf_shape": "leaf_shape", "leaf_margin": "leaf_margin",
    "leaf_compoundness": "leaf_type", "leaf_type": "leaf_type", "leaf_arrangement": "leaf_arrangement",
    "leaf_length": "leaf_length", "leaf_width": "leaf_width",
    "leaf_hairs_adult_leaves": "leaf_hairs", "plant_spinescence": "thorns_or_prickles",
    "stem_growth_habit": "stem_type", "stem_colour": "stem_color",
    "flower_colour": "flower_color", "flower_diameter": "flower_size", "flower_length": "flower_size",
    "flower_scent_production": "flower_scent", "fruit_type": "fruit_type", "fruit_colour": "fruit_color",
}
NHM_FIELDS = {
    "life form": "biological_form", "habit": "biological_form", "leaf arrangement": "leaf_arrangement",
    "leaf architecture": "leaf_type", "leaf shape": "leaf_shape", "leaf margin": "leaf_margin",
    "spinescence": "thorns_or_prickles", "flower shape": "flower_shape", "flower colour": "flower_color",
    "fruit type": "fruit_type", "fruit colour": "fruit_color",
    **{f"leaf {bound}. {axis} [cm]": f"leaf_{axis}" for bound in ("min", "max")
       for axis in ("length", "width")},
}
TRY_FIELDS = {
    "plant growth form": "biological_form", "plant life form sensu raunkiaer": "biological_form",
    "plant life form (raunkiaer life form)": "biological_form",
    "leaf color": "leaf_color", "leaf colour": "leaf_color", "leaf shape": "leaf_shape", "leaf type": "leaf_type",
    "leaf compoundness": "leaf_type", "leaf margin type": "leaf_margin", "leaf margin": "leaf_margin",
    "leaf indumentum": "leaf_hairs", "leaf phyllotaxis": "leaf_arrangement",
    "leaf distribution arrangement type": "leaf_arrangement", "leaf length": "leaf_length",
    "leaf distribution along the shoot axis (arrangement type)": "leaf_arrangement",
    "leaf length excluding petiole (leaf lamina length)": "leaf_length",
    "leaf width": "leaf_width", "flower color": "flower_color", "flower colour": "flower_color",
    "flower length": "flower_size", "flower diameter": "flower_size", "flower scent": "flower_scent",
    "fruit type": "fruit_type", "fruit color": "fruit_color", "fruit colour": "fruit_color",
}


def name_key(name):
    name = " ".join(unicodedata.normalize("NFC", name).split()).casefold()
    return re.sub(r" (?:x |×\s*)", " × ", name)


def master_names(path):
    names = defaultdict(list)
    for name in dict.fromkeys(path.read_text(encoding="utf-8-sig").splitlines()):
        if name.strip():
            names[name_key(name)].append(name)
    if not names:
        raise ValueError(f"No team names in {path}")
    return names


def present(value):
    return value not in (None, "", [], {})


def clean(value):
    value = str(value).strip() if value is not None else ""
    return value if value.casefold() not in ("", "na", "n/a", "nan", "unknown", "null", "not recorded") else None


def number(value, unit, kind, dimensions=None):
    text = clean(value)
    if not text or not unit:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?(?:e[+-]?\d+)?)(?:\s*([a-z]+))?", text, re.I)
    if not match or (match[2] and match[2].lower() != unit.lower()):
        return None
    n = float(match[1])
    if not 0 < n < float("inf"):
        return None
    result = {"value": n, "unit": unit}
    if kind:
        result["statistic"] = kind
    if dimensions:
        result["dimension"] = dimensions
    return result


@contextmanager
def tabular(path, *, delimiter=",", encoding="utf-8-sig", required=()):
    with path.open(encoding=encoding, newline="") as file:
        reader = csv.DictReader(file, delimiter=delimiter)
        require_columns(reader, required, path.name)
        yield reader


def require_columns(reader, required, label):
    missing = set(required) - set(reader.fieldnames or ())
    if missing:
        raise ValueError(f"{label} missing required columns: {', '.join(sorted(missing))}")


def compact(**items):
    return {key: value for key, value in items.items() if present(value)}


def nhm_observations(cache, master):
    for filename in NHM_FILES:
        path = cache / f"nhm_{filename}"
        with tabular(path, required=("taxon", "source", *NHM_FIELDS)) as reader:
            for row in reader:
                name = row["taxon"]
                key = name_key(name)
                if key not in master:
                    continue
                context = compact(source_trait_dataset=row["source"], source_record_id=row.get("source_id"),
                                  primary_url=row.get("bhl"), taxon_reference=row.get("wfo"),
                                  input_url=NHM_DIR + filename, row=reader.line_num)
                for trait, field in NHM_FIELDS.items():
                    raw = clean(row[trait])
                    if raw is None:
                        continue
                    if field in ("leaf_length", "leaf_width"):
                        value = number(raw, "cm", "min" if " min." in trait else "max")
                        values = [value] if value else []
                    else:
                        values = [s.strip() for s in raw.split(",") if clean(s)]
                        if trait == "leaf architecture":
                            values = [s for s in values if re.fullmatch(
                                r"simple|compound|(?:pinnately|palmately) compound|(?:bi|tri)pinnate",
                                s, re.I)]
                        if trait == "habit":
                            values = [s for s in values if re.fullmatch(
                                r"herb|tree|shrub|subshrub|fern|climber(?:/scrambler)?|epiphyte|liana|"
                                r"graminoid|forb|succulent|palm|(?:herb|tree|shrub)/(?:herb|tree|shrub)", s, re.I)]
                    for value in values:
                        yield key, field, value, dict(context, evidence_type="extracted", source_trait=trait,
                                                      source_name=name)


def aus_observations(cache, master):
    archive = cache / "austraits-8.0.0.zip"
    with zipfile.ZipFile(archive) as zip_file:
        member = "austraits-8.0.0/traits.csv"
        with io.TextIOWrapper(zip_file.open(member), encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            require_columns(reader, ("taxon_name", "trait_name", "value", "unit", "basis_of_value",
                                      "dataset_id", "source_id", "observation_id"), member)
            for row in reader:
                trait = row["trait_name"]
                if trait not in AUS_FIELDS:
                    continue
                key = name_key(row["taxon_name"])
                if key not in master:
                    continue
                field = AUS_FIELDS[trait]
                raw = clean(row["value"])
                if raw is None:
                    continue
                basis = row["basis_of_value"]
                evidence = {"measurement": "measured", "model_derived": "inferred",
                            "expert_score": "expert_scored"}.get(basis, "unspecified")
                if field in ("leaf_length", "leaf_width", "flower_size"):
                    dimension = trait.removeprefix("flower_") if field == "flower_size" else None
                    value = number(raw, row["unit"], row.get("value_type"), dimension)
                else:
                    value = raw
                if value is not None:
                    yield key, field, value, compact(
                        evidence_type=evidence, source_trait=trait, source_name=row["taxon_name"],
                        original_name=row.get("original_name"), dataset_id=row["dataset_id"], source_id=row["source_id"],
                        observation_id=row["observation_id"], basis_of_record=row.get("basis_of_record"),
                        basis_of_value=basis, value_type=row.get("value_type"),
                        entity_type=row.get("entity_type"), method_id=row.get("method_id"))


def gift_rows(cache, label):
    limit = 100_000
    seen = set()
    for start in range(0, 10_000_000, limit):
        rows = read_array(cache / f"gift_{label}_{start:07}.json")
        for row in rows:
            work_id = row["work_ID"]
            if work_id in seen:
                raise ValueError(f"Duplicate work_ID across GIFT {label} pages: {work_id}")
            seen.add(work_id)
            yield row
        if len(rows) < limit:
            return
    raise ValueError(f"Unexpected GIFT pagination depth for {label}")


def gift_observations(cache, master, refs):
    id_to_name = {}
    for row in gift_rows(cache, "species"):
        name = row.get("work_species")
        if name and (key := name_key(name)) in master:
            id_to_name[row["work_ID"]] = (key, name)
    for trait in GIFT_IDS:
        field, kind, unit = GIFT_FIELDS[trait]
        for row in gift_rows(cache, trait):
            if row["work_ID"] not in id_to_name:
                continue
            ref_ids = [s.strip() for s in (row.get("references") or "").split(",") if s.strip()]
            if not ref_ids or any(i not in refs or str(refs[i].get("restricted")) != "0" for i in ref_ids):
                continue
            key, name = id_to_name[row["work_ID"]]
            raw = clean(row["trait_value"])
            if raw is None:
                continue
            if unit:
                value = number(raw, unit, kind)
            elif kind in ("leaf_spines", "leaf_thorns"):
                # An explicit absence refers only to the named organ/structure.
                value = {"structure": kind, "reported": raw}
            else:
                value = raw
            if value is not None:
                yield key, field, value, compact(
                    evidence_type="aggregated_unspecified", derivation="may_include_inferred",
                    source_trait=trait, trait_detail=kind, source_name=name, work_id=row["work_ID"],
                    agreement=row.get("agreement"), reference_ids=ref_ids,
                    input_url=GIFT_API + "?" + urlencode({"query": "traits", "traitid": trait}))


@contextmanager
def try_table(path, encoding):
    with ExitStack() as stack:
        if path.suffix.casefold() == ".zip":
            archive = stack.enter_context(zipfile.ZipFile(path))
            members = [name for name in archive.namelist()
                       if Path(name).stem.isdecimal() and Path(name).suffix.lower() in (".txt", ".tsv")]
            if len(members) != 1:
                raise ValueError("Provide the individual TRY request TSV when its zip has multiple data tables")
            table = stack.enter_context(io.TextIOWrapper(archive.open(members[0]), encoding=encoding, newline=""))
        else:
            table = stack.enter_context(path.open(encoding=encoding, newline=""))
        reader = csv.DictReader(table, delimiter="\t")
        require_columns(reader, ("AccSpeciesName", "TraitName", "DatasetID", "OrigValueStr"), path.name)
        yield reader


def try_observations(path, encoding, master):
    with try_table(path, encoding) as reader:
        for row in reader:
            trait = row["TraitName"].strip().casefold()
            species = row["AccSpeciesName"]
            key = name_key(species)
            if (trait not in TRY_FIELDS or key not in master
                    or clean(row.get("OrigObsDataID")) not in (None, "0")):
                continue
            field = TRY_FIELDS[trait]
            kind = clean(row.get("ValueKindName"))
            if field in ("leaf_length", "leaf_width", "flower_size"):
                dimension = trait.removeprefix("flower ") if field == "flower_size" else None
                value = (number(row.get("StdValue"), clean(row.get("StdUnit")), kind, dimension)
                         or number(row["OrigValueStr"], clean(row.get("OrigUnitStr")), kind, dimension))
            else:
                value = clean(row["OrigValueStr"])
            if value is not None:
                evidence = "unspecified"
                if kind and re.search(r"infer|imput|model", kind, re.I):
                    evidence = "inferred"
                elif kind and kind.casefold() == "single measurement":
                    evidence = "measured"
                yield key, field, value, compact(
                    evidence_type=evidence,
                    source_trait=row["TraitName"], source_name=species, dataset_id=row["DatasetID"],
                    dataset=row.get("Dataset"), contributor=" ".join(
                        s for s in (row.get("FirstName"), row.get("LastName")) if s),
                    observation_id=row.get("ObservationID"), data_id=row.get("ObsDataID"),
                    reference=row.get("Reference"), value_kind=kind, use_scope="local_only")


def jsonl(path):
    with path.open(encoding="utf-8-sig") as file:
        for line in file:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                # The last line may be incomplete while an existing collector is writing.
                continue
            if isinstance(row, dict):
                yield row


def baseline(directory, master):
    coverage = defaultdict(set)
    for file in (*COLLECTORS.values(), "plants.jsonl"):
        path = directory / file
        if path.is_file():
            for row in jsonl(path):
                key = name_key(row.get("scientific_name") or "")
                if key in master:
                    coverage[key].update(k for k in FIELDS if present(row.get(k)))
    return coverage


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Exports:
    """Stage outputs so a failed import leaves the prior published files intact."""
    def __init__(self, path, columns=COLUMNS):
        self.path = path
        self.columns = columns

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stack = ExitStack()
        self.csv_path = self.path.with_suffix(".csv.part")
        self.jsonl_path = self.path.with_suffix(".jsonl.part")
        output = self.stack.enter_context(self.csv_path.open("w", encoding="utf-8-sig", newline=""))
        self.lines = self.stack.enter_context(self.jsonl_path.open("w", encoding="utf-8"))
        self.writer = csv.DictWriter(output, self.columns)
        self.writer.writeheader()
        return self

    def emit(self, row):
        self.writer.writerow({k: v if isinstance(v, str) else dumps(v) for k, v in row.items()})
        self.lines.write(dumps(row) + "\n")

    def __exit__(self, kind, value, traceback):
        self.stack.close()
        if kind is None:
            self.csv_path.replace(self.path.with_suffix(".csv"))
            self.jsonl_path.replace(self.path.with_suffix(".jsonl"))


def import_source(source, observations, output, master, covered):
    records = defaultdict(lambda: defaultdict(dict))
    for key, field, value, provenance in observations:
        claim = dict(provenance, value=value)
        records[key][field][dumps(claim)] = claim
    species_count = len(records)
    counts = Counter()
    evidence = Counter()
    gaps = 0
    new = 0
    with Exports(output / f"{source}_targets") as exports:
        for key, names in master.items():
            if key not in records:
                continue
            attributes = records.pop(key)
            gap = attributes.keys() - covered.get(key, set())
            gaps += len(gap)
            new += not covered.get(key)
            counts.update(attributes.keys())
            fields = {}
            provenance = {}
            for field, claims in attributes.items():
                values = {dumps(claim["value"]): claim["value"] for claim in claims.values()}
                fields[field] = list(values.values())
                provenance[field] = list(claims.values())
                evidence.update(claim["evidence_type"] for claim in claims.values())
            for name in names:
                row = dict.fromkeys(COLUMNS)
                row.update(fields, scientific_name=name, source_url=SOURCE_URL[source], field_provenance=provenance)
                exports.emit(row)
    slots = counts.total()
    result = dict(source=source, unique_matched_species=species_count,
                  new_species_vs_collectors=new, additional_attribute_slots_vs_collectors=gaps,
                  populated_slots=slots, per_attribute={field: counts[field] for field in FIELDS},
                  claims_by_evidence=dict(evidence))
    result["completeness_percent"] = round(100 * slots / (len(FIELDS) * species_count), 2) if species_count else 0
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="*", help="nhm, austraits, gift or try")
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk"))
    parser.add_argument("--collectors", type=Path, default=Path("data"))
    parser.add_argument("--try-file", type=Path, help="manually obtained TRY request TXT/TSV or ZIP")
    parser.add_argument("--try-encoding", default="latin-1")
    args = parser.parse_args()
    sources = args.sources or ["nhm", "austraits", "gift"]
    if set(sources) - SOURCE_URL.keys():
        parser.error("sources must be nhm, austraits, gift or try")
    if "try" in sources and args.try_file is None:
        parser.error("try requires a manually obtained --try-file")
    try:
        master = master_names(args.master)
        covered = baseline(args.collectors, master)
        for source in dict.fromkeys(sources):
            if source == "nhm":
                observations = nhm_observations(args.cache, master)
            elif source == "austraits":
                observations = aus_observations(args.cache, master)
            elif source == "gift":
                refs = {str(r["ref_ID"]): r for r in read_array(args.cache / "gift_references.json")}
                observations = gift_observations(args.cache, master, refs)
            else:
                observations = try_observations(args.try_file, args.try_encoding, master)
            output = args.out / "local_only" if source == "try" else args.out
            print(f"Importing {source}...", flush=True)
            result = import_source(source, observations, output, master, covered)
            if source == "gift":
                citations = {key: row["ref_long"] for key, row in refs.items()
                             if str(row.get("restricted")) == "0" and row.get("ref_long")}
                (output / "gift_citations.json").write_text(dumps(citations), encoding="utf-8")
            elif source == "austraits":
                with zipfile.ZipFile(args.cache / "austraits-8.0.0.zip") as archive:
                    bibliography = archive.read("austraits-8.0.0/sources.bib")
                (output / "austraits_sources.bib").write_bytes(bibliography)
            (output / f"{source}_coverage.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
            print(json.dumps(result, indent=2), flush=True)
    except (OSError, ValueError, zipfile.BadZipFile, csv.Error) as exc:
        print(f"Import stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
