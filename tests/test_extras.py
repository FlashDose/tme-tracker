"""Pictures, headline, labels and the choice of weekly picks. All papers are invented; no network."""
import json
import unittest
from datetime import date
from unittest import mock

from base import store
from test_build_site import EVIL, SiteCase, paper, page_name, scored

import headline
import images
import material
import weekly

TODAY = date(2026, 12, 28)
WEBP = b"RIFF\x00\x00\x00\x00WEBPxx"
NS = 'xmlns:xlink="http://www.w3.org/1999/xlink"'
GRAPHIC = '<graphic xlink:href="ga.webp"/>'


def article(meta="", body="", permissions=""):
    return (f'<article {NS}><front><article-meta><permissions>{permissions}</permissions>{meta}</article-meta></front>'
            f'<body>{body}</body></article>')


MARKED = article(f'<abstract><p>Text</p></abstract><abstract abstract-type="graphical"><fig>{GRAPHIC}</fig></abstract>',
                 '<fig><label>Figure 1</label><graphic xlink:href="f1.webp"/></fig>',
                 '<license><license-p>http://creativecommons.org/licenses/by-nc-nd/3.0/</license-p></license>')


class Pmc:
    """A pretended bucket. files: {name in the newest version: bytes}."""
    def __init__(self, xml=MARKED, code="CC BY-NC-ND", picture=WEBP, pmcid="PMC1"):
        self.files = {f"{pmcid}.1/{pmcid}.1.xml": b"old", f"{pmcid}.2/{pmcid}.2.json": json.dumps({"license_code": code}).encode(),
                      f"{pmcid}.2/{pmcid}.2.xml": xml.encode(), f"{pmcid}.2/ga.webp": picture, f"{pmcid}.2/f1.webp": WEBP}
        self.asked = []

    def __call__(self, url, timeout):
        self.asked.append(url)
        if "?list-type" in url:
            keys = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in self.files)
            return f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{keys}</ListBucketResult>'.encode()
        return self.files[url[len(images.BUCKET):]]


