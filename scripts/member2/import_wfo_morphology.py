"""Fill empty Member 2 fields from licensed World Flora Online contributor archives."""

import argparse
import csv
import hashlib
import io
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from html import unescape
from pathlib import Path

from import_flore import (ARRANGEMENT, COLORS, COMPARE, FLOWER_SHAPE, FRUIT, HAIRS, MARGIN, SCENT, SHAPE, STEM,
                          attributes, leaf_fruit_singular, terms, translate_terms)
from import_member2_bulk import COLUMNS, FIELDS, Exports, dumps, jsonl
from member2_normalize import normalize
from process_member2 import read_master


BACKBONE = "https://zenodo.org/records/20782718"
BACKBONE_MD5 = "02f989b01b8eb142ec5934bd634b3876"
RESOURCES = {
    "south_africa": (33507, "e-Flora of South Africa", "South_Africa/dwca-flora_descriptions.zip"),
    "thailand": (33508, "Flora of Thailand", "eFloraOfThailand/FloraOfThailand.zip"),
    "colombia": (33509, "Flora of Colombia", "Colombia/Flora_Of_Colombia.zip"),
    "nicaragua": (33510, "Flora of Nicaragua", "MBG/Flora_Of_Nicaragua/Flora_Of_Nicaragua.zip"),
    "panama": (33511, "Flora of Panama", "MBG/Flora_Of_Panama/Flora_Of_Panama.zip"),
    "mesoamericana": (33513, "Flora Mesoamericana", "MBG/Flora_Mesoamericana/Flora_Mesoamericana.zip"),
    "neotropica": (33514, "Flora Neotropica", "NYBG/nybg_wfo_dwca_floraneotropica/nybg_wfo_dwca_floraneotropica.zip"),
    "china": (33516, "Flora of China", "eFloras/Flora_Of_China/Flora_Of_China.zip"),
    "north_america": (33517, "Flora of North America", "eFloras/FNA/FNA.zip"),
    "pakistan": (33518, "Flora of Pakistan", "MBG/Flora_of_Pakistan/Flora_of_Pakistan.zip"),
    "australia": (33515, "Flora of Australia", "Australia/FoA/WFO_FoA_2020_12_03.zip"),
    "helvetica": (33512, "Flora Helvetica", "Flora_Helvetica/DE/FloraHelvetica-DE-withWFOID.zip"),
    "west_africa": (33519, "Flora of West Tropical Africa", "Kew/FWTA/kew_wfo_dwca.zip"),
    "zambesiaca": (33520, "Flora Zambesiaca", "Kew/FZ/fz_dwca.zip"),
    "gabon": (33521, "Flore du Gabon", "Flore%20du%20Gabon/FloreduGabon.zip"),
    "northeastern": (33529, "Northeastern Flora", "NYBG/nybg_wfo_dwca_neflora/nybg_wfo_dwca_neflora.zip"),
    "costa_rica": (33525, "Manual de Plantas de Costa Rica",
                  "MBG/Manual_de_Plantas_de_Costa_Rica/Manual_de_Plantas_de_Costa_Rica.zip"),
    "nepal": (33531, "Plants of Nepal", "Nepal/Plants_of_Nepal.zip"),
    "east_africa": (33532, "Flora of Tropical East Africa", "Kew/FTEA/ftea_dwca.zip"),
    "brazil": (33504, "Flora e Funga do Brasil", "Brazilian%20Flora%202020/dwca-lista_especies_flora_brasil.zip"),
    "central_africa": (98306, "Flore d'Afrique centrale", "Flora%20d%27Afrique/WFO-fdac.zip"),
    "moss_central_america": (33527, "Moss Flora of Central America", "MBG/Central_American_Mosses/Central_American_Mosses.zip"),
    "moss_china": (33528, "Moss Flora of China", "MBG/Moss_Flora_of_China/Moss_Flora_of_China.zip"),
    "turkey": (33534, "Illustrated Flora of Turkey", "Flora%20of%20Turkey/TurkeyIllustratedFlora.zip"),
}
CC_BY = "https://creativecommons.org/licenses/by/4.0/"
NC_SA = "https://creativecommons.org/licenses/by-nc-sa/3.0/"
NC_ARCHIVES = {"east_africa", "zambesiaca", "west_africa", "neotropica", "northeastern"}
KEW_IDS = {33519, 33520, 33532}
NC_LICENSE = re.compile(r"https?://(?:www\.)?creativecommons\.org/licenses/by-nc-sa/3\.0/?", re.I)
SANBI_TERMS = "https://ipt.sanbi.org.za/resource?r=flora_descriptions"
LICENSE = re.compile(r"(?:https?://(?:www\.)?creativecommons\.org/licenses/by/4\.0(?:/legalcode)?/?|CC BY 4\.0)", re.I)
ID = re.compile(r"wfo-[0-9]{10}")
DESCRIPTION_TYPES = {"description", "general", "morphology", "morphological description", "diagnostic description",
                     "general description", "plant description", "descripción", "descrição"}
