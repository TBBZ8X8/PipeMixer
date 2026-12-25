# Changelog

## 0.6.2
- Fix: binding a different app onto a channel that already had one now releases the old app. Before, the old app kept having its volume forced every 2 s. (Found while porting to Rust.)
- Removed a stray duplicate `pipemixer/midi_engine.py` that had been committed by mistake (no effect on behavior)
- Installer: GNOME warning no longer claims a prompt appears; hint says `aseqdump` comes from alsa-utils

## 0.6.1
- MIDI loop sleeps 5 ms instead of 0.5 ms (about 200 wakeups/s instead of 2000); expected to cut idle CPU noticeably. Measure before/after
- Best-app focus fallback is never enabled automatically; without a TTY it stays off and nothing is saved (matches ARCHITECTURE.md). Enable it by running `pipemixer` in a terminal
- `state.json` and `bindings.json` now carry `"version": 1`
- `pyproject.toml`: setuptools>=77 (needed for `license = "MIT"`); `pip install .[test]` installs pytest
- Installer: Mackie-mode combo corrected to SET + REW; the Mackie prompt no longer exits when there is no terminal (informational only); uninstall line also removes the service file

## 0.6.0
- Stable Python release; no code changes from 0.5.10 beyond the version number
- Verified on hardware: unplug exits and restarts via systemd, the service waits for the controller (logging once), and replug rebinds channels and restores saved positions

## 0.5.10
- Logs are line-buffered, so messages reach the journal immediately (before, block buffering delayed them until exit, and `os._exit` on controller loss discarded them)
- Installer's generated service now matches the tested unit (waits for the graphical session, 3 s delay)

## 0.5.9
- Every `subprocess.run` now has a timeout (`wpctl status`, `ps`); `which` replaced by `shutil.which`. A hung command can no longer freeze a thread
- MIDI device selection: never falls back to "port 1". If no matching controller is found, wait and retry (logging once) instead of crashing or opening another device
- If the controller is unplugged while running, save state and exit with an error so systemd restarts the service, which then waits for the device
- Tests for port selection

## 0.5.8
- Unbinding an app no longer unmutes its mic; clearing a channel's history resets that channel's mic-mute flag

## 0.5.7
- Mic mute (hold M) is saved and restored across restarts and rebinds, and holds when the app's mic stream appears later

## 0.5.6
- Installer: prompts now read from the keyboard under `curl | bash`; no longer overwrites a customised profile
- Fix `re` never imported (crashed fuzzy name matching for prefix names)
- Background loops log and keep running on errors; ignore non-3-byte MIDI messages
- Unbinding now releases the app (volume restored once, then left alone) and is not undone by deferred rebind
- `is_app_running`: normalised matching, no empty/short-name false positives
- Mute-all no longer clears individually muted channels
- Add unit tests (`pytest tests`) for name scoring and knob decoding

## 0.5.5
- Mic knobs: decode nanoKONTROL2 relative encoders; resync to 0%/100% on the firmware's end-stop signals (63 / 127)
## 0.5.3
- Persist slider and knob positions to `state.json` and restore them on rebind
## 0.5.2
- Heat Signature fix (whitespace/underscore name normalization)
## 0.5.1
- Mic (input) volume via knobs; hold M to mute input; transport LEDs after rebind
## 0.5.0
- Event-driven volume with pulsectl
