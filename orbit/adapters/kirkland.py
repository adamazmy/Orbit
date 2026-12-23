"""Kirkland & Ellis adapter: reads the JSON API behind the lawyer directory.

Kirkland's directory (/lawyers) is a Vue app that POSTs its filters to
`/api/sitecore/ProfessionalsApi/Lawyers` (allowed by robots.txt) and gets back
`Results` and `TotalSearchResults`. The site filters by one practice at a time,
so we query each configured practice (with level = Partner) and merge by
profile URL. `loadAll=true` with a high `page` returns every page up to that
one in a single response, so each practice is one request. See RECON.md
section 10.

From each result we read only name, position, offices and profile URL.
Results also carry an email, a photo and office phone numbers: never read.
"""

import logging
from typing import Any

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)


class KirklandAdapter(Adapter):
    """Fetches Kirkland's partners in the configured practices, one practice per request."""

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
            raise AdapterError("Kirkland returned no partners")
        return [
            record.model_copy(update={"practices": practices[url]})
            for url, record in by_url.items()
        ]

    def _fetch_practice(self, practice_id: str) -> list[PartnerRecord]:
        """One request for every partner in one practice; the count must match the total."""
        source = self.firm.source
        params = {
            "practice": practice_id,
            "level": source["level_id"],
            # The site's own "load all results up to page N" switch.
            "page": source["load_all_pages"],
            "loadAll": "true",
        }
        response = self.fetcher.post(self.firm.id, source["api_url"], params=params)
        try:
            payload = response.json()
        except ValueError as error:
            raise AdapterError(f"Kirkland API did not return JSON: {error}") from error
        total, records = parse_results(payload, source, self.firm.id)
        unique = {record.profile_url: record for record in records}
        if len(unique) != total:
            # Too few pages loaded, or a partial answer: either would look like departures.
            raise AdapterError(
                f"Kirkland practice {practice_id} reported {total} partners "
                f"but {len(unique)} unique were returned"
            )
        return list(unique.values())


def parse_results(
    payload: dict[str, Any], source: dict[str, Any], firm_id: str
) -> tuple[int, list[PartnerRecord]]:
    """Turn one API response into (TotalSearchResults, records).

    Pure function (no network), so it can be tested on a saved fixture.
    """
    try:
        total = int(payload["TotalSearchResults"])
        results = payload["Results"]
    except (KeyError, TypeError, ValueError) as error:
        raise AdapterError(f"unexpected Kirkland API shape: {error!r}") from error
    return total, [result_to_record(r, source, firm_id) for r in results]


def result_to_record(
    result: dict[str, Any], source: dict[str, Any], firm_id: str
) -> PartnerRecord:
    """Convert one result into a PartnerRecord (name, title, offices, URL)."""
    try:
        name = result["Name"].strip()
        relative_url = result["Url"]
    except (KeyError, AttributeError) as error:
        raise AdapterError(f"Kirkland result missing a field: {error!r}") from error
    if not name or not relative_url.startswith(source["profile_prefix"]):
        raise AdapterError(
            f"Kirkland result has no name or profile path: {relative_url!r}"
        )
    return PartnerRecord(
        name=name,
        firm_id=firm_id,
        title=(result.get("Position") or source["position_title"]).strip(),
        practices=[],
        offices=[o["Name"] for o in result.get("Offices") or [] if o.get("Name")],
        profile_url=source["profile_base_url"] + relative_url,
        # e.g. /lawyers/a/abbassi-rajab -> a/abbassi-rajab
        person_key=relative_url.removeprefix(source["profile_prefix"]).strip("/"),
    )
