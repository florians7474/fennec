# Fennec Pi 5 · Launcher regression suite

Baseline — florians7474/fennec at d6663cab709f17e407f129c0044f4c6e1fe1d246 (v1.3).
Use a trusted, disposable local copy. No update, installation on a board, administrator rights or active network is needed for the test run.

## Run

Use Python 3.11+ on Linux with Bash, Jinja2 and Playwright's Python package and a compatible Chromium. Tested here with Jinja2 3.1.6 and Playwright 1.62.0. The optional CHROMIUM_PATH variable selects an installed Chromium binary. The optional JINJA_PYTHON variable selects a Python interpreter with Jinja2 for browser fixture rendering.

From the repository root, use fresh report filenames outside the checkout. The original v1.3 baseline remains unchanged. The current 72-check suite includes two explicitly migrated architecture assertions (see below); the other 70 assertions are unchanged. The separate recovery tests supplement them.

    python3 -B qa/pi5/run.py . --group core --out ../core-new.json
    python3 -B qa/pi5/run.py . --group display --out ../display-new.json
    python3 -B qa/pi5/compare.py ../core-new.json
    python3 -B qa/pi5/compare.py ../display-new.json
    FENNEC_ROOT=. python3 -B qa/pi5/recovery.py

Use --group all when both dependencies are in the same interpreter. Run with a standard desktop Chromium or its headless equivalent. Do not run these tests as root. The tests do not require a Git checkout with write permissions.

## Interpretation

An exit code of 0 means every executed assertion passed. An exit code of 1 means at least one assertion failed. Code 2 from the runner means errors or skips. Review console output for environment or import failures. Compare checks missing and newly failing tests separately. The baseline intentionally records open issues. It is not a waiver, and a baseline match is not a release approval. Fix the underlying requirement or document an explicit decision before changing a policy test.

The core tests parse source and templates. Only the reviewed home function body is extracted for isolated behavior checks. Its decorators and module initialization are excluded, external providers are replaced by test doubles, and no Fennec backend is imported. It is a trusted-code adapter, not a secure sandbox. Future changes to the home function require adapter review. A timeout is injected directly at the display boundary. The original providers may handle individual faults internally. The module-import and lifecycle checks are conservative source heuristics. The original count check flags the old markup. A separate recovery assertion checks for an explicit snapshot caption in rendered HTML.

The display tests intercept requests in offline browser contexts and use rendered fixtures at 480 x 320. Periodic calls are stepped manually. Power actions receive a synthetic HTTP 503. They do not operate the machine. The keyboard runs on plain dummy text fields. The empty viewer uses inert HTML without JavaScript. No device peripherals, real records, radio activity, credentials, or external network services are exercised.

The supplied baseline contains the first run of each group on v1.3. See [the v1.4 review](REVIEW.md) for results and gaps. Existing upstream CI results are separate. No claim is made about complete device behavior, attack features, real data flows or hardware reliability.

## Supplemental probe

    python3 -B qa/pi5/check_imports.py .

This probe now runs the same five mock-only ImportGuard tests as the startup-recovery suite below. It never loads feature implementations. Do not count this subset twice.

## Recovery settings on v1.4

Run the additional inert-view tests without importing the live backend.

    FENNEC_ROOT=. python3 -B qa/pi5/test_recovery_settings.py
    FENNEC_ROOT=. python3 -B qa/pi5/recovery_display.py

The second command uses the same Chromium and Jinja interpreter options as the earlier display tests. It checks link bounds, keyboard focus and mocked GET navigation on local and remote recovery fixtures at three viewport sizes. Real setting mutations, engine loading, and hardware are outside these tests.

## Shared stop safety (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_stop_safety.py

The test extracts only the generic stop guard and uses dummy service names and mock command outcomes. It never imports an operational engine or issues a real service command. It checks refusal on missing targets and failed stop results, unchanged ordering on the existing success path, and the absence of an enclosing catch in direct callers. This does not establish process exit, new activity eligibility, or coverage of every request path.

## Exclusive activity admission (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_activity_safety.py

The tests use only synthetic unit states, dummy systemd command results, in-memory reservations and isolated request hooks. They cover every ordered pair of the six locally observed application owners, missing evidence, the unverified remote owner, and access to a passive view while a local activity is busy. No real service or remote activity is launched, stopped or queried. This test is also part of CI.

## Scoutchi and central Journal display regressions (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/scoutchi_display.py

