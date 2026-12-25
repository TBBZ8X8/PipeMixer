"""
midi_engine.py — MIDI controller engine for PipeMixer

Loads a device profile JSON that defines note mappings and actions,
making it easy to support other controllers in future by adding a
new profile file.
"""

import json
import os
import subprocess
import sys
import threading
import time
import atexit

import rtmidi

from pipemixer.audio.pipewire_controller import PipeWireController


# ── Profile loading ───────────────────────────────────────────────────────────

def load_profile(path: str | None = None) -> dict:
    """Load a device profile JSON. Falls back to built-in nanoKONTROL2 Mackie defaults."""
    search_paths = [
        path,
        os.environ.get("PIPEMIXER_PROFILE"),
        os.path.expanduser("~/.config/pipemixer/profiles/nanokontrol2_mackie.json"),
    ]

    for profile_path in search_paths:
        if not profile_path:
            continue
        try:
            with open(os.path.normpath(profile_path)) as f:
                profile = json.load(f)
            print(f"Loaded profile: {profile.get('name', profile_path)}")
            return profile
        except FileNotFoundError:
            continue
        except Exception as e:
            print(f"Failed to load profile {profile_path}: {e}")
            continue

    print("Using built-in nanoKONTROL2 Mackie defaults")
    return _default_profile()


def _default_profile() -> dict:
    return {
        "name": "Korg nanoKONTROL2 (Mackie mode) [built-in fallback]",
        "device_match": "nanoKONTROL",
        "leds": {"rec_base": 0, "solo_base": 8, "mute_base": 16},
        "transport": {
            "prev_track": 46, "next_track": 47, "cycle": 89,
            "rew": 91, "ff": 92, "stop": 93, "play": 94, "rec": 95,
        },
        "transport_actions": {
            "prev_track": "playerctl_previous",
            "next_track": "playerctl_next",
            "cycle":      "unassigned",
            "rew":        "key_left",
            "ff":         "key_right",
            "stop":       "playerctl_stop",
            "play":       "playerctl_play_pause",
            "rec":        "mute_all",
        },
        "channel_buttons": {
            "rec_note_base": 0, "solo_note_base": 8, "mute_note_base": 16,
        },
        "sliders": {"type": "pitchbend", "count": 8},
        "knobs": {"mode": "relative", "step": 0.008, "max_ticks": 8},
    }


# ── Slider/knob state persistence ─────────────────────────────────────────────

STATE_PATH = os.path.expanduser("~/.config/pipemixer/state.json")


# ── ydotool key codes ─────────────────────────────────────────────────────────
KEY_LEFT  = 105
KEY_RIGHT = 106


def find_port_index(ports: list[str], match: str) -> int | None:
    """Index of the first port whose name contains `match`, or None."""
    return next((i for i, name in enumerate(ports) if match in name), None)


def decode_relative_knob(value: int, current: float, step: float, max_ticks: int = 8):
    """Decode one Mackie V-Pot message into a new 0.0-1.0 volume.

    Bit 6 = direction (1 = counter-clockwise), low 6 bits = tick count.
    The firmware sends 63 repeatedly at the clockwise hard stop and 127 at the
    counter-clockwise hard stop, so those snap to 1.0 / 0.0 (resync).
    Returns None for messages that should be ignored.
    """
    if value == 63:
        return 1.0
    if value == 127:
        return 0.0
    ticks = value & 0x3F
    if ticks == 0 or ticks > max_ticks:
        return None
    delta = ticks * step
    if value & 0x40:
        delta = -delta
    return min(1.0, max(0.0, current + delta))


