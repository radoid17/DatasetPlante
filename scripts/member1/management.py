"""Reviewed EPPO datasheet notes for field 75. Each note concerns a pest, not a diagnosis."""
from sources import evidence

# Exact EPPO identifiers and preferred names. No transfer across related taxa.
NOTES = {
    ("LAPHFR","Spodoptera frugiperda"): "Check leaf undersides for egg clusters, often covered in fuzzy scales.",
    ("LIRIHU","Liriomyza huidobrensis"): "Check foliage for irregular linear mines. Mine shape alone cannot identify the species.",
    ("SCITDO","Scirtothrips dorsalis"): "Check leaves for curling and silvery patches. Other thrips may cause similar damage.",
    ("PRODER","Spodoptera eridania"): "Look for groups of young caterpillars on leaves during daylight and loss of tissue between veins.",
    ("DACUDO","Bactrocera dorsalis"): "Inspect fruit for small punctures. Early internal damage may be invisible from outside.",
    ("QUADPE","Comstockaspis perniciosa"): "Inspect bark for scales surrounded by reddish purple halos.",
}


def monitoring(row):
    if row["fields"]["problem_management"]:
        return []
    notes = []
    for src in row["sources"]:
        if src["source"] != "EPPO Global Database":
            continue
        for pest in src["fields"].get("insect_pests",[]):
            if not isinstance(pest,dict):
                continue
            code,name = pest.get("eppo_code"),pest.get("associated_taxon")
            note = NOTES.get((code,name))
            if note:
                url = f"https://gd.eppo.int/taxon/{code}/datasheet"
                notes.append(evidence("EPPO pest datasheet",url,
                    {75:[f"{name} (general pest monitoring): {note}"]},
                    reviewed="2026-12-15",host_source=src["url"],eppo_code=code,
                    scope="General monitoring for an associated pest. No host-specific diagnosis or treatment."))
    return notes
