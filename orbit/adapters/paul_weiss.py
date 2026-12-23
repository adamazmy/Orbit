"""Paul, Weiss adapter: reads the sitemap, then only new or changed profile pages.

Paul Weiss's directory search lives under /umbraco/, which robots.txt
disallows, so Orbit doesn't use it. The sitemap (allowed) lists every profile
URL with a last-modified date, and profile pages are allowed too. See RECON.md
section 9.

Reading ~560 profiles every week would be far heavier than any other firm, so
the adapter keeps a small memory file (path from firms.yaml, under data/):
for each profile URL, its last-modified date and what we read from it (name,
title, practices, offices). Each run fetches only profiles that are new or
whose date changed; a profile gone from the sitemap is dropped, and the normal
diff reports it as LEFT. The file is saved after every profile, so a long first
run that stops part-way resumes where it left off.

From each profile we read only name, title, practices and offices. Pages also
show a phone number, an email, a photo, a vCard link and a bio: never read.
"""

import json
import logging
import re
from pathlib import Path
from typing import Any

from selectolax.lexbor import LexborHTMLParser

from orbit.adapters.base import Adapter, AdapterError
from orbit.models import PartnerRecord

logger = logging.getLogger(__name__)

SITEMAP_ENTRY = re.compile(
    r"<url>\s*<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", re.IGNORECASE
)


class PaulWeissAdapter(Adapter):
    """Fetches Paul Weiss's in-scope partners via the sitemap and a profile memory file."""

    def fetch_partners(self) -> list[PartnerRecord]:
        """Refresh the memory file from the sitemap, then return the in-scope partners."""
        source = self.firm.source
        sitemap = self.fetcher.get(self.firm.id, source["sitemap_url"]).text
        lastmods = parse_sitemap(sitemap, source["profile_prefix"])
        if not lastmods:
            raise AdapterError("Paul Weiss sitemap lists no partner/counsel profiles")
        cache_path = Path(source["profile_cache"])
        cache = load_cache(cache_path)
        to_fetch = profiles_to_fetch(lastmods, cache)
        if len(to_fetch) > int(source["max_profile_fetches"]):
            # Every date changing at once means the site changed, not 600 partners.
            raise AdapterError(
                f"Paul Weiss: {len(to_fetch)} profiles to fetch, over the "
                f"max_profile_fetches limit of {source['max_profile_fetches']}"
            )
        cache = {url: entry for url, entry in cache.items() if url in lastmods}
        logger.info(
            "Paul Weiss: %d profiles to fetch of %d", len(to_fetch), len(lastmods)
        )
        for url in to_fetch:
            html = self.fetcher.get(self.firm.id, url).text
            cache[url] = {"lastmod": lastmods[url], **parse_profile(html, source)}
            save_cache(cache_path, cache)
        save_cache(cache_path, cache)
        return in_scope_partners(cache, source, self.firm.id)


def parse_sitemap(xml: str, profile_prefix: str) -> dict[str, str]:
    """{profile URL: last-modified date} for the sitemap entries under profile_prefix."""
    return {
        loc.strip(): lastmod.strip()
        for loc, lastmod in SITEMAP_ENTRY.findall(xml)
        if loc.strip().startswith(profile_prefix)
    }


def profiles_to_fetch(lastmods: dict[str, str], cache: dict[str, dict]) -> list[str]:
    """Profile URLs that are new, or whose last-modified date differs from the memory file."""
    return [
        url
        for url, lastmod in sorted(lastmods.items())
        if cache.get(url, {}).get("lastmod") != lastmod
    ]


def parse_profile(html: str, source: dict[str, Any]) -> dict[str, Any]:
    """Read name, title, in-scope practices and offices from one profile page."""
    tree = LexborHTMLParser(html)
    heading = tree.css_first("h1")
    title = tree.css_first(".contact-block .detail-label")
    if heading is None or title is None:
        raise AdapterError("Paul Weiss profile has no name or title")
    # The name is split over lines with <br>; join the pieces with single spaces.
    name = " ".join(heading.text(separator=" ").split())
    practices = {
        link.attributes.get("href", ""): link.text(strip=True)
        for link in tree.css(".practices-block a")
    }
    return {
        "name": name,
        "title": title.text(strip=True),
        "practices": [
            label for path, label in source["practices"].items() if path in practices
        ],
        # Office blocks sit in the first detail row; the site menu's /locations/
        # links are outside it, so they can't leak in.
        "offices": [
            link.text(strip=True)
            for link in tree.css(".detail-row-1 a[href^='/locations/']")
        ],
    }


def in_scope_partners(
    cache: dict[str, dict], source: dict[str, Any], firm_id: str
) -> list[PartnerRecord]:
    """Partners in at least one configured practice, as PartnerRecords."""
    records = []
    for url, entry in sorted(cache.items()):
        if entry["title"] != source["position_title"] or not entry["practices"]:
            continue
        records.append(
            PartnerRecord(
                name=entry["name"],
                firm_id=firm_id,
                title=entry["title"],
                practices=entry["practices"],
                offices=sorted(set(entry["offices"])),
                profile_url=url,
                person_key=url.rstrip("/").rsplit("/", 1)[-1],
            )
        )
    if not records:
        # Zero partners means the site or our parsing changed, not that everyone left.
        raise AdapterError("Paul Weiss: no in-scope partners found")
    return records


def load_cache(path: Path) -> dict[str, dict]:
    """The memory file from earlier runs ({} on the first run)."""
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_cache(path: Path, cache: dict[str, dict]) -> None:
    """Write the memory file (written to a temp file first, so a crash can't corrupt it)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")
    temp.replace(path)
