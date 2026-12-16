"""Offline regression and source checks for the ten inspected profiles."""
import csv
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from bs4 import BeautifulSoup
import scraper as s


class Checks(unittest.TestCase):
    def test_live_sample(self):
        pages = sorted(Path(".inspect").glob("*.html"))
        if not pages:
            self.skipTest("Local test snapshots unavailable")
        self.assertEqual(len(pages), 10)
        records = {r["source_url"]: r for r in map(json.loads, Path("data/plants.jsonl").read_text("utf8").splitlines())}
        with open("data/plants.csv", encoding="utf-8-sig", newline="") as stream:
            csv_rows = list(csv.DictReader(stream))
        self.assertEqual(len(records), len(csv_rows))
        for row in csv_rows:
            self.assertEqual({k: v if k in ("scientific_name", "source_url") else json.loads(v)
                              for k, v in row.items()}, records[row["source_url"]])
        for page in pages:
            url = f"{s.BASE}/plants/{page.stem}/"
            record = records[url]
            self.assertEqual(record, s.parse(page.read_bytes(), url))
            main = BeautifulSoup(page.read_text("utf8"), "html.parser").main
            for small in main.h1.select("small"):
                small.decompose()
            self.assertEqual(record["scientific_name"], " ".join(main.h1.text.split()))
            self.assertEqual(record["english_common_name"], [a.text.strip() for a in main.select("#common_names a")])
            source = {}
            for span in main.select("dd span.detail_display_attribute"):
                label = span.find_parent("dd").find_previous_sibling("dt").text.strip(": ").lower()
                source.setdefault(label, []).append(" ".join(span.text.split()))
            for field in s.FIELDS:
                label = {"biological_form": "plant type", "leaf_hairs": "hairs present",
                         "stem_type": "stem form", "thorns_or_prickles": "appendage"}.get(field, field.replace("_", " "))
                if field.endswith("_scent"):
                    expected = ["Fragrant"] if "Fragrant" in source.get(label.replace("scent", "value to gardener"), []) else None
                elif field == "toxicity":
                    human = {k: v for k, v in source.items() if k.startswith("poison ") or k == "causes contact dermatitis"}
                    warnings = [x for x in source.get("problems", []) if x in
                                ("Contact Dermatitis", "Poisonous to Humans", "Problem for Children")]
                    animals = [x for x in source.get("problems", []) if x in
                               ("Problem for Horses", "Problem for Dogs", "Problem for Cats")]
                    if warnings:
                        human["warnings"] = warnings
                    expected = dict(human=human or None, animal_warnings=animals or None) if human or animals else None
                else:
                    expected = source.get(label)
                self.assertEqual(record[field], expected, (url, field))

    def test_interrupted_export(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            args = SimpleNamespace(out=Path(tmp), master=Path(tmp) / "list.txt", limit=1,
                                   refresh=False, scan_synonyms=False)
            args.master.write_text("Genus beta\nGenus alpha\n")
            urls = [s.BASE + "/plants/genus-" + slug + "/" for slug in ("beta", "alpha")]
            client = Mock()
            client.fetch.side_effect = lambda url: SimpleNamespace(url=url, content=(
                f'<main><h1>Genus {url.split("-")[-1][:-1]}</h1><dl><dt>Hairs Present:</dt><dd>'
                '<span class="detail_display_attribute">No</span></dd></dl></main>').encode())
            dbfile = args.out / "checkpoint.sqlite3"
            with closing(sqlite3.connect(dbfile)) as db, patch.object(s, "discover", return_value=urls[::-1]):
                s.collect(args, db, client)
            (args.out / "targets.csv").write_text("partial")
            (args.out / "targets.jsonl").write_text("partial")
            with closing(sqlite3.connect(dbfile)) as db:
                s.collect(args, db, client)
            self.assertEqual([c.args[0] for c in client.fetch.call_args_list], urls)
            rows = list(map(json.loads, (args.out / "targets.jsonl").read_text().splitlines()))
            self.assertEqual([r["source_url"] for r in rows], urls)
            self.assertIsNone(rows[0]["leaf_scent"])
            self.assertEqual(rows[0]["leaf_hairs"], ["No"])
            with (args.out / "targets.csv").open(encoding="utf-8-sig") as f:
                self.assertEqual([r["source_url"] for r in csv.DictReader(f)], urls)

    def test_published_synonym_and_cultivar_exclusion(self):
        body = b'''<main><h1>Genus alpha</h1>
          <ul id="synonyms"><li>Other alpha</li></ul>
          <dl><dt>Leaf Color:</dt><dd><span class="detail_display_attribute">Green</span></dd></dl></main>'''
        url = s.BASE + "/plants/genus-alpha/"
        cultivar = s.BASE + "/plants/genus-beta/"
        fake = Mock()
        fake.fetch.side_effect = lambda u: SimpleNamespace(url=u, content=body if u == url else
            body.replace(b"Genus alpha", b"Genus beta 'Cultivar'").replace(b"Other alpha", b"Other beta"))
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            directory = Path(tmp)
            master = directory / "list.txt"
            master.write_text("OTHER alpha\nOther beta\nGenus beta\nAbsent name\n")
            args = SimpleNamespace(out=directory, master=master, limit=None,
                                   refresh=False, scan_synonyms=True)
            with closing(sqlite3.connect(directory / "checkpoint.sqlite3")) as db, \
                    patch.object(s, "discover", return_value=[url, cultivar]):
                s.collect(args, db, fake)
                self.assertEqual(db.execute("SELECT count(record) FROM plants").fetchone()[0], 2)
                s.collect(args, db, fake)
            self.assertEqual([call.args[0] for call in fake.fetch.call_args_list], [cultivar, url])
            row, = map(json.loads, (directory / "targets.jsonl").read_text().splitlines())
            self.assertEqual(row["scientific_name"], "OTHER alpha")
            self.assertEqual(row["nc_state_scientific_name"], "Genus alpha")
            self.assertEqual(row["match_type"], "synonym")
            self.assertEqual(row["leaf_color"], ["Green"])

    @patch("scraper.time.sleep")
    def test_robots_and_retry(self, sleep):
        def response(status, body=b""):
            r = requests.Response()
            r.status_code = status
            r._content = body
            r.headers["Retry-After"] = "75"
            return r
        session = Mock(headers={})
        session.get.side_effect = [response(200, b"User-agent: *\nDisallow: /blocked/\nCrawl-delay: 5"),
                                   response(429), response(200)]
        client = s.Client(session, 2)
        with self.assertRaises(PermissionError):
            client.fetch(s.BASE + "/blocked/")
        self.assertEqual(client.delay, 5)
        self.assertEqual(client.fetch(s.BASE + "/ok/").status_code, 200)
        self.assertGreater(sleep.call_args.args[0], 74)
        self.assertEqual(session.get.call_count, 3)


if __name__ == "__main__":
    unittest.main()
