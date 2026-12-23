import json
import unittest
from datetime import date
from unittest import mock

from base import FIXTURES, OfflineTestCase, store

import fetch_crossref
import fetch_pubmed

CFG = store.load_json(store.ROOT / "config" / "queries.json", None)
ONE = dict(CFG, crossref_journals=[{"name": "Science", "issn": "0036-8075"}])
TUMOR = "10.1126/science.aed1271"
TRIAL = "10.1038/s41591-026-04453-z"


def items():
    return json.loads((FIXTURES / "crossref.json").read_text("utf-8"))["message"]["items"]


def run(records, papers=None, abstracts=None):
    papers = {} if papers is None else papers
    with mock.patch.object(fetch_crossref, "works", return_value=records):
        result = fetch_crossref.fetch(ONE, date(2026, 12, 1), date(2026, 12, 8), papers,
                                      {} if abstracts is None else abstracts)
    return papers, result


class ConfigTest(OfflineTestCase):
    def test_journals(self):
        journals = CFG["crossref_journals"]
        self.assertEqual(len(journals), 12)
        for journal in journals:
            self.assertRegex(journal["issn"], r"^\d{4}-\d{3}[\dX]$")

    def test_title_terms(self):
        for title in ("Tumour-draining lymph nodes", "Metastasis suppressors", "PD-1 blockade", "CAR T cells",
                      "Macrophages in wound repair", "Glioblastoma evolution", "Cancer-associated fibroblasts"):
            self.assertTrue(fetch_pubmed.matches(CFG["crossref_title_terms"], title), title)
        for title in ("Perovskite photovoltaics", "Ancient evolution of human pathogens",
                      "Meta-decision-making in hierarchical planning", "Naked mole rats breathe through skin"):
            self.assertFalse(fetch_pubmed.matches(CFG["crossref_title_terms"], title), title)


class FilterTest(OfflineTestCase):
    def test_saved_records(self):
        abstracts = {}
        papers, result = run(items(), abstracts=abstracts)
        self.assertEqual(sorted(papers), sorted([TUMOR, TRIAL, "10.1016/j.ccell.2026.11.013",
                                                 "10.1126/science.ads2079"]))
        self.assertEqual(result, {"count": 4, "new": 4})
        p = papers[TUMOR]
        self.assertEqual((p["source"], p["status"], p["journal"], p["pmid"], p["has_abstract"]),
                         ("crossref", "pending", "Science", "", True))
        self.assertNotIn("\n", p["title"])
        self.assertTrue(abstracts[TUMOR].startswith("Placeholder abstract"))
        self.assertFalse(papers["10.1016/j.ccell.2026.11.013"]["has_abstract"])
        self.assertTrue(papers[TRIAL]["preprint_ref"].startswith("10.21203/"))

    def test_news_and_notices_are_excluded(self):
        def item(doi, title, **kw):
            return {"DOI": doi, "title": [title], "created": {"date-time": "2026-12-02T00:00:00Z"}, **kw}
        titles = ["Author Correction: tumor cells", "Publisher Correction: tumor cells", "Erratum: tumor cells",
                  "Retraction Note: tumor cells", "Editorial Expression of Concern: tumor cells",
                  "Editorial: cancer", "Correction to: tumor cells", "Reply to: tumor cells",
                  "Retraction notice to tumor cells"]
        records = [item(f"10.1/{i}", t) for i, t in enumerate(titles)]
        records.append(item("10.1038/d41586-026-1", "Cancer news"))
        records.append(item("10.1/keep", "Correction of mutant p53 function in tumor cells"))
        self.assertEqual(list(run(records)[0]), ["10.1/keep"])

    def test_retraction_notice_marks_the_stored_paper(self):
        papers = {}
        store.merge(papers, {"doi": "10.1/bad", "title": "Original", "pmid": "1"})
        run([{"DOI": "10.1/note", "title": ["Statement about a tumor study"],
              "update-to": [{"type": "retraction", "DOI": "10.1/BAD"}]}], papers)
        self.assertEqual(list(papers), ["10.1/bad"])
        self.assertTrue(papers["10.1/bad"]["retracted"])

    def test_title_line_breaks(self):
        self.assertEqual(fetch_crossref.title_of({"title": ["CO\n   <sub>2</sub>\n   /HCO sensing"]}),
                         "CO2/HCO sensing")
        self.assertEqual(fetch_crossref.title_of({"title": ["In\n  <i>BAP1</i>\n  -deficient"]}),
                         "In BAP1 -deficient")


class PagingTest(OfflineTestCase):
    def test_cursor_and_parameters(self):
        def page(n, cursor):
            return {"status": "ok", "message": {"items": [{}] * n, "next-cursor": cursor}}
        with mock.patch.object(fetch_crossref, "get_json", side_effect=[page(200, "b"), page(3, "c")]) as get:
            self.assertEqual(len(fetch_crossref.works("1-2", date(2026, 12, 1))), 203)
        url, params = get.call_args.args
        self.assertTrue(url.endswith("/journals/1-2/works"))
        self.assertEqual(params["filter"], "from-created-date:2026-12-01,type:journal-article")
        self.assertEqual(params["cursor"], "b")
        self.assertNotIn("mailto", params)
        self.assertNotIn("@", fetch_crossref.get_json.__globals__["USER_AGENT"])

    def test_cut_off_listing_fails(self):
        reply = {"status": "ok", "message": {"items": [{}] * 10, "total-results": 40}}
        with mock.patch.object(fetch_crossref, "get_json", return_value=reply):
            self.assertRaises(RuntimeError, fetch_crossref.works, "1-2", date(2026, 12, 1))


if __name__ == "__main__":
    unittest.main()