class MidiEngine:

    def __init__(
        self,
        num_channels: int = 8,
        midi_in_port_name: str | None = None,
        midi_out_port_name: str | None = None,
        profile_path: str | None = None,
    ):
        self.pw = PipeWireController()
        self.num_channels = num_channels

        # Load device profile
        self.profile = load_profile(profile_path)
        self._init_note_map()

        # Channel state
        self.slider_app    = [None]  * num_channels
        self.slider_values = [1.0]   * num_channels
        self.slider_muted  = [False] * num_channels
        self.slider_soloed = [False] * num_channels
        self._all_muted    = False
        self._last_value   = [0] * 128

        # Input (mic) state per channel
        self.knob_values  = [1.0]   * num_channels  # mic volume 0.0–1.0
        self.input_muted  = [False] * num_channels  # mic muted state

        # Which knobs have a known (moved or saved) value; untouched knobs
        # are never applied so we don't override an app's own mic level.
        self._knob_known = [False] * num_channels
        self._state_lock = threading.Lock()
        self._state_timer = None
        self._load_state()
        atexit.register(self.save_state)

        # Long-press R state
        # Apps the user unbound by hand: don't auto-rebind until the app closes
        self._manual_unbound: list[set] = [set() for _ in range(num_channels)]

        self._r_press_time: dict[int, float] = {}
        self._r_cleared:    dict[int, bool]  = {}
        self._start_time: float = time.time()

        # Long-press M state (for mute-input on hold)
        self._m_press_time: dict[int, float] = {}
        self._m_cleared:    dict[int, bool]  = {}

        # Per-channel app history for deferred rebind
        self.slider_app_history: list[list[str]] = [[] for _ in range(num_channels)]

        self.midi_in  = rtmidi.MidiIn()
        self.midi_out = rtmidi.MidiOut()
        self._open_midi_ports(midi_in_port_name, midi_out_port_name)

        self._update_led_all()
        threading.Thread(target=self._poll_midi,             daemon=True).start()
        threading.Thread(target=self._device_watch_loop,     daemon=True).start()
        threading.Thread(target=self._auto_unbind_loop,      daemon=True).start()
        threading.Thread(target=self._deferred_rebind_loop,  daemon=True).start()

        self._restore_bindings()
        # After 0.5s let the device settle, then re-apply full LED state
        # including transport LEDs which reflect whether any channel is bound
        threading.Timer(0.5, self._update_led_all).start()
        threading.Timer(1.0, self._update_transport_leds).start()

    # ----------------------------------------------------------------- Profile

    def _init_note_map(self) -> None:
        t = self.profile.get("transport", {})
        a = self.profile.get("transport_actions", {})
        cb = self.profile.get("channel_buttons", {})
        leds = self.profile.get("leds", {})

        self.note_action: dict[int, str] = {}
        for action_key, note in t.items():
            if isinstance(note, int):
                self.note_action[note] = a.get(action_key, "unassigned")

        self.rec_note_base  = cb.get("rec_note_base",  0)
        self.solo_note_base = cb.get("solo_note_base", 8)
        self.mute_note_base = cb.get("mute_note_base", 16)

        self.led_rec_base  = leds.get("rec_base",  0)
        self.led_solo_base = leds.get("solo_base", 8)
        self.led_mute_base = leds.get("mute_base", 16)

        self.slider_type = self.profile.get("sliders", {}).get("type", "pitchbend")

        # Knobs: nanoKONTROL2 in Mackie mode sends relative ticks
        knobs = self.profile.get("knobs", {})
        self.knob_mode = knobs.get("mode", "relative")
        self.knob_step = float(knobs.get("step", 0.008))
        self.knob_max_ticks = int(knobs.get("max_ticks", 8))

        # All transport button notes — used for transport LED control
        self.transport_led_notes = [
            note for note in t.values()
            if isinstance(note, int)
        ]

    # ------------------------------------------------------------------ Ports

    def _open_midi_ports(self, in_name, out_name) -> None:
        match = self.profile.get("device_match", "nanoKONTROL")

        # Wait (quietly) until the controller is present; never open some other device.
        warned = False
        while True:
            in_ports  = self.midi_in.get_ports()
            out_ports = self.midi_out.get_ports()
            in_idx  = find_port_index(in_ports, match)
            out_idx = find_port_index(out_ports, match)
            if in_idx is not None and out_idx is not None:
                break
            if not warned:
                print(f"No MIDI device matching '{match}' found. Plug in the controller "
                      f"(Cubase/Mackie mode); waiting...")
                print(f"  Ports seen: {in_ports}")
                warned = True
            time.sleep(2.0)

        print("\nAvailable MIDI INPUT ports:")
        for i, name in enumerate(in_ports):
            print(f"  [{i}] {name}")
        print("Available MIDI OUTPUT ports:")
        for i, name in enumerate(out_ports):
            print(f"  [{i}] {name}")

        self.midi_in.open_port(in_idx)
        self.midi_out.open_port(out_idx)
        self._device_match = match
        print(f"Opened MIDI input:  {in_ports[in_idx]}")
        print(f"Opened MIDI output: {out_ports[out_idx]}")

    def _device_watch_loop(self) -> None:
        """Exit with an error if the controller disappears, so systemd restarts
        the service; on restart it waits for the device in _open_midi_ports.
        (Full in-process reconnect is planned for the Rust version.)"""
        missing = 0
        while True:
            time.sleep(2.0)
            try:
                present = find_port_index(self.midi_in.get_ports(), self._device_match) is not None
            except Exception as e:
                print(f"MIDI port check failed: {e}")
                present = False
            missing = 0 if present else missing + 1
            if missing >= 2:
                print("MIDI controller disconnected; saving state and exiting "
                      "(systemd will restart and wait for it).")
                try:
                    self.save_state()
                except Exception:
                    pass
                sys.stdout.flush()
                os._exit(1)

    # ------------------------------------------------------- Value persistence

    def _load_state(self) -> None:
        try:
            with open(STATE_PATH) as f:
                data = json.load(f)
            for i, v in enumerate(data.get("sliders", [])[: self.num_channels]):
                if isinstance(v, (int, float)):
                    self.slider_values[i] = min(1.0, max(0.0, float(v)))
            for i, v in enumerate(data.get("knobs", [])[: self.num_channels]):
                if isinstance(v, (int, float)):
                    self.knob_values[i] = min(1.0, max(0.0, float(v)))
                    self._knob_known[i] = True
            muted = data.get("input_muted", [])
            for i, v in enumerate(muted[: self.num_channels]):
                self.input_muted[i] = bool(v)
            print("Loaded saved slider/knob positions")
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"Failed to load state: {e}")

    def save_state(self) -> None:
        with self._state_lock:
            try:
                os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
                data = {
                    "version": 1,
                    "sliders": [round(v, 4) for v in self.slider_values],
                    "knobs": [round(v, 4) if k else None
                              for v, k in zip(self.knob_values, self._knob_known)],
                    "input_muted": list(self.input_muted),
                }
                tmp = STATE_PATH + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(data, f)
                os.replace(tmp, STATE_PATH)
            except Exception as e:
                print(f"Failed to save state: {e}")

    def _schedule_state_save(self) -> None:
        """Debounce: write 1s after the last movement."""
        t = self._state_timer
        if t:
            t.cancel()
        self._state_timer = threading.Timer(1.0, self.save_state)
        self._state_timer.daemon = True
        self._state_timer.start()

    def _apply_knob(self, channel_index: int) -> None:
        app_name = self.slider_app[channel_index]
        if not app_name:
            return
        if self._knob_known[channel_index]:
            self.pw.set_input_volume(app_name, self.knob_values[channel_index])
        if self.input_muted[channel_index]:
            self.pw.set_input_mute(app_name, True)

    # --------------------------------------------------------- Binding persistence

    def _restore_bindings(self) -> None:
        self.slider_app_history = self.pw.load_bindings(self.num_channels)
        active_apps = self.pw.get_apps()
        for i, app_list in enumerate(self.slider_app_history):
            for app_name in app_list:
                if app_name in active_apps:
                    print(f"Restoring channel {i} → {app_name}")
                    self.slider_app[i] = app_name
                    self._apply_channel_volume(i)
                    self._apply_knob(i)
                    break
            else:
                if app_list:
                    print(f"Channel {i}: saved apps {app_list} not running, waiting...")
        self._update_led_all()

    def _save_bindings(self) -> None:
        self.pw.save_bindings(self.slider_app_history)

    # ------------------------------------------------------------------- Bind

    def bind_slider_to_app(self, channel_index: int, app_name: str) -> None:
        current = self.slider_app[channel_index]

        if current == app_name:
            print(f"Channel {channel_index} unbound from {app_name}")
            self.slider_app[channel_index] = None
            self.pw.release(app_name)
            self._manual_unbound[channel_index].add(app_name)
            self._update_led_all()
            return

        if not app_name:
            print("Bind failed: no app")
            return

        # Replacing a different app on this channel: stop managing the old one
        # (otherwise the 2 s re-apply loop keeps forcing its volume forever).
        if current:
            self.pw.release(current)

        for i in range(self.num_channels):
            if i == channel_index:
                continue
            if self.slider_app[i] == app_name:
                self.slider_app[i] = None
                self._update_led(i)
            if app_name in self.slider_app_history[i]:
                self.slider_app_history[i].remove(app_name)

        if app_name not in self.slider_app_history[channel_index]:
            self.slider_app_history[channel_index].append(app_name)

        for sup in self._manual_unbound:
            sup.discard(app_name)
        self.slider_app[channel_index] = app_name
        print(f"Channel {channel_index} bound to {app_name}")
        self._apply_channel_volume(channel_index)
        self._apply_knob(channel_index)
        self._save_bindings()
        self._update_led_all()

    # ------------------------------------------------------- Auto-unbind loop

    def _auto_unbind_loop(self) -> None:
        while True:
            try:
                for i, app_name in enumerate(self.slider_app):
                    if app_name and not self.pw.is_app_running(app_name):
                        print(f"Channel {i} auto-unbinding {app_name} (app closed)")
                        self.slider_app[i] = None
                        self.pw.release(app_name)
                        self._update_led(i)
            except Exception as e:
                print(f"Auto-unbind error: {e}")
            time.sleep(2.0)

    # ---------------------------------------------------- Deferred rebind loop

    def _deferred_rebind_loop(self) -> None:
        while True:
            time.sleep(3.0)
            try:
                self._deferred_rebind_once()
            except Exception as e:
                print(f"Deferred rebind error: {e}")

    def _deferred_rebind_once(self) -> None:
        active_apps = self.pw.get_apps()
        for suppressed in self._manual_unbound:
            # forget the suppression once the app has really quit
            for app in [a for a in suppressed if not self.pw.is_app_running(a)]:
                suppressed.discard(app)
        for i, app_list in enumerate(self.slider_app_history):
            if self.slider_app[i] is not None:
                continue
            for app_name in app_list:
                if app_name in self._manual_unbound[i]:
                    continue
                if (app_name in active_apps
                        and app_name not in self.pw.IGNORE_APPS
                        and not app_name.startswith("output_")
                        and not app_name.startswith("input_")
                        and not app_name.startswith("monitor_")):
                    print(f"Deferred rebind: channel {i} → {app_name}")
                    self.slider_app[i] = app_name
                    self._apply_channel_volume(i)
                    self._apply_knob(i)
                    self._update_led(i)
                    self._update_transport_leds()
                    break

    # ------------------------------------------------------------------- Mute

    def toggle_mute(self, channel_index: int) -> None:
        self.slider_muted[channel_index] = not self.slider_muted[channel_index]
        print(f"Channel {channel_index} mute={self.slider_muted[channel_index]}")
        self._apply_channel_volume(channel_index)
        self._update_led_all()

    def toggle_mute_all(self) -> None:
        self._all_muted = not self._all_muted
        print(f"Mute all = {self._all_muted}")
        for i in range(self.num_channels):
            self._apply_channel_volume(i)
        self._update_led_all()

    # ---------------------------------------------------------- Input mute (hold M)

    def toggle_input_mute(self, channel_index: int) -> None:
        """Toggle mic mute for the channel's bound app."""
        self.input_muted[channel_index] = not self.input_muted[channel_index]
        print(f"Channel {channel_index} input mute={self.input_muted[channel_index]}")
        app_name = self.slider_app[channel_index]
        if app_name:
            self.pw.set_input_mute(app_name, self.input_muted[channel_index])
        self._schedule_state_save()
        self._update_led(channel_index)

    def _handle_m_press(self, channel_index: int) -> None:
        if time.time() - self._start_time < 1.0:
            return
        self._m_press_time[channel_index] = time.time()
        threading.Thread(
            target=self._m_long_press_monitor,
            args=(channel_index, self._m_press_time[channel_index]),
            daemon=True,
        ).start()

    def _handle_m_release(self, channel_index: int) -> None:
        press_time = self._m_press_time.pop(channel_index, None)
        if press_time is None:
            return
        if self._m_cleared.pop(channel_index, False):
            # Long press — mute input
            self.toggle_input_mute(channel_index)
        else:
            # Short press — mute output (existing)
            self.toggle_mute(channel_index)

    def _m_long_press_monitor(self, channel_index: int, press_time: float) -> None:
        """Same LED feedback pattern as R long-press."""
        note = self.led_mute_base + channel_index

        # Phase 1: 0–0.5s solid
        while time.time() - press_time < 0.5:
            if self._m_press_time.get(channel_index) != press_time:
                return
            time.sleep(0.05)

        # Phase 2: 0.5–1s slow blink
        while time.time() - press_time < 1.0:
            if self._m_press_time.get(channel_index) != press_time:
                self._update_led(channel_index)
                return
            self._send_led(note, True)
            time.sleep(0.15)
            self._send_led(note, False)
            time.sleep(0.15)

        # Phase 3: 1s+ — go solid, wait for release
        self._m_cleared[channel_index] = True
        self._send_led(note, True)

    # ------------------------------------------------------------------- Solo

    def toggle_solo(self, channel_index: int) -> None:
        if self.slider_soloed[channel_index]:
            self.slider_soloed = [False] * self.num_channels
            self._restore_all_channels()
            print(f"Channel {channel_index} solo cleared")
        else:
            self.slider_soloed = [False] * self.num_channels
            self.slider_soloed[channel_index] = True
            self._apply_solo_state()
            print(f"Channel {channel_index} solo active")
        self._update_led_all()

    # ----------------------------------------------------------------- Slider

    def slider_moved(self, channel_index: int, midi_value: int) -> None:
        self.slider_values[channel_index] = midi_value / 127.0
        self._update_led(channel_index)

    # ------------------------------------------------------------------- Knob

    def knob_moved(self, channel_index: int, midi_value: int) -> None:
        """Knob controls mic/input volume for the bound app."""
        if self.knob_mode == "relative":
            new = decode_relative_knob(
                midi_value, self.knob_values[channel_index],
                self.knob_step, self.knob_max_ticks)
            if new is None:
                return
            self.knob_values[channel_index] = new
        else:
            self.knob_values[channel_index] = midi_value / 127.0
        self._knob_known[channel_index] = True
        self._apply_knob(channel_index)
        self._schedule_state_save()

    # --------------------------------------------------------------- Volume

    def _apply_channel_volume(self, channel_index: int) -> None:
        app_name = self.slider_app[channel_index]
        if not app_name:
            return
        base = self.slider_values[channel_index]
        if self.slider_muted[channel_index] or self._all_muted:
            volume = 0.0
        elif any(self.slider_soloed):
            volume = base if self.slider_soloed[channel_index] else 0.0
        else:
            volume = base
        self.pw.set_volume(app_name, volume)

    def _apply_solo_state(self) -> None:
        for i in range(self.num_channels):
            self._apply_channel_volume(i)

    def _restore_all_channels(self) -> None:
        for i in range(self.num_channels):
            self._apply_channel_volume(i)

    # ------------------------------------------------------------------- LEDs

    def _send_led(self, note: int, state: bool) -> None:
        self.midi_out.send_message([0x90, note, 127 if state else 0])

    def _update_led(self, channel_index: int) -> None:
        self._send_led(self.led_rec_base  + channel_index, self.slider_app[channel_index] is not None)
        self._send_led(self.led_solo_base + channel_index, self.slider_soloed[channel_index])
        self._send_led(self.led_mute_base + channel_index, self.slider_muted[channel_index] or self._all_muted)

    def _update_led_all(self) -> None:
        for i in range(self.num_channels):
            self._update_led(i)
        self._update_transport_leds()

    def _update_transport_leds(self) -> None:
        """
        Light all transport button LEDs if any channel has a bound app.
        Turn them all off if no channels are bound.
        Called on every bind/unbind.
        """
        any_bound = any(app is not None for app in self.slider_app)
        for note in self.transport_led_notes:
            self._send_led(note, any_bound)

    # --------------------------------------------------------------- Transport

    def _run(self, *cmd: str) -> None:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _press_key(self, keycode: int) -> None:
        self._run("ydotool", "key", str(keycode))

    def _dispatch_action(self, action: str) -> None:
        if action == "playerctl_play_pause":
            self._run("playerctl", "play-pause")
        elif action == "playerctl_stop":
            self._run("playerctl", "stop")
        elif action == "playerctl_previous":
            self._run("playerctl", "previous")
        elif action == "playerctl_next":
            self._run("playerctl", "next")
        elif action == "key_left":
            self._press_key(KEY_LEFT)
        elif action == "key_right":
            self._press_key(KEY_RIGHT)
        elif action == "mute_all":
            self.toggle_mute_all()
        elif action == "unassigned":
            pass
        else:
            print(f"Unknown action in profile: {action}")

    # ---------------------------------------------------------------- Polling

    def _poll_midi(self) -> None:
        last_tick = time.time()
        while True:
            while True:
                msg = self.midi_in.get_message()
                if not msg:
                    break
                data, _ = msg
                try:
                    self._handle_midi_message(data)
                except Exception as e:
                    print(f"MIDI handler error: {e}")
            now = time.time()
            if now - last_tick >= 0.016:
                last_tick = now
                try:
                    for i in range(self.num_channels):
                        self._apply_channel_volume(i)
                except Exception as e:
                    print(f"Volume frame error: {e}")
            time.sleep(0.005)  # 5 ms: ~200 wakeups/s instead of ~2000

    # -------------------------------------------------------------- Handler

    def _handle_midi_message(self, data: list[int]) -> None:
        if len(data) != 3:
            return

        status, data1, data2 = data
        msg_type = status & 0xF0

        prev = self._last_value[data1]
        self._last_value[data1] = data2

        # Pitch bend → sliders
        if msg_type == 0xE0 and self.slider_type == "pitchbend":
            ch = status & 0x0F
            if ch < self.num_channels:
                self.slider_values[ch] = (data1 | (data2 << 7)) / 16383.0
                if time.time() - self._start_time > 1.0:
                    self._schedule_state_save()

        elif msg_type == 0x90:
            note = data1
            rec_end  = self.rec_note_base  + self.num_channels - 1
            solo_end = self.solo_note_base + self.num_channels - 1
            mute_end = self.mute_note_base + self.num_channels - 1

            if data2 == 0:
                # Release events
                if self.rec_note_base <= note <= rec_end:
                    self._handle_r_release(note - self.rec_note_base)
                elif self.mute_note_base <= note <= mute_end:
                    self._handle_m_release(note - self.mute_note_base)
                return

            # Press events
            if self.rec_note_base <= note <= rec_end:
                self._handle_r_press(note - self.rec_note_base)
            elif self.solo_note_base <= note <= solo_end:
                self.toggle_solo(note - self.solo_note_base)
            elif self.mute_note_base <= note <= mute_end:
                self._handle_m_press(note - self.mute_note_base)
            elif note in self.note_action:
                self._dispatch_action(self.note_action[note])

        # Control Change → knobs (CC 16-23 in Mackie mode)
        elif msg_type == 0xB0:
            cc = data1
            if 16 <= cc <= 23:
                channel_index = cc - 16
                if channel_index < self.num_channels:
                    self.knob_moved(channel_index, data2)

    def _handle_bind(self, channel_index: int) -> None:
        focused_app = self.pw.get_focused_app()
        if not focused_app:
            focused_app = self.pw.get_best_app()
        if not focused_app:
            print("No app available to bind")
            return
        self.bind_slider_to_app(channel_index, focused_app)

    def _handle_r_press(self, channel_index: int) -> None:
        if time.time() - self._start_time < 1.0:
            return
        self._r_press_time[channel_index] = time.time()
        threading.Thread(
            target=self._long_press_monitor,
            args=(channel_index, self._r_press_time[channel_index]),
            daemon=True,
        ).start()

    def _handle_r_release(self, channel_index: int) -> None:
        press_time = self._r_press_time.pop(channel_index, None)
        if press_time is None:
            return
        if self._r_cleared.pop(channel_index, False):
            note = self.led_rec_base + channel_index
            for _ in range(3):
                self._send_led(note, True)
                time.sleep(0.07)
                self._send_led(note, False)
                time.sleep(0.07)
            self._clear_channel_history(channel_index)
        else:
            self._handle_bind(channel_index)

    def _long_press_monitor(self, channel_index: int, press_time: float) -> None:
        note = self.led_rec_base + channel_index

        while time.time() - press_time < 0.5:
            if self._r_press_time.get(channel_index) != press_time:
                return
            time.sleep(0.05)

        while time.time() - press_time < 1.0:
            if self._r_press_time.get(channel_index) != press_time:
                self._update_led(channel_index)
                return
            self._send_led(note, True)
            time.sleep(0.15)
            self._send_led(note, False)
            time.sleep(0.15)

        self._r_cleared[channel_index] = True
        self._send_led(note, True)

    def _clear_channel_history(self, channel_index: int) -> None:
        app_name = self.slider_app[channel_index]
        old_history = self.slider_app_history[channel_index]
        self.slider_app[channel_index] = None
        self.slider_app_history[channel_index] = []
        # A cleared channel starts fresh; the app's stream itself stays muted
        # until it exits, so nothing goes live by clearing.
        self.input_muted[channel_index] = False
        self._schedule_state_save()
        if app_name:
            self.pw.release(app_name)
        self._save_bindings()
        print(f"Channel {channel_index} history cleared (was: {old_history})")
        self._update_led(channel_index)
