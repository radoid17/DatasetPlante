"""NC State Plant Toolbox collector. Run with --help for options."""
import argparse
import csv
import json
import math
import re
import sqlite3
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import unquote, urljoin

import requests
from lxml import etree, html
from protego import Protego

BASE = "https://plants.ces.ncsu.edu"
BOT = "MemberTwoPlantCollector"
PLANT = re.compile(re.escape(BASE) + r"/plants/[^/?#]+/")
FIELDS = """biological_form leaf_color leaf_shape leaf_type leaf_margin leaf_arrangement
leaf_length leaf_width leaf_hairs leaf_scent stem_type stem_color thorns_or_prickles
flower_color flower_shape flower_size flower_scent fruit_type fruit_color toxicity""".split()
COLUMNS = ["scientific_name", "nc_state_scientific_name", "match_type", "english_common_name", *FIELDS, "source_url"]


def clean(element):
    return " ".join(element.text_content().split())


def parse(body, url, *, include_synonyms=False):
    root = html.fromstring(body.decode("utf-8"))
    headings = root.xpath("//main//h1")
    if not headings:
        raise ValueError("Missing plant heading")
    heading = headings[0]
    for small in heading.xpath(".//small"):
        small.drop_tree()
    name = clean(heading)
    names = [clean(a) for a in root.xpath('//main//ul[@id="common_names"]//li/a')]
    traits = defaultdict(list)
    for dt in root.xpath("//main//dl/dt"):
        key = clean(dt).rstrip(":").lower()
        for dd in dt.itersiblings():
            if dd.tag == "dt":
                break
            if dd.tag == "dd" and dd.xpath('.//span[@class="detail_display_attribute"]'):
                value = clean(dd)
                if value and value not in traits[key]:
                    traits[key].append(value)
    if not name or not traits:
        raise ValueError("Missing profile data, check page structure")

    def get(label):
        return traits.get(label.lower(), [])

    def matching(label, pattern):
        return [s for s in get(label) if re.search(pattern, s, re.I)]

    values = {field: get(field.replace("_", " ")) for field in FIELDS}
    values["biological_form"] = get("plant type")
    values["leaf_hairs"] = get("hairs present")
    for part in ("leaf", "flower"):
        values[part + "_scent"] = get(part + " scent") or matching(
            part + " value to gardener", r"fragrant|aromatic|odor|scent|smell")
    values["stem_type"] = get("stem type") or get("stem form")
    values["thorns_or_prickles"] = (matching("appendage", r"spine|thorn|prickle")
                                   or matching("problems", r"spine|thorn|prickle"))
    human = {k: v for k, v in traits.items()
             if k.startswith("poison ") or k == "causes contact dermatitis"}
    warnings = matching("problems", r"poisonous to humans|problem for children|contact dermatitis")
    if warnings:
        human["warnings"] = warnings
    animals = matching("problems", r"\b(cats?|dogs?|horses?|livestock|animals?|pets?|cattle|sheep|goats?)\b")
    values["toxicity"] = {"human": human or None, "animal_warnings": animals or None} if human or animals else None
    record = {"scientific_name": name, "english_common_name": list(dict.fromkeys(filter(None, names))) or None,
            **{key: value or None for key, value in values.items()}, "source_url": url}
    if include_synonyms:
        return record, [clean(li) for li in root.xpath('//main//ul[@id="synonyms"]/li')]
    return record


class CrawlStopped(Exception):
    pass


def retry_after(value):
    if not value:
        return 0
    if value.isdigit():
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError):
        return 0


