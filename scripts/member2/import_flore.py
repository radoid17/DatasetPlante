"""Extract explicit Member 2 facts from verified Flore bulk descriptions."""
import argparse
import hashlib
import json
import re
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import unquote, urlsplit

from import_member2_bulk import COLUMNS, Exports, FIELDS, dumps, jsonl
from member2_normalize import measurement
from process_member2 import read_master

DOI = "https://doi.org/10.5281/zenodo.20027402"
ARCHIVE_MD5 = "e2b6abdf52669faf552654484cfa4fe9"
MEMBER = "Flore_WebFileSpecies.zip"
ATTRIBUTION = "Wikipedia contributors, via Flore 4.0 (Turenne et al., 2026)"
WEB_SOURCES = {
    "Flore_Wikipedia": (ATTRIBUTION, "CC BY-SA 4.0"),
    "Flore_webAustralia": ("Australian Biological Resources Study, Flora of Australia", "CC BY"),
    "Flore_webBrazil": ("Brazil Flora Group / Instituto de Pesquisas Jardim Botânico do Rio de Janeiro", "CC BY 4.0"),
}
DESCRIPTION = re.compile(r"^(?:==+\s*)?(?:description|morphology|botanical description)(?:\s*==+|:)?$", re.I)
SECTION = re.compile(r"^(?:={2,}.*={2,}|[A-Z][\w /&-]{2,45}:|References|Categories)$")
COMPARE = re.compile(r"\b(?:unlike|distinguished from|resembles?|similar to|versus|in contrast to|compared (?:to|with))\b", re.I)
ORGANS = re.compile(r"\b(?P<organ>leaf blades?|leaves|foliage|stems?|shoots?|flowers?|fruits?)\b", re.I)
OTHER_ORGAN = re.compile(
    r"\b(?:leaflets?|bracts?|petals?|tepals?|sepals?|pedicels?|peduncles?|stipules?|"
    r"inflorescences?|caly(?:x|ces)|corollas?|roots?|seeds?|veins?|stamens?|styles?|margins?|"
    r"heads?|capitula|hairs?|tomentum|pubescence|branchlets?|spots?|stripes?|markings?|bands?|ribs?|"
    r"leaf blades?|leaves|foliage|stems?|shoots?|flowers?|fruits?)\b", re.I)
COLORS = (r"(?:(?:dark|light|pale|bright|deep|dull|yellowish|greenish|reddish|pinkish|greyish|grayish|"
          r"bluish|whitish)[ -])?(?:green|yellow|white|cream|red|pink|purple|violet|blue|orange|brown|black|"
          r"grey|gray|silver|maroon|magenta|lavender|crimson|scarlet|buff|lilac|pinkish|reddish)")
SHAPE = r"(?:narrowly |broadly )?(?:lanceolate|oval|ovate|obovate|elliptic(?:al)?|oblong|linear|cordate|orbicular|reniform|spathulate|spatulate|deltoid|terete|obcordate|acicular|filiform|ensiform|sagittate|awl-shaped|needle-like|heart-shaped|lance-shaped)"
ARRANGEMENT = r"alternate|opposite|decussate|distichous|whorled|spirally arranged|basal|rosulate|in (?:a )?basal rosettes?"
MARGIN = r"entire|serrate|serrulate|dentate|denticulate|crenate|crenulate|toothed|smooth-edged|sinuate|undulate|revolute"
HAIRS = r"glabrous|pubescent|tomentose|villous|hirsute|hairy|velvety|silky-haired|hairless|pilose|strigose"
SCENT = r"unscented|scentless|odourless|odorless|aromatic|fragrant|scented|foul-smelling|sweet-smelling"
FLOWER_SHAPE = r"bell-shaped|campanulate|tubular|funnel-shaped|infundibuliform|trumpet-shaped|star-shaped|salver-shaped|urn-shaped|urceolate|cup-shaped|saucer-shaped"
FRUIT_TYPES = r"achene|berry|capsule|caryopsis|drupe|follicle|legume|mericarp|nut|pome|samara|schizocarp|silique|siliqua|syconium|utricle"
STEM = r"erect|ascending|decumbent|procumbent|prostrate|creeping|climbing|twining|trailing|woody|herbaceous|succulent|hollow|solid|terete|square|quadrangular|winged|unbranched"
ARMED = r"prickly|thorny|spiny|thornless|spineless|(?:with(?:out)?|bearing|armed with) (?:sharp )?(?:thorns|spines|prickles)"
LIFE = r"annual|biennial|perennial|tree|shrub|subshrub|herb|liana|epiphyte|climber"
LENGTH = r"\d+(?:\.\d+)?(?:\s*(?:–|—|-|to)\s*\d+(?:\.\d+)?)?"
UNIT = r"mm|cm|m|millimet(?:re|er)s?|centimet(?:re|er)s?|met(?:re|er)s?|inch(?:es)?|in"
DIMENSION = re.compile(
    rf"\b((?:(?:up to|at least|about)\s+)?{LENGTH}\s*({UNIT})\s+"
    r"(long|wide|broad|across|in (?:diameter|length|width)))\b", re.I)
