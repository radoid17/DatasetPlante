"""Build the reusable species index from project archives without editing list.txt."""
import csv
import gzip
import io
import json
import re
import sqlite3
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW = ROOT.parent / "data" / "raw"
LIST = ROOT.parent / "list.txt"
INDEX = ROOT / "catalog.sqlite3"
FILES = ("gbif_simple.txt.gz", "wcvp.zip", "inat_taxonomy.dwca.zip")
FIELDS = {
    1:"scientific_name", 2:"common_name_ro", 3:"common_name_en", 4:"scientific_synonyms",
    5:"family", 6:"genus", 7:"order", 8:"taxonomic_status", 9:"native_regions",
    10:"introduced_regions", 11:"observed_countries", 12:"natural_habitat", 33:"images",
    69:"fungal_diseases", 70:"bacterial_diseases", 71:"viral_diseases", 72:"insect_pests",
    73:"other_pests", 74:"symptoms", 75:"problem_management"
}
MINIMUM = 10
HIGH = 15


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_names():
    return list(dict.fromkeys(x.strip() for x in LIST.read_text(encoding="utf-8-sig").splitlines() if x.strip()))


def gbif(names):
    wanted = {n.encode():n for n in names}
    matches = defaultdict(list)
    synonyms = defaultdict(set)
    ranks = {}
    with gzip.open(RAW/FILES[0]) as stream:
        for line in stream:
            if b"\tSYNONYM\tSPECIES\t" in line:
                row = line.split(b"\t",20)
                if (row[10:12]==[b"6",b"7707728"] and row[1]==row[16]
                    and re.fullmatch(rb"[A-Z][a-z-]+ [a-z-]+",row[19])):
                    synonyms[row[16]].add(row[19].decode())
                continue
            if b"\tACCEPTED\t" not in line:
                continue
            row = line.split(b"\t",21)
            if len(row)<21 or row[4]!=b"ACCEPTED" or row[10:12]!=[b"6",b"7707728"]:
                continue
            if row[5] in (b"ORDER",b"FAMILY"):
                ranks[row[0]] = row[19].decode("utf-8")
            elif row[5]==b"SPECIES" and row[19] in wanted:
                matches[wanted[row[19]]].append((row[0].decode(),row[13],row[14],row[20].decode()))
    out = {}
    for name,ids in matches.items():
        if len(ids)!=1:
            continue
        key,order,family,genus = ids[0]
        values = {1:name,4:sorted(synonyms.get(key.encode(),set())-{name}),
                  5:ranks.get(family),6:genus,7:ranks.get(order),8:"accepted"}
        out[name] = (key,{k:v for k,v in values.items() if v and v!="\\N"})
    return out


def rows(z,filename,separator=","):
    with z.open(filename) as data, io.TextIOWrapper(data,encoding="utf-8-sig",newline="") as stream:
        yield from csv.DictReader(stream,delimiter=separator,quoting=csv.QUOTE_NONE if separator=="|" else csv.QUOTE_MINIMAL)


def kew(names,backbone):
    accepted, synonyms = {},defaultdict(set)
    duplicates = set()
    with zipfile.ZipFile(RAW/FILES[1]) as z:
        with z.open("wcvp_names.csv") as f:
            headers = f.readline().decode("utf-8-sig").strip().split("|")
            assert headers[21]=="taxon_name" and headers[23]=="accepted_plant_name_id"
            for line in f:
                if b"|Species|" not in line:
                    continue
                r = line.rstrip(b"\r\n").split(b"|")
                if len(r)!=len(headers) or r[2]!=b"Species" or r[5] or r[7]:
                    continue
                name = r[21].decode()
                if r[3]==b"Accepted" and name in names:
                    if name in accepted:
                        duplicates.add(name)
                    family = r[4].decode()
                    if name in backbone and backbone[name][1].get(5,family)!=family:
                        continue
                    accepted[name] = (r[0],r[28].decode(),family,r[6].decode())
                elif r[3]==b"Synonym" and r[23] and name:
                    synonyms[r[23]].add(name)
        by_id = {}
        result = {}
        for name,(ident,powo,family,genus) in accepted.items():
            if name in duplicates:
                continue
            by_id[ident.decode()] = name
            result[name] = (powo,ident.decode(),{1:name,4:sorted(synonyms.get(ident,set())-{name}),5:family,
                                                 6:genus,8:"accepted",9:set(),10:set()})
        del synonyms
        with z.open("wcvp_distribution.csv") as f:
            h = f.readline().decode("utf-8-sig").strip().split("|")
            assert h[7:]==["area","introduced","extinct","location_doubtful"]
            for line in f:
                r = line.rstrip(b"\r\n").split(b"|")
                if len(r)!=11 or r[9:]!=[b"0",b"0"] or r[8] not in (b"0",b"1") or not r[7]:
                    continue
                name = by_id.get(r[1].decode())
                if name:
                    result[name][2][9+int(r[8])].add(r[7].decode())
    for _,_,values in result.values():
        for k in (9,10):
            values[k] = sorted(values[k])
    return result


