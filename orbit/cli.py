"""Command-line entry point: `orbit run`, `report`, `confirm-drop`, `dissolve` and `demo`.

`orbit run` loads the config, starts a run, and for every enabled firm:
fetch (adapter) -> keep partners only -> health check -> store the snapshot.
Then it diffs every OK firm against its last OK snapshot, pairs cross-firm
moves, stores the resulting events, and writes reports/latest.html.

`orbit report` re-renders the report from the database without fetching.
`orbit confirm-drop <firm>` is for a person who has checked that a SUSPECT
firm's drop is real (e.g. a firm winding down): it marks that run OK, records
the firm's changes, and rewrites the report.
`orbit dissolve <firm>` is for a firm that has closed (status DISSOLVED in
firms.yaml): it records every partner in its last good list as having left,
pairs them with moves to other firms, and rewrites the report.
`orbit demo` builds reports/demo-week1.html and demo-week2.html from fictional
data in a throwaway database.
"""

import logging
import sqlite3
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

import typer

from orbit import diff, news, store
from orbit.adapters import ADAPTERS
from orbit.adapters.base import AdapterError
from orbit.fetch import FetchBlocked, Fetcher, FetchFailed
from orbit.health import check_health
from orbit.models import Event, FirmConfig, PartnerRecord, load_config
from orbit.normalise import filter_partners, normalise_name
from orbit.report import write_report

logger = logging.getLogger(__name__)

DEFAULT_CONFIG = Path("config/firms.yaml")
DEFAULT_DB = Path("data/orbit.db")
DEFAULT_REPORT = Path("reports/latest.html")
DEFAULT_DEMO_DIR = Path("reports")

app = typer.Typer(
    help="Orbit: track Corporate/M&A partners and what changed.", no_args_is_help=True
)


class FirmOutcome(NamedTuple):
    """What happened to one firm in one run (mirrors a firm_runs row)."""

    status: str  # OK | SUSPECT | FAILED | BLOCKED | SKIPPED
    partner_count: int
    message: str


@app.callback()
def main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show debug logs."),
) -> None:
    """Orbit partner market tracker."""
    # A callback keeps `run` as a named subcommand even while it's the only one.
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.command()
def run(
    config: Path = typer.Option(DEFAULT_CONFIG, help="Path to firms.yaml."),
    db: Path = typer.Option(DEFAULT_DB, help="Path to the SQLite database."),
    output: Path = typer.Option(DEFAULT_REPORT, help="Where to write the HTML report."),
) -> None:
    """Run one collection cycle over every enabled firm, then write the report."""
    orbit_config = load_config(config)
    enabled = orbit_config.enabled_firms()
    conn = store.connect(db)
    try:
        store.upsert_firms(conn, orbit_config.firms)
        run_id = store.create_run(conn)
        conn.commit()
        typer.echo(f"Run {run_id}: {len(enabled)} enabled firm(s)")
        with Fetcher(orbit_config.user_agent, run_id) as fetcher:
            for firm in enabled:
                outcome = collect_firm(conn, fetcher, firm, run_id)
                line = (
                    f"  - {firm.id}: {outcome.status}, {outcome.partner_count} partners"
                )
                typer.echo(f"{line} ({outcome.message})" if outcome.message else line)
            for line in collect_news(conn, fetcher, orbit_config.firms, run_id):
                typer.echo(line)
        events = record_events(conn, run_id)
        store.finish_run(conn, run_id)
        conn.commit()
        write_report(conn, orbit_config, output)
    finally:
        conn.close()
    typer.echo(describe_events(events))
    typer.echo(f"Run {run_id} saved to {db}; report written to {output}")


@app.command()
def report(
    config: Path = typer.Option(DEFAULT_CONFIG, help="Path to firms.yaml."),
    db: Path = typer.Option(DEFAULT_DB, help="Path to the SQLite database."),
    output: Path = typer.Option(DEFAULT_REPORT, help="Where to write the HTML report."),
) -> None:
    """Re-render the report for the latest run, without fetching anything."""
    orbit_config = load_config(config)
    conn = store.connect(db)
    try:
        write_report(conn, orbit_config, output)
    finally:
        conn.close()
    typer.echo(f"Report written to {output}")


