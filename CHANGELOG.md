# Changelog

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
