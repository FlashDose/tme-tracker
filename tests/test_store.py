import json
import unittest
from unittest import mock

from base import OfflineTestCase, store

SCORED = {"status": "scored", "basis": "abstract", "scores": {"a": 2}, "labels": ["x"], "selected": True,
          "summary_en": "s", "summary_zh": "总结", "rules_version": "1", "model": "m"}


def rec(**kw):
    base = {"pmid": "1", "doi": "10.1/a", "pmcid": "", "title": "T", "journal": "J",
            "authors": ["A"], "types": ["Journal Article"], "entered": "2026-12-01", "tracks": ["omics"]}
    return {**base, **kw}


class KeyTest(OfflineTestCase):
    def test_key_for(self):
        self.assertEqual(store.key_for({"doi": "  https://doi.org/10.1/ABC "}), "10.1/abc")
        self.assertEqual(store.key_for({"doi": "http://dx.doi.org/10.1/x"}), "10.1/x")
        self.assertEqual(store.key_for({"doi": "", "pmid": "7"}), "pmid:7")
        self.assertRaises(ValueError, store.key_for, {"doi": ""})


class MergeTest(OfflineTestCase):
    def test_new_record_gets_defaults_and_input_is_untouched(self):
        papers, record = {}, rec(doi="https://doi.org/10.1/A")
        self.assertEqual(store.merge(papers, record, today="2026-12-01"), ("10.1/a", True))
        p = papers["10.1/a"]
        self.assertEqual((p["doi"], p["source"], p["status"], p["first_seen"]),
                         ("10.1/a", "pubmed", "pending", "2026-12-01"))
        self.assertEqual(record, rec(doi="https://doi.org/10.1/A"))

    def test_repeat_is_not_new(self):
        papers = {}
        store.merge(papers, rec(), today="2026-12-01")
        self.assertEqual(store.merge(papers, rec(), today="2026-12-05"), ("10.1/a", False))
        self.assertEqual(len(papers), 1)

    def test_score_fields_are_never_written_by_fetch(self):
        papers = {}
        store.merge(papers, rec(), today="2026-12-01")
        papers["10.1/a"].update(SCORED)
        attack = {f: "overwritten" for f in store.SCORE_FIELDS}
        store.merge(papers, rec(**attack))
        for field, value in SCORED.items():
            self.assertEqual(papers["10.1/a"][field], value, field)
        fresh = {}
        store.merge(fresh, rec(**attack))
        self.assertEqual(fresh["10.1/a"]["status"], "pending")
        self.assertFalse((store.SCORE_FIELDS - {"status"}) & set(fresh["10.1/a"]))

    def test_first_seen_never_changes(self):
        papers = {}
        store.merge(papers, rec(), today="2026-12-01")
        store.merge(papers, rec(first_seen="2020-01-01"), today="2026-12-09")
        self.assertEqual(papers["10.1/a"]["first_seen"], "2026-12-01")

    def test_empty_values_do_not_erase(self):
        papers = {}
        store.merge(papers, rec(pmcid="PMC1"))
        store.merge(papers, rec(pmcid="", title="", journal=None, authors=[]))
        p = papers["10.1/a"]
        self.assertEqual((p["pmcid"], p["title"], p["journal"], p["authors"]), ("PMC1", "T", "J", ["A"]))

    def test_tracks_union_sorted(self):
        papers = {}
        store.merge(papers, rec(tracks=["omics"]))
        store.merge(papers, rec(tracks=["immunotherapy", "omics"]))
        self.assertEqual(papers["10.1/a"]["tracks"], ["immunotherapy", "omics"])

    def test_doi_added_later_keeps_first_seen_scores_and_abstract(self):
        papers, abstracts = {}, {}
        store.merge(papers, rec(doi=""), today="2026-12-01")
        papers["pmid:1"].update(SCORED)
        abstracts["pmid:1"] = "placeholder"
        key = store.merge(papers, rec(), today="2026-12-09", abstracts=abstracts)
        self.assertEqual(key, ("10.1/a", False))
        self.assertEqual(list(papers), ["10.1/a"])
        self.assertEqual(abstracts, {"10.1/a": "placeholder"})
        p = papers["10.1/a"]
        self.assertEqual((p["first_seen"], p["doi"]), ("2026-12-01", "10.1/a"))
        for field, value in SCORED.items():
            self.assertEqual(p[field], value, field)

    def test_doi_and_pmid_entries_are_combined(self):
        for scored_key in ("10.1/a", "pmid:1"):
            papers = {
                "10.1/a": rec(pmid="", source="crossref", status="pending", first_seen="2026-12-05", tracks=["omics"]),
                "pmid:1": rec(doi="", pmcid="PMC1", status="pending", first_seen="2026-12-02", tracks=["immunotherapy"])}
            papers[scored_key].update(SCORED)
            abstracts = {"10.1/a": "", "pmid:1": "placeholder"}
            key, is_new = store.merge(papers, rec(), today="2026-12-09", abstracts=abstracts)
            self.assertEqual((key, is_new, list(papers)), ("10.1/a", False, ["10.1/a"]))
            p = papers[key]
            self.assertEqual((p["first_seen"], p["pmcid"], p["source"]), ("2026-12-02", "PMC1", "pubmed"))
            self.assertEqual(p["tracks"], ["immunotherapy", "omics"])
            self.assertEqual(p["scores"], SCORED["scores"])
            self.assertEqual(p["status"], "scored")
            self.assertEqual(abstracts, {"10.1/a": "placeholder"})

    def test_corrected_doi_does_not_duplicate(self):
        papers, abstracts = {}, {"10.1/a": "placeholder"}
        store.merge(papers, rec(), today="2026-12-01")
        papers["10.1/a"].update(SCORED)
        key = store.merge(papers, rec(doi="10.1/b"), today="2026-12-09", abstracts=abstracts)
        self.assertEqual(key, ("10.1/b", False))
        self.assertEqual(list(papers), ["10.1/b"])
        self.assertEqual(abstracts, {"10.1/b": "placeholder"})
        self.assertEqual((papers["10.1/b"]["first_seen"], papers["10.1/b"]["selected"]), ("2026-12-01", True))

    def test_record_without_doi_joins_the_entry_with_same_pmid(self):
        papers = {}
        store.merge(papers, rec())
        self.assertEqual(store.merge(papers, rec(doi="")), ("10.1/a", False))
        self.assertEqual(papers["10.1/a"]["doi"], "10.1/a")

    def test_low_priority_source_only_fills_gaps(self):
        for source in ("crossref", "preprint"):
            papers = {}
            store.merge(papers, rec(journal=""))
            store.merge(papers, rec(source=source, title="Other", journal="Filled", doi="10.1/A"))
            p = papers["10.1/a"]
            self.assertEqual((p["title"], p["journal"], p["source"]), ("T", "Filled", "pubmed"))

    def test_low_priority_source_cannot_change_the_doi(self):
        papers = {}
        store.merge(papers, rec())
        self.assertEqual(store.merge(papers, rec(doi="10.1/b", source="crossref")), ("10.1/a", False))

    def test_pubmed_overrides_low_priority(self):
        papers = {}
        store.merge(papers, rec(source="crossref", title="Early"), today="2026-12-01")
        store.merge(papers, rec(title="Final"))
        p = papers["10.1/a"]
        self.assertEqual((p["title"], p["source"], p["first_seen"]), ("Final", "pubmed", "2026-12-01"))


