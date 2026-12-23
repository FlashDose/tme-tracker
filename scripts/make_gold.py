"""Turn the ticked candidate list into the recall benchmark. Usage: python scripts/make_gold.py

Reads eval/gold_candidates.csv, where someone filled in `eligible_yes_no` (yes/no) and
`track` (resistance, omics or both), from the top downwards. Takes the first 67 eligible
papers and writes eval/gold.csv, split at random (fixed seed) into 37 "tune" and 30 "test",
with both tracks spread over both parts. Refuses to overwrite an existing benchmark.
"""
import csv
import random
import sys

import store

SEED = 20261224
SIZE, N_TEST = 67, 30  # 80 were planned; the selection stopped at 67, so there are fewer to tune with
EVAL = store.ROOT / "eval"
TRACKS = ("resistance", "omics", "both")
YES, NO = {"yes", "y", "是", "1"}, {"no", "n", "否", "0", ""}


def eligible(rows):
    chosen = []
    for r in rows:
        answer, track = r["eligible_yes_no"].strip().lower(), r["track"].strip().lower()
        if answer not in YES | NO:
            raise SystemExit(f"row {r['order']}: eligible_yes_no must be yes or no, not {answer!r}")
        if answer in YES:
            if track not in TRACKS:
                raise SystemExit(f"row {r['order']}: track must be one of {', '.join(TRACKS)}, not {track!r}")
            chosen.append(dict(r, track=track))
    return chosen


def split(rows, n_test=N_TEST, seed=SEED):
    """Shuffle within each track, then deal the tracks out evenly over the two parts."""
    rng, ordered = random.Random(seed), []
    for track in TRACKS:
        group = sorted((r for r in rows if r["track"] == track), key=lambda r: r["pmid"])
        rng.shuffle(group)
        ordered += group
    test = {ordered[int((i + 0.5) * len(ordered) / n_test)]["pmid"] for i in range(n_test)}
    return [dict(r, split="test" if r["pmid"] in test else "tune") for r in ordered]


def main():
    out = EVAL / "gold.csv"
    if out.exists():
        sys.exit("eval/gold.csv already exists; delete it by hand only if you really want a new benchmark")
    with open(EVAL / "gold_candidates.csv", encoding="utf-8-sig", newline="") as f:
        chosen = eligible(list(csv.DictReader(f)))
    if len(chosen) < SIZE:
        sys.exit(f"{len(chosen)} papers are marked eligible, {SIZE} are needed")
    fields = ["pmid", "doi", "title", "journal", "year", "track", "split"]
    with open(out, "x", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(split(chosen[:SIZE]))
    print(f"wrote {SIZE} papers to eval/gold.csv: {SIZE - N_TEST} tune, {N_TEST} test")


if __name__ == "__main__":
    main()
