import io,sqlite3,tempfile,unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import script
import enrich
from profiles import extract,FIELDS
from sources import rhs_index,Blocked

class Test(unittest.TestCase):
    def test_overnight(self):
        names=["Rosa alba","Rosa canina","Rosa rubra"]
        opts=SimpleNamespace(min_plants=2,batch_size=1,refresh_index=False,verbose=False,every=1,overnight=True)
        calls=[]
        def fake(client,source,name,index,known):
            calls.append((source,name))
            if source=="RHS":
                if len(calls)==1:
                    raise script.Unavailable("network")
                if len(calls)==2:
                    raise script.RateLimited("rhs",429,"600")
                return "url",dict.fromkeys(list(FIELDS.values())[:10],"test")
            if source=="NC State" and name==names[0]:
                raise script.Unavailable("timeout")
            if source=="Oregon State" and calls.count((source,name))==1 and name==names[0]:
                raise KeyboardInterrupt
            return None,{}
        with tempfile.TemporaryDirectory() as d,patch.object(script,"lookup",fake),patch.object(script,"rhs_index",return_value=dict.fromkeys(names,["url"])),patch.object(script.time,"sleep") as sleep,redirect_stdout(io.StringIO()):
            db=sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            def run():
                script.run_batches(db,Path(d),names,opts,SimpleNamespace(requests=0))
            with self.assertRaises(KeyboardInterrupt):
                run()
            self.assertEqual([x.args[0] for x in sleep.call_args_list],[60,600])
            run()
            self.assertEqual(calls.count(("NC State",names[0])),1)
            self.assertNotIn(("NC State",names[1]),calls)
            self.assertIn(("Plant Care Book",names[1]),calls)
            self.assertEqual(db.execute("select count(*) from finished").fetchone()[0],2)
            run()
            self.assertIn(("NC State",names[2]),calls)

    def test_plant_care_book(self):
        body="""<h1>Basil Care</h1><i>Ocimum basilicum</i><h2>Monthly care calendar</h2>
        <h3>March</h3><ul><li><strong>Fertilizing:</strong> Apply a balanced fertilizer.</li></ul>
        <div>May</div><ul><li>Watering: Water twice a week.</li><li>Pruning: Trim tips.</li></ul>"""
        r=extract("Plant Care Book","Ocimum basilicum",body,{"fertilizer_requirement"})
        self.assertIn("May",r["watering_frequency"])
        self.assertIn("March",r["fertilizing_period"])
        self.assertEqual(len(r),5)
        self.assertNotIn("fertilizer_requirement",r)
        self.assertIsNone(extract("Plant Care Book","Ocimum basilicum",body.replace("</i>"," 'Red'</i>")))
        for key,value in [("fertilizer_requirement","Useful for feeding chickens."),
                          ("water_quantity","Cover with 30 inches of water.")]:
            self.assertFalse(script.valid_evidence(key,value))

    def test_run_resume(self):
        names=["Rosa "+s for s in ("alba","canina","rubra","b","c")]
        opts=SimpleNamespace(min_plants=5,batch_size=2,refresh_index=False,verbose=False,every=5)
        called=[]
        def fake(client,source,name,index,known):
            if source=="RHS":
                called.append(name)
                if len(called)==4:
                    raise Blocked("pause")
                return "url",dict.fromkeys(list(FIELDS.values())[:10],"test")
            return None,{}
        with tempfile.TemporaryDirectory() as d,patch.object(script,"lookup",fake),patch.object(script,"rhs_index",return_value=dict.fromkeys(names,["url"])),redirect_stdout(io.StringIO()):
            db=sqlite3.connect(":memory:")
            args=db,Path(d),names,opts,SimpleNamespace(requests=0)
            with self.assertRaises(Blocked):
                script.run_batches(*args)
            self.assertEqual(len(script.read_output(Path(d)/"plants_10_14.jsonl",10)),2)
            script.run_batches(*args)
            self.assertEqual(called,names[:4]+names[3:])
            self.assertEqual(db.execute("select count(*) from finished").fetchone()[0],5)
            self.assertFalse(db.execute("select * from run_goal").fetchall())
            db.close()
    def test_new_sources(self):
        body="<h1>Juniperus communis</h1><ul><li>Conifer, evergreen, 5-10 ft (1.5-3 m) high.</li><li>Sun.</li><li>Hardy to USDA Zone 2</li><li>Cultivars<ul><li>Water weekly.</li></ul></li></ul>"
        self.assertEqual(extract("Oregon State","Juniperus communis",body,{"mature_height"}),{"foliage_persistence":"evergreen","light_requirement":"Sun","hardiness":"Hardy to USDA Zone 2"})
        body="<h1>Ricinus communis</h1><p>Grown in containers as an annual.</p><p>Insects feed on its leaves in May.</p><p>Plant in 30cm water depth.</p>"
        self.assertEqual(list(extract("Gardeners World","Ricinus communis",body)),["container_suitability"])
        body="<title>Zea mays (Corn) | North Carolina Extension Gardener Plant Toolbox</title><h1>Plant Toolbox</h1><dt>Maintenance:</dt><dd>Low</dd>"
        self.assertEqual(extract("NC State","Zea mays",body),{"maintenance":"Low"})

    def test_upgrade(self):
        keys=list(FIELDS.values())
        name="Rosa canina"
        with tempfile.TemporaryDirectory() as d,redirect_stdout(io.StringIO()):
            db=sqlite3.connect(":memory:")
            db.executescript("create table checks(name,source,url,fields,checked,primary key(name,source));create table finished(name);create table cache(key,payload);")
            db.execute("insert into finished values(?)",(name,))
            db.execute("insert into checks values(?,?,?,?,?)",(name,"RHS","url",script.json.dumps({**dict.fromkeys(keys[:14],"old"),keys[12]:"Apply balanced fertilizer",keys[13]:"Balanced fertilizer"}),"date"))
            db.execute("insert into checks values(?,?,?,?,?)",(name,"NC State",None,"{}","date"))
            args=db,Path(d),{name},SimpleNamespace(verbose=False)
            enrich.enrich(*args,offline=True)
            partial=Path(d)/"plants_10_14.jsonl"
            self.assertIn(name,script.read_output(partial,10))
            with patch.object(enrich,"lookup",return_value=("new_url",{keys[0]:"conflict",keys[14]:"Feed in spring"})) as lookup:
                enrich.enrich(*args)
                enrich.enrich(*args)
                self.assertEqual(lookup.call_count,1)
            self.assertFalse(script.read_output(partial,10))
            row=script.read_output(Path(d)/"plants.jsonl")[name]
            self.assertEqual(row["fields"][keys[0]],"old")
            self.assertEqual(row["field_count"],15)
            db.close()
    def test_rhs(self):
        html="""<h1>Tulipa sylvestris (15)</h1><h2>Max Height</h2><p>0.1-0.5 metres</p>
        <dt>Time to maturity</dt><dd>1-2 years</dd><p>Hardiness</p><p>H7: cold</p><p>H6</p>
        <table><tr><th>Season</th><th>Flower</th></tr><tr><th>Spring</th><td>Yellow</td></tr></table>
        <h3>Cultivation</h3><p>Feed with balanced liquid fertilizer weekly in spring. Water weekly with 2 litres of water.</p>
        <h3>Propagation</h3><p>Sow in pots.</p><h3>Pruning</h3><p>Deadhead after flowering.</p><h3>Pests</h3>"""
        result=extract("RHS","Tulipa sylvestris",html)
        self.assertEqual(result["hardiness"],"RHS H6")
        self.assertEqual(result["flowering_period"],"Spring")
        self.assertEqual(len(result),11,result)
        self.assertIsNone(extract("RHS","Tulipa sylvestris",html.replace("(15)","'Garden'")))
        self.assertIsNone(extract("RHS","Tulipa sylvestris",html+"<p>Name Status</p><p>Synonym</p>"))
    def test_nc(self):
        html="""<h1>Rosa canina</h1><dl><dt>Light:</dt><dd>Full sun (6 or more hours of direct sunlight a day)</dd>
        <dt>Maintenance:</dt><dd>Low</dd><dt>Landscape Location:</dt><dd>Container</dd></dl>"""
        self.assertEqual(len(extract("NC State","Rosa canina",html)),4)
    def test_more(self):
        html="<h1>Salix rorida</h1><h2>Physical Characteristics</h2><p>A deciduous tree growing to 12 m by 5 m in flower in May.</p><h2>Synonyms</h2>"
        self.assertEqual(len(extract("PFAF","Salix rorida",html)),4)
        html="<h1>Salix rorida</h1><td>Habit</td><td>Deciduous Tree</td><td>Height</td><td>10.00 m</td>"
        self.assertEqual(len(extract("Useful Plants","Salix rorida",html)),2)
    def test_index(self):
        xml=b'<urlset xmlns="urn:test"><url><loc>https://www.rhs.org.uk/plants/1/rosa-canina/details</loc></url><url><loc>https://www.rhs.org.uk/plants/2/rosa-canina-red/details</loc></url></urlset>'
        data=rhs_index(SimpleNamespace(get=lambda url:(xml,url)),["Rosa canina"],lambda msg:None)
        self.assertEqual(len(data["Rosa canina"]),1)
    def test_batches(self):
        names=["Rosa missing","Rosa alba","Rosa canina","Rosa rubra","Rosa test"]
        calls=[]
        keys=list(FIELDS.values())
        def fake(client,source,name,index,known):
            calls.append((source,name))
            if name==names[0]:
                return None,{}
            if name==names[2] and source=="PFAF" and calls.count((source,name))==1:
                raise Blocked("pause")
            n=14 if source=="RHS" else 0
            if name==names[1] and source=="NC State":
                n=15
            if name==names[3] and source=="Plant Care Book":
                n=20
            if name==names[4]:
                n=15
            return "url",{key:("Apply balanced fertilizer" if key in keys[12:15] else "evidence") for key in keys[:n]}
        opts=SimpleNamespace(min_plants=3,refresh_index=False,verbose=True,every=1)
        with tempfile.TemporaryDirectory() as d,patch.object(script,"lookup",fake),patch.object(script,"rhs_index",return_value=dict.fromkeys(names,["url"])),redirect_stdout(io.StringIO()):
            db=sqlite3.connect(":memory:")
            args=db,Path(d),names,opts,SimpleNamespace(requests=0)
            out=Path(d)/"plants.jsonl"
            with self.assertRaises(Blocked):
                script.execute(*args)
            self.assertEqual(list(script.read_output(out)),names[1:2])
            script.execute(*args)
            self.assertEqual(list(script.read_output(out)),[names[1],names[3]])
            self.assertNotIn(("PFAF",names[1]),calls)
            self.assertEqual(calls.count(("RHS",names[1])),1)
            calls.clear()
            script.execute(*args)
            self.assertEqual(calls,[("RHS",names[4])])
            self.assertEqual(len(script.read_output(out)),3)
            db.close()

if __name__=="__main__":
    unittest.main()


