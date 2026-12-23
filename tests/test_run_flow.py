"""End-to-end run scenarios on a temporary database (no network, fictional people).

Each test plays a few weekly runs through the same steps `orbit run` uses after
fetching: save_snapshot (partner filter, health check, store) and
record_events (diff against last OK run, cross-firm moves).
"""

import pytest

from orbit import store
from orbit.cli import (
    ConfirmDropError,
    DissolveError,
    confirm_drop,
    dissolve_firm,
    record_events,
    save_snapshot,
)
from orbit.models import FirmConfig, PartnerRecord


@pytest.fixture
def conn(tmp_path):
    connection = store.connect(tmp_path / "orbit-test.db")
    yield connection
    connection.close()


def partner(firm, name, title="Partner"):
    key = name.lower().replace(" ", "-")
    return PartnerRecord(
        name=name,
        firm_id=firm,
        title=title,
        offices=["New York"],
        profile_url=f"https://{firm}.test/people/{key}",
        person_key=key,
    )


def staff_name(firm, i):
    """A fictional name unique across firms once normalised, e.g. 'Ab Firma'.

    Letters only: the name normaliser drops digits and single-letter initials.
    """
    letters = "abcdefghijklmnopqrstuvwxyz"
    code = letters[i // 26] + letters[i % 26]
    return f"{code.title()} {firm.replace('-', '').title()}"


def staff(firm, count):
    """count fictional partners at a firm (the same people in every run)."""
    return [partner(firm, staff_name(firm, i)) for i in range(1, count + 1)]


def play_run(conn, snapshots, date=None):
    """One run: save each firm's snapshot, then diff. Returns (statuses, events).

    date (e.g. "2026-10-01") sets the run's start time, for the 4-week window.
    """
    run_id = store.create_run(conn)
    if date:
        conn.execute(
            "UPDATE runs SET started_at = ? WHERE id = ?",
            (f"{date}T09:00:00+00:00", run_id),
        )
    statuses = {
        firm: save_snapshot(conn, run_id, firm, records).status
        for firm, records in snapshots.items()
    }
    return statuses, record_events(conn, run_id)


def test_first_run_is_a_baseline_with_no_events(conn):
    statuses, events = play_run(
        conn, {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5)}
    )
    assert statuses == {"firm-a": "OK", "firm-b": "OK"}
    assert events == []


def test_cross_firm_move_is_one_moved_event(conn):
    # Like Iliana Karaoglan: leaves firm A, appears at firm B the same week.
    mover = partner("firm-a", "Ilona Fictional")
    play_run(
        conn, {"firm-a": staff("firm-a", 5) + [mover], "firm-b": staff("firm-b", 5)}
    )

    arrived = partner("firm-b", "Ilona Fictional")
    _, events = play_run(
        conn, {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5) + [arrived]}
    )

    assert [e.type for e in events] == ["MOVED"]
    move = events[0]
    assert (move.name, move.from_firm, move.to_firm) == (
        "Ilona Fictional",
        "firm-a",
        "firm-b",
    )
    assert move.needs_review is False
    # Stored in the events table (read back with a database id, otherwise identical).
    stored = store.get_events(conn, 2)
    assert [e.model_copy(update={"id": None}) for e in stored] == events


def test_collapse_to_suspect_produces_no_events(conn):
    play_run(conn, {"firm-a": staff("firm-a", 90)})
    statuses, events = play_run(conn, {"firm-a": staff("firm-a", 10)})
    assert statuses == {"firm-a": "SUSPECT"}
    assert events == []  # not 80 fake departures


def test_after_suspect_run_diff_uses_last_ok_snapshot(conn):
    play_run(conn, {"firm-a": staff("firm-a", 90)})
    play_run(conn, {"firm-a": staff("firm-a", 10)})  # broken scrape: SUSPECT
    newcomer = partner("firm-a", "Jordan Fictional")
    statuses, events = play_run(conn, {"firm-a": staff("firm-a", 90) + [newcomer]})
    # Compared with run 1 (last OK), not run 2: only the real joiner shows.
    assert statuses == {"firm-a": "OK"}
    assert [(e.type, e.name) for e in events] == [("JOINED", "Jordan Fictional")]


