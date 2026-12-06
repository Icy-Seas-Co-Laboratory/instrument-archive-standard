<script lang="ts">
  import '../app.css';
  let { children } = $props();
</script>

<svelte:head
  ><title>IAS Explorer · Icy Seas</title><meta
    name="description"
    content="Inspect scientific instrument data archives, quality flags, and source observations."
  /></svelte:head
>
<header class="topbar">
  <a class="brand" href="/"
    ><span class="brand-mark">≋</span><span
      >IAS <strong>Explorer</strong><small>ICY SEAS / INSTRUMENT ARCHIVE STANDARD</small></span
    ></a
  >
  <nav aria-label="Main navigation">
    <a href="/">Archives</a><a href="/ingestion">Ingestion</a><a href="/help">Help</a><span
      class="muted">STANDARD v0.2</span
    >
  </nav>
  <span class="local-badge"><span></span> LOCAL WORKSPACE</span>
</header>
{@render children()}
<footer class="app-footer">
  <span>IAS EXPLORER <span class="muted">/ Scientific archive workspace</span></span><span
    >UTC time · Read-side scientific evaluation</span
  >
</footer>