class Client:
    def __init__(self, session, delay):
        self.session = session
        session.headers["User-Agent"] = BOT + "/1.0 (academic plant dataset)"
        self.delay = max(2, delay)
        self.next_request = 0
        self.rules = None
        self.refresh = 0

    def robots(self):
        response = self.fetch(BASE + "/robots.txt", robots=True)
        if response.status_code in (404, 410):
            print("robots.txt absent, using conservative pacing")
            content = ""
        else:
            content = response.content.decode("utf-8-sig")
            if content.lstrip().startswith("<"):
                raise CrawlStopped("Unexpected HTML for robots.txt")
        self.rules = Protego.parse(content)
        rate = self.rules.request_rate(BOT)
        self.delay = max(self.delay, self.rules.crawl_delay(BOT) or 0,
                         rate.seconds / rate.requests if rate and rate.requests else 0)
        self.next_request = time.monotonic() + self.delay
        self.refresh = time.monotonic() + 12 * 3600

    def fetch(self, url, robots=False):
        for redirect in range(6):
            if not url.startswith(BASE + "/"):
                raise CrawlStopped("Unexpected external redirect")
            if not robots:
                if time.monotonic() >= self.refresh:
                    try:
                        self.robots()
                    except requests.RequestException as exc:
                        raise CrawlStopped(f"Cannot check robots.txt: {exc}") from exc
                if not self.rules.can_fetch(url, BOT):
                    raise PermissionError(f"Disallowed by robots.txt: {url}")
            for attempt in range(4):
                time.sleep(max(0, self.next_request - time.monotonic()))
                self.next_request = time.monotonic() + self.delay
                try:
                    r = self.session.get(url, timeout=(10, 40), allow_redirects=False)
                except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
                    if attempt == 3:
                        raise
                    wait = 2 ** (attempt + 1)
                else:
                    if robots and r.status_code in (404, 410):
                        return r
                    if r.status_code in (401, 403):
                        raise CrawlStopped(f"Access refused at {url}")
                    if r.is_redirect:
                        url = urljoin(url, r.headers["Location"])
                        self.next_request = max(self.next_request, time.monotonic() + retry_after(r.headers.get("Retry-After")))
                        break
                    if r.status_code not in (408, 429) and r.status_code < 500:
                        r.raise_for_status()
                        return r
                    wait = max(2 ** (attempt + 1), retry_after(r.headers.get("Retry-After")),
                               60 if r.status_code == 429 else 0)
                    if attempt == 3:
                        if r.status_code == 429:
                            raise CrawlStopped("Repeated rate limit, resume later")
                        self.next_request = time.monotonic() + wait
                        r.raise_for_status()
                print(f"Retrying {url} in {wait:.1f}s", flush=True)
                self.next_request = max(self.next_request, time.monotonic() + wait)
        raise CrawlStopped("Too many redirects")


def discover(client):
    body = client.fetch(BASE + "/sitemap.xml").content
    root = etree.fromstring(body, etree.XMLParser(resolve_entities=False, no_network=True))
    urls = list(dict.fromkeys(loc.text for loc in root.findall("{*}url/{*}loc")
                              if PLANT.fullmatch(loc.text or "")))
    if not urls:
        raise CrawlStopped("No direct plant URLs in sitemap")
    return urls


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def species_key(name):
    """Recognize species names without stripping authors, ranks or cultivar suffixes."""
    name = " ".join(unicodedata.normalize("NFC", name).split()).casefold()
    name = re.sub(r" (?:(?:x )|(?:×\s*))", " × ", name)
    word = r"[^\W\d_]+"
    if re.fullmatch(rf"{word} (?:× )?{word}(?:-{word})*", name) and not name.endswith((" sp", " spp")):
        return name
    return None


def read_master(path):
    # Keep the original text as the merge key, including capitalization.
    with path.open(encoding="utf-8-sig") as stream:
        return list(dict.fromkeys(line for raw in stream if (line := raw.rstrip("\r\n")).strip()))


class MatchIndex:
    def __init__(self):
        self.exact = defaultdict(set)
        self.aliases = defaultdict(set)

    def add(self, url, record, synonyms):
        name = species_key(record["scientific_name"])
        if not name:
            return set()
        self.exact[name].add(url)
        keys = {name}
        for synonym in synonyms:
            key = species_key(synonym)
            if key and key != name:
                self.aliases[key].add(url)
                keys.add(key)
        return keys

    def choose(self, key):
        for kind, index in (("exact", self.exact), ("synonym", self.aliases)):
            urls = index.get(key, set())
            if urls:
                return (next(iter(urls)), kind) if len(urls) == 1 else None
        return None

    def ambiguous(self, key):
        return len(self.exact.get(key) or self.aliases.get(key, ())) > 1


