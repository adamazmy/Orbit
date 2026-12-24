# Orbit code guide

A plain-English walkthrough of the code, for someone reading it for the first
time. It is updated at the end of every build step. The README explains *why*
Orbit is built the way it is; this guide explains *how* the code does it.

Status: **report and demo (step 3), plus Milbank, Sullivan & Cromwell, Paul
Weiss, Kirkland, King & Spalding, Latham and Skadden**. `orbit run` fetches
Cravath, Weil, Milbank, Sullivan & Cromwell, Paul Weiss, Kirkland, King &
Spalding, Latham and Skadden, keeps partners only, health-checks each firm, stores the snapshot, diffs each
OK firm against its last OK snapshot, pairs cross-firm moves, stores the
events and writes `reports/latest.html`. `orbit demo` shows the same report
built from fictional data.

Commands:
- `orbit run`: collect, diff, then write `reports/latest.html`.
- `orbit report`: re-render `reports/latest.html` from the database, with no
  network.
- `orbit confirm-drop <firm>`: a person has checked that a SUSPECT firm's drop
  is real; mark that run OK, record the firm's changes, rewrite the report.
- `orbit dissolve <firm>`: a firm marked DISSOLVED in `firms.yaml` has closed;
  record its remaining partners as departures, link them to moves, rewrite
  the report.
- `orbit demo`: write `reports/demo-week1.html` and `reports/demo-week2.html`
  from fictional data in a throwaway database, one report per week.

## Run flow

What `orbit run` does today:

1. Load and validate `config/firms.yaml` (`models.load_config`).
2. Open `data/orbit.db`, creating the file and tables if needed (`store.connect`).
3. Copy the firm list into the `firms` table (`store.upsert_firms`).
4. Create a row in `runs` (`store.create_run`).
5. Open one polite `Fetcher` for the run. For each enabled firm
   (`cli.collect_firm`):
   - look up its adapter in the registry. With no adapter, the firm is
     recorded as SKIPPED;
   - call `fetch_partners()`;
   - on `FetchBlocked`, record BLOCKED; on `FetchFailed`, `AdapterError` or any
     unexpected error, record FAILED, with the reason in `firm_runs.message`.
     Nothing is stored for that firm;
   - on success, `cli.save_snapshot`:
     - keeps partners only (`normalise.filter_partners`);
     - runs the health check against the firm's last OK count
       (`health.check_health`, giving OK or SUSPECT);
     - stores the snapshot with `name_norm` filled (`normalise.normalise_name`);
     - records the status;
   - commit, so each firm is saved on its own.
6. `cli.record_events` runs `diff.diff_run`, then stores the events
   (`store.save_events`):
   - Each OK firm is compared with its last OK snapshot. A firm that isn't OK
     produces no events, and a firm's first OK snapshot is only a baseline.
   - Same `person_key` in both snapshots: OFFICE_CHANGED / TITLE_CHANGED if
     those differ. Only in the new snapshot: JOINED. Only in the old one: LEFT.
   - A LEFT at firm A and a JOINED at firm B are paired when the names match
     (`diff.match_moves`). The pair can be in this run, or one side can be an
     unmatched event from the last 4 weeks.
   - The same normalised name at two OK firms in this run gets a
     LISTED_AT_TWO_FIRMS flag (`diff.find_dual_listings`).
   After the firms, still inside the same fetcher, `cli.collect_news` reads
   the news sitemaps of every firm with a `news:` block (see
   `orbit/news.py`) and stores new lateral-hire announcements. A news failure
   is printed and logged but never changes a firm's status.
7. Stamp the run finished, write `reports/latest.html` (`report.write_report`),
   and print one line per firm plus an event summary.

Raw responses land in `data/raw/<run_id>/<firm_id>/`.

### Event types
- Facts: JOINED, LEFT, OFFICE_CHANGED, TITLE_CHANGED, and MOVED (an automatic
  cross-firm match).
- Review flags, always `needs_review`:
  - POSSIBLE_MOVE: links a LEFT and a JOINED that might be the same person.
    The LEFT and JOINED themselves stay as facts.
  - LISTED_AT_TWO_FIRMS: the same normalised name at two firms in one run.
    Usually someone whose old firm hasn't removed their profile yet.

### Matching people across firms
`diff.name_score` uses rapidfuzz `token_set_ratio` on normalised names, so a
middle name present at one firm only doesn't block a match.

- **Automatic:** a score of 92 or more **and** identical normalised first and
  last names. One MOVED replaces this run's LEFT/JOINED. The first-and-last-name
  rule exists because short names score high on small differences: "Jane Doe"
  vs "Janet Doe" scores about 94.
- **Uncertain:** any other pair scoring 85 or more. The LEFT and JOINED are
  kept as facts, and a POSSIBLE_MOVE links them for a human to check.
- **Across weeks:** firms update their websites at different speeds, so a
  LEFT or JOINED in this run can also pair with an unmatched JOINED or LEFT
  from runs that started in the last 28 days (`MATCH_WINDOW_DAYS`, using
  `store.get_recent_events`). The earlier event stays stored as it was, and
  the new MOVED records its id as `details["matched_event_id"]`. An event that
  already has a MOVED pointing at it isn't matched again, and two earlier
  events are never paired with each other.
- **A firm's first snapshot** records no JOINED, so a partner who left
  another firm shortly before a firm was first collected would never pair.
  `diff.baseline_moves` compares every first-snapshot partner with the
  departures still open (`open_departures`: this run's LEFTs plus those from
  the last 28 days not already paired). A match that passes
  `is_listing_match` becomes a **POSSIBLE_MOVE** with `details["first_snapshot"] = True`, never a MOVED,
  even for an exact name: we know they left one firm recently and are listed
  at the other, not when they joined it. Each departure and each person is
  used once. The report words it "listed at <firm> when Orbit first collected
  it". Found when Paul Weiss was added: Luke E. Laumann had left Weil a week
  earlier.
- **Whole-list checks are stricter** (`is_listing_match`). Comparing a
  departure against every partner another firm lists (hundreds of names)
  turns up look-alikes the usual 85 review threshold lets through: "Chris
  Welty" vs "Christopher J. Kelly" scores 88. So first-snapshot and
  `orbit dissolve` listed-elsewhere matches must pass as an automatic move,
  or score 100 (every word of one name is in the other, as with a surname
  added after marriage: "Irina Tsveklova" vs "Irina Tsveklova Mensing").
  All 13 first-snapshot flags already in the database pass this rule.

