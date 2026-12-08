<script lang="ts">
  import { onMount } from 'svelte';

  interface LogEntry {
    mac: string;
    level: string;
    tag: string;
    message: string;
    received_at: string;
  }

  const LEVELS = ['DEBUG', 'INFO', 'WARN', 'ERROR'];

  let logs       = $state<LogEntry[]>([]);
  let loading    = $state(false);
  let error      = $state<string | null>(null);
  let macFilter  = $state('');
  let levelFilter = $state('');
  let autoRefresh = $state(true);

  /* Level filtering is client-side; MAC filtering is server-side.
     Each row gets a stable key (the API has no id) so that when new lines
     arrive the existing rows stay put and only the new ones are inserted,
     instead of every row being rewritten with its neighbour's content. */
  let filtered = $derived.by(() => {
    const seen = new Map<string, number>();
    const rows = (levelFilter ? logs.filter(l => l.level === levelFilter) : logs).map(entry => {
      const base = `${entry.received_at}|${entry.mac}|${entry.tag}|${entry.message}`;
      const n = seen.get(base) ?? 0;
      seen.set(base, n + 1);
      return { entry, key: n ? `${base}#${n}` : base };
    });
    return rows.reverse();
  });

  /* Devices are shown and chosen by name. Names come from the device list;
     a device that has been removed falls back to its MAC. The filter itself
     still goes to the server as a MAC. */
  let deviceNames = $state<Record<string, string>>({});
  const nameOf = (mac: string) => deviceNames[mac] ?? mac;

  async function fetchDeviceNames() {
    try {
      const res = await fetch('/clients/');
      if (!res.ok) return;
      const list: { name: string; mac: string }[] = await res.json();
      const next = Object.fromEntries(list.map(c => [c.mac, c.name]));
      if (JSON.stringify(next) !== JSON.stringify(deviceNames)) deviceNames = next;
    } catch { /* keep the names already known */ }
  }

  /* Every known device, plus any that only appear in the logs. */
  let knownDevices = $derived(
    [...new Set([...Object.keys(deviceNames), ...logs.map(l => l.mac), ...(macFilter ? [macFilter] : [])])]
      .map(mac => ({ mac, name: nameOf(mac) }))
      .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }))
  );

  let fetchSeq = 0;
  let lastSig = '';

  /* Only a manual refresh or a filter change shows "Loading…"; the 5-second
     background refresh is silent, and leaves the table alone when nothing
     new has arrived. */
  async function fetchLogs(manual = false) {
    const seq = ++fetchSeq;
    if (manual) loading = true;
    try {
      const params = new URLSearchParams({ limit: '500' });
      if (macFilter) params.set('mac', macFilter);
      const res = await fetch(`/logs/?${params}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const next: LogEntry[] = await res.json();
      if (seq !== fetchSeq) return;   /* a newer request has taken over */
      const last = next[next.length - 1];
      const sig = `${macFilter}|${next.length}|${next[0]?.received_at}|${last?.received_at}|${last?.message}`;
      if (sig !== lastSig) {
        lastSig = sig;
        logs = next;
      }
      error = null;
    } catch (e) {
      if (seq === fetchSeq) error = e instanceof Error ? e.message : 'Fetch failed';
    } finally {
      if (seq === fetchSeq) loading = false;
    }
  }

  /* Re-fetch when MAC filter changes. */
  $effect(() => {
    macFilter; // track
    fetchLogs(true);
  });

  onMount(() => {
    fetchDeviceNames();
    const id = setInterval(() => { if (autoRefresh) { fetchLogs(); fetchDeviceNames(); } }, 5000);
    return () => clearInterval(id);
  });

  function fmt(iso: string) {
    return new Date(iso).toLocaleString();
  }
</script>

<div class="log-viewer">
  <div class="toolbar">
    <h2>Device Logs</h2>

    <div class="filters">
      <!-- Device filter -->
      <label>
        <span>Device</span>
        <select bind:value={macFilter}>
          <option value="">All devices</option>
          {#each knownDevices as dev (dev.mac)}
            <option value={dev.mac}>{dev.name}</option>
          {/each}
        </select>
      </label>

      <!-- Level filter -->
      <label>
        <span>Level</span>
        <select bind:value={levelFilter}>
          <option value="">All levels</option>
          {#each LEVELS as lvl}
            <option value={lvl}>{lvl}</option>
          {/each}
        </select>
      </label>
    </div>

    <div class="actions">
      <label class="toggle">
        <input type="checkbox" bind:checked={autoRefresh} />
        Auto-refresh
      </label>
      <button onclick={() => fetchLogs(true)} disabled={loading}>
        {loading ? 'Loading…' : 'Refresh'}
      </button>
    </div>
  </div>

  {#if error}
    <p class="error">{error}</p>
  {/if}

  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Time</th>
          <th>Device</th>
          <th>Level</th>
          <th>Tag</th>
          <th>Message</th>
        </tr>
      </thead>
      <tbody>
        {#if filtered.length === 0}
          <tr>
            <td colspan="5" class="empty">
              {loading ? 'Loading…' : 'No logs found.'}
            </td>
          </tr>
        {/if}
        {#each filtered as { entry, key } (key)}
          <tr>
            <td class="mono nowrap">{fmt(entry.received_at)}</td>
            <td class="mono nowrap" title={entry.mac}>{nameOf(entry.mac)}</td>
            <td><span class="badge {entry.level.toLowerCase()}">{entry.level}</span></td>
            <td class="mono">{entry.tag}</td>
            <td class="message">{entry.message}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  </div>

  <p class="count">{filtered.length} entr{filtered.length === 1 ? 'y' : 'ies'}</p>
</div>

<style>
  .log-viewer {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    font-family: system-ui, sans-serif;
    font-size: 0.9rem;
  }

  /* ── toolbar ── */
  .toolbar {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 1rem;
  }

  .toolbar h2 {
    margin: 0;
    font-size: 1.1rem;
    font-weight: 600;
    flex-shrink: 0;
  }

  .filters {
    display: flex;
    gap: 0.75rem;
    flex-wrap: wrap;
  }

  .filters label {
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }

  .filters span {
    color: #888;
    font-size: 0.8rem;
  }

  .filters select {
    padding: 0.3rem 0.5rem;
    border: 1px solid #333;
    border-radius: 4px;
    background: #1a1a1a;
    color: inherit;
    font-size: 0.85rem;
  }

  .actions {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    margin-left: auto;
  }

  .toggle {
    display: flex;
    align-items: center;
    gap: 0.35rem;
    cursor: pointer;
    color: #aaa;
    font-size: 0.85rem;
  }

  button {
    padding: 0.3rem 0.8rem;
    border: 1px solid #444;
    border-radius: 4px;
    background: #2a2a2a;
    color: inherit;
    cursor: pointer;
    font-size: 0.85rem;
  }

  button:hover:not(:disabled) { background: #3a3a3a; }
  button:disabled { opacity: 0.5; cursor: default; }

  /* ── table ── */
  /* Fixed-height scroll area: the page no longer grows and shrinks with the
     number of log lines, and the header stays visible while scrolling. */
  .table-wrap {
    overflow: auto;
    height: 60vh;
    min-height: 16rem;
    border: 1px solid #2a2a2a;
    border-radius: 6px;
  }

  thead th {
    position: sticky;
    top: 0;
    z-index: 1;
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.85rem;
  }

  th {
    text-align: left;
    padding: 0.5rem 0.75rem;
    background: #1a1a1a;
    color: #aaa;
    font-weight: 500;
    border-bottom: 1px solid #2a2a2a;
    white-space: nowrap;
  }

  td {
    padding: 0.45rem 0.75rem;
    border-bottom: 1px solid #1e1e1e;
    vertical-align: top;
  }

  tr:last-child td { border-bottom: none; }
  tr:hover td { background: #161616; }

  .mono { font-family: monospace; }
  .nowrap { white-space: nowrap; }
  .message { word-break: break-word; max-width: 40ch; }

  .empty {
    text-align: center;
    padding: 2rem;
    color: #666;
  }

  /* ── level badges ── */
  .badge {
    display: inline-block;
    padding: 0.15rem 0.45rem;
    border-radius: 3px;
    font-size: 0.75rem;
    font-weight: 600;
    font-family: monospace;
    letter-spacing: 0.03em;
  }

  .badge.debug   { background: #2a2a2a; color: #888; }
  .badge.info    { background: #0d2d4a; color: #5ab4f5; }
  .badge.warn    { background: #3a2a00; color: #f0b840; }
  .badge.warning { background: #3a2a00; color: #f0b840; }
  .badge.error   { background: #3a0d0d; color: #f55; }

  /* ── footer ── */
  .error {
    color: #f55;
    font-size: 0.85rem;
    margin: 0;
  }

  .count {
    color: #555;
    font-size: 0.8rem;
    margin: 0;
    text-align: right;
  }

  @media (pointer: coarse) {
    button, .filters select {
      min-height: 2.5rem;
    }

    .toggle input {
      width: 1.25rem;
      height: 1.25rem;
    }
  }

  /* Phones, portrait or landscape: five columns leave no room for the message,
     so each entry becomes a block with time, MAC, level and tag on top and
     the message underneath. */
  @media (max-width: 900px) {
    .toolbar {
      gap: 0.6rem;
    }

    .filters select {
      max-width: 11rem;
    }

    thead {
      display: none;
    }

    table, tbody {
      display: block;
    }

    tr {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 0.15rem 0.6rem;
      padding: 0.5rem 0.6rem;
      border-bottom: 1px solid #1e1e1e;
    }

    tr:last-child {
      border-bottom: none;
    }

    td {
      padding: 0;
      border: none;
      font-size: 0.75rem;
      color: #888;
    }

    td.message {
      flex-basis: 100%;
      max-width: none;
      font-size: 0.85rem;
      color: inherit;
    }

    td.empty {
      flex: 1;
      padding: 2rem 0;
    }
  }
</style>
