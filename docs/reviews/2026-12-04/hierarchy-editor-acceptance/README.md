# Hierarchical archive editor acceptance — 2026-12-04

Archive settings now presents a source-log → channel hierarchy instead of navigation tabs and multiselect checkboxes. Source nodes are scoped by stable stream keys, so multiple logs for one instrument remain distinguishable. Search, collapsible channel lists, single-selection buttons, and a responsive sidebar support large deployments.

Selecting CTD1 opens shared input-eligibility, smoothing/low-pass, and interpolation/aggregation controls for its scalar numeric channels. Edits update those channel drafts immediately while preserving individual names, units, conversions, and output flagging. Selecting Temperature1 opens its individual settings. Existing temporal differences produce an explicit mixed-policy warning before parent edits replace them. Non-numeric and array channels retain individual policies and are clearly counted. Source authoring materializes existing per-channel profile definitions; numerical processing remains in the retrieval backend, with no hidden source-level runtime inheritance.

The editor does not offer Return query mode or change plotted-channel selection. Query controls remain in Explorer. Aggregation can be configured in the editor; Explorer identifies when the selected channels need Regular series mode.

**Copy settings to specific channels…** opens a native modal. Target checkboxes are confined to that workflow. The operator independently chooses temporal settings (default), output flagging, or units/conversion. Search preserves selections outside its current matches. A separate review pane displays the exact target list and temporal parameters; optional flag/conversion copying is explicitly described. Names and source identity are retained. Modal focus moves to review, Escape cancels, and closing restores access to the editor without applying an unconfirmed copy.

The primary action is **Save and use in Explorer**: save an immutable revision, then return with that revision selected. **Preview without saving** uses the current local snapshot; unchanged saved definitions retain their saved identity. Additional save-only and portable actions are under More profile actions. Neither action starts a scientific query or changes its mode, range, or plotted channels. Failed saves/handoffs retain the draft. Edits made while a save is pending are retained; the editor does not navigate using a superseded snapshot.

## Verification

- Svelte checking: zero errors or warnings; ESLint clean.
- All **85 frontend tests passed**, covering source policy propagation, per-channel units/flagging preservation, explicit copy categories, preview/save separation, revision conflicts, editing during pending saves, and local-handoff recovery.
- All **30 browser workflows passed** against the final static build. The hierarchy workflow configures CTD1 once, adds Temperature1-only flagging, cancels a copy with Escape, copies temporal settings to a non-plotted CTD2 pressure channel, reloads drafts, and saves/uses the real backend profile. It verifies all CTD1 numeric channels received the shared policy, unrelated output flags remain independent, query controls are unchanged, and no query runs until explicit Run. The resulting query reports the saved profile digest.
- Existing processing/export, exact timestamps, large queries, manual flagging, archive-opening, import, and profile handoff workflows also passed. Desktop and 390px mobile layouts and the complete copy review were visually inspected.
- Final app and read-only mounted DMG runtime checks cover authenticated private operation, Parquet, a 20,001-target query, full CSV/pages/manifests, smoothing/interpolation/aggregation, manual review revisions, restart persistence, metadata-cache reuse, and shutdown without Python or Node on PATH. Scientific fixture hashes remain unchanged. Strict/deep signature verification passes; the image is detached afterward.

See frontend-tests.txt, frontend-check.txt, browser-tests.txt, app-runtime.json, and dmg-runtime.json. Installer identity is in bundle-manifest.json and SHA256SUMS. This remains a local ad hoc-signed Apple Silicon development bundle; other native platforms and public notarization were not exercised. The installed app and original user cruise archives were not modified.

Screenshots: hierarchy-source-desktop.png, hierarchy-copy-desktop.png, hierarchy-copy-mobile.png, and hierarchy-copy-review.png. Operator documentation is in ../../../log-type-tabs.md, ../../../retrieval-pipeline.md, and the app's Help page.
