"""How many benchmark papers do the searches find? Usage: python scripts/check_recall.py [--split test]

Asks PubMed for "search AND these ids", so the publication date does not matter. Writes
eval/recall_<split>.csv (read by eval/recall.R) and prints why each missed paper was missed,
and how many papers a day the searches return. Only the "tune" papers may be used to change
the searches; run --split test once, at the end.
"""
import argparse
import csv
import sys
from datetime import date, timedelta

import fetch_pubmed
import store

EVAL = store.ROOT / "eval"
VOLUME_DAYS = 30


def found(query, pmids):
    ids = " OR ".join(f"{p}[uid]" for p in pmids)
    return set(fetch_pubmed.esearch_ids(f"({query}) AND ({ids})"))


def reason(cfg, track, text):
    """Which parts of the search the title and abstract do not satisfy."""
    missing = [] if fetch_pubmed.matches(cfg["tme_terms"], text) else ["TME term"]
    for t in cfg["tracks"] if track == "both" else [track]:
        missing += [f"{t}: {'/'.join(g)}" for g in cfg["tracks"][t]["groups"] if not fetch_pubmed.matches(g, text)]
    return "; ".join(dict.fromkeys(missing)) or "unclear (words present, but PubMed did not match)"


def daily_volume(cfg, today):
    start, sets = today - timedelta(days=VOLUME_DAYS - 1), {}
    for track in cfg["tracks"]:
        sets[track] = set(fetch_pubmed.search(fetch_pubmed.build_query(cfg, track), start, today))
    return {**{t: len(s) / VOLUME_DAYS for t, s in sets.items()},
            "any": len(set().union(*sets.values())) / VOLUME_DAYS}


def check(cfg, gold):
    pmids = [g["pmid"] for g in gold]
    hits = {t: found(fetch_pubmed.build_query(cfg, t), pmids) for t in cfg["tracks"]}
    rows = []
    for g in gold:
        in_tracks = [t for t in hits if g["pmid"] in hits[t]]
        rows.append({"pmid": g["pmid"], "track": g["track"], "found": int(bool(in_tracks)),
                     "found_in": "+".join(in_tracks), "title": g["title"], "why_missed": ""})
    missed = [r for r in rows if not r["found"]]
    records = {p["pmid"]: (p, a) for p, a in fetch_pubmed.efetch([r["pmid"] for r in missed])} if missed else {}
    for r in missed:
        if r["pmid"] in records:
            paper, abstract = records[r["pmid"]]
            r["why_missed"] = ("no abstract in PubMed; " if not abstract else "") + reason(
                cfg, r["track"], f"{paper['title']}\n{abstract}")
        else:
            r["why_missed"] = "not in PubMed"
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=("tune", "test"), default="tune")
    args = ap.parse_args(argv)
    if not (EVAL / "gold.csv").exists():
        sys.exit("eval/gold.csv does not exist yet: fill in eval/gold_candidates.csv, then run scripts/make_gold.py")
    with open(EVAL / "gold.csv", encoding="utf-8-sig", newline="") as f:
        gold = [r for r in csv.DictReader(f) if r["split"] == args.split]
    cfg = store.load_json(store.ROOT / "config" / "queries.json", None)
    rows = check(cfg, gold)
    with open(EVAL / f"recall_{args.split}.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    n = sum(r["found"] for r in rows)
    print(f"{args.split}: found {n} of {len(rows)}")
    for r in rows:
        if not r["found"]:
            print(f"  missed {r['pmid']} ({r['track']}): {r['title'][:80]} -- {r['why_missed']}")
    print("papers a day, last 30 days:", ", ".join(f"{t} {v:.1f}" for t, v in daily_volume(cfg, date.today()).items()))


if __name__ == "__main__":
    main()
