"""Run: python -m unittest test_date_filter   (no network, no API keys)"""
import unittest
from datetime import date

import date_filter as df

START, END = date(2026, 12, 8), date(2026, 12, 14)


def item(url, published=None):
    return {"url": url, "title": "", "content": "", "published": published}


class ParseDate(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(df.parse_date("Thu, 08 May 2025 08:26:39 GMT"), date(2025, 5, 8))  # Tavily
        self.assertEqual(df.parse_date("2026-12-11T16:10:13+09:00"), date(2026, 12, 11))
        self.assertEqual(df.parse_date("October 16, 2024"), date(2024, 10, 16))

    def test_unknown_is_none(self):
        for raw in (None, "", "n/d", "Dec 2026", "2026", "12/10/2026"):
            self.assertIsNone(df.parse_date(raw), raw)


class PageDate(unittest.TestCase):
    def test_update_does_not_hide_old_story(self):
        html = ('<meta property="article:modified_time" content="2026-12-12">'
                '<script type="application/ld+json">{"@type":"NewsArticle",'
                '"datePublished":"2025-05-08T08:26:39Z","dateModified":"2026-12-12"}</script>')
        self.assertEqual(df.page_date(html), date(2025, 5, 8))


class VerifyItems(unittest.TestCase):
    def check(self, it, page=None):
        return df.verify_items([it], START, END, fetch=lambda url: page)

    def test_week_edges_are_included(self):
        for day, n in ((7, 0), (8, 1), (14, 1), (15, 0)):
            self.assertEqual(len(self.check(item("https://a.com/x"), page=date(2026, 12, day))[0]), n)

    def test_unconfirmed_is_dropped(self):
        for published in (None, "2026-12-10"):      # the search engine alone is not enough
            self.assertEqual(self.check(item("https://a.com/x", published))[0], [])

    def test_date_in_address(self):
        self.assertEqual(len(self.check(item("https://a.com/2026/12/11/x"))[0]), 1)
        self.assertEqual(len(self.check(item("https://a.com/2026-07-03-story-h5"), date(2026, 12, 11))[0]), 0)

    def test_page_overrules_search_engine(self):
        kept, dropped = self.check(item("https://a.com/x", "2026-12-10"), page=date(2025, 4, 26))
        self.assertEqual((len(kept), len(dropped)), (0, 1))

    def test_same_article_once(self):
        kept, _ = df.verify_items([item("https://www.a.com/x/", "2026-12-10"),
                                   item("http://a.com/x?utm_source=n", "2026-12-10")],
                                  START, END, fetch=lambda url: date(2026, 12, 10))
        self.assertEqual(len(kept), 1)


BODY = """
<div class="highlights"><div class="hl-grid">
<div class="hl-item"><div class="hl-num">1</div><div class="hl-text">Foxconn display module unit approved in Tamil Nadu</div></div>
<div class="hl-item"><div class="hl-num">2</div><div class="hl-text">Jabil opens second Vietnam plant in Dong Nai</div></div>
</div></div>
<div class="policy-wrap"><h2>Policy focus</h2><div class="p-card"><h4>Thailand BOI widens local content incentive</h4>
<p>Detail.</p><div class="src">Dec 2026 · <a href="https://boi.example/n1">BOI</a></div></div></div>
<div class="section-rule"><h2>Vietnam</h2></div>
<div class="card"><h3>Jabil opens second Vietnam manufacturing facility in Dong Nai</h3>
<div class="src">Dec 2026 · <a href="https://viet.example/jabil">Vietstock</a></div></div>
<div class="section-rule"><h2>India</h2></div>
<div class="card"><h3>Tamil Nadu approves Foxconn display module unit</h3>
<div class="src">Dec 2026 · <a href="https://old.example/foxconn">Ackodrive</a></div></div>
<div class="src-index"><h2>Source index</h2><table class="itable">
<tr><th>No.</th><th>Market</th><th>Story topic</th><th>Source media</th><th>Date</th></tr>
<tr><td>1</td><td>India</td><td>Tamil Nadu approves Foxconn display module unit</td><td>Ackodrive</td><td>Dec 2026</td></tr>
<tr><td>2</td><td>Vietnam</td><td>Jabil opens second Vietnam manufacturing facility</td><td>Vietstock</td><td>Dec 2026</td></tr>
</table></div>"""


class Enforce(unittest.TestCase):
    def setUp(self):
        self.html, self.n = df.enforce(BODY, [
            {"url": "https://viet.example/jabil", "date": date(2026, 12, 12)},
            {"url": "https://boi.example/n1", "date": date(2026, 12, 9)}])

    def test_unverified_story_leaves_no_trace(self):
        self.assertEqual(self.n, 2)
        self.assertNotIn("Foxconn", self.html)      # card, top story and index row
        self.assertNotIn("India", self.html)        # section heading

    def test_verified_stories_keep_their_place(self):
        for text in ("Thailand BOI widens", "Policy focus", "Jabil opens second Vietnam plant"):
            self.assertIn(text, self.html)

    def test_one_story_per_article(self):
        card = '<div class="card"><h3>{}</h3><div class="src"><a href="https://a.com/1">A</a></div></div>'
        it = [{"url": "https://a.com/1", "title": "Toshiba signs MoU with Telangana", "date": END}]
        html, n = df.enforce(card.format("LG to make telematics units") +
                             card.format("Toshiba signs Telangana MoU") +
                             card.format("Toshiba plans a plant"), it)
        self.assertEqual(n, 1)
        self.assertIn("Toshiba signs Telangana MoU", html)
        self.assertEqual(df.enforce(card.format("LG to make telematics units"), it)[1], 0)

    def test_guessed_dates_are_overwritten(self):
        self.assertIn("12 Dec 2026 · <a", self.html)
        self.assertIn("<td>12 Dec 2026</td>", self.html)
        self.assertNotIn(">Dec 2026", self.html)


if __name__ == "__main__":
    unittest.main()
