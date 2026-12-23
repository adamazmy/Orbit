"""Paul Weiss adapter tests: saved sitemap and profile pages, no network.

The fixtures keep the structure of the 23 Dec pages with fictional people.
Contact details (phone, email) are left out of the fixture entirely.
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.paul_weiss import (
    PaulWeissAdapter,
    parse_profile,
    parse_sitemap,
    profiles_to_fetch,
)
from orbit.models import load_config

FIXTURES = Path(__file__).parent / "fixtures" / "paul_weiss"
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"
PREFIX = "https://www.paulweiss.com/professionals/partners-and-counsel/"
HARPER = PREFIX + "harper-q-placeholder"
SAM = PREFIX + "sam-example"


@pytest.fixture
def firm(tmp_path):
    """Paul Weiss's real config entry, with the memory file moved to a temp folder."""
    firm = next(f for f in load_config(CONFIG).firms if f.id == "paul-weiss")
    firm.source["profile_cache"] = str(tmp_path / "paul-weiss-profiles.json")
    return firm


@pytest.fixture
def sitemap():
    return (FIXTURES / "sitemap.xml").read_text(encoding="utf-8")


@pytest.fixture
def profile():
    return (FIXTURES / "profile_partner.html").read_text(encoding="utf-8")


def counsel_profile(profile):
    """Same page, but the person is Counsel."""
    return profile.replace(
        '<p class="detail-label">Partner</p>', '<p class="detail-label">Counsel</p>'
    )


# --- Parsing ---------------------------------------------------------------


def test_sitemap_keeps_only_partner_and_counsel_profiles(sitemap):
    assert parse_sitemap(sitemap, PREFIX) == {
        HARPER: "2026-12-21T10:00:00+00:00",
        SAM: "2026-11-30T10:00:00+00:00",
    }


def test_profile_fields(firm, profile):
    entry = parse_profile(profile, firm.source)
    assert entry == {
        "name": "Harper Q. Placeholder",
        "title": "Partner",
        "practices": ["Private Equity M&A"],
        "offices": ["New York"],
    }


def test_menu_links_do_not_count_as_offices_or_practices(firm, profile):
    # The site menu links to London and to M&A; this person is in neither.
    entry = parse_profile(profile, firm.source)
    assert "London" not in entry["offices"]
    assert "Mergers & Acquisitions" not in entry["practices"]


def test_bio_is_never_read(firm, profile):
    entry = parse_profile(profile, firm.source)
    assert "Fictional bio" not in json.dumps(entry)


def test_profile_without_title_raises(firm):
    with pytest.raises(AdapterError):
        parse_profile("<html><h1>No Title</h1></html>", firm.source)


def test_only_new_or_changed_profiles_are_fetched():
    lastmods = {HARPER: "2026-12-21", SAM: "2026-11-30"}
    cache = {HARPER: {"lastmod": "2026-12-21"}, SAM: {"lastmod": "2026-11-01"}}
    assert profiles_to_fetch(lastmods, cache) == [SAM]
    assert profiles_to_fetch(lastmods, {}) == [HARPER, SAM]


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, text):
        self.text = text


class FakeFetcher:
    """Returns canned pages by URL and records each request."""

    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def get(self, firm_id, url, params=None):
        self.urls.append(url)
        return FakeResponse(self.pages[url])


def pages(firm, sitemap, profile):
    return {
        firm.source["sitemap_url"]: sitemap,
        HARPER: profile,
        SAM: counsel_profile(profile).replace("Harper Q.", "Sam"),
    }


def test_first_run_reads_every_profile_and_returns_in_scope_partners(
    firm, sitemap, profile
):
    fetcher = FakeFetcher(pages(firm, sitemap, profile))
    records = PaulWeissAdapter(firm, fetcher).fetch_partners()

    assert fetcher.urls == [firm.source["sitemap_url"], HARPER, SAM]
    assert [r.person_key for r in records] == ["harper-q-placeholder"]  # Sam is Counsel
    harper = records[0]
    assert harper.profile_url == HARPER
    assert harper.practices == ["Private Equity M&A"]


def test_second_run_fetches_only_the_sitemap(firm, sitemap, profile):
    PaulWeissAdapter(firm, FakeFetcher(pages(firm, sitemap, profile))).fetch_partners()
    fetcher = FakeFetcher(pages(firm, sitemap, profile))
    records = PaulWeissAdapter(firm, fetcher).fetch_partners()
    assert fetcher.urls == [firm.source["sitemap_url"]]
    assert len(records) == 1


def test_changed_date_refetches_that_profile(firm, sitemap, profile):
    PaulWeissAdapter(firm, FakeFetcher(pages(firm, sitemap, profile))).fetch_partners()
    changed = sitemap.replace("2026-12-21T10:00:00", "2026-12-23T10:00:00")
    fetcher = FakeFetcher(
        {**pages(firm, sitemap, profile), firm.source["sitemap_url"]: changed}
    )
    PaulWeissAdapter(firm, fetcher).fetch_partners()
    assert fetcher.urls == [firm.source["sitemap_url"], HARPER]


def test_profile_gone_from_sitemap_is_dropped(firm, sitemap, profile):
    PaulWeissAdapter(firm, FakeFetcher(pages(firm, sitemap, profile))).fetch_partners()
    without_harper = sitemap.replace("harper-q-placeholder", "gone")
    gone = PREFIX + "gone"
    fetcher = FakeFetcher(
        {
            **pages(firm, sitemap, profile),
            firm.source["sitemap_url"]: without_harper,
            gone: counsel_profile(profile),
        }
    )
    with pytest.raises(AdapterError):  # no in-scope partners left
        PaulWeissAdapter(firm, fetcher).fetch_partners()
    cache = json.loads(Path(firm.source["profile_cache"]).read_text(encoding="utf-8"))
    assert HARPER not in cache


def test_too_many_profiles_to_fetch_fails_the_firm(firm, sitemap, profile):
    firm.source["max_profile_fetches"] = 1
    fetcher = FakeFetcher(pages(firm, sitemap, profile))
    with pytest.raises(AdapterError):
        PaulWeissAdapter(firm, fetcher).fetch_partners()
    assert fetcher.urls == [firm.source["sitemap_url"]]  # no profile fetched


def test_progress_is_saved_when_a_profile_fails(firm, sitemap, profile):
    broken = {**pages(firm, sitemap, profile), SAM: "<html>broken</html>"}
    with pytest.raises(AdapterError):
        PaulWeissAdapter(firm, FakeFetcher(broken)).fetch_partners()
    cache = json.loads(Path(firm.source["profile_cache"]).read_text(encoding="utf-8"))
    assert list(cache) == [HARPER]  # Harper was read before Sam failed
