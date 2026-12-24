"""Lateral-hire announcements from firms' own news pages, read through their sitemaps.

Firms announce partner hires on their news pages ("X joins Latham in New
York"). Their sitemaps (allowed by robots.txt) list every news URL, and the
URL slug carries the headline, so one sitemap request per firm finds recent
hire releases without opening any article. See RECON.md section 16.

These are shown in the report for a recruiter to read. Headlines often don't
name who joined ("Prominent Private Equity M&A Partner Joins Latham"), so they
are never turned into JOINED events. When a headline does name someone on the
firm's partner list, the report links the two (names_person).
"""

import logging
import re
from datetime import date
from urllib.parse import unquote

from orbit.fetch import Fetcher
from orbit.models import Announcement, FirmConfig, NewsSource
from orbit.normalise import NICKNAMES, normalise_name

logger = logging.getLogger(__name__)

# How far back the report looks for announcements.
NEWS_WINDOW_DAYS = 30

# A hire release says someone joins, or the firm adds / welcomes / hires them.
HIRE_WORDS = re.compile(r"\b(join|joins|adds|welcomes|hires)\b")
# Deal news also uses those words ("Kirkland advises X, which joins Y"): skip it.
DEAL_WORDS = re.compile(r"\b(advises|advised|represents|represented)\b")
# "M A" and "MA" are how "M&A" survives in a URL slug. "private equity" has
# no closing \b because slugs glue words: "private-equityma" (PE/M&A).
# Not "mergers" alone: "Former FTC Mergers Official" is antitrust.
MNA_WORDS = re.compile(
    r"\b(m a|ma|acquisitions|corporate|public company)\b|\bprivate equity"
)
URL_ENTRY = re.compile(r"<url>(.*?)</url>", re.DOTALL | re.IGNORECASE)
LOC = re.compile(r"<loc>\s*([^<]+?)\s*</loc>", re.IGNORECASE)
LASTMOD = re.compile(r"<lastmod>\s*([^<]+?)\s*</lastmod>", re.IGNORECASE)
URL_MONTH = re.compile(r"/(20\d\d)/(\d\d)/")
# WordPress sometimes ends a slug with the date: "...-in-london-2026-08-26".
TRAILING_DATE = re.compile(r"\s20\d\d \d\d \d\d$")
# Words allowed between a first and last name in a headline: middle names
# ("Craig Liam Fagan" is announced as "Craig Fagan", and the reverse).
MAX_NAME_GAP = 2


def collect_announcements(
    fetcher: Fetcher, firm: FirmConfig, since: date
) -> list[Announcement]:
    """Hire announcements in this firm's news sitemaps published on or after `since`."""
    source = firm.news
    if source is None:
        return []
    found: dict[str, Announcement] = {}
    for sitemap_url in source.sitemaps:
        xml = fetcher.get(firm.id, sitemap_url).text
        for item in announcements_in_sitemap(xml, firm.id, source, since):
            # The same release can appear under two URLs (case, encoding): keep one.
            found.setdefault(item.headline.lower(), item)
    return list(found.values())


def announcements_in_sitemap(
    xml: str, firm_id: str, source: NewsSource, since: date
) -> list[Announcement]:
    """The recent hire announcements among one sitemap's URLs."""
    announcements = []
    for url, lastmod in sitemap_entries(xml):
        if not url.lower().startswith(source.url_prefix.lower()):
            continue
        headline = headline_from_url(url)
        published = published_date(url, lastmod)
        if is_recent(published, since) and is_hire(headline, source.firm_words):
            announcements.append(
                Announcement(
                    firm_id=firm_id,
                    url=url,
                    headline=headline,
                    published=published,
                )
            )
    return announcements


def sitemap_entries(xml: str) -> list[tuple[str, str]]:
    """(URL, lastmod) for each <url> in a sitemap; lastmod is "" if the site gives none."""
    entries = []
    for block in URL_ENTRY.findall(xml):
        loc = LOC.search(block)
        if loc:
            lastmod = LASTMOD.search(block)
            entries.append((loc.group(1), lastmod.group(1) if lastmod else ""))
    return entries


def headline_from_url(url: str) -> str:
    """The headline a slug spells: ".../tax-partner-jo-doe-joins-kirkland" -> "Tax partner jo doe joins kirkland"."""
    slug = unquote(url.rstrip("/").rsplit("/", 1)[-1])
    words = " ".join(re.split(r"[-_\s]+", slug)).strip()
    words = TRAILING_DATE.sub("", words)
    return words[:1].upper() + words[1:]


def published_date(url: str, lastmod: str) -> str:
    """When the release came out, as precisely as we know.

    A /YYYY/MM/ in the URL is the publishing month and never changes, so it is
    preferred; otherwise the sitemap's lastmod (YYYY-MM-DD), which changes if
    the page is edited later.
    """
    month = URL_MONTH.search(url)
    if month:
        return f"{month.group(1)}-{month.group(2)}"
    return lastmod[:10]


def is_recent(published: str, since: date) -> bool:
    """On or after `since`; a month-only date counts if it's that month or later."""
    if not published:
        return False
    return published >= since.isoformat()[: len(published)]


def mentions_mna(headline: str) -> bool:
    """The headline mentions M&A, private equity or corporate work.

    Worked out when the report is built, not stored, so a fix to MNA_WORDS
    also applies to announcements saved earlier.
    """
    return bool(MNA_WORDS.search(headline.lower()))


def is_hire(headline: str, firm_words: list[str]) -> bool:
    """A hire verb, the firm's own name, and no sign of deal news."""
    text = headline.lower()
    return (
        bool(HIRE_WORDS.search(text))
        and not DEAL_WORDS.search(text)
        and any(word in text for word in firm_words)
    )


def names_person(headline: str, full_name: str) -> bool:
    """The headline names this person: their first name, then their last name.

    Up to MAX_NAME_GAP words may sit between (middle names). Both names must be
    there, in that order, so "Mark" in one name and "Seidman" in another never
    match. Nicknames count ("Bill" for William), as in normalise_name.
    """
    name = normalise_name(full_name).split()
    if len(name) < 2:
        return False
    first, last = name[0], name[-1]
    words = [NICKNAMES.get(word, word) for word in normalise_name(headline).split()]
    for i, word in enumerate(words):
        if word == first and last in words[i + 1 : i + 2 + MAX_NAME_GAP]:
            return True
    return False