@app.command("confirm-drop")
def confirm_drop_command(
    firm_id: str = typer.Argument(..., help="Firm id from firms.yaml, e.g. weil."),
    config: Path = typer.Option(DEFAULT_CONFIG, help="Path to firms.yaml."),
    db: Path = typer.Option(DEFAULT_DB, help="Path to the SQLite database."),
    output: Path = typer.Option(DEFAULT_REPORT, help="Where to write the HTML report."),
) -> None:
    """Confirm that a SUSPECT firm's drop is real, record its changes, rewrite the report."""
    orbit_config = load_config(config)
    conn = store.connect(db)
    try:
        run_id, events = confirm_drop(conn, firm_id)
        write_report(conn, orbit_config, output)
    except ConfirmDropError as error:
        typer.echo(f"Not confirmed: {error}", err=True)
        raise typer.Exit(code=1) from error
    finally:
        conn.close()
    typer.echo(f"{firm_id}: drop in run {run_id} confirmed as real")
    typer.echo(describe_events(events))
    typer.echo(f"Report written to {output}")


@app.command("dissolve")
def dissolve_command(
    firm_id: str = typer.Argument(..., help="Firm id from firms.yaml, e.g. weil."),
    config: Path = typer.Option(DEFAULT_CONFIG, help="Path to firms.yaml."),
    db: Path = typer.Option(DEFAULT_DB, help="Path to the SQLite database."),
    output: Path = typer.Option(DEFAULT_REPORT, help="Where to write the HTML report."),
) -> None:
    """Record that a firm has closed: its partners left, and where they went."""
    orbit_config = load_config(config)
    firm = next((f for f in orbit_config.firms if f.id == firm_id), None)
    if firm is None:
        typer.echo(f"Not dissolved: no firm {firm_id!r} in {config}", err=True)
        raise typer.Exit(code=1)
    conn = store.connect(db)
    try:
        run_id, events = dissolve_firm(conn, firm)
        write_report(conn, orbit_config, output)
    except DissolveError as error:
        typer.echo(f"Not dissolved: {error}", err=True)
        raise typer.Exit(code=1) from error
    finally:
        conn.close()
    typer.echo(f"{firm_id}: closure recorded on run {run_id}")
    typer.echo(describe_events(events))
    typer.echo(f"Report written to {output}")


@app.command()
def demo(
    output_dir: Path = typer.Option(
        DEFAULT_DEMO_DIR, help="Folder for the demo reports (one per week)."
    ),
) -> None:
    """Build one report per fictional week (never touches the real database)."""
    # Imported here, not at the top: orbit.demo reuses this module's pipeline functions.
    from orbit.demo import run_demo

    for path in run_demo(output_dir):
        typer.echo(f"Demo report (fictional data) written to {path}")


def collect_firm(
    conn: sqlite3.Connection, fetcher: Fetcher, firm: FirmConfig, run_id: int
) -> FirmOutcome:
    """Fetch one firm's records and hand them to save_snapshot; record failures as statuses.

    Each firm is committed on its own, so one firm failing never loses another's data.
    """
    adapter_class = ADAPTERS.get(firm.id)
    if adapter_class is None:
        outcome = FirmOutcome("SKIPPED", 0, "no adapter registered")
    else:
        try:
            records = adapter_class(firm, fetcher).fetch_partners()
            return save_snapshot(conn, run_id, firm.id, records)
        except FetchBlocked as error:
            outcome = FirmOutcome("BLOCKED", 0, str(error))
        except (FetchFailed, AdapterError) as error:
            outcome = FirmOutcome("FAILED", 0, str(error))
        except Exception as error:
            # A bug in one adapter must not stop the other firms from being collected.
            logger.exception("Unexpected error in the %s adapter", firm.id)
            outcome = FirmOutcome("FAILED", 0, f"unexpected error: {error!r}")
    store.record_firm_run(
        conn, run_id, firm.id, outcome.status, outcome.partner_count, outcome.message
    )
    conn.commit()
    return outcome


def collect_news(
    conn: sqlite3.Connection, fetcher: Fetcher, firms: list[FirmConfig], run_id: int
) -> list[str]:
    """Read each firm's news sitemaps and store new hire announcements.

    Returns one line per firm for the console. News is extra: a failure is
    logged and reported here, but never changes the firm's health status.
    """
    since = date.today() - timedelta(days=news.NEWS_WINDOW_DAYS)
    lines = []
    for firm in firms:
        if firm.news is None:
            continue
        try:
            found = news.collect_announcements(fetcher, firm, since)
        except Exception as error:
            # News is extra: whatever goes wrong, the run and its events must still finish.
            logger.exception("News for %s not collected", firm.id)
            lines.append(f"  - {firm.id} news: not collected ({error})")
            continue
        new = store.save_announcements(conn, run_id, found)
        conn.commit()
        lines.append(f"  - {firm.id} news: {len(found)} hire announcements, {new} new")
    return lines


