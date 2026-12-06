#!/usr/bin/env python3
"""Minimal, dependency-free web control page for the X Air recorder.

Serves a one-page UI with Start/Stop buttons plus a JSON /status endpoint,
so recording can be controlled from a phone or laptop joined to the
device's own WiFi access point.
"""
import json
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import recorder

HOST = "0.0.0.0"
PORT = 8080

LOGO_PATH = Path(__file__).resolve().parent / "assets" / "logo.svg"

PAGE = """<!doctype html>
<title>X Air Recorder</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font-family: sans-serif; max-width: 420px; margin: 2rem auto; text-align: center; }
  #logo { max-width: 220px; max-height: 140px; margin-bottom: 0.5rem; }
  button { font-size: 1.5rem; padding: 1rem 2rem; margin: 1rem; border-radius: 0.5rem; border: none; color: white; }
  button:disabled { background: #9e9e9e; opacity: 0.6; }
  #start:not(:disabled) { background: #2e7d32; }
  #stop:not(:disabled) { background: #c62828; }
  .net { background: #455a64; font-size: 1rem; padding: 0.6rem 1.2rem; }
  #status { font-size: 1rem; text-align: left; margin-top: 1rem; }
  .row { display: flex; justify-content: space-between; gap: 1rem; padding: 0.35rem 0; border-bottom: 1px solid #ddd; }
  .row span:first-child { color: #666; }
  .row span:last-child { font-weight: 600; word-break: break-all; text-align: right; }
  h2 { margin-top: 1.5rem; font-size: 1.1rem; text-align: left; }
  #recordings { text-align: left; }
  .rec-group { border: 1px solid #ccc; border-radius: 0.5rem; padding: 0 0.6rem; margin-bottom: 0.6rem; }
  .rec-group .rec-row:last-child { border-bottom: none; }
  .rec-group.collapsed .rec-row { display: none; }
  .rec-group.collapsed .rec-group-header { border-bottom: none; }
  .rec-group-header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 0.5rem; padding: 0.5rem 0; font-size: 0.85rem; color: #666; border-bottom: 1px dashed #ccc; }
  .rec-group-header .group-summary { display: flex; align-items: center; gap: 0.4rem; cursor: pointer; }
  .rec-group-header button.toggle-group-btn { font-size: 0.9rem; padding: 0.1rem 0.4rem; margin: 0; border-radius: 0.3rem; border: 1px solid #bbb; background: #fff; color: #666 !important; cursor: pointer; line-height: 1.3; }
  .rec-group-header .group-actions { display: flex; flex-wrap: wrap; gap: 0.4rem; }
  .rec-group-header button.dl-all-btn,
  .rec-group-header button.rename-group-btn,
  .rec-group-header button.del-all-btn { font-size: 0.85rem; padding: 0.3rem 0.6rem; margin: 0; border-radius: 0.4rem; border: none; color: white !important; cursor: pointer; }
  .rec-group-header button.dl-all-btn { background: #1565c0; }
  .rec-group-header button.rename-group-btn { background: #ef6c00; }
  .rec-group-header button.del-all-btn { background: #c62828; }
  .rec-row { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 0.5rem; padding: 0.5rem 0; border-bottom: 1px solid #ddd; }
  .rec-row .meta { font-size: 0.85rem; color: #666; }
  .rec-row .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem; flex-shrink: 0; }
  .rec-row .actions a.dl-btn,
  .rec-row .actions button.del,
  .rec-row .actions button.zip-btn,
  .rec-row .actions button.rename-btn,
  .rec-row .actions button.mixdown-btn {
    display: inline-block;
    box-sizing: border-box;
    text-decoration: none;
    border: none;
    color: white !important;
    padding: 0.4rem 0.8rem !important;
    border-radius: 0.4rem;
    font-size: 0.9rem !important;
    line-height: 1.2;
    font-family: inherit;
    margin: 0;
    cursor: pointer;
  }
  .rec-row .actions a.dl-btn { background: #1565c0 !important; }
  .rec-row .actions button.zip-btn { background: #00695c !important; }
  .rec-row .actions button.zip-btn:disabled { background: #80cbc4 !important; cursor: default; }
  .rec-row .actions button.rename-btn { background: #ef6c00 !important; }
  .rec-row .actions button.mixdown-btn { background: #ad1457 !important; }
  .rec-row .actions button.mixdown-btn:disabled { background: #e1bee7 !important; cursor: default; }
  .rec-row .actions button.del { background: #c62828 !important; }
  #channel-map { text-align: left; }
  .ch-map-row { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; padding: 0.5rem 0; border-bottom: 1px solid #ddd; font-size: 0.85rem; }
  .ch-map-row .ch-num { font-weight: 600; width: 2.2rem; flex-shrink: 0; }
  .ch-map-row .ch-label { flex: 1 1 8rem; min-width: 6rem; padding: 0.3rem; box-sizing: border-box; }
  .ch-map-row label { display: flex; align-items: center; gap: 0.25rem; white-space: nowrap; }
  .ch-map-row input[type="number"] { width: 4rem; box-sizing: border-box; padding: 0.2rem; }
  .ch-map-row input[type="range"] { width: 5rem; }
  #save-map-btn { font-size: 0.9rem; padding: 0.4rem 0.8rem; margin-left: 0.5rem; border-radius: 0.4rem; border: none; color: white; background: #2e7d32; cursor: pointer; }
  #save-map-btn:disabled { background: #9e9e9e; opacity: 0.6; cursor: default; }
  .toggle-section-btn { font-size: 0.9rem; padding: 0.1rem 0.5rem; margin-right: 0.3rem; border-radius: 0.3rem; border: 1px solid #bbb; background: #fff; color: #666; cursor: pointer; }
  #channel-map-body.collapsed { display: none; }
  .map-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem; margin-bottom: 0.5rem; }
  .map-controls select { padding: 0.3rem; flex: 1 1 8rem; min-width: 6rem; }
  .map-controls button { font-size: 0.85rem; padding: 0.3rem 0.6rem; margin: 0; border-radius: 0.4rem; border: none; color: white; cursor: pointer; }
  #preset-load-btn { background: #1565c0; }
  #preset-delete-btn { background: #c62828; }
  #preset-save-btn { background: #6a1b9a; }
</style>
<img id="logo" src="/logo.svg" alt="X Air Recorder" onerror="this.style.display='none'">
<h1>X Air Recorder</h1>
<button id="start" onclick="post('/start')" disabled>Start</button>
<button id="stop" onclick="post('/stop')" disabled>Stop</button>
<hr>
<button class="net" onclick="switchNetwork('venue')">Switch to Venue AP</button>
<button class="net" onclick="switchNetwork('home')">Switch to Home WiFi</button>
<div id="status">loading...</div>
<h2>
  <button class="toggle-section-btn" id="channel-map-toggle" onclick="toggleChannelMapSection()">&#9656;</button>
  Channel Map <button id="save-map-btn" onclick="saveChannelMap()">Save</button>
</h2>
<div id="channel-map-body" class="collapsed">
  <div class="map-controls">
    <select id="preset-select"><option value="">Presets...</option></select>
    <button id="preset-load-btn" onclick="loadPresetIntoMap()">Load</button>
    <button id="preset-save-btn" onclick="savePresetFromEditor()">Save as...</button>
    <button id="preset-delete-btn" onclick="deleteSelectedPreset()">Delete</button>
  </div>
  <div id="channel-map">loading...</div>
</div>
<h2>Recordings</h2>
<div id="recordings">loading...</div>
<script>
function toggleChannelMapSection() {
  const body = document.getElementById('channel-map-body');
  const btn = document.getElementById('channel-map-toggle');
  const collapsed = body.classList.toggle('collapsed');
  btn.textContent = collapsed ? '▸' : '▾';
}
async function post(path, body) {
  const opts = { method: 'POST' };
  if (body !== undefined) {
    opts.headers = { 'Content-Type': 'application/json' };
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok) alert(data.error || 'request failed');
  refresh();
}
function switchNetwork(mode) {
  const label = mode === 'venue' ? 'Venue AP' : 'Home WiFi';
  if (!confirm(`Switch wlan0 to ${label}? This page will disconnect if you are` +
               ` connected over the network being switched away from.`)) return;
  fetch(`/${mode}-mode`, { method: 'POST' })
    .then(r => r.json())
    .then(d => alert(d.message || d.error || 'switching...'))
    .catch(() => alert('Request sent, but connection dropped as expected. Reconnect to the new network.'));
}
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}
function renderStatus(data) {
  const rows = [];
  rows.push(['Recording', data.recording ? '🔴 Recording' : '⚪ Idle']);
  if (data.recording) {
    rows.push(['File', data.file.split('/').pop()]);
    rows.push(['Elapsed', data.elapsed_seconds.toFixed(1) + ' s']);
  }
  rows.push(['Free space', data.free_minutes.toFixed(1) + ' min']);
  rows.push(['Network', data.network_mode]);
  document.getElementById('status').innerHTML =
    rows.map(([k, v]) => `<div class="row"><span>${escapeHtml(k)}</span><span>${escapeHtml(v)}</span></div>`).join('');
}
async function refresh() {
  const res = await fetch('/status');
  const data = await res.json();
  renderStatus(data);
  document.getElementById('start').disabled = data.recording;
  document.getElementById('stop').disabled = !data.recording;
}
function renderChannelMap(entries) {
  const el = document.getElementById('channel-map');
  el.innerHTML = entries.map((ch, i) => `
    <div class="ch-map-row" data-ch="${i}">
      <span class="ch-num">Ch ${i + 1}</span>
      <input class="ch-label" placeholder="Label" value="${escapeHtml(ch.label)}">
      <label><input type="checkbox" class="ch-include" ${ch.include ? 'checked' : ''}> On</label>
      <label>Gain <input type="number" class="ch-gain" value="${ch.gain_db}" step="0.5"> dB</label>
      <label>Pan <input type="range" class="ch-pan" min="-1" max="1" step="0.1" value="${ch.pan}"></label>
      <label>HP <input type="number" class="ch-hp" value="${ch.high_pass_hz}"> Hz</label>
      <label>LP <input type="number" class="ch-lp" value="${ch.low_pass_hz}"> Hz</label>
    </div>
  `).join('');
}
async function loadChannelMap() {
  const res = await fetch('/channel-map');
  renderChannelMap(await res.json());
}
function collectChannelMapEntries() {
  const rows = document.querySelectorAll('#channel-map .ch-map-row');
  return Array.from(rows).map(row => ({
    label: row.querySelector('.ch-label').value,
    include: row.querySelector('.ch-include').checked,
    gain_db: parseFloat(row.querySelector('.ch-gain').value) || 0,
    pan: parseFloat(row.querySelector('.ch-pan').value) || 0,
    high_pass_hz: parseInt(row.querySelector('.ch-hp').value, 10) || 0,
    low_pass_hz: parseInt(row.querySelector('.ch-lp').value, 10) || 0,
  }));
}
async function saveChannelMap() {
  const entries = collectChannelMapEntries();
  const btn = document.getElementById('save-map-btn');
  btn.disabled = true;
  btn.textContent = 'Saving...';
  try {
    const res = await fetch('/channel-map', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(entries),
    });
    const data = await res.json();
    if (!res.ok) { alert(data.error || 'save failed'); return; }
    renderChannelMap(data);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Save';
  }
}
async function loadPresets() {
  const res = await fetch('/channel-map/presets');
  const data = await res.json();
  const sel = document.getElementById('preset-select');
  const current = sel.value;
  sel.innerHTML = '<option value="">Presets...</option>' +
    data.names.map(n => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('');
  if (data.names.includes(current)) sel.value = current;
}
async function loadPresetIntoMap() {
  const name = document.getElementById('preset-select').value;
  if (!name) { alert('pick a preset first'); return; }
  const res = await fetch(`/channel-map/presets/${encodeURIComponent(name)}/apply`, { method: 'POST' });
  const data = await res.json();
  if (!res.ok) { alert(data.error || 'load failed'); return; }
  renderChannelMap(data);
}
async function savePresetFromEditor() {
  const name = prompt('Save current channel map as preset named:', document.getElementById('preset-select').value || '');
  if (!name) return;
  const entries = collectChannelMapEntries();
  const res = await fetch('/channel-map/presets', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, entries }),
  });
  const data = await res.json();
  if (!res.ok) { alert(data.error || 'save failed'); return; }
  await loadPresets();
  document.getElementById('preset-select').value = data.name;
}
async function deleteSelectedPreset() {
  const name = document.getElementById('preset-select').value;
  if (!name) { alert('pick a preset first'); return; }
  if (!confirm(`Delete preset "${name}"?`)) return;
  const res = await fetch(`/channel-map/presets/${encodeURIComponent(name)}`, { method: 'DELETE' });
  const data = await res.json();
  if (!res.ok) { alert(data.error || 'delete failed'); return; }
  loadPresets();
}
function formatBytes(n) {
  return (n / (1024 * 1024)).toFixed(1) + ' MB';
}
function formatDate(ts) {
  return new Date(ts * 1000).toLocaleString();
}
// arecord splits any WAV recording that crosses 2GiB into further "-01",
// "-02", ... files sharing the original start timestamp - this recovers
// that shared timestamp so parts of one recording can be grouped in the UI
// even after one of them has been renamed (which drops its "-NN" suffix).
function recordingGroupKey(name) {
  const m = name.match(/^xair-(\\d{8}-\\d{6})(?:-.*)?\\.wav$/);
  return m ? m[1] : name;
}
function renderRecordingRow(f, isGrouped) {
  const renameDelete = isGrouped ? '' : `
        <button class="rename-btn" data-name="${escapeHtml(f.name)}">Rename</button>
        <button class="del" data-name="${escapeHtml(f.name)}">Delete</button>`;
  return `
    <div class="rec-row">
      <span>${escapeHtml(f.name)}<br><span class="meta">${formatBytes(f.size_bytes)} &middot; ${formatDate(f.modified)}</span></span>
      <span class="actions">
        <a class="dl-btn" href="/recordings/${encodeURIComponent(f.name)}" download>Download</a>
        <button class="zip-btn" data-name="${escapeHtml(f.name)}">Zip channels</button>
        <button class="mixdown-btn" data-name="${escapeHtml(f.name)}">Mixdown</button>${renameDelete}
      </span>
    </div>
  `;
}
let expandedGroups = new Set();  // group keys the user has expanded - collapsed by default
async function refreshRecordings() {
  const res = await fetch('/recordings');
  const files = await res.json();
  const el = document.getElementById('recordings');
  if (!files.length) {
    el.innerHTML = '<div class="meta">No recordings yet.</div>';
    return;
  }
  // Group parts of the same recording together (server list is newest-first;
  // preserve that order across groups, and order parts within a group by name
  // so e.g. -01 appears above -02).
  const groups = [];
  const byKey = new Map();
  files.forEach(f => {
    const key = recordingGroupKey(f.name);
    if (!byKey.has(key)) {
      const group = { key, files: [] };
      byKey.set(key, group);
      groups.push(group);
    }
    byKey.get(key).files.push(f);
  });
  groups.forEach(g => g.files.sort((a, b) => a.name.localeCompare(b.name)));

  el.innerHTML = groups.map(g => {
    if (g.files.length === 1) return renderRecordingRow(g.files[0], false);
    const rows = g.files.map(f => renderRecordingRow(f, true)).join('');
    const totalBytes = g.files.reduce((sum, f) => sum + f.size_bytes, 0);
    const names = g.files.map(f => f.name).join('|');
    const expanded = expandedGroups.has(g.key);
    return `
      <div class="rec-group${expanded ? '' : ' collapsed'}" data-key="${escapeHtml(g.key)}">
        <div class="rec-group-header">
          <span class="group-summary toggle-group-btn" data-key="${escapeHtml(g.key)}">
            <button class="toggle-group-btn" data-key="${escapeHtml(g.key)}">${expanded ? '▾' : '▸'}</button>
            <span>xair-${escapeHtml(g.key)}<br>${g.files.length} parts &middot; ${formatBytes(totalBytes)} total</span>
          </span>
          <span class="group-actions">
            <button class="dl-all-btn" data-names="${escapeHtml(names)}">Download all parts</button>
            <button class="rename-group-btn" data-timestamp="${escapeHtml(g.key)}">Rename</button>
            <button class="del-all-btn" data-names="${escapeHtml(names)}">Delete all parts</button>
          </span>
        </div>
        ${rows}
      </div>
    `;
  }).join('');
}
document.getElementById('recordings').addEventListener('click', async (e) => {
  if (e.target.matches('.toggle-group-btn')) {
    const key = e.target.dataset.key;
    const group = document.querySelector(`.rec-group[data-key="${CSS.escape(key)}"]`);
    if (!group) return;
    const collapsed = group.classList.toggle('collapsed');
    if (collapsed) expandedGroups.delete(key); else expandedGroups.add(key);
    group.querySelector('button.toggle-group-btn').textContent = collapsed ? '▸' : '▾';
    return;
  }
  if (e.target.matches('.dl-all-btn')) {
    // Trigger each part's download in turn via a synthetic <a download>
    // click (not window.open), so popup blockers don't interfere.
    const names = e.target.dataset.names.split('|');
    names.forEach((name, i) => {
      setTimeout(() => {
        const a = document.createElement('a');
        a.href = `/recordings/${encodeURIComponent(name)}`;
        a.download = name;
        document.body.appendChild(a);
        a.click();
        a.remove();
      }, i * 400);
    });
    return;
  }
  if (e.target.matches('.del-all-btn')) {
    const names = e.target.dataset.names.split('|');
    if (!confirm(`Delete all ${names.length} parts? This cannot be undone.`)) return;
    const errors = [];
    for (const name of names) {
      const res = await fetch(`/recordings/${encodeURIComponent(name)}`, { method: 'DELETE' });
      if (!res.ok) {
        const data = await res.json();
        errors.push(`${name}: ${data.error || 'delete failed'}`);
      }
    }
    if (errors.length) alert(errors.join('\\n'));
    refreshRecordings();
    return;
  }
  if (e.target.matches('.rename-group-btn')) {
    const timestamp = e.target.dataset.timestamp;
    const newLabel = prompt('New name for all parts (letters/digits/-/_ only; blank clears it):', '');
    if (newLabel === null) return;  // cancelled
    const res = await fetch(`/recording-groups/${encodeURIComponent(timestamp)}/rename`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: newLabel.trim() }),
    });
    const data = await res.json();
    if (!res.ok) { alert(data.error || 'rename failed'); return; }
    refreshRecordings();
    return;
  }
  const name = e.target.dataset.name;
  if (!name) return;
  if (e.target.matches('.zip-btn')) {
    const btn = e.target;
    btn.disabled = true;
    btn.textContent = 'Zipping...';
    try {
      const res = await fetch(`/recordings/${encodeURIComponent(name)}/zip`, { method: 'POST' });
      const data = await res.json();
      if (!res.ok) { alert(data.error || 'zip failed'); return; }
      window.location.href = `/recordings/${encodeURIComponent(data.file)}`;
    } finally {
      btn.disabled = false;
      btn.textContent = 'Zip channels';
    }
    return;
  }
  if (e.target.matches('.rename-btn')) {
    const newLabel = prompt('New name (letters/digits/-/_ only; blank clears it):', '');
    if (newLabel === null) return;  // cancelled
    const res = await fetch(`/recordings/${encodeURIComponent(name)}/rename`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: newLabel.trim() }),
    });
    const data = await res.json();
    if (!res.ok) { alert(data.error || 'rename failed'); return; }
    refreshRecordings();
    return;
  }
  if (e.target.matches('.mixdown-btn')) {
    const btn = e.target;
    btn.disabled = true;
    btn.textContent = 'Mixing...';
    try {
      const res = await fetch(`/recordings/${encodeURIComponent(name)}/mixdown`, { method: 'POST' });
      const data = await res.json();
      if (!res.ok) { alert(data.error || 'mixdown failed'); return; }
      window.location.href = `/recordings/${encodeURIComponent(data.file)}`;
    } finally {
      btn.disabled = false;
      btn.textContent = 'Mixdown';
    }
    return;
  }
  if (!e.target.matches('.del')) return;
  if (!confirm(`Delete ${name}? This cannot be undone.`)) return;
  const res = await fetch(`/recordings/${encodeURIComponent(name)}`, { method: 'DELETE' });
  const data = await res.json();
  if (!res.ok) alert(data.error || 'delete failed');
  refreshRecordings();
});
refresh();
refreshRecordings();
loadChannelMap();
loadPresets();
setInterval(refresh, 2000);
setInterval(refreshRecordings, 5000);
</script>
"""


