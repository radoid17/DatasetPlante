"""Rank the closest species to 14 attributes and fill their documented gaps."""

import argparse
import csv
import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from import_member2_bulk import FIELDS, jsonl, present
from import_presentation_descriptions import plazi, wikipedia_claims
from import_regional_traits import export
from import_wfo_morphology import NC_ARCHIVES, RESOURCES, candidates, team_index
from process_member2 import read_master


THRESHOLD = 14
LIMIT = 10_000
BASELINE = Path("data/member2_final/member2_unified.jsonl")


def plan(baseline, master, directory):
    ranked = {}
    for row in jsonl(baseline):
        name = row["scientific_name"]
        if name in ranked:
            raise ValueError(f"Duplicate snapshot name: {name}")
        provenance = row.get("field_provenance") or {}
        populated = {field: row[field] for field in FIELDS if present(row[field]) and provenance.get(field)}
        if any(present(row[field]) and field not in populated for field in FIELDS):
            raise ValueError(f"Missing field provenance in snapshot: {name}")
        ranked[name] = populated
    names = read_master(master)
    if set(names) != ranked.keys() or len(names) < LIMIT:
        raise ValueError("The unified snapshot must contain every exact master-list name")
    top = sorted(names, key=lambda name: -len(ranked[name]))[:LIMIT]
    covered = {name: ranked[name] for name in top if len(ranked[name]) < THRESHOLD}
    deficit = Counter()
    gaps = Counter()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "ranked_targets.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("rank", "scientific_name", "completed_attributes", "slots_needed", "missing_fields"))
        for rank, name in enumerate(top, 1):
            completed = len(ranked[name])
            needed = max(0, THRESHOLD - completed)
            missing = [field for field in FIELDS if field not in ranked[name]]
            writer.writerow((rank, name, completed, needed, "|".join(missing)))
            deficit[completed] += needed
            if needed:
                gaps.update(missing)
    summary = {
        "species_at_least_14": LIMIT - len(covered), "exact_minimum_additional_slots": deficit.total(),
        "slots_needed_by_current_completeness": dict(deficit), "missing_fields_among_unqualified_targets": dict(gaps),
        "tie_breaker": "original list.txt order", "baseline": str(baseline),
    }
    (directory / "target_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"{LIMIT - len(covered):,} already qualify. {deficit.total():,} additional slots required.")
    return covered


def wikipedia_pages(names, cache, contact):
    cache.mkdir(parents=True, exist_ok=True)
    names = list(names)
    for start in range(0, len(names), 50):
        titles = names[start:start + 50]
        key = hashlib.sha256("\n".join(titles).encode()).hexdigest()
        stored = cache / f"{key}.json"
        if stored.exists():
            pages = json.loads(stored.read_text(encoding="utf-8"))
        else:
            query = urlencode({"action": "query", "prop": "revisions", "rvprop": "ids|content",
                               "rvslots": "main", "format": "json", "formatversion": 2, "maxlag": 5,
                               "titles": "|".join(titles)})
            request = Request(f"https://en.wikipedia.org/w/api.php?{query}",
                              headers={"User-Agent": f"Member2BotanicalResearch/1.0 ({contact})"})
            for attempt in range(5):
                time.sleep(1)
                try:
                    with urlopen(request, timeout=35) as response:
                        payload = json.load(response)
                    if "error" in payload:
                        if payload["error"].get("code") != "maxlag":
                            raise ValueError(payload["error"])
                        raise TimeoutError("Wikimedia maxlag")
                    pages = payload["query"]["pages"]
                    break
                except (URLError, TimeoutError) as error:
                    if attempt == 4 or isinstance(error, HTTPError) and error.code not in (429, 500, 502, 503, 504):
                        raise
                    retry = error.headers.get("Retry-After", "") if isinstance(error, HTTPError) else ""
                    time.sleep(max(5 * 2 ** attempt, int(retry) if retry.isdecimal() else 0))
            temp = stored.with_suffix(".part")
            temp.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
            temp.replace(stored)
        yield from cached_revisions(pages, titles)


def cached_revisions(pages, names):
    allowed = set(names)
    for page in pages:
        if page.get("title") in allowed and page.get("revisions"):
            revision = page["revisions"][0]
            yield page["title"], str(revision["revid"]), revision["slots"]["main"].get("content", "")


def recover_wikipedia(cache, covered):
    for path in sorted(cache.glob("*.json")):
        yield from cached_revisions(json.loads(path.read_text(encoding="utf-8")), covered)


def collect(args, covered):
    if args.archives:
        team = team_index(args.cache / "wfo_backbone.zip", covered.keys())
        for key in args.archives:
            found, _ = candidates(args.cache / f"wfo_{key}.zip", RESOURCES[key], team, covered)
            for (name, field), claims in found.items():
                for claim in claims.values():
                    yield name, field, claim["value"], claim
            print(f"WFO {key}: {len(found):,} documented missing slots", flush=True)
    if args.plazi:
        manifest = json.loads((args.plazi / "reviewed_licenses.json").read_text(encoding="utf-8-sig"))
        yield from plazi(args.plazi, manifest, covered)
    if args.wiki_contact:
        yield from wikipedia_claims(wikipedia_pages(covered, args.out / "wikipedia_cache", args.wiki_contact), covered)
    elif args.recover_wikipedia:
        yield from wikipedia_claims(recover_wikipedia(args.out / "wikipedia_cache", covered), covered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--out", type=Path, default=Path("data/target14"))
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    parser.add_argument("--archives", nargs="+", choices=[k for k in RESOURCES if k not in NC_ARCHIVES])
    parser.add_argument("--plazi", type=Path)
    wiki = parser.add_mutually_exclusive_group()
    wiki.add_argument("--wiki-contact", help="Contact email or URL for optional Wikimedia requests")
    wiki.add_argument("--recover-wikipedia", action="store_true", help="Export existing Wikipedia responses without network access")
    args = parser.parse_args()
    covered = plan(args.baseline, args.master, args.out)
    if covered and (args.archives or args.plazi or args.wiki_contact or args.recover_wikipedia):
        export("targeted14", collect(args, covered), covered, Path("data/bulk"))


if __name__ == "__main__":
    main()
