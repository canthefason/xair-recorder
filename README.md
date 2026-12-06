<img src="assets/logo.svg" alt="X Air Recorder logo" width="120">

# X Air Recorder

Records all input channels of a Behringer X-Air series mixer (XR12, XR16,
XR18, X18, ...; USB Audio Class 2) to a single interleaved WAV file,
controlled remotely from a phone or laptop via a small web UI. Runs on any
Linux device with ALSA, `ffmpeg`, `systemd`, and NetworkManager — a Raspberry
Pi is a natural fit, but nothing in the code is Pi-specific. Built and tested
against the XR18; other X-Air models need only an environment variable or
two (see Setup) since it defaults to the XR18's card name/channel count.

No external dependencies: `recorder.py` and `webui.py` use only the Python
standard library.

## Motivation

We built this to record our band's rehearsals and shows without the hassle
of a laptop: a Raspberry Pi is small enough to live permanently inside our
X-Air mixer's rack case, powered whenever the mixer is. No laptop to carry,
no cables to remember, no one having to babysit a recording app — the Pi
just travels with the mixer, and whoever's near a phone can hit Start from
the web UI once things are plugged in and running.

## Why not existing software?

- **[Z-LiveRec](https://www.z-liverec.com/)** — a commercial app built for
  exactly this (XR18/X-Air → Pi), but proprietary and not obviously actively
  maintained.
- **[Ardour](https://ardour.org/)** — actively maintained, free, open source,
  but a full DAW — more setup and overhead than needed for "record everything,
  review later."
- A handful of small community scripts exist for this (X18-Recorder,
  caPiture) but see little to no ongoing maintenance.

This project is intentionally minimal: capture, browse, download, done.

## Features

- Captures all input channels (18 by default, for the XR18) as one
  interleaved 24-bit/48kHz WAV file via ALSA's `arecord` — no audio server
  (JACK/PulseAudio) required.
- Web UI: Start/Stop (mutually exclusive while a recording is active),
  live status, browse/download/rename/delete recordings, and a one-click
  "Zip channels" button that splits a recording into per-channel mono
  files and downloads them bundled into a single zip (channels with no
  detected signal are left out). Splitting into loose per-channel files
  without zipping is still available via the CLI/API for scripting.
- A global channel map (label, gain, pan, basic high/low-pass EQ,
  include/exclude per channel, edited once in the web UI) and a one-click
  "Mixdown" button that uses it to produce a single loudness-normalized
  stereo MP3 from any recording — no DAW needed just to get something
  listenable back. Named presets let you save a few different routings
  (e.g. full band vs. an acoustic duo) and switch the active map between
  them in a couple of clicks instead of re-labeling every channel.
- CLI, for scripting or SSH use: `python3 recorder.py start|stop|status|split|rename|mixdown|channel-map`.
- Self-hosted WiFi access point mode for use in places with no existing
  network (e.g. a venue), switchable at runtime without editing any config.
- Runs as a `systemd` service, auto-starting on boot.

## Requirements

- Linux with ALSA (`arecord`) and the mixer's USB cable plugged in — check
  `arecord -l` lists a card matching your mixer's name.
- `ffmpeg` (for the channel-split and mixdown features). The mixdown
  feature specifically needs an ffmpeg build with `libmp3lame` support —
  check with `ffmpeg -encoders | grep mp3` before relying on it; if it's
  missing, Mixdown fails with a clear error rather than silently falling
  back to another format.
- `python3` (stdlib only, no `pip install` needed).
- `systemd`, to run it as a service.
- `NetworkManager` + a WiFi adapter that supports AP mode, if you want the
  venue/home network switching feature. Everything else works without it.

## Setup

1. Copy this repo to the device, e.g. `~/xair-recorder`.
2. Plug in the mixer and check how it identifies itself: `arecord -l` should
   list a card — note its name and how many USB channels you've configured
   it to send (X-Air USB routing is configurable on the mixer and doesn't
   have to match its total input count).
   - **XR18 (default, no config needed):** card name `XR18`, 18 channels.
   - **Any other X-Air device:** set two environment variables to match what
     `arecord -l` showed (see `XAIR_CARD_NAME`/`XAIR_CHANNELS` below) — no
     code changes needed.
3. Install and enable the web service (this also installs the boot-time
   network-mode restore service and the auto-switch watchdog — see Venue
   mode below):
   ```
   ./scripts/install-service.sh                # recordings default to ~/recordings
   # or: ./scripts/install-service.sh /mnt/recordings
   # or: ./scripts/install-service.sh /mnt/recordings wlan1   # non-default WiFi device
   sudo systemctl start xair-recorder
   ```
4. (Optional) Set up the standalone WiFi access point for venue use:
   ```
   cd network
   sudo ./setup-ap-profile.sh <choose-a-wifi-password>
   ```
   This adds an inactive NetworkManager profile (SSID `XAir-Recorder`,
   `192.168.4.1`) — it does **not** touch your current network connection
   until you explicitly switch to it.

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `XAIR_CARD_NAME` | `XR18` | ALSA card name to record from (`arecord -l`) |
| `XAIR_CHANNELS` | `18` | Number of channels that card sends over USB |
| `XAIR_REC_DIR` | `~/recordings` | Where recordings are written |
| `XAIR_WIFI_DEVICE` | `wlan0` | WiFi interface used for venue/home switching |
| `XAIR_WATCHDOG_INTERVAL` | `15` | Seconds between the watchdog's connectivity checks |
| `XAIR_WATCHDOG_THRESHOLD` | `4` | Consecutive failed checks before auto-switching to venue AP |

Set these in the systemd unit (`scripts/install-service.sh` writes
`XAIR_REC_DIR` there already; add the others the same way) or export them
before running the CLI directly. To tune the watchdog's timing, add
`Environment=` lines to `/etc/systemd/system/xair-network-watchdog.service`
(same pattern as `XAIR_REC_DIR` in the main service), then
`sudo systemctl daemon-reload && sudo systemctl restart xair-network-watchdog`.

Sample format (`S24_3LE`) and rate (`48000`Hz) are fixed constants in
`recorder.py`, not environment variables — verified against a real XR18,
the device hard-rejects any other format and silently ignores any other
rate (falls back to 48000Hz rather than erroring), so a "configurable" knob
there would just be a no-op or actively wrong. If you're on a different
X-Air device and know it supports something else, check first (this runs a
brief real capture, so redirect its output and cap the duration) and edit
the constants directly if so:

```
arecord -D hw:<card> --dump-hw-params -c <channels> -f <format> -r <rate> -d 1 > /dev/null
```

## Using it

<img src="docs/screenshot-ui.png" alt="Web UI screenshot" width="360">

- Web UI: `http://<device-hostname-or-ip>:8080` — Start/Stop, live status,
  and a browsable list of recordings with Download/Zip/Rename/Delete.
- CLI over SSH: `python3 recorder.py start|stop|status`.

Recordings land in `$XAIR_REC_DIR` (default `~/recordings`) as
`xair-YYYYMMDD-HHMMSS.wav`. There's deliberately no way to name one before
or while it's recording — you don't usually know yet what a take should be
called, and it's one less thing to do with your hands full plugging in a
mixer. Instead, rename it afterwards: "Rename" in the web UI, or

```
python3 recorder.py rename /path/to/xair-20260913-120000.wav --name "Soundcheck"
```

Either way, the label is appended *after* the timestamp, e.g.
`xair-20260913-120000-Soundcheck.wav` — the timestamp itself is never
touched, so recordings keep sorting in the order they were made no matter
what they're named (or renamed again later). Anything other than
letters/digits/`-`/`_` in the name (spaces, punctuation) is collapsed to a
hyphen; renaming with a blank name clears the label back to just the
timestamp. Renaming drops any cached channel-split/zip/mixdown for that
recording (they're cheap to regenerate on the next Split/Zip/Mixdown
click).

`arecord` splits any single recording that crosses 2GiB into further
`-01`, `-02`, ... files sharing the same start timestamp. The web UI
groups those parts together visually, with "Download all parts"/"Delete
all parts"/"Rename" buttons on the group as a whole (renaming applies one
label to every part, keeping the numbered suffix so their filenames stay
distinct) instead of on each part — for scripting, the same is
`python3 recorder.py rename-group 20260913-120000 --name "Soundcheck"`.

### Getting a quick stereo mix

Label what each channel is (Kick, Snare, Guitar, Lead Vocal, ...) once in
the "Channel Map" section of the web UI, set a rough gain/pan/high-pass/
low-pass per channel if you like, exclude any channels you don't want in
the mix (click tracks, talkback), and hit Save. That map is global and
reused for every recording — there's no need to redo it each rehearsal
unless your routing actually changes.

Then click "Mixdown" on any recording (or run
`python3 recorder.py mixdown /path/to/xair-20260913-120000.wav`) to produce
a single loudness-normalized stereo MP3 using that map — one ffmpeg pass,
cached the same way Split/Zip are (re-running Mixdown without changing
anything is near-instant; changing the channel map or the recording
invalidates the cache). This is deliberately basic — gain, pan, a simple
high-pass/low-pass per channel, then normalize — not a substitute for real
mixing, just enough to get something immediately listenable without
opening a DAW. For a long show this can take a few minutes; the button
shows "Mixing..." until it's done.

If your channel routing changes between recordings — a full-band
rehearsal one night, a stripped-down acoustic set the next — save each as
a named **preset** instead of re-editing the map every time: set it up,
click "Save as..." in the Channel Map section and give it a name, then
switch between presets with the dropdown and "Load" whenever your setup
changes. "Load" makes that preset the active map (what Mixdown actually
uses), so re-running Mixdown after switching presets always picks up the
one you just loaded. CLI equivalents:
`python3 recorder.py channel-map preset-list|preset-save <name> <file>|preset-apply <name>|preset-delete <name>`.

## Venue mode (no network available)

Once the AP profile is set up (see above), **you don't have to remember to
switch manually** — a small watchdog (`xair-network-watchdog`, installed and
started automatically by `scripts/install-service.sh`) checks the WiFi
connection periodically and switches into venue AP mode on its own once it's
had no network for about a minute (default: 4 checks, 15s apart — tune with
`XAIR_WATCHDOG_INTERVAL`/`XAIR_WATCHDOG_THRESHOLD`). Just take the device
with you; it notices it's left the usual network and falls back by itself.

It does **not** auto-switch back to home when a network becomes reachable
again — that could silently disconnect anyone using the venue AP mid-show
with no warning. Switching back is always a deliberate action.

You can still switch manually from the web UI ("Switch to Venue AP") or the
CLI/SSH if you'd rather not wait for the watchdog:

```
python3 recorder.py venue-mode
```

This saves whatever network was active beforehand and switches the WiFi
device into the `XAir-Recorder` access point (`192.168.4.1`). Join that
network from a phone/laptop and use the web UI as normal. Switch back with
"Switch to Home WiFi" in the UI, or:

```
python3 recorder.py home-mode
```

**Caveat:** switching to AP mode drops the device off whatever network it was
using (including any SSH session running over it) — expect that, and do it
right before you actually need venue mode, not as a test from a remote shell
you still need.

**Surviving a reboot while in venue mode:** the AP profile is intentionally
set to not auto-activate on its own (so a normal boot at home doesn't make
the device broadcast its own network instead of joining the real one) —
which means if the device reboots while away from its usual network,
NetworkManager has nothing to fall back to and `wlan0` ends up broadcasting
nothing at all. `scripts/install-service.sh` also installs a small
`xair-network-restore` service that remembers whichever mode
(`venue-mode.sh`/`home-mode.sh`) was last selected and re-applies it at boot,
so this isn't an issue as long as that service is installed (it is by
default — see Setup).

