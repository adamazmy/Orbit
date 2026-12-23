"""Latham & Watkins adapter: reads the Coveo search behind the people directory.

Latham's directory (/en/people) is a Coveo search page. Like every visitor's
browser, we first GET an anonymous search token from lw.com (`/coveo/rest/token`,
allowed by robots.txt), then POST one query to Latham's own Coveo org. The
Coveo host is a third-party domain, so robots.txt is checked for the lw.com page
the search powers: the documented exception in CLAUDE.md and RECON.md section 12.

The query asks Coveo for five fields only (name, title, practices, offices,
URL), so emails, phone numbers, photos and bio excerpts are never downloaded.
Each person is indexed once per site language (/en/, /de/, /fr/...), so results
are merged by profile slug and the English URL is kept.
"""

import logging
from typing import Any

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)

FIELDS = [
    "peopleformattedname",
    "peoplebuckettitle",
    "peoplepractices",
    "peopleoffices",
    "clickableuri",
]


class LathamAdapter(Adapter):
    """Fetches Latham's partners in the configured practices from Coveo."""

    def fetch_partners(self) -> list[PartnerRecord]:
        """Get a token, page through the query, and merge language versions."""
        token = self._fetch_token()
        results = self._fetch_all_results(token)
        records = merge_language_versions(results, self.firm.source, self.firm.id)
        if not records:
            # Zero partners means the site or our query changed, not that everyone left.
            raise AdapterError("Latham returned no partners")
        return records

    def _fetch_token(self) -> str:
        """The anonymous search token lw.com gives every visitor (valid about a day)."""
        response = self.fetcher.get(self.firm.id, self.firm.source["token_url"])
        try:
            return response.json()["token"]
        except (ValueError, KeyError, TypeError) as error:
            raise AdapterError(
                f"Latham token response not understood: {error!r}"
            ) from error

    def _fetch_all_results(self, token: str) -> list[dict[str, Any]]:
        """Page through the query; the unique URLs must equal Coveo's totalCount."""
        by_url: dict[str, dict[str, Any]] = {}
        first = 0
        while True:
            payload = self._fetch_page(token, first)
            total, results = parse_search_response(payload)
            for result in results:
                by_url[result_url(result)] = result
            first += len(results)
            if not results or first >= total:
                break
        if len(by_url) != total:
            # A partial list would later look like partners leaving, so fail instead.
            raise AdapterError(
                f"Latham reported {total} results but {len(by_url)} unique were returned"
            )
        return list(by_url.values())

    def _fetch_page(self, token: str, first: int) -> dict[str, Any]:
        """POST one page of the query to Latham's Coveo org."""
        source = self.firm.source
        response = self.fetcher.post_json(
            self.firm.id,
            source["search_url"],
            build_query(source, first),
            params={"organizationId": source["organization_id"]},
            robots_gate_url=source["robots_gate_url"],
            headers={"Authorization": f"Bearer {token}"},
        )
        try:
            return response.json()
        except ValueError as error:
            raise AdapterError(f"Latham search did not return JSON: {error}") from error


def build_query(source: dict[str, Any], first: int) -> dict[str, Any]:
    """The Coveo query: partners in any configured practice, sorted so paging is stable."""
    practices = ",".join(f'"{value}"' for value in source["practices"])
    return {
        "q": "",
        "aq": f'@peoplebuckettitle=="{source["position_title"]}" '
        f"@peoplepractices==({practices})",
        "searchHub": source["search_hub"],
        "numberOfResults": source["page_size"],
        "firstResult": first,
        "sortCriteria": "@peopleformattedname ascending",
        # Only the five fields we keep; no excerpts or first sentences (bio text).
        "fieldsToInclude": FIELDS,
        "retrieveFirstSentences": False,
        "excerptLength": 0,
        "enableDidYouMean": False,
    }


def parse_search_response(payload: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Return (totalCount, results) from one Coveo response."""
    try:
        return int(payload["totalCount"]), list(payload["results"])
    except (KeyError, TypeError, ValueError) as error:
        raise AdapterError(f"unexpected Latham search shape: {error!r}") from error


def result_url(result: dict[str, Any]) -> str:
    """The profile URL of one Coveo result."""
    url = (result.get("raw") or {}).get("clickableuri")
    if not url:
        raise AdapterError("Latham result has no profile URL")
    return url


def merge_language_versions(
    results: list[dict[str, Any]], source: dict[str, Any], firm_id: str
) -> list[PartnerRecord]:
    """One record per person: group by URL slug and prefer the English version.

    Pure function (no network), so it can be tested on a saved fixture.
    """
    by_slug: dict[str, PartnerRecord] = {}
    for result in results:
        record = result_to_record(result, source, firm_id)
        current = by_slug.get(record.person_key)
        is_english = record.profile_url.startswith(source["profile_prefix"])
        if current is None or is_english:
            by_slug[record.person_key] = record
    return list(by_slug.values())


def result_to_record(
    result: dict[str, Any], source: dict[str, Any], firm_id: str
) -> PartnerRecord:
    """Convert one Coveo result into a PartnerRecord."""
    raw = result.get("raw") or {}
    url = result_url(result)
    name = (raw.get("peopleformattedname") or "").strip()
    if not name or "/people/" not in url:
        raise AdapterError(f"Latham result has no name or profile path: {url!r}")
    in_scope = [
        source["practices"][value]
        for value in raw.get("peoplepractices") or []
        if value in source["practices"]
    ]
    return PartnerRecord(
        name=name,
        firm_id=firm_id,
        title=(raw.get("peoplebuckettitle") or source["position_title"]).strip(),
        practices=in_scope,
        offices=list(raw.get("peopleoffices") or []),
        profile_url=url,
        # e.g. https://www.lw.com/fr/people/jane-doe -> jane-doe
        person_key=url.rstrip("/").rsplit("/", 1)[-1],
    )
