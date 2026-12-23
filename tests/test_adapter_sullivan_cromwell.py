"""Sullivan & Cromwell adapter tests: run against a saved Solr response (no network).

The fixture keeps the shape of the 23 Dec response, limited to the fields the
adapter asks for (`fl`), with fictional people.
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.sullivan_cromwell import (
    FIELDS,
    SullivanCromwellAdapter,
    parse_search_response,
)
from orbit.fetch import build_url
from orbit.models import load_config

FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "sullivan_cromwell"
    / "select_partner_practices.json"
)
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"


@pytest.fixture
def firm():
    """S&C's real entry from config/firms.yaml, so tests also catch config mistakes."""
    return next(f for f in load_config(CONFIG).firms if f.id == "sullivan-cromwell")


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def make_page(docs, total):
    """A Solr page in the endpoint's real shape."""
    return {"response": {"numFound": total, "start": 0, "docs": docs}}


# --- Parsing ---------------------------------------------------------------


def test_parses_total_and_docs(firm, payload):
    total, records = parse_search_response(payload, firm.source, firm.id)
    assert total == 3
    assert [r.person_key for r in records] == ["90001", "90002", "90003"]


def test_maps_fields(firm, payload):
    _, records = parse_search_response(payload, firm.source, firm.id)
    jordan = records[0]
    assert jordan.name == "Jordan P. Placeholder"
    assert jordan.firm_id == "sullivan-cromwell"
    assert jordan.title == "Partner"
    assert jordan.offices == ["New York"]
    assert jordan.profile_url == "https://www.sullcrom.com/Lawyers/Jordan-P-Placeholder"


def test_keeps_only_in_scope_practices(firm, payload):
    _, records = parse_search_response(payload, firm.source, firm.id)
    practices = {r.person_key: r.practices for r in records}
    assert practices == {
        "90001": ["Mergers & Acquisitions", "Private Equity"],
        "90002": ["Financial Services Mergers & Acquisitions"],
        "90003": ["Private Equity"],
    }


def test_maps_every_office(firm, payload):
    _, records = parse_search_response(payload, firm.source, firm.id)
    assert records[1].offices == ["London", "Paris"]


def test_unknown_office_is_flagged_not_fatal(firm):
    doc = {
        "id": "1",
        "title": "Rowan Test",
        "custom_s_url": "/Lawyers/Rowan-Test",
        "custom_is_office": [123],
        "custom_is_practices": [69620],
    }
    _, records = parse_search_response(make_page([doc], 1), firm.source, firm.id)
    assert records[0].offices == ["Unknown office (123)"]
    assert records[0].title == "Partner"  # falls back to position_title


def test_unexpected_shape_raises(firm):
    with pytest.raises(AdapterError):
        parse_search_response({"error": "bad query"}, firm.source, firm.id)


def test_doc_without_profile_path_raises(firm):
    doc = {"id": "1", "title": "Rowan Test"}
    with pytest.raises(AdapterError):
        parse_search_response(make_page([doc], 1), firm.source, firm.id)


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFetcher:
    """Stands in for the polite fetcher: returns canned pages and records each request."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, firm_id, url, params=None):
        self.calls.append(params)
        return FakeResponse(self.pages[len(self.calls) - 1])


def test_query_filters_partners_in_scope_practices(firm, payload):
    fetcher = FakeFetcher([payload])
    SullivanCromwellAdapter(firm, fetcher).fetch_partners()
    params = fetcher.calls[0]
    assert params["fq"] == [
        "custom_s_type:Lawyer",
        "custom_i_type:25257",
        "custom_is_practices:(69620 OR 3141198 OR 69675)",
    ]
    assert params["start"] == 0 and params["rows"] == 200
    assert params["sort"] == "id asc"


def test_asks_only_for_the_fields_it_keeps(firm, payload):
    fetcher = FakeFetcher([payload])
    SullivanCromwellAdapter(firm, fetcher).fetch_partners()
    assert fetcher.calls[0]["fl"] == FIELDS
    for field in ("email", "phone", "headshot", "bio"):
        assert field not in FIELDS


def test_repeated_filters_become_repeated_query_params(firm):
    url = build_url(firm.source["search_url"], {"fq": ["a:1", "b:2"], "rows": 5})
    assert url.count("fq=") == 2


def test_pages_with_start_until_total_reached(firm, payload):
    firm.source["page_size"] = 2
    docs = payload["response"]["docs"]
    fetcher = FakeFetcher([make_page(docs[:2], 3), make_page(docs[2:], 3)])
    records = SullivanCromwellAdapter(firm, fetcher).fetch_partners()
    assert len(records) == 3
    assert [c["start"] for c in fetcher.calls] == [0, 2]


def test_fails_when_unique_count_differs_from_total(firm, payload):
    docs = payload["response"]["docs"]
    with pytest.raises(AdapterError):
        SullivanCromwellAdapter(
            firm, FakeFetcher([make_page(docs[:2], 3)])
        ).fetch_partners()


def test_never_returns_empty_list(firm):
    with pytest.raises(AdapterError):
        SullivanCromwellAdapter(firm, FakeFetcher([make_page([], 0)])).fetch_partners()
