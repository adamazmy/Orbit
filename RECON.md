# RECON.md — how each firm's directory works

Recon done by hand on 18 Nov 2026. This is the source of truth for building adapters.

**Scope rule (all firms):** keep people titled **Partner** in **M&A, Private Equity, or M&A sub-practices**. Dedupe within a firm by stable ID. Keep only: name, title, practices, offices, profile URL, stable ID. **Drop** emails, phones, photos, bios, education, everything else.

---

## 1. Wachtell, Lipton, Rosen & Katz — BLOCKED (static HTML; Cloudflare bot challenge)

- WordPress site. Names are in the **raw HTML** (no JS needed, no JSON feed).
- Filters are URL query params: `asf_p` = position, `asf_pa` = practice area.
- Fetch two pages (no pagination, everything on one page):
  - Corporate: `https://www.wlrk.com/attorneys?asf_n=&asf_pa=corporate&asf_ls=&asf_p=partner&asf_ugs=`
  - Real Estate M&A: `https://www.wlrk.com/attorneys?asf_n=&asf_pa=real-estate-ma&asf_ls=&asf_p=partner&asf_ugs=`
- Profile URLs mostly `/attorney/<handle>/`, but a few are just `/<handle>/`. Use the profile URL as the stable ID; don't assume the pattern.
- One office (New York).
- robots.txt: only disallows `/wp-admin/`, `/files/`, `/webdocs/`, `/docs/`. `/attorneys` allowed.
- **Cloudflare bot challenge (found 18 Nov, after recon):** a non-browser GET of `/attorneys` returns `HTTP 403` with `Cf-Mitigated: challenge` and `Server: cloudflare`. Orbit's own fetcher hit the same 403. Not bypassed: getting past it would mean a headless browser or solving the challenge, which goes against the firm's clear intent to keep automated clients out (scraping conduct rule). Evidence: [docs/evidence/wachtell-cloudflare.txt](docs/evidence/wachtell-cloudflare.txt).
- **Ground truth: 35 partners** (34 Corporate + 1 Real Estate M&A, no overlap), hand-counted 18 Nov.
- Sitemap (`/sitemap_index.xml`) has per-profile last-modified dates — future incremental-update idea, not needed now.
- Test case: Alison Preiss must NOT appear (left for Simpson Thacher, Jan 2026; [Bloomberg Law, 20 Jan 2026](https://news.bloomberglaw.com/esg/simpson-thacher-hires-wachtell-dealmaker-in-strategic-m-a-move)).

## 2. Davis Polk & Wardwell — BLOCKED (Algolia search API; Pantheon edge 403)

- Directory at `https://www.davispolk.com/lawyers` is powered by **Algolia**.
- Endpoint: `POST https://dbc8kua830-dsn.algolia.net/1/indexes/*/queries`
- App ID: `DBC8KUA830`. Sent as URL params `x-algolia-application-id` and `x-algolia-api-key`.
- **The API key is a secured, expiring key** (decoded: restricted to `lawyer_search_en`, `validUntil` ≈ a day). **Never hard-code it.** Each run: GET `/lawyers`, extract the current key from the page source (search for `x-algolia-api-key` / `algolia` / an `apiKey` in inline JS or `drupalSettings`), then call the API. If the key can't be found → firm status FAILED, not zero partners.
- Index: `lawyer_search_en`. Body params use `facetFilters`, `page`, `hitsPerPage`.
- One query for the whole target set: `facetFilters=[["practice:Mergers & Acquisitions","practice:Private Equity"],["job_title:Partner"]]` (inner list = OR, outer = AND). Raise `hitsPerPage` (e.g. 100) and loop `page` until `nbPages`.
- Hit fields to keep: `objectID` (stable ID, e.g. `entity:node/57116:en`), `name`, `job_title`, `office`, `practice`, `url` (relative, prefix `https://www.davispolk.com`).
- Messy data: `office` can be a string **or a list** (`["São Paulo","New York"]`); practice values can have trailing spaces (`"Public Company Advisory "`); a custom title like "Managing Partner" can appear.
- robots.txt: `/lawyers` allowed; `/search*`, `/vcard/*`, `*.pdf` disallowed (never fetch those). API is on algolia.net (not governed by firm robots.txt) — same politeness applies.
- **Expected: 80 partners** (58 M&A + 55 PE − 33 overlap).
- **Blocked for Orbit's fetcher (found 18 Nov, after recon):** both results below are from the same machine with the same User-Agent (`OrbitBot/0.1 (partner-market research; weekly; +https://github.com/adamazmy/Orbit)`):
  - `curl.exe` gets **200** on `/robots.txt` and `/lawyers`, served from the CDN cache (`Via: varnish`, `X-Cache: HIT`).
  - Orbit's fetcher (httpx on Python's OpenSSL) gets **403** from the edge (`Server: Pantheon`, `x-pantheon-serious-reason: The page could not be loaded properly.`) on `/robots.txt`, in three tries: the default httpx headers, then with honest `Accept` / `Accept-Language` added, then with exactly curl's headers (Host, User-Agent, `Accept: */*` only).
  - With the headers identical, the remaining difference is the TLS client, so we treat this as TLS fingerprinting. **Not bypassed:** no browser or TLS impersonation. That would rely on disguising the client as a browser, which the site's edge is evidently there to stop, and it wouldn't behave the same on other machines. Status set to BLOCKED in `config/firms.yaml`. `/lawyers` was never fetched by Orbit and the Algolia key was never read.
  - Evidence: [docs/evidence/davispolk-curl-200.txt](docs/evidence/davispolk-curl-200.txt).

## 3. Cravath, Swaine & Moore — BUILD (JSON GET)

- Directory renders with JS; names NOT in raw HTML.
- Endpoint: `GET https://www.cravath.com/_site/search?po=5499&pr=3275&s=20&f=0&v=attorney`
  - `po` = position ID (5499 = Partner)
  - `pr` = practice ID (3275 = Corporate)
  - `s` = page size (try 100), `f` = offset, `v=attorney`
- Response: `{mode: "raw_json", hits: {"5499": {total, hits: [...]}}}`. Each hit has `_id` (stable ID), `name`, `title`, `url` (e.g. `/people/michael-j-aiello.html`), `offices_info`, `template_keyword: "attorney"`.
- Drop: `email`, photos, `main_content` (bio), `educations`, `bar_admissions`, `clerkships`.
- Corporate has no sub-practices on Cravath's site → Corporate is broader than M&A (includes capital markets/finance). Known over-inclusion; document it.
- robots.txt: only disallows `/people/index.html?` (filtered HTML directory). `/_site/search` is NOT disallowed. Never request `/people/index.html?...`.
- **Expected: 65 partners.**

## 4. Simpson Thacher & Bartlett — BUILD (WordPress listing endpoint; was BLOCKED until the site rebuild)

**23 Dec 2026, re-check after the site rebuild** (curl with Orbit's User-Agent, 6 requests, HTTP 200 throughout, no challenge):
- The site now runs on WordPress. robots.txt disallows only `/wp-admin/` (and allows `/wp-admin/admin-ajax.php`); the old `/dataservices` API is gone. The staff sitemaps are current (lastmod Nov–Dec 2026) and put the role in the URL (`/our-team/partners/<name>/`).
- The people page `/our-team/` loads its cards from `GET /wp-json/stb/v1/staff-listing` (the site's own script, `stbStaffData.restUrl`). Filters are comma-separated IDs in the query string; the nonce in the page is only used by an admin-ajax fallback, not by this endpoint. No token or login.
- IDs from the page's filters: positions Chair of the Executive Committee `8103`, Partner `7972`, Partner and General Counsel `8135`; practices Mergers and Acquisitions `103036`, Corporate – M&A `103037`, Private Equity `132020` (the `practice` filter, not `client-solution`: a first probe with `client-solution=` returned 0).
- `position=8103,7972,8135&practice=103036,103037,132020&paged=1` returned `total_posts: 199`, 15 cards per page. Each card has name, position, office and practice badges (with IDs) and the profile URL. No emails or phone numbers; a photo, never read. All 15 cards on page 1 carried at least one of the three practices.
- Built: `orbit/adapters/simpson_thacher.py`, 14 page requests per run. First live run (run 27): 199 partners, matching `total_posts`; Nick Appleton (London) and Alison Z. Preiss (New York) present, as noted below. Its first snapshot flagged David B. Gail (left Weil) as a possible move, and Matthew M. Kelly as listed at both Cravath and Simpson Thacher (review).

**Before the rebuild (Nov 2026), kept for the record:**
- Found a clean JSON API (`POST /dataservices/.../AttorneyLookup/TeamMembers`), but **robots.txt disallows `/dataservices`**. Not used.
- Permitted fallback `sitemap-directory.xml` is **stale**: every `lastmod` is 2021-02-24; recent hires (Alison Preiss, Nick Appleton) missing; current partners still under `/associates/`.
- Live site confirms Alison Preiss and Nick Appleton are partners there (useful as cross-firm-move facts for the README). Public sources: Preiss from Wachtell, [Bloomberg Law, 20 Jan 2026](https://news.bloomberglaw.com/esg/simpson-thacher-hires-wachtell-dealmaker-in-strategic-m-a-move); Appleton from Kirkland, [Simpson Thacher announcement, 30 Oct 2025](https://www.stblaw.com/about-us/news/view/2025/10/30/simpson-thacher-adds-m-a-partner-in-london) and [profile](https://www.stblaw.com/our-team/partners/nick---appleton).
- Future routes: ask the firm, license data (e.g. Leopard List), or a manual check.

## 5. Quinn Emanuel — SCOPE NOTE

- Litigation-only firm: no transactional M&A practice, only M&A *litigation*. Excluded by the scope rule; explain in README.

## 6. Weil, Gotshal & Manges — BUILD (JSON listing endpoint with HTML snippets)

Recon 18 Nov 2026, 23:03.

- The directory page `https://www.weil.com/people` fills its results by JavaScript from a JSON endpoint:
  `GET https://www.weil.com/WeilPeopleListing/Execute?pagenum=1&pagesize=10&itemId=%7B2186BD5B-A7D8-40E1-87CD-9246016A7816%7D&param_practices_sm%7Cprimary_practice_s%7Cadditional_primary_practices_sm=%7B2F2727CC-4E6C-443B-8777-5FE134DFDDB5%7D%2C%7BC4F4F120-2CEF-4831-B05F-CE442ECB0789%7D&param_role_s=%7B9B7FDA9B-B476-422F-9F30-68DC43AC4126%7D`
  - `itemId` = the listing's own ID (required).
  - The two GUIDs in `param_practices_sm|primary_practice_s|additional_primary_practices_sm` are combined (OR): `{2F2727CC-4E6C-443B-8777-5FE134DFDDB5}` = **Mergers & Acquisitions** and `{C4F4F120-2CEF-4831-B05F-CE442ECB0789}` = **Private Equity**. Identified on 18 Nov by querying one GUID at a time: M&A returned 51 partners, all tagged M&A; PE returned 79, all tagged PE; 38 are in both (51 + 79 − 38 = 92).
  - `param_role_s` = **Partner**.
  - `pagenum` / `pagesize` page the results. `pagesize=100` works: one page holds all 92.
- Response: `TotalCount` (**92**), `TotalPages`, and `SearchGroups`: a "Leadership" group plus A–Z groups. Each group's `SearchResultItemsAsHtml` is a list of HTML snippets, one per person:
  - name: `h3 a`; profile link: its `href`, `/people/<slug>`;
  - title: `p.ppl-item-status b`; offices: the `/locations/...` links in `p.ppl-item-status`;
  - practices: the links in `p.ppl-item-categories`.
- Snippets also hold a photo, a phone number (`p.ppl-item-tel`) and a bio extract (`div.termhighlights`): never read.
- **Leadership repeats people:** 97 snippets but 92 unique profile URLs. All 5 Leadership entries also appear, identically, in the A–Z groups. Dedupe by profile URL.
- Titles: 91 "Partner", 1 "Executive Partner" (the role filter is Partner, so it counts). 8 people list two offices. Practice tags go beyond M&A/PE (e.g. Sustainability & ESG, Capital Markets), but every person matched the M&A/PE filter.
- robots.txt: the endpoint is allowed. Only `/Print?`, `/VCard/`, `/sitecore/` and some media paths are disallowed.
- **Expected: 92 partners.**

## 7. Milbank — BUILD (same search platform as Cravath, HTML cards)

Recon 19 Nov 2026, 12:42 (browser), confirmed through Orbit's fetcher 12:46–12:47.

- Endpoint: `GET https://www.milbank.com/_site/search?v=attorney&t=20012&20012_name=Partner&p=<practice>&f=0&s=100&html`
  - `t=20012` + `20012_name=Partner` = position Partner.
  - `p` = practice ID: **305** = Private Equity, **306** = Mergers and Acquisitions, **823** = Distressed M&A. **282** = Corporate (the parent practice; not used).
  - `f` = offset, `s` = page size (`s=100` works). `html` is a bare flag that asks for rendered cards.
  - `q=Partner` (sent by the site's own page) isn't needed: same count without it.
- Same platform as Cravath (`/_site/search`, `v=attorney`, `f`), but the response is `{mode: "json_wrapped_html", totals: {ALL: N}, rendered_view: "<html>"}`. Without `html`, it falls back to `raw_json`.
- Each card is `li.card--attorney`: name `.card__first-name`; profile link `/en/professionals/<slug>.html`; title `.card__second-line`; office `.card__office-name a`. Cards carry **no practice**, and also hold an email, phone and photo: never read.
- **Repeated `p=` filters combine as AND, not OR.** 305+306+823 together returned 9, and adding 282 still returned 9. Those 9 are exactly the partners tagged with all three practices. So query one practice at a time and merge by profile URL.
- Counts, 19 Nov: PE **28**, M&A **53**, Distressed M&A **15**; overlaps PE∩M&A 25, PE∩DM&A 9, M&A∩DM&A 12, all three 9. **59 unique partners.** All titled Partner, one office each.
- robots.txt disallows `/en/professionals/index.html?q=` (the HTML search page), not `/_site/search`. Served by Cloudflare, but no challenge: HTTP 200 to Orbit's honest User-Agent.
- **Expected: 59 partners.**

## 8. Sullivan & Cromwell — BUILD (Solr search hosted by the CMS vendor)

Recon 23 Dec 2026, 14:57–15:00, all through curl with Orbit's User-Agent: 5 requests to the site and search (3, then 2 more approved), plus robots.txt checks.

- robots.txt on www.sullcrom.com: HTTP 200, **empty** (no restrictions). Server header `Webscale`; HTTP 200 on every request, no challenge.
- `/lawyers` redirects to the home page; the directory is **`/LawyerListing`**. Its results are loaded by JavaScript (`/SullivanCromwell/_Assets/js/global.js`, `ExecuteGlobalSearchFull`) from a Solr endpoint on the CMS vendor's host:
  `GET https://searchg2.crownpeak.net/sullivancromwell-sullcrom-live/select/` (`live` comes from `<body data-env="live">`).
- That host's robots.txt returns **404** (no restrictions, RFC 9309). No key, token or login: every visitor's browser calls it.
- Query: `q=*:*`, `wt=json`, `fq=custom_s_type:Lawyer`, `fq=custom_i_type:25257` (Partner), `fq=custom_is_practices:(69620 OR 3141198 OR 69675)`, `start`/`rows` for paging. Repeated `fq` are AND; `OR` inside one `fq` works as expected.
- IDs are numeric. Names come from the directory's filter `<option>`s: position **25257** = Partner; practices **69620** = Mergers & Acquisitions, **3141198** = Private Equity, **69675** = Financial Services Mergers & Acquisitions. **69631** = General Practice (S&C's whole corporate group, 662 people): not used. Office IDs 27561–27573 and 5730329 (Abu Dhabi) are mapped in `firms.yaml`.
- Each Solr document also holds email, office phone, headshot URL, bio and experience text. The adapter sends `fl=id,title,custom_s_url,custom_s_proftype,custom_is_office,custom_is_practices`, so those fields are never downloaded or cached.
- Profile URL: `custom_s_url` (`/Lawyers/<First-Last>`); stable key: `id`.
- Counts, 23 Dec: M&A **94**, PE **73**, FS M&A **15**; **119 unique partners** (`numFound`). 10 have more than one office. `sort=id asc` accepted (stable paging).
- **Expected: 119 partners.** First live run (run 19): 119, OK.

## 9. Paul, Weiss — BUILD (sitemap + profile pages; directory API disallowed)

Recon 23 Dec 2026, 15:17–15:30, curl with Orbit's User-Agent: 4 requests (3, then 1 more approved). HTTP 200 throughout, no challenge.

- robots.txt disallows `/umbraco/` (plus other system folders) and lists `Sitemap: https://www.paulweiss.com/sitemap.xml`.
- `/professionals` loads its results by JavaScript from **`/umbraco/surface/lawyerssearch/GetLawyersResult`** (params `position`, `practices` by name, `pageSize`, `pagingNumber`...). The site search (`/umbraco/surface/swifttypesearch/...`) is under the same path. **Both disallowed: not used.** Calling the search vendor directly would get around the firm's stated rule, so that's out too.
- Practice pages (e.g. `/practices/transactional/mergers-acquisitions`) don't list lawyers in their HTML; "View All" goes back to the disallowed search.
- **`sitemap.xml` (allowed)**: 8,353 URLs, each with `<lastmod>`. **563** under `/professionals/partners-and-counsel/` (partners and counsel, all practices). 276 of them changed in Dec 2026, 118 in Nov. Doug Warner and Chris Machera (ex-Weil PE co-heads) are listed.
- **Profile pages (allowed)**, e.g. `/professionals/partners-and-counsel/douglas-p-warner`: name in `<h1>` (split with `<br>`); title = first `.contact-block .detail-label` ("Partner"); practices = links in `.practices-block` (`/practices/transactional/private-equity-ma` "Private Equity M&A", `/practices/transactional/mergers-acquisitions` "Mergers & Acquisitions"); offices = `/locations/` links in `.detail-row-1` (empty on Warner's page). The page also shows a phone, an email, a photo, a vCard link and the bio: never read.
- **Approach (approved 23 Dec):** read the sitemap weekly; fetch only profiles that are new or whose `lastmod` changed; keep what each profile said in a local memory file (`data/cache/paul-weiss-profiles.json`). First run ~565 requests (~20 min); then ~1 + 40–100 a week. A cap (`max_profile_fetches: 600`) fails the firm rather than re-crawling everything if every date changes at once.

## 10. Kirkland & Ellis — BUILD (JSON API behind the directory)

Recon 23 Dec 2026, 15:58–16:10, curl with Orbit's User-Agent: 5 requests (3, then 2 more approved). HTTP 200 throughout, served by Cloudflare, **no challenge**. robots.txt only disallows PDF/vCard formats, `/_Incapsula_Resource*` and one campaign path.

- `/lawyers` is a Vue app (`#people-search-app`). Filter options are in the page HTML with GUIDs: level **Partner** `9ff51805-f16d-4d64-9794-6cff75200182`; practices **Mergers & Acquisitions** `a83a26da-914b-43c9-9e89-c1f1f10512a9`, **Private Equity** `49feb2b2-1a41-4763-8817-9aa9a6e93cb3`.
- The app (`main.bundle…js`) POSTs to **`/api/sitecore/ProfessionalsApi/Lawyers?practice=<GUID>&level=<GUID>&page=N`** with an empty body. One practice per query. Response: `{Results: [...], TotalSearchResults: N}`, 10 per page. `&loadAll=true` returns every page up to `page` in one response.
- Each result: `Name` (with ", P.C." where applicable), `Position`, `Url` (`/lawyers/<letter>/<slug>`), `Offices[].Name`. Also `Email`, `ImageUrl` and office phone numbers: never read.
- Counts, 23 Dec: M&A **527**, PE **599**, overlap 501, **625 unique partners**; all titled Partner, all with an office (New York 272, Chicago 207, London 129, Houston 129...).
- **Expected: 625 partners.** First live run (run 21): 625, OK. Its first snapshot matched 5 recent Weil departures (Ramona Y. Nee, Emily E. Willey, Jakub Wronski, Larissa T. Lucas, Michael D. Messina) as possible moves.

## 11. King & Spalding — BUILD (JSON search API behind the directory)

Recon 23 Dec 2026, 16:04–16:15, curl with Orbit's User-Agent: 3 requests. HTTP 200 throughout, served by Cloudflare, **no challenge**. robots.txt allows `/` (it blocks only PDF/Word exports of profiles).

- `/people` holds `<section id="people-search" data-api-url="/api/search" data-categories='["people"]'>`. Filters are checkbox labels: Title (**Partner**), Capability (**Mergers & Acquisitions (M&A)**, **Private Equity**), Office, LawSchool.
- `/Content/js/app.js` POSTs JSON to **`/api/search`**: `{SearchText, Page, PageSize, Categories: ["people"], SelectedFilters: {Title: [...], Capability: [...]}, Language: "en", TreePath: ""}`. Response: `{totalHits, totalPages, page, hits: [...]}`; `PageSize: 100` is accepted.
- Each hit: `title` (name), `url` (`/people/<slug>`), `metadata.BusinessTitle`, `metadata.OfficesJson` (a JSON string). Also `PersonEmail`, photos and office phones: never read.
- Counts, 23 Dec: M&A **85**, PE **97**, **116 unique partners**; all titled Partner, all with an office.
- **Expected: 116 partners.** First live run (run 22): 116, OK, 2 requests. No new cross-firm flags.

## 12. Latham & Watkins — BUILD (Coveo search; documented third-party exception)

Recon 23 Dec 2026, 16:07–16:20, curl with Orbit's User-Agent: 5 requests (robots.txt, `/en/people`, then 3 approved probes). HTTP 200 throughout (Azure Front Door), **no challenge**. robots.txt disallows `/sitecore`, `/xsl/`, `/temp/`, `/upload/` and similar; `/en/people` and `/coveo/rest` are allowed.

- `/en/people` is a Coveo for Sitecore page: `data-search-hub='lw-people-listing'`, `data-organization-id='lathamwatkinsllpproductiondvz7hgwt'`, `data-search-endpoint-uri='https://lathamwatkinsllpproductiondvz7hgwt.org.coveo.com'`. Facets: `@peoplebuckettitle` (Title), `@peoplepractices`, `@peopleoffices`, `@peopleindustries`, `@peopleschools`.
- `GET https://www.lw.com/coveo/rest/token` returns `{"token": ...}`: an anonymous token (user `anonymous`, role `queryExecutor`, valid 24 h) issued to every visitor. Not a login. Fetched each run and never put in config or git; like every response, its body is cached under `data/raw/` (gitignored), and it expires within a day.
- `POST https://<org>.org.coveo.com/rest/search/v2?organizationId=<org>` with `Authorization: Bearer <token>` and a JSON query. `fieldsToInclude` limits results to `peopleformattedname`, `peoplebuckettitle`, `peoplepractices`, `peopleoffices`, `clickableuri`; `excerptLength: 0` and `retrieveFirstSentences: false` drop bio snippets. The index also holds `@peopleemailaddress` and `@peopledirectdialnumber`: never requested.
- **Decision (user, 23 Dec):** use Coveo as a documented exception like Davis Polk, gated on lw.com's robots.txt for `/en/people`. The alternative (sitemap plus every profile page) would mean thousands of requests for the first run.
- Counts, 23 Dec: 1,179 partners firm-wide; practice facet M&A 393, PE 304. The in-scope query returned **444 results = 374 people**: each person is indexed once per site language (en 374, de 32, fr 14, zh 10, it 5, es 4, ja 3, ko 2), so merge by slug and keep `/en/`. 2 have no office.
- **Expected: 374 partners.** First live run (run 23): 374, OK, 2 requests. New flags: POSSIBLE_MOVE Irina Tsveklova Mensing (Weil → Latham); LISTED_AT_TWO_FIRMS Ryan McCarthy (Kirkland / Latham, likely two people with the same name).

## 13. Gibson, Dunn & Crutcher — BLOCKED (Pantheon edge 403 to Orbit's fetcher)

Recon 23 Dec 2026, 16:16–16:22, curl with Orbit's User-Agent: 5 requests (2, then 3 more approved). All HTTP 200 for curl (Pantheon + Fastly), no challenge page. robots.txt (Yoast) disallows only `/?s=`, `/page/*/?s=` and `/search/`.

- `/lawyers/` redirects to `/people/`: WordPress with **WP Grid Builder** (grid `archivePeople`). It server-renders 20 of 2,380 cards; filters and "Load more" run in the browser. Query-string filters on `/people/` itself are ignored.
- Each card: name, title, primary practice, then a contact block with email, phone and office. Only name, title, office and URL would be read.
- The page POSTs a form field `wpgb` = `{"is_main_query":false,"main_query":[],"permalink":"https://www.gibsondunn.com/people/","facets":[...],"lang":"","id":"archivePeople","is_template":true}` to **`/?wpgb-ajax=refresh`**, with filters in the query string: `_people_title=000_partner` (Partner; also returns "Chair & Managing Partner"), `_people_practices=mergers-and-acquisitions` / `private-equity`, and `_people_load_more=20, 40...`. Answer: JSON `{total, posts (HTML), facets}`.
- Counts, 23 Dec: M&A **192** partners (10 pages of 20). PE not counted.
- **Blocked for Orbit's fetcher (found in live run 24):** Orbit's fetcher (httpx on Python's OpenSSL) gets **403 Forbidden** on `/robots.txt`, while curl.exe from the same machine with the same User-Agent got 200 minutes earlier. Like Davis Polk (section 2), the difference is the client, not the request. A 403 robots.txt means keep out, so the run marked the firm BLOCKED and never called the directory endpoint. **Not bypassed:** no browser, curl or TLS impersonation. Status BLOCKED in `config/firms.yaml`; adapter and tests kept.
- Evidence: [docs/evidence/gibsondunn-403.txt](docs/evidence/gibsondunn-403.txt).

## 14. Skadden, Arps, Slate, Meagher & Flom — BUILD (JSON search API)

Recon 23 Dec 2026, 16:22–16:30, **with Orbit's own HTTP client** (httpx, Orbit's User-Agent), after Gibson Dunn showed curl can get answers Orbit's fetcher does not: 4 requests. HTTP 200 throughout, served by Cloudflare, **no challenge** (the Imperva worry from the robots.txt triage did not apply). robots.txt (DynamicRobot) disallows only `/professionals/*?format=vcard`, `/alumni` and old media folders.

- `/professionals` embeds its first results and every filter list as JSON in `initPage({...})`: 2,140 people. Filter IDs: position **Partner** `64063c2e-9576-4f66-91fa-166f4bede9b8`; practice **Mergers and Acquisitions** `8551cacf-412c-4b5f-bfb4-000000037583`, **Private Equity** `8551cacf-412c-4b5f-bfb4-000000037638`.
- `ProfessionalSearchController.js` GETs **`/api/sitecore/professionals/search?skip=N&practice=<id>&position=<id>&hassearched=true`**. Response: `ResultCount`, `HasMoreResults`, `SearchResults` (5 on the first page, 10 after).
- Each result: `Name`, `Level`, `PrimaryOffice.Name`, `SecondaryOffice`, `Url` (`/professionals/<letter>/<slug>`). Also `Email`, phones and `Photo`: never read.
- Counts, 23 Dec: M&A **127**, PE **104**, **159 unique partners**.
- **Expected: 159 partners.** First live run (run 25): 159, OK, 25 requests. Its first snapshot matched 6 recent Weil departures (David Jansen, Manuel-Peter Fringer, Mariel E. Cruz, Nav Rekhi, Stephen Argeris, Susanne C. Decker) as possible moves.

## 15. Paul Hastings — BLOCKED (Vercel security checkpoint, even on robots.txt)

- 23 Dec 2026, robots.txt triage: `GET /robots.txt` returned **HTTP 429** with a Vercel Security Checkpoint page.
- 23 Dec 2026, 16:27, one re-check with Orbit's own HTTP client and User-Agent: the same **429**, `server: Vercel`, `x-vercel-mitigated: challenge`, page title "Vercel Security Checkpoint" (a JavaScript challenge).
- Orbit cannot read robots.txt, so it fetches nothing on the site. **Not bypassed:** no browser, challenge solving or impersonation. Status BLOCKED in `config/firms.yaml`; no adapter written.
- Evidence: [docs/evidence/paulhastings-vercel-429.txt](docs/evidence/paulhastings-vercel-429.txt).

All 15 firms are now assessed (Simpson Thacher re-assessed after its site rebuild: now collected).

## 16. Firm news pages — lateral-hire announcements (Kirkland, Latham, King & Spalding, Simpson Thacher)

Recon 23 Dec 2026, curl and Orbit's fetcher with Orbit's User-Agent: 9 robots.txt files, then 11 requests (news listing pages and sitemaps). HTTP 200 throughout, no challenge.

- **Why sitemaps:** each firm's news sitemap is allowed by robots.txt and lists every release URL; the slug carries the headline. One request per firm per run finds recent hire releases without opening an article. Listing pages differ per firm (Latham's is driven by Coveo, Kirkland's `/news` is a 404, K&S moved to `/insights`), so sitemaps are the one route that works for all four.
- **Sources** (`news:` in `config/firms.yaml`):
  - Kirkland: `/sitemap/news`, ~10,000 URLs, no lastmod; the publishing month is in the URL (`/news/press-release/2026/11/...`). ~1.4 MB.
  - Latham: `/sitemap_set/sitemap_newsroom.xml`, lastmod on every URL plus the month in the URL; English copies under `/en/news/`. ~4.4 MB. Read from lw.com, not through Coveo, so the Coveo exception (section 12) is unchanged.
  - King & Spalding: `/sitemap.xml` (whole site, ~6,650 URLs, ~1.6 MB); releases under `/about/news/` (case varies), dated by lastmod only.
  - Simpson Thacher: WordPress, newest posts in `/post-sitemap1.xml` (lastmod per URL). Its robots.txt now disallows only `/wp-admin/`.
- **Filter:** a hire word (join(s), adds, welcomes, hires), the firm's own name (drops client news such as "coreweave-joins-..."), and no deal words (advises, represents). Last 30 days only.
- **Dates:** the month in the URL is preferred (it never changes); lastmod is used otherwise, and changes if a page is edited. Simpson Thacher's older posts carry November 2026 lastmods from its site migration, which the 30-day window keeps out.
- **Limits:** headlines often don't name the partner ("Prominent Private Equity M&A Partner Joins Latham in New York"), releases cover arrivals only, and many aren't M&A. So announcements are listed in the report for reading, tagged M&A when the headline says so, and never turned into events.
- **Linking to partners (step 2):** when a headline names someone (first name, then last name, at most two words apart), the report links the release to that person: on the announcement card ("On King & Spalding's list: Dickson C. Chin") and on any JOINED, MOVED or POSSIBLE_MOVE card at that firm ("Announced by ..."). On run 27's data, 4 of the 24 releases name a listed partner, all at King & Spalding (Dickson C. Chin, Mark Seidman, Ian Bagshaw, Craig Liam Fagan); none matches a change, because all four were already in K&S's first snapshot (run 22).
- **First live run (run 26):** 24 announcements in 5 requests (Simpson Thacher 8, Latham 7, Kirkland 6, K&S 3), including Simpson Thacher adding M&A partners in Dallas and Kirkland's 40-lawyer PE/M&A group from Weil.
- **Follow-up done:** the rebuild did make Simpson Thacher's directory collectible; see section 4.

---

## Real-world validation

Known facts checked against Orbit's stored Cravath snapshot (run 5, 18 Nov 2026, 65 partners).

- **Aaron M. Gruber** (Cravath co-head of M&A): independently confirmed present in our Cravath list (New York, `person_key` 2242). Source: [Cravath profile](https://www.cravath.com/people/aaron-m-gruber.html).
- **Iliana Karaoglan:** Weil → Simpson Thacher (Jun 2025, [Simpson Thacher announcement](https://www.stblaw.com/about-us/news/view/2025/06/02/simpson-thacher-bolsters-m-a-practice-in-new-york-with-rising-star)) → Weil (Jun 2026, [Weil announcement](https://www.weil.com/articles/iliana-karaoglan-rejoins-weils-mergers-acquisitions-practice)) → Cravath (confirmed on her [Cravath profile](https://www.cravath.com/people/iliana-karaoglan.html), 18 Nov 2026). Present in our Cravath list (New York, `person_key` 35943). Weil: not in any of Orbit's Weil M&A/PE partner snapshots (18–19 Nov 2026), so Weil's directory no longer lists her there.