**Known limitation: name changes.** Matching is by name, so a partner whose
name changes while moving (e.g. after marriage) shows up as a separate LEFT
and JOINED, not a MOVED. Bracketed former names such as "(née …)" are
removed, but they're never used to match. A fix would need another identifier
(e.g. a bar number), which we don't collect.

- **A dissolved firm's departures** (recorded by `orbit dissolve`, marked
  `details["firm_dissolved"]`) stay open for matching for 90 days
  (`DISSOLVED_MATCH_WINDOW_DAYS`) instead of 28, because a closing firm's
  partners resettle over months. `unmatched_recent_events` reads the 90-day
  window once, keeps ordinary events only if they're also in the 28-day
  window, and checks MOVED links across the whole 90 days so an old departure
  that already moved is never reused.

**Listed at two firms** is flagged in every run while it lasts, including a
firm's first (baseline) run, because it's a state worth checking, not a change.

### `orbit/normalise.py`, `orbit/health.py`, `orbit/diff.py`
- `normalise.py`:
  - `is_partner` counts titles containing "partner" (Executive, Managing,
    Presiding…), except those with counsel, associate, retired, former or
    emeritus;
  - `normalise_name` lowercases, strips accents, removes bracketed parts such
    as "(née …)", honorifics, suffixes (Jr., III) and single-letter initials,
    and maps a short list of unambiguous nicknames (Bill→William, Bob→Robert).
- `health.py`: 0 partners, or a drop of more than 30% versus the last OK run,
  makes a firm SUSPECT. SUSPECT snapshots are stored, for the record, but
  never diffed.
- `diff.py`: pure functions (`diff_firm`, `match_moves`, `find_dual_listings`,
  `name_score`), plus `diff_run` and `unmatched_recent_events`, which read
  from the store.
- Tests:
  - `tests/test_normalise.py`, `tests/test_health.py` and `tests/test_diff.py`
    (pure functions);
  - `tests/test_run_flow.py` (multi-run scenarios on a temporary SQLite file,
    with run dates set explicitly):
    - the first run is a baseline;
    - a cross-firm move gives exactly one MOVED;
    - a move spread over two weeks is a MOVED, but one six weeks apart stays
      LEFT plus JOINED;
    - an earlier event that's already matched isn't reused;
    - two firms listing the same person are flagged;
    - a drop from 90 to 10 partners is SUSPECT with zero events;
    - the run after a SUSPECT run diffs against the last OK run.

All tests use fictional people.

Partner filtering moved out of the Cravath adapter into this shared step.
Adapters now return every person they parse.

## Files

### `pyproject.toml`
Package metadata and dependencies. Only libraries approved in `CLAUDE.md` are
listed; `pytest` is an optional `dev` extra. `[project.scripts]` maps the
`orbit` command to the Typer app in `orbit/cli.py`, so after installing the
package, `orbit run` works from the terminal. Python is pinned to 3.12.
`selectolax` needs at least 1.0.2, the version tested with the Weil adapter:
it provides `selectolax.lexbor`, while 1.0 removed the old default parser.

### `config/firms.yaml`
The list of all 15 firms. Each entry has an `id` (the slug used everywhere,
including database keys), `name`, `enabled`, a `status` and, unless the firm is
ACTIVE, a one-line `reason`. A blocked firm can also carry an `evidence_url`,
which the report links from that firm's data health row.

- **ACTIVE** (enabled): Cravath, Weil, Milbank, Sullivan & Cromwell, Paul Weiss,
  Kirkland, King & Spalding, Latham, Skadden, Simpson Thacher (BLOCKED until
  its late-2026 site rebuild removed the disallowed API).
- **BLOCKED**: Wachtell (Cloudflare bot challenge on `/attorneys`; evidence in
  `docs/evidence/wachtell-cloudflare.txt`) and Davis Polk (the Pantheon edge
  returns 403 to non-browser TLS clients even with honest headers; evidence in
  `docs/evidence/davispolk-curl-200.txt`) and Gibson Dunn (the same kind of
  Pantheon 403, even on robots.txt; evidence in
  `docs/evidence/gibsondunn-403.txt`). Their `source:` blocks are kept so
  they can be switched back on if the block is lifted. Paul Hastings is also
  BLOCKED: a Vercel security checkpoint (HTTP 429 challenge) answers even
  robots.txt, so no adapter was written (evidence in
  `docs/evidence/paulhastings-vercel-429.txt`).
- **OUT_OF_SCOPE**: Quinn Emanuel (no transactional M&A practice).
- **DISSOLVED** (for a firm that has closed; none yet): needs `enabled: false`,
  a `reason` and a `dissolved_on` date. The firm isn't fetched, the report
  labels it "Firm dissolved" and stops showing its old partner list, and
  `orbit dissolve <firm>` records its closure once (see `orbit/cli.py`).

The `source:` block holds everything firm-specific an adapter needs (listing
URLs, Algolia app id and index, Cravath's position and practice IDs, Weil's
listing, practice and role GUIDs). That
keeps URLs and IDs out of Python code, so if a firm changes a practice ID only
the config changes. Values come from `RECON.md`. `expected_partners` is the
hand-counted number from recon, kept for the accuracy check later.

The top-level `user_agent` identifies Orbit to every site and points back to
the GitHub repo.

### `orbit/models.py`
Data shapes, validated with pydantic.

- `PartnerRecord`: one partner as seen in one run. Name, firm, title,
  practices, offices, profile URL and `person_key`. `person_key` is the firm's
  stable ID for that person (profile URL or the site's own ID). It is how the
  diff recognises the same person from one week to the next. Deliberately no
  email, phone, photo or bio fields.
- `FirmConfig` / `OrbitConfig`: the shape of `firms.yaml`. Validation catches
  config mistakes at startup: an enabled firm whose status isn't ACTIVE (that
  could scrape a BLOCKED firm by accident), a non-ACTIVE firm with no reason,
  or a duplicate firm id, or a DISSOLVED firm without a `dissolved_on` date.
- `load_config()`: reads the YAML and validates it.

### `orbit/store.py`
The SQLite database, using the stdlib `sqlite3` module (no ORM). The schema is
PLAN.md section 4: `firms`, `runs`, `firm_runs`, `observations`, `events`.

Non-obvious decisions:
- **Append-only.** Each run adds a new snapshot to `observations`; nothing is
  overwritten. History is what makes change detection possible.
- `practices` and `offices` are stored as JSON lists in text columns. That's
  simple, and there's no need to query inside them in SQL.
- Two additions to the plan's schema: `firm_runs` has a primary key on
  `(run_id, firm_id)` so a firm can't get two statuses in one run, and
  `observations` has an index on `(run_id, firm_id)` because every diff reads
  that way.
