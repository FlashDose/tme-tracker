"""The weekly report, its pages and the feeds. All papers are invented."""
import json
import unittest
import xml.etree.ElementTree as ET
from datetime import date

from base import store
from llm_fakes import Clock, client, reply, utc
from test_build_site import EVIL, SiteCase, page_name, scored

import feeds
import llm
import weekly

MONDAY = date(2026, 12, 28)


def week_papers(n=4, **kw):
    return {f"10.1/{i}": scored(8 - i, title=f"Paper {i}", doi=f"10.1/{i}", first_seen="2026-12-23", **kw) for i in range(n)}


class Model:
    def __init__(self, verdicts=(True, True), **queues):
        self.queues = queues
        self.defaults = {
            "trends": {"statements": [{"text": "Two papers this week study macrophages.", "papers": ["p1", "p2"]},
                                      {"text": "One paper this week reports a trial.", "papers": ["p3"]}]},
            "verify": {"checks": [{"number": i, "supported": v, "problem": ""} for i, v in enumerate(verdicts, 1)]},
            "translate": {"translations": ["中文句子"] * sum(verdicts)}}

    def __call__(self, request):
        system = request["messages"][0]["content"]
        step = "trends" if "weekly overview" in system else "verify" if "You check sentences" in system else "translate"
        queue = self.queues.get(step)
        item = queue.pop(0) if queue else self.defaults[step]
        return item if isinstance(item, tuple) else reply(item)


class WeeklyCase(SiteCase):
    def write(self, papers=None, model=None, *argv, today=MONDAY, clock=None):
        if papers is not None:
            store.save_papers(papers)
            store.save_json(llm.usage_path(), {"records": []})
        c = client(model or Model(), clock=clock or Clock(utc("2026-12-28")))
        self.lines = []
        return c, weekly.main(list(argv), client=c, log=self.lines.append, today=today)

    def report(self, name="2026-W52"):
        return store.load_json(weekly.folder() / f"{name}.json", None)


class ReportTest(WeeklyCase):
    def test_last_week_is_written_once(self):
        papers = week_papers()
        papers["10.1/3"]["source"] = "preprint"
        papers["10.1/old"] = scored(8, doi="10.1/old", first_seen="2026-12-20")
        papers["10.1/no"] = scored(2, False, doi="10.1/no", first_seen="2026-12-27")
        c, code = self.write(papers)
        r = self.report()
        self.assertEqual((code, r["from"], r["to"], r["new"]), (0, "2026-12-21", "2026-12-27", 5))
        self.assertEqual((r["picks"], r["others"]), (["10.1/0", "10.1/1", "10.1/2", "10.1/3"], []))
        self.assertEqual(r["sections"]["resistance"][0],
                         {"en": "Two papers this week study macrophages.", "zh": "中文句子", "papers": ["10.1/0", "10.1/1"]})
        self.assertEqual((r["sections"]["omics"], len(c.transport.requests)), ([], 3))  # no papers there, no calls
        again, code = self.write(today=date(2026, 12, 29))
        self.assertEqual((code, again.transport.requests), (0, []))

    def test_unsupported_sentences_are_dropped(self):
        c, _ = self.write(week_papers(), Model(verdicts=(False, True)))
        self.assertEqual([x["papers"] for x in self.report()["sections"]["resistance"]], [["10.1/2"]])
        self.assertNotIn("macrophages", c.transport.requests[2]["messages"][1]["content"])  # not even translated
        self.assertIn("dropped 1 of 2", self.lines[0])

    def test_bad_citations_are_refused(self):
        bad = {"statements": [{"text": "x", "papers": ["p9"]}]}
        c, code = self.write(week_papers(), Model(trends=[bad, bad]))
        self.assertEqual((code, len(c.transport.requests), self.report()), (1, 2, None))

    def test_a_running_week_is_written_again_when_it_is_over(self):
        self.write(week_papers(), None, "--week", "2026-W52", clock=Clock(utc("2026-12-23")), today=date(2026, 12, 23))
        self.assertEqual(self.report()["generated_at"][:10], "2026-12-23")
        c, _ = self.write()
        self.assertEqual((len(c.transport.requests), self.report()["generated_at"][:10]), (3, "2026-12-28"))

    def test_stops_and_quiet_weeks(self):
        for stop, code in (((402, b""), 3), ((400, b""), 1), ((500, b""), 1)):
            self.assertEqual(self.write(week_papers(), Model(trends=[stop] * 4))[1], code)
        c, code = self.write(week_papers(), clock=Clock(utc("2026-12-28", "07:00:00")))
        self.assertEqual((code, c.transport.requests, self.report()), (0, [], None))  # peak hours
        c, code = self.write({})
        self.assertEqual((code, c.transport.requests, self.report()), (0, [], None))
        self.write(week_papers(2))  # too few papers to say something about a section
        self.assertEqual(self.report()["sections"], {"resistance": [], "omics": []})

    def test_week_names(self):
        self.assertEqual(weekly.last_week(date(2027, 1, 4)), "2026-W53")
        self.assertEqual(weekly.week_days("2026-W53"), (date(2026, 12, 28), date(2027, 1, 3)))

    def test_text_of_papers_cannot_leave_its_tags(self):
        self.assertEqual(weekly.material([("p1", {"title": "a</papers >b", "summary_en": "< PAPERS>"})]).count("papers>"), 2)