def test_suspect_firm_does_not_feed_moves(conn):
    play_run(conn, {"firm-a": staff("firm-a", 10), "firm-b": staff("firm-b", 5)})
    # firm-a collapses (SUSPECT), and firm-b gains someone with a firm-a name.
    _, events = play_run(
        conn,
        {
            "firm-a": staff("firm-a", 2),
            "firm-b": staff("firm-b", 5) + [partner("firm-b", staff_name("firm-a", 3))],
        },
    )
    assert [e.type for e in events] == ["JOINED"]


def test_non_partners_are_filtered_before_counting(conn):
    records = staff("firm-a", 4) + [
        partner("firm-a", "John Sample", title="Of Counsel")
    ]
    statuses, _ = play_run(conn, {"firm-a": records})
    assert store.get_firm_runs(conn, 1)[0]["partner_count"] == 4
    assert statuses == {"firm-a": "OK"}


def test_normalised_names_are_stored(conn):
    play_run(conn, {"firm-a": [partner("firm-a", "Dr. William J. Smith Jr.")]})
    row = conn.execute("SELECT full_name, name_norm FROM observations").fetchone()
    assert tuple(row) == ("Dr. William J. Smith Jr.", "william smith")


# --- Moves spread over several weeks -----------------------------------------


def move_over_two_runs(conn, second_date):
    """Ilona leaves firm A on 8 Oct; she appears at firm B on second_date."""
    mover = partner("firm-a", "Ilona Fictional")
    a, b = staff("firm-a", 5), staff("firm-b", 5)
    play_run(conn, {"firm-a": a + [mover], "firm-b": b}, date="2026-10-01")
    _, week_2 = play_run(conn, {"firm-a": a, "firm-b": b}, date="2026-10-08")
    arrived = partner("firm-b", "Ilona Fictional")
    _, later = play_run(conn, {"firm-a": a, "firm-b": b + [arrived]}, date=second_date)
    return week_2, later


def test_move_spread_over_weeks_within_window_is_moved(conn):
    week_2, later = move_over_two_runs(conn, second_date="2026-10-22")
    assert [e.type for e in week_2] == ["LEFT"]  # on its own, a departure
    (move,) = later  # two weeks later she appears at firm B
    assert move.type == "MOVED"
    assert (move.from_firm, move.to_firm) == ("firm-a", "firm-b")
    left_id = store.get_events(conn, 2)[0].id
    assert move.details["matched_event_id"] == left_id


def test_move_outside_window_stays_left_and_joined(conn):
    _, later = move_over_two_runs(conn, second_date="2026-11-19")  # 6 weeks later
    assert [e.type for e in later] == ["JOINED"]


def test_matched_earlier_event_is_not_reused(conn):
    move_over_two_runs(conn, second_date="2026-10-15")
    # A week later someone with the same name joins firm C: the old LEFT is taken.
    a, b = (
        staff("firm-a", 5),
        staff("firm-b", 5) + [partner("firm-b", "Ilona Fictional")],
    )
    play_run(
        conn,
        {"firm-a": a, "firm-b": b, "firm-c": staff("firm-c", 5)},
        date="2026-10-22",
    )
    snapshots = {
        "firm-a": a,
        "firm-b": b,
        "firm-c": staff("firm-c", 5) + [partner("firm-c", "Ilona Fictional")],
    }
    _, events = play_run(conn, snapshots, date="2026-10-29")
    assert sorted(e.type for e in events) == ["JOINED", "LISTED_AT_TWO_FIRMS"]


# --- Listed at two firms -------------------------------------------------------


def test_person_listed_at_two_firms_in_same_run_is_flagged(conn):
    a, b = staff("firm-a", 5), staff("firm-b", 5)
    play_run(conn, {"firm-a": a + [partner("firm-a", "Ilona Fictional")], "firm-b": b})
    # Firm B lists her; firm A hasn't removed her profile yet.
    snapshots = {
        "firm-a": a + [partner("firm-a", "Ilona Fictional")],
        "firm-b": b + [partner("firm-b", "Ilona Fictional")],
    }
    _, events = play_run(conn, snapshots)
    assert sorted(e.type for e in events) == ["JOINED", "LISTED_AT_TWO_FIRMS"]
    flag = next(e for e in events if e.type == "LISTED_AT_TWO_FIRMS")
    assert flag.needs_review is True
    assert flag.details["firms"] == ["firm-a", "firm-b"]


# --- confirm-drop: a person confirms a SUSPECT drop is real ------------------