- Functions don't commit; the caller does. That lets one firm's work be saved
  in a single transaction later.
- `save_observations` takes the normalised names as a separate list, because
  name normalisation lives in `normalise.py`, not in the store. `orbit run`
  always passes them. Snapshots stored before step 2 (runs 1–6) have
  `name_norm` NULL.
- `get_last_ok_run_id` exists because diffs compare against the last *OK* run
  for a firm, not simply the previous run. `get_last_ok_partner_count` gives
  that run's partner count, for the health check.
- `save_events` / `get_events` write and read the `events` table, using the
  `Event` model from `models.py`. `details` is stored as JSON, and events read
  back carry their database `id`. `get_recent_events` returns events from runs
  that started within N days before a given run, for cross-week move matching.
  The `type` column also holds the two review flags, POSSIBLE_MOVE and
  LISTED_AT_TWO_FIRMS, beyond the five types in PLAN.md.
- `create_run` takes an optional `started_at`, so the demo can date its two
  fictional runs a week apart. `get_run_started_at` and `get_latest_run_id`
  serve the report.

### `orbit/fetch.py`
The polite fetcher. Every network request in Orbit goes through `Fetcher`, so
the scraping rules are enforced in one place:

- **robots.txt**: downloaded once per site per run and checked before every
  request. A disallowed URL raises `FetchBlocked`. A missing robots.txt (404)
  means no restrictions. A 401/403 on robots.txt means keep out. If robots.txt
  can't be read at all (network error, 5xx), we don't fetch.
- **User-Agent**: the identifying string from `firms.yaml`, on every request.
- **Delay**: at least 2 seconds between requests to the same domain, tracked
  per domain, so two firms on different domains don't slow each other down.
- **Timeouts**: 10s to connect, 20s overall.
- **Retries**: up to 3 attempts for network errors and 429/5xx, with a growing
  pause between them.
- **Cache**: every response body is written to
  `data/raw/<run_id>/<firm_id>/NNN_<url-slug>.<ext>`, and `_requests.jsonl` in
  the same folder records the URL, method and status of each file. API keys in
  URLs are replaced with `REDACTED` in that log.

Two error types tell the run what to do with a firm: `FetchBlocked` (robots.txt
or HTTP 401/403, so the firm is BLOCKED) and `FetchFailed` (anything else, so the
firm is FAILED).

`post(firm_id, url, params)` sends a POST with an **empty body** and the
filters in the query string, which is what Kirkland's own page does. It has
the same robots.txt check, delay, retries and caching as `get`.

`post_form(firm_id, url, form, params)` sends form fields (Gibson Dunn's Grid
Builder endpoint); same robots.txt check, delay, retries and caching.

`post_json(..., robots_gate_url=...)` is the documented exception for Davis
Polk and Latham (Coveo; see the Latham adapter below).
`post_json(..., headers=...)` adds request headers (Latham's search token);
they are never written to the cache or the request log. For Davis
Polk: Its search API lives on algolia.net, so we check davispolk.com's
robots.txt for `/lawyers`, the page the API powers. The same delay and
User-Agent apply.

URLs are built by `build_url(url, params)`. A URL with no `params` is used
exactly as given; otherwise the params are added to its existing query.
Non-obvious: `httpx.URL(url, params=...)` *replaces* the query, even with
`params=None`, which silently dropped Milbank's filters during recon (found 19
Nov; Cravath and Weil were unaffected because they pass everything as params).

Note: the raw cache stores whole responses, which can include fields we don't
keep (e.g. emails in Cravath's JSON). `data/` is gitignored and stays local;
the retention policy in the README covers it.

### `orbit/adapters/base.py`
The adapter interface. `Adapter` is an abstract base class holding the firm's
config and the shared fetcher. Subclasses implement one method,
`fetch_partners() -> list[PartnerRecord]`. When something goes wrong, adapters
raise rather than returning an empty list, so a broken scraper can never look
like "every partner left". `AdapterError` covers "the site answered, but not
in the expected shape".

### `orbit/adapters/__init__.py`
The registry: a plain dict from firm id to adapter class. It currently holds
two entries, `"cravath": CravathAdapter` and `"weil": WeilAdapter`. It's
explicit on purpose, with no auto-discovery: you can see every adapter in one
place.

### `orbit/adapters/cravath.py`
Cravath's directory page is drawn by JavaScript, but the data comes from a
plain JSON endpoint, `/_site/search`, which robots.txt allows. The adapter asks
it for the Partner position (`po=5499`) in the Corporate practice (`pr=3275`),
taking the endpoint URL and both IDs from `firms.yaml`. It makes one request
with `s=100`. If the reported `total` is larger than what came back, it pages
on with the offset `f` until everyone is collected. Today all 65 partners fit
in that one request.

How a hit becomes a `PartnerRecord`:
- `person_key` is Cravath's own `_id`, stable across runs.
- `title` is the hit's title. Two partners (e.g. the Presiding Partner) have
  none, so they fall back to `position_title` from config ("Partner"), because
  the endpoint files them under the Partner position.
- `practices` is always `["Corporate"]` (`practice_name` in config), because
  hits carry no practice field: everyone returned is in the practice we asked
  for. Cravath has no M&A sub-practice, so this over-includes capital markets
  and finance partners. That's a known gap, noted in RECON.md.
- `offices`: hits contain office IDs only, next to phone and fax numbers that
  we never read. `office_names` in config maps them (5413 New York, 5412
  London, 23913 Washington, D.C.). The mapping came from each office's phone
  dialling code in the 18 Nov response. An unknown ID becomes
  `Unknown office (<id>)` with a warning, rather than failing the firm.
- `profile_url` is `profile_base_url` plus the hit's relative `url`.

The adapter returns everyone it parses. Deciding who counts as a partner is
the shared step's job (`normalise.filter_partners`), as for every firm.

Safety checks, all raising `AdapterError` so the run records the firm as
FAILED instead of storing a misleading list:
- the response isn't JSON, or isn't shaped as expected;
- fewer people were collected than the endpoint's `total` (a partial list
  would later look like partners leaving);
- nobody came back at all. The adapter never returns an empty list, because
  zero means the site or our query changed, not that everyone left.

The parsing is in plain functions (`parse_search_response`, `hit_to_record`,
`office_names`) so tests can run them on a saved file without a network.