def save_snapshot(
    conn: sqlite3.Connection, run_id: int, firm_id: str, records: list[PartnerRecord]
) -> FirmOutcome:
    """Keep partners only, health-check the count, then store the snapshot and status.

    A SUSPECT snapshot is stored too (useful when investigating), but only OK
    snapshots are ever diffed, so it can't produce events.
    """
    partners = filter_partners(records)
    last_ok_count = store.get_last_ok_partner_count(conn, firm_id, before_run_id=run_id)
    status, message = check_health(len(partners), last_ok_count)
    store.save_observations(
        conn, run_id, partners, [normalise_name(p.name) for p in partners]
    )
    store.record_firm_run(conn, run_id, firm_id, status, len(partners), message)
    conn.commit()
    return FirmOutcome(status, len(partners), message)


def record_events(conn: sqlite3.Connection, run_id: int) -> list[Event]:
    """Diff this run against each firm's last OK run and store the events."""
    events = diff.diff_run(conn, run_id)
    store.save_events(conn, run_id, events)
    conn.commit()
    return events


class ConfirmDropError(Exception):
    """confirm-drop refused: there's no SUSPECT latest run to confirm for that firm."""


def confirm_drop(
    conn: sqlite3.Connection, firm_id: str, confirmed_on: str | None = None
) -> tuple[int, list[Event]]:
    """Mark a firm's latest SUSPECT run as OK (a person checked the drop) and record its events.

    Only the firm's latest run can be confirmed: a later OK run has already
    been diffed against the older snapshot, so confirming an earlier one would
    record the same departures twice. Returns (run_id, the events recorded).
    """
    latest = store.get_latest_firm_run(conn, firm_id)
    if latest is None:
        raise ConfirmDropError(f"no runs recorded for {firm_id!r}")
    if latest["status"] != "SUSPECT":
        raise ConfirmDropError(
            f"{firm_id}'s latest run ({latest['run_id']}) is {latest['status']}, not SUSPECT"
        )
    run_id = latest["run_id"]
    day = confirmed_on or date.today().isoformat()
    message = f"Drop confirmed by a person on {day} (was: {latest['message']})"
    store.record_firm_run(conn, run_id, firm_id, "OK", latest["partner_count"], message)
    events = diff.diff_confirmed_firm(conn, run_id, firm_id)
    save_replacing(conn, run_id, events)
    return run_id, events


def save_replacing(conn: sqlite3.Connection, run_id: int, events: list[Event]) -> None:
    """Save events added to an existing run, replacing what a new MOVED supersedes.

    A MOVED that pairs with an event stored in this same run replaces it, as a
    pair found during the run itself would have; otherwise the report would
    show that person twice (e.g. JOINED and MOVED).
    """
    this_run_ids = {event.id for event in store.get_events(conn, run_id)}
    replaced = {
        event.details["matched_event_id"]
        for event in events
        if event.type == "MOVED"
        and event.details.get("matched_event_id") in this_run_ids
    }
    store.delete_events(conn, replaced)
    store.save_events(conn, run_id, events)
    conn.commit()


class DissolveError(Exception):
    """dissolve refused: the firm isn't DISSOLVED in config, has no list, or is done."""


def dissolve_firm(
    conn: sqlite3.Connection, firm: FirmConfig
) -> tuple[int, list[Event]]:
    """Record a closed firm's remaining partners as departures, once, on the latest run.

    The firm must already be DISSOLVED in firms.yaml, so this can't be run on a
    live firm by mistake. Returns (run_id, the events recorded).
    """
    if firm.status != "DISSOLVED" or firm.dissolved_on is None:
        raise DissolveError(
            f"{firm.id} is {firm.status} in firms.yaml: set status DISSOLVED, "
            "dissolved_on and a reason first"
        )
    if store.has_dissolution_events(conn, firm.id):
        raise DissolveError(f"{firm.id}'s closure has already been recorded")
    run_id = store.get_latest_run_id(conn)
    snapshot_run = (
        None
        if run_id is None
        else store.get_last_ok_run_id(conn, firm.id, before_run_id=run_id + 1)
    )
    if run_id is None or snapshot_run is None:
        raise DissolveError(f"{firm.id} has no OK snapshot to close")
    events = diff.diff_dissolved_firm(
        conn, run_id, firm.id, snapshot_run, firm.dissolved_on.isoformat()
    )
    save_replacing(conn, run_id, events)
    return run_id, events


def describe_events(events: list[Event]) -> str:
    """One line summarising the run's events, e.g. 'Events: 3 (JOINED 2, MOVED 1)'."""
    if not events:
        return "Events: none"
    counts = Counter(event.type for event in events)
    summary = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
    flagged = sum(1 for event in events if event.needs_review)
    review = f"; {flagged} need review" if flagged else ""
    return f"Events: {len(events)} ({summary}{review})"
