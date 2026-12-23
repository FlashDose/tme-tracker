"""Full text and abstracts, with invented sample text only."""
import io
import json
import unittest
import urllib.error
from unittest import mock

from base import FIXTURES, OfflineTestCase, store

import fetch_pubmed
import material

XML = (FIXTURES / "fulltext.xml").read_bytes()


def http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))


class ParseTest(OfflineTestCase):
    def test_keeps_content_and_drops_the_rest(self):
        text = material.parse_fulltext(XML, 60000)
        for mark in ("Invented abstract", "INTROMARK", "METHODMARK", "RESULTMARK", "DISCUSSMARK",
                     "CAPTIONMARK", "DATAMARK", "BACKDATAMARK", "NESTEDDATAMARK", "FNDATAMARK", "## Data availability",
                     "## Imaginary cells shape an imaginary niche", "with inline markup."):
            self.assertIn(mark, text)
        for mark in ("AUTHORNAME", "AFFILIATION", "COIMARK", "CONTRIBMARK", "FNMARK", "REFERENCEMARK",
                     "GRAPHICALONLY", "background17",
                     "ETHICSMARK", "FOOTMARK", "EMAILMARK", "BODYREFMARK", "SUPPMARK"):
            self.assertNotIn(mark, text)
        self.assertEqual(text.count("DATAMARK deposited"), 1)

    def test_truncation_priority(self):
        text = material.parse_fulltext(XML, 2900)
        self.assertLessEqual(len(text), 2900)
        for mark in ("Invented abstract", "RESULTMARK", "METHODMARK", "DATAMARK", "BACKDATAMARK"):
            self.assertIn(mark, text)
        self.assertNotIn("INTROMARK", text)
        self.assertNotIn("DISCUSSMARK", text)

    def test_short_or_missing_body_is_not_full_text(self):
        self.assertIsNone(material.parse_fulltext(b"<article><body><p>tiny</p></body></article>", 60000))
        self.assertIsNone(material.parse_fulltext(b"<article><front/></article>", 60000))


class PrepareTest(OfflineTestCase):
    def prepare(self, pmcid="PMC1"):
        return material.prepare("k", {"pmcid": pmcid}, {"k": "made-up abstract"}, 60000)

    def test_fulltext_is_cached_under_cache(self):
        with mock.patch.object(material, "get", return_value=XML) as get:
            self.assertEqual(self.prepare()[1], "fulltext")
            self.assertEqual(self.prepare()[1], "fulltext")
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args[0][1], 40)
        self.assertTrue((self.tmp / "cache" / "fulltext" / "PMC1.xml").exists())

    def test_failure_falls_back_to_abstract_after_one_retry(self):
        for error in (http_error(500), TimeoutError(), OSError()):
            with mock.patch.object(material, "get", side_effect=error) as get, \
                    mock.patch("time.sleep"):
                self.assertEqual(self.prepare(), ("made-up abstract", "abstract"))
            self.assertEqual(get.call_count, 2)
        with mock.patch.object(material, "get", side_effect=http_error(404)) as get:
            self.assertEqual(self.prepare()[1], "abstract")
        self.assertEqual(get.call_count, 1)

    def test_bad_pmcid_is_not_requested(self):
        self.assertEqual(self.prepare("../x")[1], "abstract")
        self.assertEqual(self.prepare("")[1], "abstract")


class AbstractTest(OfflineTestCase):
    def test_batch_fill_from_pubmed_and_europepmc(self):
        papers = {"10.1/a": {"pmid": "43228454", "doi": "10.1/a"},
                  "10.1/b": {"pmid": "30610800", "doi": "10.1/b"},
                  "10.1/c": {"pmid": "", "doi": "10.1/c"},
                  "10.1/d": {"pmid": "9", "doi": "10.1/d"}}
        store.save_abstracts({"10.1/d": "cached"})
        epmc = {"resultList": {"result": [{"doi": "10.1/C", "abstractText": "<h4>Aim</h4>made <i>up</i>"}]}}
        with mock.patch.object(fetch_pubmed, "call", return_value=(FIXTURES / "efetch.xml").read_bytes()) as call, \
                mock.patch.object(material, "get", return_value=json.dumps(epmc).encode()) as get:
            cache = material.fill_abstracts(list(papers), papers)
        self.assertEqual((call.call_count, get.call_count), (1, 1))
        self.assertEqual(call.call_args[0][1]["id"], "43228454,30610800")
        self.assertIn("resultType=core", get.call_args[0][0])
        self.assertEqual(cache["10.1/c"], "Aim made up")
        self.assertTrue(cache["10.1/a"] and cache["10.1/b"])
        self.assertEqual(store.load_abstracts(), cache)

    def test_failed_source_is_reported_not_raised(self):
        lines = []
        with mock.patch.object(fetch_pubmed, "call", side_effect=OSError):
            cache = material.fill_abstracts(["k"], {"k": {"pmid": "1", "doi": ""}}, log=lines.append)
        self.assertEqual(cache, {})
        self.assertEqual(len(lines), 1)


if __name__ == "__main__":
    unittest.main()
