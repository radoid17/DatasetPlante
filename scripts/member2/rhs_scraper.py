"""Collect Member 2 attributes from public RHS profiles."""
import argparse
import csv
import hashlib
import json
import re
import sqlite3
import time
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from lxml import etree
from protego import Protego
from collector_target14 import target_gaps

BASE = "https://www.rhs.org.uk"
BOT = "MemberTwoPlantCollector"
PROFILE = re.compile(r"/plants/(\d+)/([^/]+)/details/?")
SITEMAP = re.compile(r"/sitemap-plants-\d+\.xml")
INDEX = BASE + "/sitemap_index.xml"
FIELDS = """biological_form leaf_color leaf_shape leaf_type leaf_margin leaf_arrangement
leaf_length leaf_width leaf_hairs leaf_scent stem_type stem_color thorns_or_prickles
flower_color flower_shape flower_size flower_scent fruit_type fruit_color toxicity""".split()
COLUMNS = ["scientific_name", "rhs_scientific_name", "common_name_en", *FIELDS,
           "source_url", "field_provenance"]
COLORS = {"Foliage": "leaf_color", "Stem": "stem_color",
          "Flower": "flower_color", "Fruit": "fruit_color"}
SUMMARY_RULES = {
    "leaf_shape": r"\b((?:narrowly |broadly )?(?:oval|ovate|elliptic(?:al)?|oblong|linear|lance(?:-shaped|olate)|heart-shaped|needle-like|round(?:ed)?))(?:,| and | or |\s)+(?:(?:[\w-]+(?:, | )){0,3})?(?:leaves|foliage)\b",
    "leaf_hairs": r"\b((?:softly |densely |finely )?(?:hairy|pubescent|downy|hairless))(?:[, ]+)(?:(?:[\w-]+(?:, | )){0,3})?(?:leaves|foliage)\b",
    "leaf_scent": r"\b((?:sweetly |strongly )?(?:aromatic|fragrant|scented|unscented)) (?:leaves|foliage)\b",
    "flower_shape": r"\b((?:bell|funnel|salver|star|cup|trumpet|urn|saucer)-shaped|tubular)(?:[, ]+)(?:(?:[\w-]+(?:, | )){0,4})?flowers\b",
    "flower_size": r"\bflowers\s+((?:\d+(?:\.\d+)?\s*[-–]\s*)?\d+(?:\.\d+)?\s*(?:cm|mm)\s+(?:long|across|wide|in diameter))\b",
    "flower_scent": r"\b((?:sweetly |strongly )?(?:fragrant|scented|unscented))(?:[, ]+)(?:(?:[\w-]+(?:, | )){0,6})?flowers\b",
    "thorns_or_prickles": r"\b(prickly|thorny|spiny|thornless|spineless) (?:stems|branches|shoots)\b",
}
SUPPORTED = {"biological_form", "toxicity", *COLORS.values(), *SUMMARY_RULES}


class StopCollection(Exception):
    pass


def same_site(url):
    parsed = urlsplit(url)
    return (parsed.scheme, parsed.netloc) == ("https", "www.rhs.org.uk")


