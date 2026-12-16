"""Read completed records without changing the running checkpoint."""
from collections import Counter
import json
import sqlite3

from catalog import FIELDS, ROOT, MINIMUM, HIGH


def report(rows):
    counts,scores,contributions = Counter(),Counter(),Counter()
    for row in rows:
        counts.update(k for k,v in row["fields"].items() if v)
        scores[row["field_count"]] += 1
        for source in row["sources"]:
            contributions[source["source"]] += len(source["fields"])
    total = sum(scores.values())
    passed = sum(v for n,v in scores.items() if n>=MINIMUM)
    high = sum(v for n,v in scores.items() if n>=HIGH)
    print(f"Checked {total:,} | {MINIMUM}+ {passed:,} ({passed/max(1,total):.1%}) | 10-14 {passed-high:,} | 15+ {high:,} | 20/20 {scores[20]:,}")
    print("Scores:", "  ".join(f"{n}/20 {scores[n]}" for n in sorted(scores,reverse=True)))
    for n,key in sorted(FIELDS.items(),key=lambda x:counts[x[1]]):
        print(f"{n:2}  {key:24} {counts[key]:7,}  {counts[key]/max(1,total):7.2%}")
    print("Source field contributions (a list may have multiple sources)")
    for name,value in contributions.most_common():
        print(f"{name:25} {value:8,}")


if __name__=="__main__":
    path = ROOT/"output"/"progress.sqlite3"
    if not path.exists():
        raise SystemExit("No run yet. Use py script.py --offline for local coverage.")
    db = sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)
    try:
        report(json.loads(row[0]) for row in db.execute("SELECT payload FROM finished"))
        print("Committed online lookups:",dict(db.execute("SELECT source,count(*) FROM checks GROUP BY source")))
    finally:
        db.close()
