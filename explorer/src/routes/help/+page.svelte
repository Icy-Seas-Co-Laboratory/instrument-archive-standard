<svelte:head><title>Help · IAS Explorer</title></svelte:head>

<main class="page help-page">
  <div class="eyebrow">USING IAS EXPLORER</div>
  <div class="page-title">
    <div>
      <h1>From logs to observations.</h1>
      <p>
        A local workspace for browsing instrument observations, checking source records, and
        exporting data.
      </p>
    </div>
    <a class="button" href="/">Back to archives</a>
  </div>
  <section>
    <h2>Launch and keep Explorer running</h2>
    <p>
      If you installed the desktop application, open <strong>IAS Explorer</strong> from Applications or
      your Start menu. It starts its own data service and opens this window. Use the application's Quit
      action when finished; it explains when an import needs to finish before closing. Your archives and
      workspace remain outside the application.
    </p>
    <p>
      For a source checkout or browser installation, double-click <strong
        >Open IAS Explorer.command</strong
      >
      on macOS, or
      <strong>Open IAS Explorer.bat</strong> on Windows, to start the app in your browser. If IAS is
      already installed, you can also run <code>ias open</code>. Keep the launcher window open while
      you work. Closing the browser tab does not stop the app; you can reopen the address shown by
      the launcher.
    </p>
    <p>
      To stop Explorer, return to the launcher window and press <kbd>Control</kbd> + <kbd>C</kbd>.
      Allow active imports to finish before stopping. Your archives and saved workspace remain on
      disk for the next launch.
    </p>
  </section>
  <section>
    <h2>Choose source logs from any folder</h2>
    <p>
      On <a href="/ingestion">Ingestion</a>, use <strong>Choose source logs folder…</strong> to browse
      folders on this computer or an external drive. The current full path is shown above the build tools.
      A shortcut beside Input sources opens the same chooser. Choose files and subfolders from the resulting
      tree; the originals stay in place.
    </p>
    <p>
      Canceling keeps the draft. A different folder clears previous source selections, mappings, and
      publisher preflight so old relative filenames cannot be reused accidentally. The archive name
      stays. Folder changes wait for active imports to finish.
    </p>
    <p>
      For publisher logs, leave Publisher directory blank to preflight the selected source folder
      itself, or enter a subfolder. When using a browser connected to a fixed-root service, folder
      choice belongs to that service; use the desktop app or local launcher to browse this computer.
    </p>
  </section>
  <section>
    <h2>Work with several log types</h2>
    <p>
      Configuration setup has a <strong>Deployment &amp; shared settings</strong> tab and a tab for
      each detected log type. Each tab retains its fields, units, framing, and clock choices. A
      clock choice needed in another tab still blocks creation; use
      <strong>Review next clock choice</strong> to find it.
    </p>
    <p>
      Archive settings shows a source → channel hierarchy. Select a source such as CTD1 to edit
      filtering and interpolation for its scalar numeric channels. Select Temperature1 underneath it
      to edit that channel's units or output flagging. Edits stay in a local draft until saved.
    </p>
    <p>
      Choose <strong>Copy settings to specific channels…</strong> on a channel page to open a target-selection
      dialog. Choose which categories to copy, review the complete target list, then confirm. Channel
      selection for plotting stays in Explorer.
    </p>
    <p>
      Publisher preflight also has tabs for source evidence. The open tab does not restrict the
      archive build: every file in the verified preflight remains included.
    </p>
  </section>
  <section>
    <h2>Try it with sample data</h2>
    <p>
      On <a href="/">Archives</a>, choose <strong>Try sample data</strong>. Explorer creates a small
      demonstration archive and opens it. Use the channel checkboxes to add measurements to the
      plots, select an observation to inspect its source, or choose <strong>Export CSV</strong> to save
      data. The sample is synthetic; it is provided for learning the controls.
    </p>
  </section>
  <section>
    <h2>Open an existing archive</h2>
    <ol>
      <li>
        On <a href="/">Archives</a>, find <strong>Archives location</strong>. With the local
        launcher, <strong>Choose archives folder</strong> opens a folder window on your computer. Select
        the folder containing your IAS archives.
      </li>
      <li>
        Under <strong>Register existing archive</strong>, select the archive and choose
        <strong>Validate &amp; register</strong>. This checks its integrity and can take several
        minutes for large deployments.
      </li>
      <li>Choose <strong>Open explorer</strong> on its catalog card.</li>
    </ol>
    <p>
      Changing the archives folder changes the catalog you see. It does not move or delete your
      files. The archives location is shown on the Archives page; when folder selection is not
      available, use the locations configured by the person who started Explorer.
    </p>
  </section>
  <section>
    <h2>Build an archive from publisher logs</h2>
    <ol>
      <li>
        On <a href="/ingestion">Ingestion</a>, use <strong>Choose source logs folder…</strong> to select
        the cruise logs. Source-folder choice belongs to this build workflow. Explorer reads the original
        logs in place; you do not need to upload them.
      </li>
      <li>
        Open <a href="/ingestion">Ingestion</a>, then <strong>Import publisher logs</strong>. Select
        the publisher directory and review the time interpretation.
      </li>
      <li>
        Run <strong>Preflight publisher directory</strong>. This reads every source row and checks
        the file layouts. Resolve any blockers before building.
      </li>
      <li>
        Choose a new archive name and start the build. Leave Explorer running until the import,
        integrity checks, and source comparison finish. A completed archive appears in the catalog
        automatically.
      </li>
    </ol>
    <p>
      Keep the source folder unchanged during preflight and building. A stable copy avoids additions
      from other applications. Logs with other layouts can use the separate configuration setup on
      Ingestion.
    </p>
  </section>
  <section>
    <h2>Explore large selections</h2>
    <p>
      Choose <strong>Full coverage</strong> and <strong>Run query</strong> to view an entire
      deployment. Large selections show an overview with a limited number of drawn points; drag over
      a plot to zoom into more detail. The first scan can take time. Progress appears for each
      channel, and <strong>Cancel query</strong> keeps previous plots available.
    </p>
    <p>
      The <strong>Observation browser</strong> reads full-resolution values independently of the
      plot. Choose a channel and use <strong>Next page</strong> to browse every observation. A
      regular series keeps the exact interval you requested. <strong>Export CSV</strong>
      prepares all requested values, shows progress, and offers <strong>Cancel export</strong>. The
      desktop app asks where to save the completed file; browser use downloads it normally. Plot
      reduction does not shorten your export. Archives open from a quick catalog overview with
      labelled estimated bounds. Choose <strong>Load detailed coverage</strong> for exact channel
      counts. <strong>Full coverage</strong> and <strong>Common range</strong> load exact bounds before
      setting the range; they do not run a query.
    </p>
  </section>
  <section>
    <h2>Prepare reusable analysis</h2>
    <p>
      Choose <strong>Archive settings</strong> on a catalog card, or
      <strong>Manage archive settings</strong> in the explorer. Editing has its own page and does not
      run scientific queries. Choose a channel in the settings list and give the profile a useful name.
      Profiles describe retrieval processing; Python performs every calculation when data is requested.
      The recorded source values, timestamps, and historical policies remain intact.
    </p>
    <ol>
      <li>
        Review <strong>Source values and metadata</strong>. Set a display name, identify the output
        units, and choose eligible source quality flags. A label correction uses scale 1 and offset
        0. A numeric conversion requires explicit output units and conversion coefficients.
      </li>
      <li>
        Choose <strong>Temporal filtering / smoothing</strong>: none, a time-window mean or median,
        or an exponential low-pass filter. Set durations in seconds, minimum sample requirements,
        and gap limits. The causal low-pass filter also needs a time constant, a gap reset duration,
        and a warm-up duration. Its first query can read earlier history; progress distinguishes
        source observations read from output values prepared.
      </li>
      <li>
        Under <strong>Evaluate requested times</strong>, choose how to obtain output values. Nearest
        observation requires a maximum distance; previous observation requires a maximum age; linear
        interpolation requires a maximum bracket gap. Exact observations only can produce missing
        values when requested times do not coincide with acquisitions. Alternatively, choose mean,
        median, minimum, or maximum window aggregation in
        <strong>Regular series</strong> mode. Aggregation is sample-weighted; windows include their start
        and exclude their end.
      </li>
      <li>
        Set optional <strong>Flag processed outputs</strong> tests for acceptable range, absolute rate
        of change, or flatlining. These tests follow interpolation or aggregation. Original source flags
        and new output flags remain separately available in the observation inspector and exports. QC
        display filtering changes which results are shown.
      </li>
      <li>
        Choose <strong>Save and use in Explorer</strong> to store a profile revision and return with
        it selected. <strong>Preview without saving</strong> uses a local draft instead. Query mode,
        plotted channels, and time range stay in Explorer; select <strong>Run query</strong> there
        explicitly. Additional save-only and portable JSON actions are under
        <strong>More profile actions</strong>. Copying offers temporal settings, output flagging,
        and units/conversion as separate categories. Choose scientifically compatible targets,
        especially when copying thresholds or conversions.
        <strong>Use original archive policies</strong> restores ordinary retrieval.
      </li>
      <li>
        Export the complete CSV, then save its <strong>processing manifest</strong> alongside it. The
        manifest records the full profile, query, engine version, source configuration, and CSV checksum.
        Keep both files together for reproducible reuse. The desktop app offers native Save As for each
        file; browser use provides download links.
      </li>
    </ol>
    <p>
      Source eligibility and interpolation eligibility are separate decisions. Admitting a source
      quality flag to a filter does not automatically override the allowed quality flags of an
      inherited interpolation policy. Rejected or missing inputs and insufficient history remain
      explicit in diagnostics. Analysis settings do not correct system timestamps to GPS time.
    </p>
  </section>
  <section>
    <h2>Review and flag a time period</h2>
    <ol>
      <li>
        On the visualization page, choose <strong>Flag period</strong> and drag across one source
        plot. Choose <strong>Drag to zoom</strong> to return to normal navigation. You can also
        choose <strong>Manage period flags</strong> and enter a period directly.
      </li>
      <li>
        Check the exact start (inclusive) and end (exclusive). Enter ISO timestamps with an explicit
        offset, or decimal nanoseconds. These are archive system-clock times shown in UTC notation;
        this tool does not apply GPS corrections.
      </li>
      <li>
        Choose target channels from the complete archive list, including channels that are not
        displayed. The target selection does not change your plots. Check the selected and
        not-displayed counts, choose suspect or fail severity, and record a scientific reason.
        Reviewer names are optional and self-reported.
      </li>
      <li>
        Choose <strong>Review period flag</strong>, check the times and target list, then
        <strong>Save period flag</strong>. The backend applies manual quality decisions during
        retrieval; the last executed query refreshes using the saved revision. Shaded bands and
        observation details identify the applicable intervals. Raw observations and original flags
        stay preserved.
      </li>
      <li>
        Use <strong>Manage period flags</strong> to edit a decision or retract it with a reason.
        <strong>Audit history</strong> retains previous definitions and reviewer notes, including retractions.
        Period flags apply across retrieval profiles and are recorded with exports.
      </li>
    </ol>
  </section>
  <section>
    <h2>Understand times and quality</h2>
    <p>
      Publisher <strong>system time</strong> preserves the computer's recorded timeline, which can be
      compared with system timestamps in AVI files. It is not a promise that the computer clock agreed
      with GPS. Explorer does not correct publisher timestamps to GPS time. When the clock interpretation
      is unknown, native timestamps remain available even when an observation cannot be placed on a time
      plot.
    </p>
    <p>
      Plot labels are shortened for readability. The observation inspector and CSV exports retain
      exact timestamps, including nanoseconds. A preserved record or a successful integrity check
      does not certify calibration, units, clock accuracy, or scientific validity. Read the quality
      flags and any provisional-field labels before using a value.
    </p>
  </section>
  <section>
    <h2>If something goes wrong</h2>
    <p>
      If Explorer is unavailable, reopen the launcher and use the address it displays. If an archive
      is missing from the list, check the selected archives folder. If source logs are missing,
      check the source folder; Explorer shows files beneath that location.
    </p>
    <p>
      Failed or interrupted imports remain visible with their diagnostics. They are not shown as
      completed archives. Publisher recovery currently uses the command line; keep the source files
      and partial output, and give the job details to the person maintaining your IAS installation.
      Do not delete or rename files to force an import to resume.
    </p>
  </section>
</main>

<style>
  .help-page {
    max-width: 1050px;
  }
  section {
    background: white;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 24px;
    margin-bottom: 18px;
  }
  section p,
  section ol {
    margin-top: 14px;
  }
  section a {
    color: var(--teal);
    text-decoration: underline;
    text-underline-offset: 3px;
  }
  li {
    line-height: 1.7;
    margin-bottom: 10px;
    padding-left: 4px;
  }
  kbd,
  code {
    font-family: 'IBM Plex Mono', ui-monospace, monospace;
    border: 1px solid var(--border);
    padding: 1px 4px;
    border-radius: 3px;
    overflow-wrap: anywhere;
  }
  @media (max-width: 700px) {
    section {
      padding: 18px;
    }
    ol {
      padding-left: 18px;
    }
  }
</style>
