"""Diff engine: turns two snapshots of a firm into change events.

Within a firm, people are matched by person_key (the site's stable ID):
- in the new snapshot only -> JOINED; in the old one only -> LEFT;
- in both -> OFFICE_CHANGED and/or TITLE_CHANGED if those differ.

Across firms, a LEFT at firm A and a JOINED at firm B are paired when the
normalised names match: in the same run, or with an unmatched event from the
last 4 weeks (firms update their sites at different speeds).
- Auto match (high score and identical first and last names): one MOVED
  replaces this run's LEFT/JOINED.
- Close but uncertain: the LEFT and JOINED stay as facts, and a POSSIBLE_MOVE
  flagged needs_review links them. A fuzzy match is never silently asserted.
The same normalised name at two firms in one run is flagged LISTED_AT_TWO_FIRMS.

Rules from PLAN.md: each firm is compared with its last OK snapshot (not just
the previous run), a firm that isn't OK this run produces no events, and a
firm's first OK snapshot is a baseline that produces no change events. It
still counts for the listed-at-two-firms check, and a recent unpaired LEFT
elsewhere that matches someone in it is flagged POSSIBLE_MOVE (never MOVED).

When a firm closes, `orbit dissolve` records a LEFT for each of its remaining
partners (diff_dissolved_firm). Those stay open for move matching for 90 days
instead of 28, because a dissolved firm's partners resettle over months.

Known limitation: matching is by name, so a partner whose name changes while
moving (e.g. after marriage) shows as LEFT + JOINED, not MOVED.
"""

import sqlite3

from rapidfuzz import fuzz

from orbit import store
from orbit.models import Event, PartnerRecord
from orbit.normalise import normalise_name

AUTO_MATCH_SCORE = 92
REVIEW_MATCH_SCORE = 85
# How far back an unmatched LEFT/JOINED can still pair into a move.
MATCH_WINDOW_DAYS = 28
# A dissolved firm's partners resettle over months, not weeks, so its
# departures stay open for matching longer.
DISSOLVED_MATCH_WINDOW_DAYS = 90


def diff_firm(
    firm_id: str, old: list[PartnerRecord], new: list[PartnerRecord]
) -> list[Event]:
    """Events for one firm between its last OK snapshot (old) and this run's (new)."""
    old_by_key = {record.person_key: record for record in old}
    new_by_key = {record.person_key: record for record in new}
    events = []
    for key in sorted(new_by_key.keys() - old_by_key.keys()):
        person = new_by_key[key]
        events.append(
            Event(
                type="JOINED",
                name=person.name,
                to_firm=firm_id,
                details=_person(person),
            )
        )
    for key in sorted(old_by_key.keys() - new_by_key.keys()):
        person = old_by_key[key]
        events.append(
            Event(
                type="LEFT",
                name=person.name,
                from_firm=firm_id,
                details=_person(person),
            )
        )
    for key in sorted(old_by_key.keys() & new_by_key.keys()):
        events.extend(_changes(firm_id, old_by_key[key], new_by_key[key]))
    return events


def _person(record: PartnerRecord) -> dict:
    """What an event remembers about a person (enough for the report and for MOVED)."""
    return {
        "person_key": record.person_key,
        "profile_url": record.profile_url,
        "title": record.title,
        "offices": record.offices,
    }


def _changes(firm_id: str, before: PartnerRecord, after: PartnerRecord) -> list[Event]:
    """OFFICE_CHANGED / TITLE_CHANGED for someone present in both snapshots."""
    events = []
    # Offices are compared as sets: the site re-ordering them isn't a change.
    if sorted(before.offices) != sorted(after.offices):
        details = {
            **_person(after),
            "old_offices": before.offices,
            "new_offices": after.offices,
        }
        events.append(
            Event(
                type="OFFICE_CHANGED",
                name=after.name,
                from_firm=firm_id,
                to_firm=firm_id,
                details=details,
            )
        )
    if before.title != after.title:
        details = {
            **_person(after),
            "old_title": before.title,
            "new_title": after.title,
        }
        events.append(
            Event(
                type="TITLE_CHANGED",
                name=after.name,
                from_firm=firm_id,
                to_firm=firm_id,
                details=details,
            )
        )
    return events


