"""Extract documented morphology from local Wikipedia dumps and reviewed Plazi archives."""

import argparse
import bz2
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import quote

from import_flore import DESCRIPTION, attributes
from import_member2_bulk import FIELDS, jsonl
from import_regional_traits import export, species
from import_wfo_morphology import archive_rows, morphology
from member2_normalize import normalize
from process_member2 import read_master


def articles(path):
    with (bz2.open if path.suffix == ".bz2" else open)(path, "rb") as stream:
        events = iter(ET.iterparse(stream, events=("start", "end")))
        _, root = next(events)
        for event, elem in events:
            if event == "end" and elem.tag.rsplit("}", 1)[-1] == "page":
                revision = elem.find("{*}revision")
                if revision is not None and elem.find("{*}redirect") is None:
                    yield elem.findtext("{*}title"), revision.findtext("{*}id"), revision.findtext("{*}text") or ""
                root.remove(elem)


def wikipedia(paths, covered):
    for path in paths:
        yield from wikipedia_claims(articles(path), covered, path.name)


def wikipedia_claims(pages, covered, archive=None):
    for name, revision, body in pages:
        if name not in covered or not revision or not re.search(
                r"\{\{\s*(?:Speciesbox|Automatic taxobox|Taxobox)\b", body, re.I):
            continue
        description = False
        for line, block in enumerate(body.splitlines(), 1):
            if block.startswith("=="):
                description = bool(DESCRIPTION.fullmatch(block.strip()))
                continue
            if not description or block.lstrip().startswith(("*", "#", ":", "|", "{", "[")):
                continue
            block = re.sub(r"<ref\b[^>]*(?:/>|>.*?</ref>)", "", block, flags=re.I)
            block = re.sub(r"\[\[(?:[^\[\]|]+\|)?([^\[\]|]+)\]\]", r"\1", block)
            if re.search(r"[{}\[\]<>]", block):
                continue
            for field, raw in attributes(block, name):
                if field not in covered[name]:
                    for value in normalize(field, raw)[0]:
                        yield name, field, value, {
                            "source_url": f"https://en.wikipedia.org/wiki/{quote(name.replace(' ', '_'))}?oldid={revision}",
                            "attribution": "English Wikipedia contributors", "license": "https://creativecommons.org/licenses/by-sa/4.0/",
                            "archive": archive, "revision_id": revision, "section": "Description", "source_line": line,
                            "documented_value": raw, "evidence_type": "extracted",
                        }

def plazi(directory, manifest, covered):
    for filename, review in sorted(manifest.items()):
        if Path(filename).name != filename or not re.fullmatch(
                r"https://creativecommons\.org/(?:publicdomain/zero/1\.0|licenses/by(?:-sa)?/[34]\.0)/?",
                review["license_url"]):
            raise ValueError(f"Expected a reviewed, openly licensed Plazi article archive: {filename}")
        if not review.get("evidence_url") or not review.get("attribution"):
            raise ValueError(f"Missing original article attribution or license evidence: {filename}")
        with zipfile.ZipFile(directory / filename) as archive:
            taxa = {}
            for _, _, row in archive_rows(archive, "Taxon"):
                name = species(row.get("scientificName", ""))
                identifier = row.get("taxonID", "")
                if (name in covered and identifier.endswith(".taxon") and row.get("taxonRank", "").lower() == "species"
                        and row.get("taxonomicStatus", "").lower() in ("", "accepted", "valid")):
                    taxa[identifier] = name
            for member, line, row in archive_rows(archive, "Description"):
                identifier = row.get("taxonID")
                name = taxa.get(identifier)
                if name is None or row.get("type", "").lower() not in ("description", "morphology"):
                    continue
                language = row.get("language", "").lower()
                if language not in ("", "en", "english", "eng"):
                    continue
                for field, raw in morphology(row.get("description", ""), name, "en"):
                    if field not in covered[name]:
                        for value in normalize(field, raw)[0]:
                            yield name, field, value, {
                                "source_url": "https://treatment.plazi.org/id/" + identifier.removesuffix(".taxon"),
                                "license": review["license_url"], "license_source": review["evidence_url"],
                                "attribution": review["attribution"], "archive": filename, "archive_member": member,
                                "archive_record": line, "documented_value": raw, "evidence_type": "extracted",
                            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wiki", nargs="+", type=Path)
    parser.add_argument("--plazi", type=Path, help="Local directory with reviewed_licenses.json and article DwCA ZIPs")
    parser.add_argument("--team-list", type=Path, help="Import only exact names shared with this teammate list")
    args = parser.parse_args()
    if not (args.wiki or args.plazi):
        parser.error("Provide --wiki, --plazi or both")
    names = set(read_master(Path("list.txt")))
    if args.team_list:
        names.intersection_update(read_master(args.team_list))
    covered = dict.fromkeys(names, {})
    for row in jsonl(Path("data/member2_final/member2_unified.jsonl")):
        if row["scientific_name"] in names:
            covered[row["scientific_name"]] = {f: True for f in FIELDS if row[f] is not None}
    out = Path("data/bulk")
    if args.wiki:
        export("wikipedia", wikipedia(args.wiki, covered), covered, out)
    if args.plazi:
        manifest = json.loads((args.plazi / "reviewed_licenses.json").read_text(encoding="utf-8-sig"))
        export("plazi", plazi(args.plazi, manifest, covered), covered, out)


if __name__ == "__main__":
    main()
