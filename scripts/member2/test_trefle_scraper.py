import csv
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
import trefle_scraper as t


class TrefleChecks(unittest.TestCase):
    def test_ten_species_pagination_provenance_overlap_and_resume(self):
        names = ["Rosa canina", "Zea mays", "Plantago major", "Quercus alba", "Acer rubrum",
                 "Cocos nucifera", "Fragaria chiloensis", "Cichorium intybus",
                 "Solanum lycopersicum", "Poa annua"]
        paths = {t.SPECIES + "/" + t.key(name).replace(" ", "-"): name for name in names}
        first = t.first_page(names + ["Missing species"])
        second = t.api_ref(first + "&page=2")
        listings = [{"scientific_name": name, "links": {"self": path}, "status": "accepted",
                     "completion_ratio": i / 10}
                    for i, (path, name) in enumerate(paths.items())]

        def payload(ref, optional=False):
            if ref == first:
                return dict(data=listings[:5], links={"next": second + "&token=hidden"})
            if ref == second:
                return dict(data=listings[5:], links={})
            if "/facts?" in ref:
                return dict(data=[{"attribute_name": "flower_color", "status": "active",
                                   "value": "white", "source": "fixture"}], links={})
            return dict(data={"scientific_name": paths[ref], "common_names": {"en": ["Test name"]},
                              "flower": {"color": ["white"], "inflorescence_type": "spike"},
                              "specifications": {"toxicity": "none"}})

        api = Mock()
        api.get.side_effect = payload
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as output:
            root = Path(tmp)
            master = root / "list.txt"
            master.write_text("Rosa  canina\n" + "\n".join(names[1:] + ["Missing species"]), encoding="utf-8")
            nc = root / "nc.jsonl"
            nc.write_text(json.dumps({"scientific_name": names[1], "flower_color": None}) + "\n")
            args = SimpleNamespace(out=root, master=master, nc_state=nc, limit=4)
            db_path = root / "trefle_checkpoint.sqlite3"
            with closing(sqlite3.connect(db_path)) as db:
                t.collect(args, db, api)
            (root / "trefle_targets.jsonl").write_text("interrupted")
            args.limit = 6
            with closing(sqlite3.connect(db_path)) as db:
                t.collect(args, db, api)
            rows = list(map(json.loads, (root / "trefle_targets.jsonl").read_text().splitlines()))
            self.assertEqual(len(rows), 10)
            self.assertEqual(rows[0]["scientific_name"], "Poa annua")
            self.assertEqual(rows[-1]["scientific_name"], "Rosa  canina")
            self.assertEqual(rows[-1]["trefle_scientific_name"], "Rosa canina")
            self.assertEqual(rows[0]["toxicity"], "none")
            self.assertIsNone(rows[0]["flower_shape"])
            self.assertEqual(rows[0]["field_provenance"]["flower_color"]["active_claims"][0]["source"], "fixture")
            self.assertIn("9 Trefle keys absent", output.getvalue())
            self.assertIn("1 overlap, 1 overlapping keys", output.getvalue())
            with (root / "trefle_targets.csv").open(newline="", encoding="utf-8-sig") as file:
                self.assertEqual([r["scientific_name"] for r in csv.DictReader(file)],
                                 [r["scientific_name"] for r in rows])
            calls = [c.args[0] for c in api.get.call_args_list]
            self.assertEqual(calls.count(first), 1)
            self.assertEqual(calls.count(second), 1)
            self.assertEqual(len(calls), 22)
            self.assertTrue(all("token=" not in call for call in calls))

    @patch("trefle_scraper.time.sleep")
    def test_rate_limit_retry(self, sleep):
        limited = requests.Response()
        limited.status_code = 429
        limited.headers["Retry-After"] = "75"
        good = requests.Response()
        good.status_code = 200
        good._content = b'{"data":[]}'
        session = Mock()
        session.get.side_effect = [limited, good]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(t.API(session, "local-secret").get(t.SPECIES), {"data": []})
        self.assertGreater(sleep.call_args.args[0], 74)
        self.assertEqual(session.get.call_count, 2)
        self.assertTrue(all("local-secret" not in call.args[0] for call in session.get.call_args_list))


if __name__ == "__main__":
    unittest.main()
