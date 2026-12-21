# PipeMixer — Development Handoff (Python 0.6.0 → Rust 2.0)

Purpose: a complete record of what the Python version does, what was learned building
it, and where it is still weak, so the Rust rewrite can be written (and reviewed)
without rediscovering anything. Read together with `ARCHITECTURE.md` (design rules and
the behavior spec) and `CHANGELOG.md` (per-release changes).

Maintainer context: Ben is a hobbyist who builds this by prompting Claude ("vibe coding"),
tests on one machine, and cannot test other desktops, distros or controllers. Anything
marked **untested** below has never been run on real hardware/software by anyone.

---

## 1. What the project is

An open-source Linux (PipeWire) per-app volume mixer driven by a Korg nanoKONTROL2,
modeled on MidiMixer (Windows). Repo: github.com/TBBZ8X8/PipeMixer (public, `main`).
Runs as a systemd user service. Installed via `curl | bash` (`install.sh`) which clones
the repo and installs with pipx.

Features: bind an app to a channel by focusing it and pressing R; per-channel slider
volume, mute, solo; transport buttons (play/pause, stop, prev/next, seek via arrow keys,
mute-all); LED feedback; per-app mic (input) volume via knobs and mic mute via M-hold;
automatic rebinding at boot; saved slider/knob/mic-mute state; fuzzy app matching with
manual overrides; JSON device profile.

## 2. Test environment (the only one ever used)

- Machine: CachyOS (Arch-based), KDE Plasma on **Wayland**, Python 3.14, PipeWire 1.6.x
  with WirePlumber 0.5.x and pipewire-pulse.
- Controller: Korg nanoKONTROL2 in **Cubase (Mackie Control) mode**, LED mode External.
- Apps used for testing: Firefox, Spotify, Discord, Steam games under Proton (Balatro,
  Satisfactory, Elite Dangerous, Heat Signature, Flight Simulator 2024, Minecraft/Java, others).
- Shell: fish (no heredocs); Ben pastes terminal output back.
- **Never tested:** GNOME, X11, Sway, Hyprland focus detection; any other distro; any other
  controller; the installer end to end under `curl | bash`; aarch64.

## 3. Release history (what each Python version added)

| Version | Change |
|---------|--------|
| 0.3.0 | First installable package (pipx), basic binding via `wpctl`, polling |
| 0.4.x | Device profile JSON, LED control, long-press R to clear history, multi-app history per channel, deferred rebind, focus-detection strategies (KDE/X11/Sway/Hyprland/GNOME), process-tree matching for Steam/Wine, fuzzy matching, overrides file, systemd unit, curl installer |
| 0.5.0 | Event-driven volume via `pulsectl` (replaced `wpctl set-volume`/polling for volume) |
| 0.5.1 | Mic (input) volume per bound app via knobs; hold M mutes the app's mic; transport LEDs follow "any channel bound" |
| 0.5.2 | Heat Signature fix: name normalisation (whitespace, `_` → space, `.exe`) |
| 0.5.3 | Slider and knob positions saved to `state.json` and re-applied on rebind |
| 0.5.4 | Knobs decoded as relative encoders |
| 0.5.5 | Knob endpoint resync using the firmware's end-stop messages (63 / 127) |
| 0.5.6 | Fixes from an independent code review (see §5) plus unit tests |
| 0.5.7 | Mic mute saved across restarts and rebinds |
| 0.5.8 | Unbinding never unmutes a mic; clearing a channel resets its mic-mute flag |
| 0.5.9 | Subprocess timeouts; no "port 1" fallback; wait for the controller; exit on unplug |
| 0.5.10 | Line-buffered logging; installer's service unit aligned with the tested one |
| 0.6.0 | Formal stable Python tag; unplug, wait and replug verified on hardware |

Next: Rust 2.0.

## 4. Hardware and platform facts (hard-won; keep these)

**nanoKONTROL2 in Mackie/Cubase mode**
- Entering the mode: hold **SET + ◀◀ (REW)** while plugging in USB (community sources and a
  quoted Korg support answer; Ben could not remember which combo he originally used).
  Korg's manual names no mode "Mackie"; the Cubase mode is what DAWs treat as Mackie Control.
  Other transport buttons select other DAW modes.
- Buttons send Note On (0x90): R = notes 0–7, S = 8–15, M = 16–23. Transport: prev 46,
  next 47, cycle 89, rew 91, ff 92, stop 93, play 94, rec 95. MARKER buttons send composite
  multi-note messages and SET sends nothing, so they are unusable.
- Sliders: pitch bend (0xE0) per channel, 14-bit (0–16383).
- **Knobs: CC 16–23, relative encoders.** Bit 6 = direction (set = counter-clockwise), low 6
  bits = tick count. One notch ≈ value 1 (clockwise) or 65 (counter-clockwise); fast turns
  send 2 / 66. A full sweep is ≈125 ticks. At the hard stops the firmware sends **63 repeatedly
  at the clockwise stop and 127 repeatedly at the counter-clockwise stop**; use them to resync
  the software value to 100% / 0%. Other magnitudes above ~8 ticks are not seen in normal turning.
