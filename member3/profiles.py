"""Conservative, species-level extraction for Member 3. No inferred negatives."""
import re
from bs4 import BeautifulSoup

FIELDS = {
    34:"mature_height",35:"mature_spread",37:"time_to_maturity",40:"foliage_persistence",
    41:"flowering_period",45:"light_requirement",46:"light_duration",47:"aspect",
    53:"hardiness",56:"weather_exposure",57:"watering_frequency",58:"water_quantity",
    59:"fertilizer_requirement",60:"fertilizer_type",61:"fertilizing_period",
    64:"pruning_requirement",65:"pruning_period",68:"maintenance",78:"indoor_suitability",
    79:"container_suitability"
}
MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
WHEN = rf"\b(?:{MONTH}|spring|summer|autumn|winter|fall|growing season|after flowering|after blooming|before new growth|before flowering|dormant season|every \d+ weeks?|monthly|weekly)\b"
def fertilizer_timing(value):
    return re.search(WHEN+r"|\b(?:once|when|after|before|during)\b.{0,50}\b(?:fruits?|buds?|leaves|flowering|blooming|dormancy|growth)\b",value,re.I)

def valid_evidence(key,value):
    if key in (FIELDS[59],FIELDS[60],FIELDS[61]):
        return bool(re.search(r"\b(?:fertili[sz](?:ers?|e|ing)|feed(?:ing)?)\b",value,re.I)
                    and not re.search(r"-feeding|feed(?:s|ing)? on\b|feed(?:s|ing)? (?:the )?(?:birds|chickens|livestock|cattle|animals|poultry)\b|pollination|pollen|insects?|beetles?|caterpillars?",value,re.I))
    if key==FIELDS[58]:
        return not re.search(r"water depth|pond|deep water|water covering|cover with|under water|submerged|water level|water above|standing water|aquatic|waterlogged soil",value,re.I)
    if key==FIELDS[46]:
        return not re.search(r"initiate flowering|photoperiod|short-day|long-day",value,re.I)
    return True

def clean(x):
    return " ".join(x.replace("–","-").replace("−","-").split())

def txt(tag):
    return clean(tag.get_text(" ",strip=True))