def test_confirm_drop_records_the_departures_once(conn):
    # Like Weil winding down: a real drop of more than 30% is first held back.
    play_run(conn, {"firm-a": staff("firm-a", 10), "firm-b": staff("firm-b", 5)})
    statuses, events = play_run(
        conn, {"firm-a": staff("firm-a", 6), "firm-b": staff("firm-b", 5)}
    )
    assert statuses["firm-a"] == "SUSPECT" and events == []

    run_id, events = confirm_drop(conn, "firm-a", confirmed_on="2026-12-23")

    assert run_id == 2
    assert sorted(e.type for e in events) == ["LEFT"] * 4
    assert {e.from_firm for e in events} == {"firm-a"}
    row = store.get_latest_firm_run(conn, "firm-a")
    assert row["status"] == "OK"
    assert row["message"].startswith("Drop confirmed by a person on 2026-12-23 (was:")
    assert len(store.get_events(conn, run_id)) == 4  # stored, and only once


def test_confirm_drop_leaves_other_firms_events_alone(conn):
    play_run(conn, {"firm-a": staff("firm-a", 10), "firm-b": staff("firm-b", 5)})
    newcomer = partner("firm-b", "Noor Placeholder")
    play_run(
        conn, {"firm-a": staff("firm-a", 6), "firm-b": staff("firm-b", 5) + [newcomer]}
    )
    assert [e.type for e in store.get_events(conn, 2)] == ["JOINED"]

    confirm_drop(conn, "firm-a")

    types = sorted(e.type for e in store.get_events(conn, 2))
    assert types == ["JOINED"] + ["LEFT"] * 4  # firm-b's JOINED not repeated


def test_confirmed_departure_pairs_with_a_join_elsewhere(conn):
    mover = partner("firm-a", "Ilona Fictional")
    play_run(
        conn, {"firm-a": staff("firm-a", 9) + [mover], "firm-b": staff("firm-b", 5)}
    )
    arrived = partner("firm-b", "Ilona Fictional")
    play_run(
        conn, {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5) + [arrived]}
    )

    _, events = confirm_drop(conn, "firm-a")

    moved = [e for e in events if e.type == "MOVED"]
    assert len(moved) == 1
    assert (moved[0].from_firm, moved[0].to_firm) == ("firm-a", "firm-b")
    # The JOINED stored earlier in this run is replaced, so she appears once.
    stored = sorted(e.type for e in store.get_events(conn, 2))
    assert stored == ["LEFT"] * 4 + ["MOVED"]


def test_next_run_diffs_against_the_confirmed_snapshot(conn):
    play_run(conn, {"firm-a": staff("firm-a", 10)})
    play_run(conn, {"firm-a": staff("firm-a", 6)})
    confirm_drop(conn, "firm-a")
    statuses, events = play_run(conn, {"firm-a": staff("firm-a", 6)})
    assert statuses["firm-a"] == "OK" and events == []


def test_confirm_drop_refuses_when_latest_run_is_not_suspect(conn):
    play_run(conn, {"firm-a": staff("firm-a", 10)})
    with pytest.raises(ConfirmDropError):
        confirm_drop(conn, "firm-a")


def test_confirm_drop_refuses_an_older_suspect_run(conn):
    # After a SUSPECT run, a later OK run has already been diffed: too late to confirm.
    play_run(conn, {"firm-a": staff("firm-a", 10)})
    play_run(conn, {"firm-a": staff("firm-a", 6)})
    play_run(conn, {"firm-a": staff("firm-a", 10)})
    with pytest.raises(ConfirmDropError):
        confirm_drop(conn, "firm-a")


def test_confirm_drop_refuses_an_unknown_firm(conn):
    with pytest.raises(ConfirmDropError):
        confirm_drop(conn, "no-such-firm")


# --- Baseline move matching: departures found in a firm's first snapshot -----


def test_departure_found_in_new_firms_first_snapshot_is_a_possible_move(conn):
    # Like Luke Laumann: leaves Weil, then Paul Weiss is collected for the first time.
    mover = partner("firm-a", "Lukas Fictional")
    play_run(conn, {"firm-a": staff("firm-a", 5) + [mover]}, date="2026-12-01")
    play_run(conn, {"firm-a": staff("firm-a", 5)}, date="2026-12-08")
    arrived = partner("firm-b", "Lukas Fictional")
    _, events = play_run(
        conn,
        {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5) + [arrived]},
        date="2026-12-15",
    )
    assert [e.type for e in events] == ["POSSIBLE_MOVE"]
    flag = events[0]
    assert (flag.from_firm, flag.to_firm) == ("firm-a", "firm-b")
    assert flag.needs_review and flag.details["first_snapshot"] is True