Use the same Chromium and Jinja interpreter options as the recovery display tests. The 19 browser checks use offline fixtures and mocked fetch responses exclusively. They cover unconfirmed, malformed, failed and late status responses, focus and disabled control behavior, state captions, reduced motion and responsive touch targets, plus the Journal's alert filter and confirmed, canceled, failed and duplicate clear requests. The clear request never deletes any real entries. No live activity is started or stopped. The new tests do not require hardware and do not exercise capture logic, operational engines, or data exchange. No diagnostic hardware feature or demonstration mode is included.


## Startup recovery and current architecture policy (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_startup_recovery.py

The launcher requires all six existing feature imports for normal operation.
If one raises an exception at the direct service entry point, a loopback-only
inert recovery surface responds with HTTP 503 rather than entering the normal
launcher with incomplete dependencies. It exposes no application routes,
records, settings or controls. The original kiosk failure/retry behavior
continues to apply. Correct the underlying installation issue and restart
the service to leave recovery; there is no automatic feature retry.

The 13 supplemental checks use mocked module imports, an extracted import
guard, in-memory WSGI requests, a mocked server constructor and synthetic
source assertions. The tests do not bind a real network socket, load a live
engine, or perform a real device action. They check all six simulated missing
components, initialization failure, propagation for library imports,
interrupts, unchanged normal import order, HTTP error and denial semantics,
loopback binding, and sensitivity of the revised architecture policy. The
current shared-stop policy is also checked in the core suite; its repeat
here ensures the existing CI workflow exercises that policy. These checks
are part of CI. No hardware diagnosis or demonstration mode is introduced.

Two original test IDs have explicit successors:
- `test_optional_imports_isolated` becomes
  `test_feature_imports_guarded_before_launcher` (guarded failure and inert
  recovery, not proof of per-feature runtime isolation).
- `test_no_shared_stop_in_other_handlers` becomes
  `test_shared_stop_confined_to_serialized_transitions` (explicit exclusive
  activity policy, with read-only views outside the stop and lock paths).
  A synthetic unauthorized caller is a negative control.

The comparison tool reports these migrations separately as `superseded`, not
as fixed original assertions. The previous revision retains the exact original
suite and baseline. The original suite was also re-executed against this
change for comparison; its zero-shared-stop heuristic still fails by design.
See REVIEW.md for the evidence and release gaps.

## Scoutchi and Echo reliability / journal summaries (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_scout_echo_safety.py
    FENNEC_ROOT=. python3 -B qa/pi5/scout_echo_display.py

The 19 backend checks use only inert mocks, extracted reviewed functions and
the pure journal summary helper. The 17 browser checks use the same headless
Chromium and Jinja interpreter options as the earlier display tests; all
requests are intercepted or mocked. The fixtures do not load live engines,
execute service commands, contact GPS/OSM services, or access real records.
The backend checks also run in CI.

The existing lifecycle journal is the source of the session summary; it is
not an independently verified uptime record. Entries without a matching
recorded start or stop remain incomplete/unconfirmed. There is no separate
archive or change to retention. Clearing the existing journal also removes
its derived session summaries. The map snapshot notice does not imply
per-record freshness. The offline map button is informational: existing
cached tiles remain available, but public-provider area prefetch is refused.

## Sly defensive state and central Journal history (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_sly_safety.py
    FENNEC_ROOT=. python3 -B qa/pi5/sly_display.py

The 17 mock-only core checks and 16 offline browser checks cover observed
worker/process state, stop acknowledgement, unknown service state, neutral
terminal labels, filtering of fixed journal markers, explicit display of
sensitive values, HTTP errors, deadline/late responses and responsive controls.
They never import the live application, interact with actual records, invoke
service commands or exercise the operational engine or export workflow.
The core tests are also wired into CI. Use the existing Chromium and Jinja
options for the display tests.

## Mirage defensive state and preview checks (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_mirage_safety.py
    FENNEC_ROOT=. python3 -B qa/pi5/mirage_display.py

The 18 isolated tests cover unknown local state, stop acknowledgement, invalid
metadata, denied unscoped legacy reads, no-store responses and preview security
headers. The 11 browser fixtures check read errors, deadlines, late responses,
text-only display, navigation and preview boundaries on synthetic pages.
No real application, capture, credential database, portal service, radio or
service command is exercised. The core suite is also wired into CI. Use the
existing Chromium/Jinja settings for the browser checks.

## Bjorn/Hugin defensive integration corrections (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_bjorn_hugin_integration.py
    FENNEC_ROOT=. python3 -B qa/pi5/bjorn_hugin_display.py

