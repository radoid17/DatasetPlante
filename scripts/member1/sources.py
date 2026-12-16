"""Public observations, image metadata, names and descriptive plant profiles."""
import json
import re
import time
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urljoin, urlsplit, urlencode
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from catalog import FIELDS, timestamp

GBIF = "https://api.gbif.org/v1/"
WIKI = "https://en.wikipedia.org/wiki/"
BOT = "StudentFloraIndex"
ALLOWED = {"api.gbif.org","en.wikipedia.org","zenodo.org","www.zenodo.org"}


class SourceError(Exception):
    pass


def retry_seconds(header,attempt):
    """Wait at least the server interval, including HTTP-date Retry-After."""
    try:
        seconds = int(header)
    except (ValueError,TypeError):
        try:
            seconds = parsedate_to_datetime(header).timestamp()-time.time()
        except (ValueError,TypeError,AttributeError,OverflowError):
            seconds = 60
    return max(seconds,5*2**attempt)


class HTTP:
    """One sequential worker per host. Back off on temporary limits."""
    def __init__(self,delay,stop,contact=""):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = BOT+"/1.0 (academic plant inventory"+("; "+contact if contact else "")+")"
        self.last = {}
        self.rules = {}
        self.delay = delay
        self.stop = stop
        self.count = 0
        self.log = print
        self.cooldown = {}
        self.successes = {}

    def request(self,url,delay,bulk):
        host = urlsplit(url).netloc
        for attempt in range(3):
            if self.stop.wait(max(0,self.last.get(host,0)+max(delay,self.cooldown.get(host,0))-time.monotonic())):
                raise SourceError("Cancelled")
            received = None
            try:
                self.count += 1
                r = self.session.get(url,timeout=(10,120 if bulk else 35),allow_redirects=False)
                received = time.monotonic()
                if r.status_code==429 or (r.status_code==503 and "Retry-After" in r.headers):
                    self.successes[host] = 0
                    self.cooldown[host] = min(60,max(delay*2,self.cooldown.get(host,0)*2))
                    pause = max(delay,self.cooldown[host],retry_seconds(r.headers.get("Retry-After"),attempt))
                    if attempt==2:
                        raise SourceError(f"Repeated HTTP {r.status_code} at {host}, wait at least {pause:.0f}s before retrying")
                    self.log(f"{host} HTTP {r.status_code} | waiting {pause:.0f}s before retry {attempt+1}/2")
                    if self.stop.wait(pause):
                        raise SourceError("Cancelled")
                    continue
                if r.status_code==200 and host in self.cooldown:
                    self.successes[host] = self.successes.get(host,0)+1
                    if self.successes[host]>=10:
                        self.successes[host] = 0
                        interval = max(delay,self.cooldown[host]/2)
                        if interval<=delay:
                            del self.cooldown[host]
                        else:
                            self.cooldown[host] = interval
                        self.log(f"{host} | 10 successful responses | interval {interval:g}s")
                elif r.status_code!=200:
                    self.successes[host] = 0
                if r.status_code not in (500,502,503,504):
                    return r
            except requests.RequestException as error:
                self.successes[host] = 0
                if attempt==2:
                    raise SourceError(str(error)) from error
            finally:
                # Count the server's requested wait toward the per-host interval.
                self.last[host] = received if received is not None else time.monotonic()
            if attempt<2 and self.stop.wait(2**(attempt+1)):
                raise SourceError("Cancelled")
        raise SourceError("Repeated server errors: "+host)

    def get(self,url,bulk=False):
        first = urlsplit(url).netloc.removeprefix("www.")
        for _ in range(6):
            parts = urlsplit(url)
            host = parts.netloc
            if parts.scheme!="https" or host not in ALLOWED or host.removeprefix("www.")!=first:
                raise SourceError("Unexpected redirect: "+url)
            if host not in self.rules:
                robot = self.request("https://"+host+"/robots.txt",self.delay,False)
                rule = RobotFileParser()
                if robot.status_code in (404,410):
                    rule.parse([])
                elif robot.status_code==200 and "<html" not in robot.text.lower():
                    rule.parse(robot.text.splitlines())
                else:
                    raise SourceError(f"Unable to verify robots.txt for {host}, HTTP {robot.status_code}")
                self.rules[host] = rule
            rule = self.rules[host]
            if not rule.can_fetch(BOT,url):
                raise SourceError("Disallowed by robots.txt: "+url)
            rate = rule.request_rate(BOT)
            r = self.request(url,max(self.delay,rule.crawl_delay(BOT) or 0,rate.seconds/rate.requests if rate else 0),bulk)
            if r.is_redirect:
                url = urljoin(url,r.headers["Location"])
                continue
            if r.status_code in (404,410):
                return None
            if r.status_code!=200:
                raise SourceError(f"HTTP {r.status_code} {host}, Retry-After {r.headers.get('Retry-After','unspecified')}")
            if not r.content or re.search(rb"<title[^>]*>\s*(?:access denied|just a moment|captcha|attention required)",r.content,re.I):
                raise SourceError("Unexpected response from "+host)
            return r.content
        raise SourceError("Redirect limit reached")


