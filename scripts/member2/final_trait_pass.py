"""Build gap-only Member 2 supplements from audited, documented observations."""
import argparse
import csv
import hashlib
import io
import json
import re
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from import_member2_bulk import (
    COLUMNS, FIELDS, Exports, aus_observations, clean, dumps, gift_observations, gift_rows,
    jsonl, name_key, nhm_observations, present, read_array, tabular,
)
from member2_normalize import normalize
from process_member2 import read_master

WCVP = "https://doi.org/10.34885/egs6-cp24"
GBIF_PAPER = "https://doi.org/10.5281/zenodo.19130722"
AUS = "https://doi.org/10.5281/zenodo.24543275"
GIFT = "https://gift.uni-goettingen.de/about"
NHM = "https://github.com/NaturalHistoryMuseum/plant-traits/tree/4843c22bb2fc91018d9828dcddebf067c83b1097/output/raw/ocr-traits"
BINOMIAL = re.compile(r"[^\W\d_]+ [^\W\d_]+(?:-[^\W\d_]+)*\Z")
AUS_TRAITS = {"leaf_surface_colour": "leaf_color", "stem_branching_form": "stem_type",
              "stem_base_form": "stem_type", "perianth_colour": "flower_color"}
GIFT_TRAITS = {"4.11.1": "leaf_shape", "2.1.1": "biological_form", "2.3.1": "biological_form"}
GIFT_LEAF = set(("linear trilobate palmate linear-lanceolate elliptic cordate lanceolate rhomboid "
                 "ovate oblong oval ovate-lanceolate spatulate hastate obcordate fishtail obovate "
                 "oblanceolate elliptic-lanceolate orbicular deltoid cordate-lanceolate falcate "
                 "pinnatifid quinquilobate runcinate tulip-shaped").split())
GBIF_COLORS = set("black blue brown gray grey green orange pink purple red white yellow".split())


def wcvp_index(cache, names):
    accepted = {}
    seen = defaultdict(set)
    relations = {}
    homotypic = {}
    id_by_name = {}
    with zipfile.ZipFile(cache / "wcvp.zip") as archive, io.TextIOWrapper(
            archive.open("wcvp_names.csv"), encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file, delimiter="|"):
            name = row["taxon_name"]
            if (row["taxon_rank"] != "Species" or not BINOMIAL.fullmatch(name)
                    or any(row[k] for k in ("genus_hybrid", "species_hybrid", "hybrid_formula"))):
                continue
            status = row["taxon_status"]
            id_ = row["plant_name_id"]
            if status == "Accepted":
                accepted[id_] = (name, row["lifeform_description"], row["ipni_id"])
            if status in ("Accepted", "Synonym"):
                destination = id_ if status == "Accepted" else row["accepted_plant_name_id"]
                if destination:
                    prior = id_by_name.setdefault(name, destination)
                    if prior != destination:
                        id_by_name[name] = ""
            if status == "Synonym" and row["homotypic_synonym"].upper() in ("T", "TRUE", "Y"):
                homotypic[name, row["accepted_plant_name_id"]] = (id_, row["ipni_id"])
            if name in names and status in ("Accepted", "Synonym"):
                target = id_ if status == "Accepted" else row["accepted_plant_name_id"]
                if target:
                    seen[name].add(target)
                    relations[name, target] = (id_, row["ipni_id"])
    names_for_id = defaultdict(list)
    canonical_counts = Counter(name for name, _, _ in accepted.values())
    for name, ids in seen.items():
        if (len(ids) == 1 and (target := next(iter(ids))) in accepted
                and canonical_counts[accepted[target][0]] == 1):
            names_for_id[target].append(name)
    verified_external = defaultdict(list)
    for (name, target), line in homotypic.items():
        if name not in names and target in names_for_id and id_by_name.get(name) == target:
            verified_external[target].append(name)
            relations[name, target] = line
    return accepted, names_for_id, relations, verified_external, sum(len(ids) > 1 for ids in seen.values())


def exported_claims(path, source):
    for row in jsonl(path):
        name = row["scientific_name"]
        for field, claims in (row.get("field_provenance") or {}).items():
            for proof in claims:
                yield name, field, proof["value"], dict(proof, dataset_source=source)


