"""King & Spalding adapter: reads the JSON search API behind the people directory.

K&S's directory (/people) POSTs a JSON query to `/api/search` (allowed by
robots.txt): categories ["people"], filters by label (Title, Capability), and
paging. We query each configured capability with Title = Partner, page through
the hits, and merge by profile URL. Each query's unique count must equal its
`totalHits`. See RECON.md section 11.

From each hit we read only name, business title, offices and profile URL.
Hits also carry an email, photos and office phone numbers: never read.
"""

import json
import logging
from typing import Any

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)


class KingSpaldingAdapter(Adapter):
    """Fetches K&S partners in the configured capabilities, one capability at a time."""

    def fetch_partners(self) -> list[PartnerRecord]:
        """Query each capability, merge by profile URL, and record each person's practices."""
        by_url: dict[str, PartnerRecord] = {}
        practices: dict[str, list[str]] = {}
        for capability, practice_name in self.firm.source["practices"].items():
            for record in self._fetch_capability(capability):
                by_url.setdefault(record.profile_url, record)
                practices.setdefault(record.profile_url, []).append(practice_name)
        if not by_url:
            # Zero partners means the site or our query changed, not that everyone left.
            raise AdapterError("King & Spalding returned no partners")
        return [
            record.model_copy(update={"practices": practices[url]})
            for url, record in by_url.items()
        ]

    def _fetch_capability(self, capability: str) -> list[PartnerRecord]:
        """Page through one capability until totalHits people are collected."""
        records: dict[str, PartnerRecord] = {}
        page = 1
        while True:
            total, page_records = parse_search_response(
                self._fetch_page(capability, page), self.firm.source, self.firm.id
            )
            for record in page_records:
                records[record.profile_url] = record
            page += 1
            # A short page is the last one: asking for the next would be a wasted request.
            if (
                len(records) >= total
                or len(page_records) < self.firm.source["page_size"]
            ):
                break
        if len(records) != total:
            # A partial list would later look like partners leaving, so fail instead.
            raise AdapterError(
                f"King & Spalding capability {capability!r} reported {total} "
                f"partners but {len(records)} unique were collected"
            )
        return list(records.values())

    def _fetch_page(self, capability: str, page: int) -> dict[str, Any]:
        """POST one page of the search, the same JSON body the site's own page sends."""
        source = self.firm.source
        body = {
            "SearchText": None,
            "Page": page,
            "PageSize": source["page_size"],
            "Categories": ["people"],
            "SelectedFilters": {
                "Title": [source["position_title"]],
                "Capability": [capability],
            },
            "Language": "en",
            "TreePath": "",
        }
        response = self.fetcher.post_json(self.firm.id, source["search_url"], body)
        try:
            return response.json()
        except ValueError as error:
            raise AdapterError(
                f"King & Spalding search did not return JSON: {error}"
            ) from error


def parse_search_response(
    payload: dict[str, Any], source: dict[str, Any], firm_id: str
) -> tuple[int, list[PartnerRecord]]:
    """Turn one search page into (totalHits, records on this page).

    Pure function (no network), so it can be tested on a saved fixture.
    """
    try:
        total = int(payload["totalHits"])
        hits = payload["hits"]
    except (KeyError, TypeError, ValueError) as error:
        raise AdapterError(
            f"unexpected King & Spalding search shape: {error!r}"
        ) from error
    return total, [hit_to_record(hit, source, firm_id) for hit in hits]


def hit_to_record(
    hit: dict[str, Any], source: dict[str, Any], firm_id: str
) -> PartnerRecord:
    """Convert one hit into a PartnerRecord (name, title, offices, URL)."""
    try:
        # The site sometimes puts two spaces between names; keep single spaces.
        name = " ".join(hit["title"].split())
        relative_url = hit["url"]
        metadata = hit.get("metadata") or {}
    except (KeyError, AttributeError) as error:
        raise AdapterError(f"King & Spalding hit missing a field: {error!r}") from error
    if not name or not relative_url.startswith(source["profile_prefix"]):
        raise AdapterError(
            f"King & Spalding hit has no name or profile path: {relative_url!r}"
        )
    return PartnerRecord(
        name=name,
        firm_id=firm_id,
        title=(metadata.get("BusinessTitle") or source["position_title"]).strip(),
        practices=[],
        offices=office_names(metadata),
        profile_url=source["profile_base_url"] + relative_url,
        person_key=relative_url.removeprefix(source["profile_prefix"]).strip("/"),
    )


def office_names(metadata: dict[str, Any]) -> list[str]:
    """Office names from OfficesJson, a JSON string inside the hit (phones are ignored)."""
    try:
        offices = json.loads(metadata.get("OfficesJson") or "[]")
    except ValueError:
        logger.warning("King & Spalding OfficesJson is not valid JSON: %r", metadata)
        return []
    return [office["Name"] for office in offices if office.get("Name")]
