"""Read exact, source-relevant gaps from the ranked Member 2 snapshot."""

import csv
from pathlib import Path


def target_gaps(master, supported, path=Path("data/target14/ranked_targets.csv")):
    exact_keys = {name: key for key, names in master.items() for name in names}
    targets = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        try:
            for row in sorted(rows, key=lambda row: int(row["rank"])):
                key = exact_keys.get(row["scientific_name"])
                if key is None or int(row["completed_attributes"]) >= 14:
                    continue
                gaps = set(supported).intersection(row["missing_fields"].split("|"))
                if gaps:
                    targets.setdefault(key, set()).update(gaps)
        except (KeyError, ValueError) as error:
            raise OSError(f"Invalid target ranking in {path}: {error}") from error
    return targets