- LEDs: send Note On to the same note number, velocity 127 = on, 0 = off. Requires LED mode
  External. (An attempt to drive LEDs with CC messages did not work; Note On did.)
- Sliders and knobs only report on movement; the device cannot be queried for position.
- ALSA client number in the port name changes between plug-ins, so match ports by name
  substring ("nanoKONTROL"), never by index. Port index 1 is only a coincidence on Ben's machine.
- The device echoes MIDI back after LED writes: ignore button events for ~1 s after startup
  (and, in the design, after reconnecting).

**PipeWire / audio**
- Per-app volume works through the PulseAudio-compatible layer (`pulsectl`): sink inputs for
  playback, **source outputs** for per-app capture (mic).
- `pulsectl` is not thread-safe: open a fresh `pulsectl.Pulse(...)` per operation.
- Apps may have several streams (Satisfactory has two sink inputs): apply to all matches.
- Pulse `Client` index differs from the proplist `client.id` (PipeWire object id).
- A paused app (e.g. Firefox with a paused video) can disappear from `wpctl status`, so "app
  quit" must be decided by a process check, not by audio activity.
- Discord's mic stream is named **`WEBRTC VoiceEngine`** with `application.process.binary =
  "Discord"`. **Discord resets its capture-stream volume to 100% within ~1 s unless Automatic
  Gain Control is on.** Observed with direct `pactl set-source-output-volume` tests: AGC off →
  reverts; AGC on → holds. Cause not confirmed; behavior is repeatable.
- With AGC on, Discord's own gain control may partly compensate for a lowered stream volume
  (loudness change not verified by listeners).

**Window/app matching**
- KDE Wayland focus detection uses `kdotool` (D-Bus to KWin). Steam/Proton windows have class
  `steam_app_<id>` while audio names are like `elitedangerous64`; manual overrides map them.
- Names come with trailing whitespace (Heat Signature: 50 trailing spaces in the PipeWire name)
  and `.exe` suffixes; normalise: lowercase, strip `.exe`, `_` → space, collapse whitespace, trim.
- `balatro` and `balatro2` are different apps: a name equal to another plus only digits/punctuation scores 0.
- Ignore system streams (`pipewire`, `wireplumber`, `kwin_wayland`, `plasmashell`,
  `xdg-desktop-portal`, `libcanberra`, `wpctl`, `audio-src`, `pipemixer`, `steam`, `steam voice settings`).

**Service/startup**
- The unit waits for `graphical-session.target` and sleeps 3 s; without a TTY the program must never block on `input()`.
- At boot, bound apps appear later than the service: the deferred-rebind loop binds them as they show up.

## 5. Bugs found and fixed (root causes, for the Rust test plan)

| Symptom | Root cause | Fix / lesson |
|---------|-----------|--------------|
| LEDs dead after switching to CC messages | Wrong message type | Note On; keep as-is |
| Service hung at start with no TTY | `input()` prompt in focus-strategy setup | `isatty` check; never prompt |
| History cleared at startup | LED echo interpreted as long-press | 1 s startup grace |
| Random segfault | `pulsectl` used from several threads | Fresh connection per call |
| Spotify volume not changing | `wpctl` can't set it | Pulse source/sink API |
| Heat Signature never bound | Whitespace/underscore/`.exe` differences | Name normalisation |
| Mic knob jumped around | Knobs are relative, code read them as absolute | Relative decode + endpoint resync |
| Knob drifted from hard stops | Firmware drops ticks / sends 63 & 127 at stops | Snap on 63/127 |
| Fuzzy match crashed on prefix names | `re` used but never imported at module level | Import; unit test |
| A dead thread left the app running but unresponsive | No exception handling in worker loops | Catch/log in every loop |
| App volume forced to 100% forever after unbind | `set_volume(app, 1.0)` kept the app in the re-apply table | `release()` restores once and forgets |
| Unbinding re-bound itself within 3 s | Deferred rebind saw an empty channel with the app in history | Per-channel "manually unbound" set, cleared when the app quits |
| Installer prompts broke under `curl \| bash` | `read` consumed the script from stdin | Read from `/dev/tty`; empty answer when no tty |
| Installer overwrote the user's profile | Plain `cp` | `cp -n` |
| Auto-unbind never fired for some apps | Substring match with empty/short process names | Normalised exact match; partial only for names ≥ 5 chars |
| Mute-all cleared individual mutes | It overwrote each channel's mute flag | Separate `_all_muted` flag |
| Unbinding made a muted mic live | `release()` unmuted | Release never touches mic mute |
| A hung `wpctl status` could freeze a thread | No subprocess timeouts | Timeout on every call |
| Wrong device opened / crash without controller | Fallback to MIDI port index 1 | Match by name; wait if absent |

Independent review (a different AI, read-only) also raised issues deliberately **not** fixed in Python
(see §7).

## 6. State files (formats as of 0.6.0; Rust must read them or migrate them)

`~/.config/pipemixer/` :
- `bindings.json` — per-channel list of app names (history), e.g. `["firefox"]`, `["java", "spotify", …]`.
  Older versions stored a single string per channel and are migrated on load.
- `state.json` — `{"sliders": [8 floats], "knobs": [8 floats or null], "input_muted": [8 bools]}`.
  `null` knob = never moved (do not apply). Not yet versioned.
- `overrides.json` — `{"steam_app_<id>": "<pipewire name>"}`.
- `config.json` — focus strategy and `allow_best_app_fallback`.
- `profiles/nanokontrol2_mackie.json` — device profile (notes, LEDs, transport actions, sliders type,
  knobs mode/step/max_ticks).

**Logging gotcha (found 0.5.10):** under systemd stdout is a pipe, so Python block-buffers it. Log
lines then reach the journal only at exit, and `os._exit()` discards them. Use line-buffered or
unbuffered output from the start; flush before any hard exit. Also keep the installer's generated
unit identical to the tested one (it had drifted).

## 7. Known gaps in the Python version (the Rust design should close these)

- **No reconnect.** Controller unplug → exit and let systemd restart (which waits for the device).
  Audio-server restart is not handled explicitly. Suspend/resume is untested.
- **Polling remains:** node discovery runs `wpctl status` every 0.5 s and parses its text; volumes are
  re-applied every 2 s as a safety net; mic mute is re-asserted every ~2 s; app liveness is a process scan.
  Measured cost: ≈2.7% of one core on average (22.6 s CPU over ~14 min).
- **Text parsing of external tools:** `wpctl`, `pw-dump`, `ps`, `playerctl`, `ydotool`, `kdotool`, `xdotool`.
- **Blocking work on the MIDI thread:** pressing R runs focus detection (two `pw-dump` calls and up to ~20 `ps` calls) and
  the clear-history animation sleeps there.
- **Shared mutable state** touched by several threads without a lock (including MIDI output).
- **GNOME focus parsing is probably wrong** (single-quoted `gdbus` output not unwrapped) — reviewer's inference, untested.
- **Per-channel (not per-app) mic mute**, no LED for it; the state files have no version field.
- `ydotool` (arrow-key seek) needs a daemon and `/dev/uinput` access.
- Version string was hard-coded in several places (now read from package metadata in `main.py`).
- `kdotool` is the one dependency outside official repos (AUR on Arch). Ben's installed copy was verified:
  PKGBUILD pulled the upstream tarball with a real sha256 that matched GitHub's.

## 8. Verification status (as of 0.6.0)

Confirmed working by Ben on his machine: binding and auto-rebind at boot; slider restore on rebind;
LED behavior; transport buttons; Spotify, Satisfactory, Minecraft, Proton games; mic knob on Discord
(AGC on); relative-knob behavior and endpoint resync; 0.5.8 mic-mute persistence and unbind behavior;
Heat Signature binding; unbind staying unbound; mute-all preserving individual mutes.

Unit tests (14 passing, `pytest tests`): name scoring, relative-knob decoding, release/mic-mute bookkeeping,
MIDI port selection. No integration tests; the audio layer and MIDI I/O are untested by machine.

Controller unplug while running: service exited with status 1 and was restarted by systemd (seen twice in the journal on 0.5.9); the exit message was lost to buffering (fixed in 0.5.10).

Verified on 0.5.10 (journal, 2026-12-20): unplug logs "MIDI controller disconnected", exits 1, systemd restarts after ~6 s; with the controller absent it logs "No MIDI device matching… waiting" once; on replug (~90 s later) it opens the ports and restores channels. A rebind of a new app (shipbreaker.exe) and its auto-unbind on close were also logged correctly. Observed cost: ~5 min CPU over 2 h 37 min (~3%) and ~32 MB RSS, consistent with the known polling gap.

**Not yet verified:** the `curl | bash` installer on a clean account/VM
(a friend may try it); other desktops/distros/controllers.

## 9. Guidance for the Rust rewrite

1. Treat `ARCHITECTURE.md` §6 as the behavior spec and §2 as design rules; port the unit tests first.
2. Carry the hardware facts in §4 into the profile format and comments.
3. Start with the pure channel engine (state transitions, knob/slider decoding, matching), then I/O.
4. Decide, and document, which behaviors differ intentionally from Python (e.g. in-process reconnect,
   event-driven mic mute, per-app vs per-channel mic mute).
5. Keep state-file compatibility or ship a one-time migration; add a `"version"` field now.
6. Re-verify on the one real setup first (KDE Wayland + nanoKONTROL2); treat everything else as untested until someone confirms it.
