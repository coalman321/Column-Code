<script lang="ts">
  import { onMount } from 'svelte';
  import ColorPicker from './ColorPicker.svelte';
  import type { RGBWColor } from './ColorPicker.svelte';

  interface SleepInfo {
    state: 'pending' | 'sleeping' | 'waking';
    until: string | null;          /* ISO time the node wakes; null = until woken */
    checkin_minutes: number;
    next_checkin: string | null;
  }

  interface Client {
    name: string;  /* display_name or MAC */
    mac?: string;
    display_name?: string | null;
    last_seen?: string;
    connected: boolean;
    battery_percent?: number | null;
    battery_mv?: number | null;
    battery_rate?: number | null;
    charge_state?: 'charging' | 'discharging' | 'full' | 'idle' | null;
    color?: RGBWColor;
    firmware_version?: string | null;
    sleep?: SleepInfo | null;
  }

  let { presets = $bindable<any[]>([]), currentColor = $bindable<RGBWColor>({ r: 0, g: 0, b: 0, w: 0 }) } = $props();

  let clients              = $state<Client[]>([]);
  let loading              = $state(false);
  let error                = $state<string | null>(null);
  let autoRefresh          = $state(true);
  let colors               = $state<Record<string, RGBWColor>>({});
  let openMac              = $state<string | null>(null);
  let popoverStyle         = $state('');
  let currentFirmwareVersion = $state<string | null>(null);
  let listEl       = $state<HTMLElement | null>(null);

  const debounceTimers: Record<string, ReturnType<typeof setTimeout>> = {};
  let sleepPending    = $state<Record<string, boolean>>({});
  let deletePending   = $state<Record<string, boolean>>({});
  let sleepAllPending = $state(false);
  let otaPending      = $state<Record<string, boolean>>({});
  let blinkPending    = $state<Record<string, boolean>>({});
  let openAll         = $state(false);
  let allSwatchEl     = $state<HTMLElement | null>(null);
  let allPopoverStyle = $state('');
  let presetOpen      = $state<string | null>(null);
  let detailMac       = $state<string | null>(null);   /* node whose details dialog is open */
  let renameError     = $state<string | null>(null);
  let editingValue    = $state('');
  let renamePending   = $state<Record<string, boolean>>({});

  let loaded = false;   /* first fetch finished */
  let fetchSeq = 0;

  /* Refresh the list. The summary and every client's details are fetched
     first and applied in one assignment, merged over what is already shown,
     so rows keep their battery / firmware / last-seen values while a refresh
     is in flight instead of blanking and filling in one by one. Only a
     manual refresh (or the first load) shows the "Loading…" state. */
  async function fetchClients(manual = false) {
    const seq = ++fetchSeq;
    if (manual || !loaded) loading = true;
    try {
      const res = await fetch('/clients/');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const list: Client[] = await res.json();
      const details = await Promise.all(list.map(c => fetchDeviceInfo(c.name)));
      if (seq !== fetchSeq) return;   /* a newer refresh has taken over */
      if (dragMac || orderPending) return;   /* don't reshuffle rows mid-reorder */

      const prev = new Map(clients.map(c => [c.name, c]));
      const next = list.map((c, i) => ({ ...prev.get(c.name), ...c, ...(details[i] ?? {}) }));
      if (JSON.stringify(next) !== JSON.stringify(clients)) clients = next;

      for (const d of details) {
        if (d?.mac && d.color && JSON.stringify(colors[d.mac]) !== JSON.stringify(d.color)) {
          colors[d.mac] = d.color;
        }
      }
      error = null;
    } catch (e) {
      if (seq === fetchSeq) error = e instanceof Error ? e.message : 'Fetch failed';
    } finally {
      if (seq === fetchSeq) {
        loaded = true;
        loading = false;
      }
    }
  }

  const CHARGE_LABELS = {
    charging: 'Charging',
    discharging: 'On battery',
    full: 'Full',
    idle: 'Holding steady',
  };

  function batteryTitle(c: Client): string {
    if (c.battery_percent == null) return 'Battery data unavailable';
    const parts = [`${c.battery_mv}mV`];
    if (c.charge_state) {
      const rate = c.battery_rate ?? 0;
      parts.push(`${CHARGE_LABELS[c.charge_state]} (${rate > 0 ? '+' : ''}${rate.toFixed(1)}%/hr)`);
    }
    return parts.join(' · ');
  }

  async function fetchDeviceInfo(name: string): Promise<Partial<Client> | null> {
    try {
      const res = await fetch(`/clients/${encodeURIComponent(name)}`);
      if (!res.ok) return null;
      const data = await res.json();
      return {
        mac: data.mac,
        display_name: data.display_name,
        last_seen: data.last_seen,
        battery_percent: data.battery_percent,
        battery_mv: data.battery_mv,
        battery_rate: data.battery_rate,
        charge_state: data.charge_state,
        firmware_version: data.firmware_version,
        sleep: data.sleep,
        color: data.color,
      };
    } catch {
      return null;
    }
  }

  async function fetchCurrentFirmwareVersion() {
    try {
      const res = await fetch('/firmware/version');
      if (res.ok) {
        const data = await res.json();
        currentFirmwareVersion = data.version;
      }
    } catch {}
  }

  function putColor(mac: string, color: RGBWColor) {
    clearTimeout(debounceTimers[mac]);
    debounceTimers[mac] = setTimeout(async () => {
      try {
        await fetch(`/colors/${mac}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(color),
        });
      } catch { /* device retains last color */ }
    }, 150);
  }

  /* ── sleep ──────────────────────────────────────────────────────────── */
  const ALL = '__all__';
  let sleepTarget       = $state<string | null>(null);   /* client name, ALL, or closed */
  let sleepPopoverStyle = $state('');
  let sleepUntilLocal   = $state('');                    /* datetime-local value */
  let sleepCheckin      = $state('');                    /* minutes; '' = server default */
  let sleepError        = $state<string | null>(null);

  function toLocalInput(d: Date): string {
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
         + `T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function setSleepHours(hours: number) {
    sleepUntilLocal = toLocalInput(new Date(Date.now() + hours * 3600_000));
  }

  function setSleepTomorrow(hour: number) {
    const d = new Date();
    d.setDate(d.getDate() + 1);
    d.setHours(hour, 0, 0, 0);
    sleepUntilLocal = toLocalInput(d);
  }

  function openSleep(target: string, e: MouseEvent) {
    e.stopPropagation();
    openMac = null; openAll = false;
    if (sleepTarget === target) { sleepTarget = null; return; }
    if (!listEl) return;
    const btnRect  = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const listRect = listEl.getBoundingClientRect();
    sleepPopoverStyle = `top:${btnRect.bottom - listRect.top + 8}px;right:${listRect.right - btnRect.right}px`;
    const current = target === ALL ? null : clients.find(c => c.name === target)?.sleep;
    if (current?.until) {
      sleepUntilLocal = toLocalInput(new Date(current.until));
      sleepCheckin = String(current.checkin_minutes);
    } else {
      setSleepHours(8);
    }
    sleepError = null;
    sleepTarget = target;
  }

  function sleepTargets(): Client[] {
    if (sleepTarget === ALL) return clients.filter(c => c.connected && c.mac && !c.sleep);
    return clients.filter(c => c.name === sleepTarget && c.mac);
  }

  async function sendSleep(c: Client, body: object | null) {
    const res = await fetch(`/clients/sleep/${c.mac}`, body ? {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    } : { method: 'POST' });
    if (!res.ok) {
      const detail = (await res.json().catch(() => null))?.detail;
      throw new Error(`${c.display_name || c.name}: ${detail || `HTTP ${res.status}`}`);
    }
    c.sleep = await res.json();
  }

  /* timed = true: sleep until the chosen time; false: until the wake button. */
  async function submitSleep(timed: boolean) {
    const targets = sleepTargets();
    if (targets.length === 0) { sleepError = 'No clients to send to'; return; }
    let body: Record<string, unknown> | null = null;
    if (timed) {
      const until = new Date(sleepUntilLocal);
      if (isNaN(until.getTime())) { sleepError = 'Pick a wake time'; return; }
      if (until.getTime() < Date.now() + 30_000) { sleepError = 'Wake time must be in the future'; return; }
      body = { until: until.toISOString() };
      if (sleepCheckin) body.checkin_minutes = Number(sleepCheckin);
    }
    const key = sleepTarget!;
    sleepError = null;
    if (key === ALL) sleepAllPending = true;
    else sleepPending = { ...sleepPending, [key]: true };
    try {
      const results = await Promise.allSettled(targets.map(c => sendSleep(c, body)));
      const failed = results.filter(r => r.status === 'rejected') as PromiseRejectedResult[];
      clients = [...clients];
      if (failed.length) sleepError = failed.map(f => f.reason?.message ?? 'failed').join('; ');
      else sleepTarget = null;
    } finally {
      if (key === ALL) sleepAllPending = false;
      else sleepPending = { ...sleepPending, [key]: false };
    }
  }

  async function cancelSleep(name: string) {
    const client = clients.find(c => c.name === name);
    if (!client?.mac) return;
    sleepError = null;
    sleepPending = { ...sleepPending, [name]: true };
    try {
      const res = await fetch(`/clients/sleep/${client.mac}`, { method: 'DELETE' });
      if (!res.ok) {
        const detail = (await res.json().catch(() => null))?.detail;
        throw new Error(detail || `HTTP ${res.status}`);
      }
      client.sleep = await res.json();
      clients = [...clients];
      sleepTarget = null;
    } catch (e) {
      sleepError = e instanceof Error ? e.message : 'Cancel failed';
    } finally {
      sleepPending = { ...sleepPending, [name]: false };
    }
  }

  function clock(iso: string): string {
    const d = new Date(iso);
    const time = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    if (d.toDateString() === new Date().toDateString()) return time;
    return `${d.toLocaleDateString([], { weekday: 'short' })} ${time}`;
  }

  function sleepLabel(sl: SleepInfo): string {
    if (sl.state === 'pending') return 'Going to sleep…';
    if (sl.state === 'waking')  return sl.next_checkin ? `Waking by ${clock(sl.next_checkin)}` : 'Waking at next check-in';
    return sl.until ? `Asleep · wakes ${clock(sl.until)}` : 'Asleep until woken';
  }

  function sleepTitle(sl: SleepInfo): string {
    if (!sl.until) return 'Press the wake button on the node to wake it';
    const next = sl.next_checkin ? `; next by ${clock(sl.next_checkin)}` : '';
    return `Checks in every ${sl.checkin_minutes} min${next}. The wake button wakes it early.`;
  }

  async function deleteClient(name: string, connected: boolean) {
    const client = clients.find(c => c.name === name);
    if (!client?.mac) return;
    const label = connected ? `⚠ ${name} is still online. Remove anyway?` : `Remove ${name}?`;
    if (!confirm(label)) return;
    deletePending = { ...deletePending, [name]: true };
    try {
      const res = await fetch(`/clients/${client.mac}`, { method: 'DELETE' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      clients = clients.filter(c => c.name !== name);
      if (detailMac === client.mac) detailMac = null;
      if (client.mac) {
        const { [client.mac]: _, ...rest } = colors;
        colors = rest;
      }
    } catch (e) {
      error = e instanceof Error ? e.message : 'Delete failed';
    } finally {
      deletePending = { ...deletePending, [name]: false };
    }
  }

  async function triggerOTA(name: string) {
    const client = clients.find(c => c.name === name);
    if (!client?.mac) return;
    if (!confirm(`Trigger OTA re-flash on ${name}?`)) return;
    otaPending[name] = true;
    try {
      const res = await fetch(`/ota/${client.mac}`, { method: 'POST' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
    } catch (e) {
      console.error('OTA trigger failed:', e);
    } finally {
      otaPending[name] = false;
    }
  }

  async function triggerBlink(name: string) {
    const client = clients.find(c => c.name === name);
    if (!client?.mac) return;
    blinkPending[name] = true;
    try {
      const res = await fetch(`/clients/blink/${client.mac}`, { method: 'POST' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
    } catch (e) {
      console.error('Blink trigger failed:', e);
    } finally {
      blinkPending[name] = false;
    }
  }

  /* ── node details dialog ────────────────────────────────────────────── */
  /* Tracked by MAC: the row's name changes when the node is renamed. */
  let detail = $derived(detailMac ? clients.find(c => c.mac === detailMac) ?? null : null);

  function openDetail(client: Client, e: MouseEvent) {
    e.stopPropagation();
    if (!client.mac) return;
    openMac = null; openAll = false; sleepTarget = null;
    editingValue = client.display_name || '';
    renameError = null;
    detailMac = client.mac;
  }

  function closeDetail() {
    detailMac = null;
  }

  async function saveName(client: Client) {
    if (!client.mac) return;
    const key = client.name;
    const value = editingValue.trim();
    if (value === (client.display_name || '')) return;
    if (value && clients.some(c => c.mac !== client.mac && c.name.toLowerCase() === value.toLowerCase())) {
      renameError = 'Another node already has that name';
      return;
    }
    renameError = null;
    renamePending = { ...renamePending, [key]: true };
    try {
      const res = await fetch(`/clients/name/${client.mac}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: value || null }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      ++fetchSeq;            /* a refresh in flight still has the old name */
      client.display_name = value || null;
      client.name = value || client.mac;
      editingValue = value;
      clients = [...clients];
    } catch (e) {
      renameError = e instanceof Error ? `Rename failed: ${e.message}` : 'Rename failed';
    } finally {
      renamePending = { ...renamePending, [key]: false };
    }
  }

  function putAllColor(color: RGBWColor) {
    currentColor = color;
    /* A colour for every device ends the rainbow cycle, which would
       otherwise overwrite it. putColor is debounced, so the stop is sent
       first; devices are not restored since they are about to be set. */
    fetch('/cycle/stop?restore=false', { method: 'POST' }).catch(() => {});
    for (const c of clients) {
      if (c.mac) {
        colors[c.mac] = color;
        putColor(c.mac, color);
      }
    }
  }

  /* ── rainbow cycle order ────────────────────────────────────────────── */
  /* The list is shown in cycle order: with N devices, each row sits 1/N of
     the colour wheel after the one above it. */
  let orderPending = $state(false);
  let dragMac      = $state<string | null>(null);   /* row being dragged */
  let dragY = 0;
  let dragStartOrder = '';
  let dragFrame = 0;

  const orderKey = (list: Client[]) => list.map(c => c.mac).join(',');

  async function saveOrder() {
    orderPending = true;
    try {
      const res = await fetch('/cycle/order', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ order: clients.map(c => c.mac) }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
    } catch (e) {
      error = e instanceof Error ? `Reorder failed: ${e.message}` : 'Reorder failed';
      orderPending = false;
      await fetchClients();
    } finally {
      orderPending = false;
    }
  }

  function moveTo(from: number, to: number) {
    const next = [...clients];
    const [row] = next.splice(from, 1);
    next.splice(to, 0, row);
    clients = next;
  }

  /* Keyboard: arrow keys on the handle move the row one place. */
  function moveClient(index: number, delta: number) {
    const target = index + delta;
    if (target < 0 || target >= clients.length || orderPending) return;
    if (clients.some(c => !c.mac)) return;
    ++fetchSeq;            /* drop any refresh already in flight */
    moveTo(index, target);
    saveOrder();
  }

  /* Dragging uses pointer events, so it works with a finger as well as a
     mouse. The row follows the pointer by changing places with its
     neighbours; the order is saved once, on release. */
  function dragStart(e: PointerEvent, mac: string | undefined) {
    if (!mac || orderPending || dragMac || clients.some(c => !c.mac)) return;
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    e.preventDefault();
    ++fetchSeq;
    dragMac = mac;
    dragY = e.clientY;
    dragStartOrder = orderKey(clients);
    window.addEventListener('pointermove', dragMove);
    window.addEventListener('pointerup', dragEnd);
    window.addEventListener('pointercancel', dragEnd);
    dragFrame = requestAnimationFrame(dragTick);
  }

  function dragMove(e: PointerEvent) {
    dragY = e.clientY;
    dragReorder();
  }

  /* Scroll the page while the pointer is held near its top or bottom edge. */
  function dragTick() {
    if (!dragMac) return;
    const edge = 56;
    if (dragY < edge) window.scrollBy(0, -10);
    else if (dragY > window.innerHeight - edge) window.scrollBy(0, 10);
    dragReorder();
    dragFrame = requestAnimationFrame(dragTick);
  }

  function dragReorder() {
    if (!dragMac || !listEl) return;
    const rows = [...listEl.querySelectorAll<HTMLElement>('li[data-mac]')];
    const from = rows.findIndex(r => r.dataset.mac === dragMac);
    if (from < 0) return;
    const own = rows[from].getBoundingClientRect().height;
    /* Step past a neighbour once the pointer is far enough into it that the
       dragged row, which may be a different height, will sit under the
       pointer afterwards; otherwise the two would swap back and forth. */
    let to = from;
    while (to + 1 < rows.length && dragY > rows[to + 1].getBoundingClientRect().bottom - own) to++;
    if (to === from) {
      while (to - 1 >= 0 && dragY < rows[to - 1].getBoundingClientRect().top + own) to--;
    }
    if (to !== from) moveTo(from, to);
  }

  function dragEnd() {
    window.removeEventListener('pointermove', dragMove);
    window.removeEventListener('pointerup', dragEnd);
    window.removeEventListener('pointercancel', dragEnd);
    cancelAnimationFrame(dragFrame);
    dragMac = null;
    if (orderKey(clients) !== dragStartOrder) saveOrder();
  }

  export function applyPresetToAll(color: RGBWColor) {
    putAllColor(color);
  }

  function openAllPicker(e: MouseEvent) {
    e.stopPropagation();
    sleepTarget = null;
    if (openAll) { openAll = false; return; }
    if (!listEl || !allSwatchEl) return;
    const swatchRect = allSwatchEl.getBoundingClientRect();
    const listRect   = listEl.getBoundingClientRect();
    const top   = swatchRect.bottom - listRect.top + 8;
    const right = listRect.right - swatchRect.right;
    allPopoverStyle = `top:${top}px;right:${right}px`;
    openAll = true;
  }

  function swatchBg(c: RGBWColor): string {
    const a = c.w / 255;
    const blend = (ch: number) => Math.round(ch + (255 - ch) * a);
    return `rgb(${blend(c.r)}, ${blend(c.g)}, ${blend(c.b)})`;
  }

  function openPicker(mac: string, e: MouseEvent) {
    e.stopPropagation();
    sleepTarget = null;
    if (openMac === mac) { openMac = null; return; }
    if (!listEl) return;
    const swatchRect = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const listRect   = listEl.getBoundingClientRect();
    const top   = swatchRect.bottom - listRect.top + 8;
    const right = listRect.right - swatchRect.right;
    popoverStyle = `top:${top}px;right:${right}px`;
    openMac = mac;
  }

  onMount(() => {
    fetchClients();
    fetchCurrentFirmwareVersion();
    const id = setInterval(() => { if (autoRefresh) fetchClients(); }, 5000);
    return () => clearInterval(id);
  });

  let online  = $derived(clients.filter(c => c.connected).length);
  let offline = $derived(clients.filter(c => !c.connected).length);

  function timeAgo(iso: string) {
    const diff = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
    if (diff < 60)   return `${diff}s ago`;
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    return `${Math.floor(diff / 3600)}h ago`;
  }

</script>

<svelte:window
  onclick={() => { openMac = null; openAll = false; sleepTarget = null; }}
  onkeydown={(e) => { if (e.key === 'Escape') closeDetail(); }}
/>

<div class="client-list" bind:this={listEl}>
  <div class="toolbar">
    <h2>Connected Clients</h2>

    <div class="summary">
      <span class="pill online">{online} online</span>
      {#if offline > 0}
        <span class="pill offline">{offline} offline</span>
      {/if}
    </div>

    <div class="actions">
      <label class="toggle">
        <input type="checkbox" bind:checked={autoRefresh} />
        Auto-refresh
      </label>
      <button onclick={() => fetchClients(true)} disabled={loading}>
        {loading ? 'Loading…' : 'Refresh'}
      </button>
      <button
        class="sleep-btn"
        onclick={(e) => openSleep(ALL, e)}
        disabled={sleepAllPending || online === 0}
        title="Put all online clients to sleep"
      >{sleepAllPending ? '…' : 'Sleep All'}</button>
      <button
        bind:this={allSwatchEl}
        class="swatch"
        class:active={openAll}
        style={`--bg: ${swatchBg(currentColor as RGBWColor)}`}
        onclick={openAllPicker}
        title="Set color on all clients"
        aria-label="Set color on all clients"
      ></button>
    </div>
  </div>

  {#if error}
    <p class="error">{error}</p>
  {/if}

  {#if clients.length === 0 && !loading}
    <p class="empty">No clients have connected yet.</p>
  {:else}
    <ul>
      {#each clients as client, i (client.name)}
        {@const color = client.mac ? colors[client.mac] : undefined}
        <li data-mac={client.mac} class:dragging={dragMac !== null && dragMac === client.mac} class:online={client.connected && !client.sleep} class:offline={!client.connected && !client.sleep} class:sleeping={!!client.sleep}>
          <button
            class="drag-handle"
            onpointerdown={(e) => dragStart(e, client.mac)}
            onkeydown={(e) => {
              if (e.key === 'ArrowUp') { e.preventDefault(); moveClient(i, -1); }
              else if (e.key === 'ArrowDown') { e.preventDefault(); moveClient(i, 1); }
            }}
            disabled={orderPending}
            aria-label="Reorder {client.name}: drag, or use the up and down arrow keys"
            title="Drag to set this column's place in the rainbow cycle"
          >⠿</button>
          <div class="dot"></div>
          <div class="left-group">
            <span class="slot" title="Position in the rainbow cycle">{i + 1}/{clients.length}</span>
            <button
              class="name-btn"
              title="Details and settings"
              aria-haspopup="dialog"
              onclick={(e) => openDetail(client, e)}
            >
              <div class="name-display">
                {client.display_name || client.name}
              </div>
            </button>
            <span class="battery" class:charging={client.charge_state === 'charging'} title={batteryTitle(client)}>
              {#if client.charge_state === 'charging'}<span class="charge-icon" aria-label="Charging">⚡</span>{/if}
              {client.battery_percent != null ? `${client.battery_percent}%` : '—'}
            </span>
            <span class="marker">
              {#if client.sleep}
                <span class="asleep-icon" title={sleepLabel(client.sleep)} aria-label="Asleep">💤</span>
              {:else if currentFirmwareVersion && client.firmware_version && client.firmware_version !== currentFirmwareVersion}
                <span class="update-badge" title="Firmware update available: open the node for details" aria-label="Firmware update available">⚠</span>
              {/if}
            </span>
            <span class="time">{client.last_seen ? timeAgo(client.last_seen) : 'unknown'}</span>
            </div>
          <div class="row-actions">
          <button
            class="blink-btn"
            onclick={() => triggerBlink(client.name)}
            disabled={blinkPending[client.name] || !client.connected || !!client.sleep}
            aria-label="Blink {client.name}"
            title="Flash green for 5 seconds"
          >{blinkPending[client.name] ? '…' : '💡'}</button>
          <button
            class="sleep-btn"
            onclick={(e) => openSleep(client.name, e)}
            disabled={sleepPending[client.name] || !(client.connected || client.sleep?.until)}
            aria-label="Sleep {client.name}"
            title={client.sleep?.until ? 'Change or cancel sleep' : 'Put to sleep'}
          >{#if sleepPending[client.name]}…{:else}<span class="label-wide">Sleep</span><span class="label-narrow" aria-hidden="true">🌙</span>{/if}</button>
          <button
            class="swatch"
            class:active={openMac === client.mac}
            style={color ? `--bg: ${swatchBg(color)}` : undefined}
            onclick={(e) => openPicker(client.mac, e)}
            aria-label="Set color for {client.mac}"
          ></button>
          </div>
        </li>
      {/each}
    </ul>
  {/if}
  {#if detail}
    {@const d = detail}
    {@const outdated = !!(currentFirmwareVersion && d.firmware_version && d.firmware_version !== currentFirmwareVersion)}
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div class="detail-backdrop" onclick={closeDetail}>
      <div
        class="detail"
        onclick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-label="Details for {d.name}"
        tabindex="-1"
      >
        <div class="detail-head">
          <div class="dot" class:on={d.connected && !d.sleep} class:asleep={!!d.sleep}></div>
          <h4>{d.display_name || d.name}</h4>
          <button class="detail-close" onclick={closeDetail} aria-label="Close">✕</button>
        </div>

        <label class="detail-field">
          <span>Name</span>
          <div class="detail-name">
            <input
              type="text"
              class="name-input"
              placeholder={d.mac}
              maxlength="40"
              bind:value={editingValue}
              onkeydown={(e) => { if (e.key === 'Enter') saveName(d); }}
            />
            <button
              class="name-save-btn"
              onclick={() => saveName(d)}
              disabled={renamePending[d.name] || editingValue.trim() === (d.display_name || '')}
            >{renamePending[d.name] ? '…' : 'Save'}</button>
          </div>
        </label>
        {#if renameError}
          <p class="error">{renameError}</p>
        {/if}

        <dl class="detail-info">
          <dt>MAC</dt>
          <dd class="mono">{d.mac}</dd>
          <dt>Status</dt>
          <dd>
            {d.sleep ? 'Asleep' : d.connected ? 'Online' : 'Offline'}
            · last seen {d.last_seen ? timeAgo(d.last_seen) : 'unknown'}
          </dd>
          <dt>Firmware</dt>
          <dd>
            {d.firmware_version ? `v${d.firmware_version}` : 'Not reported'}
            {#if outdated}
              <span class="firmware-version needs-update">⚠ v{currentFirmwareVersion} available</span>
            {/if}
          </dd>
          <dt>Battery</dt>
          <dd>
            {d.battery_percent != null ? `${d.battery_percent}%` : '—'}
            {#if batteryTitle(d)}· {batteryTitle(d)}{/if}
          </dd>
          <dt>Sleep</dt>
          <dd>
            {#if d.sleep}
              <span class="sleep-badge" class:waking={d.sleep.state === 'waking'}>{sleepLabel(d.sleep)}</span>
              <div class="detail-note">{sleepTitle(d.sleep)}</div>
            {:else}
              Awake
            {/if}
          </dd>
        </dl>

        <div class="detail-actions">
          <button
            class="ota-btn"
            onclick={() => triggerOTA(d.name)}
            disabled={otaPending[d.name]}
            title="Trigger OTA re-flash"
          >{otaPending[d.name] ? '…' : 'Update firmware (OTA)'}</button>
          <button
            class="delete-btn"
            onclick={() => deleteClient(d.name, d.connected)}
            disabled={deletePending[d.name]}
            title="Remove this node from the list"
          >{deletePending[d.name] ? '…' : 'Remove node'}</button>
        </div>
      </div>
    </div>
  {/if}
  {#if openAll || sleepTarget || openMac}
    <div class="backdrop" aria-hidden="true"></div>
  {/if}
  {#if openAll}
    <div
      class="popover"
      style={allPopoverStyle}
      onclick={(e) => e.stopPropagation()}
      role="dialog"
      aria-label="Set color on all clients"
    >
      <ColorPicker
        bind:value={currentColor as RGBWColor}
        onchange={(c) => putAllColor(c)}
      />
    </div>
  {/if}
  {#if sleepTarget}
    {@const target = sleepTarget}
    {@const asleep = target === ALL ? null : clients.find(c => c.name === target)?.sleep}
    {@const busy = target === ALL ? sleepAllPending : !!sleepPending[target]}
    <div
      class="popover sleep-popover"
      style={sleepPopoverStyle}
      onclick={(e) => e.stopPropagation()}
      role="dialog"
      aria-label="Sleep"
    >
      <div class="sleep-title">
        {#if target === ALL}Sleep all online clients{:else if asleep}Change wake time{:else}Sleep until{/if}
      </div>
      <div class="sleep-quick">
        <button onclick={() => setSleepHours(1)}>1 h</button>
        <button onclick={() => setSleepHours(4)}>4 h</button>
        <button onclick={() => setSleepHours(8)}>8 h</button>
        <button onclick={() => setSleepTomorrow(7)}>Tomorrow 07:00</button>
      </div>
      <label class="sleep-field">
        Wake at
        <input type="datetime-local" bind:value={sleepUntilLocal} />
      </label>
      <label class="sleep-field">
        Check in with server every
        <select bind:value={sleepCheckin}>
          <option value="">Server default</option>
          <option value="30">30 minutes</option>
          <option value="60">1 hour</option>
          <option value="120">2 hours</option>
          <option value="240">4 hours</option>
          <option value="480">8 hours</option>
        </select>
      </label>
      <p class="sleep-hint">
        {#if asleep}
          Takes effect at the node's next check-in{asleep.next_checkin ? ` (by ${clock(asleep.next_checkin)})` : ''}.
        {:else}
          Shorter check-ins react sooner to changes but use more battery.
        {/if}
      </p>
      {#if sleepError}
        <p class="error">{sleepError}</p>
      {/if}
      <div class="sleep-actions">
        <button class="sleep-btn primary" onclick={() => submitSleep(true)} disabled={busy}>
          {busy ? '…' : asleep ? 'Update wake time' : 'Sleep until then'}
        </button>
        {#if asleep}
          <button class="sleep-btn" onclick={() => cancelSleep(target)} disabled={busy || asleep.state === 'waking'}>
            Wake at next check-in
          </button>
        {:else}
          <button class="sleep-btn" onclick={() => submitSleep(false)} disabled={busy}
                  title="Sleeps until the wake button on the node is pressed">
            Until woken
          </button>
        {/if}
      </div>
    </div>
  {/if}
  {#if openMac}
    {@const mac = openMac}
    <div
      class="popover"
      style={popoverStyle}
      onclick={(e) => e.stopPropagation()}
      role="dialog"
      aria-label="Color picker"
    >
      {#if colors[mac]}
        <ColorPicker
          bind:value={colors[mac]}
          onchange={(c) => putColor(mac, c)}
        />
      {:else}
        <p class="popover-loading">Loading…</p>
      {/if}
    </div>
  {/if}
</div>

<style>
  .client-list {
    position: relative;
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
    gap: 0.75rem;
  }

  .toolbar h2 {
    margin: 0;
    font-size: 1.1rem;
    font-weight: 600;
    flex-shrink: 0;
  }

  .summary {
    display: flex;
    gap: 0.5rem;
  }

  .pill {
    padding: 0.15rem 0.6rem;
    border-radius: 999px;
    font-size: 0.75rem;
    font-weight: 600;
  }

  .pill.online  { background: #0d2d1a; color: #4caf82; }
  .pill.offline { background: #2a1a1a; color: #e05555; }

  .actions {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    justify-content: flex-end;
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
    white-space: nowrap;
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

  /* ── list ── */
  ul {
    list-style: none;
    margin: 0;
    padding: 0;
    border: 1px solid #2a2a2a;
    border-radius: 6px;
    overflow: hidden;
  }

  /* A row is the device's details followed by its buttons. When both do not
     fit on one line the buttons drop to a second line of their own. */
  li {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 0.5rem 0.75rem;
    padding: 0.6rem 0.875rem;
    border-bottom: 1px solid #1e1e1e;
  }

  .row-actions {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    margin-left: auto;
    flex-shrink: 0;
  }

  .label-narrow { display: none; }

  .slot {
    font-family: monospace;
    font-size: 0.7rem;
    color: #666;
    flex-shrink: 0;
  }

  .drag-handle {
    padding: 0.2rem 0.3rem;
    border: 1px solid transparent;
    border-radius: 4px;
    background: none;
    color: #666;
    font-size: 1rem;
    line-height: 1;
    cursor: grab;
    flex-shrink: 0;
    touch-action: none;      /* a finger on the handle drags, not scrolls */
    user-select: none;
    -webkit-user-select: none;
  }

  .drag-handle:hover:not(:disabled),
  .drag-handle:focus-visible {
    color: #ddd;
    border-color: #333;
    background: #1c1c1c;
  }

  .drag-handle:disabled { opacity: 0.3; cursor: default; }

  li.dragging {
    background: #1d2733;
    box-shadow: 0 0 0 1px #4a7ab5 inset, 0 6px 18px rgba(0, 0, 0, 0.6);
    position: relative;
    z-index: 1;
  }

  li.dragging .drag-handle { cursor: grabbing; color: #fff; }

  li:last-child { border-bottom: none; }
  li:hover { background: #161616; }

  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    flex-shrink: 0;
  }

  li.online  .dot { background: #4caf82; box-shadow: 0 0 6px #4caf8288; }
  li.offline .dot { background: #555; }
  li.sleeping .dot { background: #6666aa; }
  li.sleeping .name-btn { color: #888; }

  .sleep-badge {
    font-size: 0.75rem;
    color: #aaaaee;
    white-space: nowrap;
    padding: 0.2rem 0.5rem;
    background: rgba(136, 136, 204, 0.15);
    border-radius: 3px;
    flex-shrink: 0;
  }

  .sleep-badge.waking { color: #ffaa4a; background: rgba(255, 170, 74, 0.1); }

  .sleep-popover {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    width: 17rem;
  }

  .sleep-title { font-weight: 600; }

  .sleep-quick, .sleep-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.4rem;
  }

  .sleep-quick button {
    padding: 0.2rem 0.5rem;
    font-size: 0.75rem;
    border: 1px solid #333;
    border-radius: 4px;
    background: #222;
    color: #bbb;
    cursor: pointer;
  }

  .sleep-quick button:hover { border-color: #6666aa; color: #aaaaee; }

  .sleep-field {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    font-size: 0.75rem;
    color: #888;
  }

  .sleep-field input, .sleep-field select {
    padding: 0.3rem 0.4rem;
    border: 1px solid #333;
    border-radius: 4px;
    background: #111;
    color: #ddd;
    font-size: 0.85rem;
    color-scheme: dark;
  }

  .sleep-hint { margin: 0; font-size: 0.72rem; color: #666; }

  .sleep-btn.primary { background: #2a2a44; border-color: #6666aa; color: #ccccff; }

  /* A grid with fixed-width columns, so the slot, battery, marker and
     last-seen line up down the list whatever the length of each name. */
  .left-group {
    display: grid;
    grid-template-columns: 2.6rem minmax(0, 18rem) 4.4rem 1.4rem 4.5rem;
    align-items: center;
    gap: 0.35rem 0.75rem;
    flex: 1 1 12rem;
    min-width: 0;
  }

  .left-group .battery { text-align: center; }
  .marker { text-align: center; }

  .name-btn {
    display: flex;
    flex-direction: column;
    justify-content: center;
    min-width: 0;
    background: none;
    border: none;
    color: inherit;
    cursor: pointer;
    padding: 0;
    text-align: left;
    gap: 0;
  }

  .name-display {
    font-family: monospace;
    font-size: 0.9rem;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .name-btn:hover .name-display {
    text-decoration: underline;
  }

  li.offline .name-btn { color: #666; }

  .name-input {
    font-family: monospace;
    font-size: 0.9rem;
    padding: 0.3rem 0.4rem;
    border: 1px solid #4caf82;
    border-radius: 3px;
    background: #1a1a1a;
    color: inherit;
    flex: 1 1 8rem;
    min-width: 0;
  }

  .name-save-btn {
    padding: 0.2rem 0.7rem;
    font-size: 0.75rem;
    border: 1px solid #4caf82;
    border-radius: 3px;
    background: #1e2410;
    color: #4caf82;
    cursor: pointer;
    flex-shrink: 0;
  }

  .name-save-btn:hover:not(:disabled) {
    background: #2a3418;
  }

  .name-save-btn:disabled { opacity: 0.4; cursor: default; }

  .time {
    font-size: 0.8rem;
    color: #555;
    white-space: nowrap;
    flex-shrink: 0;
  }

  .battery {
    font-size: 0.75rem;
    color: #4caf82;
    white-space: nowrap;
    padding: 0.2rem 0.5rem;
    background: rgba(76, 175, 130, 0.1);
    border-radius: 3px;
    flex-shrink: 0;
  }

  .battery.charging {
    color: #e0b84a;
    background: rgba(224, 184, 74, 0.12);
  }

  .charge-icon {
    margin-right: 0.15rem;
  }

  .firmware-version {
    font-size: 0.7rem;
    color: #7c9cff;
    white-space: nowrap;
    padding: 0.2rem 0.4rem;
    background: rgba(124, 156, 255, 0.1);
    border-radius: 3px;
    flex-shrink: 0;
    display: flex;
    align-items: center;
    gap: 0.3rem;
  }

  .firmware-version.needs-update {
    color: #ffaa4a;
    background: rgba(255, 170, 74, 0.1);
  }


  .update-badge {
    font-size: 0.65rem;
  }

  /* ── sleep button ── */
  /* ── OTA button ── */
  .ota-btn {
    padding: 0.2rem 0.55rem;
    font-size: 0.75rem;
    border: 1px solid #3a3a2a;
    border-radius: 4px;
    background: #1e2410;
    color: #ccaa66;
    cursor: pointer;
    flex-shrink: 0;
  }

  .ota-btn:hover:not(:disabled) {
    background: #2a3418;
    border-color: #aa8844;
    color: #eecc88;
  }

  .ota-btn:disabled { opacity: 0.35; cursor: default; }

  /* ── sleep button ── */
  .blink-btn {
    padding: 0.2rem 0.55rem;
    font-size: 0.75rem;
    border: 1px solid #3a3a2a;
    border-radius: 4px;
    background: #1e2410;
    color: #88cc44;
    cursor: pointer;
    flex-shrink: 0;
  }

  .blink-btn:hover:not(:disabled) {
    background: #2a3418;
    border-color: #66aa44;
    color: #aaee66;
  }

  .blink-btn:disabled { opacity: 0.35; cursor: default; }

  .sleep-btn {
    padding: 0.2rem 0.55rem;
    font-size: 0.75rem;
    border: 1px solid #3a3a3a;
    border-radius: 4px;
    background: #1e1e2e;
    color: #8888cc;
    cursor: pointer;
    flex-shrink: 0;
  }

  .sleep-btn:hover:not(:disabled) {
    background: #2a2a44;
    border-color: #6666aa;
    color: #aaaaee;
  }

  .sleep-btn:disabled { opacity: 0.35; cursor: default; }

  /* ── delete button ── */
  .delete-btn {
    padding: 0.2rem 0.55rem;
    font-size: 0.75rem;
    border: 1px solid #3a2a2a;
    border-radius: 4px;
    background: #1e1010;
    color: #cc6666;
    cursor: pointer;
    flex-shrink: 0;
  }

  .delete-btn:hover:not(:disabled) {
    background: #3a1a1a;
    border-color: #aa4444;
    color: #ee8888;
  }

  .delete-btn:disabled { opacity: 0.35; cursor: default; }

  /* ── color swatch button ── */
  .swatch {
    width: 28px;
    height: 28px;
    padding: 0;
    border-radius: 5px;
    border: 2px solid #333;
    background: var(--bg, #1a1a1a);
    cursor: pointer;
    flex-shrink: 0;
    transition: border-color 0.15s, box-shadow 0.15s;
  }

  .swatch:hover {
    border-color: #666;
    background: var(--bg, #1a1a1a);
  }

  .swatch.active {
    border-color: #888;
    box-shadow: 0 0 0 2px rgba(255,255,255,0.1);
    background: var(--bg, #1a1a1a);
  }

  /* ── popover ── */
  /* ── node details dialog ── */
  .detail-backdrop {
    position: fixed;
    inset: 0;
    z-index: 300;
    background: rgba(0, 0, 0, 0.65);
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 0.5rem;
  }

  .detail {
    width: 26rem;
    max-width: 100%;
    max-height: calc(100dvh - 1rem);
    overflow: auto;
    background: #1a1a1a;
    border: 1px solid #333;
    border-radius: 10px;
    padding: 1rem;
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.6);
    display: flex;
    flex-direction: column;
    gap: 0.85rem;
  }

  .detail-head {
    display: flex;
    align-items: center;
    gap: 0.6rem;
  }

  .detail-head h4 {
    margin: 0;
    flex: 1;
    min-width: 0;
    font-size: 1rem;
    font-weight: 600;
    color: #eee;
    overflow-wrap: anywhere;
  }

  .detail-head .dot { background: #444; }
  .detail-head .dot.on { background: #4caf82; box-shadow: 0 0 6px #4caf8288; }
  .detail-head .dot.asleep { background: #6a6ad0; }

  .detail-close {
    border: 1px solid #333;
    border-radius: 4px;
    background: #222;
    color: #aaa;
    cursor: pointer;
    padding: 0.25rem 0.55rem;
    font-size: 0.85rem;
  }

  .detail-close:hover { background: #2e2e2e; color: #eee; }

  .detail-field {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
    font-size: 0.75rem;
    color: #888;
  }

  .detail-name {
    display: flex;
    gap: 0.4rem;
  }

  .detail-name .name-input {
    flex: 1;
    min-width: 0;
  }

  .detail-info {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 0.45rem 0.9rem;
    margin: 0;
    font-size: 0.82rem;
  }

  .detail-info dt { color: #777; }
  .detail-info dd { margin: 0; color: #ccc; min-width: 0; overflow-wrap: anywhere; }
  .detail-info .mono { font-family: monospace; user-select: all; }

  .detail-note {
    margin-top: 0.25rem;
    font-size: 0.75rem;
    color: #888;
  }

  .detail-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    justify-content: space-between;
    padding-top: 0.75rem;
    border-top: 1px solid #2a2a2a;
  }

  .detail-actions button {
    padding: 0.45rem 0.8rem;
    font-size: 0.8rem;
  }

  .asleep-icon { font-size: 0.8rem; flex-shrink: 0; }

  .popover {
    position: absolute;
    z-index: 200;
    background: #1a1a1a;
    border: 1px solid #333;
    border-radius: 8px;
    padding: 0.75rem;
    box-shadow: 0 8px 32px rgba(0,0,0,0.6);
  }

  .popover-loading {
    color: #555;
    font-size: 0.85rem;
    margin: 0;
    padding: 0.5rem;
    font-family: system-ui, sans-serif;
  }

  /* ── misc ── */
  .empty {
    color: #555;
    font-size: 0.875rem;
    margin: 0;
    padding: 1.5rem;
    text-align: center;
    border: 1px solid #2a2a2a;
    border-radius: 6px;
  }

  .error {
    color: #f55;
    font-size: 0.85rem;
    margin: 0;
  }

  /* Touch screens: controls big enough to hit with a finger. */
  @media (pointer: coarse) {
    button {
      min-height: 2.5rem;
      min-width: 2.5rem;
    }

    .row-actions {
      gap: 0.25rem;
      flex-wrap: wrap;
      justify-content: flex-end;
      flex-shrink: 1;
    }

    .row-actions button, .actions .sleep-btn, .sleep-quick button, .sleep-actions button {
      font-size: 0.85rem;
      padding: 0 0.45rem;
    }

    .drag-handle {
      font-size: 1.3rem;
      padding: 0;
    }

    .swatch {
      width: 2.5rem;
      height: 2.5rem;
      padding: 0;
    }

    .toggle input {
      width: 1.25rem;
      height: 1.25rem;
    }

    .sleep-field input, .sleep-field select {
      min-height: 2.5rem;
    }
  }

  /* Covers the page behind a dialog on phones, so a tap outside the dialog
     closes it and cannot land on a button underneath. */
  .backdrop {
    display: none;
  }

  /* Phones, portrait or landscape: there is no room to hang a popover off its
     button, so show it as a centred dialog over a dimmed page. */
  @media (max-width: 640px), (max-height: 500px) {
    .backdrop {
      display: block;
      position: fixed;
      inset: 0;
      z-index: 199;
      background: rgba(0, 0, 0, 0.65);
    }

    .popover {
      position: fixed;
      top: 50% !important;
      left: 50% !important;
      right: auto !important;
      transform: translate(-50%, -50%);
      max-width: calc(100vw - 1rem);
      max-height: calc(100dvh - 1rem);
      overflow: auto;
    }

    .sleep-popover {
      width: min(22rem, calc(100vw - 1rem));
    }
  }

  /* Portrait phones: the toolbar controls get a line of their own and always
     stay on it. */
  @media (max-width: 640px) {
    .actions {
      width: 100%;
      margin-left: 0;
      flex-wrap: nowrap;
      justify-content: space-between;
      gap: 0.5rem;
    }

    .actions button:not(.swatch) {
      padding-inline: 0.55rem;
      flex-shrink: 0;
    }

    .toggle {
      white-space: normal;
      line-height: 1.2;
      min-width: 0;
    }

    /* Compact rows, so a phone shows as many nodes as it can: everything
       on one line, with the name above a small line of details. */
    li {
      flex-wrap: nowrap;
      gap: 0.4rem;
      padding: 0.3rem 0.4rem;
    }

    .left-group {
      flex: 1 1 0;
      grid-template-columns: 2.1rem 3.9rem 1.2rem 1fr;
      gap: 0 0.4rem;
    }

    .name-btn {
      grid-column: 1 / -1;
      grid-row: 1;
      max-width: 100%;
      min-height: 1.5rem;
    }

    .name-display {
      font-size: 0.8rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .left-group .battery {
      padding: 0 0.3rem;
      font-size: 0.7rem;
    }

    .left-group .slot {
      font-size: 0.7rem;
    }

    /* Last seen is in the node's details; the dot already shows whether
       it is online. */
    .left-group .time {
      display: none;
    }

    .row-actions button {
      min-width: 2.25rem;
      min-height: 2.25rem;
      padding: 0;
    }

    .row-actions .swatch {
      width: 2.25rem;
      height: 2.25rem;
    }

    .row-actions {
      flex-wrap: nowrap;
      flex-shrink: 0;
      margin-left: 0;
    }

    .drag-handle {
      min-width: 1.5rem;
      min-height: 2.25rem;
    }

    .label-wide { display: none; }
    .label-narrow { display: inline; }
  }

</style>