def name_score(name_a: str, name_b: str) -> float:
    """Similarity (0-100) of two names after normalisation.

    token_set_ratio so a middle name shown at one firm but not the other
    ("Michael Patrick Daly" vs "Michael Daly") doesn't block a match.
    """
    a, b = normalise_name(name_a), normalise_name(name_b)
    if not a or not b:
        return 0.0
    return fuzz.token_set_ratio(a, b)


def is_auto_match(name_a: str, name_b: str, score: float) -> bool:
    """A high score alone isn't enough: first and last names must also be identical.

    Short names score high on small differences ("Jane Doe" vs "Janet Doe" is ~94),
    so those are left for a human to review.
    """
    a, b = normalise_name(name_a).split(), normalise_name(name_b).split()
    return score >= AUTO_MATCH_SCORE and a[0] == b[0] and a[-1] == b[-1]


def is_listing_match(name_a: str, name_b: str, score: float) -> bool:
    """Strict enough to compare one departure against whole firm lists.

    Checking against every partner a firm lists (hundreds of names) turns up
    look-alikes that the usual review threshold of 85 lets through: "Chris
    Welty" vs "Christopher J. Kelly" scores 88. So the name must pass as an
    automatic move, or score 100, meaning every word of one name is in the
    other (e.g. a surname added after marriage: "Irina Tsveklova" vs
    "Irina Tsveklova Mensing").
    """
    return score >= 100 or is_auto_match(name_a, name_b, score)


def match_moves(events: list[Event], earlier: list[Event] | None = None) -> list[Event]:
    """Pair LEFT (firm A) with JOINED (firm B) for the same person.

    events: this run's events. earlier: unmatched LEFT/JOINED events from recent
    runs (already stored); they can pair with this run's events, not each other.
    Best-scoring pairs go first and each event is used at most once.
    - Auto match: one MOVED replaces this run's LEFT/JOINED. An earlier event
      stays stored as it was; the MOVED records its id as matched_event_id.
    - Close but uncertain: the LEFT and JOINED stay as facts, and a
      POSSIBLE_MOVE (needs_review) links them.
    """
    pool = events + (earlier or [])
    is_earlier = [False] * len(events) + [True] * len(earlier or [])
    used: set[int] = set()
    replaced: set[int] = set()
    links = []
    for negative_score, i, j in _move_candidates(pool, is_earlier):
        if i in used or j in used:
            continue
        used.update((i, j))
        left, joined, score = pool[i], pool[j], -negative_score
        if is_auto_match(left.name, joined.name, score):
            links.append(_link("MOVED", left, joined, score))
            replaced.update(k for k in (i, j) if not is_earlier[k])
        else:
            links.append(_link("POSSIBLE_MOVE", left, joined, score))
    remaining = [event for index, event in enumerate(events) if index not in replaced]
    return remaining + links


def _move_candidates(
    pool: list[Event], is_earlier: list[bool]
) -> list[tuple[float, int, int]]:
    """(-score, left index, joined index) for every close-enough pair, best first."""
    candidates = []
    for i, left in enumerate(pool):
        if left.type != "LEFT":
            continue
        for j, joined in enumerate(pool):
            if joined.type != "JOINED" or joined.to_firm == left.from_firm:
                continue
            if is_earlier[i] and is_earlier[j]:
                continue  # both already in the past: not this run's business
            score = name_score(left.name, joined.name)
            if score >= REVIEW_MATCH_SCORE:
                candidates.append((-score, i, j))
    return sorted(candidates)


def _link(event_type: str, left: Event, joined: Event, score: float) -> Event:
    """A MOVED or POSSIBLE_MOVE joining a LEFT and a JOINED (both sides kept in details)."""
    details = {"from": {"name": left.name, **left.details}, "to": joined.details}
    earlier_id = left.id if left.id is not None else joined.id
    if earlier_id is not None:
        details["matched_event_id"] = earlier_id
    return Event(
        type=event_type,
        name=joined.name,
        from_firm=left.from_firm,
        to_firm=joined.to_firm,
        details=details,
        confidence=round(score, 1),
        needs_review=event_type == "POSSIBLE_MOVE",
    )