AXIS = {"long": "long", "in length": "long", "wide": "wide", "broad": "wide",
        "in width": "wide", "across": "across", "in diameter": "across"}
PAIRED_LEAF_DIMENSIONS = re.compile(
    rf"(?<![.\d–-])({LENGTH})\s*(?:×|\bx\b)\s*({LENGTH})\s*({UNIT})\b", re.I)
FRUIT = re.compile(rf"\b(?:(?:{FRUIT_TYPES})(?:s|es)?|berries|siliquae)\b", re.I)
PORTUGUESE = {
    "folhas": "leaves", "folha": "leaves", "caules": "stems", "caule": "stem",
    "estipe": "stem", "flores": "flowers", "flor": "flower", "frutos": "fruits", "fruto": "fruit",
    "folíolos": "leaflets", "pinas": "leaflets", "brácteas": "bracts", "pétalas": "petals",
    "sépalas": "sepals", "cálice": "calyx", "corola": "corolla", "inflorescências": "inflorescences",
    "inflorescência": "inflorescence", "sementes": "seeds", "raízes": "roots", "estames": "stamens",
    "comparada": "compared", "diferentemente": "unlike", "semelhante": "similar to",
    "não": "not", "raramente": "rarely", "sugere": "suggesting", "sem": "without",
    "opostas": "opposite", "opostos": "opposite", "alternas": "alternate", "alternos": "alternate",
    "verticiladas": "whorled", "dísticas": "distichous", "simples": "simple",
    "compostas": "compound", "pinadas": "pinnately compound", "palmatilobadas": "palmately lobed",
    "ovadas": "ovate", "ovais": "oval", "elípticas": "elliptical", "lanceoladas": "lanceolate",
    "obovadas": "obovate", "oblongas": "oblong", "lineares": "linear", "cordadas": "cordate",
    "inteiras": "entire", "inteira": "entire", "denteadas": "toothed", "denteada": "toothed",
    "serradas": "serrate", "serrada": "serrate", "glabras": "glabrous", "glabros": "glabrous",
    "pilosas": "hairy", "pubescentes": "pubescent", "tomentosas": "tomentose",
    "aromáticas": "aromatic", "perfumadas": "fragrant", "inodoras": "odorless",
    "verdes": "green", "verde": "green", "brancas": "white", "brancos": "white",
    "alvas": "white", "alvos": "white", "branca": "white", "branco": "white",
    "amarelas": "yellow", "amarelos": "yellow", "vermelhos": "red", "vermelhas": "red",
    "azuis": "blue", "azul": "blue", "roxas": "purple", "róseas": "pink", "rosadas": "pink",
    "alaranjadas": "orange", "negros": "black", "pretos": "black", "púrpura": "purple",
    "quadrangulares": "quadrangular", "quadrangular": "quadrangular", "eretos": "erect",
    "prostrados": "prostrate", "espinhosos": "spiny", "espinhos": "spines", "acúleos": "prickles",
    "tubulares": "tubular", "campanuladas": "campanulate", "campanulada": "campanulate",
    "cápsula": "capsule", "cápsulas": "capsules", "baga": "berry", "bagas": "berries",
    "drupa": "drupe", "drupas": "drupes", "aquênio": "achene", "esquizocarpo": "schizocarp",
}
PORTUGUESE_WORDS = re.compile(r"\b(?:" + "|".join(PORTUGUESE) + r")\b", re.I)


def translate_terms(segment):
    """Translate only a fixed set of verified Portuguese botanical labels."""
    segment = PORTUGUESE_WORDS.sub(lambda m: PORTUGUESE[m[0].casefold()], segment)
    segment = re.sub(r"(?<=\d),(?=\d)", ".", segment)
    return re.sub(r"\bde\s+(comprimento|largura|diâmetro)\b",
                  lambda m: {"comprimento": "long", "largura": "wide", "diâmetro": "in diameter"}[m[1]],
                  segment, flags=re.I)