### `tests/test_adapter_cravath.py` and `tests/fixtures/cravath/`
The fixture keeps the exact structure of the 18 Nov response, cut down to the
fields the adapter reads, with fictional people ("Jane Example", "John
Sample", "Alex Placeholder") and made-up IDs and profile URLs. The office IDs
are the real ones. Emails, phones, photos and bios are removed. Between them
the 3 hits cover all three offices and a partner with no title. It's kept
small and fictional on purpose: a fixture should test parsing, not publish
real people or become a copy of the directory.

The 12 tests run with no network (`pytest`) and cover:
- field mapping, the office map and the title fallback;
- unknown offices, and a badly shaped response or hit;
- returning every title untouched, for the shared partner filter;
- fetching, using a fake fetcher in place of the real one: one request when
  everything fits, paging when the total is larger, failing on an incomplete
  list, and never returning an empty list.

### `orbit/adapters/weil.py`
Weil's directory page (`weil.com/people`) fills its results by JavaScript from
a JSON endpoint, `/WeilPeopleListing/Execute`, which robots.txt allows. The
adapter sends:
- `itemId` (the listing's own ID);
- the two practice GUIDs, joined with a comma so they combine as OR:
  `{2F2727CC-…}` is Mergers & Acquisitions and `{C4F4F120-…}` is Private Equity.
  This was checked by querying one GUID at a time: every result carried that
  practice's tag;
- the Partner role GUID;
- `pagenum` and `pagesize`.

The endpoint URL, the two parameter names with GUIDs in them, and every GUID
come from `firms.yaml`.

The response is JSON, but each person inside it is an HTML snippet. `TotalCount`
and `TotalPages` describe the whole result. `SearchGroups` holds a
"Leadership" group plus A–Z groups, and each group's `SearchResultItemsAsHtml`
is a list of snippets. Each snippet is parsed with selectolax's `lexbor`
parser. selectolax 1.0 removed its old default parser, so `selectolax.parser`
no longer works.

How a snippet becomes a `PartnerRecord`:
- `name` is the text of `h3 a`, and `profile_url` is `profile_base_url` plus
  that link's `/people/<slug>`.
- `person_key` is the slug, e.g. `jane-doe`. It's taken from the profile URL,
  which is stable.
- `title` is `p.ppl-item-status b`. It's kept as given: the role filter already
  asks for partners, and one person is titled "Executive Partner".
- `offices` are the `/locations/...` links in `p.ppl-item-status`. Some people
  have two.
- `practices` are the links in `p.ppl-item-categories`, kept as listed. They can
  include tags beyond M&A/PE, such as "Sustainability & ESG".
- The photo, phone line (`p.ppl-item-tel`) and bio extract
  (`div.termhighlights`) are never read.

Paging and dedupe: page 1 is requested with `pagesize=100`, which today holds
all 92 partners. If `TotalCount` isn't reached, the adapter asks for the next
`pagenum`. It stops at `TotalPages`, or when a page adds nobody new. The
Leadership group repeats people who also appear under their letter (97
snippets for 92 people on 18 Nov), so records are kept once per profile URL.

Safety checks, all raising `AdapterError`:
- the response isn't JSON, or is missing `TotalCount`, `TotalPages` or
  `SearchGroups`;
- a snippet has no name, title or `/people/` link;
- the unique count doesn't equal `TotalCount`;
- nobody comes back at all.

The parsing is in plain functions (`parse_listing_response`,
`snippet_to_record`) so tests can run them on a saved file without a network.

Like Cravath, the adapter leaves partner filtering to the shared step, which
counts "Executive Partner" as a partner.

### `tests/test_adapter_weil.py` and `tests/fixtures/weil/`
The fixture keeps the exact JSON and snippet HTML of the 18 Nov response, with
three fictional people:
- "Jordan Fictional": two offices and two practices. Appears in Leadership
  *and* under J, as real leaders do.
- "Avery Example": Paris, Private Equity.
- "Sam Sample": titled "Executive Partner".

The phone line is left out of the snippets entirely. The photo path and bio
text are fictional, so the tests can check they never reach a record.

The 10 tests run with no network (`pytest`) and cover:
- parsing every snippet including repeats, and field mapping (two offices,
  several practices, absolute URL, slug as key);
- keeping title variants, and never storing bio or photo text;
- a malformed snippet or response raising `AdapterError`;
- fetching, with a fake fetcher: one request that dedupes Leadership and
  sends the exact config IDs, paging by `pagenum`, failing when the unique
  count doesn't match `TotalCount`, and never returning an empty list.

### `orbit/adapters/milbank.py`
Milbank's directory uses the **same search platform as Cravath**:
`/_site/search` with `v=attorney` and the offset `f`. Here it's asked for
rendered cards (the bare `html` flag), so the answer is `json_wrapped_html`:
JSON holding `totals.ALL` and an HTML string of `li.card--attorney` cards.

Non-obvious decisions:
- **One request per practice.** Repeated `p=` filters are combined as AND, not
  OR: on 19 Nov, Private Equity (305), M&A (306) and Distressed M&A (823)
  together returned 9, exactly the people in all three. Queried separately
  they return 28, 53 and 15, which merge to 59. So the adapter queries each
  practice in `firms.yaml`, merges by profile URL, and gives each person the
  practices whose query returned them (the cards themselves carry none).
  Corporate (282) is the parent practice and isn't used.
- **Completeness per practice.** Each practice's unique count must equal its
  `totals.ALL`, or the firm fails rather than looking short. A page shorter
  than `page_size` is the last one, so no extra request is made.
- **The URL is built by hand**, because `html` must be sent as a bare flag;
  encoding it as a parameter would send `html=`. `q=Partner` (used by the
  site's own page) isn't sent: the position filter `t=20012` gives the same
  count without it.
- `person_key` is the profile slug (`/en/professionals/<slug>.html`).
- Only the name, title, office and profile link are read. Cards also hold an
  email, a phone number and a photo.

**Shared platform, not shared code (yet).** Milbank and Cravath both run
`/_site/search`, but their filters and response modes differ (Cravath: `po`
and `pr` with `raw_json` hits; Milbank: `t` and `p` with HTML cards). If a third firm on
this platform appears, that's the trigger to write one configurable
`/_site/search` adapter in `adapters/base.py` or its own module. Building it
now, from two examples, would mean guessing its shape.

### `orbit/adapters/sullivan_cromwell.py`
S&C's directory page (`/LawyerListing`) loads its results from a **Solr
search hosted by the CMS vendor** (`searchg2.crownpeak.net`). The adapter
sends the same kind of query the page does and reads Solr's JSON:
`response.numFound` (the site's own total) and `response.docs`.

Non-obvious decisions:
- **One request, filters as `fq`.** Solr combines repeated `fq` parameters
  with AND (lawyers, AND Partner, AND in-scope practices), and the practices
  go in one `fq` joined with OR. `fetcher.get` gets `fq` as a list, which
  httpx sends as repeated `fq=` parameters.
- **`fl` limits the fields.** Each document also holds an email, a phone, a
  headshot and a bio. Asking only for the six fields we read means those are
  never downloaded, so they never reach the raw cache either.
- **`sort=id asc`**, so paging can't skip or repeat anyone. With
  `page_size: 200`, today's 119 partners come back in one request.
- **Practices come from the document** (`custom_is_practices`), kept only if
  they're in the config's `practices` map, in config order. Offices are IDs
  mapped through `office_names`, like Cravath; an unknown ID is logged and
  shown as "Unknown office (id)" rather than failing the firm.
- **Robots.txt:** the fetcher checks the request's own host, as always. The
  Crownpeak host has no robots.txt (404 = no restrictions) and sullcrom.com's
  is empty, so no Algolia-style exception is needed.
- `person_key` is the Solr `id`; the profile URL is
  `https://www.sullcrom.com` + `custom_s_url`.

### `tests/test_adapter_sullivan_cromwell.py` and `tests/fixtures/sullivan_cromwell/`
The fixture keeps the shape of the 23 Dec Solr response, limited to the `fl`
fields, with three fictional people (Jordan P. Placeholder, Avery Example,
Quinn Sample). The tests check the query (filters, `fl`, sort, paging), that
out-of-scope practices are dropped, multi-office mapping, the unknown-office
fallback, and the completeness check against `numFound`.

### `orbit/adapters/paul_weiss.py`
Paul Weiss's directory search is under `/umbraco/`, which robots.txt
disallows, so it's never used. What robots.txt allows is the **sitemap** (every
profile URL with a last-modified date) and the **profile pages** themselves.

How a run works:
1. `parse_sitemap` keeps the URLs under `profile_prefix`
   (`/professionals/partners-and-counsel/`) with their `lastmod`.
2. `load_cache` reads the adapter's **memory file** (`profile_cache` in
   firms.yaml, under the gitignored `data/`): for each profile URL, its
   `lastmod` and what we read last time (name, title, practices, offices).
3. `profiles_to_fetch` picks the URLs that are new or whose `lastmod` changed.
   If that's more than `max_profile_fetches`, the firm fails: every date
   changing at once means the site changed, and a silent full re-crawl would
   be heavy on the site.
4. Each of those profiles is fetched and read by `parse_profile`, and the
   memory file is saved after every profile, so a long first run that stops
   part-way resumes next time. Profiles gone from the sitemap are dropped,
   and the normal diff reports them as LEFT.
5. `in_scope_partners` returns people titled Partner with at least one
   configured practice. Counsel and other practices stay in the memory file
   (so they aren't fetched again) but aren't returned.

Non-obvious decisions:
- **This adapter remembers.** Other adapters only fetch and parse. Reading all
  ~560 profiles every week would be over 100 times heavier on the site than
  any other firm, so this one keeps what it parsed. Normalising, health
  checks, storage and diffing are still shared and unchanged.
- **Practices are matched by link path**, not label (`practices` in
  firms.yaml maps path to the name we record), and only inside
  `.practices-block`; offices only from `/locations/` links in `.detail-row-1`.
  The site menu links to every practice and office, so reading the whole page
  would tag everyone with everything.
- `save_cache` writes to a temporary file and then renames it, so a crash
  mid-write can't leave a half-written memory file.
- `person_key` is the profile slug.

### `tests/test_adapter_paul_weiss.py` and `tests/fixtures/paul_weiss/`
A fictional profile (Harper Q. Placeholder) in the real page structure, with
no phone or email, and a small sitemap. The tests check the sitemap filter,
the profile fields, that menu links and the bio are never read, that a second
run fetches only the sitemap, that a changed date refetches just that
profile, that a profile gone from the sitemap is dropped, the fetch cap, and
that progress is saved when a profile fails.

### `orbit/adapters/kirkland.py`
Kirkland's directory (`/lawyers`) is a Vue app that POSTs its filters to
`/api/sitecore/ProfessionalsApi/Lawyers` (allowed by robots.txt) and reads
`Results` and `TotalSearchResults` from the JSON.

Non-obvious decisions:
- **One request per practice.** The site filters by a single practice at a
  time, so the adapter queries each practice in `firms.yaml` (with `level` =
  Partner) and merges by profile URL, like Milbank. Each person gets the
  practices whose query returned them.
- **`loadAll=true` with a high `page`.** Results come 10 to a page, but the
  site's own "load everything up to page N" switch returns all of them in one
  response. `load_all_pages: 100` covers up to 1,000 per practice; the unique
  count must equal `TotalSearchResults`, so if the firm ever outgrows that,
  the firm fails rather than looking short.
- **Empty-body POST** via `fetcher.post`, as the site sends it.
- `person_key` is the profile path after `/lawyers/` (e.g. `a/abbassi-rajab`).
- Names keep Kirkland's ", P.C." suffix as shown; name normalisation already
  drops it, so "Ramona Y. Nee, P.C." matches "Ramona Nee".
- Results also carry an email, a photo and office phone numbers: never read.

### `tests/test_adapter_kirkland.py` and `tests/fixtures/kirkland/`
Two fictional partners (Rowan T. Placeholder, P.C. and Blair Example) in the
23 Dec response shape, without email or phone; the photo paths are fictional
so the tests can check they never reach a record. Also checks one load-all
request per practice, the merge, and the completeness check.
`tests/test_fetch.py` checks `Fetcher.post` against a mock transport: robots.txt
first, then a POST with an empty body, cached.

### `orbit/adapters/king_spalding.py`
K&S's directory (`/people`) POSTs a JSON query to `/api/search` (robots.txt
allows it) and reads `hits` and `totalHits`. The adapter sends the same body
the page sends: `Categories: ["people"]`, and `SelectedFilters` with `Title:
["Partner"]` and one `Capability`.

Non-obvious decisions:
- **Filters are labels, not IDs.** The site filters by the text shown in its
  checkboxes, e.g. `"Mergers & Acquisitions (M&A)"`, so those exact strings are
  the keys of `practices` in `firms.yaml`. If K&S renames a capability, the
  query returns 0 and the firm fails rather than looking empty.
- **One query per capability**, merged by profile URL (as Kirkland and
  Milbank). `page_size: 100` means one request each today; the adapter still
  pages until `totalHits` and stops early on a short page.
- **Offices** come from `OfficesJson`, a JSON string *inside* the JSON. Only
  `Name` is read; it also holds office phone numbers. Bad JSON there gives no
  offices and a warning, not a failed firm.
- Names sometimes contain two spaces ("Malek  Al Rifai"); they are collapsed.
- Hits also carry an email and photos: never read.

### `tests/test_adapter_king_spalding.py` and `tests/fixtures/king_spalding/`
Two fictional partners (Morgan Placeholder, Casey R. Example) in the 23 Dec
response shape, without email or phone; photo paths are fictional so the tests
can check they never reach a record. Also checks the request body, the merge,
paging, the completeness check and a broken `OfficesJson`.

### `orbit/adapters/latham.py`
Latham's directory (`/en/people`) is a Coveo search page. The adapter does
what the page does: GET an anonymous search token from
`lw.com/coveo/rest/token` (it lasts about a day, so it is fetched every run and
never stored in config), then POST one query to Latham's Coveo org with
`Authorization: Bearer <token>`.

Non-obvious decisions:
- **Documented third-party exception**, like Davis Polk's Algolia (CLAUDE.md,
  RECON.md section 12): the Coveo host is not lw.com, so robots.txt is checked
  for `https://www.lw.com/en/people` via `robots_gate_url`.
- **Only five fields are requested** (`fieldsToInclude`), with excerpts and
  first sentences switched off, so emails, phone numbers, photos and bio text
  are never downloaded. A test checks the field list.
- **One query** for both practices: `aq` is `@peoplebuckettitle=="Partner"
  @peoplepractices==("Mergers & Acquisitions","Private Equity")`, sorted by
  name so paging (`firstResult`) is stable. `page_size: 1000` is one request
  today; unique URLs must equal `totalCount`.
- **Language versions.** Each person is indexed once per site language
  (`/en/`, `/de/`, `/fr/`...): 444 results were 374 people on 23 Dec. Results
  are merged by URL slug and the English URL is kept.
- `practices` keeps only the in-scope practices from `peoplepractices`.

### `tests/test_adapter_latham.py` and `tests/fixtures/latham/`
Two fictional partners, one indexed twice (German and English). Checks the
language merge, the field list (no email, phone, image, excerpts), the query,
the token-then-query order gated on lw.com's robots.txt, paging, the
completeness check and a bad token response. `tests/test_fetch.py` checks that
extra headers are sent but never cached.

### `orbit/adapters/gibson_dunn.py` (firm BLOCKED)
Built and tested offline, but the firm is **BLOCKED**: Gibson Dunn's edge
returns 403 to Orbit's fetcher, even on robots.txt (RECON.md section 13). The
fetcher treats a 403 robots.txt as "keep out", so the first live run marked the
firm BLOCKED without touching the directory. The adapter stays so the firm can
be switched back on with `enabled: true` if the block is lifted.

How it works: `/people/` uses WP Grid Builder, which filters in the browser. The
adapter does what the page does: POST a form field `wpgb` (the grid id and facet
ids as JSON) to `/?wpgb-ajax=refresh`, with `_people_title=000_partner` and
`_people_practices=<practice>` in the query string. The JSON answer has `total`
and `posts` (the HTML of 20 cards); "Load more" adds `_people_load_more=20, 40...`.
One query per practice, merged by profile URL. Cards are parsed with
selectolax: name, first title span, and the office lines of the contact block
(only text that is not inside a link, so the email and phone are never read).

### `tests/test_adapter_gibson_dunn.py` and `tests/fixtures/gibson_dunn/`
Two fictional partners in the 23 Dec response shape; the contact links read
"REDACTED" and the tests check that text never reaches a record. Also checks
the form field, query string, merge, load-more paging, completeness and that an
empty answer fails. `tests/test_fetch.py` checks `Fetcher.post_form`.

### `orbit/adapters/skadden.py`
Skadden's directory (`/professionals`) is an AngularJS page that GETs
`/api/sitecore/professionals/search` (robots.txt allows it) with the filters in
the query string: `practice=<id>`, `position=<id>` (Partner), `skip=<offset>`
and `hassearched=true`, exactly as the page builds it. The answer has
`ResultCount`, `HasMoreResults` and `SearchResults`.

Non-obvious decisions:
- **The server picks the page size** (5 on the first page, 10 after that on 23
  Dec), so `skip` advances by the number of results actually returned, and
  paging stops at `ResultCount` or when `HasMoreResults` is false.
- **One query per practice**, merged by profile URL (as Kirkland, K&S, Milbank).
- Offices are the primary office plus the secondary one when present.
- Results also carry an email, phone numbers and a photo: never read.

### `tests/test_adapter_skadden.py` and `tests/fixtures/skadden/`
Two fictional partners (Quincy R. Placeholder, Marlo Example) in the 23 Dec
response shape, without email or phone; photo paths are fictional so the tests
can check they never reach a record. Also checks the query string, the merge,
`skip` paging, completeness and that an empty answer fails.

### `orbit/adapters/simpson_thacher.py`
Reads the JSON listing behind `/our-team/` on Simpson Thacher's rebuilt
WordPress site (`/wp-json/stb/v1/staff-listing`, allowed by robots.txt;
RECON.md section 4). One query carries every configured practice ID (a person
in any of them is returned) and the partner position IDs, and is paged with
`paged=` until `total_posts`, 15 cards at a time: 14 requests for 199 partners.
- The answer's `html` holds one card per person, parsed with selectolax: name
  (`.wp-avatar-name`), position, office badges and practice badges, which
  carry IDs. A record's practices are only the configured ones on its card,
  mapped to the names in config; the card's other practices are ignored.
- `person_key` is the last part of the profile URL (`jo-doe`), not the whole
  path: the folder before it is the role (`/partners/`, `/counsel/`), which
  changes on promotion, and the person mustn't look like they left.
- Completeness: unique profiles must equal `total_posts`; an empty page stops
  paging, so a site change can't loop forever.

### `tests/test_adapter_simpson_thacher.py` and `tests/fixtures/simpson_thacher/`
Two fictional partners (Rowan Placeholder, Tamsin Q. Example) in the real
card markup, with fictional photo paths so the tests can check they never
reach a record. Also checks the query string, paging, completeness and that
an empty answer fails.

### `tests/test_adapter_milbank.py` and `tests/fixtures/milbank/`
The fixture keeps the card HTML structure of the 19 Nov response with three
fictional people (Riley Q. Placeholder, Morgan Example, Casey Sample). The
email and phone blocks are left out entirely; the photo path is fictional, so
the tests can check it never reaches a record.

The 10 tests run with no network and cover parsing and field mapping,
rejecting the wrong response mode or a card without a profile link, one
request per practice with the exact filters (no `q`, bare `html`), merging
practices by profile, paging by offset, failing when a practice's unique
count doesn't match `totals.ALL`, and never returning an empty list.

### `orbit/news.py`
Lateral-hire announcements from firms' own news pages, read through their
sitemaps (RECON.md section 16). A firm opts in with a `news:` block in
`firms.yaml` (`NewsSource`): the sitemap URLs, the URL prefix of its releases
and `firm_words`, its own name as it appears in headlines. It works for any
status, so a firm whose directory is BLOCKED can still have news.

- `collect_announcements` fetches each sitemap through the polite fetcher
  (one request per firm per run) and keeps a URL when it is under the prefix,
  recent and a hire. Duplicate headlines are kept once.
- `headline_from_url` turns the slug into the headline; no article is opened.
- `published_date` prefers the month in the URL (`/2026/11/`, it never
  changes), otherwise the sitemap's lastmod, which moves if the page is
  edited. `is_recent` compares a month-only date by month.
- `is_hire` needs a hire word, the firm's own name (so "Client X joins Y"
  news about a client is skipped) and no deal word (advises, represents).
