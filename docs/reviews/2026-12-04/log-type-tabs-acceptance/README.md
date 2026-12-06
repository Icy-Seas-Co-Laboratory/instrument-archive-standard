# Log-type tabs acceptance — 2026-12-04

Configuration setup now has a shared deployment tab and an individual tab for each detected source group. Only the active source form mounts; the complete configuration draft remains authoritative for backend preview and creation. Stable source identities keep a tab selected while instrument keys or stream keys are edited. Duplicate group labels include a source filename. Compatible chunks remain grouped rather than becoming separate tabs.

Unresolved clock and unsupported-format badges cover every source group. An unopened group cannot bypass validation; a next-clock action opens the relevant tab. Shared clock copying remains an explicit operation. Source units, identity, framing, and missing-value choices remain independent.

Archive settings groups channels into instrument tabs and remembers the last edited channel per instrument during the session. Draft forms stay in the single profile editor across tab switches and local-draft reloads. Search covers all types and exposes match counts. Selection actions distinguish the current type from all types. Temporal copying captures the source controls, lists the exact other target channels for confirmation, and preserves names, units, conversions, and output QC limits. Hidden-channel form errors identify the scientific channel key.

Publisher preflight groups evidence by publisher, with at most 50 source files rendered per page and a bounded source list. Full JSON is rendered only when requested. Changing the evidence tab does not narrow archive input. The real publisher workflow verifies a build from the complete preflight while an individual publisher tab is selected.

The shared tab component supports roving keyboard focus, Left/Right, Home/End, associated panels, a horizontal tab strip, and direct jump selection for more than eight tabs. Desktop and 390px mobile screenshots were visually inspected. Numerical processing, stored acquisitions, timestamp interpretation rules, and scientific retrieval policies were not changed by this UI update.

## Verification

- Svelte checking: zero errors or warnings; ESLint clean.
- All **80 frontend tests passed**, including multi-tab draft retention, hidden clock blocking, complete multi-stream preview, reviewed temporal-only copying, publisher pagination and complete build input, keyboard focus, and direct jumping among 12 types.
- All **30 browser workflows passed** against the final static interface. Two newly added flows cover real multi-stream configuration, precise nanosecond clock choices, hidden-tab unit retention, complete mappings, instrument draft reloads, cross-tab copying, keyboard/mobile behavior, and zero scientific queries from settings.
- After extending the publisher workflow to open two publisher tabs and inspect parser evidence, both publisher workflows passed again. The resulting archive retained all four source files and all three acquisition records.
- Final app and read-only mounted DMG passed the frozen runtime checks without Python/Node on PATH, including authentication, Parquet, large grids, full-resolution CSV/manifests, profiles, filtering, manual flags, persistence/restart, exact metadata cache, and shutdown. Scientific fixture hashes remained unchanged. Strict/deep signatures passed, and the image was detached.

See [frontend-tests.txt](frontend-tests.txt), [frontend-check.txt](frontend-check.txt), [browser-tests.txt](browser-tests.txt), [publisher-tests.txt](publisher-tests.txt), [app-runtime.json](app-runtime.json), and [dmg-runtime.json](dmg-runtime.json).

The current installer is `.desktop-build/artifacts/aarch64-apple-darwin/TAS Explorer_0.2.0_aarch64.dmg`, SHA-256 `a849a135c60b9cd6c21f9fd6522fb4ece03479ef3ea7a36c073c3b62aea63883`. [bundle-manifest.json](bundle-manifest.json) records the build identity. This remains an ad hoc-signed local Apple Silicon development build; no notarized release or other native platform build was produced. The installed application and original cruise archives were not replaced or edited.

Screenshots: [setup desktop](log-types-build-desktop.png), [setup mobile](log-types-build-mobile.png), [settings desktop](log-types-settings-desktop.png), [settings mobile](log-types-settings-mobile.png), [publisher desktop](publisher-desktop.png), [publisher mobile](publisher-mobile.png). Usage is documented in [log-type-tabs.md](../../../log-type-tabs.md) and in the app's Help page.
