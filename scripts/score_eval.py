"""Score the 60 evaluation papers with the current model and rules, for eval/agreement.R.
Usage: python scripts/score_eval.py

Starts every paper from the beginning and writes only eval/model_decisions.csv (and the cost
to data/usage.json); the papers on the site keep their scores and summaries.
Do not open that file before filling in eval/labels_user.csv: it would give the answers away.
"""
import csv
import sys
from concurrent.futures import ThreadPoolExecutor

import llm
import material
import score
import store

EVAL = store.ROOT / "eval"
WORKERS = 30


class Trial(score.Scorer):
    """Scores in memory; no summary, check or translation."""

    def save(self, key, drop=(), **fields):
        for name in drop:
            self.papers[key].pop(name, None)
        self.papers[key].update(fields)

    def write_up(self, key, user, source):
        pass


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


def run(sample, client, log=print):
    papers = store.load_papers()
    keys = [s["key"] for s in sample if s["key"] in papers]
    for key in keys:
        for field in store.SCORE_FIELDS:
            papers[key].pop(field, None)
    numbers, prompts = score.load_rules()
    tracks = set(store.load_json(score.QUERIES, None)["tracks"])
    trial = Trial(client, papers, material.fill_abstracts(keys, papers, log=log), numbers, prompts, tracks, log)
    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(trial.process, keys))
    return decisions(sample, papers)


def main(client=None, log=print):
    with open(EVAL / "sample.csv", encoding="utf-8", newline="") as f:
        sample = list(csv.DictReader(f))
    client = client or llm.LLM()
    try:
        with store.exclusive():
            rows = run(sample, client, log)
    except store.Busy as e:
        log(str(e))
        return 4
    missing = [r["key"] for r in rows if not r["selected"]]
    if client.stopped or missing:  # keep the last complete result
        log(f"nothing written: {client.stopped or 'no decision for ' + ', '.join(missing)}")
        return 1
    with open(EVAL / "model_decisions.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    log(f"{len(rows)} papers decided, {client.spent_now:.4f} USD")
    return 0


if __name__ == "__main__":
    sys.exit(main())
