"""Normalize Member 2 values and identify comparable source disagreements."""
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from import_member2_bulk import dumps

MEASURE_FIELDS = {"leaf_length", "leaf_width", "flower_size"}
AUDIENCES = ("human", "cats", "dogs", "horses", "pets_unspecified", "unspecified")
MISSING = {"", "na", "n/a", "nan", "unknown", "null", "not recorded", "not available", "not applicable", "unspecified", "-"}
UNITS = {
    "mm": "1", "millimeter": "1", "millimeters": "1", "millimetre": "1", "millimetres": "1",
    "cm": "10", "centimeter": "10", "centimeters": "10", "centimetre": "10", "centimetres": "10",
    "m": "1000", "meter": "1000", "metre": "1000", "in": "25.4", "inch": "25.4", "inches": "25.4",
    '"': "25.4", "″": "25.4", "ft": "304.8", "foot": "304.8", "feet": "304.8",
    "µm": ".001", "μm": ".001", "um": ".001",
}
STATS = {"minimum": "min", "maximum": "max", "average": "mean", "arithmetic mean": "mean"}
ALIASES = {
    "gray": "grey", "grey/silver": "grey/silver", "elliptic": "elliptical",
    "lance-shaped": "lanceolate", "lance shaped": "lanceolate",
    "undivided": "simple", "oppositely arranged": "opposite",
    "nontoxic": "non-toxic", "non toxic": "non-toxic",
}
NON_FORMS = {"edible", "poisonous", "native plant", "introduced plant", "houseplant", "vegetable",
             "warm season vegetable", "cool season vegetable", "container plant", "water garden plant",
             "wildlife plant", "medicinal plant", "cut flower", "flower", "garden plant"}
LIFE = {"annual", "biennial", "perennial"}
GROWTH = {"tree", "shrub", "subshrub", "herb", "graminoid", "forb", "palm", "liana", "climber"}
COLOR_FIELDS = {"leaf_color", "stem_color", "flower_color", "fruit_color"}
COLOR_GROUPS = {frozenset(labels): set(labels) for labels in (
    ("gold", "yellow"), ("brown", "copper"), ("gray", "grey", "silver"),
    ("purple", "lavender"), ("red", "burgundy"), ("pink", "rose"),
)}
NUMERIC = r"(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?"
DIMENSION = {"long": "length", "wide": "width", "across": "diameter", "in diameter": "diameter"}
TEXT_MEASURE = re.compile(
    rf"(?P<qual><=|>=|≤|≥|<|>|up to|at least|about|approximately)?\s*(?P<low>{NUMERIC})"
    rf"(?:\s*(?:-|–|—|to)\s*(?P<high>{NUMERIC}))?\s*(?P<unit>[a-zµμ]+|[\"″])\.?"
    r"(?:\s+(?P<dim>long|wide|across|in diameter))?"
)


