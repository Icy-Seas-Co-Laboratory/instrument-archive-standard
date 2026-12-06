<script lang="ts">
  import '../app.css';
  let { children } = $props();
</script>

<svelte:head
  ><title>TAS Explorer · Icy Seas</title><meta
    name="description"
    content="Inspect scientific telemetry archives, quality flags, and source observations."
  /></svelte:head
>
<header class="topbar">
  <a class="brand" href="/"
    ><span class="brand-mark">≋</span><span
      >TAS <strong>Explorer</strong><small>ICY SEAS / TELEMETRY ARCHIVE STANDARD</small></span
    ></a
  >
  <nav aria-label="Main navigation">
    <a href="/">Archives</a><a href="/ingestion">Ingestion</a><a href="/help">Help</a><span class="muted"
      >STANDARD v0.2</span
    >
  </nav>
  <span class="local-badge"><span></span> LOCAL WORKSPACE</span>
</header>
{@render children()}
<footer class="app-footer">
  <span>TAS EXPLORER <span class="muted">/ Scientific archive workspace</span></span><span
    >UTC time · Read-side scientific evaluation</span
  >
</footer>
