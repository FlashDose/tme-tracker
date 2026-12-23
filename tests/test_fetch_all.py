import contextlib
import io
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from base import OfflineTestCase, store

import fetch
import fetch_pubmed

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def day(n):
    return (NOW.date() - timedelta(days=n)).isoformat()


class RunTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.starts, self.counts, self.broken = {}, {}, set()
        # A fake source: one paper for every day between `start` and today.
        sources = {name: self.source(name) for name in fetch.SOURCES}
        for patcher in (mock.patch.dict(fetch.SOURCES, sources),
                        mock.patch.object(fetch, "utc_now", lambda: self.now),
                        mock.patch.object(fetch_pubmed, "complete_recent", return_value=0),
                        mock.patch.object(fetch_pubmed, "lookup_dois", return_value=0),
                        mock.patch.object(fetch_pubmed, "mark_retracted", return_value=0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = NOW

    def source(self, name):
        def run(cfg, start, end, papers, abstracts):
            self.starts[name] = start
            if name in self.broken:
                papers["half-written"] = {}
                raise OSError("boom https://x.example/q?api_key=SECRET123")
            today, new = self.now.date(), 0
            count = self.counts.get(name, (today - start).days + 1)
            for i in range(count):
                date_ = (today - timedelta(days=i)).isoformat()
                new += store.merge(papers, {"doi": f"10.1/{name}-{date_}", "title": name})[1]
            return {"count": count, "new": new}
        return run

    def run_fetch(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = fetch.main(list(argv))
        return code, out.getvalue()

    def states(self):
        return store.load_json(fetch.sources_path(), {})

    def test_waits_for_a_scoring_run(self):
        with store.exclusive(), mock.patch.object(store, "LOCK_WAIT", 0):
            self.assertEqual(self.run_fetch()[0], 4)
            with mock.patch("sys.argv", ["fetch_pubmed.py"]), self.assertRaises(SystemExit):
                fetch_pubmed.main()
        self.assertEqual(self.starts, {})

    def test_updated_within(self):
        self.assertEqual(self.run_fetch("--updated-within", "12")[0], 1)  # never
        self.run_fetch("--fail", "crossref")
        self.now += timedelta(hours=11.9)
        self.assertEqual(self.run_fetch("--updated-within", "12")[0], 0)
        self.run_fetch("--fail", "pubmed,preprint,crossref")  # a failed run is no update
        self.now += timedelta(hours=0.2)
        self.assertEqual(self.run_fetch("--updated-within", "12")[0], 1)

    def test_all_ok_and_second_run_adds_nothing(self):
        self.assertEqual(self.run_fetch()[0], 0)
        first = self.states()
        self.assertEqual({n: s["ok"] for n, s in first.items()}, dict.fromkeys(fetch.SOURCES, True))
        self.assertEqual(first["pubmed"]["last_new"], 8)
        self.run_fetch()
        self.assertEqual([s["last_new"] for s in self.states().values()], [0, 0, 0])
        self.assertEqual(self.run_fetch("--check"), (0, "all sources ok\n"))

    def test_one_failure_leaves_the_others_and_hides_keys(self):
        self.broken = {"crossref"}
        code, out = self.run_fetch()
        self.assertEqual(code, 0)
        self.assertIn("SOURCE FAILED: crossref", out)
        state = self.states()
        self.assertFalse(state["crossref"]["ok"])
        self.assertEqual(state["crossref"]["last_success"], "")
        self.assertNotIn("SECRET123", out + str(state))
        self.assertTrue(state["pubmed"]["ok"] and state["preprint"]["ok"])
        papers = store.load_papers()
        self.assertNotIn("half-written", papers)
        self.assertEqual(len(papers), 16)
        code, out = self.run_fetch("--check")
        self.assertEqual(code, 1)
        self.assertIn("crossref", out)

    def test_all_failing_exits_1(self):
        self.broken = set(fetch.SOURCES)
        self.assertEqual(self.run_fetch()[0], 1)
        self.assertEqual(self.run_fetch("--only", "pubmed")[0], 1)

    def test_forced_failure_and_only(self):
        code, out = self.run_fetch("--fail", "preprint")
        self.assertEqual(code, 0)
        self.assertIn("SOURCE FAILED: preprint: RuntimeError: forced failure", out)
        self.assertNotIn("preprint", self.starts)
        self.starts.clear()
        self.run_fetch("--only", "crossref")
        self.assertEqual(list(self.starts), ["crossref"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertRaises(SystemExit, fetch.main, ["--only", "nothing"])

    def test_ten_day_outage_is_caught_up(self):
        self.now = NOW - timedelta(days=10)
        self.run_fetch()
        self.now = NOW - timedelta(days=5)
        self.broken = {"pubmed"}
        self.run_fetch()
        self.assertEqual(self.states()["pubmed"]["last_success"][:10], day(10))
        self.broken, self.now = set(), NOW
        self.run_fetch()
        self.assertEqual(self.starts["pubmed"].isoformat(), day(13))
        self.assertEqual(self.starts["preprint"].isoformat(), day(8))  # succeeded 5 days ago
        papers = store.load_papers()
        for n in range(11):
            self.assertIn(f"10.1/pubmed-{day(n)}", papers)

    def test_lookback(self):
        today = NOW.date()
        for ago, days in ((None, 7), (0, 7), (4, 7), (5, 8), (10, 13)):
            state = {} if ago is None else {"last_success": day(ago) + "T00:00:00+00:00"}
            self.assertEqual(fetch.lookback(state, today), days, ago)
        self.run_fetch("--days", "2")
        self.assertEqual(self.starts["pubmed"].isoformat(), day(2))

    def test_three_zero_days_is_a_failure(self):
        self.counts = {"preprint": 0}
        for n, streak in ((3, 1), (3, 1), (2, 2), (2, 2), (1, 3)):
            self.now = NOW - timedelta(days=n)
            code, out = self.run_fetch()
            state = self.states()["preprint"]
            self.assertEqual((code, state["zero_streak"], state["ok"]), (0, streak, streak < 3))
        self.assertIn("SOURCE FAILED: preprint: 0 papers", out)
        self.assertEqual(self.run_fetch("--check")[0], 1)
        self.counts, self.now = {}, NOW
        self.run_fetch()
        state = self.states()["preprint"]
        self.assertEqual((state["zero_streak"], state["ok"], state["error"]), (0, True, ""))

    def test_upkeep_failure_keeps_new_papers_but_reports_pubmed(self):
        with mock.patch.object(fetch_pubmed, "mark_retracted", side_effect=OSError("down")):
            code, out = self.run_fetch()
        self.assertEqual(code, 0)
        self.assertIn("SOURCE FAILED: pubmed", out)
        self.assertEqual((self.states()["pubmed"]["ok"], self.states()["pubmed"]["last_success"]), (False, ""))
        self.assertIn(f"10.1/pubmed-{day(0)}", store.load_papers())


if __name__ == "__main__":
    unittest.main()