def test_same_run_departure_pairs_with_first_snapshot(conn):
    mover = partner("firm-a", "Lukas Fictional")
    play_run(conn, {"firm-a": staff("firm-a", 5) + [mover]})
    arrived = partner("firm-b", "Lukas Fictional")
    _, events = play_run(
        conn, {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5) + [arrived]}
    )
    assert sorted(e.type for e in events) == ["LEFT", "POSSIBLE_MOVE"]


def test_old_departure_outside_window_is_not_matched(conn):
    mover = partner("firm-a", "Lukas Fictional")
    play_run(conn, {"firm-a": staff("firm-a", 5) + [mover]}, date="2026-10-01")
    play_run(conn, {"firm-a": staff("firm-a", 5)}, date="2026-10-08")
    arrived = partner("firm-b", "Lukas Fictional")
    _, events = play_run(
        conn,
        {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5) + [arrived]},
        date="2026-12-15",
    )
    assert events == []


def test_departure_already_moved_is_not_reused(conn):
    mover = partner("firm-a", "Lukas Fictional")
    play_run(
        conn, {"firm-a": staff("firm-a", 5) + [mover], "firm-b": staff("firm-b", 5)}
    )
    # He shows up at firm-b (a MOVED) and also in firm-c's first snapshot.
    _, events = play_run(
        conn,
        {
            "firm-a": staff("firm-a", 5),
            "firm-b": staff("firm-b", 5) + [partner("firm-b", "Lukas Fictional")],
            "firm-c": staff("firm-c", 5) + [partner("firm-c", "Lukas Fictional")],
        },
    )
    types = sorted(e.type for e in events)
    assert "POSSIBLE_MOVE" not in types
    assert "MOVED" in types


def test_firm_that_is_not_new_gets_no_baseline_flags(conn):
    play_run(conn, {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5)})
    mover = partner("firm-a", "Lukas Fictional")
    play_run(
        conn, {"firm-a": staff("firm-a", 5) + [mover], "firm-b": staff("firm-b", 5)}
    )
    _, events = play_run(
        conn, {"firm-a": staff("firm-a", 5), "firm-b": staff("firm-b", 5)}
    )
    assert [e.type for e in events] == ["LEFT"]


# --- Dissolved firms: `orbit dissolve` ----------------------------------------


def dissolved(firm_id, on="2027-01-01"):
    """firm_id's config entry once a person has marked it DISSOLVED."""
    return FirmConfig(
        id=firm_id,
        name=firm_id,
        status="DISSOLVED",
        reason="Partners voted to dissolve the firm.",
        dissolved_on=on,
    )


def test_dissolve_records_every_remaining_partner_as_left(conn):
    play_run(conn, {"alpha": staff("alpha", 4), "omega": staff("omega", 5)})

    run_id, events = dissolve_firm(conn, dissolved("alpha"))

    assert run_id == 1
    assert [e.type for e in events] == ["LEFT"] * 4
    assert all(e.details["firm_dissolved"] is True for e in events)
    assert events[0].details["dissolved_on"] == "2027-01-01"
    assert len(store.get_events(conn, run_id)) == 4


def test_dissolve_refuses_a_firm_not_dissolved_in_config(conn):
    play_run(conn, {"alpha": staff("alpha", 4)})
    active = FirmConfig(id="alpha", name="alpha", status="ACTIVE", enabled=True)
    with pytest.raises(DissolveError):
        dissolve_firm(conn, active)


def test_dissolve_refuses_a_firm_with_no_snapshot(conn):
    play_run(conn, {"omega": staff("omega", 4)})
    with pytest.raises(DissolveError):
        dissolve_firm(conn, dissolved("alpha"))


def test_dissolve_runs_only_once(conn):
    play_run(conn, {"alpha": staff("alpha", 4)})
    dissolve_firm(conn, dissolved("alpha"))
    with pytest.raises(DissolveError):
        dissolve_firm(conn, dissolved("alpha"))