ENGLISH = {"en", "eng", "en-us", "en-gb", "english"}
SPANISH = {"es", "spa", "es-es", "spanish", "español"}
PORTUGUESE = {"pt", "por", "pt-br", "portuguese", "português"}
FRENCH = {"fr", "fra", "fre", "french", "français"}
TURKISH = {"tr", "tur", "turkish", "türkçe"}
FRENCH_TERMS = {
    "feuilles": "leaves", "feuille": "leaf", "limbe": "blade", "limbes": "blades",
    "tiges": "stems", "tige": "stem", "fleurs": "flowers", "fleur": "flower",
    "fruits": "fruits", "fruit": "fruit", "folioles": "leaflets", "pétiole": "petiole",
    "pétioles": "petioles", "pétales": "petals", "sépales": "sepals", "calice": "calyx",
    "corolle": "corolla", "bractées": "bracts", "graines": "seeds", "nervures": "veins",
    "écorce": "bark", "inflorescences": "inflorescences", "tubes": "tubes", "tube": "tube",
    "arbre": "tree", "arbuste": "shrub", "sous-arbuste": "subshrub", "herbe": "herb", "liane": "liana",
    "alternes": "alternate", "opposées": "opposite", "verticillées": "whorled", "spiralées": "spirally arranged",
    "décussées": "decussate", "composées": "compound", "simples": "simple",
    "pennées": "pinnately compound", "bipennées": "bipinnately compound",
    "ovale": "oval", "ovales": "oval", "ovées": "ovate", "obovales": "obovate", "oblongues": "oblong",
    "elliptique": "elliptic", "elliptiques": "elliptic", "lancéolées": "lanceolate", "lancéolé": "lanceolate",
    "linéaires": "linear", "linéaire": "linear", "cordiformes": "heart-shaped", "orbiculaires": "orbicular",
    "glabre": "glabrous", "glabres": "glabrous", "velues": "hairy", "velu": "hairy",
    "pubescente": "pubescent", "pubescentes": "pubescent", "tomenteuses": "tomentose",
    "bord": "margin", "bords": "margins", "marge": "margin", "marges": "margins",
    "entières": "entire", "entière": "entire", "dentées": "dentate", "denté": "dentate",
    "denticulées": "denticulate", "crénelées": "crenate", "crénelé": "crenate",
    "dressées": "erect", "dressé": "erect", "couchées": "prostrate", "rampantes": "creeping",
    "grimpantes": "climbing", "volubiles": "twining", "ligneuses": "woody", "creuses": "hollow",
    "épineuses": "spiny", "épines": "spines", "aiguillons": "prickles", "épines absentes": "without spines",
    "épines présentes": "with spines", "sans épines": "without spines", "munies d'épines": "with spines",
    "d'un vert pâle": "pale green", "vert foncé": "dark green", "verts": "green", "vertes": "green",
    "blanches": "white", "blancs": "white", "vert": "green", "blanc": "white", "jaunes": "yellow",
    "rouges": "red", "roses": "pink", "bleues": "blue", "violettes": "violet", "pourpres": "purple",
    "noires": "black", "noirs": "black", "brunes": "brown", "verdâtres": "greenish",
    "campanulées": "campanulate", "tubuleuses": "tubular", "parfumées": "fragrant", "odorantes": "scented",
    "aromatiques": "aromatic", "inodores": "odorless", "capsules": "capsules", "baies": "berries",
    "drupes": "drupes", "akènes": "achenes", "siliques": "siliques",
    "de longueur": "long", "de long": "long", "de largeur": "wide", "de large": "wide", "de diamètre": "in diameter",
    "de diam.": "in diameter", "contrairement à": "unlike", "semblables à": "similar to",
    "rarement": "rarely", "peuvent": "may", "à l'état sec": "when dry",
}
TURKISH_TERMS = {
    "yapraklar": "leaves", "yaprak": "leaf", "yaprak ayası": "leaf blade", "gövdeler": "stems",
    "gövde": "stem", "gövde kabuğu": "bark", "çiçekler": "flowers", "çiçek": "flower",
    "meyveler": "fruits", "meyve": "fruit", "yaprakçıklar": "leaflets", "yaprak sapı": "petiole",
    "taç yapraklar": "petals", "çanak yapraklar": "sepals", "dallar": "branches", "tohumlar": "seeds",
    "karşılıklı": "opposite", "sarmal": "spirally arranged", "almaşık": "alternate",
    "mızraksı": "lanceolate", "yumurtamsı": "ovate", "eliptik": "elliptic", "şeritsi": "linear",
    "iğnemsi": "needle-like", "tüysüz": "glabrous", "tüylü": "hairy", "dik": "erect",
    "sürünücü": "creeping", "odunsu": "woody", "dikenli": "spiny", "dikensiz": "spineless",
    "yeşil": "green", "beyaz": "white", "sarı": "yellow", "kırmızı": "red", "pembe": "pink",
    "mor": "purple", "mavi": "blue", "siyah": "black", "kahverengi": "brown", "gri": "grey",
    "kokulu": "scented", "kokusuz": "odorless", "çansı": "campanulate", "tüpsü": "tubular",
    "kapsül": "capsule", "uzunluğunda": "long", "genişliğinde": "wide", "çapında": "in diameter",
    "bazen": "sometimes", "nadiren": "rarely",
}
SPANISH_TERMS = {
    "hojas": "leaves", "hoja": "leaf", "tallo": "stem", "tallos": "stems",
    "flores": "flowers", "flor": "flower", "fls.": "flowers", "frs.": "fruits",
    "frutos": "fruits", "fruto": "fruit", "folíolos": "leaflets", "foliolos": "leaflets",
    "pétalos": "petals", "sépalos": "sepals", "brácteas": "bracts", "semillas": "seeds",
    "inflorescencias": "inflorescences", "corola": "corolla", "cáliz": "calyx",
    "lámina foliar": "leaf blade", "pecíolo": "petiole", "pecíolos": "petioles",
    "opuestas": "opposite", "opuestos": "opposite", "alternas": "alternate", "alternos": "alternate",
    "verticiladas": "whorled", "en verticilos": "whorled", "rosuladas": "rosulate",
    "simples": "simple", "compuestas": "compound", "pinnadas": "pinnately compound",
    "ovadas": "ovate", "ovales": "oval", "elípticas": "elliptic", "lanceoladas": "lanceolate",
    "obovadas": "obovate", "oblongas": "oblong", "lineares": "linear", "cordadas": "cordate",
    "espatuladas": "spatulate", "espatulada": "spatulate", "enteras": "entire", "dentadas": "dentate",
    "aserradas": "serrate", "serruladas": "serrulate", "crenadas": "crenate",
    "glabras": "glabrous", "pubescentes": "pubescent", "tomentosas": "tomentose",
    "aromáticas": "aromatic", "fragantes": "fragrant", "inodoras": "odorless",
    "verdes": "green", "verde": "green", "blancas": "white", "blancos": "white",
    "amarillas": "yellow", "amarillos": "yellow", "rojas": "red", "rojos": "red",
    "rosadas": "pink", "azules": "blue", "moradas": "purple", "negros": "black",
    "erectos": "erect", "ascendentes": "ascending", "rastreros": "creeping",
    "cuadrangulares": "quadrangular", "espinosos": "spiny", "espinas": "spines",
    "tubulares": "tubular", "campanuladas": "campanulate",
    "cápsulas": "capsules", "cápsula": "capsule", "bayas": "berries", "baya": "berry",
    "drupas": "drupes", "drupa": "drupe", "aquenio": "achene", "aquenios": "achenes",
    "de largo": "long", "de ancho": "wide", "de diámetro": "in diameter",
    "márgenes foliares": "leaf margins", "margen foliar": "leaf margin",
    "a diferencia de": "unlike", "semejante a": "similar to", "parecida a": "similar to",
    "raramente": "rarely", "no": "not", "pueden": "may", "posiblemente": "possibly",
}
SPANISH_WORDS = re.compile(
    r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(SPANISH_TERMS, key=len, reverse=True))) + r")(?!\w)", re.I
)
LOCALIZED_WORDS = {
    "fr": re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(FRENCH_TERMS, key=len, reverse=True))) + r")(?!\w)", re.I),
    "tr": re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(TURKISH_TERMS, key=len, reverse=True))) + r")(?!\w)", re.I),
}
LEAF_START = re.compile(r"^(?:(?:basal|cauline|young|radical|upper|lower|stem|radical and cauline)\s+)?"
                        r"(?:leaves|leaf blades?|foliage)\b", re.I)
