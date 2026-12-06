# Explorer launch and first-use verification

Completed 2026-12-03. Explorer now runs as one Python process serving both its packaged browser interface and the existing TAS API. `tas open` starts it, waits for readiness, and opens the browser. The repository includes executable macOS and Windows launchers that prepare a source checkout on first use.

The default workspace is `~/Documents/TAS Explorer`. Archive and source locations can be chosen through native folder dialogs and are remembered across launches. Choosing folders does not move the original data. Archive registrations and import history are scoped to the selected archive folder; old relative paths, job names, and archive links cannot silently refer to a different catalog. Roots cannot change during an import, an active scientific request, a partially received request body, or a streaming export.

The Archives screen adds a first-use card, sample data, visible folder locations, and links to operator help. Sample creation preserves existing folders, respects reserved import names, registers a validated synthetic archive, and opens its plots. Repeating it reuses that workspace's sample. Existing plotting, publisher preservation, exact timestamp inspection, and CSV export remain available.

## Verification

| Check | Result |
| --- | --- |
| Full Python suite | 466 passed; one existing test-client deprecation warning |
| Frontend tests | 37 passed |
| Svelte / TypeScript | 0 errors, 0 warnings |
| ESLint | Passed |
| Static local build and normal Node production build | Passed |
| Full browser suite against single Python app | 22 passed |
| Full browser suite against Node production app | 22 passed |
| Updated workspace screen after busy-state refresh change | Focused local browser scenario passed |
| Repository bootstrap and repeated launch | Real process passed; existing instance reused |
| macOS executable from an unrelated working directory | Passed, including paths with spaces and shutdown |
| Wheel contents | All 29 browser assets verified by hash; no stale assets |
| Wheel runtime with Node absent from PATH | Passed: deep link, sample creation/validation, repeated launch, shutdown |
| Desktop and 390 px help layout | Inspected; no document overflow |

The wheel check ran code extracted from the actual generated wheel, outside the checkout's import path. It reused the existing Python dependency environment but removed Node from PATH. It created a 634-record synthetic archive and verified its integrity. The build hook removes old generated assets from setuptools' build output before rebuilding a wheel, preventing obsolete content-hashed JavaScript from accumulating.

Automated tests exercise native-picker results with substituted dialog responses, including cancellation and busy-workspace refusal. The macOS executable entrypoint was run on macOS; interactive native dialogs were not manually exercised. The Windows batch file and PowerShell dialog implementation were reviewed, but not run on Windows. Linux selection requires a graphical session with `zenity`; fixed-root command options remain available.

The local app binds only `127.0.0.1`, checks its Host and browser origin, bounds request bodies, and streams CSV responses. A per-workspace OS advisory lock prevents a second launcher from opening another importer for the same workspace. A repeated launch verifies the running instance before reopening its URL. The default port falls back to a free port when occupied; an explicitly requested occupied port produces an actionable error.

## Current limits

- A source checkout's first setup requires Python 3.11+, Node 22.12+ with npm, and internet access for dependencies. A wheel containing the built interface needs Python only at runtime. There is no signed desktop installer yet.
- Keep the launcher window open while working. Closing the browser tab leaves the app running. Ctrl+C begins shutdown; active imports finish before the background worker closes, with a message explaining the wait.
- Publisher recovery remains a CLI operation. There is no in-page resume or import-cancel control.
- Folder selection changes the visible catalog, not the archive bytes. Timestamp interpretation and scientific processing remain in the existing Python services; no GPS correction is added.

## Evidence and delivery

- [Repository launcher smoke check](launcher-smoke.json).
- [macOS entrypoint smoke check](mac-launcher-smoke.json).
- [Final wheel smoke check and SHA-256](wheel-smoke.json).
- [Tested implementation hashes](implementation-files.json).
- [Desktop first-use screen](../../../../explorer/docs/screenshots/launcher-home.png) and [mobile help](../../../../explorer/docs/screenshots/launcher-help-mobile.png).
- [Operator guide](../../../explorer-launcher.md).

Generated packages, smoke workspaces, and logs are ignored under `.tas-explorer/launcher-acceptance-2026-12-03/`. The locally verified wheel is in its `dist/` subdirectory. Existing cruise archives and Desktop acquisition sources were not used or modified by these synthetic launch checks.
