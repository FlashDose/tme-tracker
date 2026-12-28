# TME paper tracker

A tracker for new tumor microenvironment papers: immunotherapy resistance, and single-cell and spatial studies. It fetches records from PubMed, bioRxiv/medRxiv and selected journals, screens and scores them with a language model, and builds a static website. Summaries and scores are written by AI and can be wrong; this is not medical advice.

Requires Python 3.9 or later and no other packages (macOS or Linux). R is only needed for the evaluation scripts in `eval/`.

```bash
python3 -m unittest discover -s tests   # run the tests (no network)
python3 scripts/fetch.py                # fetch new records from all sources
python3 scripts/score.py --estimate     # what would scoring cost? (calls no model)
python3 scripts/score.py --limit 5      # screen, score, summarise, check and translate 5 papers
python3 scripts/score.py                # ... all pending papers
python3 scripts/images.py               # graphical abstracts of the picks, from PubMed Central
python3 scripts/headline.py             # the headline of the day
python3 scripts/weekly.py               # weekly report, when last week has none yet
python3 scripts/build_site.py           # build the site in docs/
python3 -m http.server 8000 --directory docs   # look at it: http://localhost:8000
```

Scoring needs the `LLM_` settings listed in `.env.example`, in `.env` or in the environment. It only runs in the off-peak hours given in `config/prices.json`, stops at the spending caps in the same file, and records its cost in `data/usage.json`. Every step is saved, so an interrupted run continues without paying twice.

The scoring rules and prompts are in `config/scoring.md`. Papers that were already scored keep their scores when the rules change. To score them again:

```bash
python3 scripts/score.py --rescore --keys 10.1000/example   # chosen papers
python3 scripts/score.py --rescore --all                    # everything (costs money)
```

Search terms are in `config/queries.json`, the prompts of the weekly report in `config/weekly.md`.

## Automatic updates

`.github/workflows/site.yml` fetches, scores, adds pictures and a headline, commits `data/`, tests, builds and publishes. It is started every morning by a timer on a server (`deploy/install_timer.sh`), with a GitHub schedule as a backup. The four `LLM_` settings must be stored as repository secrets, and Settings > Pages > Source must be "GitHub Actions". Problems are collected in one issue with the label `update-failure`, which closes itself after an update without problems.

## Evaluation

```bash
python3 scripts/score_eval.py           # after a change of model or rules; then: Rscript eval/agreement.R
Rscript eval/agreement.R user           # against your own labels in eval/labels_user.csv
python3 scripts/make_gold.py            # benchmark from the ticked eval/gold_candidates.csv
python3 scripts/check_recall.py         # then: Rscript eval/recall.R   (add --split test once, at the end)
Rscript eval/test_eval.R                # tests of the R scripts (needs testthat)
```

The implementation plan (`PLAN.md`), the progress notes and `ACCEPTANCE.md` are in Chinese.