class RegressionTest(OfflineTestCase):
    def test_low_priority_record_stays_low_priority_and_takes_corrections(self):
        for source in ("crossref", "preprint"):
            papers = {}
            for title in ("Draft", "Corrected", "Corrected again"):
                store.merge(papers, rec(pmid="", source=source, title=title))
                self.assertEqual((papers["10.1/a"]["source"], papers["10.1/a"]["title"]), (source, title))

    def test_missing_fields_get_defaults(self):
        papers = {}
        store.merge(papers, {"doi": "10.1/a", "source": "crossref", "title": None, "authors": None})
        p = papers["10.1/a"]
        for field in ("pmid", "pmcid", "title", "journal", "entered"):
            self.assertEqual(p[field], "", field)
        for field in ("authors", "types", "tracks"):
            self.assertEqual(p[field], [], field)
        self.assertIs(p["has_abstract"], False)
        store.merge(papers, {"pmid": "3", "title": "No DOI"})
        self.assertEqual(papers["pmid:3"]["doi"], "")

    def test_flags_stay_true(self):
        papers = {}
        store.merge(papers, rec(source="crossref", has_abstract=True, retracted=True))
        store.merge(papers, rec(has_abstract=False))
        self.assertTrue(papers["10.1/a"]["has_abstract"] and papers["10.1/a"]["retracted"])

    def test_normalize_doi_prefixes(self):
        for raw in ("https://www.doi.org/10.1/X", "doi.org/10.1/x", "www.doi.org/10.1/x",
                    "https://doi.org/10.1/x", "DOI: 10.1/x"):
            self.assertEqual(store.normalize_doi(raw), "10.1/x", raw)

    def test_new_score_fields_are_protected(self):
        self.assertLessEqual({"kind", "title_zh", "reasons_zh"}, store.SCORE_FIELDS)


TITLE = "Spatial atlas of macrophage states in human liver cancer"