class ImagesTest(SiteCase):
    def fetch(self, pmc, papers=None, today=TODAY):
        store.save_papers(papers or {"10.1/a": scored(pmcid="PMC1", first_seen="2026-12-20")})
        with mock.patch.object(material, "get", pmc):
            code = images.main(today=today, log=lambda *_: None)
        return code, store.load_json(images.index_path(), {})

    def test_the_marked_picture_is_kept_unchanged_with_its_licence(self):
        code, index = self.fetch(Pmc())
        self.assertEqual((code, index), (0, {"10.1/a": {"file": "PMC1.webp", "license": "CC BY-NC-ND", "source": "PMC1",
                                                      "license_url": "https://creativecommons.org/licenses/by-nc-nd/3.0/"}}))
        self.assertEqual((images.folder() / "PMC1.webp").read_bytes(), WEBP)
        again = Pmc()
        self.fetch(again)
        self.assertEqual(again.asked, [])

    def test_where_papers_mark_it(self):
        for xml in (article(f"<abstract><p>Text</p><fig>{GRAPHIC}</fig></abstract>"),
                    article(body=f"<sec><title>Graphical Abstract</title><p><fig>{GRAPHIC}</fig></p></sec>"),
                    article(body=f"<fig><label>Fig. 7</label><caption><p>Graphical abstract of it</p></caption>{GRAPHIC}</fig>"),
                    article(body=f"<fig><alt-text>Image, graphical abstract</alt-text>{GRAPHIC}</fig>")):
            self.assertEqual(images.graphical_abstract(images.ET.fromstring(xml)), "ga.webp")

    def test_no_picture(self):
        ordinary = article("<abstract><p>Text</p></abstract>", f"<fig><label>Figure 1</label><caption><p>As in the graphical abstract</p></caption>{GRAPHIC}</fig>")
        for pmc, reason in ((Pmc(ordinary), "no graphical abstract"), (Pmc(code="TDM"), "licence"), (Pmc(code=None), "licence"),
                            (Pmc(picture=b"<svg onload=alert(1)>"), "unusable file"),
                            (Pmc(picture=WEBP + b"x" * images.MAX_BYTES), "unusable file")):
            images.index_path().unlink(missing_ok=True)
            code, index = self.fetch(pmc)
            self.assertEqual((code, index, images.folder().exists()), (0, {"10.1/a": {"none": reason}}, False))

    def test_asked_again_when_not_there_yet_or_failed(self):
        empty = Pmc()
        empty.files = {}
        self.assertEqual(self.fetch(empty), (0, {}))

        def down(url, timeout):
            raise OSError("down")
        self.assertEqual(self.fetch(down), (1, {}))
        self.assertIn("file", self.fetch(Pmc())[1]["10.1/a"])

    def test_only_recent_picks_with_a_pmc_number(self):
        papers = {"a": scored(pmcid="PMC1", first_seen="2026-12-20"), "b": scored(pmcid="", first_seen="2026-12-20"),
                  "c": scored(3, False, pmcid="PMC3", first_seen="2026-12-20"), "d": scored(pmcid="PMC4", first_seen="2026-10-01"),
                  "e": scored(pmcid="PMC5/../x", first_seen="2026-12-20")}
        self.assertEqual(images.wanted(papers, {}, TODAY), ["a"])

    def test_pages_show_it_with_credit_only_for_picks(self):
        data = self.tmp / "in"
        store.save_json(data / "images.json", {"10.1/a": {"file": "PMC1.webp", "license": "CC BY", "license_url": "https://x.org/", "source": "PMC1"},
                                              "10.1/b": {"file": "PMC2.webp", "license": "CC BY", "license_url": "https://x.org/", "source": "PMC2"},
                                              "10.1/c": {"file": "gone.webp", "license": "CC BY", "license_url": "https://x.org/", "source": "PMC3"}})
        (data / "images").mkdir()
        for name in ("PMC1", "PMC2"):
            (data / "images" / f"{name}.webp").write_bytes(WEBP)
        home = self.build({"10.1/a": scored(journal=EVIL), "10.1/b": scored(doi="10.1/b", retracted=True), "10.1/c": scored(doi="10.1/c")})
        self.assertEqual(home.count("<img"), 1)
        self.assertIn('src="img/PMC1.webp"', home)
        self.assertIn('<a href="https://x.org/">CC BY</a>', home)
        self.assertNotIn("<script>alert", home)
        self.assertIn('src="../img/PMC1.webp"', self.page("p/" + page_name("10.1/a")))
        self.assertEqual([f.name for f in (self.out / "img").iterdir()], ["PMC1.webp"])


