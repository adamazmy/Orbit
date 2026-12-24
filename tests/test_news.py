"""News sitemap tests: lateral-hire announcements, offline, fictional people."""

from datetime import date

import pytest

from orbit import store
from orbit.cli import collect_news
from orbit.models import FirmConfig, NewsSource
from orbit.news import (
    announcements_in_sitemap,
    collect_announcements,
    headline_from_url,
    is_hire,
    is_recent,
    mentions_mna,
    names_person,
    published_date,
)

SINCE = date(2026, 11, 23)

# Latham-style: lastmod on every URL, the headline in the URL with spaces.
LATHAM_XML = """<?xml version="1.0"?><urlset>
<url><loc>https://www.example-lw.test/en/news/2026/12/Prominent Private Equity M A Partner Joins Latham in New York</loc><lastmod>2026-12-01</lastmod></url>
<url><loc>https://www.example-lw.test/es/news/2026/12/Prominent Private Equity M A Partner Joins Latham in New York</loc><lastmod>2026-12-01</lastmod></url>
<url><loc>https://www.example-lw.test/en/news/2026/12/Latham Advises Fictional Partners on Acquisition</loc><lastmod>2026-12-02</lastmod></url>
<url><loc>https://www.example-lw.test/en/news/2026/10/Tax Litigator Joins Latham in Washington DC</loc><lastmod>2026-12-05</lastmod></url>
<url><loc>https://www.example-lw.test/en/news/2026/12/Leading Trial Lawyer Joins Latham in the Bay Area</loc><lastmod>2026-12-01</lastmod></url>
</urlset>"""

LATHAM = NewsSource(
    sitemaps=["https://www.example-lw.test/sitemap_newsroom.xml"],
    url_prefix="https://www.example-lw.test/en/news/",
    firm_words=["latham"],
)


def test_mna_tag_reads_slug_spellings_and_skips_antitrust():
    assert mentions_mna("Prominent Private Equity M A Partner Joins Latham")
    assert mentions_mna("Kirkland adds 40 lawyers in private equityma and debt finance")
    assert mentions_mna("Simpson thacher adds leading ma partners in dallas")
    assert not mentions_mna("Former FTC Mergers Official Joins King Spalding")
    assert not mentions_mna("Tax partner joins kirkland")


def test_headline_from_url_handles_each_sites_slug_style():
    assert (
        headline_from_url(
            "https://k.test/news/press-release/2026/11/tax-partner-jo-fictional-joins-kirkland"
        )
        == "Tax partner jo fictional joins kirkland"
    )
    assert (
        headline_from_url("https://l.test/en/news/2026/10/Partner%20Joins%20Latham")
        == "Partner Joins Latham"
    )
    # WordPress slug with a trailing date and slash.
    assert (
        headline_from_url(
            "https://s.test/simpson-thacher-adds-ma-partner-in-london-2026-08-26/"
        )
        == "Simpson thacher adds ma partner in london"
    )


def test_published_date_prefers_the_month_in_the_url():
    assert published_date("https://k.test/news/2026/11/x", "2026-12-20") == "2026-11"
    assert (
        published_date("https://s.test/x/", "2026-12-21T10:00:00-05:00") == "2026-12-21"
    )
    assert published_date("https://s.test/x/", "") == ""


def test_is_recent_compares_month_only_dates_by_month():
    assert is_recent("2026-11", SINCE)  # same month as the cut-off
    assert not is_recent("2026-10", SINCE)
    assert is_recent("2026-11-23", SINCE)
    assert not is_recent("2026-11-22", SINCE)
    assert not is_recent("", SINCE)


def test_is_hire_needs_a_hire_word_and_the_firms_own_name():
    assert is_hire("Five leading partners join latham", ["latham"])
    assert is_hire("King Spalding Adds Fictional Partner", ["king spalding"])
    # Client news: someone joins something, but not this firm.
    assert not is_hire("Fictional corp joins industry committee", ["simpson thacher"])
    # Deal news that happens to use a hire word.
    assert not is_hire("Kirkland advises client as it joins fund", ["kirkland"])


def test_names_person_needs_first_then_last_name_close_together():
    headline = "King Spalding adds Ian Example and Craig Fagan in London"
    assert names_person(headline, "Ian Example")
    assert names_person(headline, "Craig Liam Fagan")  # middle name left out
    assert names_person("Bill Example joins Omega", "William J. Example")  # nickname
    assert not names_person(headline, "Ian Fagan")  # first and last from two people
    assert not names_person("Example joins Omega", "Ian Example")  # surname only
    assert not names_person(headline, "Cher")  # one-word names never match


def test_announcements_in_sitemap_keeps_recent_hires_in_scope():
    found = announcements_in_sitemap(LATHAM_XML, "latham", LATHAM, SINCE)
    assert [a.headline for a in found] == [
        "Prominent Private Equity M A Partner Joins Latham in New York",
        "Leading Trial Lawyer Joins Latham in the Bay Area",
    ]  # Spanish copy, deal news and an October release left out
    assert found[0].published == "2026-12"


class StubFetcher:
    """Answers every GET with the same sitemap text; records the URLs asked for."""

    def __init__(self, text):
        self.text, self.urls = text, []

    def get(self, firm_id, url, params=None):
        self.urls.append(url)
        return self


def news_firm(firm_id="latham", source=LATHAM):
    return FirmConfig(
        id=firm_id, name="Fictional LLP", enabled=True, status="ACTIVE", news=source
    )


def test_collect_announcements_reads_each_sitemap_and_drops_duplicates():
    source = LATHAM.model_copy(
        update={"sitemaps": ["https://a.test/1.xml", "https://a.test/2.xml"]}
    )
    fetcher = StubFetcher(LATHAM_XML)
    found = collect_announcements(fetcher, news_firm(source=source), SINCE)
    assert fetcher.urls == ["https://a.test/1.xml", "https://a.test/2.xml"]
    assert len(found) == 2  # the same two releases in both files, kept once


@pytest.fixture
def conn(tmp_path):
    connection = store.connect(tmp_path / "news-test.db")
    yield connection
    connection.close()


def test_saving_again_keeps_the_first_run_that_saw_it(conn):
    found = announcements_in_sitemap(LATHAM_XML, "latham", LATHAM, SINCE)
    assert store.save_announcements(conn, 1, found) == 2
    assert store.save_announcements(conn, 2, found) == 0
    rows = store.get_announcements_since(conn, "2026-12-01")
    assert {row["first_seen_run"] for row in rows} == {1}
    assert store.get_announcements_since(conn, "2027-01-01") == []


def test_collect_news_skips_firms_without_news_and_survives_errors(conn):
    class Broken:
        def get(self, firm_id, url, params=None):
            raise RuntimeError("sitemap unavailable")

    plain = FirmConfig(id="plain", name="Plain LLP", enabled=True, status="ACTIVE")
    lines = collect_news(conn, Broken(), [plain, news_firm()], run_id=1)
    assert lines == ["  - latham news: not collected (sitemap unavailable)"]