def evidence(label,url,values,**metadata):
    return dict(source=label,url=url,accessed_utc=timestamp(),
                fields={FIELDS[k]:v for k,v in values.items() if v},**metadata)


def common_names(data,key,name):
    values = {2:set(),3:set()}
    for item in data["results"]:
        if str(item.get("taxonKey"))!=str(key):
            continue
        lang = str(item.get("language","")).lower()
        field = {"ro":2,"ron":2,"rum":2,"en":3,"eng":3}.get(lang)
        value = (item.get("vernacularName") or "").strip()
        if field and value and value.casefold()!=name.casefold():
            values[field].add(value)
    return {k:sorted(v) for k,v in values.items() if v}


def photo_license(url):
    return bool(re.fullmatch(r"https?://creativecommons\.org/(?:publicdomain/zero|licenses/by(?:-sa)?)/\d+\.\d+/?",url or "",re.I))


def observations(data,key):
    countries,photos = set(),{}
    for facet in data.get("facets",[]):
        if facet.get("field")=="COUNTRY":
            countries.update(item["name"] for item in facet["counts"]
                             if item["count"]>0 and re.fullmatch("[A-Z]{2}",item["name"]))
    for item in data["results"]:
        if str(item.get("speciesKey"))!=str(key) or item.get("occurrenceStatus") not in {"PRESENT","DETECTED"}:
            continue
        if item.get("basisOfRecord")!="HUMAN_OBSERVATION":
            continue
        cc = item.get("countryCode","")
        if re.fullmatch("[A-Z]{2}",cc or ""):
            countries.add(cc)
        for media in item.get("media",[]):
            url = media.get("identifier") or ""
            creator = media.get("creator") or media.get("rightsHolder")
            license_url = media.get("license")
            if (media.get("type")=="StillImage" and url.startswith("https://") and
                    photo_license(license_url) and creator and item.get("key") and len(photos)<3):
                photos[url] = {"url":url,"creator":creator,"license":license_url,
                               "occurrence":"https://www.gbif.org/occurrence/"+str(item["key"])}
    return {k:v for k,v in [(11,sorted(countries)),(33,list(photos.values()))] if v}


def gbif_query(http,source,name,key):
    if not key:
        return None
    if source=="GBIF names":
        url = GBIF+f"species/{key}/vernacularNames?limit=1000"
        raw = http.get(url)
        values = common_names(json.loads(raw),key,name) if raw else {}
    else:
        params = dict(taxonKey=key,basisOfRecord="HUMAN_OBSERVATION",occurrenceStatus="PRESENT",
                      hasCoordinate="true",hasGeospatialIssue="false",limit=15)
        if source=="GBIF photos":
            params.update(mediaType="StillImage",license=["CC_BY_4_0","CC0_1_0"],limit=25)
        else:
            params.update(facet="country",facetLimit=300)
        url = GBIF+"occurrence/search?"+urlencode(params,doseq=True)
        raw = http.get(url)
        values = observations(json.loads(raw),key) if raw else {}
        if source=="GBIF photos":
            values.pop(11,None)
    return evidence(source,url,values) if values else None


# Exact terms within a plant-health context. Never use a generic disease name
# to infer a causal group (for example, downy mildew is not a true fungus).
TERMS = {
    69:r"powdery mildews?|(?:rose|leaf|stem|stripe|white pine blister|black|brown|wheat) rust|grey mou?ld|gray mold|apple scab|fusarium wilt|verticillium wilt|black spot of rose|corn smut|common smut|anthracnose|northern corn leaf blight",
    70:r"fire blight|bacterial (?:leaf spot|wilt|canker|blight|speck|soft rot|leaf streak|leaf scorch)|crown gall",
    71:r"(?:(?:tobacco|tomato|cucumber|alfalfa|cauliflower|maize|barley|papaya|potato|bean|tomato yellow) )?(?:mosaic|leaf curl|yellow dwarf|ringspot|spotted wilt|streak) virus(?:es)?|potato virus [xyas]",
    72:r"aphids?|leafhoppers?|scale insects?|whiteflies|whitefly|caterpillars?|thrips|mealybugs?|flea beetles?|weevils?|sawflies|sawfly|gall wasps?|leaf miners?|corn borers?|potato beetles?|cutworms?|fruit flies|stem borers?",
    73:r"(?:red |two-spotted )?spider mites?|gall mites?|russet mites?|eriophyid mites?|root[- ]knot nematodes?|cyst nematodes?|slugs?|snails?",
    74:r"wilting|leaf distortion|distorted leaves|defoliation|stunted growth|yellowing of (?:the )?leaves|leaf yellowing|chlorosis|premature leaf drop|leaf curling|necrotic spots|dark lesions|leaf galls?|necrosis of leaves|leaf necrosis|shrivelling",
    75:r"crop rotation|disease-resistant cultivars|resistant varieties|removal of infected leaves|removal of diseased branches|biological control|integrated pest management"
}
HABITATS = r"\b(?:woodlands?|forests?|meadows?|prairies?|grasslands?|marshes|marsh|wetlands?|swamps?|shrublands?|savannas?|hedgerows?|riverbanks?|river banks?|dunes?|bogs?|peatlands?|heathlands?|rocky slopes?|stream banks?|floodplains?|deserts?|thickets?|scrubland|mountain slopes?|roadsides?|waste ground|disturbed ground|dry open areas|foothills)\b"