- `mentions_mna` tags headlines mentioning M&A, private equity or corporate
  work. It runs when the report is built, not when saving, so a fix to the
  pattern applies to past announcements too. Slugs mangle words: "M&A" becomes
  "m a" or "ma", and "private equity/M&A" becomes "private equityma".

Why announcements are never events: headlines often don't name the partner
("Prominent Private Equity M&A Partner Joins Latham in New York"), and
releases cover arrivals only.

When a headline does name someone, `names_person(headline, full_name)` links
the two. It needs the person's first name and then their last name, at most
`MAX_NAME_GAP` (2) words apart, so a middle name may be in either the
headline or the list ("Craig Fagan" matches "Craig Liam Fagan"), but a first
name from one person and a surname from another ("Ian ... Fagan") don't
match. Both sides go through `normalise_name`, so accents, initials and
nicknames ("Bill" for William) are handled as in the diff. One-word names
never match.

Stored in the `announcements` table (one row per URL, with the first run that
saw it; `store.save_announcements`, `store.get_announcements_since`).

### `orbit/cli.py`
The `orbit` command, built with Typer. `orbit run` follows the run flow above.
- `collect_firm` runs one firm's adapter. If the adapter fails, it records the
  firm as BLOCKED or FAILED. It catches unexpected exceptions too, so a bug in
  one adapter can't stop the other firms.