def find_dual_listings(snapshots: dict[str, list[PartnerRecord]]) -> list[Event]:
    """Flag a normalised name listed at two or more firms in the same run.

    Usually someone who moved while the old firm hasn't removed their profile
    yet; occasionally two different people with the same name. Either way a
    human should look. Exact normalised-name equality only.
    """
    by_name: dict[str, list[PartnerRecord]] = {}
    for records in snapshots.values():
        for record in records:
            norm = normalise_name(record.name)
            if norm:
                by_name.setdefault(norm, []).append(record)
    flags = []
    for norm in sorted(by_name):
        people = by_name[norm]
        firms = sorted({person.firm_id for person in people})
        if len(firms) < 2:
            continue
        flags.append(
            Event(
                type="LISTED_AT_TWO_FIRMS",
                name=people[0].name,
                from_firm=firms[0],
                to_firm=firms[1],
                details={
                    "firms": firms,
                    "profile_urls": [p.profile_url for p in people],
                },
                needs_review=True,
            )
        )
    return flags


def unmatched_recent_events(conn: sqlite3.Connection, run_id: int) -> list[Event]:
    """LEFT/JOINED events still open for move matching, not already part of a MOVED.

    Open means from the last MATCH_WINDOW_DAYS, or, for a dissolved firm's
    departures, the last DISSOLVED_MATCH_WINDOW_DAYS. MOVED events are read from
    the longer window so an old departure that already moved isn't reused.
    """
    wide = store.get_recent_events(conn, run_id, DISSOLVED_MATCH_WINDOW_DAYS)
    narrow = {e.id for e in store.get_recent_events(conn, run_id, MATCH_WINDOW_DAYS)}
    matched = {
        event.details.get("matched_event_id") for event in wide if event.type == "MOVED"
    }
    return [
        event
        for event in wide
        if event.type in ("LEFT", "JOINED")
        and event.id not in matched
        and (event.id in narrow or is_dissolution(event))
    ]


def is_dissolution(event: Event) -> bool:
    """A LEFT recorded by `orbit dissolve` because the whole firm closed."""
    return event.type == "LEFT" and event.details.get("firm_dissolved") is True


def diff_run(conn: sqlite3.Connection, run_id: int) -> list[Event]:
    """All events for one run.

    Per-firm diffs for OK firms, then cross-firm move matching (this run plus
    the last 4 weeks), then recent departures found in a firm's first snapshot,
    then the listed-at-two-firms check.
    """
    events = []
    snapshots = {}
    baselines = {}
    for firm_run in store.get_firm_runs(conn, run_id):
        if firm_run["status"] != "OK":
            continue  # SUSPECT / FAILED / BLOCKED / SKIPPED: no events this run
        firm_id = firm_run["firm_id"]
        snapshots[firm_id] = store.get_observations(conn, run_id, firm_id)
        previous = store.get_last_ok_run_id(conn, firm_id, before_run_id=run_id)
        if previous is None:
            baselines[firm_id] = snapshots[firm_id]  # first OK snapshot: no events
            continue
        old = store.get_observations(conn, previous, firm_id)
        events.extend(diff_firm(firm_id, old, snapshots[firm_id]))
    earlier = unmatched_recent_events(conn, run_id)
    events = match_moves(events, earlier)
    if baselines:
        events += baseline_moves(baselines, open_departures(events, earlier))
    return events + find_dual_listings(snapshots)


def open_departures(events: list[Event], earlier: list[Event]) -> list[Event]:
    """LEFT events (this run's and recent ones) not yet paired with anyone this run."""
    paired = {
        event.details.get("matched_event_id")
        for event in events
        if event.type in ("MOVED", "POSSIBLE_MOVE")
    }
    recent = [e for e in earlier if e.type == "LEFT" and e.id not in paired]
    return [e for e in events if e.type == "LEFT"] + recent


def baseline_moves(
    baselines: dict[str, list[PartnerRecord]],
    departures: list[Event],
    marker: str = "first_snapshot",
) -> list[Event]:
    """POSSIBLE_MOVE for a departure found in another firm's current list.

    Used for a firm's first snapshot: it records no JOINED, so a partner who
    left firm A shortly before firm B was first collected would otherwise never
    pair. Also used when a firm dissolves, for partners already listed at
    another firm. We know they left A and are listed at B, but not when they
    joined B, so this is only ever flagged for review, even for an exact name
    match. Names must pass `is_listing_match`, not just the review score,
    because a whole list holds many look-alikes. `marker` is set to True in
    the flag's details so the report can say which case it is.
    """
    candidates = []
    for i, left in enumerate(departures):
        for firm_id, records in baselines.items():
            if firm_id == left.from_firm:
                continue
            for record in records:
                score = name_score(left.name, record.name)
                if is_listing_match(left.name, record.name, score):
                    candidates.append((-score, i, firm_id, record.person_key, record))
    used: set[object] = set()
    flags = []
    for negative_score, i, firm_id, person_key, record in sorted(
        candidates, key=lambda c: c[:4]
    ):
        if i in used or (firm_id, person_key) in used:
            continue  # each departure, and each person, is used once
        used.update((i, (firm_id, person_key)))
        listed = Event(
            type="JOINED", name=record.name, to_firm=firm_id, details=_person(record)
        )
        flag = _link("POSSIBLE_MOVE", departures[i], listed, -negative_score)
        flag.details[marker] = True
        flags.append(flag)
    return flags


