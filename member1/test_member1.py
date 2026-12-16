import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import eppo
import script
from catalog import FIELDS
from sources import common_names, disease_list, evidence, observations, wiki_profile, SourceError, HTTP


NAME = "Rosa canina"
BOX = '<table class="infobox biota"><tr><td class="binomial"><i>Rosa canina</i></td></tr></table>'


class Parsers(unittest.TestCase):
    def test_assignment(self):
        self.assertEqual(set(FIELDS),set(range(1,13))|{33}|set(range(69,76)))
        self.assertEqual(len(set(FIELDS.values())),20)

    def test_names(self):
        rows = {"results":[{"taxonKey":5,"vernacularName":"Rose","language":"eng"},
                           {"taxonKey":5,"vernacularName":"Măceș","language":"ron"},
                           {"taxonKey":6,"vernacularName":"Unrelated","language":"ro"}]}
        self.assertEqual(common_names(rows,"5",NAME),{2:["Măceș"],3:["Rose"]})

    def test_photos_and_countries(self):
        medium = {"identifier":"https://example.org/photo.jpg","type":"StillImage","creator":"Example",
                  "license":"https://creativecommons.org/licenses/by/4.0/"}
        item = {"speciesKey":5,"basisOfRecord":"HUMAN_OBSERVATION","occurrenceStatus":"PRESENT","key":111,
                "countryCode":"RO","media":[medium,dict(medium,identifier="https://example.org/missing",license="")]}
        value = observations({"facets":[{"field":"COUNTRY","counts":[{"name":"FR","count":1}]}],
                             "results":[item,dict(item,occurrenceStatus="ABSENT",countryCode="US")]},"5")
        self.assertEqual(value[11],["FR","RO"])
        self.assertEqual(len(value[33]),1)
        self.assertNotIn(9,value)

    def test_wiki(self):
        html = BOX+"<h2>Habitat</h2><p>Found in forests.</p><h2>Pests and diseases</h2><p>Attacked by aphids and spider mites. Symptoms include yellowing of leaves. Powdery mildew.</p>"
        self.assertEqual(set(wiki_profile(html,NAME)),{12,69,72,73,74})
        self.assertIsNone(wiki_profile(html,"Rosa alba"))
        self.assertIsNone(wiki_profile(html.replace(NAME,NAME+" var. minor"),NAME))
        self.assertEqual(wiki_profile(BOX+"<h2>Diseases</h2><p>Resistant to bacterial wilt. Downy mildew.</p>",NAME),{})

    def test_exact_disease_list(self):
        html = "<p>Diseases of Rosa canina.</p><h2>Fungal diseases</h2><table><tr><td>Rose rust</td><td>example</td></tr></table>"
        self.assertEqual(disease_list(html,NAME),{69:["Rose rust"]})
        self.assertEqual(disease_list(html,"Rosa alba"),{})

    def test_eppo(self):
        url = "https://api.eppo.int/gd/v2/taxons/taxon/"
        records = [{eppo.PROV:url+"ABC/overview","prefname":NAME,"eppocode":"ABC"},
                   {eppo.PROV:url+"ABC/pests","prefname":"Example insect","eppocode":"DEF","class_label":"Host"},
                   {eppo.PROV:url+"ABC/pests","prefname":"Ignored","eppocode":"XYZ","class_label":"Experimental"},
                   {eppo.PROV:url+"DEF/taxonomy","prefname":"Insecta","eppocode":"GROUP"}]
        selected,classes = eppo.parse(io.StringIO("\n".join(map(json.dumps,records))),{NAME})
        self.assertEqual(selected[NAME],("ABC",{("DEF","Example insect")}))
        self.assertEqual(eppo.classify(classes["DEF"]),72)
        self.assertIsNone(eppo.classify({"Animalia"}))

    def test_no_block_bypass(self):
        http = HTTP(2,threading.Event())
        with patch.object(http,"request",return_value=SimpleNamespace(status_code=200,text="User-agent: *\nDisallow: /")) as get:
            with self.assertRaises(SourceError):
                http.get("https://api.gbif.org/v1/")
            self.assertEqual(get.call_count,1)
        http.session.close()


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.names = [f"Test species{n}" for n in range(5)]
        self.index = sqlite3.connect(":memory:")
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.index.close)
        self.addCleanup(self.db.close)
        self.index.execute("CREATE TABLE plants(name,gbif,evidence)")
        self.health = {}
        for i,name in enumerate(self.names):
            src = evidence("sample","sample",{n:name if n==1 else "value" for n in range(1,11)})
            self.index.execute("INSERT INTO plants VALUES(?,?,?)",(name,str(i),json.dumps([src])))
            self.health[name] = evidence("EPPO","sample",{69:["example"],72:["example"]})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.opts = SimpleNamespace(overnight=True,repair=False,min_plants=5,batch_size=2,delay=2,
                                    retry_sources=False,export_only=False,contact="",every=10,verbose=False)
        self.calls = []
        self.failure = None

    def execute(self):
        def fake(client,src,name,key):
            self.calls.append((src,name))
            if self.failure and name==self.names[3]:
                raise self.failure
            return evidence(src,"sample",{11:["RO"],33:["photo"]})
        def wiki(client,name):
            return evidence("wiki","sample",{12:["forest"]}) if name!=self.names[0] else None
        with patch.object(script.eppo,"load",return_value=self.health),patch.object(script,"gbif_query",fake),patch.object(script,"wikipedia",wiki):
            script.collect(self.db,self.index,self.names,self.opts,self.folder,lambda s:None)

    def test_export_boundaries(self):
        script.init(self.db,self.names)
        for score in [9,10,14,15,20]:
            name=f"Test plant{score}"
            fields = {k:name for k in list(FIELDS)[:score]}
            row=script.merge(name,[evidence("sample","sample",fields)])
            self.db.execute("insert into finished values(?,?,?)",(name,score,json.dumps(row)))
        for _ in range(2):
            script.export(self.db,self.folder,lambda s:None)
        def scores(file):
            return [json.loads(line)["field_count"] for line in (self.folder/file).read_text().splitlines()]
        self.assertEqual(scores("allplants.jsonl"),[10,14,15,20])
        self.assertEqual(scores("plants.jsonl"),[15,20])
        self.assertEqual(scores("plants_10_14.jsonl"),[10,14])

    def test_threshold_split(self):
        self.health.pop(self.names[1])
        self.execute()
        rows = [json.loads(x) for x in (self.folder/"plants.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows),3)
        self.assertEqual({r["field_count"] for r in rows},{15})
        partial = [json.loads(x) for x in (self.folder/"plants_10_14.jsonl").read_text().splitlines()]
        self.assertEqual({r["field_count"] for r in partial},{13,14})
        self.assertIn(self.names[0],{r["scientific_name"] for r in partial})
        self.assertNotIn(self.names[1],{r["scientific_name"] for r in rows})
        self.assertTrue(all(len(r["fields"])==20 for r in rows))
        self.assertEqual(self.db.execute("SELECT count(*) FROM finished WHERE score=14").fetchone()[0],1)
        self.assertEqual(len(list(self.folder.iterdir())),3)
        self.opts.repair=True
        self.execute()
        self.assertEqual(len(self.calls),5)

    def test_resume(self):
        self.failure = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.execute()
        self.failure = None
        self.execute()
        self.assertEqual(len(self.calls),6)
        self.assertEqual(self.db.execute("SELECT count(*) FROM finished").fetchone()[0],5)

    def test_interrupted_normal_then_repair(self):
        self.failure = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.execute()
        def checkpoint():
            return self.db.execute("SELECT payload FROM meta WHERE key='run'").fetchone()[0]
        saved = checkpoint()
        self.opts.repair=True
        self.execute()
        self.assertEqual(saved,checkpoint())
        self.opts.repair=False
        self.failure=None
        self.execute()
        self.assertEqual(self.db.execute("SELECT count(*) FROM finished").fetchone()[0],5)

    def test_grouped_checkpoint(self):
        self.opts.batch_size=5
        def group(client,plants,save,log,sample):
            save({name:evidence("GBIF photos","url",{33:["grouped"]}) for name,key in plants})
        with patch.object(script,"prefetch",group):
            self.execute()
        self.assertEqual(self.db.execute("SELECT count(*) FROM checks WHERE source='GBIF photos'").fetchone()[0],5)
        self.assertFalse(any(src=="GBIF photos" for src,_ in self.calls))

    def test_default_skips_only_sampled_and_repair_fills_facets(self):
        self.opts.batch_size=5
        def group(client,plants,save,log,sample):
            self.assertTrue(sample)
            save({name:evidence("GBIF photos","url",{33:["image"],11:["IT"] if key!="0" else []})
                  for name,key in plants})
        with patch.object(script,"prefetch",group):
            self.execute()
        self.assertEqual(self.calls,[("GBIF observations",self.names[0])])
        self.opts.repair=True
        self.execute()
        self.assertEqual(len(self.calls),5)
        row=json.loads(self.db.execute("SELECT payload FROM finished WHERE name=?",(self.names[1],)).fetchone()[0])
        self.assertEqual(set(row["fields"]["observed_countries"]),{"IT","RO"})

    def test_resume_legacy_checkpoint_uses_grouped_countries(self):
        script.init(self.db,self.names)
        script.store(self.db,dict(position=0,start=0,end=5,repair=False,size=5,disabled=[],fast=False))
        with patch.object(script,"prefetch") as grouped:
            self.execute()
        self.assertIs(grouped.call_args.args[-1],True)

    def test_extend_target(self):
        self.opts.min_plants=4
        self.failure=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.execute()
        self.opts.target=5
        self.failure=None
        self.execute()
        self.assertEqual(self.db.execute("select count(*) from finished").fetchone()[0],5)
        before=[(self.folder/f).read_bytes() for f in script.EXPORTS]
        self.execute()
        self.assertEqual(before,[(self.folder/f).read_bytes() for f in script.EXPORTS])

    def test_repair(self):
        self.failure = SourceError("unavailable")
        self.execute()
        self.assertEqual(self.db.execute("SELECT count(*) FROM finished WHERE score>=15").fetchone()[0],2)
        self.opts.repair=True
        self.failure = None
        self.execute()
        self.assertEqual(self.db.execute("SELECT count(*) FROM finished WHERE score>=15").fetchone()[0],4)

    def test_list_change(self):
        self.execute()
        self.names.reverse()
        with self.assertRaises(ValueError):
            self.execute()

    def test_source_values_not_double_counted(self):
        a = evidence("A","url",{4:["A"]})
        b = evidence("B","url",{4:["A","B"]})
        row = script.merge(NAME,[a,b])
        self.assertEqual(row["field_count"],1)
        self.assertEqual(row["fields"]["scientific_synonyms"],["A","B"])
