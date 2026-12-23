"""Write the site's select / not select decisions for the 60 evaluation papers to
eval/model_decisions.csv, for eval/agreement.R. Usage: python scripts/export_decisions.py

Do not open that file before filling in eval/labels_user.csv: it would give the answers away.
"""
import csv

import store

EVAL = store.ROOT / "eval"


def decisions(sample, papers):
    rows = []
    for s in sample:
        p = papers.get(s["key"]) or {}
        decided = p.get("status") in ("scored", "irrelevant", "unscored")
        rows.append({"key": s["key"], "split": s["split"],
                     "selected": ("yes" if p.get("selected") else "no") if decided else "",
                     "total": p.get("score_total", "") if decided else "",
                     "rules_version": p.get("rules_version", "") if decided else ""})
    return rows


def main():
    with open(EVAL / "sample.csv", encoding="utf-8", newline="") as f:
        rows = decisions(list(csv.DictReader(f)), store.load_papers())
    with open(EVAL / "model_decisions.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"{sum(bool(r['selected']) for r in rows)} of {len(rows)} papers decided")


if __name__ == "__main__":
    main()
