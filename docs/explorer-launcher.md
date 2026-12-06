# Open and use IAS Explorer

IAS Explorer is a local application that opens in your web browser. Start it once, choose your data folders, and use **Archives** to explore existing IAS archives or **Ingestion** to build one from acquisition logs.

## Start Explorer

From a copy of this repository:

- **macOS:** double-click **Open IAS Explorer.command** in Finder.
- **Windows:** double-click **Open IAS Explorer.bat** in File Explorer.
- **Linux, or a terminal on any platform:** run `python3 scripts/launch_explorer.py` from the repository folder.

The first launch sets up an isolated Python environment and builds the interface. It needs an internet connection, Python 3.11 or newer, and Node.js 22.12 or newer with npm. Python is available from [python.org](https://www.python.org/downloads/); Node.js LTS includes npm and is available from [nodejs.org](https://nodejs.org/). Later launches reuse the environment and interface. Updating interface files triggers a new build.

For an installed IAS package that includes the built Explorer interface, run:

```sh
ias open
```

That installed application runs with Python alone; Node.js is needed only to build the interface from source. Developer checkouts can use `.venv/bin/ias open` after setup, or `.venv\Scripts\ias.exe open` on Windows.

Explorer starts one local service and opens your default browser when ready. The launch window shows the local address if the browser does not open automatically. Keep that window open while working. Closing a browser tab does not stop the application; press **Ctrl+C in the launch window** when finished. Your archives and workspace settings remain on disk for the next launch.

If an import is still active, shutdown waits for it to finish and says so in the launch window. Keep that window open during the wait. Explorer does not yet have an import-cancel button.

Opening the launcher again for the same workspace reopens its running app. The default local port is 5573; if it is already in use, Explorer selects another available port and reports that address.

## Choose your folders

The default workspace is **Documents/IAS Explorer** inside your home folder:

| Folder | Purpose |
| --- | --- |
| `archives` | Existing IAS archives and newly built archives |
| `imports` | Acquisition files available to the import screens |
| `state` | Archive registrations, job status, and saved workspace settings |

The **Source logs folder** panel on **Ingestion** shows the current input path and opens the native folder chooser directly. Select any accessible folder, then choose files or subfolders within it. Canceling or choosing the same folder preserves the setup draft; a different folder clears old selections, mappings, and publisher preflight while keeping the archive name. The main **Archives** screen exposes only **Archives location** as the global folder setting. Its chooser sets where archives are opened and newly built archives are saved. Source folders are selected in the build workflow, with the last choice remembered for convenience. Choosing an actual IAS archive sets its containing folder as the archive location. Folder changes are unavailable while imports are active.

For example, your source-data location can be **Desktop/Data Logs**. Explorer reads the files where they already are. Selecting a source-data location does not import or alter them. Use a stable copy of a publisher collection for a long build: adding or changing any file after preflight invalidates that source snapshot.

To keep a separate workspace for another project, start with:

```sh
ias open --workspace "/path/to/another workspace"
```

You can also supply `--archive-root` or `--import-root` to start with particular folders. Folder selection is available in the single local app; the separately configured developer API keeps its existing fixed roots.

## Try sample data

Choose **Try sample data** on **Archives**. Explorer creates and registers a small, synthetic demonstration archive. Open its archive card to try plotting, inspecting an observation, and exporting CSV before using your own files. Sample data is illustrative and is kept separately from acquisition logs.

## Open an existing archive

1. Set the archive location to the folder containing your IAS archives.
2. Choose an archive under **Existing archive**, then **Validate & register**. Full validation can take several minutes for a large deployment.
3. Choose **Open explorer** on its card. Select channels on the left to add plots.

An existing archive must contain its `instruments.toml`, stream segments, and associated archive files. A raw publisher CSV folder belongs under **Ingestion** instead.

## Build an archive from publisher logs

1. Set the source-data location to a folder containing the cruise's publisher directories.
2. Go to **Ingestion → Import publisher logs** and select the publisher collection.
3. Choose the clock interpretation and run **Preflight publisher directory**. Review blockers, retained files, and record counts.
4. Choose a new archive name and start the build. A successful build registers automatically after archive validation and full source reconciliation.

Select **LabVIEW system time** only when that epoch interpretation is supported by your acquisition setup. It preserves the computer-clock timeline for later video matching; it does not synchronize the clock to GPS. Keeping time unresolved retains the original timestamp text without inventing normalized event times. The [publisher guide](publisher-ingestion.md) describes schema variants, exact timestamp preservation, rejected records, and CLI recovery.

## Work with observations

Select channels to plot them. Change the time range and choose **Run query**, or drag across a plot to zoom. Click a point or choose **Inspect** to view exact timestamps, quality flags, and source information. **Export CSV** exports the requested range at full resolution; the plotted point budget does not limit the export.

Saved selections and time ranges are restored when revisiting an archive, but an expensive saved query does not rerun automatically. Choose **Run query** to load it. Large first queries and validation can take time; leave the launch window running.

## If Explorer cannot start

- **Missing Python or Node.js:** install the version named in the launch window, then open the launcher again. Node.js is required only for a missing or outdated source build.
- **Dependency or build failed:** read the error in the launch window and retry after resolving it. Setup does not replace an existing broken `.venv`; move or rename that folder before retrying if instructed. It contains the project's Python environment, not your default data workspace.
- **Browser shows a disconnected message:** return to the launch window. If Explorer has stopped, open the launcher again and use the address it reports.
- **No files listed:** confirm the full archive/source location shown on **Archives** and choose the containing folder. Symlinks are not supported by archive and source discovery.
- **An import was interrupted:** keep its output. Publisher builds can recover with `ias publishers build SOURCE --output ASSESSMENT --resume`; see the [recovery procedure](publisher-ingestion.md#resume-an-interrupted-build). Other failed configured-file jobs need a new archive name.

For developers, `ias open --no-browser` starts the app without opening a tab; `--port PORT` requests a specific local port. The [Explorer developer guide](../explorer/README.md) retains the separate API, development server, and test workflows.

## Build a package for another user

Build the interface before creating a wheel so its assets are included:

```sh
npm --prefix explorer ci
npm --prefix explorer run build:local
python -m pip wheel . --no-deps --wheel-dir dist
```

Install the resulting wheel with `python -m pip install 'dist/icyseas_ias-0.2.0-py3-none-any.whl[parquet]'`, then run `ias open`. This installation needs Python, but no Node.js or separate API/frontend services. A signed desktop installer is not provided yet.

Existing `~/Documents/TAS Explorer` workspaces are reused in place when no `~/Documents/IAS Explorer` workspace exists. This preserves remembered archive and source locations without moving user data. An explicit workspace selection takes precedence.