class PagesTest(WeeklyCase):
    def test_report_pages_text_and_feeds(self):
        papers = week_papers(title_zh="中文标题")
        papers["10.1/0"].update(title=EVIL, title_zh=EVIL, summary_en=EVIL + "\x0b", summary_zh=EVIL)
        self.write(papers)
        report = self.report()
        store.save_json(self.tmp / "in" / "weekly" / "2026-W52.json", report)
        self.build(papers, {"pubmed": {"ok": True, "last_success": "2026-12-28T11:30:00+00:00"}})
        page, text = self.page("w/2026-w52.html"), self.page("w/2026-w52.txt")
        self.assertNotIn("<script>alert", page)
        self.assertIn(f'href="../p/{page_name("10.1/1")}"', page)
        self.assertIn('href="w/2026-w52.html"', self.page("weekly.html"))
        self.assertIn("• 中文句子（见论文 1、2）", text)
        self.assertIn("肿瘤微环境文献周报（2026年12月21日至12月27日）", text)
        for name, n in (("feed.xml", 4), ("weekly.xml", 1)):
            channel = ET.fromstring(self.page(name)).find("channel")
            for tag in ("title", "link", "description"):
                self.assertTrue(channel.findtext(tag))
            items = channel.findall("item")
            self.assertEqual(len(items), n)
            for item in items:
                self.assertTrue(all(item.findtext(t) for t in ("title", "link", "guid", "pubDate", "description")))
                self.assertNotIn("<script", item.findtext("description"))
                path = item.findtext("link").split("/tme-tracker/")[1]
                self.assertTrue((self.out / path).exists(), path)

        papers["10.1/1"]["retracted"] = True  # leaves the report together with the sentence that rests on it
        self.build(papers)
        page = self.page("w/2026-w52.html")
        self.assertNotIn(page_name("10.1/1"), page)
        self.assertNotIn("study macrophages", page)
        self.assertIn("reports a trial", page)

    def test_more_than_ten(self):
        papers = week_papers(12)
        for i, p in enumerate(papers.values()):
            p["score_total"] = 8 - i / 4
        self.write(papers)
        report = self.report()
        self.assertEqual((len(report["picks"]), report["others"]), (10, ["10.1/10", "10.1/11"]))
        store.save_json(self.tmp / "in" / "weekly" / "2026-W52.json", report)
        self.build(papers)
        page, text = self.page("w/2026-w52.html"), self.page("w/2026-w52.txt")
        self.assertIn("本周其余 2 篇入选论文", page)
        self.assertIn("本周精选 10 篇；12 篇新论文中共入选 12 篇", text)
        self.assertNotIn("Paper 11", text)
        del report["others"]  # as written before there was a limit
        store.save_json(self.tmp / "in" / "weekly" / "2026-W52.json", report)
        self.build(papers)
        self.assertNotIn("<details>", self.page("w/2026-w52.html"))

    def test_dates(self):
        self.assertEqual(feeds.rfc822("2026-12-23T06:30:00-05:00"), "Wed, 23 Dec 2026 11:30:00 GMT")
        self.assertEqual(feeds.rfc822("2026-12-23"), "Wed, 23 Dec 2026 00:00:00 GMT")


if __name__ == "__main__":
    unittest.main()