LEAF_BLADE = re.compile(r"^(?:blades?|laminas?|laminae|láminas?)\b", re.I)
SUBJECT = re.compile(r"^(?:(?:young|older|old|male|female|bisexual|staminate|pistillate|"
                     r"aggregate|mature|ripe|immature)\s+)?(stems?|shoots?|flowers?|fruits?)\b", re.I)
FLOWER_PREFIX = re.compile(
    rf"^((?:{FLOWER_SHAPE}|{COLORS}|{SCENT})(?:[ ,]+(?:{FLOWER_SHAPE}|{COLORS}|{SCENT}))*) "
    r"(flowers?)(?=\s*[,.;:]?\s*$)", re.I
)
SUBORGAN = re.compile(
    r"\b(?:perianths?|tepals?|petals?|sepals?|caly(?:x|ces)|corollas?|tubes?|throats?|lobes?|apex|base|"
    r"petioles?|sheaths?|ligules?|trichomes?|stomata|scales?|cuticles?|pappus|wall|"
    r"pericarps?|exocarps?|endocarps?|pedicels?|rachis|peduncles?|anthers?|filaments?|styles?)\b", re.I
)
COLOR_QUALIFIER = r"spots?|spotted|veins?|streaks?|markings?|stripes?|bands?|ribs?|scaly|scales?|tomentose|pubescent|hairs?"