def terms(pattern, text):
    return re.finditer(rf"(?<![\w-])(?:{pattern})(?![\w-])", text, re.I)


def leaf_fruit_singular(word):
    if word.endswith("berries"):
        return "berry"
    if word == "siliquae":
        return "siliqua"
    return word.removesuffix("s") if word.endswith("s") else word


def attributes(segment, name, introductory=False):
    """Emit values only from short clauses with named organs and explicit terminology."""
    if COMPARE.search(segment):
        return
    if introductory:
        lead = re.match(re.escape(name) + r"\s+is\s+(?:an?\s+)?([^.;]{0,80})", segment, re.I)
        # Match a growth form early in the subject description, before habitat or comparisons.
        if lead:
            clause = re.split(r"\b(?:of|in|from|native|endemic|which|that)\b", lead[1], maxsplit=1)[0]
            for match in terms(LIFE, clause):
                yield "biological_form", match[0].lower()
    for part in re.split(r"(?<!\d)[.]\s+|[;\n]+|(?<=\d)[.]\s+(?=[A-Z])", segment):
        for organ in ORGANS.finditer(part):
            preceding = part[:organ.start()]
            organ_word = organ["organ"].lower()
            # Reject mentions embedded inside phrases such as 'beneath the leaves'.
            if preceding and not re.search(r"(?:^|[,;:]|\b(?:the|its|and|with|has|bears)\b)\s*$", preceding, re.I):
                qualifier = re.fullmatch(rf"\s*(?:(?:the|its)\s+)?({COLORS}|{FLOWER_SHAPE}|{SCENT})\s+",
                                         preceding, re.I)
                if qualifier and not OTHER_ORGAN.match(part[organ.end():].lstrip()):
                    description = qualifier[1].lower()
                    if re.fullmatch(COLORS, description, re.I):
                        prefix = ("leaf" if organ_word.startswith(("leaf", "leav", "foliage")) else
                                  "stem" if organ_word.startswith(("stem", "shoot")) else
                                  "flower" if organ_word.startswith("flower") else "fruit")
                        yield prefix + "_color", description
                    elif organ_word.startswith("flower"):
                        yield ("flower_shape" if re.fullmatch(FLOWER_SHAPE, description, re.I) else "flower_scent"), description
                continue
            remainder = part[organ.end():]
            stop = OTHER_ORGAN.search(remainder)
            clause = remainder[:stop.start()] if stop else remainder
            if stop:
                # "Flowers have red petals" describes petals, and "leaves
                # with glabrous leaflets" describes leaflets.
                clause = re.split(r"\b(?:with|having|have|has|bearing|bears)\b", clause, maxsplit=1, flags=re.I)[0]
                clause = re.sub(rf"\s+(?:{COLORS}|{HAIRS})\s*$", "", clause, flags=re.I)
            clause = re.split(r"\b(?:whereas|except|although|but|like|which|resembling|suggesting|reportedly)\b",
                              clause, maxsplit=1, flags=re.I)[0][:125]
            if re.search(r"\b(?:may|might|possibly|probably|if|not|never|rarely)\b", clause, re.I):
                continue
            if organ_word.startswith(("leaf", "leav", "foliage")):
                rules = {"leaf_color": COLORS, "leaf_shape": SHAPE, "leaf_arrangement": ARRANGEMENT,
                         "leaf_type": r"simple|compound|(?:(?:bi|tri)?pinnately|palmately) compound",
                         "leaf_margin": MARGIN, "leaf_hairs": HAIRS, "leaf_scent": SCENT}
                measurements = {"long": "leaf_length", "wide": "leaf_width"}
            elif organ_word.startswith(("stem", "shoot")):
                rules = {"stem_color": COLORS, "stem_type": STEM, "thorns_or_prickles": ARMED}
                measurements = {}
            elif organ_word.startswith("flower"):
                rules = {"flower_color": COLORS, "flower_shape": FLOWER_SHAPE, "flower_scent": SCENT}
                measurements = {axis: "flower_size" for axis in ("long", "wide", "across", "in diameter")}
            else:
                rules = {"fruit_color": COLORS, "fruit_type": FRUIT.pattern}
                measurements = {}
            for field, regex in rules.items():
                # Keep the word within the description of the organ. Color of a spot,
                # margin, streak or comparable structure is outside that scope.
                for match in terms(regex, clause):
                    rest = clause[match.end():]
                    if field.endswith("_color") and re.match(r"[ -]+(?:spots?|stripes?|veins?|markings?|bands?|ribs?)\b", rest, re.I):
                        continue
                    if field == "leaf_margin" and match[0].casefold() == "entire":
                        if re.match(r"\s+(?:leaf|surface|length)\b", rest, re.I):
                            continue
                    value = " ".join(match[0].lower().split())
                    yield field, leaf_fruit_singular(value) if field == "fruit_type" else value
            for match in DIMENSION.finditer(clause):
                axis = AXIS[match[3].lower()]
                field = measurements.get(axis)
                value = match[1][:match.start(3) - match.start(1)] + axis
                if field and measurement(value):
                    yield field, " ".join(value.lower().split())
            leaf_blade = organ_word.startswith(("leaf", "leav", "foliage"))
            if leaf_blade:
                # Botanical descriptions conventionally order a paired lamina
                # measurement length × width. Exclude quadrats and other organs.
                for match in PAIRED_LEAF_DIMENSIONS.finditer(clause):
                    if re.match(r"[\d.²³]|\s*(?:[-–]|apart|area)", clause[match.end():], re.I):
                        continue
                    for field, magnitude, axis in (("leaf_length", match[1], "long"),
                                                    ("leaf_width", match[2], "wide")):
                        value = f"{magnitude} {match[3]} {axis}"
                        if measurement(value):
                            yield field, value