def write_targets(directory, rows, append=False):
    mode = "a" if append else "w"
    csv_encoding = "utf-8" if append else "utf-8-sig"
    with (directory / "targets.csv").open(mode, newline="", encoding=csv_encoding) as out, \
            (directory / "targets.jsonl").open(mode, encoding="utf-8") as lines:
        writer = csv.DictWriter(out, COLUMNS)
        if not append:
            writer.writeheader()
        for row in rows:
            writer.writerow({k: v if isinstance(v, str) else encode(v) for k, v in row.items()})
            lines.write(encode(row) + "\n")


def collect(args, db, client):
    master = read_master(args.master)
    if not master:
        raise CrawlStopped(f"Empty master list: {args.master}")
    targets = defaultdict(list)
    for name in master:
        if key := species_key(name):
            targets[key].append(name)
    db.execute("CREATE TABLE IF NOT EXISTS plants(url TEXT PRIMARY KEY, record TEXT, error TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS profile_synonyms(url TEXT PRIMARY KEY, names TEXT NOT NULL)")
    if args.refresh or not db.execute("SELECT 1 FROM plants LIMIT 1").fetchone():
        with db:
            db.executemany("INSERT OR IGNORE INTO plants(url) VALUES(?)",
                           ((url,) for url in discover(client)))
    profiles = db.execute("""
        SELECT plants.url, plants.record, profile_synonyms.names
        FROM plants LEFT JOIN profile_synonyms USING(url) ORDER BY plants.rowid
    """).fetchall()
    records = {url: json.loads(raw) for url, raw, _ in profiles if raw}
    indexed = {url for url, _, names in profiles if names is not None}
    index = MatchIndex()
    # Recover verified synonyms from saved HTML without replacing legacy records.
    for url, raw, names in profiles:
        if not raw:
            continue
        if names is None:
            snapshot = Path(".inspect") / (url.split("/")[-2] + ".html")
            if snapshot.is_file():
                record, synonyms = parse(snapshot.read_bytes(), url, include_synonyms=True)
                if record["scientific_name"] == records[url]["scientific_name"]:
                    names = encode(synonyms)
                    with db:
                        db.execute("INSERT INTO profile_synonyms VALUES (?, ?)", (url, names))
                    indexed.add(url)
        index.add(url, records[url], json.loads(names) if names is not None else [])

    # Slugs are discovery hints only. Verify each candidate using the actual heading.
    species_slugs = {key.replace(" × ", " x ").replace(" ", "-"): key for key in targets}
    candidate_urls = defaultdict(list)
    for url, raw, _ in profiles:
        key = species_slugs.get(unquote(url.split("/")[-2]).casefold())
        if key and not raw:
            candidate_urls[key].append(url)
    pending = list(dict.fromkeys(url for key in targets for url in candidate_urls.get(key, ())))
    if args.scan_synonyms:
        queued = set(pending)
        pending.extend(url for url, _, _ in profiles if url not in indexed and url not in queued)

    matches = {key: match for key in targets if (match := index.choose(key))}

    def row(name, match):
        url, kind = match
        record = records[url]
        return {**record, "scientific_name": name, "nc_state_scientific_name": record["scientific_name"],
                "match_type": kind}

    def export_rows():
        for name in master:
            match = matches.get(species_key(name))
            if match:
                yield row(name, match)

    def report():
        matched_urls = {url for url, _ in matches.values()}
        coverage = Counter(field for url in matched_urls for field in FIELDS
                           if records[url][field] is not None)
        print(f"{len(matched_urls):,} confirmed NC State species profiles, "
              f"{sum(len(targets[k]) for k in matches):,}/{len(master):,} team keys exported")
        print(f"{sum(index.ambiguous(k) for k in targets):,} ambiguous target names, "
              f"{len(profiles) - len(indexed):,} profiles without a synonym check")
        if matched_urls:
            print(f"Overall attribute completeness: {sum(coverage.values()) / (len(FIELDS) * len(matched_urls)):.1%}")
            for field in FIELDS:
                print(f"{field:22} {coverage[field]}/{len(matched_urls)} present, "
                      f"{len(matched_urls) - coverage[field]} missing")

    print(f"{len(master):,} unique team keys, {len(targets):,} normalized species names, "
          f"{len(profiles):,} NC State pages, {len(candidate_urls):,} names with unverified slug candidates",
          flush=True)
    write_targets(args.out, export_rows())
    print(f"{len(matches):,} target names already verified, {len(pending):,} pages queued", flush=True)
    failed = consecutive = added = 0
    for url in pending:
        if args.limit is not None and added >= args.limit:
            break
        try:
            response = client.fetch(url)
            if response.url != url:
                raise ValueError(f"Moved to {response.url}, refresh sitemap")
            record, synonyms = parse(response.content, url, include_synonyms=True)
            if url in records and record["scientific_name"] != records[url]["scientific_name"]:
                raise ValueError("Current heading differs from the saved profile")
        except (requests.RequestException, ValueError, PermissionError, etree.LxmlError) as exc:
            with db:
                db.execute("UPDATE plants SET error=? WHERE url=?", (str(exc), url))
            print(f"Pending {url}: {exc}", file=sys.stderr)
            failed += 1
            consecutive += 1
            if consecutive >= 5:
                print("Five consecutive failures, check site before resuming", file=sys.stderr)
                break
            continue
        with db:
            db.execute("UPDATE plants SET record=COALESCE(record, ?), error=NULL WHERE url=?",
                       (encode(record), url))
            db.execute("INSERT INTO profile_synonyms VALUES (?, ?)", (url, encode(synonyms)))
        records.setdefault(url, record)
        indexed.add(url)
        changed = index.add(url, records[url], synonyms)
        rewrite = False
        new_rows = []
        for key in sorted(changed & targets.keys()):
            old = matches.pop(key, None)
            match = index.choose(key)
            if match:
                matches[key] = match
            if old and old != match:
                rewrite = True
            elif not old and match:
                new_rows.extend(row(name, match) for name in targets[key])
        if rewrite:
            write_targets(args.out, export_rows())
        elif new_rows:
            write_targets(args.out, new_rows, append=True)
        consecutive = 0
        added += 1
        print(f"[{added}/{len(pending)}] {record['scientific_name']} | {len(matches):,} verified target names | "
              f"{sum(record[k] is not None for k in FIELDS)}/20 attributes on this page", flush=True)
    if added:
        write_targets(args.out, export_rows())
    print(f"{added} pages processed, {failed} failed this run")
    report()
    return int(bool(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("data"))
    parser.add_argument("--limit", type=int, help="maximum successful page fetches this run")
    parser.add_argument("--delay", type=float, default=2, help="seconds between requests (minimum 2)")
    parser.add_argument("--refresh", action="store_true", help="add new sitemap entries")
    parser.add_argument("--master", type=Path, default=Path("list.txt"), help="team names, one per line")
    parser.add_argument("--scan-synonyms", action="store_true", help="check remaining NC State profiles for aliases")
    args = parser.parse_args()
    if not math.isfinite(args.delay) or args.delay < 2 or (args.limit is not None and args.limit < 0):
        parser.error("Use a delay >= 2 and a nonnegative limit")
    args.out.mkdir(parents=True, exist_ok=True)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        with closing(sqlite3.connect(args.out / "checkpoint.sqlite3")) as db, requests.Session() as session:
            return collect(args, db, Client(session, args.delay))
    except KeyboardInterrupt:
        print("Interrupted. Rerun to resume.")
        return 130
    except (CrawlStopped, OSError, sqlite3.Error, etree.LxmlError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

