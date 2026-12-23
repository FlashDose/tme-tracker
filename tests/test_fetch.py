import contextlib
import io
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from unittest import mock

from base import FIXTURES, OfflineTestCase, store

import fetch_pubmed

STRUCTURED, NO_DOI, COLLECTIVE, NO_ABSTRACT = "43228454", "30610800", "43224076", "43201478"


def parsed():
    root = ET.parse(FIXTURES / "efetch.xml").getroot()
    return {paper["pmid"]: (paper, abstract) for paper, abstract in map(fetch_pubmed.parse, root)}


class ParseTest(OfflineTestCase):
    def test_structured_abstract(self):
        paper, abstract = parsed()[STRUCTURED]
        lines = abstract.split("\n")
        self.assertEqual([x.split(":")[0] for x in lines], ["BACKGROUND", "METHODS", "RESULTS", "CONCLUSIONS"])
        self.assertTrue(all(x.endswith("with inline markup kept.") for x in lines))
        self.assertTrue(paper["doi"].startswith("10."))
        self.assertEqual(paper["doi"], paper["doi"].lower())
        self.assertRegex(paper["entered"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(paper["title"] and paper["journal"] and paper["authors"] and paper["types"])

    def test_no_doi(self):
        paper, abstract = parsed()[NO_DOI]
        self.assertEqual(paper["doi"], "")
        self.assertEqual(store.key_for(paper), "pmid:" + NO_DOI)
        self.assertTrue(abstract)

    def test_collective_author(self):
        root = ET.parse(FIXTURES / "efetch.xml").getroot()
        article = next(a for a in root if a.findtext("MedlineCitation/PMID") == COLLECTIVE)
        name = " ".join(article.findtext("MedlineCitation/Article/AuthorList/Author/CollectiveName").split())
        self.assertIn(name, fetch_pubmed.parse(article)[0]["authors"])

    def test_no_abstract(self):
        self.assertEqual(parsed()[NO_ABSTRACT][1], "")


class QueryTest(OfflineTestCase):
    def test_build_query(self):
        cfg = {"tme_terms": ["tumor microenvironment", "TME"], "tracks": {"omics": {"extra": "x[tiab] OR y[tiab]"}}}
        self.assertEqual(fetch_pubmed.build_query(cfg, "omics"),
                         '("tumor microenvironment"[tiab] OR "TME"[tiab]) AND (x[tiab] OR y[tiab])')

    def test_search_reads_saved_response(self):
        raw = (FIXTURES / "esearch.json").read_bytes()
        with mock.patch.object(fetch_pubmed, "call", return_value=raw):
            ids = fetch_pubmed.search("q", date(2026, 12, 1), date(2026, 12, 2))
        self.assertEqual(sorted(ids), sorted([STRUCTURED, NO_DOI, COLLECTIVE, NO_ABSTRACT]))


class MainTest(OfflineTestCase):
    def run_main(self):
        def fake_call(endpoint, params):
            name = "esearch.json" if endpoint == "esearch.fcgi" else "efetch.xml"
            return (FIXTURES / name).read_bytes()
        out = io.StringIO()
        with mock.patch.object(fetch_pubmed, "call", fake_call), \
                mock.patch("sys.argv", ["fetch_pubmed.py", "--days", "7"]), contextlib.redirect_stdout(out):
            fetch_pubmed.main()
        return out.getvalue().strip().split("\n")[-1]

    def test_second_run_adds_nothing_and_keeps_data(self):
        self.assertIn("new 4, total 4, not parsed 0", self.run_main())
        papers, abstracts = store.load_papers(), store.load_abstracts()
        for paper in papers.values():
            self.assertEqual((paper["source"], paper["status"]), ("pubmed", "pending"))
        key = next(k for k, p in papers.items() if p["pmid"] == STRUCTURED)
        papers[key].update(status="scored", scores={"a": 1}, first_seen="2026-01-01")
        store.save_papers(papers)
        self.assertIn("new 0, total 4", self.run_main())
        again = store.load_papers()[key]
        self.assertEqual((again["status"], again["scores"], again["first_seen"]), ("scored", {"a": 1}, "2026-01-01"))
        self.assertEqual(store.load_abstracts(), abstracts)

    def test_empty_abstract_does_not_replace_cached_one(self):
        self.run_main()
        abstracts = store.load_abstracts()
        key = next(k for k, p in store.load_papers().items() if p["pmid"] == NO_ABSTRACT)
        abstracts[key] = "kept placeholder"
        store.save_abstracts(abstracts)
        self.run_main()
        self.assertEqual(store.load_abstracts()[key], "kept placeholder")


if __name__ == "__main__":
    unittest.main()