class LinkTest(OfflineTestCase):
    def library(self, **preprint):
        papers = {}
        store.merge(papers, rec(pmid="", doi="10.1/pre", source="preprint", journal="bioRxiv",
                                types=["Preprint"], title=TITLE.upper() + ".", authors=["Müller"], **preprint))
        store.merge(papers, rec(pmid="9", doi="10.1/pub", title=TITLE, authors=["Muller", "B"]))
        return papers

    def check(self, papers):
        store.link_preprints(papers)
        self.assertEqual(papers["10.1/pre"]["preprint_of"], "10.1/pub")
        self.assertEqual(papers["10.1/pub"]["published_as"], "10.1/pre")
        self.assertTrue(store.is_duplicate(papers["10.1/pre"], papers))
        self.assertFalse(store.is_duplicate(papers["10.1/pub"], papers))

    def test_title_and_first_author(self):
        self.check(self.library())

    def test_reference_from_europe_pmc_or_crossref(self):
        papers = self.library(published_ref="pmid:9")
        papers["10.1/pub"]["title"] = "A completely different published title for this work"
        self.check(papers)
        del papers["10.1/pre"]["published_ref"]
        papers["10.1/pub"]["preprint_ref"] = "10.1/pre"
        self.check(papers)

    def test_different_first_author_or_short_title_is_not_linked(self):
        for change in ({"authors": ["Other"]}, {"title": "Reply"}):
            papers = self.library()
            papers["10.1/pub"].update(change)
            if "title" in change:
                papers["10.1/pre"]["title"] = "Reply"
            store.link_preprints(papers)
            self.assertNotIn("preprint_of", papers["10.1/pre"])

    def test_stale_link_is_removed(self):
        papers = self.library()
        store.link_preprints(papers)
        del papers["10.1/pub"]
        self.assertFalse(store.is_duplicate(papers["10.1/pre"], papers))
        store.link_preprints(papers)
        self.assertNotIn("preprint_of", papers["10.1/pre"])

    def test_is_featured(self):
        papers = self.library()
        store.link_preprints(papers)
        for p in papers.values():
            p["selected"] = True
        self.assertFalse(store.is_featured(papers["10.1/pub"], papers))  # scoring stopped half-way
        for p in papers.values():
            p["status"] = "scored"
        self.assertFalse(store.is_featured(papers["10.1/pre"], papers))
        self.assertTrue(store.is_featured(papers["10.1/pub"], papers))
        papers["10.1/pub"]["retracted"] = True
        self.assertFalse(store.is_featured(papers["10.1/pub"], papers))
        self.assertFalse(store.is_featured({}, papers))


class StatusTest(OfflineTestCase):
    def test_retracted_titles(self):
        titles = ["RETRACTED: X", "WITHDRAWN: X", "Retracted: X", "[Retracted] X", "Retracted article: X",
                  "WITHDRAWN X", "Withdrawn patients and outcomes", "A retracted claim", "Retraction of the tail"]
        papers = {t: {"title": t} for t in titles}
        store.mark_retracted_titles(papers)
        self.assertEqual([t for t, p in papers.items() if p.get("retracted")], titles[:6])

    def test_unscored_after_14_days_and_back(self):
        base = {"status": "pending", "has_abstract": False, "first_seen": "2026-12-01"}
        papers = {"old": dict(base), "young": dict(base, first_seen="2026-12-02"),
                  "full": dict(base, has_abstract=True), "scored": dict(base, status="scored"),
                  "other": dict(base, status="unscored", has_abstract=True), "legacy": {
                      "status": "pending", "first_seen": "2026-12-01"}}
        self.assertEqual(store.expire_unscored(papers, "2026-12-15"), (1, 0))
        self.assertEqual({k: p["status"] for k, p in papers.items()},
                         {"old": "unscored", "young": "pending", "full": "pending", "scored": "scored",
                          "other": "unscored", "legacy": "pending"})
        papers["old"]["has_abstract"] = True
        self.assertEqual(store.expire_unscored(papers, "2026-12-16"), (1, 1))  # "young" expires today
        self.assertEqual((papers["old"]["status"], papers["other"]["status"]), ("pending", "unscored"))


class FileTest(OfflineTestCase):
    def test_roundtrip_format(self):
        self.assertEqual((store.load_papers(), store.load_abstracts()), ({}, {}))
        store.save_abstracts({"b": "中", "a": "x"})
        self.assertEqual(store.ABSTRACTS.read_text("utf-8"), '{\n "a": "x",\n "b": "中"\n}\n')
        self.assertEqual(store.load_abstracts(), {"a": "x", "b": "中"})

    def test_old_records_get_source_and_status(self):
        store.save_json(store.PAPERS, {"10.1/a": {"doi": "10.1/a"}, "10.1/b": {"status": "scored"}})
        papers = store.load_papers()
        self.assertEqual((papers["10.1/a"]["source"], papers["10.1/a"]["status"]), ("pubmed", "pending"))
        self.assertEqual(papers["10.1/b"]["status"], "scored")

    def test_failed_write_keeps_old_file(self):
        store.save_papers({"a": {}})
        before = store.PAPERS.read_bytes()
        with mock.patch("pathlib.Path.replace", side_effect=OSError("disk full")):
            self.assertRaises(OSError, store.save_papers, {"b": {}})
        self.assertRaises(TypeError, store.save_papers, {"b": object()})
        self.assertEqual(store.PAPERS.read_bytes(), before)
        self.assertEqual([p.name for p in store.PAPERS.parent.iterdir()], ["papers.json"])
        self.assertEqual(json.loads(before), {"a": {}})


if __name__ == "__main__":
    unittest.main()
