"""Recover missing photo references using multi-species GBIF searches."""
import json
from urllib.parse import urlencode

from sources import GBIF, evidence, observations


def grouped_photos(http, plants, sample=False):
    """Match records back to exact GBIF keys. Missing group results are inconclusive."""
    by_key = {str(key):name for name,key in plants if key}
    if not by_key:
        return {}
    params = dict(taxonKey=list(by_key),basisOfRecord="HUMAN_OBSERVATION",
                  mediaType="StillImage",license=["CC_BY_4_0","CC0_1_0"],
                  limit=min(200,12*len(by_key)))
    if sample:
        params.update(occurrenceStatus="PRESENT",hasCoordinate="true",hasGeospatialIssue="false")
    url = GBIF+"occurrence/search?"+urlencode(params,doseq=True)
    raw = http.get(url)
    if not raw:
        return {}
    # Never use a group-wide country facet as evidence for one species.
    data = {"results":json.loads(raw)["results"]}
    hits = {}
    for key,name in by_key.items():
        values = observations(data,key)
        if values.get(33):
            if not sample:
                values.pop(11,None)
            hits[name] = evidence("GBIF photos",url,values,species_key=key,
                                  country_sample=11 in values)
    return hits


def prefetch(http,plants,save,log,sample=False):
    pending = list(plants)
    last_size = None
    for size in (20,10,5):
        if len(pending)<2:
            break
        if last_size and len(pending)==last_size and size>=last_size:
            continue
        last_size = len(pending)
        missed = []
        for i in range(0,len(pending),size):
            group = pending[i:i+size]
            hits = grouped_photos(http,group,sample)
            save(hits)
            missed.extend(row for row in group if row[0] not in hits)
            if i%(size*5)==0 or i+size>=len(pending):
                log(f"GBIF photo groups | {min(i+size,len(pending))}/{len(pending)} | {min(i+size,len(pending))-len(missed)} with photos")
        pending = missed
    return pending