def retry_seconds(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return 0


class Client:
    def __init__(self, session):
        self.session = session
        self.session.headers["User-Agent"] = BOT + "/1.0 (academic plant dataset)"
        self.delay = 3.0
        self.ready = 0.0
        self.rules = None
        self.refresh_at = 0.0

    def refresh_robots(self):
        response = self.fetch(BASE + "/robots.txt", robots=True)
        if response.status_code == 404:
            robots_text = ""
        else:
            robots_text = response.text
            if robots_text.lstrip().startswith("<"):
                raise StopCollection("Unexpected content at RHS robots.txt")
        self.rules = Protego.parse(robots_text)
        rate = self.rules.request_rate(BOT)
        self.delay = max(3.0, self.rules.crawl_delay(BOT) or 0,
                         rate.seconds / rate.requests if rate and rate.requests else 0)
        self.ready = time.monotonic() + self.delay
        self.refresh_at = time.monotonic() + 6 * 3600

    def fetch(self, url, *, robots=False):
        for _ in range(5):
            if not same_site(url):
                raise StopCollection("Refusing a redirect or link outside the RHS site")
            if not robots:
                if time.monotonic() >= self.refresh_at:
                    self.refresh_robots()
                if not self.rules.can_fetch(url, BOT):
                    raise StopCollection(f"Disallowed by RHS robots.txt: {url}")
            for attempt in range(4):
                time.sleep(max(0, self.ready - time.monotonic()))
                self.ready = time.monotonic() + self.delay
                wait = 2 ** (attempt + 1)
                try:
                    response = self.session.get(url, timeout=(10, 40), allow_redirects=False)
                except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
                    if attempt == 3:
                        raise
                else:
                    status = response.status_code
                    retry = retry_seconds(response.headers.get("Retry-After"))
                    if response.is_redirect:
                        self.ready = max(self.ready, time.monotonic() + retry)
                        url = urljoin(url, response.headers["Location"])
                        break
                    if status in (401, 403):
                        raise StopCollection(f"RHS refused access (HTTP {status}): {url}")
                    if status == 404 or status == 410:
                        return response
                    if status != 429 and status != 408 and status < 500:
                        response.raise_for_status()
                        return response
                    wait = max(wait, retry, 60 if status == 429 and not retry else 0)
                    if attempt == 3:
                        raise StopCollection(f"RHS HTTP {status} persisted after retries: {url}")
                self.ready = max(self.ready, time.monotonic() + wait)
                print(f"Retrying RHS in {wait:.0f}s: {url}", flush=True)
        raise StopCollection("RHS exceeded the redirect limit")


def plain(node):
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def name_key(name):
    name = " ".join(unicodedata.normalize("NFC", name).split()).casefold()
    return re.sub(r" (?:x |×\s*)", " × ", name)


# RHS profile headings sometimes append these author abbreviations or the
# documented shrub rose classification. No open-ended suffix stripping.
SUFFIXES = {"l": "L.", "r-br": "R.Br.", "mill": "Mill.", "s": "(S)"}


def heading_key(name):
    for suffix in SUFFIXES.values():
        pattern = r"\s+" + re.escape(suffix).replace(r"\.", r"\.\s*") + r"$"
        if re.search(pattern, name):
            return name_key(re.sub(pattern, "", name))
    return name_key(name)


def slug_key(name):
    value = unicodedata.normalize("NFKD", name_key(name).replace("×", "x"))
    return re.sub(r"[^a-z0-9]+", "-", value.encode("ascii", "ignore").decode()).strip("-")


def read_master(path):
    master = defaultdict(list)
    for name in dict.fromkeys(path.read_text(encoding="utf-8-sig").splitlines()):
        if name.strip():
            master[name_key(name)].append(name)
    if not master:
        raise StopCollection("Empty master list")
    return master


def matches_from_sitemap(body, lookup):
    xml = etree.fromstring(body, etree.XMLParser(resolve_entities=False, no_network=True))
    for node in xml.findall("{*}url/{*}loc"):
        url = node.text or ""
        if not same_site(url):
            continue
        path = PROFILE.fullmatch(urlsplit(url).path)
        if not path:
            continue
        slug = unquote(path[2]).casefold()
        for key in lookup.get(slug, ()):
            yield url, key


def discover(db, client, lookup):
    response = client.fetch(INDEX)
    response.raise_for_status()
    root = etree.fromstring(response.content, etree.XMLParser(resolve_entities=False, no_network=True))
    maps = [x.text for x in root.findall("{*}sitemap/{*}loc") if x.text
            and same_site(x.text) and SITEMAP.fullmatch(urlsplit(x.text).path)]
    if not maps:
        raise StopCollection("No RHS plant sitemaps found")
    for sitemap in maps:
        if db.execute("SELECT 1 FROM sitemaps WHERE url=?", (sitemap,)).fetchone():
            continue
        response = client.fetch(sitemap)
        response.raise_for_status()
        with db:
            db.executemany("INSERT OR IGNORE INTO candidates(url, key) VALUES (?, ?)",
                           matches_from_sitemap(response.content, lookup))
            db.execute("INSERT INTO sitemaps VALUES (?)", (sitemap,))
        print(f"Indexed {sitemap}", flush=True)
    with db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('discovery_complete', 'yes')")


def extract_toxicity(warning):
    audiences = dict.fromkeys(("human", "cats", "dogs", "horses"))
    human = re.match(r"^(?:humans?:\s*)?(?:(?:toxic|harmful|poisonous) if eaten|skin irritant|skin allergen)\b[^.;]*",
                     warning, re.I)
    if human:
        audiences["human"] = human[0]
    animal = r"(?:cats|dogs|horses)"
    group = rf"{animal}(?:(?:,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+){animal})*"
    rating = r"(?:non[- ]toxic|(?:not )?(?:toxic|harmful|poisonous))"
    for match in re.finditer(rf"\b{rating} to ({group})(?: if eaten)?\b",
                             warning, re.I):
        for species in re.findall(animal, match[1].lower()):
            audiences[species] = match[0]
    # Keep an explicit generic pet warning separate from named species.
    pets = re.search(rf"\b({rating} to pets(?: if eaten)?)\b",
                     warning, re.I)
    if pets:
        audiences["pets_unspecified"] = pets[1]
    return audiences if any(audiences.values()) else None


def parse_profile(body, url):
    soup = BeautifulSoup(body, "lxml")
    heading = soup.select_one(".heading__title-wrapper h1")
    main = soup.select_one(".plant-profile__main")
    info = soup.select_one(".plant-profile__info")
    if not heading or not main or not info:
        raise StopCollection(f"RHS profile layout was not recognized: {url}")
    name = plain(heading)
    common = plain(soup.select_one(".heading__title-wrapper .heading__intro > div:last-child > span"))
    record = dict.fromkeys(FIELDS)
    provenance = {"scientific_name": {"source_url": url, "section": "Profile heading"}}
    record.update(rhs_scientific_name=name, common_name_en=[common] if common else None,
                  source_url=url, field_provenance=provenance)
    if common:
        provenance["common_name_en"] = {"source_url": url, "section": "Profile common name"}

    def set_field(field, value, section):
        record[field] = value
        provenance[field] = {"source_url": url, "section": section}

    for label, field in COLORS.items():
        colors = list(dict.fromkeys(color.strip() for cell in info.select(f'.plant-color td[data-label="{label}"] .sr-only')
                                   for color in plain(cell).split(",") if color.strip()))
        if colors:
            set_field(field, colors, f"Colour & Scent / {label}")

    summary = plain(main.find("p", recursive=False))
    form = re.match(
        r"^(?:an?\s+)?(?:(?:vigorous|arching|upright|spreading|evergreen|deciduous|short-lived|herbaceous|tender)\s+)*"
        r"(subshrub|shrubs?|trees?|climbers?|biennials?|annuals?|perennials?)\b"
        r"(?:\s+or\s+(?:short-lived\s+)?(biennial|annual|perennial)\b)?", summary, re.I)
    if form:
        set_field("biological_form", [x for x in form.groups() if x], "Species description")
    for field, pattern in SUMMARY_RULES.items():
        values = list(dict.fromkeys(re.findall(pattern, summary, re.I)))
        if values:
            set_field(field, values, "Species description")
    for label in info.find_all("dt"):
        if plain(label).casefold() == "potentially harmful":
            warning = extract_toxicity(plain(label.find_next_sibling("dd")))
            if warning:
                set_field("toxicity", warning, "Botanical Details / Potentially harmful")
            break
    return record


def existing_matches(folder):
    covered = defaultdict(set)
    for filename in ("targets.jsonl", "trefle_targets.jsonl"):
        path = folder / filename
        if not path.is_file():
            continue
        with path.open(encoding="utf-8") as file:
            for line in file:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    # An existing collector can be in the middle of appending.
                    continue
                name = row.get("scientific_name")
                if name:
                    fields = {field for field in SUPPORTED if row.get(field) is not None}
                    covered[name_key(name)].update(fields)
    return covered


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def collect(args, db, client):
    master = read_master(args.master)
    targeted = getattr(args, "target14", False)
    gaps = target_gaps(master, SUPPORTED) if targeted else None
    db.executescript("""
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sitemaps(url TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS candidates(url TEXT, key TEXT, PRIMARY KEY(url, key));
        CREATE TABLE IF NOT EXISTS checked(url TEXT PRIMARY KEY, record TEXT);
    """)
    # Keep prior profile results when a different master list requires reindexing.
    digest = hashlib.sha256(args.master.read_bytes()).hexdigest()
    saved = db.execute("SELECT value FROM settings WHERE key='master_digest'").fetchone()
    if saved != (digest,) or args.refresh:
        with db:
            db.execute("DELETE FROM sitemaps")
            db.execute("DELETE FROM candidates")
            db.execute("DELETE FROM settings WHERE key='discovery_complete'")
            db.execute("INSERT OR REPLACE INTO settings VALUES ('master_digest', ?)", (digest,))

    if args.limit != 0 and not db.execute("SELECT 1 FROM settings WHERE key='discovery_complete'").fetchone():
        lookup = defaultdict(set)
        for key in master:
            slug = slug_key(key)
            lookup[slug].add(key)
            for suffix in SUFFIXES:
                lookup[f"{slug}-{suffix}"].add(key)
        discover(db, client, lookup)

    candidates = defaultdict(set)
    for url, key in db.execute("SELECT url, key FROM candidates"):
        if key in master:
            candidates[url].add(key)
    coverage = existing_matches(args.existing_dir)
    rank = {key: i for i, key in enumerate(gaps if targeted else master)}
    done = set()
    exported = set()
    counts = Counter()
    new_keys = filled_gaps = 0
    with (args.out / "rhs_targets.csv").open("w", newline="", encoding="utf-8-sig") as out, \
            (args.out / "rhs_targets.jsonl").open("w", encoding="utf-8") as lines:
        writer = csv.DictWriter(out, COLUMNS)
        writer.writeheader()

        def emit(url, record):
            nonlocal new_keys, filled_gaps
            key = heading_key(record["rhs_scientific_name"])
            if key not in candidates[url] or key in exported or not any(record[k] is not None for k in FIELDS):
                return False
            exported.add(key)
            populated = {field for field in FIELDS if record[field] is not None}
            counts.update(populated)
            new_keys += key not in coverage
            filled_gaps += len(populated - coverage.get(key, set()))
            for name in master[key]:
                row = dict(record, scientific_name=name)
                writer.writerow({k: v if isinstance(v, str) else encode(v) for k, v in row.items()})
                lines.write(encode(row) + "\n")
            out.flush()
            lines.flush()
            return True

        for url, raw in db.execute("SELECT url, record FROM checked ORDER BY rowid"):
            done.add(url)
            if raw and url in candidates:
                emit(url, json.loads(raw))
        print(f"{len(candidates):,} candidate RHS profiles; {len(exported):,} matched species already exported",
              flush=True)

        def priority(url):
            if targeted:
                return min(rank[key] for key in candidates[url] if key in gaps)
            return min((key in coverage, len(coverage.get(key, set())), rank[key]) for key in candidates[url])

        fetched = 0
        try:
            pending = candidates.keys() - done
            if targeted:
                pending = {url for url in pending if any(gaps.get(key, set()) - coverage.get(key, set())
                                                        for key in candidates[url] - exported)}
            for url in sorted(pending, key=lambda u: (priority(u), u)):
                if args.limit is not None and fetched >= args.limit:
                    break
                if candidates[url] <= exported:
                    continue
                if targeted and not any(gaps.get(key, set()) - coverage.get(key, set())
                                        for key in candidates[url] - exported):
                    continue
                response = client.fetch(url)
                match = PROFILE.fullmatch(urlsplit(response.url).path)
                original = PROFILE.fullmatch(urlsplit(url).path)
                if response.status_code in (404, 410) or not match or match[1] != original[1]:
                    record = None
                else:
                    record = parse_profile(response.content, response.url)
                with db:
                    db.execute("INSERT INTO checked VALUES (?, ?)", (url, encode(record) if record else None))
                fetched += 1
                if record and emit(url, record):
                    print(f"[{len(exported):,}] {record['rhs_scientific_name']} | "
                          f"{sum(record[field] is not None for field in FIELDS)}/20", flush=True)
        finally:
            print(f"{fetched} profiles checked this run; {len(exported)} exported species; "
                  f"{new_keys} absent from existing exports; {filled_gaps} populated gaps")
            if exported:
                for field in FIELDS:
                    print(f"{field:22} {counts[field]} present, {len(exported) - counts[field]} missing")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--out", type=Path, default=Path("data"))
    parser.add_argument("--existing-dir", type=Path, default=Path("data"))
    parser.add_argument("--limit", type=int, help="cap profiles checked, or use 0 for offline export repair")
    parser.add_argument("--refresh", action="store_true", help="check for updated sitemap entries")
    parser.add_argument("--target14", action="store_true", help="collect ranked species below 14 with RHS-compatible gaps")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be nonnegative")
    if args.refresh and args.limit == 0:
        parser.error("--refresh requires network access")
    try:
        args.out.mkdir(parents=True, exist_ok=True)
        with requests.Session() as session, closing(sqlite3.connect(args.out / "rhs_checkpoint.sqlite3")) as db:
            collect(args, db, Client(session))
    except KeyboardInterrupt:
        print("Interrupted. Run the same command to resume.")
        return 130
    except (StopCollection, OSError, requests.RequestException, sqlite3.Error, etree.XMLSyntaxError) as exc:
        print(f"Stopped: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