## Getting recordings off the device

```
scp <user>@<device>:~/recordings/xair-*.wav .
```

Most DAWs (e.g. Logic Pro, Reaper) can import the interleaved multichannel
WAV directly and split it into per-channel tracks on import. If you need
separate mono files for something that can't do that:

```
python3 recorder.py split /path/to/xair-20260913-120000.wav
```

To get all the per-channel files as a single download instead of one at a
time, use "Zip channels" in the web UI, or:

```
python3 recorder.py zip /path/to/xair-20260913-120000.wav
```

This splits (reusing the cache above if it's already been split) and bundles
the per-channel files into one `<name>-channels.zip`. Channels with no
detected signal (nothing was plugged into that input) are left out of the
zip to keep it smaller — based on peak level via `ffmpeg`'s `volumedetect`,
not anything mixer-specific, so there's no risk of a quiet-but-real
channel being silently excluded by name or position.

## Development

```
make test      # run the test suite (stdlib unittest, no deps)
make check     # tests + Python/JS syntax validation
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the pieces fit together and
why some of the less-obvious design decisions were made.

## Deploying to a device

Copy `config.mk.example` to `config.mk` (gitignored) and fill in your
device's host/path, then:

```
make deploy   # validates, rsyncs, restarts the service
```

Other targets: `make status`, `make logs`, `make restart`, `make ssh`. Run
`make` targets without `config.mk` and they fall back to generic placeholder
values (`pi@raspberrypi.local`, etc.) — harmless, just point them at your own
device first.

## License

MIT — see [LICENSE](LICENSE).
