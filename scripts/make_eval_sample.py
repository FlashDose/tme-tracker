"""Draw the 60 papers used to check the scoring. Usage: python scripts/make_eval_sample.py

Writes eval/sample.csv: 60 original research papers drawn at random (fixed seed) from the
PubMed records with an abstract, split 30 "tune" (rules may be changed after looking at
them) and 30 "test" (looked at once, at the end). Also writes eval/labels_user.csv, the 30
test papers with empty columns for the user to fill in; it carries no scores.
Refuses to overwrite existing files, so the sample cannot change once labelling has started.
"""
import csv
import random
import sys

import store

SEED = 20261223
NOT_ORIGINAL = {"Review", "Systematic Review", "Meta-Analysis", "Published Erratum", "Retraction Notice",
                "Retraction of Publication", "Comment", "Editorial", "Letter", "News", "Practice Guideline"}
EVAL = store.ROOT / "eval"


def draw(papers, abstracts, n=60, n_tune=30, seed=SEED):
    pool = sorted(k for k, p in papers.items()
                  if p["source"] == "pubmed" and abstracts.get(k) and not NOT_ORIGINAL & set(p["types"]))
    if len(pool) < n:
        raise SystemExit(f"only {len(pool)} eligible papers, need {n}")
    picked = random.Random(seed).sample(pool, n)
    return len(pool), [(k, "tune" if i < n_tune else "test") for i, k in enumerate(picked)]


def write(path, header, rows):
    with open(path, "x", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main():
    papers = store.load_papers()
    if (EVAL / "sample.csv").exists():
        sys.exit("eval/sample.csv already exists; delete it by hand only if you really want a new sample")
    size, sample = draw(papers, store.load_abstracts())
    EVAL.mkdir(exist_ok=True)
    write(EVAL / "sample.csv", ["key", "split", "title"], [(k, s, papers[k]["title"]) for k, s in sample])
    write(EVAL / "labels_user.csv", ["key", "title", "journal", "link", "select_yes_no", "notes"],
          [(k, papers[k]["title"], papers[k]["journal"],
            f"https://doi.org/{k}" if papers[k]["doi"] else f"https://pubmed.ncbi.nlm.nih.gov/{papers[k]['pmid']}/",
            "", "") for k, s in sample if s == "test"])
    print(f"pool {size}, sampled {len(sample)}, seed {SEED}")


if __name__ == "__main__":
    main()
