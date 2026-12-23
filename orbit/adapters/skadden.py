"""Skadden adapter: reads the JSON search API behind the professionals directory.

Skadden's directory (/professionals) is an AngularJS page that GETs
`/api/sitecore/professionals/search` (allowed by robots.txt) with the filters in
the query string: `practice=<id>`, `position=<id>` and `skip=<offset>`. The answer
has `ResultCount`, `HasMoreResults` and `SearchResults`, five people at a time.
We query each configured practice with position = Partner, page with `skip`
until `ResultCount`, and merge by profile URL. See RECON.md section 14.

From each result we read only name, level (title), offices and profile URL.
Results also carry an email, phone numbers and a photo: never read.
"""

import logging
from typing import Any

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)


class SkaddenAdapter(Adapter):
    """Fetches Skadden's partners in the configured practices, one practice at a time."""

    def fetch_partners(self) -> list[PartnerRecord]:
        """Query each practice, merge by profile URL, and record each person's practices."""
        by_url: dict[str, PartnerRecord] = {}
        practices: dict[str, list[str]] = {}
        for practice_id, practice_name in self.firm.source["practices"].items():
            for record in self._fetch_practice(str(practice_id)):
                by_url.setdefault(record.profile_url, record)
                practices.setdefault(record.profile_url, []).append(practice_name)
        if not by_url:
            # Zero partners means the site or our query changed, not that everyone left.
            raise AdapterError("Skadden returned no partners")
        return [
            record.model_copy(update={"practices": practices[url]})
            for url, record in by_url.items()
        ]

    def _fetch_practice(self, practice_id: str) -> list[PartnerRecord]:
        """Page with `skip` until ResultCount people are collected."""
        records: dict[str, PartnerRecord] = {}
        skip = 0
        while True:
            payload = self._fetch_page(practice_id, skip)
            total, page = parse_search_response(payload, self.firm.source, self.firm.id)
            for record in page:
                records[record.profile_url] = record
            skip += len(page)
            # The site's page size is decided by the server, so we follow its answer.
            if not page or skip >= total or not payload.get("HasMoreResults"):
                break
        if len(records) != total:
            # A partial list would later look like partners leaving, so fail instead.
            raise AdapterError(
                f"Skadden practice {practice_id} reported {total} partners "
                f"but {len(records)} unique were collected"
            )
        return list(records.values())

    def _fetch_page(self, practice_id: str, skip: int) -> dict[str, Any]:
        """GET one page, with the same query string the site's own page sends."""
        source = self.firm.source
        params = {
            "skip": skip,
            "practice": practice_id,
            "position": source["position_id"],
            "hassearched": "true",
        }
        response = self.fetcher.get(self.firm.id, source["search_url"], params=params)
        try:
            return response.json()
        except ValueError as error:
            raise AdapterError(
                f"Skadden search did not return JSON: {error}"
            ) from error


def parse_search_response(
    payload: dict[str, Any], source: dict[str, Any], firm_id: str
) -> tuple[int, list[PartnerRecord]]:
    """Turn one search page into (ResultCount, records on this page).

    Pure function (no network), so it can be tested on a saved fixture.
    """
    try:
        total = int(payload["ResultCount"])
        results = payload["SearchResults"] or []
    except (KeyError, TypeError, ValueError) as error:
        raise AdapterError(f"unexpected Skadden search shape: {error!r}") from error
    return total, [result_to_record(r, source, firm_id) for r in results]


def result_to_record(
    result: dict[str, Any], source: dict[str, Any], firm_id: str
) -> PartnerRecord:
    """Convert one result into a PartnerRecord (name, title, offices, URL)."""
    name = " ".join((result.get("Name") or "").split())
    relative_url = result.get("Url") or ""
    if not name or not relative_url.startswith(source["profile_prefix"]):
        raise AdapterError(
            f"Skadden result has no name or profile path: {relative_url!r}"
        )
    offices = [
        office["Name"]
        for office in (result.get("PrimaryOffice"), result.get("SecondaryOffice"))
        if office and office.get("Name")
    ]
    return PartnerRecord(
        name=name,
        firm_id=firm_id,
        title=(result.get("Level") or source["position_title"]).strip(),
        practices=[],
        offices=offices,
        profile_url=source["profile_base_url"] + relative_url,
        # e.g. /professionals/a/arcano-stephen-f -> a/arcano-stephen-f
        person_key=relative_url.removeprefix(source["profile_prefix"]).strip("/"),
    )