def text(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


def unique(values):
    return list({dumps(value): value for value in values}.values())


def values(raw):
    return raw if isinstance(raw, list) else [raw]


def numeric(value, factor):
    try:
        result = Decimal(str(value)) * Decimal(factor)
        if result.is_finite() and Decimal("0") < result <= Decimal("1000000000"):
            return float(round(result, 8))
    except (InvalidOperation, ValueError):
        pass
    return None


def measurement(item):
    if isinstance(item, dict):
        unit = UNITS.get(str(item.get("unit", "")).casefold())
        if not unit:
            return None
        if "min" in item and "max" in item:
            low, high = numeric(item["min"], unit), numeric(item["max"], unit)
            if low is None or high is None or high < low:
                return None
            out = {"min": low, "max": high, "unit": "mm"}
        else:
            value = numeric(item.get("value"), unit)
            if value is None:
                return None
            out = {"value": value, "unit": "mm"}
        if item.get("qualifier") in {"<", ">", "<=", ">=", "about"}:
            out["qualifier"] = item["qualifier"]
        if item.get("dimension"):
            out["dimension"] = item["dimension"]
        if item.get("statistic"):
            stat = text(item["statistic"]).casefold()
            out["statistic"] = STATS.get(stat, stat)
        return out
    if not isinstance(item, str):
        return None
    match = TEXT_MEASURE.fullmatch(text(item).casefold())
    if not match or match["unit"] not in UNITS:
        return None
    factor = UNITS[match["unit"]]
    low = numeric(match["low"], factor)
    high = numeric(match["high"], factor) if match["high"] else None
    if low is None or (match["high"] and (high is None or high < low)):
        return None
    out = {"min": low, "max": high, "unit": "mm"} if high is not None else {"value": low, "unit": "mm"}
    qual = match["qual"]
    if qual:
        out["qualifier"] = {"up to": "<=", "at least": ">=", "≤": "<=", "≥": ">=",
                            "approximately": "about"}.get(qual, qual)
    if match["dim"]:
        out["dimension"] = DIMENSION[match["dim"]]
    return out


def normalized_label(field, value):
    if not isinstance(value, str):
        return None
    label = text(value).casefold().replace("_", " ")
    if label in MISSING or (field == "biological_form" and label in NON_FORMS):
        return None
    return ALIASES.get(label, label)


def toxicity(raw):
    if isinstance(raw, str):
        label = normalized_label("toxicity", raw)
        if label == "none":
            label = "non-toxic"
        return {"unspecified": [label]} if label else {}
    if not isinstance(raw, dict):
        return {}
    result = {}
    for audience in AUDIENCES:
        group = raw.get(audience)
        if audience == "human" and isinstance(group, dict):
            # Keep source details in provenance. Only explicit severity or warnings summarize here.
            group = [f"{s} severity" for s in group.get("poison severity", [])] + group.get("warnings", [])
        labels = unique(v for item in values(group) if (v := normalized_label("toxicity", item)))
        if labels:
            result[audience] = labels
    for warning in raw.get("animal_warnings") or []:
        label = normalized_label("toxicity", warning)
        if label:
            audience = next((a for a in ("cats", "dogs", "horses")
                             if re.search(rf"\b{a[:-1]}s?\b", label)), "pets_unspecified")
            result.setdefault(audience, []).append(label)
    return {audience: unique(labels) for audience, labels in result.items()}


def normalize(field, raw):
    if field == "toxicity":
        return toxicity(raw), 0
    out = []
    skipped = 0
    for item in values(raw):
        if field in MEASURE_FIELDS:
            v = measurement(item)
            if v is None and (isinstance(item, dict) or normalized_label(field, item)):
                skipped += 1
        elif field == "thorns_or_prickles" and isinstance(item, dict):
            status = normalized_label(field, item.get("reported"))
            v = {"structure": item["structure"], "reported": status} if status and item.get("structure") else None
        elif field == "flower_color" and isinstance(item, dict):
            color = normalized_label(field, item.get("color"))
            part = item.get("part")
            v = {"part": part, "color": color} if color and part in ("petal", "corolla", "perianth") else None
        else:
            v = normalized_label(field, item)
        if v is not None:
            out.append(v)
    return unique(out), skipped


def polarity(label):
    if label in {"no", "absent", "hairless", "glabrous", "thornless", "spineless",
                 "unarmed", "no spines", "unscented", "scentless", "odorless", "odourless",
                 "scent absent", "non-toxic"}:
        return "absent"
    if re.fullmatch(r"without (?:sharp )?(?:spines|thorns|prickles)", label):
        return "absent"
    if re.search(r"\b(?:non[- ]toxic|not toxic|not harmful|not poisonous)\b", label):
        return "absent"
    if label in {"yes", "present", "scent produced", "low", "medium", "high"}:
        return "present"
    if re.search(r"\b(?:hairy|pubescent|downy|fragrant|scented|aromatic|toxic|poisonous|harmful|"
                 r"prickly|thorny|spiny|spinescent|spinulate|armed|spines|"
                 r"(?:low|medium|high) severity)\b", label):
        return "present"
    return None


def comparable(field, normalized):
    groups = defaultdict(set)
    if field == "toxicity":
        for audience, labels in normalized.items():
            groups.update({audience: {polarity(label) for label in labels} - {None}})
        return groups
    for label in normalized:
        if isinstance(label, dict):
            if field == "thorns_or_prickles":
                status = polarity(label["reported"])
                if status:
                    groups[label["structure"]].add(status)
            elif field == "flower_color":
                groups[label["part"]].add(label["color"])
            continue
        if field == "biological_form":
            if label in LIFE:
                groups["life_history"].add(label)
            elif label in GROWTH:
                # Broad groups and their subtypes must not be reported as contradictions.
                groups["growth_form"].add({"graminoid": "herb", "forb": "herb",
                                            "subshrub": "shrub", "palm": "tree", "liana": "climber"}.get(label, label))
        elif field == "leaf_type":
            if label in {"simple", "compound"} or "compound" in label:
                groups["compoundness"].add("compound" if "compound" in label else "simple")
            elif label in {"broadleaf", "needle", "scale", "leafless"}:
                groups["leaf_structure"].add(label)
        elif field in {"leaf_hairs", "leaf_scent", "flower_scent", "thorns_or_prickles"}:
            status = polarity(label)
            if status:
                groups["presence"].add(status)
        elif field in COLOR_FIELDS:
            colors = set(re.split(r"[/,]", label))
            for color in colors:
                color = ALIASES.get(color.strip(), color.strip())
                groups["colour"].add(next((sorted(g)[0] for g in COLOR_GROUPS if color in g), color))
        elif field in {"leaf_shape", "leaf_margin", "leaf_arrangement", "flower_shape", "fruit_type"}:
            groups[field].add(label)
    return groups


def ranges(field, normalized):
    result = defaultdict(list)
    for item in normalized:
        # A flower diameter is comparable with another diameter, not an unlabeled size.
        dimension = item.get("dimension") or ("unspecified" if field == "flower_size" else field)
        if field == "flower_size" and dimension == "unspecified":
            continue
        stat = item.get("statistic", "observed")
        if "min" in item:
            result[(dimension, stat)].append((item["min"], item["max"]))
            continue
        value = item["value"]
        qual = item.get("qualifier")
        if qual == "about":
            continue
        interval = ((0, value) if qual in ("<", "<=") else
                    (value, float("inf")) if qual in (">", ">=") else (value, value))
        result[(dimension, stat)].append(interval)
    return {k: (min(x[0] for x in measurements), max(x[1] for x in measurements))
            for k, measurements in result.items()}


def conflicts(field, grouped):
    from itertools import combinations
    out = []
    compare = ranges if field in MEASURE_FIELDS else comparable
    scopes = {source: compare(field, normalized) for source, normalized in grouped.items()}
    for left, right in combinations(scopes, 2):
        a, b = scopes[left], scopes[right]
        for scope in sorted(a.keys() & b.keys()):
            if field in MEASURE_FIELDS:
                low, high = a[scope], b[scope]
                # Small rounding differences are common in converted observations.
                boundary = min(low[1], high[1])
                tolerance = max(0.1, boundary * 0.05)
                if max(low[0], high[0]) - boundary > tolerance:
                    def finite(interval):
                        return [x if x != float("inf") else None for x in interval]
                    out.append({"scope": "/".join(scope), "kind": "disjoint_measurements",
                                "sources": [left, right], "compared": [finite(low), finite(high)]})
            elif a[scope] and b[scope] and a[scope].isdisjoint(b[scope]):
                out.append({"scope": scope, "kind": "disjoint_labels", "sources": [left, right],
                            "compared": [sorted(a[scope]), sorted(b[scope])]})
    return out
