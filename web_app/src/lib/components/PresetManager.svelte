<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import type { Snippet } from 'svelte';
  import ColorPicker from './ColorPicker.svelte';
  import type { RGBWColor } from './ColorPicker.svelte';

  interface Preset {
    id: number;
    name: string;
    r: number;
    g: number;
    b: number;
    w: number;
    flicker?: boolean;
  }

  interface Props {
    presets?: Preset[];
    currentColor?: RGBWColor;
    onPresetSelected?: (preset: Preset) => void;
    onPresetsChanged?: () => void;
    children?: Snippet;
  }

  let { presets = $bindable([]), currentColor, onPresetSelected, onPresetsChanged, children }: Props = $props();

  let loading = $state(false);
  let error = $state<string | null>(null);
  let showForm = $state(false);
  let presetName = $state('');
  let deleteConfirm = $state<number | null>(null);

  // Preset color editing
  let editingId = $state<number | null>(null);
  let editColor = $state<RGBWColor>({ r: 0, g: 0, b: 0, w: 0, flicker: false });
  let editStyle = $state('');
  let editTimer: ReturnType<typeof setTimeout> | undefined;

  function openEditor(preset: Preset, e: MouseEvent) {
    e.stopPropagation();
    if (editingId === preset.id) {
      editingId = null;
      return;
    }
    const rect = (e.currentTarget as HTMLElement).closest('.preset-tile')!.getBoundingClientRect();
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - 320));
    editStyle = `top:${rect.bottom + 8}px;left:${left}px`;
    editColor = { r: preset.r, g: preset.g, b: preset.b, w: preset.w, flicker: preset.flicker ?? false };
    editingId = preset.id;
  }

  function saveEdit(id: number, color: RGBWColor) {
    // Called from ColorPicker's effect: untrack so we don't subscribe to (and
    // then rewrite) `presets` inside that effect, which loops forever.
    untrack(() => applyEdit(id, color));
  }

  function applyEdit(id: number, color: RGBWColor) {
    const cur = presets.find((p) => p.id === id);
    const flicker = color.flicker ?? false;
    if (
      !cur ||
      (cur.r === color.r && cur.g === color.g && cur.b === color.b && cur.w === color.w && (cur.flicker ?? false) === flicker)
    ) {
      return;
    }
    // Reflect immediately in the tile, persist after a short debounce.
    presets = presets.map((p) =>
      p.id === id ? { ...p, r: color.r, g: color.g, b: color.b, w: color.w, flicker: color.flicker ?? false } : p
    );
    clearTimeout(editTimer);
    editTimer = setTimeout(async () => {
      try {
        const res = await fetch(`/presets/${id}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ r: color.r, g: color.g, b: color.b, w: color.w, flicker: color.flicker ?? false }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        onPresetsChanged?.();
      } catch (e) {
        error = e instanceof Error ? e.message : 'Failed to update preset';
      }
    }, 150);
  }

  // Rainbow cycle: shown as the first tile. Its settings open in the same
  // popover as a preset's colour editor, under this stand-in id.
  const CYCLE_ID = -1;
  let cycleStatus = $state({ cycling: false, current_hue: 0, step_size: 1, brightness: 255 });
  let cycleStepSize = $state(1);
  let cycleBrightness = $state(255);

  function openCycleSettings(e: MouseEvent) {
    e.stopPropagation();
    if (editingId === CYCLE_ID) {
      editingId = null;
      return;
    }
    const rect = (e.currentTarget as HTMLElement).closest('.preset-tile')!.getBoundingClientRect();
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - 320));
    editStyle = `top:${rect.bottom + 8}px;left:${left}px`;
    editingId = CYCLE_ID;
  }

  async function fetchPresets() {
    loading = true;
    error = null;
    try {
      const res = await fetch('/presets');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      presets = await res.json();
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to fetch presets';
    } finally {
      loading = false;
    }
  }

  async function fetchCycleStatus() {
    try {
      const res = await fetch('/cycle/status');
      if (res.ok) {
        cycleStatus = await res.json();
        // Leave the sliders alone while their popover is open.
        if (editingId !== CYCLE_ID) {
          cycleStepSize = cycleStatus.step_size;
          cycleBrightness = cycleStatus.brightness;
        }
      }
    } catch {}
  }

  async function startCycle() {
    try {
      const res = await fetch('/cycle/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ step_size: cycleStepSize }),
      });
      if (res.ok) {
        cycleStatus = await res.json();
      }
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to start cycle';
    }
  }

  function toggleCycle() {
    return cycleStatus.cycling ? stopCycle() : startCycle();
  }

  // Stopping from the tile puts every device back on its stored colour.
  async function stopCycle() {
    try {
      const res = await fetch('/cycle/stop', { method: 'POST' });
      if (res.ok) {
        await fetchCycleStatus();
      }
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to stop cycle';
    }
  }

  async function updateStepSize() {
    try {
      const res = await fetch('/cycle/step-size', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ step_size: cycleStepSize }),
      });
      if (res.ok) {
        cycleStatus.step_size = cycleStepSize;
      }
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to update step size';
    }
  }

  async function updateBrightness() {
    try {
      const res = await fetch('/cycle/brightness', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ brightness: Math.round(cycleBrightness) }),
      });
      if (res.ok) {
        cycleStatus.brightness = Math.round(cycleBrightness);
      }
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to update brightness';
    }
  }

  export async function saveCurrentPreset(color: RGBWColor) {
    const name = presetName.trim();
    if (!name) {
      error = 'Preset name cannot be empty';
      return false;
    }
    loading = true;
    error = null;
    try {
      const res = await fetch('/presets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, r: color.r, g: color.g, b: color.b, w: color.w, flicker: color.flicker ?? false }),
      });
      if (!res.ok) {
        const data = await res.json();
        throw new Error(data.detail || `HTTP ${res.status}`);
      }
      presetName = '';
      showForm = false;
      await fetchPresets();
      onPresetsChanged?.();
      return true;
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to save preset';
      return false;
    } finally {
      loading = false;
    }
  }

  async function deletePreset(id: number) {
    if (deleteConfirm !== id) {
      deleteConfirm = id;
      return;
    }
    loading = true;
    error = null;
    try {
      const res = await fetch(`/presets/${id}`, { method: 'DELETE' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      await fetchPresets();
      deleteConfirm = null;
      onPresetsChanged?.();
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to delete preset';
    } finally {
      loading = false;
    }
  }

  function colorBg(p: Preset): string {
    const a = p.w / 255;
    const blend = (ch: number) => Math.round(ch + (255 - ch) * a);
    return `rgb(${blend(p.r)}, ${blend(p.g)}, ${blend(p.b)})`;
  }

  onMount(() => {
    fetchPresets();
    fetchCycleStatus();

    // Keep the tile in step with the backend: a colour preset, or another
    // phone, can start or stop the cycle.
    const interval = setInterval(fetchCycleStatus, 2000);

    return () => clearInterval(interval);
  });
</script>

<svelte:window
  onclick={() => (editingId = null)}
  onkeydown={(e) => e.key === 'Escape' && (editingId = null)}
/>

<div class="preset-manager">
  <div class="header">
    <h3>Color Presets</h3>
    <button
      class="add-btn"
      onclick={() => (showForm = !showForm)}
      disabled={loading}
      aria-label="Toggle preset form"
    >
      {showForm ? '−' : '+'}
    </button>
  </div>

  {#if error}
    <p class="error">{error}</p>
  {/if}

  {#if showForm && currentColor}
    <div class="form">
      <input
        type="text"
        placeholder="Preset name"
        bind:value={presetName}
        maxlength="50"
        disabled={loading}
        aria-label="Preset name"
      />
      <button
        class="save-btn"
        onclick={async () => {
          await saveCurrentPreset(currentColor);
        }}
        disabled={loading}
      >
        Save Color
      </button>
    </div>
  {/if}

  <ul class="preset-list">
    <li class="preset-item">
      <div
        class="preset-tile cycle-tile"
        class:active={cycleStatus.cycling}
        role="button"
        aria-pressed={cycleStatus.cycling}
        onclick={toggleCycle}
        aria-label="Rainbow cycle"
        title={cycleStatus.cycling ? 'Stop rainbow cycle' : 'Start rainbow cycle'}
        tabindex="0"
        onkeydown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            toggleCycle();
          }
        }}
      >
        <div class="tile-content">
          <div class="tile-name-wrapper">
            <div class="tile-name">Rainbow cycle</div>
            {#if cycleStatus.cycling}
              <span class="cycle-state">Running</span>
            {/if}
          </div>
          <button
            class="tile-edit"
            onclick={openCycleSettings}
            aria-label="Rainbow cycle settings"
            title="Speed and brightness"
          >
            ✎
          </button>
        </div>
      </div>
    </li>
      {#each presets as preset}
        <li class="preset-item">
          <div
            class="preset-tile"
            style={`--bg: ${colorBg(preset)}`}
            role="button"
            onclick={() => onPresetSelected?.(preset)}
            aria-label={preset.name}
            title="Apply {preset.name}"
            tabindex="0"
            onkeydown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onPresetSelected?.(preset);
              }
            }}
          >
            <div class="tile-content">
              <div class="tile-name-wrapper">
                <div class="tile-name">{preset.name}</div>
                {#if preset.flicker}
                  <span class="flicker-badge" title="Candlelight flicker enabled">🕯️</span>
                {/if}
              </div>
              <button
                class="tile-edit"
                onclick={(e) => openEditor(preset, e)}
                disabled={loading}
                aria-label="Edit color of {preset.name}"
                title="Edit color"
              >
                ✎
              </button>
              <button
                class="tile-delete"
                onclick={(e) => {
                  e.stopPropagation();
                  deletePreset(preset.id);
                }}
                disabled={loading}
                aria-label="Delete {preset.name}"
              >
                ✕
              </button>
            </div>
          </div>
        </li>
      {/each}
  </ul>

  {#if editingId !== null}
    {@const id = editingId}
    <div class="backdrop" aria-hidden="true"></div>
    <div
      class="popover"
      style={editStyle}
      onclick={(e) => e.stopPropagation()}
      role="dialog"
      tabindex="-1"
      aria-label={id === CYCLE_ID ? 'Rainbow cycle settings' : 'Edit preset color'}
    >
      {#if id === CYCLE_ID}
        <div class="cycle-settings">
          <label>
            <span>Speed</span>
            <input
              type="range"
              min="0.1"
              max="36"
              step="0.1"
              bind:value={cycleStepSize}
              onchange={updateStepSize}
            />
            <span class="slider-value">{cycleStepSize.toFixed(1)}°/s</span>
          </label>
          <p class="cycle-hint">One full turn of the wheel every {Math.round(360 / cycleStepSize)} s</p>
          <label>
            <span>Brightness</span>
            <input
              type="range"
              min="0"
              max="255"
              step="1"
              bind:value={cycleBrightness}
              onchange={updateBrightness}
            />
            <span class="slider-value">{Math.round(cycleBrightness)}</span>
          </label>
        </div>
      {:else}
        <ColorPicker bind:value={editColor} onchange={(c) => saveEdit(id, c)} />
      {/if}
    </div>
  {/if}
</div>

<style>
  .preset-manager {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }

  .header h3 {
    margin: 0;
    font-size: 0.95rem;
    font-weight: 600;
  }

  .add-btn {
    width: 24px;
    height: 24px;
    padding: 0;
    border: 1px solid #444;
    border-radius: 4px;
    background: #2a2a2a;
    color: #aaa;
    cursor: pointer;
    font-size: 0.9rem;
    flex-shrink: 0;
  }

  .add-btn:hover:not(:disabled) {
    background: #3a3a3a;
    color: #ccc;
  }

  .add-btn:disabled {
    opacity: 0.5;
    cursor: default;
  }

  .form {
    display: flex;
    gap: 0.5rem;
  }

  .form input {
    flex: 1;
    padding: 0.35rem 0.5rem;
    border: 1px solid #2a2a2a;
    border-radius: 4px;
    background: #111;
    color: #fff;
    font-size: 0.85rem;
  }

  .form input:focus {
    outline: none;
    border-color: #444;
  }

  .form input:disabled {
    opacity: 0.5;
  }

  .save-btn {
    padding: 0.35rem 0.8rem;
    border: 1px solid #2a5a3a;
    border-radius: 4px;
    background: #0d2d1a;
    color: #4caf82;
    cursor: pointer;
    font-size: 0.85rem;
    white-space: nowrap;
  }

  .save-btn:hover:not(:disabled) {
    background: #1a3a28;
    border-color: #4caf82;
  }

  .save-btn:disabled {
    opacity: 0.5;
    cursor: default;
  }

  .preset-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(80px, 1fr));
    gap: 0.75rem;
  }

  .preset-item {
    display: contents;
  }

  .preset-tile {
    aspect-ratio: 1;
    border-radius: 6px;
    border: 2px solid #2a2a2a;
    background: var(--bg, #1a1a1a);
    cursor: pointer;
    padding: 0.25rem;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    position: relative;
    transition: border-color 0.2s, box-shadow 0.2s;
  }

  .preset-tile:hover {
    border-color: #4a4a4a;
    box-shadow: 0 0 8px rgba(0, 0, 0, 0.5);
  }

  .preset-tile:active {
    border-color: #666;
  }

  .tile-content {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 0.5rem;
    width: 100%;
    height: 100%;
  }

  .tile-name-wrapper {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 0.3rem;
    flex: 1;
  }

  /* Tiles are any colour from black to white, so the name sits on its own
     dark plate rather than relying on contrast with the tile. */
  .tile-name {
    font-size: 0.75rem;
    font-weight: 600;
    color: #fff;
    background: rgba(0, 0, 0, 0.62);
    padding: 0.15rem 0.3rem;
    border-radius: 4px;
    text-align: center;
    overflow-wrap: anywhere;
    hyphens: auto;
    line-height: 1.2;
    max-width: 100%;
  }

  .tile-delete {
    position: absolute;
    top: 2px;
    right: 2px;
    width: 18px;
    height: 18px;
    padding: 0;
    border: none;
    border-radius: 3px;
    background: rgba(0, 0, 0, 0.6);
    color: #ff6666;
    cursor: pointer;
    font-size: 0.75rem;
    display: none;
    align-items: center;
    justify-content: center;
    transition: background 0.2s;
  }

  .tile-edit {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 18px;
    height: 18px;
    padding: 0;
    border: none;
    border-radius: 3px;
    background: rgba(0, 0, 0, 0.6);
    color: #ccc;
    cursor: pointer;
    font-size: 0.75rem;
    display: none;
    align-items: center;
    justify-content: center;
    transition: background 0.2s;
  }

  .tile-edit:hover:not(:disabled) {
    background: rgba(60, 60, 60, 0.9);
  }

  .preset-tile:hover .tile-delete,
  .preset-tile:hover .tile-edit {
    display: flex;
  }

  .popover {
    position: fixed;
    z-index: 200;
    background: #1a1a1a;
    border: 1px solid #333;
    border-radius: 8px;
    padding: 0.75rem;
    box-shadow: 0 8px 32px rgba(0, 0, 0, 0.6);
  }

  .tile-delete:hover:not(:disabled) {
    background: rgba(128, 20, 20, 0.8);
  }

  .tile-delete:disabled {
    opacity: 0.5;
  }

  .error {
    font-size: 0.8rem;
    color: #f55;
    margin: 0;
    padding: 0.5rem;
  }

  .flicker-badge {
    font-size: 0.8rem;
    display: inline-block;
  }

  .cycle-tile {
    background: conic-gradient(from 0deg, #f33, #fa0, #ee3, #3c3, #3cc, #36f, #a3f, #f3a, #f33);
  }

  .cycle-state {
    color: #fff;
    background: rgba(0, 0, 0, 0.62);
    padding: 0.1rem 0.35rem;
    border-radius: 4px;
    font-weight: 600;
    font-size: 0.6rem;
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }

  .cycle-tile.active {
    border-color: #fff;
    box-shadow: 0 0 10px rgba(255, 255, 255, 0.5);
  }

  .cycle-settings {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    width: 260px;
    max-width: 100%;
    font-size: 0.8rem;
    color: #ccc;
  }

  .cycle-settings label {
    display: grid;
    grid-template-columns: 4.5rem 1fr 3.5rem;
    align-items: center;
    gap: 0.5rem;
  }

  .cycle-settings input[type='range'] {
    width: 100%;
    min-width: 0;
    cursor: pointer;
  }

  .slider-value {
    font-family: monospace;
    text-align: right;
  }

  .cycle-hint {
    margin: -0.3rem 0 0;
    font-size: 0.7rem;
    color: #777;
  }

  /* Touch screens have no hover, so a tile's edit and delete buttons are
     always shown, and controls are big enough to hit with a finger. */
  @media (hover: none) {
    .tile-edit, .tile-delete {
      display: flex;
      width: 1.75rem;
      height: 1.75rem;
      font-size: 0.9rem;
    }

    .tile-name-wrapper {
      padding-top: 1.25rem;
    }
  }

  @media (pointer: coarse) {
    .add-btn {
      width: 2.5rem;
      height: 2.5rem;
      font-size: 1.1rem;
    }

    .save-btn, .form input {
      min-height: 2.5rem;
    }

    .cycle-settings input[type='range'] {
      height: 1.75rem;
    }

    .preset-list {
      grid-template-columns: repeat(auto-fill, minmax(92px, 1fr));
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
  }
</style>
