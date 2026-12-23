"""Fetch all sources into data/papers.json and record their health in data/sources.json.

Usage: python scripts/fetch.py [--days N] [--only pubmed,preprint,crossref] [--fail SOURCE]
       python scripts/fetch.py --check              # exit 1 if a source is in trouble
       python scripts/fetch.py --updated-within 12  # exit 0 if that many hours had an update

Every source runs on its own copy of the data, so a failed one changes nothing and does
not stop the others. Without --days, a source looks back "days since its last success + 3"
(at least 7), so an outage is caught up automatically.
Exit code: 0 when at least one source worked (failures are printed), 1 when all failed,
4 when another fetch or scoring process is running.
"""
import argparse
import copy
import re
import sys
from datetime import date, datetime, timedelta, timezone

import fetch_crossref
import fetch_preprints
import fetch_pubmed
import store

SOURCES = {"pubmed": fetch_pubmed.fetch, "preprint": fetch_preprints.fetch, "crossref": fetch_crossref.fetch}
MIN_DAYS, OVERLAP_DAYS, ZERO_LIMIT = 7, 3, 3


def sources_path():
    return store.PAPERS.with_name("sources.json")


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def lookback(state, today):
    last = state.get("last_success")
    if not last:
        return MIN_DAYS
    return max(MIN_DAYS, (today - date.fromisoformat(last[:10])).days + OVERLAP_DAYS)


def short_error(exc):
    """One short line without URL query strings or keys."""
    text = f"{type(exc).__name__}: {exc}"
    text = re.sub(r"\?\S+", "?...", " ".join(text.split()))
    text = re.sub(r"(?i)(api_key|token|key)=[^&\s]+", r"\1=...", text)
    return text[:200]


def succeeded(state, result, now):
    today = now.date().isoformat()
    streak, zero_date = state.get("zero_streak", 0), state.get("zero_date", "")
    if result["count"]:
        streak, zero_date = 0, ""
    elif zero_date != today:  # several runs on one day count once
        streak, zero_date = streak + 1, today
    state.update(last_attempt=now.isoformat(), last_success=now.isoformat(), last_count=result["count"],
                 last_new=result["new"], zero_streak=streak, zero_date=zero_date,
                 error=f"0 papers on {streak} days in a row" if streak >= ZERO_LIMIT else "",
                 ok=streak < ZERO_LIMIT)


def failed(state, exc, now):
    """last_success stays, so the next run looks back far enough."""
    state.setdefault("last_success", "")
    state.setdefault("zero_streak", 0)
    state.update(last_attempt=now.isoformat(), last_count=0, last_new=0, error=short_error(exc), ok=False)


def check():
    bad = {name: s for name, s in store.load_json(sources_path(), {}).items() if not s.get("ok")}
    for name, state in bad.items():
        print(f"SOURCE FAILED: {name}: {state.get('error')} (last success: {state.get('last_success') or 'never'})")
    if not bad:
        print("all sources ok")
    return 1 if bad else 0


def updated_within(hours):
    """0 (true for a shell) when some source was fetched successfully in the last `hours`."""
    last = max((s.get("last_success") or "" for s in store.load_json(sources_path(), {}).values()), default="")
    recent = bool(last) and utc_now() - datetime.fromisoformat(last) < timedelta(hours=hours)
    print(f"last update: {last or 'never'}")
    return 0 if recent else 1


def parse_args(argv):
    def names(value):
        chosen = [x.strip() for x in value.split(",") if x.strip()]
        unknown = [x for x in chosen if x not in SOURCES]
        if unknown or not chosen:
            raise argparse.ArgumentTypeError(f"unknown source {unknown}; choose from {','.join(SOURCES)}")
        return chosen

    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, help="look back this many days instead of the automatic value")
    ap.add_argument("--only", type=names, default=list(SOURCES), help="comma-separated sources")
    ap.add_argument("--fail", type=names, default=[], help="make these sources fail (for testing)")
    ap.add_argument("--check", action="store_true", help="only report the state of the sources")
    ap.add_argument("--updated-within", type=float, metavar="HOURS", help="only tell whether there was a recent update")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if args.check:
        return check()
    if args.updated_within is not None:
        return updated_within(args.updated_within)
    try:
        with store.exclusive():
            return run(args)
    except store.Busy as e:
        print(e)
        return 4


def run(args):
    cfg = store.load_json(store.ROOT / "config" / "queries.json", None)
    papers, abstracts = store.load_papers(), store.load_abstracts()
    states = store.load_json(sources_path(), {})
    now = utc_now()
    today = now.date()
    errors, results = {}, {}

    for name in (n for n in SOURCES if n in args.only):
        state = states.setdefault(name, {})
        days = args.days if args.days is not None else lookback(state, today)
        draft, draft_abstracts = copy.deepcopy(papers), dict(abstracts)
        try:
            if name in args.fail:
                raise RuntimeError("forced failure (--fail)")
            # +1 day: the sources may already be on tomorrow's date
            result = SOURCES[name](cfg, today - timedelta(days=days), today + timedelta(days=1),
                                   draft, draft_abstracts)
        except Exception as exc:  # one broken source must not stop the others
            errors[name] = exc
            failed(state, exc, now)
            continue
        papers, abstracts = draft, draft_abstracts
        results[name] = (days, result)

    # PubMed upkeep runs last, so that it also sees what the other sources just added.
    upkeep = ""
    if "pubmed" in results:
        draft, draft_abstracts = copy.deepcopy(papers), dict(abstracts)
        try:
            refetched = fetch_pubmed.complete_recent(draft, draft_abstracts, today)
            upgraded = fetch_pubmed.lookup_dois(cfg, draft, draft_abstracts)
            retracted = fetch_pubmed.mark_retracted(draft)
        except Exception as exc:
            errors["pubmed"] = exc
        else:
            papers, abstracts = draft, draft_abstracts
            upkeep = f"refetched {refetched}, found by DOI {upgraded}, retracted in PubMed {retracted}"

    for name, (days, result) in results.items():
        if name in errors:  # new records are kept, but the run does not count as a success
            failed(states[name], errors[name], now)
            continue
        succeeded(states[name], result, now)
        print(f"{name}: looked back {days} days, {result['count']} papers, {result['new']} new")

    store.mark_retracted_titles(papers)
    store.link_preprints(papers)
    expired, revived = store.expire_unscored(papers, date.today().isoformat())
    store.save_papers(papers)
    store.save_abstracts(abstracts)
    store.save_json(sources_path(), states)

    if upkeep:
        print(f"upkeep: {upkeep}")
    linked = sum(1 for p in papers.values() if p.get("preprint_of"))
    print(f"total {len(papers)}, linked preprints {linked}, unscored {expired}, back to pending {revived}")
    for name, exc in errors.items():
        print(f"SOURCE FAILED: {name}: {short_error(exc)}")
    for name, state in states.items():
        if name in results and name not in errors and not state["ok"]:
            print(f"SOURCE FAILED: {name}: {state['error']}")
    return 1 if len(errors) == len(args.only) else 0


if __name__ == "__main__":
    sys.exit(main())
