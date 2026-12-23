"""Gibson Dunn adapter: reads the WP Grid Builder endpoint behind /people/.

The directory page (WordPress, WP Grid Builder) filters in the browser: it POSTs
a form field `wpgb` (the grid's settings as JSON) to `/?wpgb-ajax=refresh`, with
the filters in the query string (`_people_title`, `_people_practices`). The
answer is JSON: `total` and `posts`, the HTML of 20 lawyer cards. "Load more"
adds `_people_load_more=<offset>` (20, 40, ...). See RECON.md section 13.

We query each configured practice with Title = Partner, page until `total`, and
merge by profile URL. From each card we read only the name, title, office and
profile URL. The cards also show an email and phone number: never read.
"""

import json
import logging
from typing import Any

from selectolax.lexbor import LexborHTMLParser, LexborNode

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)


class GibsonDunnAdapter(Adapter):
    """Fetches Gibson Dunn's partners in the configured practices."""

    def fetch_partners(self) -> list[PartnerRecord]:
        """Query each practice, merge by profile URL, and record each person's practices."""
        by_url: dict[str, PartnerRecord] = {}
        practices: dict[str, list[str]] = {}
        for value, practice_name in self.firm.source["practices"].items():
            for record in self._fetch_practice(value):
                by_url.setdefault(record.profile_url, record)
                practices.setdefault(record.profile_url, []).append(practice_name)
        if not by_url:
            # Zero partners means the site or our query changed, not that everyone left.
            raise AdapterError("Gibson Dunn returned no partners")
        return [
            record.model_copy(update={"practices": practices[url]})
            for url, record in by_url.items()
        ]

    def _fetch_practice(self, practice: str) -> list[PartnerRecord]:
        """Page through one practice with "load more" until `total` people are collected."""
        records: dict[str, PartnerRecord] = {}
        offset = 0
        while True:
            payload = self._fetch_page(practice, offset)
            total, page = parse_response(payload, self.firm.source, self.firm.id)
            for record in page:
                records[record.profile_url] = record
            offset += self.firm.source["page_size"]
            if not page or offset >= total:
                break
        if len(records) != total:
            # A partial list would later look like partners leaving, so fail instead.
            raise AdapterError(
                f"Gibson Dunn practice {practice!r} reported {total} partners "
                f"but {len(records)} unique were collected"
            )
        return list(records.values())

    def _fetch_page(self, practice: str, offset: int) -> dict[str, Any]:
        """POST one page, with the same form field and query string the site sends."""
        source = self.firm.source
        params = {"_people_title": source["title_value"], "_people_practices": practice}
        if offset:
            params["_people_load_more"] = offset
        response = self.fetcher.post_form(
            self.firm.id, source["ajax_url"], {"wpgb": grid_settings(source)}, params
        )
        try:
            return response.json()
        except ValueError as error:
            raise AdapterError(f"Gibson Dunn did not return JSON: {error}") from error


def grid_settings(source: dict[str, Any]) -> str:
    """The `wpgb` form field: which grid and facets the page is asking about."""
    settings = {
        "is_main_query": False,
        "main_query": [],
        "permalink": source["permalink"],
        "facets": source["facet_ids"],
        "lang": "",
        "id": source["grid_id"],
        "is_template": True,
    }
    return json.dumps(settings)


def parse_response(
    payload: dict[str, Any], source: dict[str, Any], firm_id: str
) -> tuple[int, list[PartnerRecord]]:
    """Turn one response into (total, records on this page).

    Pure function (no network), so it can be tested on a saved fixture.
    """
    try:
        total = int(payload["total"])
        html = payload["posts"] or ""
    except (KeyError, TypeError, ValueError) as error:
        raise AdapterError(
            f"unexpected Gibson Dunn response shape: {error!r}"
        ) from error
    cards = LexborHTMLParser(f"<div>{html}</div>").css("div.people")
    return total, [card_to_record(card, source, firm_id) for card in cards]


def card_to_record(
    card: LexborNode, source: dict[str, Any], firm_id: str
) -> PartnerRecord:
    """Read name, title, office and profile URL from one lawyer card."""
    link = card.css_first("a[href]")
    name_node = card.css_first("p.name")
    title_node = card.css_first("p.title span")
    url = link.attributes.get("href", "") if link else ""
    name = name_node.text(strip=True) if name_node else ""
    if not name or not url.startswith(source["profile_prefix"]):
        raise AdapterError(f"Gibson Dunn card has no name or profile link: {url!r}")
    return PartnerRecord(
        name=" ".join(name.split()),
        firm_id=firm_id,
        title=title_node.text(strip=True) if title_node else "Partner",
        practices=[],
        offices=office_names(card.css_first("p.contact-details")),
        profile_url=url,
        # e.g. https://www.gibsondunn.com/lawyer/adamovic-darko/ -> adamovic-darko
        person_key=url.removeprefix(source["profile_prefix"]).strip("/"),
    )


def office_names(details: LexborNode | None) -> list[str]:
    """Offices are the plain text lines of the contact block.

    The email and phone number are links (and "T:" labels), so only text that is
    not inside a link is read.
    """
    if details is None:
        return []
    offices = []
    for node in details.iter(include_text=True):
        if node.tag != "-text":
            continue
        text = " ".join((node.text_content or "").split())
        if text and text not in ("T:", "M:"):
            offices.append(text)
    return offices