- `save_snapshot` handles the records an adapter returned: partner filter,
  health check, store, then commit.
- `record_events` diffs the run and stores the events.

**`orbit confirm-drop <firm>` (`confirm_drop`).** The health check holds back
any drop over 30%, because it's usually a broken scrape. Sometimes it's real:
in Dec 2026 Weil was winding down and lost 29 of 91 partners in a month. A
person who has checked this runs `orbit confirm-drop weil`:
- It only accepts the firm's **latest** run, and only if it's SUSPECT. If a
  later run is already OK, it has been diffed against the older snapshot, so
  confirming an earlier run would record the same departures twice.
- The run's status becomes OK, and its message records the decision: "Drop
  confirmed by a person on <date> (was: <health check message>)".
- `diff.diff_confirmed_firm` diffs **that firm only** against its last OK
  run. The run's other firms already have their events stored, so diffing the
  whole run again would duplicate them. For move matching, it adds this run's
  own stored LEFT/JOINED events to the usual 4-week window (which only covers
  earlier runs), so a departure can pair with a join at another firm in the
  same run. Listed-at-two-firms flags are kept only if they involve this firm.
- A MOVED that pairs with an event already stored in this run replaces it,
  as it would have during the run, so nobody appears twice.
- The report is rewritten. Earlier SUSPECT runs stay SUSPECT, and the next
  `orbit run` diffs against the confirmed snapshot.

