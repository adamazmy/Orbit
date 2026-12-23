"""Simpson Thacher adapter tests: run against a saved listing response (no network).

The fixture keeps the card markup of the 23 Dec response with fictional
people. Photo paths are fictional and must never reach a record.
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.simpson_thacher import (
    SimpsonThacherAdapter,
    parse_listing_response,
)
from orbit.models import load_config

FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "simpson_thacher"
    / "staff_listing_partners.json"
)
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"


@pytest.fixture
def firm():
    """Simpson Thacher's real entry from config/firms.yaml, so tests also catch config mistakes."""
    return next(f for f in load_config(CONFIG).firms if f.id == "simpson-thacher")


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# --- Parsing ---------------------------------------------------------------


def test_parses_total_and_cards(firm, payload):
    total, records = parse_listing_response(payload, firm.source, firm.id)
    assert total == 2
    assert [r.person_key for r in records] == ["rowan-placeholder", "tamsin-q-example"]


def test_maps_fields(firm, payload):
    _, (rowan, tamsin) = parse_listing_response(payload, firm.source, firm.id)
    assert rowan.name == "Rowan Placeholder"  # double space collapsed
    assert rowan.title == "Partner"
    assert rowan.offices == ["New York"]
    assert (
        rowan.profile_url
        == "https://www.stblaw.com/our-team/partners/rowan-placeholder/"
    )
    # Only the configured practices; "Corporate" and "Private Credit" are left out.
    assert rowan.practices == ["Mergers and Acquisitions", "Private Equity"]
    assert tamsin.title == "Chair of the Executive Committee, Partner"
    assert tamsin.offices == ["New York", "London"]
    assert tamsin.practices == ["Corporate – M&A"]


def test_never_reads_photo(firm, payload):
    _, records = parse_listing_response(payload, firm.source, firm.id)
    assert "wp-content/uploads" not in json.dumps([r.model_dump() for r in records])


def test_unexpected_shape_raises(firm):
    with pytest.raises(AdapterError):
        parse_listing_response({"code": "rest_no_route"}, firm.source, firm.id)


def test_card_without_profile_url_raises(firm):
    bad = {
        "total_posts": 1,
        "html": '<a class="wp-card"><h3 class="wp-avatar-name">No Url</h3></a>',
    }
    with pytest.raises(AdapterError):
        parse_listing_response(bad, firm.source, firm.id)


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFetcher:
    """Returns canned pages by page number and records each request's params."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, firm_id, url, params=None):
        self.calls.append((url, params))
        return FakeResponse(self.pages[params["paged"]])


def split(payload, total):
    """The fixture's two cards as two pages of one card each."""
    first, second = payload["html"].split("</a> ", 1)
    return {
        1: {"total_posts": total, "html": first + "</a>"},
        2: {"total_posts": total, "html": second},
    }


def test_query_string_matches_the_site(firm, payload):
    fetcher = FakeFetcher({1: payload})
    SimpsonThacherAdapter(firm, fetcher).fetch_partners()
    url, params = fetcher.calls[0]
    assert url == "https://www.stblaw.com/wp-json/stb/v1/staff-listing"
    assert params == {
        "view": "wp-grid-view",
        "paged": 1,
        "filterTaxonomies": "client-solution,office,position,school",
        "position": "8103,7972,8135",
        "practice": "103036,103037,132020",
    }


def test_pages_until_total(firm, payload):
    fetcher = FakeFetcher(split(payload, total=2))
    assert len(SimpsonThacherAdapter(firm, fetcher).fetch_partners()) == 2
    assert [p["paged"] for _, p in fetcher.calls] == [1, 2]


def test_fails_when_fewer_than_total(firm, payload):
    pages = split(payload, total=3)
    pages[3] = {"total_posts": 3, "html": ""}  # the site runs out early
    with pytest.raises(AdapterError):
        SimpsonThacherAdapter(firm, FakeFetcher(pages)).fetch_partners()


def test_never_returns_empty_list(firm):
    fetcher = FakeFetcher({1: {"total_posts": 0, "html": "<p>No matches found</p>"}})
    with pytest.raises(AdapterError):
        SimpsonThacherAdapter(firm, fetcher).fetch_partners()