The 13 isolated checks and 10 offline browser checks cover the five selected
findings: false start acknowledgement, shared state mutation by a passive
view, misleading pending control, unavailable versus empty CSV, and invalid
counters versus zero. All new checks use inert service mocks and neutral
local data fixtures. The existing external Bjorn application, its installer
adaptations, and operational modules are untouched. The core suite is wired
into CI. Use the existing Chromium/Jinja settings for the browser checks.

## Hugin defensive reporting and local persistence (same v1.4 branch)

    FENNEC_ROOT=. python3 -B qa/pi5/test_hugin_safety.py
    FENNEC_ROOT=. python3 -B qa/pi5/hugin_display.py

The 21 isolated backend checks and 14 offline browser checks cover report
attribution, absence versus unavailable evidence, unknown labels, local file
listing consistency with the existing confinement check, preview errors,
malformed activity history, private local JSON writes and passive navigation.
The current 100-entry history bound is unchanged. Corrupt or unreadable
history is preserved rather than silently replaced. The user's diagnostic
password display is intentionally unchanged. The backend tests are wired into
CI. Browser fixtures use the existing Chromium/Jinja settings, synthetic
records and intercepted requests; no operational engine or external service
is exercised.

## Sentry defensive states, attribution boundaries and existing local data

    FENNEC_ROOT=. python3 -B qa/pi5/test_sentry_safety.py
    FENNEC_ROOT=. python3 -B qa/pi5/sentry_display.py

The 27 isolated backend tests and 15 offline browser tests use only mocked
process outcomes, synthetic local JSON files, neutral display data and
intercepted API requests. They cover unknown lifecycle states, stop
acknowledgement, discovery admission, failed observations, private atomic
writes, malformed data, concurrent metadata edits, deny-only cache/context
checks, failed local edits, historical indicators and responsive navigation.
Nothing runs a real scan, monitor, remote connection or DNS action.
The backend suite is included in CI.


## Allowed networks (v1.4)

    FENNEC_ROOT=. python3 -B qa/pi5/test_allowed_networks.py
    FENNEC_ROOT=. python3 -B qa/pi5/allowed_display.py

The registry tests use a small Flask app with the selected route functions,
temporary JSON files, synthetic records, and mock providers. They cover
validation, simultaneous edits, failed persistence, explicit mutation
requests, stale scan-result handling and unchanged user-visible key fields.
The browser suite simulates the 480 x 320 panel in all four orientations
and two larger viewports with intercepted requests. No real scan, external
command, captured data, network activity or board is involved. The first
suite is included in CI; the display suite requires Playwright and Chromium.
Existing data retention and key display behavior are unchanged. The service
serializes changes within its single launcher process; a malformed existing
register is reported rather than silently replaced.


## Station connection management (v1.4)

    FENNEC_ROOT=. python3 -B qa/pi5/test_network_connection.py
    FENNEC_ROOT=. python3 -B qa/pi5/network_display.py

The controller tests extract the station routes and read the privileged helper
as a module without running its main entry point. All NetworkManager operations
are fake, including activation, checkpoint creation, rollback and candidate
profile persistence. The browser test uses offline synthetic routes at
480 x 320 in four orientations and two larger viewports. No actual profiles,
credentials, radio scans, connections or system commands are exercised.
The new helper requires the system python3-dbus package and NetworkManager's
checkpoint API. The installer copies both root helpers as before. Installing
only the updated Flask code does not invoke an older helper; protocol mismatch
is explicitly reported before any connection change. Real station association,
credentials handling by the installed NetworkManager, DHCP, reconnection and
physical touchscreen behavior require the Pi 5 bench validation.

## Global review follow-up (v1.4)

```sh
FENNEC_ROOT=. python3 -B qa/pi5/test_global_stability.py
```

The tests use only synthetic journals and dummy service/engine responses.
An unobserved launch is never released by the passage of time or an idle
sample alone. The existing stop-only paths can reconcile a reservation with
confirmed stop and idle evidence; the admission and remote-action restrictions
remain unchanged. Scoutchi's failed start is followed by stop-only cleanup, no
retry. The global suite also checks the previous-activity prerequisite,
journal failure isolation, read-only service crash observations, and installed
script consistency. A full automatic handover across unknown or unverified
activity owners and full per-process application isolation are not claimed.
Verify on the actual Pi after updating. No retention limits changed.

The local Network connection page can explicitly request stop-only reconciliation
of a pending reservation. It cannot change a connection or launch or retry
an activity. It requires the existing serialized request boundary, local
access and the existing per-session form token. Failed or unknown observations
remain blocked. The separate startup recovery server exposes a local read-only
software-status page, including journal readability, without loading
application engines or returning records. Normal application availability
after a failed import still requires separate application processes.