def wiki_sections(raw, name):
    lines = raw.decode("utf-8-sig").splitlines()
    if len(lines) < 4 or lines[0].strip().casefold() != name.casefold():
        return None
    url = lines[2].strip()
    parsed = urlsplit(url)
    if (parsed.scheme, parsed.netloc) != ("https", "en.wikipedia.org") or not parsed.path.startswith("/wiki/"):
        return None
    page_name = unquote(parsed.path.removeprefix("/wiki/")).replace("_", " ")
    if page_name.casefold() != name.casefold():
        return None
    first = next((i for i in range(3, len(lines)) if lines[i].strip()), None)
    if first is None or not re.match(re.escape(name) + r"\s+(?:is|are|grows)\b", lines[first], re.I):
        return None
    # Wikipedia gives the authority and reference context on the page. Store the
    # page URL and archive line number alongside each extracted fact, without prose.
    blocks = [(first + 1, lines[first].strip(), True)]
    for i, line in enumerate(lines[first+1:], first+1):
        if not DESCRIPTION.fullmatch(line.strip()):
            continue
        for j in range(i + 1, len(lines)):
            line = lines[j].strip()
            if SECTION.fullmatch(line) or DESCRIPTION.fullmatch(line):
                break
            if line and not re.match(r"^(?:\*|\[|Category:|See also|References)", line):
                blocks.append((j + 1, line, False))
        break
    return url, blocks


def flora_sections(raw, name, source):
    lines = raw.decode("utf-8-sig").splitlines()
    if len(lines) < 4:
        return None
    expected = name.casefold()
    if lines[2].strip().replace("_", " ").casefold() != expected:
        return None
    url = lines[0].strip()
    parsed = urlsplit(url)
    if source == "Flore_webAustralia":
        prefix = "/opus/foa/profile/"
        host = "profiles.ala.org.au"
    else:
        prefix = "/flora/search/"
        host = "servicos.jbrj.gov.br"
    path = unquote(parsed.path)
    if parsed.scheme not in ("https", "http") or parsed.netloc != host or not path.startswith(prefix):
        return None
    if path.removeprefix(prefix).replace("_", " ").casefold() != expected:
        return None
    blocks = []
    for i, line in enumerate(lines[3:], 3):
        if not line.startswith("Description:"):
            continue
        # Flore copies description and distribution to separately labeled lines.
        for j in range(i, len(lines)):
            body = lines[j].removeprefix("Description:").strip()
            if j != i and (re.match(r"^[A-Z][\w /-]{2,45}:\s*", body) or SECTION.fullmatch(body)):
                break
            if body and body.lower() not in ("z", "n/a"):
                blocks.append((j + 1, body, False))
        break
    if source == "Flore_webBrazil":
        for i, line in enumerate(lines, 1):
            if line.startswith("LifeForm:"):
                term = line.split(":", 1)[1].strip().lower()
                if term in {"herb", "tree", "shrub", "subshrub", "liana", "climber", "palm tree"}:
                    blocks.append((i, f"{name} is {term}", True))
                break
    return url, blocks


