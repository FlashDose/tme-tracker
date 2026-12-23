# TME paper tracker

A tracker for new tumor microenvironment papers: immunotherapy resistance, and single-cell and spatial studies. It fetches records from PubMed, bioRxiv/medRxiv and selected journals, screens and scores them with a language model, and builds a static website. Summaries and scores are written by AI and can be wrong; this is not medical advice.

Requires Python 3.9 or later and no other packages (macOS or Linux). R is only needed for the evaluation scripts in `eval/`.

```bash
python3 -m unittest discover -s tests   # run the tests (no network)
python3 scripts/fetch.py                # fetch new records from all sources
python3 scripts/score.py --estimate     # what would scoring cost? (calls no model)
python3 scripts/score.py --limit 5      # screen, score, summarise and translate 5 papers
python3 scripts/score.py                # ... all pending papers
python3 scripts/build_site.py           # build the site in docs/
```

Scoring needs the `LLM_` settings listed in `.env.example`, in `.env` or in the environment. It only runs in the off-peak hours given in `config/prices.json`, stops at the spending caps in the same file, and records its cost in `data/usage.json`. Every step is saved, so an interrupted run continues without paying twice.

The scoring rules and prompts are in `config/scoring.md`. Papers that were already scored keep their scores when the rules change. To score them again:

```bash
python3 scripts/score.py --rescore --keys 10.1000/example   # chosen papers
python3 scripts/score.py --rescore --all                    # everything (costs money)
```

Search terms are in `config/queries.json`. The implementation plan (in Chinese) is in `PLAN.md`.
