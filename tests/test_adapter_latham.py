"""Latham adapter tests: run against a saved Coveo response (no network).

The fixture keeps the shape of the 23 Dec response with fictional people,
including one person indexed twice (German and English pages).
"""

import json
from pathlib import Path

import pytest

from orbit.adapters.base import AdapterError
from orbit.adapters.latham import (
    FIELDS,
    LathamAdapter,
    build_query,
    merge_language_versions,
)
from orbit.models import load_config

FIXTURE = Path(__file__).parent / "fixtures" / "latham" / "search_partners.json"
CONFIG = Path(__file__).parent.parent / "config" / "firms.yaml"


@pytest.fixture
def firm():
    """Latham's real entry from config/firms.yaml, so tests also catch config mistakes."""
    return next(f for f in load_config(CONFIG).firms if f.id == "latham")


@pytest.fixture
def payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


# --- Parsing ---------------------------------------------------------------


def test_merges_language_versions_and_keeps_english(firm, payload):
    records = merge_language_versions(payload["results"], firm.source, firm.id)
    urls = sorted(r.profile_url for r in records)
    assert urls == [
        "https://www.lw.com/en/people/dana-placeholder",
        "https://www.lw.com/en/people/elliot-example",
    ]


def test_maps_fields_and_keeps_in_scope_practices(firm, payload):
    records = merge_language_versions(payload["results"], firm.source, firm.id)
    elliot = next(r for r in records if r.person_key == "elliot-example")
    assert elliot.name == "Elliot J. Example"
    assert elliot.title == "Partner"
    assert elliot.practices == ["Private Equity", "Mergers & Acquisitions"]
    assert elliot.offices == []  # no office listed is allowed


def test_result_without_url_raises(firm):
    with pytest.raises(AdapterError):
        merge_language_versions(
            [{"raw": {"peopleformattedname": "X"}}], firm.source, firm.id
        )


# --- The query -------------------------------------------------------------


def test_query_asks_only_for_safe_fields(firm):
    query = build_query(firm.source, first=0)
    assert query["fieldsToInclude"] == FIELDS
    assert not any("email" in f or "dial" in f or "image" in f for f in FIELDS)
    assert query["excerptLength"] == 0 and query["retrieveFirstSentences"] is False


def test_query_filters_partners_in_configured_practices(firm):
    query = build_query(firm.source, first=1000)
    assert query["aq"] == (
        '@peoplebuckettitle=="Partner" '
        '@peoplepractices==("Mergers & Acquisitions","Private Equity")'
    )
    assert query["firstResult"] == 1000
    assert query["sortCriteria"] == "@peopleformattedname ascending"


# --- Fetching (fake fetcher, no network) -----------------------------------


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeFetcher:
    """Serves a token, then canned search pages; records every call."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.posts = []
        self.gets = []

    def get(self, firm_id, url, params=None):
        self.gets.append(url)
        return FakeResponse({"token": "fake-token"})

    def post_json(
        self, firm_id, url, body, params=None, robots_gate_url=None, headers=None
    ):
        self.posts.append((url, body, params, robots_gate_url, headers))
        return FakeResponse(self.pages.pop(0))


def test_token_then_query_gated_on_lw_robots(firm, payload):
    fetcher = FakeFetcher([payload])
    records = LathamAdapter(firm, fetcher).fetch_partners()
    assert len(records) == 2
    assert fetcher.gets == ["https://www.lw.com/coveo/rest/token"]
    url, _, params, gate, headers = fetcher.posts[0]
    assert url.endswith(".org.coveo.com/rest/search/v2")
    assert params == {"organizationId": "lathamwatkinsllpproductiondvz7hgwt"}
    assert gate == "https://www.lw.com/en/people"
    assert headers == {"Authorization": "Bearer fake-token"}


def test_pages_until_total(firm, payload):
    first, second = dict(payload), dict(payload)
    first["results"], second["results"] = payload["results"][:2], payload["results"][2:]
    fetcher = FakeFetcher([first, second])
    records = LathamAdapter(firm, fetcher).fetch_partners()
    assert len(records) == 2
    assert [body["firstResult"] for _, body, *_ in fetcher.posts] == [0, 2]


def test_fails_when_fewer_than_total(firm, payload):
    payload["totalCount"] = 5
    payload_end = {"totalCount": 5, "results": []}
    with pytest.raises(AdapterError):
        LathamAdapter(firm, FakeFetcher([payload, payload_end])).fetch_partners()


def test_never_returns_empty_list(firm):
    with pytest.raises(AdapterError):
        LathamAdapter(
            firm, FakeFetcher([{"totalCount": 0, "results": []}])
        ).fetch_partners()


def test_bad_token_response_raises(firm):
    class NoToken(FakeFetcher):
        def get(self, firm_id, url, params=None):
            return FakeResponse({"error": "nope"})

    with pytest.raises(AdapterError):
        LathamAdapter(firm, NoToken([])).fetch_partners()
