"""Gibson Dunn adapter tests: run against a saved Grid Builder response (no network).

The fixture keeps the shape of the 23 Dec response with fictional people. The
contact links are replaced by "REDACTED"; the tests check that text, and the
fictional photo paths, never reach a record.
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.gibson_dunn import GibsonDunnAdapter, grid_settings, parse_response
from orbit.models import load_config

FIXTURE = (
    Path(__file__).parent / "fixtures" / "gibson_dunn" / "refresh_partner_practice.json"
)
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"
MA, PE = "mergers-and-acquisitions", "private-equity"


@pytest.fixture
def firm():
    """Gibson Dunn's real entry from config/firms.yaml, so tests also catch config mistakes."""
    return next(f for f in load_config(CONFIG).firms if f.id == "gibson-dunn")


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def cards_only(payload, keep, total=None):
    """A copy of the fixture with only some cards (by index) and an optional total."""
    html = payload["posts"].split("\n")
    posts = "\n".join(html[i] for i in keep)
    return {"posts": posts, "total": len(keep) if total is None else total}


# --- Parsing ---------------------------------------------------------------


def test_parses_total_and_cards(firm, payload):
    total, records = parse_response(payload, firm.source, firm.id)
    assert total == 2
    assert [r.person_key for r in records] == ["placeholder-river", "example-sloane-k"]


def test_maps_fields(firm, payload):
    _, (river, sloane) = parse_response(payload, firm.source, firm.id)
    assert river.name == "River Placeholder"  # double space collapsed
    assert river.title == "Partner"
    assert river.offices == ["Washington, D.C."]
    assert river.profile_url == "https://www.gibsondunn.com/lawyer/placeholder-river/"
    assert sloane.title == "Chair & Managing Partner"
    assert sloane.offices == ["New York", "Los Angeles"]


def test_never_reads_contact_details_or_photos(firm, payload):
    _, records = parse_response(payload, firm.source, firm.id)
    stored = json.dumps([r.model_dump() for r in records])
    assert "REDACTED" not in stored and "T:" not in stored
    assert "wp-content" not in stored


def test_unexpected_shape_raises(firm):
    with pytest.raises(AdapterError):
        parse_response({"error": "nope"}, firm.source, firm.id)


def test_card_without_profile_link_raises(firm):
    bad = {"total": 1, "posts": '<div class="people"><p class="name">No Link</p></div>'}
    with pytest.raises(AdapterError):
        parse_response(bad, firm.source, firm.id)


def test_grid_settings_match_the_page(firm):
    settings = json.loads(grid_settings(firm.source))
    assert settings["id"] == "archivePeople" and settings["is_template"] is True
    assert settings["facets"] == [18, 42, 34]


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFetcher:
    """Returns canned pages per (practice, load-more offset); records each request."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def post_form(self, firm_id, url, form, params=None):
        self.calls.append((url, form, params))
        key = (params["_people_practices"], params.get("_people_load_more", 0))
        return FakeResponse(self.pages[key])


def test_query_string_matches_the_site(firm, payload):
    fetcher = FakeFetcher({(MA, 0): payload, (PE, 0): payload})
    GibsonDunnAdapter(firm, fetcher).fetch_partners()
    url, form, params = fetcher.calls[0]
    assert url == "https://www.gibsondunn.com/?wpgb-ajax=refresh"
    assert params == {"_people_title": "000_partner", "_people_practices": MA}
    assert json.loads(form["wpgb"])["id"] == "archivePeople"


def test_merges_practices_by_profile(firm, payload):
    fetcher = FakeFetcher({(MA, 0): payload, (PE, 0): cards_only(payload, [1])})
    records = GibsonDunnAdapter(firm, fetcher).fetch_partners()
    assert {r.person_key: r.practices for r in records} == {
        "placeholder-river": ["Mergers and Acquisitions"],
        "example-sloane-k": ["Mergers and Acquisitions", "Private Equity"],
    }


def test_loads_more_until_total(firm, payload):
    firm.source["page_size"] = 1
    pages = {
        (MA, 0): cards_only(payload, [0], total=2),
        (MA, 1): cards_only(payload, [1], total=2),
        (PE, 0): cards_only(payload, [1]),
    }
    fetcher = FakeFetcher(pages)
    records = GibsonDunnAdapter(firm, fetcher).fetch_partners()
    assert len(records) == 2
    assert [p.get("_people_load_more") for _, _, p in fetcher.calls] == [None, 1, None]


def test_fails_when_fewer_than_total(firm, payload):
    fetcher = FakeFetcher(
        {(MA, 0): cards_only(payload, [0], total=3), (PE, 0): payload}
    )
    with pytest.raises(AdapterError):
        GibsonDunnAdapter(firm, fetcher).fetch_partners()


def test_never_returns_empty_list(firm):
    empty = {"posts": "", "total": 0}
    with pytest.raises(AdapterError):
        GibsonDunnAdapter(
            firm, FakeFetcher({(MA, 0): empty, (PE, 0): empty})
        ).fetch_partners()