def brazilian_morphology(description):
    """Read Flora e Funga do Brasil's labeled English character states."""
    rules = {
        "leaf": {
            "leaf_shape": (r"(?:shape(?: of the leaf)?|form|blade|limb)\s+", SHAPE + "|oblanceolate|lobate"),
            "leaf_arrangement": (r"(?:phyl(?:l)?otaxy|arrangement)\s+", ARRANGEMENT),
            "leaf_type": (r"(?:type(?: of the leaf)?|division)\s+", "simple|compound"),
            "leaf_margin": (r"margin\s+", MARGIN),
            "leaf_hairs": (r"indumentum(?: of the (?:side abaxial|side adaxial|blade))?\s+", HAIRS + "|glabrate|glabrescent|setose"),
            "leaf_color": (r"colou?r\s+", COLORS),
            "leaf_scent": (r"(?:scent|odou?r)\s+", SCENT),
        },
        "stem": {
            "stem_type": (r"(?:type|shoot|consistency|position|form)\s+", STEM + "|cylindric|branched"),
            "stem_color": (r"colou?r\s+", COLORS),
        },
        "flower": {
            "flower_color": (r"colou?r(?: of the flower)?\s+", COLORS),
            "flower_shape": (r"shape(?: of the flower)?\s+", FLOWER_SHAPE),
            "flower_scent": (r"(?:scent|odou?r)\s+", SCENT),
        },
        "fruit": {
            "fruit_color": (r"colou?r\s+", COLORS + "|beige"),
            "fruit_type": (r"(?:type\s+)?", FRUIT.pattern + "|cypsela"),
        },
    }
    for section in re.split(r"(?<=\.)\s+(?=[A-Z][a-z]+:)", description):
        organ, delimiter, tags = section.partition(":")
        for field, (label, vocab) in rules.get(organ.casefold().strip(), {}).items():
            for tag in tags.split(";") if delimiter else ():
                matched = re.match(label, tag.strip(), re.I)
                if not matched:
                    continue
                states = tag.strip()[matched.end():]
                if re.search(r"\b(?:not|except|unknown|possibly)\b", states, re.I):
                    continue
                if field in {"leaf_shape", "leaf_hairs"}:
                    states = re.split(r"\b(?:apex|base|margin|segment|midvein|petiole)\b", states, maxsplit=1, flags=re.I)[0]
                if field.endswith("_color") and not re.fullmatch(rf"(?:{vocab})(?:\s*[/,]\s*(?:{vocab}))*\.?", states, re.I):
                    continue
                for match in terms(vocab, states):
                    if field == "fruit_type" and match.start():
                        continue
                    value = match[0].casefold()
                    yield field, leaf_fruit_singular(value) if field == "fruit_type" else value


