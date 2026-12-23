"""Skadden adapter tests: run against a saved search response (no network).

The fixture keeps the shape of the 23 Dec response with fictional people. The
email and phone fields are left out; the photo paths are fictional and must
never reach a record.
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.skadden import SkaddenAdapter, parse_search_response
from orbit.models import load_config

FIXTURE = (
    Path(__file__).parent / "fixtures" / "skadden" / "search_partner_practice.json"
)
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"
MA = "8551cacf-412c-4b5f-bfb4-000000037583"
PE = "8551cacf-412c-4b5f-bfb4-000000037638"


@pytest.fixture
def firm():
    """Skadden's real entry from config/firms.yaml, so tests also catch config mistakes."""
    return next(f for f in load_config(CONFIG).firms if f.id == "skadden")


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def page(results, total=None, more=False):
    count = len(results) if total is None else total
    return {"ResultCount": count, "HasMoreResults": more, "SearchResults": results}


# --- Parsing ---------------------------------------------------------------


def test_parses_total_and_results(firm, payload):
    total, records = parse_search_response(payload, firm.source, firm.id)
    assert total == 2
    assert [r.person_key for r in records] == [
        "p/placeholder-quincy-r",
        "e/example-marlo",
    ]


def test_maps_fields(firm, payload):
    _, (quincy, marlo) = parse_search_response(payload, firm.source, firm.id)
    assert quincy.name == "Quincy R. Placeholder"
    assert quincy.title == "Partner"
    assert quincy.offices == ["New York"]
    assert (
        quincy.profile_url
        == "https://www.skadden.com/professionals/p/placeholder-quincy-r"
    )
    assert marlo.name == "Marlo Example"  # double space collapsed
    assert marlo.offices == ["London", "São Paulo"]  # primary, then secondary


def test_never_reads_photo(firm, payload):
    _, records = parse_search_response(payload, firm.source, firm.id)
    assert "/-/media/" not in json.dumps([r.model_dump() for r in records])


def test_unexpected_shape_raises(firm):
    with pytest.raises(AdapterError):
        parse_search_response({"error": "nope"}, firm.source, firm.id)


def test_result_without_profile_path_raises(firm):
    with pytest.raises(AdapterError):
        parse_search_response(page([{"Name": "No Url"}]), firm.source, firm.id)


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFetcher:
    """Returns canned pages per (practice, skip) and records each request's params."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, firm_id, url, params=None):
        self.calls.append((url, params))
        return FakeResponse(self.pages[(params["practice"], params["skip"])])


def test_query_string_matches_the_site(firm, payload):
    fetcher = FakeFetcher({(MA, 0): payload, (PE, 0): payload})
    SkaddenAdapter(firm, fetcher).fetch_partners()
    url, params = fetcher.calls[0]
    assert url == "https://www.skadden.com/api/sitecore/professionals/search"
    assert params == {
        "skip": 0,
        "practice": MA,
        "position": "64063c2e-9576-4f66-91fa-166f4bede9b8",
        "hassearched": "true",
    }


def test_merges_practices_by_profile(firm, payload):
    quincy, marlo = payload["SearchResults"]
    fetcher = FakeFetcher({(MA, 0): page([quincy, marlo]), (PE, 0): page([marlo])})
    records = SkaddenAdapter(firm, fetcher).fetch_partners()
    assert {r.person_key: r.practices for r in records} == {
        "p/placeholder-quincy-r": ["Mergers and Acquisitions"],
        "e/example-marlo": ["Mergers and Acquisitions", "Private Equity"],
    }


def test_pages_with_skip_until_total(firm, payload):
    quincy, marlo = payload["SearchResults"]
    pages = {
        (MA, 0): page([quincy], total=2, more=True),
        (MA, 1): page([marlo], total=2),
        (PE, 0): page([marlo]),
    }
    fetcher = FakeFetcher(pages)
    assert len(SkaddenAdapter(firm, fetcher).fetch_partners()) == 2
    assert [p["skip"] for _, p in fetcher.calls] == [0, 1, 0]


def test_fails_when_fewer_than_total(firm, payload):
    quincy, _ = payload["SearchResults"]
    fetcher = FakeFetcher({(MA, 0): page([quincy], total=2), (PE, 0): page([quincy])})
    with pytest.raises(AdapterError):
        SkaddenAdapter(firm, fetcher).fetch_partners()


def test_never_returns_empty_list(firm):
    fetcher = FakeFetcher({(MA, 0): page([]), (PE, 0): page([])})
    with pytest.raises(AdapterError):
        SkaddenAdapter(firm, fetcher).fetch_partners()
