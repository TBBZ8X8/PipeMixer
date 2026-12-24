# PipeMixer — Architecture & Rust Rewrite Plan (v2.0)

This document records what PipeMixer must do, the design rules for the v2.0 Rust
rewrite, and the behaviors the Python version (0.5.x) has settled on. The Python
code and its tests are the working specification: port behavior, don't reinvent it.

## 1. Goals (in priority order)

1. **Reliable for years** — little to no maintenance; a failure must never leave the app silently dead, and it must survive the device or audio server coming and going.
2. **Dead easy to install** — one command or one click, no research, no sudo, nothing to compile.
3. **Lightweight and snappy** — near 0% CPU when idle; react to events, don't poll audio state.
4. **Distro agnostic** — the same binary runs on Arch, Debian, Fedora, etc.
5. **Trustworthy supply chain** — few dependencies, all well established; nothing niche or unreviewed.

When goals conflict, earlier ones win.

## 2. Design rules

- **Event-driven.** No `sleep`-and-poll loops for audio state. Subscribe to server events (new/removed streams) and act on them. Timers are allowed for debouncing (e.g. saving state), LED animation, and one exception: checking whether bound apps' processes are still alive every few seconds. A bound app can be several processes (Wine, Proton, Electron), so a slow `/proc` check is simpler and more accurate than per-PID exit notifications (`pidfd` is an optional optimisation).
- **Reconnect, never give up.** If the MIDI device or the audio server disappears (unplug, PipeWire restart, suspend/resume), wait and reconnect with backoff; never exit or hang. After reconnecting, restore LEDs and re-apply volumes.
- **Versioned files.** `bindings.json`, `state.json` and profiles carry a `"version"` field and are migrated automatically when the format changes.
- **No shelling out for core behavior.** Do not parse the text output of `wpctl`, `pw-dump`, `ps`, `pactl`, `playerctl`, `ydotool`, `kdotool`. Use protocols and libraries instead (see §4). Spawning external commands is allowed only for optional, user-enabled features.
- **No thread dies silently.** Every worker runs under a supervisor; a panic is logged and the worker is restarted internally. Exiting is a last resort, because not every install has systemd to restart the process.
- **One state owner.** A single event loop (or actor) owns channel state; other threads send it messages. No shared mutable state behind ad-hoc locks.
- **Device logic lives in profiles.** Note numbers, encoder types, LED bases, and transport actions come from a JSON profile, so new controllers need data, not code.
- **Logging:** stderr (journald captures it under systemd). Without systemd, also write a size-capped file in `~/.local/state/pipemixer/`.
- **Fail clearly, then keep trying.** For setup problems (device not found, no audio server), log and notify what is wrong and what to do, then keep waiting and retrying. Exit only for errors that cannot be recovered, such as a broken config file.
- **Everything testable without hardware.** Pure functions (name matching, knob decoding, state transitions) are unit-tested; the I/O layer is thin.

## 3. Component overview

| Component | Responsibility |
|-----------|----------------|
| MIDI input/output | Open the controller, receive messages, send LED updates (ALSA via `midir`) |
| Profile loader | Parse device profile JSON; defaults built in |
| Channel engine | Channel state: bound app, slider, knob, mute, solo, mute-all, history; pure and unit-tested |
| Audio backend | Stream discovery and per-app volume/mute via the PulseAudio-compatible interface of PipeWire (`pipewire-pulse`) |
| Focus detection | Which window is focused → which audio app (KDE via KWin D-Bus, Sway/Hyprland sockets, X11, GNOME extension) |
| App matcher | Window/process name → audio stream (normalisation, fuzzy score, process-tree match, overrides) |
| Transport | Media keys via MPRIS (D-Bus); optional key simulation |
| Persistence | `bindings.json` (history per channel), `state.json` (slider/knob positions), `overrides.json`, profile |
| Supervisor | Starts workers, restarts or exits on failure, handles SIGTERM/SIGINT with a clean state save |

## 4. Dependencies and why

| Need | Choice | Notes |
|------|--------|-------|
| Per-app volume, stream events | PulseAudio-compatible protocol of PipeWire | Stable for many years; what the Python version already uses (`pulsectl`). PipeWire's native API is lower-level and has changed more. Needs the system libpulse, which any PipeWire desktop has. |
| MIDI | ALSA (`midir`) | Needs system libasound. |
| Media control | MPRIS over D-Bus | The protocol `playerctl` itself uses. |
| KDE focus | KWin scripting over D-Bus | Removes `kdotool`, the one dependency not in official repos. |
| Sway / Hyprland focus | Their IPC sockets | Read directly. |
| X11 focus | X11 protocol | Via a small, well-established crate. |
| GNOME focus | `window-calls` extension | Unavoidable; keep optional. |
| Config | JSON (`serde_json`) | |

**Honest limits:**
- The binary cannot be fully static: libpulse and libasound are dynamic system libraries. Build against an old glibc baseline so one file runs across distros.
- A D-Bus crate pulls in many transitive crates. Prefer the smallest option that works, vendor and review, and re-evaluate before adding any dependency.
- Supply-chain policy: commit `Cargo.lock`; run `cargo audit` and `cargo deny` in CI; build releases in GitHub Actions, not on a developer machine; publish SHA-256 checksums (and build attestations if available).

## 5. Install and release