def extract(source, name, html, known=()):
    soup = BeautifulSoup(html,"html.parser")
    for t in soup.select("script,style,footer,nav,noscript,svg"):
        t.decompose()
    titles = [txt(t) for t in soup.select("h1")]
    if source=="NC State" and soup.title and "Plant Toolbox" in txt(soup.title):
        titles.append(txt(soup.title).split("|")[0].strip())
    if not titles and soup.title:
        titles = [txt(soup.title).split("|")[0].strip()]
    # Do not silently merge cultivars, subspecies, synonyms or related pages.
    if source=="Plant Care Book":
        heading=soup.find("h1")
        if not heading or not txt(heading).lower().endswith(" care"):
            return None
        # The Latin name follows the common-name heading on this site.
        latin=next((clean(t) for t in heading.find_all_next(string=True)
                    if heading not in t.parents and clean(t)), "")
        if latin.casefold()!=name.casefold():
            return None
        titles=[name]
    suffix = {"Plant Care Book":"","RHS":r"(?:\s*\([0-9A-Za-z]+\))?", "NC State":r"(?:\s*\([^)]*\))?",
              "Oregon State":r"", "Gardeners World":r"",
              "PFAF":r"(?:\s+-\s+.*)?", "Useful Plants":r""}[source]
    if not any(re.fullmatch(re.escape(name)+suffix,t,re.I) for t in titles):
        return None
    lines = [clean(x) for x in soup.stripped_strings if clean(x)]
    values = {}
    def need(k):
        return FIELDS[k] not in known and FIELDS[k] not in values
    def put(k,v):
        if not need(k):
            return
        v = clean(v)
        if v and len(v)<=500 and valid_evidence(FIELDS[k],v) and v.lower() not in ("unknown","n/a","no preference","coming soon","not known","-"):
            values.setdefault(FIELDS[k],v)
    def after(label,pattern,k,limit=1):
        if not need(k):
            return
        for i,s in enumerate(lines):
            if s.rstrip(":").casefold()!=label.casefold():
                continue
            hits=[]
            for v in lines[i+1:i+1+limit]:
                if not re.fullmatch(pattern,v,re.I):
                    break
                hits.append(v)
            if hits:
                put(k,"; ".join(dict.fromkeys(hits)))
    def section(label,stop):
        start = next((i+1 for i,s in enumerate(lines) if s.lower().rstrip(":")==label.lower()),None)
        if start is None:
            return ""
        end = next((i for i in range(start,len(lines)) if lines[i].lower().rstrip(":") in stop),len(lines))
        return " ".join(lines[start:end])[:3500]
    def match(k,pat,body):
        if not need(k):
            return
        m=re.search(pat,body,re.I)
        if m:
            put(k,m.group(0))
    def foliage(body):
        match(40,r"\b(?:semi[- ]?evergreen|semi[- ]?deciduous|evergreen|deciduous)\b",body)
    care=""
    if source=="RHS":
        if re.search(r"\bName Status\s+Synonym\b"," ".join(lines),re.I):
            return None
        for label,k in (("Max Height",34),("Ultimate height",34),("Max Spread",35),("Ultimate spread",35)):
            after(label,r"(?=.*\d).{0,55}(?:metres?|m|cm)",k)
        after("Time to maturity",r"(?=.*\d).{0,50}(?:years?|months?)",37)
        after("Foliage",r"(?:semi[- ]?)?(?:evergreen|deciduous)(?: or (?:evergreen|deciduous))?",40)
        after("Position",r"(?:full sun|partial shade|full shade|deep shade).*",45,3)
        after("Aspect",r"(?:north|south|east|west)[ -]facing.*",47,4)
        after("Exposure",r"(?:exposed|sheltered).*",56)
        for s in lines:
            if re.fullmatch(r"H(?:1[abcABC]|[2-7])",s):
                put(53,"RHS "+s)
        for table in soup.select("table") if need(41) else []:
            rows=table.select("tr")
            if not rows:
                continue
            cols=[txt(c).lower() for c in rows[0].select("td,th")]
            if "flower" not in cols or "season" not in cols:
                continue
            seasons=[]
            for tr in rows[1:]:
                cells=tr.select("th,td")
                if len(cells)<len(cols):
                    continue
                flower=cells[cols.index("flower")]
                season=txt(cells[cols.index("season")])
                if season in ("Spring","Summer","Autumn","Winter") and (txt(flower).strip("-") or flower.select_one("[title],[aria-label],img[alt]")):
                    seasons.append(season)
            put(41,", ".join(seasons))
        care=section("Cultivation",{"propagation","pruning","pests","diseases"})
        places=section("Suggested planting locations and garden types",{"pruning","pests","diseases","propagation"})
        match(79,r"\b(?:patio and container plants|containers?)\b",places)
        match(78,r"\bhouse ?plants?\b",places)
        pruning=section("Pruning",{"pests","diseases","get involved","propagation","related plants"})
        if re.search(r"prun|deadhead|trim|cut back|remove|none required|no need",pruning,re.I):
            put(64,pruning)
            if re.search(WHEN,pruning,re.I) and not re.search("no pruning|not required",pruning,re.I):
                put(65,pruning)
    elif source=="NC State":
        for tag in soup.select("dt"):
            label=txt(tag).rstrip(":")
            parts=[]
            for sib in tag.find_next_siblings():
                if sib.name=="dt":
                    break
                if sib.name=="dd":
                    parts.append(txt(sib))
            body="; ".join(parts)
            if label=="Dimensions":
                for k,what in ((34,"Height"),(35,"Width")):
                    match(k,what+r":\s*[\d. \-]+ft\.(?:\s*[\d.]+ in\.)?(?:\s*-\s*[\d.]+ ft\.(?:\s*[\d.]+ in\.)?)?",body)
            if label=="Light" and (need(45) or need(46)):
                put(45,body)
                if need(46) and re.search(r"\d[^;]{0,40}hours?",body,re.I):
                    put(46,body)
            if label=="Landscape Location":
                match(78,r"\bhouse ?plant\b",body)
                match(79,r"\bcontainer\b",body)
            if label=="Broadleaf Evergreen" or label=="Woody Plant Leaf Characteristics":
                foliage(body)
            if label in ("Maintenance","Flower Bloom Time","USDA Plant Hardiness Zone"):
                put({"Maintenance":68,"Flower Bloom Time":41,"USDA Plant Hardiness Zone":53}[label],body)
        for k,what in ((34,"Height"),(35,"Width")):
            match(k,what+r":\s*\d[\d. ftin-]{1,60}in\."," ".join(lines))
        after("Maintenance",r"low|medium|high",68)
        after("Light",r"(?:full sun|partial shade|deep shade|dappled sunlight|full shade).*",45,5)
        after("Light",r".*\d[^;]{0,40}hours?.*",46,5)
        after("Flower Bloom Time",r"spring|summer|fall|winter",41,4)
        after("USDA Plant Hardiness Zone",r"\d{1,2}[ab]",53,32)
        after("Woody Plant Leaf Characteristics",r"(?:semi[- ]?)?(?:evergreen|deciduous)",40)
        location=section("Landscape Location",{"landscape theme","design feature","attracts","resistance to challenges"})
        match(78,r"\bhouse ?plant\b",location[:350])
        match(79,r"\bcontainer\b",location[:350])
        care=section("Description",{"attributes","cultivars / varieties","cultivars","whole plant traits","insects, diseases, and other plant problems"})
        foliage(care[:240])
    elif source=="Plant Care Book":
        header=next((h for h in soup.select("h2,h3") if txt(h).casefold()=="monthly care calendar"),None)
        if not header:
            return None
        month=None
        grouped={}
        for node in header.next_elements:
            if getattr(node,"name",None)=="h2" and not re.fullmatch(MONTH,txt(node),re.I):
                break
            if isinstance(node,str) and re.fullmatch(MONTH,clean(node),re.I):
                month=clean(node)
            if not month or getattr(node,"name",None)!="li":
                continue
            line=txt(node)
            label,_,detail=line.partition(":")
            detail=detail.strip()
            if not detail:
                continue
            keys=[]
            if label=="Watering" and need(57) and re.search(r"\b(?:daily|weekly|every|once|twice|times a week|when .{1,40}dry|not required|no watering)\b",detail,re.I):
                keys=[57]
            elif label=="Fertilizing":
                keys=[59,61]
                if re.search(r"balanced|organic|compost|manure|liquid|slow.release|nitrogen|potassium|\d+-\d+-\d+",detail,re.I):
                    keys.append(60)
            elif label=="Pruning" and not re.search(r"not needed|not required|do not prune|no pruning",detail,re.I):
                keys=[64,65]
            for k in keys:
                if need(k):
                    grouped.setdefault(k,{}).setdefault(line,[]).append(month)
        for k,notes in grouped.items():
            context="Temperate Northern Hemisphere. "
            for line,months in notes.items():
                item=", ".join(dict.fromkeys(months))+" - "+line
                if len(context)+len(item)>498:
                    continue
                context+=item+"; "
            if context.endswith("; "):
                put(k,context[:-2])
        return values
    elif source=="Oregon State":
        # Species descriptions precede nested lists of named cultivars.
        main=soup.find("main") or soup
        parts=[]
        for item in main.select("li"):
            if item.find_parent("li") or item.find("ul") or item.find("ol"):
                continue
            line=txt(item)
            if re.search(r"\bcultivars?\b|™|®",line,re.I):
                if parts:
                    break
                continue
            if re.search(r"evergreen|deciduous|hardy to USDA|conifer|shrub|tree|perennial|sun|shade|prun|water|fertili|protect from|flowers?\b",line,re.I):
                parts.append(line)
        care=" ".join(parts)
        foliage(care[:220])
        match(53,r"Hardy to USDA Zone\s*\d{1,2}[ab]?(?:\s*(?:-|to)\s*\d{1,2}[ab]?)?",care)
        match(45,r"\b(?:full )?sun(?: to (?:partial |part |full |light )?shade)?\b|\b(?:partial|part|full|light) shade\b",care)
        match(56,r"protect from (?:strong |cold |drying )?winds?\b|tolerates? (?:strong )?winds?\b",care)
        measure=r"\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?\s*(?:ft\.?|m|cm)(?:\s*\([^)]{1,30}\))?\s+"
        match(34,measure+r"(?:tall|high)\b",care[:250])
        match(35,measure+r"wide\b",care[:250])
    elif source=="Gardeners World":
        for tag in soup.select("aside, .related-posts, .related-plants, .advertisement"):
            tag.decompose()
        after("Sun Exposure",r"(?:full sun|partial shade|full shade|dappled shade).*",45,4)
        after("Aspect",r"(?:north|south|east|west).*",47,4)
        for k,label in ((34,"Height"),(35,"Spread")):
            match(k,label+r":\s*[\d.]+\s*(?:cm|m)\b"," ".join(lines))
        main=soup.find("article") or soup.find("main") or soup
        care=" ".join(txt(p) for p in main.select("p,li") if not p.find(["li","p"]) and 15<len(txt(p))<=500)
        care=re.split(r"(?i)related plants|you may also like|companion plants|related articles",care)[0]
        if need(40):
            foliage(care[:450])
    elif source=="PFAF":
        body=section("Physical Characteristics",{"synonyms","habitats","edible uses","plant habitats"})
        foliage(body[:180])
        match(34,r"growing to [\d.]+ (?:m|cm)\b",body)
        match(35,r"\bby [\d.]+ (?:m|cm)\b",body)
        match(41,rf"in flower (?:in |from )?{MONTH}(?: (?:to|and) {MONTH})?",body)
        match(45,r"it can(?:not)? grow in [^.]{1,160}",body)
        match(53,r"hardy to (?:UK )?zone [\d-]+",body)
        care=section("Cultivation details",{"propagation","other names","references"})
    else:
        after("Height",r"(?!0(?:\.0+)? m$)\d+(?:\.\d+)? m",34)
        after("Habit",r"(?:deciduous|evergreen|semi-evergreen).*",40)
        body=section("General Information",{"known hazards","botanical references","range"})
        match(34,r"(?:up to |to )?\d+(?:\.\d+)?(?: - \d+)? (?:metres|cm) tall",body)
        foliage(body[:180])
        care=section("Cultivation Details",{"edible uses","medicinal","other uses","propagation"})
    if source in ("Useful Plants","PFAF"):
        care=re.split(r"(?i)general needs of the genus|species in this genus|members of this genus|\b"+re.escape(name.split()[0])+r" species\b",care)[0]
    for s in re.split(r"(?<=[.!?])\s+",care):
        if not s or len(s)>400 or re.search(r"\b(?:cultivars?|varieties|seedlings?|cuttings?)\b",s,re.I):
            continue
        def has(p):
            return re.search(p,s,re.I)
        if need(45) and has(r"\b(?:full sun|partial shade|semi-shade|full shade|deep shade)\b"):
            put(45,s)
        if need(41) and has(r"\b(?:flowers|blooms|flowering occurs|blooming occurs)\s+(?:appear |are produced )?(?:in |from |during )?(?:early |late |mid[- ])?(?:"+MONTH+r"|spring|summer|autumn|winter|fall)\b"):
            put(41,s)
        if need(46) and has(r"\d[^.]{0,30}hours? (?:of )?(?:direct )?(?:sun|light)"):
            put(46,s)
        if (need(57) or need(58)) and has(r"\bwater(?:ing|ed)?\b|irrigat"):
            if need(57) and has(r"daily|weekly|every \d+ days|once a week|twice a week|when .{1,50}dry|regularly|sparingly|per week"):
                put(57,s)
            if need(58) and has(r"\d+(?:\.\d+)?\s*(?:inch(?:es)?|mm|cm|lit(?:er|re)s?|ml|gallons?)\s+(?:of )?water"):
                put(58,s)
        if any(need(k) for k in (59,60,61)) and has(r"\b(?:feed|feeding|fertili[sz](?:er|e|ing|ation))\b") and not has("do not allow|avoid contact"):
            put(59,s)
            if need(60) and has(r"balanced|liquid|slow.release|high.potash|nitrogen.rich|organic fertili|\d+-\d+-\d+"):
                put(60,s)
            if need(61) and fertilizer_timing(s):
                put(61,s)
        if (need(64) or need(65)) and has(r"\b(?:prune|pruning|cut back|deadhead)\b"):
            put(64,s)
            if need(65) and has(WHEN) and not has("no pruning|not required"):
                put(65,s)
        if need(78) and has(r"house ?plant|(?:grow|grown|suitable for growing) indoors\b") and not has("overwinter|sow|winter indoors"):
            put(78,s)
        if need(79) and has(r"(?:grow|grown|suitable|ideal|good|well|plant|thrives).{0,35}\b(?:containers?|pots?)\b"):
            put(79,s)
    return values
