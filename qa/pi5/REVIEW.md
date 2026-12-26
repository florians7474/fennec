# Pi 5 · v1.4 development review

**Release blocked.** The home screen can be tested independently with synthetic inputs. Full module isolation remains unverified. No SD image or tag is part of this review.

Baseline [v1.3](https://github.com/florians7474/fennec/commit/d6663cab709f17e407f129c0044f4c6e1fe1d246). The [test instructions](README.md) describe the fixtures and limitations. The comparison uses the same 72 test IDs and assertions. No previous pass became a failure.

| Offline checks | v1.3 passed | v1.4 passed | v1.4 open |
|---|---:|---:|---:|
| Source, templates and isolated functions | 25/36 | 34/36 | 2 |
| Chromium at 480 × 320 | 30/36 | 36/36 | 0 |
| Total | 55/72 | 70/72 | 2 |

## Open requirements

1. **Startup isolation.** Six mandatory local imports remain. Dropping one placeholder at a time interrupted all six import-only simulations. This is a conservative source check, not six failed boots.
2. **Lifecycle isolation.** Five handlers reference a shared stop operation. Static references alone do not prove that every invocation interrupts another app. Existing interlocks are unchanged. Simultaneous use and process independence are unverified.

## Changes and evidence

| Original finding | Observed outcome in this branch |
|---|---|
| Display setup depends on optional configuration | The display step precedes the guard. Provisioning retains the guard. Source inspection only. |
| Kiosk accepts failed HTTP requests or waits without a deadline | Both profiles use bounded probes and a local error page with Retry. Shell tests substitute all commands. |
| Counter timeout | A synthetic I/O timeout returns an inert home page with Reload. No false zero. |
| Status summary timeout | Same fallback, without tile links or scripts. |
| Failed power request leaves the dialog stuck | A rejected command returns 503. The dialog reports uncertainty and keeps Cancel available. No power command ran. |
| Reading home clears shared selection | The selection is only adjusted for display. This does not establish lifecycle consistency after a service stops. |
| Two connection reads on one page load | One snapshot supplies the decision and the view. |
| Stale activity text | Unavailable badge data clears the stale label. |
| Stale connection | A failed refresh removes the success colour and displays Unknown. |
| HTTP error body treated as success | HTTP errors are rejected before applying JSON. |
| Overlapping refreshes | A pending read is invalidated on overlap. Each indicator has its own deadline. |
| Late reply overrides the display | A late reply cannot reapply an obsolete state. |
| Echo count lacks time context | The visible caption says “at load”. A simulated change in another badge does not change this count. |
| Incomplete shell syntax validation | Separate syntax checks for the three source scripts and display scripts. |
| Documentation promises every module is operational | The README distinguishes development status and shared controls. |

## Further evidence and limits

The 12 additional recovery tests cover the power response contract with a fake subprocess, error rendering, the snapshot caption, the display guard and both kiosk scripts. They are separate from the 72 baseline checks. Nine dialog controls fit at 480 × 320, 640 × 480 and 1280 × 720 in desktop Chromium with simulated touch.

Both summary fallbacks handle raised I/O errors. They do not impose a deadline on a blocked Python call or guarantee that other apps remain accessible during a summary outage. The browser tests intercept all requests. They establish neither real Scoutchi–Echo exchange nor runtime independence.

Before release, record a physical Pi 5 cold boot, panel orientation and touch accuracy, the offline error screen, lock and unlock, and recovery after a failed request. No board, live backend or real peripheral was used in this offline review. This is a self-review.

## Scoped recovery follow-up on the same v1.4 branch

The owner reported successful operation of the prior branch snapshot (`232305f`) on the Raspberry Pi 5. Per-case bench records were not supplied. This follow-up extends only the inert recovery view for an I/O failure in the home connection or summary provider. The local view offers existing PIN and system password settings links and a reload link. Remote and unspecified contexts offer only reload. No authentication guard, settings endpoint, application lifecycle logic or engine import was changed. The user interface does not expose app controls, inferred counts, or active indicators in this view. Full backend startup failure still uses the existing kiosk fallback.

The 72 original assertions and the 12 recovery assertions are retained. The two architecture findings remain open. The additional four core checks cover the missing connection snapshot, local and remote links, and the default when locality is unspecified. The six display checks exercise mock navigation and focus on three screen sizes. They never submit real settings changes or open a real backend. Device validation of this follow-up is still pending.

| Follow-up evidence | Result |
|---|---:|
| Original core suite (unchanged) | 34/36 |
| Original display suite (unchanged) | 36/36 |
| Previous recovery suite (unchanged) | 12/12 |
| Recovery settings, new synthetic checks | 4/4 |
| Recovery display, new synthetic checks | 6/6 |

Every previously passing test still passes. The new core checks detect the original missing connection-fallback and local settings-link defects on `232305f` (one error and two failed subcases on that snapshot). On the follow-up all pass. The original source-architecture tests remain unchanged and continue to report the two known failures. No claim is made of full application or process isolation.

## Exclusive activity policy clarified

The owner clarified that a read-only viewer may remain accessible during an activity, while conflicting active operations must be mutually exclusive. The original source heuristic requiring zero calls to a shared stop function no longer represents that design requirement. Its assertion and result are retained for historical comparison. Presence of a shared stop call does not prove that the preceding operation actually stopped or that every transition is covered.

The shared stop guard previously discarded the boolean result of each stop request. It now refuses the encompassing request (HTTP 503) if no stop target exists or if any of the existing stop requests returned failure. The other existing stop requests are still attempted in their original order. Success behavior is unchanged. No new start operations, new stop call sites, engine changes, viewer data changes or new lifecycle automation were introduced.

The regression checks exercise a generic dummy service mapping and mocked stop outcomes. On the preceding commit `4df34a8`, five of the six initial assertions failed and the existing success assertion passed. On this follow-up, all six pass. A seventh conservative source assertion confirms direct callers do not enclose the stop request in a local catch. These checks do not prove that a successful command implies complete process exit, cover thread-backed activities, or establish that a previous activity is stopped on every possible transition. The existing read-only view checks remain unchanged. Live concurrent operation and complete lifecycle exclusivity remain unverified. Only the guard failure behavior is validated here.

The mock-only stop safety tests are also executed by the existing CI workflow. Earlier checks have not been removed or weakened.

## Strict exclusive activity admission follow-up

The owner reported successful operation of `e9fb3d7` on the Pi 5 and asked for strict exclusivity with the Echo consultation view accessible during Scoutchi activity. The defensive follow-up adds a denial-only local admission check and serializes the existing activity-changing requests using a process-local nonblocking lock. It does not add automated start, stop, retry or handoff operations. Existing operation calls are unchanged. Where the old code already attempts a stop before a launch, the local state check follows that stop and precedes the existing launch. A conflicting or unknown peer state blocks the request. A possible asynchronous start is reserved until observed busy or a successful existing stop has confirmed the owner idle. The passive Echo view does not acquire the transition lock or invoke the admission check.

| Application | Scope of new restriction |
|---|---|
| Echo | Passive consultation is outside transition admission. No real data exchange was tested. |
| Scoutchi, Bjorn, Mirage, Sly, Sentry, Mole | Existing local launch/action sites have an additional refusal based on locally managed service/flag observations; no new lifecycle automation. |
| Hugin | The existing remote activity initiation requests are refused because no authoritative remote stop observation is available locally. Consultation remains accessible. |

The local query treats unavailable or malformed status as unknown. It never contacts a remote service, observes operational data, or modifies system services. A service's explicit `not-found` and `inactive` status is idle evidence only on a successful query. A failed query or ambiguous state may conservatively block launches. Asynchronous activity may also remain blocked if its start was never observed and no stop can be confirmed. A process-local lock and reservation do not cover external programs, multiple independent launcher processes or pre-existing remote sessions. Stop success/status observations do not constitute independent proof of absence of orphan child processes. Real Pi 5 behavior and end-to-end operation exclusivity are unverified. In particular this is a deliberate restriction of Hugin remote actions, not a fully functional runtime validation of all eight applications.

| Regression evidence | Result |
|---|---:|
| Original core suite (unchanged) | 34/36 |
| Original display suite (unchanged) | 36/36 |
| Earlier recovery suites | 22/22 |
| Shared stop guard | 7/7 |
| Exclusive activity admission, mock-only checks | 23/23 |

All 99 earlier passing checks still pass. The original two source findings are retained for comparison. The requirement for zero shared stop calls is incompatible with the clarified exclusivity rule and is not treated as an acceptance criterion; the optional-import finding remains open. The new tests cover conflict and unknown outcomes for every ordered pair of the six local owners (30 each), the remote refusal, read-only status parsing, serialization, uncertain starts, and the isolated Echo-view exception with Scoutchi busy. Physical tests of the new safety guard are still required.

## Scoutchi and existing central Journal display follow-up

Scope is limited to two HTML templates and offline regression fixtures. The existing operational services, endpoints, selection and exclusivity logic, and application dependencies were not modified. The eight Scoutchi display findings are addressed as follows.

| Finding | Change |
|---|---|
| Stale active display after loss of status | Initial and unavailable states are explicitly unconfirmed; obsolete labels and counts are withdrawn. |
| HTTP error bodies accepted as status | Require a successful HTTP response and a valid state shape. |
| Overlapping and late replies | Allow one pending read, impose a six-second deadline, and ignore responses from expired requests. |
| Disabled link remained keyboard-accessible | Remove the navigation target and keyboard focus when status does not permit the control. |
| Undersized back control | At least 44 CSS pixels in both dimensions, with a visible keyboard focus indication. |
| Undersized main control | At least 44 CSS pixels high, with a visible focus indication. |
| Fixed 480 × 320 content area | Responsive scrollable layout tested at 480 × 320, 640 × 480 and 1280 × 720. |
| Rotating unverified operational captions | Display only neutral captions supported by the last confirmed activity state. Keep the existing mascot sprites and respect reduced-motion preferences. |

The owner identified the existing Power → Logs → Journal view as the future central location for hardware diagnostics. The current follow-up preserves its location, filter, records and data source. It improves touch targets, accessible filter state, and the clear-request confirmation and failure feedback. Reload occurs only after the existing endpoint reports success; the UI cannot independently verify persistence or deletion. Hardware diagnosis and demonstration mode are explicitly deferred. No new event producer or collection path was introduced.

All browser requests in the 19 new checks are mocked. Two selected new assertions also fail against the previous snapshot, confirming that they detect the old fixed-width Scoutchi layout and the missing accessible Journal filter state. The original source-architecture assertions remain unchanged. The local browser tests are not part of the existing GitHub CI pipeline; its existing compilation, smoke and guard tests remain configured independently. No claim is made of live hardware, process-level isolation, resource usage, or full device operation.

| Local regression evidence | Pass / total |
|---|---:|
| Original core suite | 34/36 |
| Original display suite | 36/36 |
| Earlier recovery suites | 22/22 |
| Shared stop guard | 7/7 |
| Exclusive activity admission | 23/23 |
| New Scoutchi display checks | 11/11 |
| New central Journal checks | 8/8 |
| Total | 141/143 |

Every previously passing assertion remains passing. The two unchanged source findings are the historical shared-stop heuristic (superseded by the clarified exclusivity rule) and the open mandatory-local-import finding. The two are retained visibly rather than hidden by changing the test count. Latest physical Pi 5 validation is pending.

## Startup-failure boundary and architecture policy follow-up

Baseline for this follow-up: `da4c86ff468724bce9bad594c9408e1847447497`.
The historical two findings are distinct: a genuine launcher startup failure
when a required feature module cannot load, and a zero-shared-stop source
heuristic superseded by the owner's explicit exclusive-activity rule.

### Decision

Retain the normal import order and all existing runtime routes, engines,
authentication, service control, stop/admission logic and passive Echo view.
At the direct service entry point, any exception raised by the six feature
imports prevents normal launcher initialization and enters a separate
loopback-only, inert startup-failure response. HTTP 503 explicitly signals
unavailability; the existing kiosk fallback remains applicable and its Retry
link may reach the local recovery page. No activity can be initiated through
this surface; all other paths and mutating requests are rejected. A restart
after correcting the installation is required; the launcher does not
automatically retry the failed components. Imported callers retain the
original exception semantics. The service log receives a generic initial
failure message without raw exception details. No new hardware-diagnostic
feature, event collection or demonstration mode is introduced.

This is a fail-closed startup boundary, **not** per-feature lazy loading or
complete process isolation. Normal operation still requires the existing
six imports to succeed; other applications (including the Echo consultation
view) are not made available through the recovery surface. Errors outside
the guarded import block remain subject to the earlier kiosk fallback.
No guarantee is made about side effects of imports already completed,
external processes, or full startup on a physical Raspberry Pi.

The shared-stop heuristic is replaced by a scoped source assertion:
every direct shared-stop caller must belong to the already serialized
transition set, read-only views must not call it, and the admission lock
must retain its acquire/release wiring. The existing mock stop and admission
tests are unchanged and exercised separately. No production lifecycle
changes were needed for this policy correction. A synthetic unregistered
caller fails the new assertion. The old zero-stop test remains reproducible
from the previous revision; its continued failure is not concealed or treated
as an operational regression. The comparison tool labels both test migrations
explicitly rather than reporting them as fixed original assertions.

The normal feature-import order and fallback behavior are tested with inert
module placeholders, including one missing component at a time (all six),
an initialization error, an interrupt, and import-as-library behavior.
The WSGI recovery response is checked in memory, and the listener is mocked
to verify loopback binding. The new guard assertion fails on the previous
snapshot. No network listener, live engine or operational activity is used
by these tests. The current policy and recovery fixtures are also wired into CI.

| Current local regression evidence | Pass / total |
|---|---:|
| Core, with two explicit test migrations | 36/36 |
| Original display suite | 36/36 |
| Earlier recovery suites | 22/22 |
| Shared stop guard | 7/7 |
| Exclusive activity admission (including passive Echo consultation with Scoutchi busy) | 23/23 |
| Scoutchi display | 11/11 |
| Central Journal display | 8/8 |
| Startup recovery and current policy checks | 13/13 |
| Total current test executions | 156/156 |

The previous core suite was also executed without changing its assertions:
35/36, with only the superseded zero-stop heuristic failing. This is separate
historical comparison evidence, not an additional 36 tests in the current
count. Every previously passing test retains its passing result. There are
156 current test executions, including the deliberate CI repeat of the revised
policy assertion. No physical Pi 5 boot, peripheral test, actual concurrent
application operation, process exit or real Scoutchi–Echo exchange was
performed. The runtime-independence requirement and latest device validation
remain unverified. No tag or release is created by this follow-up.

## Scoutchi and Echo reliability / session summary follow-up

Baseline: `b06987bfacf3e379660e57cc8b51bed4ec2445f9`. The user requested
the reliability and interface work and a synthetic session history, with
no additional retention rules or Fennec OS archival design. No capture
engine, radio service script, data producer, application admission policy,
or cross-application operational exchange was modified.

| Finding | Scoped resolution |
|---|---|
| Scoutchi state-query error previously appeared idle | Only explicit successful active and explicit inactive observations are accepted; ambiguous status is unknown, and the existing action is refused when status is unknown. |
| Missing/malformed statistics appeared as zero | The compatible numeric response includes an explicit availability flag; the UI withdraws statistics when unavailable, including the recent list, and keeps confirmed activity state separate. |
| Stop request could be incorrectly logged as successful | Existing stop acknowledgement must succeed and the existing state observation must confirm inactive. Otherwise retain selection and show/log a generic unconfirmed outcome. No new start, stop, retry or transition is introduced. |
| Suppressed action error | Fixed, allowlisted feedback in the Scoutchi display; no raw exception or operational data added. |
| Echo GPS indicator accepted stale, invalid or HTTP-error readings | Status read is bounded and fails closed. Missing information clears the old green state. No new GPS source or collection mechanism. |
| Absent/corrupt observation file appeared empty | Dict-compatible reader marks availability; map and home count explicitly identify unavailable data, and the existing Journal distinguishes unavailable from zero records. |
| Untrusted map label interpreted as HTML | Popup text is built as DOM text nodes, including failure feedback; no new input or data source. |
| Prior low risk displayed as confirmed robust | Risk view uses neutral/unverified presentation for other assessments; no new risk rules, per-network freshness fields, rankings, or classifications. The map explicitly identifies a page-load snapshot. |
| Offline download claimed success despite partial failure / public provider prefetch disallowed | Existing public-provider area prefetch endpoint refuses requests, and Offline is informational. Existing map cache and normal interactive tile requests remain. No new provider or bulk mode; public offline prefetch requires a separate authorized solution under the OSM Tile Usage Policy. |
| Echo small touch targets | Back, Offline, view and zoom controls are enlarged; attribution kept visible in the simulated 480 × 320 view. |
| Session duration and history | Scoutchi derives journal-record intervals from fixed existing lifecycle events only. An absent, uncertain or incomplete interval is visibly not confirmed; no raw messages, target identifiers, geographic information, or operational statistics are included. |

The journal remains the sole persistent source for the derived history. There
is no new retention, archive, database, mission tracking, or deletion action.
History follows the existing central journal's existing limits and clearing
behavior. Durations describe journal-record intervals rather than
independently measured uptime. A confirmed service observation is not a
confirmation that every process has exited. No physical concurrent-operation,
radio, actual GPS, thermal, autonomy, or throughput test was performed.
The review is a self-review.

The existing 156 test executions retain their pass results. The only change
to the core test adapter is permitting the reviewed read-only getattr call
for the home observation-source availability flag; its existing assertions
and identifiers are unchanged. The new core tests simulate service-query
failure, unavailable data, stop acknowledgement failure, inactive evidence,
public prefetch refusal, and neutral session records; no real service or
external request runs. The new Chromium tests mock all status responses and
verify late reply rejection, missing data, neutral risk presentation, inert
markup, original cache information, and touch targets at 320 × 480,
480 × 320, 640 × 480 and 1280 × 720, plus Scoutchi error, statistics,
duration and read-only history. One early popup fixture ran before map layout
initialization; the fixture now waits for the map to be ready and passes
without changing the production popup to satisfy the test. The browser
fixtures do not contact actual networks, use live records or submit actions.

| Current local regression evidence | Pass / total |
|---|---:|
| Core | 36/36 |
| Original display suite | 36/36 |
| Earlier recovery suites | 22/22 |
| Shared stop guard | 7/7 |
| Exclusive activity admission | 23/23 |
| Previous Scoutchi and Journal display | 19/19 |
| Previous startup recovery / policy | 13/13 |
| New Scoutchi / Echo status, stop acknowledgement, read-only summary | 19/19 |
| New Scoutchi / Echo display | 17/17 |
| Total current test executions | 192/192 |

The previous explicitly superseded zero-stop source heuristic remains part
of the historical baseline, not the current policy. Device validation and
full process independence remain unverified. No new version, branch, tag,
or SD image is part of the change.

## Sly defensive state, display and session-history follow-up

Scope: existing Sly screens, read-only status observations, truthful
stop acknowledgements, protective admission checks and fixed lifecycle
journal markers. Existing engine processing, sensitive record persistence,
export/download implementation, other applications and journal retention
policy are not changed. The UI does not treat an interrupted, unavailable or
incomplete test as proof of robustness. Stored legacy verdicts are not
rewritten. The current candidate and WPS log/key are collapsed by default;
existing non-display storage and access are not changed by this measure.
The status responses prohibit caching. No new credential or diagnostic
store is introduced.

| Finding | Defensive correction |
|---|---|
| Premature stop success | Observe tracked worker/process; report unconfirmed otherwise. |
| Stale state | Clear obsolete status and sensitive display on failed reads. |
| HTTP errors | Reject non-success status before interpreting JSON. |
| Overlapping and late requests | Single logical poll, deadlines, ignore expired response and pre-stop epoch. |
| Stop UI stuck | Manual control is restored after a failed acknowledgement. |
| False robust terminal / journal outcome | Interrupted and inconclusive results are neutral. |
| WPS error treated as idle | Tri-state systemd observation and no inferred terminal result. |
| Raw HTML insertion | Construct text nodes and fixed classes. |
| Sensitive display | Collapsed data and no caching for status responses; no persistence policy change. |
| Fixed screen dimensions | Responsive view with 44 px navigation/stop controls. |
| Session records | Read-only summary from fixed neutral markers in the existing journal. |

The admission guard refuses a new Sly activity until observed local activity
is idle. The stop check covers the stored worker and process handles, not
independent proof of all descendants' exit. WPS service state may remain
unknown (e.g. failure to query systemd). No automatic retry or extra stop
command was added. Session history is best-effort: a session may remain
incomplete if its terminal state is never observed, the journal is cleared,
or the application restarts. Recorded intervals are not measured uptime.
No retention change is made; historical entries before this change cannot
be reconstructed. There is no physical Raspberry Pi validation.

Local regression evidence: 192/192 previously established checks plus
17/17 new isolated defensive-state/history checks and 16/16 new offline
browser checks (225/225). The UI fixtures cover 480x320, 640x480 and
1280x720. No live engine or radio activity was exercised.

## Mirage defensive-only regression follow-up

Scope: existing launcher views, protective admission for existing portal-edit
requests, read-only local observations and stop acknowledgement, metadata
validation, failure reporting and preview isolation. No operating portal,
network/radio program, theme, capture mechanism, database schema, storage
or retention policy is modified. No session history, new collection path,
new action, automatic start/stop retry or demonstration mode is introduced.
The existing scoped data query and successful-view field mapping are retained.

| Defect | Correction |
|---|---|
| Stop command failure could clear the selected activity | Only clear after successful existing commands and observed idle state; show explicit unconfirmed status otherwise. |
| Unknown service state could look idle | Neutral unknown display; preserve explicit stop and read-only portal access. No new activity controls on that view. |
| Existing portal changes could race a lifecycle transition | Serialize those requests and require confirmed idle observations of both local service units. |
| Invalid metadata could crash the display or be treated as valid | Check shape and field types; reject malformed metadata; do not make operational changes based on it. |
| Missing/unavailable read could be misreported as empty | Return unavailable when local source evidence is missing; clear stale displays on errors. |
| HTTP errors, overlapping reads and delayed replies | Validate existing status responses, bound requests, ignore expired replies; no extra retries. |
| Unscoped legacy credential-read fallback | Reject reads if the existing network context cannot be established; do not delete, migrate, expose or rewrite legacy data. |
| Sensitive response cache | No-store on existing status reads. Existing storage is unchanged. |
| Preview content could request unrelated application resources | Browser sandbox on content responses and scope resource policy to the preview subtree. The operational portal is unchanged. |
| Fixed viewport and small back/stop controls | Preserve original layout; responsive viewport, accessible defensive navigation. |

The old legacy database fallback that could display records from other
contexts is deliberately refused; an older schema without network association
cannot be read via this contextual view. Legacy files are retained unchanged.
The preview sandbox is not a guarantee of full application isolation; the
offline browser fixture verifies local CSS, denial of an unrelated resource
and blocked scripting only. Observed inactive systemd units are not proof of
all descendants' exit. The actual Raspberry Pi, live data flow, portal
installation, real preview files and radio operations remain unverified.

Local regression evidence: 225/225 earlier checks plus 18/18 new isolated
defensive checks and 11/11 offline browser checks (254/254). Browser fixtures
include 480x320, 640x480 and 1280x720. No live activity is exercised.

## Bjorn/Hugin five selected defensive integration findings

The user explicitly selected the five confirmed findings and excluded the
three further review observations. The external Bjorn application, installer
and systemd service files, readiness probe, file permissions and remote
Hugin lifecycle policy remain unmodified. No network activity, task execution,
extra automatic start/stop, or retry is introduced. Hugin's existing
read-only data interpretation is preserved; only availability and unknown
counter display change.

| Confirmed defect | Defensive correction |
|---|---|
| Failed existing Bjorn start calls reported as success | Aggregate existing acknowledgements, preserve the existing command sequence, and report unconfirmed on any failure without claiming ownership or success. |
| Passive Bjorn view rewrote the selected activity | Read the existing selection, without assigning it from the view. |
| Start was shown during a selected pending state | Existing Stop control has explicit stop-only intent, including on an inconsistent selection; it cannot start an activity or clear another app's selection. |
| Unavailable device CSV looked like an empty successful read | List-compatible availability marker and distinct unavailable/empty labels. |
| Invalid statistics appeared as true zero | Dict-compatible availability marker, invalid or missing individual counters represented as unknown; true zeros preserved. |

If an existing start command only partially succeeds, the selection is not
reassigned and no success is claimed. The user can explicitly stop the
observed activity. This is not a new readiness mechanism. The status of
actual descendant processes and physical Raspberry Pi remain unverified.
No external program, service, network or real data source was exercised by
the new tests.

Local regression evidence: 254/254 earlier checks plus 13/13 isolated
defensive checks and 10/10 offline browser checks (277/277).

## Hugin: thirteen selected defensive findings

Scope: existing v1.4 stability branch only; excludes the user's diagnostic
password display, external Bjorn, its readiness and file permissions,
remote lifecycle and all operational execution, connection and transfer logic.

| Finding | Defensive correction / evidence |
|---|---|
| Report attributed to contradictory or absent identity | Exclude ambiguous existing matches; source report unchanged. |
| Unavailable report looks empty | Availability flag and unavailable message. |
| Incomplete report implies negative finding | Neutral "No finding recorded for this entry". |
| Corrupt history overwritten | Refuse overwrite on malformed or unreadable history; atomic local replacement on existing valid writes. |
| Configuration protection error suppressed | Private temporary file protected before the write; replace only after a successful write, propagate errors. |
| Unknown device state looks offline | Separate display label, preserve underlying boolean and existing sorting. |
| Unknown action status looks completed | Neutral unknown label except existing explicit completion/success/failure states. |
| Unavailable output directory looks empty | List availability flag; preserve partial visible rows. |
| Listed file rejected by existing confinement | Apply same path check before listing; no broader read access. |
| Failed text preview looks unsupported | Separate failure message; existing retrieval unchanged. |
| Unavailable history looks empty | Distinguish missing, valid empty, and unavailable history. |
| Malformed history produces phantom rows | Validate list and required record shape; keep original file. |
| Passive views fixed to 480x320; small Back control | Responsive passive views and 44x44 minimum Back target. |

Existing files, storage schema, 100-entry limit and diagnostic password
display are unchanged in normal operation. When the history cannot be
read or validated, it is not appended to until its existing contents can
be read correctly. File listing checks confinement, not real filesystem
permissions or remote access. No change to report/download access policy,
operational correlation algorithms, or connection/run/session handlers.
Cache behavior was only a static observation in the review and is not
changed by this selected correction set. No actual Pi, external application,
network or real records are used by the new checks; physical validation
remains outstanding.

Local regression matrix: 277 earlier checks, 21 new isolated checks and
14 new offline browser checks. The browser checks cover 480x320, 640x480
and 1280x720. See current CI for the commit's CI result.

## Sentry: eighteen selected defensive findings

Base: d9bf5fe0c491e2ca58b129ed00606dd8d41a5d30, v1.4 stability branch.
The existing network helpers, capture parser, capture settings, service
commands, retention policy and other operational engines are unchanged.
Changes to the shared launcher are limited to Sentry's conservative activity
observation, discovery admission and its existing views/local data.

| Finding | Defensive correction |
|---|---|
| 1. Start claims success for exited process | Verify local process observation; unknown on failure and no automatic retry. |
| 2. Unexpected exit appears active | EOF or failed process observation is unknown, not idle. |
| 3. Stop falsely claims success | Require acknowledgement of existing graceful local exit; failed or forced stop keeps state unknown and selection intact. |
| 4. Discovery outside exclusivity guard | Existing transition guard with no start reservation; refuse a conflicting or unconfirmed active scan. |
| 5. DNS control claims unconfirmed setting | Check existing helper return code, display unknown on failure; no command or rule change. |
| 6. Unknown status shown as idle | Only confirmed idle can offer the existing start path. Explicit Stop remains available. |
| 7. Failed discovery appears empty | Distinct unavailable observation. |
| 8. Failed port scan appears empty | Distinct unavailable observation. |
| 9. Invalid JSON overwritten | Sentry-only validated atomic replacement, previous revision checked; original file retained on failure. |
| 10. Shape/write errors disrupt views | Generic unavailable or write-not-confirmed status; keep existing data and dirty state. |
| 11. Concurrent ownership edits lost | Serialize existing local metadata read/modify/write. |
| 12. Stale cache across identities | Reuse only already observed context and locally observed device identity; stale context refused. |
| 13. Ambiguous network fallback | No fallback attachment to ambiguous keys; legacy records untouched, no migration. |
| 14. Failed history looks empty or current | Explicit unavailable message; no unqualified stale rows. |
| 15. Failed ownership/name edits look successful | Apply local UI change only after acknowledgement; keep failed rename dialog open. |
| 16. Past VPN observation shown as current | Historical indication only; no full-tunnel claim. |
| 17. External label treated as HTML | Text-only display. |
| 18. Fixed passive viewport | Responsive views and 44x44 Back navigation. |

Restrictions are deliberate: an unconfirmed stop does not release admission;
observed local process exit does not prove all descendants or resource cleanup.
On unexpected exit or forced termination, exclusivity remains blocked until
the state can be resolved; physical Pi behavior remains unverified. When a
network or device cannot be attributed from the existing observations, do not
display or append contextual history; a fresh confirmed scan is required.
Live records are never attributed to a different or newly unconfirmed identity
during a Watch. Ambiguous legacy network-key records are left in place, not
reassigned, migrated or deleted. Existing history writes keep their previous
cadence and no new retention or automatic collection is introduced.
Only existing Sentry local JSON replacements use private temporary files.
The controls do not establish remote/network readiness, effective DNS behavior,
or actual network cleanup. No live traffic or services are tested.

Regression matrix: 312 earlier checks, 27 new isolated checks and 15 new
offline browser checks, including 480x320, 640x480 and 1280x720 fixtures.
