import json
import sqlite3
import unittest
from unittest.mock import Mock
from sources import HTTP, GBIF, SourceError, evidence
from photos import grouped_photos
import script


class Fixes(unittest.TestCase):
    def test_media(self):
        media = dict(identifier="https://example.org/a",creator="A",license="https://creativecommons.org/licenses/by/4.0/",type="StillImage")
        item = dict(speciesKey=1,key=10,occurrenceStatus="DETECTED",basisOfRecord="HUMAN_OBSERVATION",media=[media])
        http = Mock()
        http.get.return_value = json.dumps(dict(results=[item,dict(item,speciesKey=2,occurrenceStatus="ABSENT"),
            dict(item,speciesKey=3,media=[dict(media,license="all rights reserved")]),
            dict(item,speciesKey=4,media=[dict(media,creator=None)])]))
        self.assertEqual(list(grouped_photos(http,[(str(k),k) for k in range(1,6)])),["1"])

    def test_no_country_leakage(self):
        http=Mock()
        media=dict(identifier="https://example.org/a",creator="A",license="https://creativecommons.org/licenses/by/4.0/",type="StillImage")
        base=dict(key=10,occurrenceStatus="DETECTED",basisOfRecord="HUMAN_OBSERVATION",media=[media])
        http.get.return_value=json.dumps(dict(results=[dict(base,speciesKey=1,countryCode="RO"),
            dict(base,speciesKey=2,countryCode="DE")],facets=[dict(field="COUNTRY",counts=[dict(name="US",count=4)])]))
        plants=[("first",1),("second",2)]
        hits=grouped_photos(http,plants,True)
        self.assertEqual(hits["first"]["fields"]["observed_countries"],["RO"])
        self.assertEqual(hits["second"]["fields"]["observed_countries"],["DE"])
        self.assertIn("hasGeospatialIssue=false",hits["first"]["url"])
        self.assertNotIn("observed_countries",grouped_photos(http,plants)["first"]["fields"])

    def test_backoff(self):
        stop = Mock()
        stop.wait.return_value = False
        h = HTTP(2,stop)
        h.log = Mock()
        h.session.get = Mock(side_effect=[Mock(status_code=429,headers={"Retry-After":"23"}),Mock(status_code=200)])
        self.assertEqual(h.request(GBIF,2,False).status_code,200)
        stop.wait.assert_any_call(23)
        self.assertEqual(h.count,2)
        h.session.get = Mock(return_value=Mock(status_code=403))
        self.assertEqual(h.request(GBIF,2,False).status_code,403)
        self.assertEqual(h.session.get.call_count,1)
        h.session.get = Mock(return_value=Mock(status_code=429,headers={}))
        with self.assertRaises(SourceError):
            h.request(GBIF,2,False)
        self.assertEqual(h.session.get.call_count,3)

    def test_rate_recovery(self):
        stop = Mock()
        stop.wait.return_value = False
        h = HTTP(2,stop)
        h.log = Mock()
        limited = Mock(status_code=429,headers={"Retry-After":"3"})
        ok = Mock(status_code=200)
        h.session.get = Mock(side_effect=[limited,ok]*3+[ok]*29)
        for _ in range(3):
            h.request(GBIF,2,False)
        host = "api.gbif.org"
        self.assertEqual(h.cooldown[host],16)
        for count,interval in [(9,8),(10,4),(10,2)]:
            for _ in range(count):
                h.request(GBIF,2,False)
            self.assertEqual(h.cooldown.get(host,2),interval)
        self.assertNotIn(host,h.cooldown)

    def test_pest(self):
        pest = dict(associated_taxon="Liriomyza huidobrensis",eppo_code="LIRIHU")
        def row():
            return script.supplement(script.merge("A b",[evidence("EPPO Global Database","url",{72:[pest]})]))
        good = row()
        self.assertEqual(good["field_count"],2)
        self.assertEqual(script.supplement(good),good)
        pest["eppo_code"]="XXXX"
        self.assertEqual(row()["field_count"],1)

    def test_migration(self):
        db = sqlite3.connect(":memory:")
        script.init(db,[])
        db.execute("delete from meta where key='photos_v2'")
        for remaining in [0,1]:
            db.execute("insert into checks values('abc','GBIF photos','null')")
            script.init(db,[])
            self.assertEqual(db.execute("select count(*) from checks").fetchone()[0],remaining)
        script.store(db,dict(repair=False,position=1200))
        script.store(db,dict(repair=True,position=50))
        self.assertEqual(json.loads(db.execute("select payload from meta where key='run'").fetchone()[0])["position"],1200)
        db.close()
