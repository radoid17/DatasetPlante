"""Regression tests for independent-site scheduling. No external traffic."""
import io
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import script
from sources import Client, SOURCES


class Pipeline(unittest.TestCase):
    def collect(self, serial):
        names = ["Rosa missing","Rosa alba","Rosa canina","Rosa rubra"]
        keys = list(script.FIELDS.values())
        calls = {n:[] for n in names}
        barrier = threading.Barrier(2,timeout=3)
        main = threading.get_ident()
        def fake(client,source,name,index,known):
            self.assertNotEqual(main,threading.get_ident())
            calls[name].append(source)
            if not serial and (source,name) in (("RHS",names[2]),("NC State",names[1])):
                barrier.wait()
            if name==names[0]:
                return None,{}
            if source=="RHS":
                return source,dict.fromkeys(keys[:10],"original")
            self.assertEqual(known[keys[0]],"original")
            if source=="NC State" and name==names[1]:
                return source,{**dict.fromkeys(keys[10:12],"later"),keys[0]:"conflict",
                               **dict.fromkeys(keys[15:18],"later")}
            if source=="PFAF":
                return source,{keys[11]:"later"}
            return None,{}
        args = SimpleNamespace(min_plants=3,serial=serial,refresh_index=False,verbose=False,every=1)
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), patch.object(script,"lookup",fake), patch.object(script,"rhs_index",return_value=dict.fromkeys(names,["url"])):
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            script.execute(db,Path(tmp),names,args,SimpleNamespace(requests=0))
            result = {}
            for file in Path(tmp).glob("*.jsonl"):
                result[file.name] = {n:(row["fields"],[s["source"] for s in row["sources"]])
                                     for n,row in script.read_output(file,10).items()}
            self.assertEqual(calls[names[0]],["RHS"])
            self.assertEqual(calls[names[1]],["RHS","NC State"])
            self.assertEqual(calls[names[2]],list(SOURCES))
            self.assertEqual(result["plants.jsonl"][names[1]][0][keys[0]],"original")
            return calls,result

    def test_overlap_preserves_results_and_stops_at_15(self):
        self.assertEqual(self.collect(True),self.collect(False))

    def test_per_host_spacing_and_one_robots_check(self):
        c = Client(.025)
        stamps = []
        def fake(session,url,**kwargs):
            stamps.append((url,time.monotonic()))
            time.sleep(.005)
            return SimpleNamespace(status_code=200,is_redirect=False,content=b"OK",text="User-agent: *\nAllow: /")
        with patch("requests.Session.get",fake), ThreadPoolExecutor(2) as pool:
            list(pool.map(c.get,["https://pfaf.org/a","https://pfaf.org/b"]))
        self.assertEqual(c.requests,3)
        self.assertTrue(stamps[0][0].endswith("robots.txt"))
        self.assertTrue(all(b[1]-a[1]>=.024 for a,b in zip(stamps,stamps[1:])))

    def test_interruption_during_rhs_selection(self):
        names = ["Rosa alba","Rosa canina","Rosa rubra"]
        args = SimpleNamespace(min_plants=3,refresh_index=False,verbose=False,every=1,overnight=True)
        client = Client(2)
        calls = []
        def fake(c,source,name,index,known):
            calls.append((source,name))
            if source=="RHS":
                if name==names[-1] and calls.count((source,name))==1:
                    raise KeyboardInterrupt
                return "url",dict.fromkeys(list(script.FIELDS.values())[:10],"value")
            return None,{}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), patch.object(script,"lookup",fake), patch.object(script,"rhs_index",return_value=dict.fromkeys(names,["url"])):
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            params = db,Path(tmp),names,args,client
            with self.assertRaises(KeyboardInterrupt):
                script.execute(*params)
            committed = list(db.execute("select source,name from checks"))
            self.assertFalse(client.cancel.is_set())
            self.assertEqual(script.execute(*params),3)
            for pair in committed:
                self.assertEqual(calls.count(pair),1)
            self.assertEqual(db.execute("select count(*) from finished").fetchone()[0],3)
