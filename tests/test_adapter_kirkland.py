"""Kirkland adapter tests: run against a saved API response (no network).

The fixture keeps the shape of the 23 Dec response with fictional people. The
email and office phone fields are left out; the photo path is fictional and
must never reach a record.
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.kirkland import KirklandAdapter, parse_results
from orbit.models import load_config

FIXTURE = (
    Path(__file__).parent / "fixtures" / "kirkland" / "lawyers_partner_practice.json"
)
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"
MA = "a83a26da-914b-43c9-9e89-c1f1f10512a9"
PE = "49feb2b2-1a41-4763-8817-9aa9a6e93cb3"


@pytest.fixture
def firm():
    """Kirkland's real entry from config/firms.yaml, so tests also catch config mistakes."""
    return next(f for f in load_config(CONFIG).firms if f.id == "kirkland")


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def page(results, total=None):
    return {
        "Results": results,
        "TotalSearchResults": len(results) if total is None else total,
    }


# --- Parsing ---------------------------------------------------------------


def test_parses_total_and_results(firm, payload):
    total, records = parse_results(payload, firm.source, firm.id)
    assert total == 2
    assert [r.person_key for r in records] == ["p/placeholder-rowan", "e/example-blair"]


def test_maps_fields(firm, payload):
    _, records = parse_results(payload, firm.source, firm.id)
    rowan, blair = records
    assert rowan.name == "Rowan T. Placeholder, P.C."
    assert rowan.title == "Partner"
    assert rowan.offices == ["New York"]
    assert rowan.profile_url == "https://www.kirkland.com/lawyers/p/placeholder-rowan"
    assert blair.offices == ["London", "Paris"]


def test_never_reads_photo(firm, payload):
    _, records = parse_results(payload, firm.source, firm.id)
    stored = json.dumps([r.model_dump() for r in records])
    assert "/-/media/" not in stored


def test_unexpected_shape_raises(firm):
    with pytest.raises(AdapterError):
        parse_results({"error": "nope"}, firm.source, firm.id)


def test_result_without_profile_path_raises(firm):
    with pytest.raises(AdapterError):
        parse_results(page([{"Name": "No Url"}]), firm.source, firm.id)


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFetcher:
    """Returns one canned response per practice and records each request's params."""

    def __init__(self, by_practice):
        self.by_practice = by_practice
        self.calls = []

    def post(self, firm_id, url, params=None):
        self.calls.append((url, params))
        return FakeResponse(self.by_practice[params["practice"]])


def test_one_load_all_request_per_practice(firm, payload):
    fetcher = FakeFetcher({MA: payload, PE: payload})
    KirklandAdapter(firm, fetcher).fetch_partners()
    assert [params["practice"] for _, params in fetcher.calls] == [MA, PE]
    url, params = fetcher.calls[0]
    assert url == "https://www.kirkland.com/api/sitecore/ProfessionalsApi/Lawyers"
    assert params["level"] == "9ff51805-f16d-4d64-9794-6cff75200182"
    assert params["loadAll"] == "true" and params["page"] == 100


def test_merges_practices_by_profile(firm, payload):
    rowan, blair = payload["Results"]
    fetcher = FakeFetcher({MA: page([rowan, blair]), PE: page([rowan])})
    records = KirklandAdapter(firm, fetcher).fetch_partners()
    practices = {r.person_key: r.practices for r in records}
    assert practices == {
        "p/placeholder-rowan": ["Mergers & Acquisitions", "Private Equity"],
        "e/example-blair": ["Mergers & Acquisitions"],
    }


def test_fails_when_fewer_returned_than_total(firm, payload):
    rowan, _ = payload["Results"]
    fetcher = FakeFetcher({MA: page([rowan], total=2), PE: page([rowan])})
    with pytest.raises(AdapterError):
        KirklandAdapter(firm, fetcher).fetch_partners()


def test_never_returns_empty_list(firm):
    fetcher = FakeFetcher({MA: page([]), PE: page([])})
    with pytest.raises(AdapterError):
        KirklandAdapter(firm, fetcher).fetch_partners()
