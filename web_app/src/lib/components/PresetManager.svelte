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

  // Rainbow cycle state
  let cycleStatus = $state({ cycling: false, current_hue: 0, step_size: 1, brightness: 255 });
  let cycleStepSize = $state(1);
  let cycleBrightness = $state(255);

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
        cycleStepSize = cycleStatus.step_size;
        cycleBrightness = cycleStatus.brightness;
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

    // Poll cycle status every 500ms when cycling
    const interval = setInterval(() => {
      if (cycleStatus.cycling) {
        fetchCycleStatus();
      }
    }, 500);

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

  <!-- Rainbow Cycle Mode -->
  <div class="rainbow-cycle">
    <div class="cycle-header">
      <span class="cycle-title">🌈 Rainbow Cycle</span>
      <button
        class="cycle-btn"
        onclick={cycleStatus.cycling ? stopCycle : startCycle}
        disabled={loading}
      >
        {cycleStatus.cycling ? 'Stop' : 'Start'}
      </button>
    </div>
    {#if cycleStatus.cycling}
      <div class="cycle-info">
        <div class="hue-display">Hue: {Math.round(cycleStatus.current_hue)}°</div>
        <div class="step-control">
          <label>Step Size (°/sec):</label>
          <input
            type="range"
            min="0.1"
            max="10"
            step="0.1"
            bind:value={cycleStepSize}
            onchange={updateStepSize}
            class="step-slider"
          />
          <span class="step-value">{cycleStepSize.toFixed(1)}</span>
        </div>
        <div class="brightness-control">
          <label>Brightness:</label>
          <input
            type="range"
            min="0"
            max="255"
            step="1"
            bind:value={cycleBrightness}
            onchange={updateBrightness}
            class="brightness-slider"
          />
          <span class="brightness-value">{Math.round(cycleBrightness)}</span>
        </div>
      </div>
    {/if}
  </div>

  {#if presets.length === 0 && !loading}
    <p class="empty">No presets saved yet</p>
  {:else if presets.length > 0}
    <ul class="preset-list">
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
  {/if}

  {#if editingId !== null}
    {@const id = editingId}
    <div class="backdrop" aria-hidden="true"></div>
    <div
      class="popover"
      style={editStyle}
      onclick={(e) => e.stopPropagation()}
      role="dialog"
      tabindex="-1"
      aria-label="Edit preset color"
    >
      <ColorPicker bind:value={editColor} onchange={(c) => saveEdit(id, c)} />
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
    padding: 0.5rem;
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

  .tile-name {
    font-size: 0.7rem;
    color: #ccc;
    text-align: center;
    word-break: break-word;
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

  .empty {
    font-size: 0.8rem;
    color: #555;
    margin: 0;
    padding: 0.5rem;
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

  .rainbow-cycle {
    background: linear-gradient(135deg, #1a2a1a 0%, #1a1a2a 100%);
    border: 1px solid #2a5a3a;
    border-radius: 6px;
    padding: 0.75rem;
    margin-bottom: 1rem;
  }

  .cycle-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }

  .cycle-title {
    font-size: 0.9rem;
    font-weight: 600;
    color: #7cff7c;
  }

  .cycle-btn {
    padding: 0.3rem 0.7rem;
    border: 1px solid #2a8a4a;
    border-radius: 4px;
    background: #1a3a2a;
    color: #6cff6c;
    cursor: pointer;
    font-size: 0.8rem;
    flex-shrink: 0;
  }

  .cycle-btn:hover:not(:disabled) {
    background: #2a4a3a;
    border-color: #4aaa6a;
    color: #9cffaa;
  }

  .cycle-btn:disabled {
    opacity: 0.5;
    cursor: default;
  }

  .cycle-info {
    margin-top: 0.5rem;
    padding-top: 0.5rem;
    border-top: 1px solid #2a5a3a;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .hue-display {
    font-size: 0.85rem;
    color: #9cff9c;
    text-align: center;
  }

  .step-control {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 0.8rem;
    color: #7cff7c;
  }

  .step-slider {
    flex: 1;
    height: 4px;
    cursor: pointer;
  }

  .step-value {
    font-family: monospace;
    min-width: 2.5rem;
    text-align: right;
  }

  .brightness-control {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 0.8rem;
    color: #ffcc7c;
  }

  .brightness-slider {
    flex: 1;
    height: 4px;
    cursor: pointer;
  }

  .brightness-value {
    font-family: monospace;
    min-width: 2.5rem;
    text-align: right;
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

    .cycle-btn, .save-btn, .form input {
      min-height: 2.5rem;
    }

    .cycle-btn {
      padding: 0 1rem;
      font-size: 0.85rem;
    }

    .step-slider, .brightness-slider {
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