class HeadlineTest(SiteCase):
    def choose(self, papers, today=TODAY):
        store.save_papers(papers)
        self.assertEqual(headline.main(today=today, log=lambda *_: None), 0)
        return store.load_json(headline.path(), {})

    def test_best_recent_pick_once_a_day_and_never_twice(self):
        papers = {"a": scored(6, first_seen="2026-12-22"), "b": scored(7, first_seen="2026-12-28"),
                  "old": scored(8, first_seen="2026-12-21"), "no": scored(8, False, first_seen="2026-12-28"),
                  "gone": scored(8, first_seen="2026-12-28", retracted=True)}
        self.assertEqual(self.choose(papers), {"2026-12-28": "b"})
        papers["new"] = scored(8, first_seen="2026-12-28")
        self.assertEqual(self.choose(papers), {"2026-12-28": "b"})  # stays for the day
        self.assertEqual(self.choose(papers, date(2026, 12, 29))["2026-12-29"], "new")
        self.assertEqual(list(self.choose(papers, date(2026, 12, 30))), ["2026-12-28", "2026-12-29"])  # "a" is too old, none left

    def test_between_equal_scores_one_with_a_picture(self):
        papers = {"a": scored(6, first_seen="2026-12-28"), "b": scored(6, first_seen="2026-12-27")}
        self.assertEqual(headline.choose(papers, set(), {"b": {"file": "x"}, "a": {"none": "licence"}}, TODAY), "b")
        self.assertEqual(headline.choose(papers, set(), {}, TODAY), "a")

    def test_page(self):
        data = self.tmp / "in"
        store.save_json(data / "headlines.json", {"2026-12-27": "10.1/a", "2026-12-28": "10.1/b"})
        papers = {"10.1/a": scored(title=EVIL, title_zh=EVIL), "10.1/b": scored(title="Second", doi="10.1/b")}
        home = self.build(papers)
        self.assertIn("头条 · 12月28日", home)
        self.assertIn('src="resistance.svg"', home)
        self.assertNotIn('class="hero"', self.page("all.html"))
        papers["10.1/b"]["retracted"] = True  # the one before takes its place
        home = self.build(papers)
        self.assertIn("头条 · 12月27日", home)
        self.assertNotIn("<script>alert", home)
        (data / "headlines.json").unlink()
        self.assertNotIn('class="hero"', self.build(papers))


class LabelTest(SiteCase):
    def test_every_card_says_preprint_or_peer_reviewed(self):
        self.build({"10.1/a": scored(title="In a journal"), "10.1/p": scored(title="On a server", doi="10.1/p", source="preprint"),
                    "10.1/n": paper(title="News", doi="10.1/n", types=["News"], status="unscored", kind="other"),
                    "10.1/l": scored(title="Letter", doi="10.1/l", types=["Letter"]),
                    "10.1/w": paper(title="Waiting", doi="10.1/w"), "10.1/r": scored(title="Retracted", doi="10.1/r", retracted=True)})
        self.assertEqual({t: r["f"] for t, r in self.rows().items()}, {
            "In a journal": ["reviewed"], "On a server": ["preprint"], "News": [], "Letter": [], "Waiting": [], "Retracted": ["retracted"]})
        home = self.page("index.html")
        self.assertEqual((home.count('class="badge reviewed"'), home.count('class="badge preprint"')), (1, 1))


class WeeklyChoiceTest(unittest.TestCase):
    def pick(self, *groups):
        """groups: (how many, score, section, basis)"""
        papers = {}
        for n, score, section, basis in groups:
            for _ in range(n):
                papers[f"k{len(papers):02d}"] = scored(score, basis=basis, relevance={"sections": [section]}, first_seen="2026-12-22")
        ranked = weekly.picks_of(papers, *weekly.week_days("2026-W52"))
        chosen = weekly.choose(ranked)
        self.assertEqual([k for k, _ in chosen], [k for k, _ in ranked if k in dict(chosen)])  # best first
        count = lambda f: sum(f(p) for _, p in chosen)  # noqa: E731
        return (len(chosen), count(lambda p: "omics" in p["relevance"]["sections"]),
                count(lambda p: "resistance" in p["relevance"]["sections"]), count(lambda p: p["basis"] == "abstract"))

    def test_ten_with_room_for_sections_and_abstracts(self):
        self.assertEqual(self.pick((20, 8, "omics", "fulltext"), (5, 5, "resistance", "fulltext"), (5, 4, "omics", "abstract")), (10, 7, 3, 2))
        self.assertEqual(self.pick((20, 8, "omics", "fulltext"), (1, 5, "resistance", "abstract")), (10, 9, 1, 1))
        self.assertEqual(self.pick((20, 8, "omics", "abstract")), (10, 10, 0, 10))
        self.assertEqual(self.pick((2, 5, "omics", "fulltext"), (1, 4, "resistance", "fulltext")), (3, 2, 1, 0))
        self.assertEqual(self.pick(), (0, 0, 0, 0))


if __name__ == "__main__":
    unittest.main()
