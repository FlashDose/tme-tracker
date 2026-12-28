"""Choose the headline of the day and keep it in data/headlines.json ({date: paper key}).

Usage: python scripts/headline.py

The best pick of the last 7 days that has not been a headline yet; it changes at most once a day
(UTC date). When every recent pick has had its turn, the last headline stays.
"""
import sys
from datetime import datetime, timedelta, timezone

import images
import store

DAYS = 7


def path():
    return store.PAPERS.with_name("headlines.json")


def choose(papers, used, pictures, today):
    """Highest score first; between equal scores one with a picture, then the order of store.rank."""
    since = (today - timedelta(days=DAYS - 1)).isoformat()
    found = [(-p["score_total"], "file" not in pictures.get(k, {}), store.rank(k, p), k) for k, p in papers.items()
             if store.is_featured(p, papers) and p.get("summary_en") and k not in used
             and since <= p.get("first_seen", "") <= today.isoformat()]
    return min(found)[-1] if found else None


def current(papers, headlines):
    """(date, key) of the newest headline that still is a pick, or None."""
    return next(((d, headlines[d]) for d in sorted(headlines, reverse=True)
                 if headlines[d] in papers and store.is_featured(papers[headlines[d]], papers)), None)


def main(today=None, log=print):
    today = today or datetime.now(timezone.utc).date()
    headlines = store.load_json(path(), {})
    if today.isoformat() in headlines:
        log("headline: already chosen today")
        return 0
    papers = store.load_papers()
    key = choose(papers, set(headlines.values()), store.load_json(images.index_path(), {}), today)
    if key:
        headlines[today.isoformat()] = key
        store.save_json(path(), headlines)
    log(f"headline: {key or 'no new pick, the last one stays'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
