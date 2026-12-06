<script lang="ts">
  import { tick, type Snippet } from 'svelte';
  export interface LogTypeTab {
    id: string;
    label: string;
    detail?: string;
    attention?: boolean;
  }
  let {
    id,
    label,
    items,
    value = $bindable(''),
    note = 'Drafts stay with each log type',
    children
  }: {
    id: string;
    label: string;
    items: LogTypeTab[];
    value?: string;
    note?: string;
    children: Snippet;
  } = $props();
  let selected = $derived(
    Math.max(
      0,
      items.findIndex((item) => item.id === value)
    )
  );
  let list: HTMLDivElement;
  $effect(() => {
    if (items.length && !items.some((item) => item.id === value)) value = items[0].id;
  });
  async function jump(event: Event) {
    value = (event.currentTarget as HTMLSelectElement).value;
    await tick();
    list
      .querySelector<HTMLButtonElement>('[aria-selected="true"]')
      ?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }
  function navigate(event: KeyboardEvent, index: number) {
    const next =
      event.key === 'ArrowRight'
        ? (index + 1) % items.length
        : event.key === 'ArrowLeft'
          ? (index + items.length - 1) % items.length
          : event.key === 'Home'
            ? 0
            : event.key === 'End'
              ? items.length - 1
              : -1;
    if (next < 0) return;
    event.preventDefault();
    value = items[next].id;
    const target = list.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next];
    target?.focus();
    target?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }
</script>

<div class="type-tabs">
  <div class="tab-caption">
    <strong>{label}</strong><span
      >{items.length} {items.length === 1 ? 'tab' : 'tabs'} · {note}</span
    >
  </div>
  {#if items.length > 8}<label class="jump"
      >Jump to log type<select aria-label={`Jump to ${label.toLowerCase()}`} {value} onchange={jump}
        >{#each items as item (item.id)}<option value={item.id}
            >{item.label}{item.detail ? ` · ${item.detail}` : ''}</option
          >{/each}</select
      ></label
    >{/if}
  <div
    class="tab-list"
    bind:this={list}
    role="tablist"
    aria-label={label}
    aria-orientation="horizontal"
  >
    {#each items as item, index (item.id)}
      <button
        type="button"
        role="tab"
        id={`${id}-tab-${index}`}
        aria-controls={`${id}-panel`}
        aria-selected={selected === index}
        tabindex={selected === index ? 0 : -1}
        class:attention={item.attention}
        onclick={() => (value = item.id)}
        onkeydown={(event) => navigate(event, index)}
        title={item.id}
      >
        <span>{item.label}</span>{#if item.detail}<small>{item.detail}</small>{/if}
      </button>
    {/each}
  </div>
  <div
    class="tab-panel"
    role="tabpanel"
    id={`${id}-panel`}
    aria-labelledby={`${id}-tab-${selected}`}
    tabindex="0"
  >
    {@render children()}
  </div>
</div>

<style>
  .type-tabs {
    min-width: 0;
    max-width: 100%;
  }
  .tab-caption {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0.5rem 1rem;
    margin: 1rem 0 0.65rem;
  }
  .tab-caption strong {
    font-size: 0.9rem;
  }
  .tab-caption > span {
    font-size: 0.76rem;
    color: #607887;
  }
  .jump {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem;
    font-size: 0.8rem;
    margin: 0.5rem 0;
  }
  .jump select {
    max-width: min(100%, 24rem);
    min-width: 0;
  }
  .tab-list {
    display: flex;
    overflow-x: auto;
    overscroll-behavior-x: contain;
    gap: 0.35rem;
    border-bottom: 1px solid var(--border, #d5e0e6);
    padding: 0.2rem 0.15rem 0;
    scrollbar-width: thin;
  }
  button {
    flex: 0 0 auto;
    max-width: 19rem;
    display: grid;
    gap: 0.3rem;
    text-align: left;
    padding: 0.75rem 1rem;
    border: 1px solid var(--border, #d5e0e6);
    border-bottom: 3px solid transparent;
    border-radius: 6px 6px 0 0;
    background: #f2f6f8;
    color: #284553;
    cursor: pointer;
    font: inherit;
  }
  button span {
    overflow-wrap: anywhere;
    font-size: 0.9rem;
    font-weight: 650;
  }
  button small {
    color: #607887;
    font-size: 0.73rem;
  }
  button[aria-selected='true'] {
    background: white;
    border-bottom-color: #147d91;
    color: #0d6576;
  }
  button.attention small {
    color: #98600c;
  }
  button:focus-visible,
  .tab-panel:focus-visible {
    outline: 2px solid #147d91;
    outline-offset: 2px;
  }
  .tab-panel {
    min-width: 0;
    padding-top: 1rem;
  }
  @media (max-width: 600px) {
    button {
      max-width: 13rem;
      padding: 0.65rem 0.8rem;
    }
  }
</style>
