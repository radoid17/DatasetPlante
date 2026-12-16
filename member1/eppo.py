"""Read the pinned EPPO metadata snapshot. Keep explicit host records only."""
import gzip
import hashlib
import io
import json
import re
from collections import defaultdict
from catalog import ROOT, RAW, FILES, FIELDS, timestamp

URL = "https://zenodo.org/records/23047175/files/eppo.json.gz?download=1"
DIGEST = "20d362fbb706422b21f5724b17ab99a9b17e21faa5240b798fe992f62e76f2c0"
CACHE = ROOT/"eppo-index.json"
PROV = "http://www.w3.org/ns/prov#wasRevisionOf"


def parse(stream, wanted):
    # A /pests row identifies the pest. The host ID is in the request URL.
    labels,links,taxonomy = defaultdict(set),defaultdict(set),defaultdict(set)
    for line in stream:
        if not line.strip():
            continue
        row = json.loads(line)
        m = re.search(r"/taxon/([A-Z0-9]+)/([a-z]+)",row.get(PROV,""))
        if not m:
            continue
        owner,kind = m.groups()
        code = str(row.get("eppocode") or "")
        name = str(row.get("prefname") or "").strip()
        if name and code and name in wanted:
            labels[code].add(name)
        if kind=="overview":
            label = name or row.get("preferred_name")
            if label in wanted:
                labels[owner].add(label)
        if kind=="taxonomy" and name:
            taxonomy[owner].add(name)
        if kind=="pests" and name and code and row.get("class_label","").lower() in {"host","major host","minor host"}:
            links[owner].add((code,name))
    by_name = defaultdict(list)
    for code,plants in labels.items():
        if len(plants)==1 and links.get(code):
            by_name[next(iter(plants))].append(code)
    selected = {n:(ids[0],links[ids[0]]) for n,ids in by_name.items() if len(ids)==1}
    if not selected:
        raise ValueError("No matching EPPO hosts. Check the archive schema.")
    return selected,taxonomy


def classify(ranks):
    for k,groups in [(72,{"Insecta"}),(73,{"Nematoda","Acari","Acariformes","Gastropoda","Trombidiformes","Sarcoptiformes"}),
                     (69,{"Fungi"}),(70,{"Bacteria"}),(71,{"Viruses"})]:
        if ranks.intersection(groups):
            return k


def gbif_groups(wanted):
    # Only species explicitly linked in the archive and exactly classified.
    names = {s.encode("utf-8") for s in wanted}
    groups = {}
    seen = defaultdict(set)
    with gzip.open(RAW/FILES[0]) as data:
        for line in data:
            if b"\tACCEPTED\t" not in line:
                continue
            r = line.split(b"\t",20)
            if len(r)<21 or r[4]!=b"ACCEPTED":
                continue
            if r[5] in {b"KINGDOM",b"PHYLUM",b"CLASS",b"ORDER"}:
                groups[r[0]] = r[19].decode()
            elif r[5]==b"SPECIES" and r[19] in names:
                seen[r[19].decode()].add(tuple(r[10:14]))
    return {name:classify({groups.get(key) for key in next(iter(ids))}) for name,ids in seen.items() if len(ids)==1}


def load(http,names,log):
    if CACHE.is_file():
        return json.loads(CACHE.read_text(encoding="utf-8"))
    log("EPPO | retrieving the 56.5 MB public snapshot once")
    raw = http.get(URL,bulk=True)
    if not raw or hashlib.sha256(raw).hexdigest()!=DIGEST:
        raise ValueError("EPPO file missing or checksum mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        selected,taxonomy = parse(stream,set(names))
    log(f"EPPO | {len(selected):,} exact plants with host records | checking classification")
    missing = {n for _,links in selected.values() for code,n in links if not classify(taxonomy[code])}
    fallback = gbif_groups(missing) if missing else {}
    output = {}
    stamp = timestamp()
    for name,(host,links) in selected.items():
        fields = defaultdict(list)
        for code,label in sorted(links):
            k = classify(taxonomy[code]) or fallback.get(label)
            if k:
                fields[FIELDS[k]].append({"associated_taxon":label,"eppo_code":code})
        if fields:
            output[name] = dict(source="EPPO Global Database",url=f"https://gd.eppo.int/taxon/{host}/pests",
                                snapshot="https://doi.org/10.5281/zenodo.23047175",accessed_utc=stamp,
                                fields=fields)
    if not output:
        raise ValueError("EPPO returned no classified host records")
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(output,ensure_ascii=False),encoding="utf-8")
    tmp.replace(CACHE)
    return output