def archive_rows(archive, kind):
    """Read declared columns, record numbers and defaults from DwCA metadata."""
    meta = ET.fromstring(archive.read("meta.xml"))
    for section in meta:
        if section.get("rowType", "").rstrip("/").rsplit("/", 1)[-1] != kind:
            continue
        location = section.findtext("{*}files/{*}location")
        key = section.find("{*}coreid")
        if key is None:
            key = section.find("{*}id")
        fields = {}
        if key is not None:
            fields["taxonID"] = (int(key.attrib["index"]), "")
        for field in section.findall("{*}field"):
            column = field.attrib.get("index")
            fields[field.attrib["term"].rsplit("/", 1)[-1]] = (
                int(column) if column is not None else -1, field.get("default", "")
            )
        delimiter = section.get("fieldsTerminatedBy", "\\t").replace("\\t", "\t")
        quote = section.get("fieldsEnclosedBy") or None
        with archive.open(location) as stream:
            handle = io.TextIOWrapper(stream, encoding=section.get("encoding", "UTF-8").replace("UTF-8", "utf-8-sig"),
                                      newline="")
            rows = csv.reader(handle, delimiter=delimiter, quotechar=quote)
            for record, values in enumerate(rows, 1):
                if record <= int(section.get("ignoreHeaderLines", 0)):
                    continue
                yield location, record, {
                    term: (values[i].strip() if 0 <= i < len(values) else "") or default
                    for term, (i, default) in fields.items()
                }


def team_index(path, names):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "md5").hexdigest() != BACKBONE_MD5:
            raise ValueError(f"WFO backbone checksum mismatch for {path}")
    index = {}
    with zipfile.ZipFile(path) as archive:
        # Accepted taxon and authorless species name are separate CoL DP tables.
        with archive.open("taxon.tsv") as stream:
            rows = csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""), delimiter="\t")
            accepted = {row["nameID"]: row["ID"] for row in rows}
        with archive.open("name.tsv") as stream:
            rows = csv.DictReader(io.TextIOWrapper(stream, encoding="utf-8-sig", newline=""), delimiter="\t")
            required = {"ID", "scientificName", "rank"}
            if not required <= set(rows.fieldnames or ()):
                raise ValueError(f"Unrecognized WFO NameUsage columns: {rows.fieldnames}")
            for row in rows:
                if row["rank"].casefold() == "species" and row["scientificName"] in names and row["ID"] in accepted:
                    index[accepted[row["ID"]]] = row["scientificName"]
    if not index:
        raise ValueError("No exact accepted species matches in WFO backbone")
    return index


