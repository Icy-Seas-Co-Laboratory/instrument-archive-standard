# Working with multiple log types

Configuration setup presents **Deployment & shared settings** first, followed by a tab for each detected source group. Deployment name and platform belong to the common tab. Each source tab holds its own timestamp interpretation, field inclusion, units, framing, missing-value policy, and sensor identity. Compatible chunks remain grouped together; opening a tab does not select a subset for import.

The configuration preview checks all source groups, including unopened tabs. Badges identify unresolved clocks and unsupported formats. **Review next clock choice** opens an unresolved group. Choosing another tab does not discard edits or bypass validation. Shared clock interpretation is copied only by explicitly choosing a clock and applying it to timestamp-bearing streams. This replaces existing clock choices on those streams; inspect the individual tabs when clocks differ. The tool does not propagate units, hardware identity, calibration, or QC limits between log types.

Publisher preflight also groups source evidence by publisher tabs. Source lists are paginated at 50 files and constrained in height. The complete verified preflight remains the archive-build input regardless of the open tab. Full report JSON is available on demand.

Archive settings uses a source → channel hierarchy. Selecting CTD1 edits the shared numeric filtering/interpolation policy for its source log; selecting Temperature1 opens individual units and flagging. Parent edits update local channel drafts directly. Later child temporal edits override that channel; editing the parent again reapplies its policy to all numeric children. A mixed-policy warning identifies existing differences before a parent edit. Non-numeric and array channels retain their individual policies. Source settings are materialized into the existing per-channel backend profile, rather than introducing hidden read-time inheritance.

The hierarchy uses ordinary single-selection navigation. **Copy settings to specific channels…** opens a modal where target checkboxes and category choices belong. Target selection does not change plotted channels. Temporal settings are selected by default; output flagging and units/conversion are opt-in. A review step lists all targets, including selections outside the current search. Names and source identities are retained.

**Save and use in Explorer** saves an archive revision and returns to Explorer. **Preview without saving** uses a temporary local snapshot. Query mode and selected plots remain in Explorer, and no query starts until Run. Extra save-only and portable actions are under More profile actions.

Tabs support Left/Right, Home, and End. Long tab strips scroll horizontally, and sets larger than eight tabs offer **Jump to log type**. During configuration and preflight, these controls change the visible editor only. They do not run scientific queries or alter raw data.