def dissolution_events(
    firm_id: str, last_snapshot: list[PartnerRecord], dissolved_on: str
) -> list[Event]:
    """A LEFT, marked firm_dissolved, for every partner in a closed firm's last good list."""
    return [
        Event(
            type="LEFT",
            name=person.name,
            from_firm=firm_id,
            details={
                **_person(person),
                "firm_dissolved": True,
                "dissolved_on": dissolved_on,
            },
        )
        for person in last_snapshot
    ]


def diff_dissolved_firm(
    conn: sqlite3.Connection,
    run_id: int,
    firm_id: str,
    snapshot_run_id: int,
    dissolved_on: str,
) -> list[Event]:
    """Events for a firm that has closed, attached to run `run_id`.

    1. A LEFT for every partner in its last good snapshot.
    2. Those pair with recent JOINED events elsewhere by the usual rules
       (MOVED or POSSIBLE_MOVE), including this run's stored ones.
    3. Anyone still unpaired but listed at another firm in this run (by
       `is_listing_match`) is flagged POSSIBLE_MOVE (listed_elsewhere), never
       asserted.
    """
    last = store.get_observations(conn, snapshot_run_id, firm_id)
    departures = dissolution_events(firm_id, last, dissolved_on)
    this_run = [
        event
        for event in store.get_events(conn, run_id)
        if event.type in ("LEFT", "JOINED")
    ]
    events = match_moves(departures, unmatched_recent_events(conn, run_id) + this_run)
    others = {
        row["firm_id"]: store.get_observations(conn, run_id, row["firm_id"])
        for row in store.get_firm_runs(conn, run_id)
        if row["status"] == "OK" and row["firm_id"] != firm_id
    }
    unpaired = unpaired_departures(events)
    return events + baseline_moves(others, unpaired, marker="listed_elsewhere")


def unpaired_departures(events: list[Event]) -> list[Event]:
    """LEFT events that no MOVED or POSSIBLE_MOVE in `events` links to."""
    paired = {
        event.details.get("from", {}).get("name")
        for event in events
        if event.type in ("MOVED", "POSSIBLE_MOVE")
    }
    return [e for e in events if e.type == "LEFT" and e.name not in paired]


def diff_confirmed_firm(
    conn: sqlite3.Connection, run_id: int, firm_id: str
) -> list[Event]:
    """Events for ONE firm whose SUSPECT drop a person has confirmed as real.

    The same steps as diff_run, limited to this firm: the run's other firms
    already have their events stored, so diffing the whole run again would
    record them twice. This run's stored events count as "earlier" for move
    matching, so a departure here can still pair with a join elsewhere.
    """
    previous = store.get_last_ok_run_id(conn, firm_id, before_run_id=run_id)
    if previous is None:
        return []  # nothing to compare with: the confirmed run is a baseline
    new = store.get_observations(conn, run_id, firm_id)
    events = diff_firm(firm_id, store.get_observations(conn, previous, firm_id), new)
    # Recent runs only cover runs *before* this one, so add this run's own stored
    # LEFT/JOINED (a pair inside one run was already replaced by its MOVED).
    this_run = [
        event
        for event in store.get_events(conn, run_id)
        if event.type in ("LEFT", "JOINED")
    ]
    events = match_moves(events, unmatched_recent_events(conn, run_id) + this_run)
    snapshots = {
        row["firm_id"]: store.get_observations(conn, run_id, row["firm_id"])
        for row in store.get_firm_runs(conn, run_id)
        if row["status"] == "OK"
    }
    # Only flags that involve this firm: the others were raised when the run was made.
    flags = [
        flag
        for flag in find_dual_listings(snapshots)
        if firm_id in flag.details["firms"]
    ]
    return events + flags
