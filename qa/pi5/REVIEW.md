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