def covered_slots(baseline, names):
    covered = {}
    for row in jsonl(baseline):
        name = row.get("scientific_name")
        if name not in names:
            continue
        provenance = row.get("field_provenance") or {}
        covered[name] = {field for field in FIELDS if row.get(field) is not None
                         and any(obs.get("source") not in ("flore", "final_pass")
                                 for obs in provenance.get(field, []))}
    return covered


def import_flore(args):
    with args.archive.open("rb") as file:
        if hashlib.file_digest(file, "md5").hexdigest() != ARCHIVE_MD5:
            raise ValueError("Flore download is incomplete or differs from the published checksum")
    names = read_master(args.master)
    # Casefold only for archive lookup. Do not remove ranks, authors or cultivar qualifiers.
    names_by_stem = defaultdict(list)
    for name in names:
        names_by_stem[name.casefold().replace(" ", "_")].append(name)
    covered = covered_slots(args.baseline, set(names))
    quality = json.loads(args.quality.read_text(encoding="utf-8"))
    priorities = sorted(FIELDS, key=lambda f: -quality["attributes"][f]["missing"])
    file_overlap = set()
    eligible = set()
    counts = Counter()
    new_species = 0
    lookup = {}
    args.out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.archive) as container, tempfile.TemporaryFile(dir=args.out) as temp:
        with container.open(MEMBER) as member:
            for chunk in iter(lambda: member.read(1024 * 1024), b""):
                temp.write(chunk)
        with zipfile.ZipFile(temp) as nested:
            for entry in nested.infolist():
                source = entry.filename.split("/", 1)[0]
                if source not in WEB_SOURCES or not entry.filename.endswith(".txt"):
                    continue
                stem = Path(entry.filename).stem.casefold()
                keys = names_by_stem.get(stem)
                if not keys:
                    continue
                file_overlap.update(keys)
                raw = nested.read(entry)
                parsed = (wiki_sections(raw, keys[0]) if source == "Flore_Wikipedia"
                          else flora_sections(raw, keys[0], source))
                if parsed is None:
                    continue
                url, blocks = parsed
                eligible.update(keys)
                extracted = defaultdict(dict)
                for line, segment, introductory in blocks:
                    if source == "Flore_webBrazil":
                        segment = translate_terms(segment)
                    for field, value in attributes(segment, keys[0], introductory):
                        evidence = {"value": value, "evidence_type": "extracted", "source_url": url,
                                    "dataset": DOI, "archive_member": entry.filename, "line": line,
                                    "upstream_attribution": WEB_SOURCES[source][0],
                                    "upstream_text_license": WEB_SOURCES[source][1]}
                        extracted[field].setdefault(value, evidence)
                for name in keys:
                    gaps = {field: list(extracted[field].values()) for field in priorities
                            if field in extracted and field not in covered.get(name, set())}
                    if gaps:
                        row = lookup.setdefault(name, dict.fromkeys(COLUMNS))
                        row.update(scientific_name=name, source_url=DOI)
                        provenance = row["field_provenance"] or {}
                        for field, facts in gaps.items():
                            existing = {fact["value"] for fact in provenance.get(field, [])}
                            provenance.setdefault(field, []).extend(fact for fact in facts if fact["value"] not in existing)
                            row[field] = [fact["value"] for fact in provenance[field]]
                        row["field_provenance"] = provenance
    with Exports(args.out / "flore_targets") as exports:
        for name in names:
            if name in lookup:
                row = lookup[name]
                counts.update(row["field_provenance"].keys())
                new_species += not covered.get(name)
                exports.emit(row)
    report = {"dataset": DOI, "subsets": list(WEB_SOURCES),
              "exact_archive_name_overlap": len(file_overlap), "verified_species_pages": len(eligible),
              "species_with_new_attributes": len(lookup), "new_species": new_species,
              "additional_attribute_slots": counts.total(),
              "new_slots_by_field": {f: counts[f] for f in priorities},
              "baseline_report": str(args.quality)}
    (args.out / "flore_coverage.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=Path("data/bulk_inputs/flore_ro-crate.zip"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    parser.add_argument("--quality", type=Path, default=Path("data/member2_final/member2_quality.json"))
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk"))
    try:
        import_flore(parser.parse_args())
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Flore import stopped: {exc}\n")


if __name__ == "__main__":
    main()