def test_partner_listed_elsewhere_when_firm_dissolves_is_a_possible_move(conn):
    # Like Douglas P. Warner: still on Weil's list, already on Paul Weiss's.
    both = [partner("alpha", "Dorian Fictional")]
    play_run(
        conn,
        {
            "alpha": staff("alpha", 4) + both,
            "omega": staff("omega", 5) + [partner("omega", "Dorian Fictional")],
        },
    )

    _, events = dissolve_firm(conn, dissolved("alpha"))

    flags = [e for e in events if e.type == "POSSIBLE_MOVE"]
    assert len(flags) == 1
    assert (flags[0].from_firm, flags[0].to_firm) == ("alpha", "omega")
    assert flags[0].needs_review and flags[0].details["listed_elsewhere"] is True


def test_dissolved_departure_pairs_with_a_later_join_within_90_days(conn):
    play_run(
        conn,
        {"alpha": staff("alpha", 4) + [partner("alpha", "Ilona Fictional")]},
        date="2027-01-02",
    )
    dissolve_firm(conn, dissolved("alpha"))
    play_run(conn, {"omega": staff("omega", 5)}, date="2027-01-09")
    arrived = staff("omega", 5) + [partner("omega", "Ilona Fictional")]

    _, events = play_run(conn, {"omega": arrived}, date="2027-03-01")  # 58 days on

    moved = [e for e in events if e.type == "MOVED"]
    assert len(moved) == 1 and moved[0].from_firm == "alpha"


def test_dissolved_departure_is_not_matched_after_90_days(conn):
    play_run(
        conn,
        {"alpha": staff("alpha", 4) + [partner("alpha", "Ilona Fictional")]},
        date="2027-01-02",
    )
    dissolve_firm(conn, dissolved("alpha"))
    play_run(conn, {"omega": staff("omega", 5)}, date="2027-01-09")
    arrived = staff("omega", 5) + [partner("omega", "Ilona Fictional")]

    _, events = play_run(conn, {"omega": arrived}, date="2027-05-01")

    assert [e.type for e in events] == ["JOINED"]


def test_ordinary_departure_still_uses_the_28_day_window(conn):
    play_run(
        conn,
        {"alpha": staff("alpha", 5) + [partner("alpha", "Ilona Fictional")]},
        date="2027-01-02",
    )
    play_run(conn, {"alpha": staff("alpha", 5)}, date="2027-01-09")  # LEFT here
    play_run(conn, {"omega": staff("omega", 5)}, date="2027-01-10")
    arrived = staff("omega", 5) + [partner("omega", "Ilona Fictional")]

    _, events = play_run(conn, {"omega": arrived}, date="2027-03-01")

    assert [e.type for e in events] == ["JOINED"]


def test_look_alike_name_elsewhere_is_not_flagged_when_firm_dissolves(conn):
    # From the Weil rehearsal: "Chris Welty" vs "Christopher J. Kelly" scored 88.
    play_run(
        conn,
        {
            "alpha": staff("alpha", 4) + [partner("alpha", "Chris Welty")],
            "omega": staff("omega", 5) + [partner("omega", "Christopher J. Kelly")],
        },
    )

    _, events = dissolve_firm(conn, dissolved("alpha"))

    assert [e for e in events if e.type == "POSSIBLE_MOVE"] == []


def test_look_alike_name_in_first_snapshot_is_not_flagged(conn):
    play_run(conn, {"alpha": staff("alpha", 5) + [partner("alpha", "Chris Welty")]})
    play_run(conn, {"alpha": staff("alpha", 5)})
    look_alike = partner("omega", "Christopher J. Kelly")
    _, events = play_run(
        conn, {"alpha": staff("alpha", 5), "omega": staff("omega", 5) + [look_alike]}
    )
    assert events == []


def test_added_surname_in_first_snapshot_is_still_flagged(conn):
    # Like Irina Tsveklova, listed at Latham as "Irina Tsveklova Mensing".
    play_run(conn, {"alpha": staff("alpha", 5) + [partner("alpha", "Irma Fictional")]})
    play_run(conn, {"alpha": staff("alpha", 5)})
    renamed = partner("omega", "Irma Fictional Placeholder")
    _, events = play_run(
        conn, {"alpha": staff("alpha", 5), "omega": staff("omega", 5) + [renamed]}
    )
    assert [e.type for e in events] == ["POSSIBLE_MOVE"]
