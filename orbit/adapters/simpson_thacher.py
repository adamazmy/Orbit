"""Simpson Thacher adapter: reads the JSON listing endpoint behind /our-team/.

Simpson Thacher rebuilt its site on WordPress in late 2026. Its people page
GETs `/wp-json/stb/v1/staff-listing` (allowed by robots.txt, which now only
disallows /wp-admin/) with the filters in the query string: `position=<ids>`,
`practice=<ids>` (a person matching any of them is returned) and `paged=<n>`.
The answer has `total_posts` and `html`: one card per person, 15 per page. We
query once with every configured practice, page until `total_posts`, and parse
the cards. See RECON.md section 4.

From each card we read only name, position (title), offices, the configured
practices it carries, and the profile URL. Cards also show a photo: never read.
"""

import logging
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)


class SimpsonThacherAdapter(Adapter):
    """Fetches Simpson Thacher's partners in the configured practices, page by page."""

    def fetch_partners(self) -> list[PartnerRecord]:
        """Page through the listing until total_posts people are collected."""
        records: dict[str, PartnerRecord] = {}
        total = 0
        page_number = 1
        while True:
            payload = self._fetch_page(page_number)
            total, page = parse_listing_response(
                payload, self.firm.source, self.firm.id
            )
            for record in page:
                records[record.profile_url] = record
            # Stop on an empty page too, so a site change can't loop forever.
            if not page or len(records) >= total:
                break
            page_number += 1
        if not records:
            # Zero partners means the site or our query changed, not that everyone left.
            raise AdapterError("Simpson Thacher returned no partners")
        if len(records) != total:
            # A partial list would later look like partners leaving, so fail instead.
            raise AdapterError(
                f"Simpson Thacher reported {total} partners "
                f"but {len(records)} unique were collected"
            )
        return list(records.values())

    def _fetch_page(self, page_number: int) -> dict[str, Any]:
        """GET one page, with the same query string the site's own page sends."""
        source = self.firm.source
        params = {
            "view": "wp-grid-view",
            "paged": page_number,
            "filterTaxonomies": source["filter_taxonomies"],
            "position": ",".join(str(i) for i in source["position_ids"]),
            "practice": ",".join(str(i) for i in source["practices"]),
        }
        response = self.fetcher.get(self.firm.id, source["listing_url"], params=params)
        try:
            return response.json()
        except ValueError as error:
            raise AdapterError(
                f"Simpson Thacher listing did not return JSON: {error}"
            ) from error


def parse_listing_response(
    payload: dict[str, Any], source: dict[str, Any], firm_id: str
) -> tuple[int, list[PartnerRecord]]:
    """Turn one listing page into (total_posts, records on this page).

    Pure function (no network), so it can be tested on a saved fixture.
    """
    try:
        total = int(payload["total_posts"])
        html = payload["html"]
    except (KeyError, TypeError, ValueError) as error:
        raise AdapterError(
            f"unexpected Simpson Thacher listing shape: {error!r}"
        ) from error
    cards = LexborHTMLParser(html).css("a.wp-card")
    return total, [card_to_record(card, source, firm_id) for card in cards]


def card_to_record(card: Any, source: dict[str, Any], firm_id: str) -> PartnerRecord:
    """Convert one person card into a PartnerRecord."""
    url = card.attributes.get("href") or ""
    name = _text(card.css_first(".wp-avatar-name"))
    if not name or not url.startswith(source["profile_prefix"]):
        raise AdapterError(f"Simpson Thacher card has no name or profile URL: {url!r}")
    in_scope = {str(key): value for key, value in source["practices"].items()}
    practice_ids = [
        tag.attributes.get("data-filter-id")
        for tag in card.css('[data-filter-name="practice"]')
    ]
    return PartnerRecord(
        name=name,
        firm_id=firm_id,
        title=_text(card.css_first(".wp-avatar-position")),
        practices=[in_scope[i] for i in practice_ids if i in in_scope],
        offices=[_text(tag) for tag in card.css('[data-filter-name="office"]')],
        profile_url=url,
        # The last part of the URL: /our-team/partners/jo-doe/ -> jo-doe. The
        # folder before it is the role, which changes on promotion; the person
        # shouldn't look like they left and rejoined.
        person_key=url.rstrip("/").rsplit("/", 1)[-1],
    )


def _text(node: Any) -> str:
    """A node's text with whitespace collapsed ("" if the node is missing)."""
    return " ".join(node.text().split()) if node is not None else ""