Adding events to a run that already has some is shared with `orbit dissolve`
through `save_replacing`.

**`orbit dissolve <firm>` (`dissolve_firm`).** For a firm that has closed, like
Weil at the end of 2026. A person first edits `firms.yaml`: `enabled: false`,
`status: DISSOLVED`, a `reason` and `dissolved_on` (e.g. `2027-01-01`). Then
`orbit dissolve weil`:
- Refuses unless the firm is DISSOLVED in config (so it can't close a live
  firm by mistake), has an OK snapshot, and hasn't been dissolved already
  (`store.has_dissolution_events`).
- Attaches the events to the **latest run**, so they appear in the current
  report. `diff.diff_dissolved_firm` does three things:
  1. a LEFT for every partner in the firm's last OK snapshot, marked
     `firm_dissolved` with the date;
  2. pairs those with recent JOINED events at other firms, including this
     run's, by the usual MOVED / POSSIBLE_MOVE rules;
  3. for anyone still unpaired who is listed at another firm in this run, a
     POSSIBLE_MOVE marked `listed_elsewhere`, using the stricter
     `is_listing_match` (see "Matching people across firms"): rehearsing on
     Weil, the looser 85 threshold paired "Chris Welty" with "Christopher J.
     Kelly" (88).
- After that, the departures stay open for 90 days, so partners who appear at
  a tracked firm later are still linked to the closed firm.
- Rehearsed on a copy of the real database (23 Dec): 62 LEFT, plus
  POSSIBLE_MOVEs for Douglas P. Warner (Paul Weiss) and James L. Bromley
  (S&C).

`orbit report` and `orbit demo` are described below. Options: `--config`
(default `config/firms.yaml`), `--db` (default `data/orbit.db`), `--output`
(default `reports/latest.html`; for the demo, a folder, default `reports/`), and `-v`
for debug logs. Paths are relative to the folder you run from, normally the
repo root.

### `orbit/report.py` and `templates/report.html.j2`
`write_report` renders the most recent run into a single HTML file laid out
as a dashboard. CSS and about 35 lines of vanilla JS are inline, there are no
charts, and nothing loads from a CDN, so the file opens offline and can be
emailed. It works at laptop and phone widths. A sticky header links to each
section (Overview · Changes · Partners · Data health), and the demo banner
sits above it. Sections, top to bottom:
1. **Overview:** four KPI cards from `kpi_cards`: partners tracked (and
   across how many firms), firms collected this run out of firms configured,
   changes since the last run (plus how many need review), and last updated.