def wiki_profile(raw,name,links=None):
    soup = BeautifulSoup(raw,"html.parser")
    # Redirects to common names are valid only if the taxobox confirms the binomial.
    taxa = [x.get_text(" ",strip=True) for x in soup.select(".taxobox .binomial, .taxobox .taxon, .infobox.biota .binomial, .infobox.biota .taxon")]
    for cell in soup.select("table.infobox th,table.taxobox th"):
        if cell.get_text(" ",strip=True).lower()=="binomial name":
            row = cell.find_parent("tr").find_next_sibling("tr")
            if row and row.find("i"):
                taxa.append(row.find("i").get_text(" ",strip=True))
    if not any(" ".join(t.split()).casefold()==name.casefold() for t in taxa):
        return None
    for bad in soup.select("sup, table, nav, aside, footer, .reflist, .navbox, .reference, .mw-editsection"):
        bad.decompose()
    results = {k:set() for k in (12,*TERMS)}
    root = soup.select_one(".mw-parser-output") or soup.body or soup
    section = ""
    for tag in root.select("h2,h3,h4,p,li,div.hatnote"):
        text = " ".join(tag.get_text(" ",strip=True).split())
        if tag.name.startswith("h"):
            section = text.casefold()
            if section in {"references","external links","further reading","notes","bibliography"}:
                break
            continue
        if tag.name=="li" and tag.find(["p","li"]):
            continue
        if links is not None and re.search("pest|disease|pathology",section):
            for a in tag.select("a[href]"):
                m = re.fullmatch(r"(?:/wiki/|\./)(List_of_[A-Za-z_-]+_diseases)",a["href"])
                if m:
                    links.add(WIKI+m[1])
        for sentence in re.split(r"(?<=[.!?])\s+",text):
            if (len(sentence)>550 or re.search(r"\b(?:not|never|no known|rarely|unlikely|resistant to|immune to|free from|mistaken for|unconfirmed|compared to)\b",sentence,re.I)):
                continue
            if ("habitat" in section or re.search(r"\b(?:found in|grows? (?:in|on)|occurs? in|inhabits?|native to|common in)\b",sentence,re.I)) and not re.search(r"gardens?|plantations?|cultivated",sentence,re.I):
                results[12].update(t.lower() for t in re.findall(HABITATS,sentence,re.I))
            if not (re.search(r"pests?|diseases?|patholog|infestation",section,re.I) or
                    re.search(r"\b(?:attacked by|susceptible to|affected by|infested by|damaged by|pests? (?:are|include)|diseases? (?:are|include)|symptoms? include)\b",sentence,re.I)):
                continue
            if re.search(r"\b(?:controls?|predators? of|repels?|attracts? beneficial|feeds? on aphids)\b",sentence,re.I):
                continue
            for k,pattern in TERMS.items():
                results[k].update(t.lower() for t in re.findall(r"\b(?:"+pattern+r")\b",sentence,re.I))
    return {k:sorted(v) for k,v in results.items() if v}


def disease_list(raw,name):
    """Only take named disorders from a list that itself identifies the species."""
    soup = BeautifulSoup(raw,"html.parser")
    intro = " ".join(p.get_text(" ",strip=True) for p in soup.find_all("p",limit=4))
    if not re.search(r"\b"+re.escape(name)+r"\b(?!\s+(?:var\.|subsp\.|Group))",intro):
        return {}
    found = {}
    for table in soup.select("table"):
        heading = table.find_previous(["h2","h3"])
        if not heading:
            continue
        label = heading.get_text(" ",strip=True).lower().split("[")[0].strip()
        k = {"bacterial diseases":70,"fungal diseases":69,"viral diseases":71,
             "virus diseases":71}.get(label)
        if not k:
            continue
        for tr in table.select("tr"):
            cells = tr.find_all("td",recursive=False)
            if len(cells)<2:
                continue
            value = cells[0].get_text(" ",strip=True).split("[")[0].strip()
            if 3<len(value)<75 and not re.search(r"downy mildew|late blight|oomycete|common name|disease name|unknown|phytophthora",value,re.I):
                bucket = found.setdefault(k,[])
                if len(bucket)<4 and value not in bucket:
                    bucket.append(value)
    return found


def wikipedia(http,name):
    url = WIKI+quote(name.replace(" ","_"))
    data = http.get(url)
    if not data:
        return None
    links = set()
    values = wiki_profile(data,name,links)
    if values is None:
        return None
    extra = {}
    if len(links)==1 and not {69,70,71} <= values.keys():
        linked_url = next(iter(links))
        raw = http.get(linked_url)
        for k,v in (disease_list(raw,name) if raw else {}).items():
            if k not in values:
                extra[FIELDS[k]] = linked_url
                values[k] = v
    return evidence("Wikipedia (English)",url,values,license="CC BY-SA 4.0",method="species taxobox and context-filtered terms",linked_sources=extra) if values else None