def nhm_claims(cache, names):
    from download_member2_bulk import NHM_FILES
    for filename in NHM_FILES:
        with tabular(cache / f"nhm_{filename}", required=("taxon", "petal colour", "corolla colour")) as table:
            for row in table:
                name = row["taxon"]
                if name not in names:
                    continue
                for part in ("petal", "corolla"):
                    trait = part + " colour"
                    for color in (row.get(trait) or "").split(","):
                        if color := clean(color):
                            if not re.fullmatch(r"[a-z][a-z /-]{1,34}", color, re.I):
                                continue
                            yield name, "flower_color", {"part": part, "color": color}, {
                                "dataset_source": "nhm", "evidence_type": "extracted", "source_trait": trait,
                                "source_url": row.get("bhl") or NHM + "/" + filename,
                                "taxonomy_reference": row.get("wfo"), "table": filename,
                                "row": table.line_num, "source_record_id": row.get("source_id"),
                            }


def aus_claims(cache, names):
    with zipfile.ZipFile(cache / "austraits-8.0.0.zip") as archive, io.TextIOWrapper(
            archive.open("austraits-8.0.0/traits.csv"), encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            trait, name = row["trait_name"], row["taxon_name"]
            if trait not in AUS_TRAITS or name not in names or row["basis_of_value"] not in ("measurement", "expert_score"):
                continue
            if value := clean(row["value"]):
                yield name, AUS_TRAITS[trait], {"part": "perianth", "color": value} if trait == "perianth_colour" else value, {
                    "dataset_source": "austraits", "evidence_type": (
                        "measured" if row["basis_of_value"] == "measurement" else "expert_scored"),
                    "source_url": AUS, "source_trait": trait, "dataset_id": row["dataset_id"],
                    "source_id": row["source_id"], "observation_id": row["observation_id"],
                    "basis_of_record": row["basis_of_record"], "original_name": row["original_name"],
                }


def gift_claims(cache, names):
    refs = {str(r["ref_ID"]): r for r in read_array(cache / "gift_references.json")}
    species = {r["work_ID"]: r["work_species"] for r in gift_rows(cache, "species") if r["work_species"] in names}
    for trait, field in GIFT_TRAITS.items():
        for row in gift_rows(cache, trait):
            name = species.get(row["work_ID"])
            value = clean(row["trait_value"])
            if not name or not value or value == "variable" or (trait == "4.11.1" and value not in GIFT_LEAF):
                continue
            ids = [r.strip() for r in (row.get("references") or "").split(",") if r.strip()]
            if not ids or any(r not in refs or str(refs[r].get("restricted")) != "0" for r in ids):
                continue
            yield name, field, value, {"dataset_source": "gift", "source_url": GIFT, "api_version": "2.0",
                                       "source_trait": trait, "work_id": row["work_ID"],
                                       "evidence_type": "aggregated_unspecified",
                                       "derivation": "may_include_inferred", "agreement": row.get("agreement"),
                                       "references": {i: refs[i]["ref_long"] for i in ids}}


def wcvp_claims(accepted, groups):
    for id_, names in groups.items():
        actual, form, ipni = accepted[id_]
        if actual in names and clean(form):
            yield actual, "biological_form", form, {
                "dataset_source": "wcvp", "source_url": WCVP, "license": "CC BY 3.0",
                "evidence_type": "checklist_descriptor", "source_trait": "lifeform_description",
                "accepted_name": actual, "accepted_id": id_, "ipni_id": ipni,
            }


def gbif_claims(cache, names, covered):
    path = cache / "gbif_paper_flower_occurrences.csv"
    manifest = json.loads((cache / "gbif_paper_record.json").read_text(encoding="utf-8"))
    item = next(f for f in manifest["files"] if f["key"] == "Occurrence-level_dataset_of_FC_for_GBIF.csv")
    with path.open("rb") as file:
        if "md5:" + hashlib.file_digest(file, "md5").hexdigest() != item["checksum"]:
            raise ValueError(f"Incomplete or changed GBIF paper archive: {path}")
    if manifest["metadata"]["license"]["id"] != "cc-by-4.0":
        raise ValueError("GBIF paper archive has a different license")
    reports = defaultdict(lambda: defaultdict(set))
    needed = {name for name in names if "flower_color" not in covered[name]}
    with tabular(path, required=("gbifID", "original_taxon_name", "standard_taxon_name",
                                 "extracted_text_of_FC", "FC_std")) as table:
        for row in table:
            original = row["original_taxon_name"]
            if original not in needed or original != row["standard_taxon_name"]:
                continue
            phrase = row["extracted_text_of_FC"] or ""
            if not re.search(r"\b(?:flowers?|fleurs?|flor(?:es)?|blüten?)\b|花", phrase, re.I):
                continue
            if re.search(r"\b(?:corolla|corola|petals?|pétalas?|sepals?|sépalas?|perianth|calyx|bracts?)\b", phrase, re.I):
                continue
            color = (row["FC_std"] or "").strip().casefold()
            id_ = (row["gbifID"] or "").strip()
            if color in GBIF_COLORS and id_.isdigit():
                # Gray/grey are the same class. Keep two independent traceable records.
                ids = reports[original]["grey" if color == "gray" else color]
                if len(ids) < 2:
                    ids.add(id_)
    for name, colors in reports.items():
        if len(colors) == 1:
            color, ids = next(iter(colors.items()))
            if len(ids) == 2:
                yield name, "flower_color", color, {
                    "dataset_source": "gbif_paper", "evidence_type": "extracted",
                    "source_url": GBIF_PAPER, "source_trait": "FC_std",
                    "citation": "Katori and Oguro (2026), DOI 10.1002/aps3.70083",
                    "license": "CC BY 4.0", "occurrence_ids": sorted(ids),
                    "occurrence_urls": [f"https://www.gbif.org/occurrence/{x}" for x in sorted(ids)],
                    "filter": "full species names equal; explicit flower term; two concordant occurrence IDs",
                }


def baseline(path, names, donors):
    covered = {name: set() for name in names}
    origin = {}
    for row in jsonl(path):
        name = row["scientific_name"]
        if name not in covered:
            continue
        p = row.get("field_provenance") or {}
        slots = {f for f in FIELDS if present(row.get(f))
                 and any(x.get("source") != "final_pass" for x in p.get(f, []))}
        covered[name] = slots
        if name in donors:
            origin[name] = {}
            for field in slots:
                evidence = [x for x in p[field] if x["source"] != "final_pass"]
                if field == "toxicity":
                    continue
                normalized = [value for e in evidence for value in (e.get("normalized_values") or [])]
                if normalized:
                    origin[name][field] = (normalized, evidence)
    return covered, origin


def external_donors(cache, accepted, groups, names, registered_aliases):
    outside = {accepted[id_][0] for id_ in groups if accepted[id_][0] not in names}
    outside.update(name for aliases in registered_aliases.values() for name in aliases)
    aliases = {name_key(name): name for name in outside}
    observations = defaultdict(lambda: defaultdict(dict))
    for data_source, reader in (("nhm", nhm_observations), ("austraits", aus_observations)):
        for key, field, value, proof in reader(cache, aliases):
            if proof.get("evidence_type") == "inferred":
                continue
            observations[aliases[key]][field].setdefault(dumps(value), dict(proof, dataset_source=data_source,
                                                                           value=value))
    refs = {str(r["ref_ID"]): r for r in read_array(cache / "gift_references.json")}
    for key, field, value, proof in gift_observations(cache, aliases, refs):
            observations[aliases[key]][field].setdefault(
                dumps(value), dict(proof, dataset_source="gift", source_url=GIFT, value=value))
    return observations


def synonyms(accepted, groups, relations, origin, extras, covered, outside, registered_aliases):
    for id_, names in groups.items():
        canonical = accepted[id_][0]
        donors = set(names) | {canonical}
        donors.update(name for name in registered_aliases.get(id_, ()) if name in outside)
        if len(donors) < 2:
            continue
        for receiver in names:
            for field in FIELDS:
                if field in covered[receiver] or field == "toxicity":
                    continue
                for donor in sorted(donors - {receiver}, key=lambda n: (n != canonical, n)):
                    fact = origin.get(donor, {}).get(field)
                    external = None
                    if fact:
                        values, evidence = fact
                    elif field in extras.get(donor, {}):
                        claims = extras[donor][field]
                        values, evidence = [c["value"] for c in claims], claims
                    elif field in outside.get(donor, {}):
                        external = list(outside[donor][field].values())
                        values, evidence = [c["value"] for c in external], external
                    elif donor == canonical and field == "biological_form" and clean(accepted[id_][1]):
                        values = [accepted[id_][1]]
                        evidence = [{"dataset_source": "wcvp", "source_url": WCVP,
                                     "source_trait": "lifeform_description"}]
                    else:
                        continue
                    source_chain = [{"source": e.get("source") or e.get("dataset_source"),
                                     "source_url": e.get("source_url")} for e in evidence]
                    for item in values if isinstance(values, list) else [values]:
                        yield receiver, field, item, {
                            "dataset_source": "wcvp_synonyms", "evidence_type": "documented_taxonomic_match",
                            "source_url": WCVP, "license": "CC BY 3.0", "donor_scientific_name": donor,
                            "origin_records": source_chain, "accepted_name": canonical, "accepted_id": id_,
                            "receiver_name_id": relations[receiver, id_][0],
                            "donor_name_id": id_ if donor == canonical else relations[donor, id_][0],
                            **({"external_donor_evidence": [c for c in external if c["value"] == item]} if external else {}),
                        }
                    break


def run(args):
    names = read_master(args.master)
    registered = set(names)
    accepted, groups, relations, registered_aliases, ambiguous = wcvp_index(args.cache, registered)
    donors = {name for aliases in groups.values() if len(aliases) > 1 for name in aliases}
    covered, origin = baseline(args.baseline, names, donors)
    slots = sum(map(len, covered.values()))
    species = sum(bool(v) for v in covered.values())
    start = {"slots": slots, "species": species}
    additions = defaultdict(dict)
    stages = []
    args.out.mkdir(parents=True, exist_ok=True)

    def stage(label, claims):
        nonlocal slots, species
        seen = defaultdict(lambda: defaultdict(dict))
        for name, field, value, proof in claims:
            if name not in covered or field in covered[name]:
                continue
            standardized, _ = normalize(field, value)
            if not standardized:
                continue
            for final_value in standardized:
                seen[name][field].setdefault(dumps(final_value), dict(proof, value=final_value))
        counts = Counter()
        new_species = 0
        for name, fields in seen.items():
            new_species += not bool(covered[name])
            covered[name].update(fields)
            counts.update(fields.keys())
            additions[name].update({k: list(v.values()) for k, v in fields.items()})
        stages.append({"improvement": label, "slots_before": slots, "slots_after": slots + counts.total(),
                       "species_before": species, "species_after": species + new_species,
                       "new_slots": counts.total(), "new_species": new_species, "new_slots_by_field": dict(counts)})
        slots += counts.total()
        species += new_species
        print(f"{label}: +{counts.total():,} slots, +{new_species:,} covered species", flush=True)

    stage("Flore extraction rules", exported_claims(args.flore, "flore"))
    stage("NHM explicitly scoped floral colors", nhm_claims(args.cache, registered))
    stage("AusTraits leaf color and stem forms", aus_claims(args.cache, registered))
    stage("GIFT leaf form and life history", gift_claims(args.cache, registered))
    stage("WCVP published life form", wcvp_claims(accepted, groups))
    stage("GBIF documented flower colors", gbif_claims(args.cache, registered, covered))
    outside = external_donors(args.cache, accepted, groups, registered, registered_aliases)
    stage("WCVP verified species synonyms",
          synonyms(accepted, groups, relations, origin, additions, covered, outside, registered_aliases))

    with Exports(args.out / "final_pass_targets") as exports:
        for name in names:
            if name not in additions:
                continue
            provenance = additions[name]
            row = dict.fromkeys(COLUMNS)
            row.update(scientific_name=name, field_provenance=provenance,
                       source_url=sorted({c["source_url"] for claims in provenance.values() for c in claims
                                          if c.get("source_url")}))
            for field, claims in provenance.items():
                row[field] = [claim["value"] for claim in claims]
            exports.emit(row)
    report = {"baseline": start, "final": {"slots": slots, "species": species},
              "total_team_keys": len(names), "ambiguous_wcvp_names_skipped": ambiguous,
              "verified_multi_name_species_groups": sum(len(a) > 1 for a in groups.values()),
              "verified_homotypic_donor_names": sum(map(len, registered_aliases.values())),
              "verified_outside_donors_with_traits": len(outside),
              "stages": stages}
    (args.out / "final_pass_coverage.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk"))
    parser.add_argument("--flore", type=Path, default=Path("data/bulk_inputs/flore_audit/flore_targets.jsonl"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    run(parser.parse_args())


if __name__ == "__main__":
    main()
