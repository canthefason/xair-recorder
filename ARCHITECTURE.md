# Architecture

A small, dependency-free system for capturing all input channels of a
Behringer X-Air series mixer over USB, on any Linux device, with web-based
remote control. This doc explains how the pieces fit together and why
they're built the way they are.

## Components

```
                    ┌─────────────────────────────────────────┐
                    │              Linux device                │
                    │                                           │
  USB  ┌────────┐   │   ┌──────────┐        ┌────────────────┐ │
 ─────▶│ X-Air  │───┼──▶│  ALSA    │◀──────▶│   arecord       │ │
       │ mixer  │   │   │ (kernel) │  spawn  │ (child process) │ │
       └────────┘   │   └──────────┘         └────────┬────────┘ │
                    │                                  │ writes  │
                    │                                  ▼         │
                    │                          recordings/*.wav  │
                    │                                  ▲         │
                    │   ┌──────────────┐   reads/writes │        │
                    │   │  recorder.py │────────────────┘        │
                    │   │ (core logic) │                         │
                    │   └──────┬───────┘                         │
                    │          │ imported by                     │
                    │   ┌──────▼───────┐      HTTP        Browser│
                    │   │   webui.py   │◀─────────────────/phone │
                    │   │ (http.server)│                         │
                    │   └──────────────┘                         │
                    │          │                                 │
                    │          │ subprocess (sudo)                │
                    │   ┌──────▼───────┐                         │
                    │   │ network/*.sh │──▶ nmcli (NetworkManager)│
                    │   └──────────────┘                         │
                    └─────────────────────────────────────────────┘
```