def morphology(description, name, language):
    cleaned = unescape(description)
    cleaned = re.sub(r"<(?:br\b[^>]*|/p|/div)\s*/?>", "\n", cleaned, flags=re.I)
    cleaned = re.sub(r"</?[a-zA-Z][^>]*>", "", cleaned)
    cleaned = unicodedata.normalize("NFC", cleaned).replace("\u00a0", " ").replace("\u2212", "–").replace("’", "'")
    cleaned = re.sub(r"(?<=\d)--(?=\d)", "–", cleaned)
    if language in SPANISH:
        def english_term(match):
            term = SPANISH_TERMS[match[0].casefold()]
            return term.capitalize() if match[0][0].isupper() else term

        cleaned = SPANISH_WORDS.sub(english_term, cleaned)
        cleaned = re.sub(r"(?<=\d),(?=\d)", ".", cleaned)
    elif language in PORTUGUESE:
        cleaned = translate_terms(cleaned)
    elif language in (FRENCH | TURKISH):
        language_key, vocabulary = ("fr", FRENCH_TERMS) if language in FRENCH else ("tr", TURKISH_TERMS)
        if language_key == "tr":
            cleaned = cleaned.replace("İ", "i").replace("I", "ı")

        def localized_term(match):
            term = vocabulary.get(match[0].casefold(), match[0])
            return term.capitalize() if match[0][0].isupper() else term

        cleaned = LOCALIZED_WORDS[language_key].sub(localized_term, cleaned)
        cleaned = re.sub(r"(?<=\d),(?=\d)", ".", cleaned)
        cleaned = re.sub(r"(?<=\.)'(?=\s+[A-Z])", "", cleaned)
        cleaned = re.sub(r"\b(Leaves|Stems|Flowers|Fruits|Tree|Shrub|Herb|Liana)'", r"\1", cleaned, flags=re.I)
    # Keep nearby sentences independently usable when a description ends in a comparison.
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚ])|\n+", cleaned):
        if COMPARE.search(sentence):
            continue
        if language in ENGLISH | FRENCH | TURKISH:
            growth = re.match(r"^\s*(?:an?\s+)?(?:(annual|biennial|perennial)\s+)?(?:small\s+|large\s+)?"
                              r"(herbs?|subshrubs?|shrubs?|trees?|lianas?|climbers?|epiphytes?)\b", sentence, re.I)
            if growth:
                if growth[1]:
                    yield "biological_form", growth[1].casefold()
                yield "biological_form", growth[2].casefold().removesuffix("s")
        # Treatments sometimes start their fruit sentence with the named fruit type.
        fruit = FRUIT.match(sentence.lstrip())
        if fruit and re.match(r"\s*(?:[,:;]|\b(?:is|are|oblong|ovoid|globose|ellipsoid|cylindric|"
                              r"dehiscent|indehiscent)\b|\d)", sentence.lstrip()[fruit.end():], re.I):
            sentence = "Fruit " + sentence.lstrip()
        leaf_context = False
        for clause in sentence.split(";"):
            clause = clause.strip().rstrip(".")
            clause = FLOWER_PREFIX.sub(r"\2 \1", clause)
            margin = re.match(rf"\s*(?:leaf|leaves with)\s+margins?\s*[:,]?\s*(?:are\s+|shallowly\s+|"
                              rf"finely\s+|coarsely\s+|slightly\s+)?({MARGIN})(?![\w-])", clause, re.I)
            if margin:
                yield "leaf_margin", margin[1].casefold()
            pigment = re.match(rf"\s*(petals?|corolla|perianth)\s*[:,]?\s*(?:are\s+|is\s+)?"
                               rf"({COLORS})(?![\w-])", clause, re.I)
            if pigment and not re.match(rf"\s+(?:{COLOR_QUALIFIER})\b",
                                        clause[pigment.end():], re.I):
                yield "flower_color", {"part": pigment[1].casefold().removesuffix("s"), "color": pigment[2].casefold()}
            if leaf := LEAF_START.match(clause):
                leaf_context = True
                head, body = "Leaves", clause[leaf.end():]
            elif leaf_context and (blade := LEAF_BLADE.match(clause)):
                head, body = "Leaf blade", clause[blade.end():]
            elif subject := SUBJECT.match(clause):
                leaf_context = False
                head, body = subject[1], clause[subject.end():]
            else:
                # Petiole and stipule subclauses may occur before the blade in the same leaf treatment.
                leaf_context = leaf_context and bool(re.match(r"^(?:petioles?|stipules?|sheaths?)\b", clause, re.I))
                continue
            if leaf_context:
                leaf_margin = re.search(rf"(?:,\s*|^)margins?\s+(?:irregularly\s+|finely\s+|coarsely\s+)?"
                                        rf"({MARGIN})(?![\w-])", body, re.I)
                if leaf_margin and not re.search(r"\b(?:leaflets?|petioles?|sheaths?)\b", body[:leaf_margin.start()], re.I):
                    yield "leaf_margin", leaf_margin[1].casefold()
            suborgan = SUBORGAN.search(body)
            # A trailing adjective may modify the suborgan that was just cut off.
            if suborgan:
                body = re.sub(rf"\s+(?:{COLORS}|{HAIRS})\s*$", "", body[:suborgan.start()], flags=re.I)
            for field, raw in attributes(head + body, name):
                if field.endswith("_color") and re.search(
                        rf"\b{re.escape(raw)}(?:\s+|-)({COLOR_QUALIFIER})\b|\b(?:when dry|when dried|on drying)\b",
                        body, re.I):
                    continue
                if field in {"leaf_length", "leaf_width", "flower_size"} and re.search(r"[<>≤≥±]", body):
                    continue
                yield field, raw