def inat(names,backbone):
    result,duplicates = {},set()
    with zipfile.ZipFile(RAW/FILES[2]) as z:
        with z.open("taxa.csv") as f:
            for line in f:
                if b",Plantae," not in line or b",species," not in line:
                    continue
                r = next(csv.reader([line.decode("utf-8")]))
                if len(r)!=16 or r[4]!="Plantae" or r[14]!="species" or r[13] not in names:
                    continue
                name = r[13]
                if name in result:
                    duplicates.add(name)
                if name in backbone and r[8] and backbone[name][1].get(5,r[8])!=r[8]:
                    continue
                result[name] = (r[0],{2:set(),3:set(),5:r[8],6:r[9],7:r[7]})
        for name in duplicates:
            result.pop(name,None)
        lookup = {ident:fields for ident,fields in result.values()}
        for k,lang,code in [(2,"romanian","ro"),(3,"english","en")]:
            for row in rows(z,f"VernacularNames-{lang}.csv"):
                if row["id"] in lookup and row["language"]==code and row["vernacularName"].strip():
                    lookup[row["id"]][k].add(row["vernacularName"].strip())
    for _,fields in result.values():
        for k in [2,3]:
            fields[k] = sorted(fields[k])
    return result


def build():
    names = set(read_names())
    print("Indexing GBIF Backbone",flush=True)
    b = gbif(names)
    print(f"GBIF {len(b):,} | indexing Kew WCVP",flush=True)
    k = kew(names,b)
    print(f"Kew {len(k):,} | indexing iNaturalist",flush=True)
    i = inat(names,b)
    print(f"iNaturalist {len(i):,} | saving species index",flush=True)
    tmp = INDEX.with_suffix(".building")
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(tmp)
    try:
        db.execute("CREATE TABLE plants(name TEXT PRIMARY KEY, gbif TEXT, evidence TEXT)")
        stamp = timestamp()
        with db:
            for name in sorted(names):
                sources,used = [],set()
                def add(label,url,fields,archive,**extra):
                    fresh = {FIELDS[n]:v for n,v in fields.items() if n not in used and v}
                    if label=="Kew WCVP" and fields.get(4) and name in b:
                        extra_names=sorted(set(fields[4])-set(b[name][1].get(4,[])))
                        if extra_names:
                            fresh[FIELDS[4]]=extra_names
                    used.update(n for n,v in fields.items() if v)
                    if fresh:
                        sources.append(dict(source=label,url=url,accessed_utc=stamp,archive=archive,fields=fresh,**extra))
                key = None
                if name in b:
                    key,values = b[name]
                    add("GBIF Backbone","https://www.gbif.org/species/"+key,values,FILES[0])
                if name in k:
                    pid,wid,values = k[name]
                    link = ("https://powo.science.kew.org/taxon/urn:lsid:ipni.org:names:"+pid if pid and pid[0].isdigit()
                            else "https://sftp.kew.org/pub/data-repositories/WCVP/")
                    add("Kew WCVP",link,values,FILES[1],plant_name_id=wid)
                if name in i:
                    ident,values = i[name]
                    add("iNaturalist","https://www.inaturalist.org/taxa/"+ident,values,FILES[2])
                db.execute("INSERT INTO plants VALUES(?,?,?)",(name,key,json.dumps(sources,ensure_ascii=False)))
    finally:
        db.close()
    tmp.replace(INDEX)
    print("Ready",flush=True)


if __name__=="__main__":
    build()