- **`recorder.py`** — all the actual logic: finding the mixer's ALSA card,
  starting/stopping `arecord`, tracking recording state, listing/deleting/
  splitting recordings, and driving the WiFi mode switch. No web/HTTP
  awareness at all — it's a plain module + CLI (`python3 recorder.py
  start|stop|status|split|venue-mode|home-mode`).
- **`webui.py`** — a thin HTTP layer (stdlib `http.server`, no framework) that
  serves a single-page control UI and calls straight into `recorder.py`.
  Deliberately has zero business logic of its own beyond request routing and
  JSON/error-code translation.
- **`network/*.sh`** — small shell scripts wrapping `nmcli` for the
  venue/home WiFi switch. Kept as standalone scripts (not inlined in Python)
  so they can be run directly for debugging/manual use, and because they need
  `sudo` (NetworkManager profile changes) while the web service itself
  shouldn't run as root.
- **`tests/`** — stdlib `unittest`, subprocess calls mocked so tests run
  without ffmpeg/arecord/nmcli/an actual mixer attached.

## Supporting other X-Air devices

`CARD_NAME` and `CHANNELS` in `recorder.py` are the only device-specific
constants in the whole codebase (confirmed by grepping both `recorder.py`
and `webui.py` for other hardcoded channel counts or device names — there
aren't any). They're read from `XAIR_CARD_NAME`/`XAIR_CHANNELS` environment
variables at import time, defaulting to the XR18's values (`"XR18"`, `18`).
Pointing this at an XR12, XR16, or X18 is a config change, not a code change
— see the README's Environment Variables section.

`SAMPLE_FORMAT`/`SAMPLE_RATE` are deliberately *not* in that list — they're
plain constants, not environment variables. Verified against a real XR18:
the device hard-rejects any format but `S24_3LE`, and silently falls back to
48000Hz for any other rate request rather than erroring. A "configurable"
knob there would either be a no-op or actively desync this code's own
disk-space math from what's really being recorded, so it isn't offered.
Someone on a different X-Air device that genuinely supports something else
would edit the constants directly, after confirming with `arecord
--dump-hw-params` (see README).

## Why a state file, not just in-memory state

`recorder.py` is used two ways: imported by the long-running `webui.py`
process, and invoked fresh per command from the CLI (`python3 recorder.py
stop` runs and exits). Since a `start` and a later `stop` might happen in
*different processes* (e.g. start from the web UI, stop from an SSH session),
recording state can't live only in memory — it's persisted to
`<recordings dir>/.recorder_state.json` (pid, output file, start time) so any
invocation can find out what's going on.

`status()`/`_read_state()` treat a state file as stale (returns "not
recording") if the pid it names isn't actually alive, so a crash doesn't
leave the system stuck thinking it's still recording.

## The zombie-process fix

`arecord` is a child process. If nothing ever calls `wait()` on it after it
exits, it becomes a zombie — and critically, `os.kill(pid, 0)` (the "is this
process alive" check used throughout) returns success for zombies too. In the
long-running `webui.py` process this caused a real bug: `stop()` would send
`SIGINT`, the process would actually terminate, but `stop()`'s "is it still
alive" poll loop kept seeing it as alive (zombie) until a 10-second timeout,
reporting a false failure even though the recording had completed correctly.

The fix (`start()` in `recorder.py`): immediately after spawning `arecord`,
a background thread calls `proc.wait()`, so the moment the process actually
exits, it gets reaped right away — regardless of whether/when `stop()` is
ever called from this or another process.

## Path safety for downloads/deletes

Recording filenames are also used directly in URLs (`/recordings/<name>`,
`/recordings/<name>/split`, etc.), so every place that turns user-supplied
input back into a filesystem path validates the result stays inside
`RECORDINGS_DIR`:

- `resolve_recording_path()` resolves the joined path and checks
  `is_relative_to()` against the resolved recordings directory — this is what
  allows a nested channel-split file (`<name>-channels/<name>-ch01.wav`)
  while still rejecting `../../etc/passwd`-style traversal.
- `delete_recording()` and `split_recording()` use the stricter
  `Path(name).name` (no subdirectories at all) since those operate on
  top-level recordings only, never on already-split channel files.

## Splitting into per-channel files

`split_channels()` uses ffmpeg's `pan` filter, one invocation per channel
(`pan=mono|c0=c<N>`) — not the older `-map_channel` flag, which newer ffmpeg
builds have dropped entirely (this broke in production against ffmpeg 7.1.5).

`split_recording()` wraps that with a cheap cache: if a `<name>-channels/`
folder already has the expected number of files and none of them are older
than the source recording, it skips re-running ffmpeg entirely. This matters
because splitting a real multi-hour recording into 18 mono files is not free,
and `zip_recording()` (the web UI's "Zip channels" button - see below) calls
it on every click, cache or no.

## Bundling the split into a single zip

Downloading 18 separate mono files one at a time from a phone on the venue
AP is tedious, so `zip_recording()` wraps `split_recording()`'s (cached)
output into one `<name>-channels.zip`. It uses the same staleness check
(zip mtime vs. source mtime) to skip rebuilding on repeat clicks.

Channels with nothing plugged into them are left out of the zip rather than
shipping 18 same-length files when only 6 were used. "Has signal" is decided
by peak level (`_channel_has_signal()`, via ffmpeg's `volumedetect` filter,
threshold `SILENCE_THRESHOLD_DB = -50.0`) rather than anything tied to a
specific channel number or name, since channel usage varies by show.
Detection failure or a would-be-empty zip (every channel reads as silent,
e.g. detection broke) both fail open to "include everything" — the zip is
for convenience, not the only copy, but it should never end up missing
something that was actually recorded.

## One-click stereo mixdown from a global channel map

Manually mixing 18 channels in a DAW just to get something listenable
after every rehearsal defeats the point of a no-laptop recorder. The
channel map (`read_channel_map()`/`write_channel_map()`, persisted as
`.channel_map.json` next to `.recorder_state.json` - same dotfile
convention) lets the label/gain/pan/EQ/include settings for each channel
be set **once**, globally, rather than per recording - the band's stage
routing (channel 1 is always the kick, etc.) doesn't change rehearsal to
rehearsal, so there's no reason to ask for it more than once. A saved map
with the wrong number of entries (e.g. after switching `XAIR_CHANNELS` for
a different X-Air device) is treated the same as no map at all and falls
back to defaults, rather than erroring.

`build_mixdown_filtergraph()` is a pure function (channel map in, an
ffmpeg `-filter_complex` string out - no I/O) so it's fully unit-testable
without ffmpeg installed, same spirit as the command-inspection tests for
`split_channels()`. It reuses that function's already-proven
`pan=mono|c0=c<N>` channel-extraction technique rather than ffmpeg's
`channelsplit` filter, which needs a named channel layout - risky for an
arbitrary count like 18 on an unverified ffmpeg build, whereas `pan` is
already known to work in production. Each included channel gets its own
`highpass`/`lowpass`/`volume`/`pan` chain; excluded channels get no
extraction node at all (not just "muted" - genuinely absent from the
graph). All included channels feed one `amix` (with `normalize=0`, so an
18-input mix isn't auto-attenuated quieter than a 2-input one for no
reason) and then `loudnorm`, so the output doesn't need manual level
matching either. The pan law is deliberately simple/linear (not
constant-power) - "basic by design," matching the whole feature's goal of
"good enough to listen to," not a mixing engine.

This was a real trade-off, not an unconsidered default: the alternative is
reusing `split_channels()` to get 18 mono files (already proven, one
ffmpeg process each) and then a *second* ffmpeg pass that mixes those
files together. That two-pass approach is probably more robust on
constrained hardware (each step is simpler, at the cost of temporary disk
space and a second process launch) and is the fallback to switch to if
real-hardware timing/stability on a long multi-channel recording turns out
worse than expected with the single-filtergraph approach. Likewise,
`loudnorm` here runs single-pass (less accurate than ffmpeg's two-pass
mode, which needs a first analysis pass feeding measured stats into a
second invocation) - acceptable for "basic," not something to "fix" later
without re-reading why single-pass was chosen.

`mixdown_recording()` wraps this with the same mtime-based cache as
`zip_recording()` (`<stem>-mix.mp3`, skip regenerating if already newer
than the source) - **with one addition**: the cache is also invalidated by
the channel map's own mtime, not just the source recording's. Re-saving
the global map has to invalidate every recording's cached mixdown, not
just whichever one is currently being viewed, since the map's whole point
is being shared across all of them.

MP3 (`libmp3lame`) was picked over WAV for the mixdown output purely for
size/shareability (easy to send to bandmates); if a given ffmpeg build
lacks that encoder, the ffmpeg failure surfaces as a normal
`RecorderError` - no silent fallback format is implemented, since that
would be solving a problem ("is `libmp3lame` present") a one-line
pre-deploy check (`ffmpeg -encoders | grep mp3`, see README) already
covers for the overwhelming majority of real ffmpeg installs.

### Named presets for the channel map

"One global map" (above) assumes the routing is fixed - true most of the
time, but not always: the same mixer might be routed for a full band one
night and a stripped-down acoustic duo the next. Rather than complicating
the single active map with a per-recording override (which would mean
every recording needs to remember which variant it used, undermining the
whole "set it once" simplicity), presets are a separate, named store of
*saved* maps (`.channel_map_presets.json`, a `{name: [entries...]}` dict,
same dotfile convention as everything else) that a user explicitly
switches the *active* map to.

`save_channel_map_preset()`/`apply_channel_map_preset()`/
`delete_channel_map_preset()` are deliberately thin: saving just writes
into the presets dict (doesn't touch the active map), and applying a
preset is nothing more than `write_channel_map(presets[name])` - it
reuses the active map's own validation/sanitization and, importantly, its
mtime-bump, so switching presets invalidates every recording's cached
mixdown exactly the same way hand-editing the map would (see above) - no
separate cache-invalidation rule needed for this feature. A preset name
goes through the same sanitizer as a channel label (`_sanitize_label`),
plus one addition: unlike a label, a blank name is rejected rather than
allowed, since an unidentifiable preset isn't useful to anyone.

## Renaming after the fact, not naming up front

There's no way to name a recording before or while it's running - by the
time you know what a take should be called, it's usually already over, and
asking for a name up front is one more thing to do with your hands full
plugging in a mixer. So naming is a post-hoc rename instead.

`rename_recording()` parses a recording's existing filename with
`RECORDING_STEM_RE` (`xair-<timestamp>` optionally followed by `-<label>`)
to pull out just the timestamp, then rebuilds the filename as
`xair-<timestamp>-<new label>.wav` - the timestamp itself is never touched,
so renaming (possibly more than once) never changes the order recordings
sort in. The label goes through the same `_sanitize_recording_name()` used
elsewhere, and a blank label clears it back to just the timestamp.

A recording's cached channel-split folder, zip bundle, and mixdown (if
any) are dropped, not renamed, since the files inside/behind them bake in
the *old* stem - keeping those in sync would mean renaming every file
inside the split folder too. Simpler to just let the next
Split/Zip/Mixdown click regenerate them under the new name.

### Renaming a multi-part recording as one group

`arecord` splits any WAV recording that crosses 2GiB into further `-01`,
`-02`, ... files, all sharing the original start timestamp (its own
default behavior for the WAV format, not something this repo configures -
see `rpi-recorder-deploy`'s notes, or `man arecord`'s `--max-file-time`).
The web UI groups a recording's parts together by that shared timestamp
(`RECORDING_STEM_RE`'s captured group), and removes the per-part
Rename/Delete buttons in favor of "Rename"/"Delete all parts" on the group
as a whole - renaming one part at a time was confusing (it looked like
renaming unrelated recordings) and, worse, re-labeling every part to the
*same* name would collide, since `rename_recording()` doesn't add any
further suffix of its own.

`rename_recording_group(timestamp, label)` handles this: it re-discovers
every part sharing that timestamp (via a fresh glob + `RECORDING_STEM_RE`
match, so it works even if one part was already individually renamed
before this feature existed - the timestamp survives that), then renames
each to `xair-<timestamp>-<label>-<NN>.wav`, appending a 1-based index
after the label so the parts stay distinct. A single-part "group" instead
delegates straight to `rename_recording()`, so a plain (unsplit) recording
renames exactly as it always has, with no spurious `-01`. All computed
target names are checked for collisions up front, before any file is
renamed, so a clash partway through a multi-part rename can't leave the
group half-renamed.

## WiFi mode switching (venue vs. home)

Live-sound X-Air setups often end up somewhere with no existing network. The
system can turn its own WiFi radio into a standalone access point
(`network/setup-ap-profile.sh`, via `nmcli`), so the control UI is reachable
with zero external infrastructure.

Rather than hardcoding the name of "the normal network" anywhere,
`venue-mode.sh` looks up whatever connection is currently active on the WiFi
device and saves its name to a small state file before switching to the AP
profile; `home-mode.sh` reads that back to restore it. This is what makes the
feature portable across devices/networks without editing any config —
`recorder.py`'s `network_mode()` mirrors this by treating *any* active
non-AP connection as "home", rather than checking for a specific name.

Because switching networks can tear down the very connection carrying the
HTTP request that triggered it, `webui.py`'s `/venue-mode` and `/home-mode`
handlers reply to the client *first*, then run the actual switch after a
short delay on a background timer.

### Surviving a reboot in venue mode

`xair-ap` is created with `autoconnect=no` on purpose — without that, a
normal boot at home could race NetworkManager into broadcasting the AP
instead of joining the real network. But that same setting means
NetworkManager's own autoconnect has *nothing* to fall back to if the device
reboots while away from its usual network: the saved network isn't in range,
and the AP profile won't self-activate either, leaving `wlan0` associated
with nothing at all. This was a real bug (found after an actual venue use)
rather than a hypothetical.

The fix: `venue-mode.sh`/`home-mode.sh` each write their mode ("venue" or
"home") to `/var/lib/xair-recorder/network-mode`, and a small systemd unit
(`xair-network-restore`, installed by `scripts/install-service.sh` alongside
the main service) runs `network/restore-mode.sh` after `NetworkManager.service`
on every boot — it re-activates the AP if the mode file says "venue", or
does nothing otherwise (leaving NetworkManager's normal autoconnect to handle
"home", which doesn't need help). It retries a few times with a short delay
since `wlan0` may not be fully up the instant the unit starts.

Verified on real hardware: switched to venue mode, power-cycled the device,
and confirmed the AP came back up on its own with no manual intervention.

### Auto-switching into venue mode (no manual step required)

The reboot fix above only helps *after* venue mode has already been
selected once — it doesn't help if someone simply leaves the house still in
"home" mode, in which case the device just sits trying to join a network
that's out of range, same as before any of this existed.

`network-watchdog.sh` (run continuously via the `xair-network-watchdog`
systemd service, `Restart=always`) closes that gap: every
`XAIR_WATCHDOG_INTERVAL` seconds it checks whether the WiFi device has any
active connection (`nmcli device status`), and after
`XAIR_WATCHDOG_THRESHOLD` consecutive failed checks (default: ~60s of no
network) it calls `venue-mode.sh` itself. The debounce exists so a brief
WiFi hiccup at home doesn't trip it.

It deliberately does **not** reverse this automatically — once a network
becomes reachable again, nothing switches back on its own, because that
would be indistinguishable from "the device briefly saw its home network's
SSID from the venue parking lot" and would silently disconnect anyone using
the venue AP at the time. Switching back to home stays a deliberate action
(web UI / `home-mode.sh`), exactly as before.

The watchdog checks `network-mode` itself (skipping its logic entirely once
already in "venue") so it never fights with a manual switch — whichever
reaches `venue-mode.sh` first "wins" and the other just sees mode=venue on
its next check and no-ops.

## What's deliberately NOT in this repo

Anything specific to one person's physical setup is kept out of version
control (see `.gitignore`) and provided as templates/examples instead:

- `systemd/xair-recorder.service.template` — filled in per-install by
  `scripts/install-service.sh` (actual user, path, recordings dir).
- `config.mk.example` — copy to `config.mk` (gitignored) for your own
  `make deploy` target host/path; the `Makefile` has generic placeholder
  defaults so it still works untouched, just pointed at nothing useful.
- No hardcoded home-network name anywhere (see above).