- Release assets: a prebuilt binary per architecture, plus checksums, on GitHub Releases.
- `curl … | sh` installer: download the binary, verify the checksum, install to `~/.local/bin`, write the service file, enable it. **No sudo, no compiling, no package manager.**
- Autostart: systemd user service when available; XDG autostart `.desktop` fallback for OpenRC/runit/other desktops.
- No interactive prompts (they break under `curl | sh`). Never ask about controller mode at install time; see the wrong-mode notification rule below.
- Never overwrite a user-edited profile or config on update.
- Re-running the installer updates in place; `--uninstall` removes everything it installed. No auto-update: a self-updating binary is itself a supply-chain risk.
- If the controller sends messages that don't match the expected mode, show a desktop notification (and log) explaining how to switch to Mackie mode, instead of asking at install time.
- The "best app" fallback (used when focus detection is unavailable) is a documented config setting, **off by default**. When it would help, log and notify how to turn it on; never prompt.

## 6. Behaviors to preserve (settled in Python 0.5.x)

**Binding**
- R toggles: pressing R while the focused app is bound to that channel unbinds it. Pressing R for an unbound app binds it, removing it from any other channel and its history.
- Each channel keeps a history of apps; the first running one binds automatically at startup and when it appears later (deferred rebind).
- Manually unbound apps are not rebound until they have quit.
- Holding R clears the channel's history: LED solid for 0.5 s, slow blink until 1.0 s, solid; on release flash 3×, then clear. Ignore presses during the first second after startup or after reconnecting to the device (LED echo from the device).
- Mic mute (hold M) is saved and re-applied after a restart or rebind: a mic that comes back live unexpectedly is the worse surprise. Unbinding or releasing an app never unmutes its mic. Apply the mute when a new mic stream for a bound app appears (event-driven), not on a timer; the Python version re-asserts it every couple of seconds as a stopgap. The flag is per channel (matching sliders and knobs) and there is no LED for it. *(Implemented in Python 0.5.7/0.5.8.)*
- Auto-unbind when the process quits (a process check, not audio activity — paused apps stay bound).
- Unbinding or auto-unbinding **releases** the app: set 100% once, then stop managing it.

**Volume**
- Slider = pitchbend 0–16383 → 0.0–1.0 per channel. Effective volume combines slider, mute, solo, and mute-all (mute-all does not overwrite individual mutes).
- Apply to **all** matching streams (e.g. Satisfactory has two).
- Saved slider/knob positions are restored when an app rebinds, so no nudge is needed.

**Mic knobs**
- Knob = bound app's input (source-output) volume. Hold M to mute the app's mic; short M mutes output.
- Mackie-mode knobs are relative encoders: bit 6 = direction (1 = counter-clockwise), low 6 bits = ticks. Value 63 (clockwise stop) snaps to 100%; 127 (counter-clockwise stop) snaps to 0%. Ignore other magnitudes above 8 ticks. Step ≈ 1/125 per tick.
- Discord only honors stream volume with Automatic Gain Control **on**; with it off it resets the stream to 100% within a second.

**App matching**
- Normalise: lowercase, strip `.exe`, `_` → space, collapse whitespace, trim.
- Exact match first; then fuzzy (sequence similarity × length ratio, threshold 50); then process-tree PID match (handles Wine/Proton, Electron).
- Guard: a name equal to another plus only digits/punctuation is a *different* app (`balatro` ≠ `balatro2`).
- Steam/Proton windows are `steam_app_N`; user overrides map these to audio names.
- Ignore system streams (`pipewire`, `wireplumber`, `kwin_wayland`, `plasmashell`, …).

**LEDs**
- R = bound, S = solo, M = muted. Transport LEDs are all on whenever any channel is bound, and update on every bind/unbind (including after boot rebinds).
- LED output is Note On, velocity 127/0, to the same note numbers. Device LED mode must be External.

**Transport (nanoKONTROL2, Mackie mode)**
- Notes: prev 46, next 47, cycle 89, rew 91, ff 92, stop 93, play 94, rec 95. Marker and SET buttons are unusable in Mackie mode.
- Rec = mute-all.

**Reliability**
- Ignore MIDI messages that are not exactly 3 bytes.
- Debounce state writes (~1 s) and write on shutdown; write atomically.
- Startup must not block on user input; with no focus detection available, fall back to the "best app" only with consent saved in config.

## 7. Suggested milestones

1. **Python 0.6 (stabilise). Done, except one check.** Verified on hardware: binding, persistence, mic knobs, mic-mute persistence, unplug/wait/replug. 16 unit tests (name matching, knob decoding, release/mute bookkeeping, port selection, state-file loading) are the port's acceptance suite. Mackie-mode combo settled in the docs (SET + REW; still worth confirming against Korg's manual). **Still open:** `curl | bash` on a clean account. See `HANDOFF.md` for the full record.
2. **Rust core.** Profile loader, channel engine, knob/slider decoding, state files, with tests mirroring the Python ones.
3. **MIDI + audio backend.** Device I/O, LEDs, stream discovery and volume over the PulseAudio-compatible interface, event-driven.
4. **Focus + matching.** KDE first (the tested target), then the other desktops.
5. **Transport via MPRIS.** Arrow-key simulation as an optional setting only.
6. **Packaging.** CI builds, checksums, installer, XDG autostart fallback.
7. **Parity run.** Use it daily next to the Python version before retiring the latter.

## 8. Open questions

- Can the controller mode be detected reliably before the user touches anything? (Pitchbend for sliders suggests Mackie; unproven.)
- Which D-Bus crate gives the smallest dependency tree?
- Is MPRIS seek good enough to replace the arrow keys, or do some players need key simulation?
- `aarch64`: ship as best-effort and labelled untested until someone can verify it on hardware.
- Is a maintained pure-Rust PulseAudio client worth considering versus `libpulse`? Default: `libpulse` (boring, ubiquitous); research before deciding.
- Mackie-mode button combination: community reports and a quoted Korg support answer say **SET (MARKER) + ◀◀ REW** while plugging in USB; other transport buttons select other DAW modes. Neither the old README nor the profile JSON matched. Verify against the Korg manual if possible.