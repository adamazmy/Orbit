"""King & Spalding adapter tests: run against a saved search response (no network).

The fixture keeps the shape of the 23 Dec response with fictional people.
Emails and office phone numbers are left out; the photo paths are fictional
and must never reach a record.
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.king_spalding import KingSpaldingAdapter, parse_search_response
from orbit.models import load_config

FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "king_spalding"
    / "search_partner_capability.json"
)
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"
MA = "Mergers & Acquisitions (M&A)"
PE = "Private Equity"


@pytest.fixture
def firm():
    """K&S's real entry from config/firms.yaml, so tests also catch config mistakes."""
    return next(f for f in load_config(CONFIG).firms if f.id == "king-spalding")


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def page(hits, total=None):
    return {"totalHits": len(hits) if total is None else total, "hits": hits}


# --- Parsing ---------------------------------------------------------------


def test_parses_total_and_hits(firm, payload):
    total, records = parse_search_response(payload, firm.source, firm.id)
    assert total == 2
    assert [r.person_key for r in records] == ["morgan-placeholder", "casey-example"]


def test_maps_fields(firm, payload):
    _, (morgan, casey) = parse_search_response(payload, firm.source, firm.id)
    assert morgan.name == "Morgan Placeholder"  # double space collapsed
    assert morgan.title == "Partner"
    assert morgan.offices == ["Atlanta"]
    assert morgan.profile_url == "https://www.kslaw.com/people/morgan-placeholder"
    assert casey.offices == ["London", "Dubai"]


def test_never_reads_photo(firm, payload):
    _, records = parse_search_response(payload, firm.source, firm.id)
    assert "getContentAsset" not in json.dumps([r.model_dump() for r in records])


def test_bad_offices_json_is_not_fatal(firm, payload):
    hit = payload["hits"][0]
    hit["metadata"]["OfficesJson"] = "not json"
    _, records = parse_search_response(page([hit]), firm.source, firm.id)
    assert records[0].offices == []


def test_unexpected_shape_raises(firm):
    with pytest.raises(AdapterError):
        parse_search_response({"error": "nope"}, firm.source, firm.id)


def test_hit_without_profile_path_raises(firm):
    with pytest.raises(AdapterError):
        parse_search_response(
            page([{"title": "No Url", "url": "/x"}]), firm.source, firm.id
        )


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFetcher:
    """Returns canned pages per (capability, page) and records each request body."""

    def __init__(self, pages):
        self.pages = pages
        self.bodies = []

    def post_json(self, firm_id, url, body, params=None, robots_gate_url=None):
        self.bodies.append(body)
        capability = body["SelectedFilters"]["Capability"][0]
        return FakeResponse(self.pages[(capability, body["Page"])])


def test_query_body_matches_the_site(firm, payload):
    fetcher = FakeFetcher({(MA, 1): payload, (PE, 1): payload})
    KingSpaldingAdapter(firm, fetcher).fetch_partners()
    body = fetcher.bodies[0]
    assert body["Categories"] == ["people"]
    assert body["SelectedFilters"] == {"Title": ["Partner"], "Capability": [MA]}
    assert body["Page"] == 1 and body["PageSize"] == 100
    assert [b["SelectedFilters"]["Capability"] for b in fetcher.bodies] == [[MA], [PE]]


def test_merges_practices_by_profile(firm, payload):
    morgan, casey = payload["hits"]
    fetcher = FakeFetcher({(MA, 1): page([morgan, casey]), (PE, 1): page([casey])})
    records = KingSpaldingAdapter(firm, fetcher).fetch_partners()
    assert {r.person_key: r.practices for r in records} == {
        "morgan-placeholder": ["Mergers & Acquisitions"],
        "casey-example": ["Mergers & Acquisitions", "Private Equity"],
    }


def test_pages_until_total_reached(firm, payload):
    firm.source["page_size"] = 1
    morgan, casey = payload["hits"]
    fetcher = FakeFetcher(
        {(MA, 1): page([morgan], 2), (MA, 2): page([casey], 2), (PE, 1): page([casey])}
    )
    records = KingSpaldingAdapter(firm, fetcher).fetch_partners()
    assert len(records) == 2
    assert [b["Page"] for b in fetcher.bodies] == [1, 2, 1]


def test_fails_when_fewer_than_total(firm, payload):
    morgan, _ = payload["hits"]
    fetcher = FakeFetcher({(MA, 1): page([morgan], 2), (PE, 1): page([morgan])})
    with pytest.raises(AdapterError):
        KingSpaldingAdapter(firm, fetcher).fetch_partners()


def test_never_returns_empty_list(firm):
    fetcher = FakeFetcher({(MA, 1): page([]), (PE, 1): page([])})
    with pytest.raises(AdapterError):
        KingSpaldingAdapter(firm, fetcher).fetch_partners()