def candidates(path, resource, team, covered, noncommercial=False):
    resource_id, title, download = resource
    resource_url = f"https://www.worldfloraonline.org/resource/{resource_id}"
    findings = defaultdict(dict)
    stats = Counter()
    with zipfile.ZipFile(path) as archive:
        references = {}
        if resource_id in ({33507, 33514, 33515, 33521, 33529, 98306} | KEW_IDS):
            for _, _, ref in archive_rows(archive, "Reference"):
                if ref.get("bibliographicCitation"):
                    references[ref.get("taxonID"), ref.get("identifier")] = ref
        for member, line, row in archive_rows(archive, "Description"):
            type_ = row.get("type", "").casefold()
            language = row.get("language", "").casefold()
            stats["description_rows_read"] += 1
            if type_ not in DESCRIPTION_TYPES:
                stats[f"type_skipped: {type_ or '(blank)'}"] += 1
                continue
            taxon_id = row.get("taxonID", "")
            name = team.get(taxon_id)
            if name is None or not ID.fullmatch(taxon_id):
                continue
            stats["team_description_rows"] += 1
            reference = references.get((taxon_id, row.get("source")), {})
            citation = reference.get("bibliographicCitation", "")
            license_text = row.get("license", "")
            rights = " ".join((row.get("rights", ""), citation))
            # SANBI's archive metadata grants CC BY 4.0. Also require an open
            # source citation because historic treatments carry their own terms.
            sanbi_grant = (resource_id == 33507 and not license_text
                           and re.search(r"\[(?:CC BY(?: 4\.0)?|public domain|CC0)\]", citation, re.I))
            licensed = NC_LICENSE.fullmatch(license_text) if noncommercial else LICENSE.fullmatch(license_text) or sanbi_grant
            blocked_terms = r"all rights reserved|no derivatives|CC BY[- ](?:ND)"
            if not noncommercial:
                blocked_terms += r"|noncommercial|CC BY[- ](?:NC|SA)"
            if not licensed or re.search(blocked_terms, rights, re.I):
                stats["team_rows_without_verified_reuse_license"] += 1
                continue
            if (sanbi_grant or resource_id in (KEW_IDS | {33529})) and not language:
                language = "en"
            if resource_id == 98306 and not language:
                language = "fr"
            if noncommercial and resource_id == 33514 and not language:
                raw_description = row.get("description", "")
                if re.search(r"\b(?:hojas|tallos|flores|frutos)\b", raw_description, re.I):
                    language = "es"
                elif re.search(r"\b(?:leaves|stems|flowers|fruits)\b", raw_description, re.I):
                    language = "en"
            if resource_id == 33504 and language not in ENGLISH:
                # The provider publishes the same character-state rows in three languages.
                continue
            if language not in (ENGLISH | SPANISH | PORTUGUESE | FRENCH | TURKISH):
                stats[f"language_skipped: {language or '(blank)'}"] += 1
                continue
            source_url = f"https://www.worldfloraonline.org/taxon/{taxon_id}"
            description = row.get("description", "")
            extracted = (brazilian_morphology(description) if resource_id == 33504
                         else morphology(description, name, language))
            for field, raw in extracted:
                if field in covered[name]:
                    continue
                values, _ = normalize(field, raw)
                for value in values:
                    claims = findings[name, field]
                    claims.setdefault(dumps(value), {
                        "value": value, "source_url": source_url, "dataset": title,
                        "resource_url": resource_url, "archive_url": "https://files.worldfloraonline.org/files/" + download,
                        "archive_member": member, "archive_record": line, "description_type": type_,
                        "record_source": row.get("source") or None, "license": NC_SA if noncommercial else CC_BY,
                        "license_source": SANBI_TERMS if sanbi_grant else resource_url,
                        "attribution": row.get("rightsHolder") or row.get("creator") or row.get("contributor")
                        or ("Meise Botanic Garden" if resource_id == 98306 else row.get("rights"))
                        or ("Royal Botanic Gardens, Kew" if resource_id in KEW_IDS else title),
                        "bibliographic_citation": citation or None, "reference_url": reference.get("relation"),
                        "transformation": "deterministic extraction and normalization",
                        "evidence_type": "extracted", "description_language": language,
                        "documented_value" if language in ENGLISH else "translated_botanical_term": raw,
                        "wfo_taxon_id": taxon_id, "taxonomic_match": "exact accepted species", "taxonomy_source": BACKBONE,
                    })
    return findings, dict(stats)