def _switch_network_safe(mode):
    try:
        recorder.switch_network(mode)
    except recorder.RecorderError as exc:
        print(f"network switch to {mode} failed: {exc}")


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/status":
            self._json(recorder.status())
        elif self.path == "/recordings":
            self._json(recorder.list_recordings())
        elif self.path == "/channel-map":
            self._json(recorder.read_channel_map())
        elif self.path == "/channel-map/presets":
            self._json({"names": recorder.list_channel_map_presets()})
        elif self.path.startswith("/recordings/"):
            self._serve_recording(unquote(self.path[len("/recordings/"):]))
        elif self.path == "/logo.svg":
            if LOGO_PATH.exists():
                body = LOGO_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._json({"error": "not found"}, 404)
        else:
            self._json({"error": "not found"}, 404)

    def _serve_recording(self, rel_path):
        # resolve_recording_path allows a top-level recording OR a file inside
        # its "<name>-channels" split folder, but nothing outside RECORDINGS_DIR.
        try:
            file_path = recorder.resolve_recording_path(rel_path)
        except recorder.RecorderError as exc:
            self._json({"error": str(exc)}, 404)
            return
        suffix = file_path.suffix.lower()
        if suffix == ".zip":
            content_type = "application/zip"
        elif suffix == ".mp3":
            content_type = "audio/mpeg"
        else:
            content_type = "audio/wav"
        size = file_path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{file_path.name}"')
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with file_path.open("rb") as f:
            shutil.copyfileobj(f, self.wfile)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            return {}

    def do_POST(self):
        try:
            if self.path == "/start":
                self._json(recorder.start())
            elif self.path == "/stop":
                self._json(recorder.stop())
            elif self.path in ("/venue-mode", "/home-mode"):
                mode = "venue" if self.path == "/venue-mode" else "home"
                self._json({
                    "status": "switching",
                    "message": f"Switching to {mode} network in 2s - reconnect there.",
                })
                self.wfile.flush()
                # Delay the actual switch so this response has time to reach the
                # client before wlan0 (possibly the very link carrying it) drops.
                threading.Timer(2.0, _switch_network_safe, args=(mode,)).start()
            elif self.path.startswith("/recordings/") and self.path.endswith("/split"):
                name = unquote(self.path[len("/recordings/"):-len("/split")])
                self._json({"files": recorder.split_recording(name)})
            elif self.path.startswith("/recordings/") and self.path.endswith("/zip"):
                name = unquote(self.path[len("/recordings/"):-len("/zip")])
                self._json({"file": recorder.zip_recording(name)})
            elif self.path.startswith("/recordings/") and self.path.endswith("/rename"):
                name = unquote(self.path[len("/recordings/"):-len("/rename")])
                body = self._read_json_body()
                self._json({"name": recorder.rename_recording(name, body.get("name"))})
            elif self.path.startswith("/recordings/") and self.path.endswith("/mixdown"):
                name = unquote(self.path[len("/recordings/"):-len("/mixdown")])
                self._json({"file": recorder.mixdown_recording(name)})
            elif self.path.startswith("/recording-groups/") and self.path.endswith("/rename"):
                timestamp = unquote(self.path[len("/recording-groups/"):-len("/rename")])
                body = self._read_json_body()
                self._json({"files": recorder.rename_recording_group(timestamp, body.get("name"))})
            elif self.path == "/channel-map":
                self._json(recorder.write_channel_map(self._read_json_body()))
            elif self.path == "/channel-map/presets":
                body = self._read_json_body()
                self._json(recorder.save_channel_map_preset(body.get("name"), body.get("entries")))
            elif self.path.startswith("/channel-map/presets/") and self.path.endswith("/apply"):
                name = unquote(self.path[len("/channel-map/presets/"):-len("/apply")])
                self._json(recorder.apply_channel_map_preset(name))
            else:
                self._json({"error": "not found"}, 404)
        except recorder.RecorderError as exc:
            self._json({"error": str(exc)}, 400)

    def do_DELETE(self):
        if self.path.startswith("/recordings/"):
            name = unquote(self.path[len("/recordings/"):])
            try:
                recorder.delete_recording(name)
                self._json({"status": "deleted"})
            except recorder.RecorderError as exc:
                self._json({"error": str(exc)}, 400)
        elif self.path.startswith("/channel-map/presets/"):
            name = unquote(self.path[len("/channel-map/presets/"):])
            try:
                recorder.delete_channel_map_preset(name)
                self._json({"status": "deleted"})
            except recorder.RecorderError as exc:
                self._json({"error": str(exc)}, 400)
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):
        # Default BaseHTTPRequestHandler logging goes to stderr, which
        # systemd/journalctl captures - keep it so start/stop/errors are
        # traceable after the fact.
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"X Air recorder control listening on http://{HOST}:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    main()
