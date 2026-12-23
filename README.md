# TME paper tracker

A tracker for new tumor microenvironment papers: immunotherapy resistance, and single-cell and spatial studies. Test version; papers are matched by keyword only and have not been screened.

```bash
python3 scripts/fetch_pubmed.py --days 7   # fetch new records from PubMed
python3 scripts/build_site.py              # build docs/index.html
```

Requires Python 3.9 or later and no other packages. The implementation plan (in Chinese) is in `PLAN.md`.
