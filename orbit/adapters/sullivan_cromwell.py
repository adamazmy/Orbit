"""Sullivan & Cromwell adapter: reads the Solr search behind the lawyer directory.

S&C's directory page (/LawyerListing) is filled in by JavaScript from a Solr
`select` endpoint hosted by the site's CMS vendor (searchg2.crownpeak.net). We
send the same kind of query the page sends: lawyers, position = Partner, and
the in-scope practices combined with OR, then page with `start` and `rows`.

Each Solr document holds far more than we keep (email, phone, photo, bio), so
the query asks for only the fields we need (`fl`): those other fields are never
downloaded or cached. Solr's `numFound` is the site's own total, and the unique
count must match it, or the firm fails rather than looking short.
"""

import logging
from typing import Any

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)

# Only these fields come back from the search (Solr `fl`).
FIELDS = "id,title,custom_s_url,custom_s_proftype,custom_is_office,custom_is_practices"


class SullivanCromwellAdapter(Adapter):
    """Fetches S&C's partners in the configured practices from the Solr search."""

    def fetch_partners(self) -> list[PartnerRecord]:
        """Page through the results and check the unique count matches numFound."""
        page_size = int(self.firm.source["page_size"])
        records: dict[str, PartnerRecord] = {}
        start = 0
        while True:
            payload = self._fetch_page(start, page_size)
            total, page_records = parse_search_response(
                payload, self.firm.source, self.firm.id
            )
            for record in page_records:
                records[record.person_key] = record
            start += page_size
            # A short page is the last one: asking for the next would be a wasted request.
            if len(records) >= total or len(page_records) < page_size:
                break
        if not records:
            # Zero partners means the site or our query changed, not that everyone left.
            raise AdapterError("Sullivan & Cromwell returned no partners")
        if len(records) != total:
            # A partial list would later look like partners leaving, so fail instead.
            raise AdapterError(
                f"Sullivan & Cromwell reported {total} partners "
                f"but {len(records)} unique were collected"
            )
        return list(records.values())

    def _fetch_page(self, start: int, rows: int) -> dict[str, Any]:
        """GET one page of Solr results as parsed JSON."""
        source = self.firm.source
        practice_ids = " OR ".join(str(p) for p in source["practices"])
        params = {
            "q": "*:*",
            "wt": "json",
            # Repeated `fq` filters are combined as AND by Solr.
            "fq": [
                "custom_s_type:Lawyer",
                f"custom_i_type:{source['position_id']}",
                f"custom_is_practices:({practice_ids})",
            ],
            "fl": FIELDS,
            # A fixed order, so paging can't skip or repeat anyone.
            "sort": "id asc",
            "start": start,
            "rows": rows,
        }
        response = self.fetcher.get(self.firm.id, source["search_url"], params=params)
        try:
            return response.json()
        except ValueError as error:
            raise AdapterError(
                f"Sullivan & Cromwell search did not return JSON: {error}"
            ) from error


def parse_search_response(
    payload: dict[str, Any], source: dict[str, Any], firm_id: str
) -> tuple[int, list[PartnerRecord]]:
    """Turn one page of Solr JSON into (numFound, records on this page).

    Pure function (no network), so it can be tested on a saved fixture.
    """
    try:
        total = int(payload["response"]["numFound"])
        docs = payload["response"]["docs"]
    except (KeyError, TypeError, ValueError) as error:
        raise AdapterError(
            f"unexpected Sullivan & Cromwell search shape: {error!r}"
        ) from error
    return total, [doc_to_record(doc, source, firm_id) for doc in docs]


def doc_to_record(
    doc: dict[str, Any], source: dict[str, Any], firm_id: str
) -> PartnerRecord:
    """Convert one Solr document into a PartnerRecord (name, title, practices, offices, URL)."""
    try:
        person_id = str(doc["id"])
        name = doc["title"].strip()
        relative_url = doc["custom_s_url"]
    except (KeyError, AttributeError) as error:
        raise AdapterError(
            f"Sullivan & Cromwell document missing a required field: {error!r}"
        ) from error
    if not name or not relative_url.startswith("/"):
        raise AdapterError(
            f"Sullivan & Cromwell document has no name or profile path: {person_id}"
        )
    return PartnerRecord(
        name=name,
        firm_id=firm_id,
        title=(doc.get("custom_s_proftype") or source["position_title"]).strip(),
        practices=practice_names(doc, source),
        offices=office_names(doc, source),
        profile_url=source["profile_base_url"] + relative_url,
        person_key=person_id,
    )


def practice_names(doc: dict[str, Any], source: dict[str, Any]) -> list[str]:
    """The in-scope practices on this document, in config order (others are ignored)."""
    on_doc = {str(p) for p in doc.get("custom_is_practices") or []}
    return [name for pid, name in source["practices"].items() if str(pid) in on_doc]


def office_names(doc: dict[str, Any], source: dict[str, Any]) -> list[str]:
    """Map the document's office IDs to names using office_names in firms.yaml."""
    known = {str(office_id): name for office_id, name in source["office_names"].items()}
    names = []
    for office_id in doc.get("custom_is_office") or []:
        office_id = str(office_id)
        if office_id not in known:
            # A new office shouldn't fail the whole firm; flag it so the config gets updated.
            logger.warning(
                "Sullivan & Cromwell office id %s is not in firms.yaml office_names",
                office_id,
            )
            names.append(f"Unknown office ({office_id})")
            continue
        names.append(known[office_id])
    return names