def run(args):
    names = read_master(args.master)
    team = team_index(args.cache / "wfo_backbone.zip", set(names))
    covered = {name: set() for name in names}
    for row in jsonl(args.baseline):
        name = row["scientific_name"]
        if name in covered:
            covered[name].update(field for field in FIELDS if row.get(field) is not None)
    before = sum(map(len, covered.values()))
    source = "wfo_noncommercial_morphology" if args.noncommercial else "wfo_morphology"
    output = args.out / f"{source}_targets"
    prior = output.with_suffix(".jsonl")
    chosen = {(row["scientific_name"], field): claims for row in jsonl(prior)
              for field, claims in row["field_provenance"].items()} if prior.exists() else {}
    pending = {}
    report = {"baseline_slots": before, "team_keys": len(names), "existing_source_slots_retained": len(chosen),
              "archives": {}, "ranking": []}
    keys = args.archives or (list(k for k in RESOURCES if k in NC_ARCHIVES) if args.noncommercial else list(RESOURCES))
    for key in keys:
        resource = RESOURCES[key]
        file = args.cache / f"wfo_{key}.zip"
        if not file.exists() or not zipfile.is_zipfile(file):
            report["archives"][key] = {"status": "archive missing or incomplete"}
            continue
        observations, stats = candidates(file, resource, team, covered, args.noncommercial)
        pending[key] = observations
        report["archives"][key] = {"status": "audited", "candidate_empty_slots": len(observations), **stats}
        print(f"{key}: {len(observations):,} candidate empty slots", flush=True)
    new_counts = Counter()
    while pending:
        key = max(pending, key=lambda source: len(pending[source].keys() - chosen.keys()))
        found = pending.pop(key)
        missing = found.keys() - chosen.keys()
        counts = Counter(field for _, field in missing)
        new_counts.update(counts)
        report["ranking"].append({"archive": key, "new_slots": len(missing), "new_slots_by_field": dict(counts)})
        for slot in missing:
            chosen[slot] = list(found[slot].values())
    report["new_slots"] = new_counts.total()
    report["new_slots_by_field"] = dict(new_counts)
    report["expected_final_slots"] = before + new_counts.total()
    claims_by_name = defaultdict(dict)
    for (name, field), claims in chosen.items():
        claims_by_name[name][field] = claims
    with Exports(output) as exports:
        for name in names:
            if name not in claims_by_name:
                continue
            provenance = claims_by_name[name]
            row = dict.fromkeys(COLUMNS)
            row.update(scientific_name=name, field_provenance=provenance,
                       source_url=sorted({c["source_url"] for claims in provenance.values() for c in claims}))
            for field, claims in provenance.items():
                row[field] = [c["value"] for c in claims]
            exports.emit(row)
    report["reuse_license"] = NC_SA if args.noncommercial else CC_BY
    report_file = args.out / f"{source}_coverage.json"
    temp = report_file.with_suffix(".json.part")
    temp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(report_file)
    print(f"New slots: {new_counts.total():,}. Projected total: {report['expected_final_slots']:,}.", flush=True)


if __name__ == "__main__":
    csv.field_size_limit(16 * 1024 * 1024)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--master", type=Path, default=Path("list.txt"))
    parser.add_argument("--cache", type=Path, default=Path("data/bulk_inputs"))
    parser.add_argument("--out", type=Path, default=Path("data/bulk"))
    parser.add_argument("--baseline", type=Path, default=Path("data/member2_final/member2_unified.jsonl"))
    parser.add_argument("--archives", nargs="+", choices=RESOURCES, help="Audit only the listed archives")
    parser.add_argument("--noncommercial", action="store_true", help="Export CC BY-NC-SA 3.0 data as a separate supplement")
    args = parser.parse_args()
    if args.noncommercial and args.archives and not set(args.archives) <= NC_ARCHIVES:
        parser.error("--noncommercial requires archives with verified CC BY-NC-SA 3.0 terms")
    run(args)