2. **Changes since last run:** one card per event, MOVED first, then JOINED,
   LEFT, office and title changes. Badges say Moved, Joined, Left, Office or
   Title (`BADGES`), and a move reads "Firm A → Firm B".
   - A firm whose first OK snapshot is this run gets "baseline recorded,
     changes appear from the next run". When *every* collected firm is new
     (a first run, or demo week 1), that's said once and the firms are named.
   - With no changes, the page says "No changes detected across the N
     monitored firms". N (`monitored_firm_count`) counts firms OK in this run
     *and* an earlier one, so a baseline firm isn't counted: no change could
     have shown for it.
   - POSSIBLE_MOVE and LISTED_AT_TWO_FIRMS get their own "Needs review" cards,
     worded as doubts, never as facts.
   - **Lateral announcements** (`announcement_rows`, only when some firm has a
     `news:` block): hire releases from the 30 days before the run, M&A-tagged
     ones first, then newest first, each with its date ("Nov 2026" when only
     the month is known), headline link and a "New" badge if this run found
     it. Said plainly to be for reading, not counted as changes. A release
     that names partners on that firm's list shows "On <firm>'s list:" with
     links to their profiles.
   - Release links on changes (`release_link`): a JOINED, MOVED or
     POSSIBLE_MOVE card whose name appears in a release by the firm the person
     arrived at gets "Announced by <firm>: read the release". Releases are
     loaded once per report by `recent_releases`. A POSSIBLE_MOVE with a
     release still sits under "Needs review": the release is evidence for the
     reader, and the rule that fuzzy matches are never asserted stays.
3. **Data health:** one row per firm in config (`health_rows`), with this
   run's partner count, the date of its last OK collection
   (`last_success_dates`), and a badge in recruiter wording (`STATUS_LABELS`):
   Collected, Suspect, Failed, Blocked (unable to collect), Out of scope, Not
   yet assessed, Firm dissolved. A DISSOLVED firm (from config) is left out of
   this run's firm list in `build_report_data`, so it shows its config status
   and reason, and its old partner list and header chip disappear; its
   departures still show under Changes as "Left · Firm dissolved". Suspect and Failed add "(showing last good data)" when the
   partners table falls back to an earlier list. The technical status code
   stays in `status`; the reason and the firm's `evidence_url` from config are
   tucked into an expandable `<details>` per row. Above the rows,
   `coverage_summary` counts the rows, e.g. "3 collected · 3 blocked · 1 out
   of scope · 8 not yet assessed". It's computed, so it follows the config.
4. **Partners:** each firm's latest OK snapshot (`snapshot_runs`), with a
   sticky table header, a text search and firm, office and practice
   drop-downs. A button per firm shows its count and filters the table. Each
   button's count is the number of rows the table shows for that firm, so
   the two never disagree. For a SUSPECT or FAILED firm that's the last good
   count, with this run's figure as the warning: "Weil, Gotshal & Manges · 92
   (last good, run 9) · Suspect: this run returned 51". `stale_notes` also
   puts a sentence above the table: "Showing last good snapshot (run N),
   because this run looked broken" (SUSPECT), or "…because this run failed"
   (FAILED).

The Python side (`build_report_data`, `describe_event`, `health_rows`…) does
the grouping and wording, so the template only lays things out. Jinja2
autoescaping is on, because names and titles come from websites. A test
checks that a name containing `<script>` is escaped.

### `orbit/demo.py`
`orbit demo` exists because a fresh install has only one snapshot, which
shows no changes. The demo plays two fictional weekly runs (12 and 19 Nov)
through the real pipeline (`play_week`: `save_snapshot`, then
`record_events`), so the reports show real engine output. A report always
shows the latest run, so `run_demo` writes one right after each week:
- `demo-week1.html`: the baseline. Every firm is on its first snapshot, so the
  changes section says "Baseline recorded, changes appear from the next run"
  once and names the firms, and the partner lists are shown.
- `demo-week2.html`: everything below.

What happens between the two weeks:
- a cross-firm MOVED (Ilona Fictional);
- a POSSIBLE_MOVE (Jane Doe → "Janet Doe"), with its LEFT and JOINED kept;
- a JOINED and a LEFT;
- an office change;
- a SUSPECT firm (10 → 2 partners, so no events from it);
- a BLOCKED firm in the health panel.

Everything happens in a `tempfile.TemporaryDirectory` database that's
deleted afterwards. The real `data/orbit.db` is never opened, and a test spies
on `store.connect` to prove it. Each report carries a banner
saying which week it is (`demo_banner`): "DEMO: week 1 of 2, fictional data". `orbit/cli.py` imports the
demo inside the `demo` command, not at the top, because the demo reuses the
CLI's pipeline functions.

### `tests/test_report.py`
Builds reports from the fictional demo weeks and checks:
- section order and nav links, and MOVED appearing first;
- review flags kept apart and labelled;
- health showing both SUSPECT and config-blocked firms, in recruiter wording,
  with last-collected dates, and the evidence link inside the row's details;
- the coverage summary (from a small config with every status, and from the
  demo) and the KPI numbers;
- "No changes detected across the N monitored firms", with a baseline firm
  left out of N;
- a SUSPECT firm's partner list coming from its last good run;
- the filters and profile links;
- no external scripts or styles;
- the baseline message, and the "no runs yet" page;
- the demo writing one report per week, each with its week in the banner;
- HTML escaping of names;
- that the demo never opens or changes the real database.

### `.gitignore`
Keeps `data/` (raw page cache and the database), any `*.db` file and
`reports/` out of git. `reports/latest.html` lists real scraped partners, so
it follows the same rule as the database. It also ignores Python build and
cache folders, and local tool config files that contain tokens.

## How to add a firm

1. Add an entry to `config/firms.yaml` with `enabled: true`, `status: ACTIVE`
   and its URLs and IDs under `source:`.
2. Create `orbit/adapters/<firm>.py` with a class that subclasses `Adapter` and
   implements `fetch_partners()`, using `self.fetcher` for every request and
   `self.firm.source` for every URL or ID.
3. Add one line to `ADAPTERS` in `orbit/adapters/__init__.py`.
4. Add one fixture test, `tests/test_adapter_<firm>.py`, that parses a cached
   page from `tests/fixtures/` without using the network. Trim the fixture to
   a handful of records, remove emails and phone numbers, and replace real
   people with fictional names, IDs and URLs (keeping the structure) before
   committing it. See the Cravath adapter for an example.

Before writing a new adapter, check whether the firm's site runs a platform
Orbit already reads (e.g. `/_site/search`, used by Cravath and Milbank).
Milbank, added this way on 19 Nov, needed only these four steps, plus one
fetcher fix found on the way (`build_url`).

Nothing else in the codebase should need to change.

To also read a firm's **lateral-hire announcements**, add a `news:` block to
its entry (sitemap URLs, `url_prefix`, `firm_words`). Check robots.txt first
and see RECON.md section 16 for how each current firm was set up. No code
changes, and it works for a BLOCKED directory too.
