import json

import pytest

from pipemixer.audio.pipewire_controller import PipeWireController
from pipemixer.midi import midi_engine
from pipemixer.midi.midi_engine import MidiEngine, decode_relative_knob, find_port_index


@pytest.fixture
def pw():
    # _score_match / _best_match are pure: skip __init__ (which starts threads)
    return PipeWireController.__new__(PipeWireController)


# ── name matching ────────────────────────────────────────────────────────────

def test_exact_match(pw):
    assert pw._score_match("firefox", "firefox") == 100


def test_exe_suffix_and_underscores_ignored(pw):
    assert pw._score_match("heat signature", "Heat_Signature.exe") == 100


def test_digit_suffix_is_a_different_app(pw):
    assert pw._score_match("balatro", "balatro2") == 0


def test_prefix_with_text_does_not_crash(pw):
    # regression: `re` was never imported at module level
    assert isinstance(pw._score_match("firefox", "firefox developer edition"), int)


def test_unrelated_names_score_low(pw):
    assert pw._score_match("spotify", "discord") < pw.MATCH_THRESHOLD


# ── knob decoding ────────────────────────────────────────────────────────────

STEP = 0.008


def test_clockwise_tick_increases():
    assert decode_relative_knob(1, 0.5, STEP) == pytest.approx(0.508)


def test_counter_clockwise_tick_decreases():
    assert decode_relative_knob(65, 0.5, STEP) == pytest.approx(0.492)


def test_fast_turn_is_multiple_ticks():
    assert decode_relative_knob(2, 0.5, STEP) == pytest.approx(0.516)
    assert decode_relative_knob(66, 0.5, STEP) == pytest.approx(0.484)


def test_clamps_at_both_ends():
    assert decode_relative_knob(1, 1.0, STEP) == 1.0
    assert decode_relative_knob(65, 0.0, STEP) == 0.0


def test_end_stop_signals_resync():
    assert decode_relative_knob(63, 0.3, STEP) == 1.0
    assert decode_relative_knob(127, 0.7, STEP) == 0.0


def test_other_large_values_ignored():
    assert decode_relative_knob(20, 0.5, STEP) is None
    assert decode_relative_knob(0, 0.5, STEP) is None


# ── mic mute bookkeeping ─────────────────────────────────────────────────────

def test_release_never_unmutes_the_mic(pw):
    pw.last_values = {}
    pw.last_input_values = {}
    pw.last_input_muted = set()
    calls = []
    pw._apply_input_mute = lambda app, muted: calls.append((app, muted))
    pw._apply_volume_by_name = lambda app, vol: None

    pw.set_input_mute("discord", True)
    assert "discord" in pw.last_input_muted

    pw.release("discord")  # unbinding must stop managing, but never unmute
    assert "discord" not in pw.last_input_muted
    assert calls == [("discord", True)]


# ── MIDI port selection ──────────────────────────────────────────────────────

def test_find_port_matches_by_name():
    ports = ["Midi Through:Midi Through Port-0 14:0", "nanoKONTROL2:nanoKONTROL2 _ CTRL 16:0"]
    assert find_port_index(ports, "nanoKONTROL") == 1


def test_find_port_never_falls_back_to_another_device():
    assert find_port_index(["Midi Through:Midi Through Port-0 14:0"], "nanoKONTROL") is None
    assert find_port_index([], "nanoKONTROL") is None


# ── state file compatibility ─────────────────────────────────────────────────

def _bare_engine(n=8):
    e = MidiEngine.__new__(MidiEngine)
    e.num_channels = n
    e.slider_values = [0.0] * n
    e.knob_values = [0.5] * n
    e._knob_known = [False] * n
    e.input_muted = [False] * n
    return e


@pytest.mark.parametrize("extra", [{}, {"version": 1}])
def test_state_loads_with_or_without_version(tmp_path, monkeypatch, extra):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({**extra, "sliders": [0.25] + [0.0] * 7,
                                "knobs": [0.75] + [None] * 7,
                                "input_muted": [True] + [False] * 7}))
    monkeypatch.setattr(midi_engine, "STATE_PATH", str(path))
    e = _bare_engine()
    e._load_state()
    assert e.slider_values[0] == 0.25
    assert e.knob_values[0] == 0.75 and e._knob_known[0]
    assert e.input_muted[0] is True


# ── binding over an occupied channel ─────────────────────────────────────────

def test_binding_a_new_app_releases_the_old_one():
    e = MidiEngine.__new__(MidiEngine)
    e.num_channels = 2
    e.slider_app = ["spotify", None]
    e.slider_app_history = [["spotify"], []]
    e._manual_unbound = [set(), set()]
    released = []

    class FakePW:
        def release(self, app):
            released.append(app)

    e.pw = FakePW()
    e._update_led = e._update_led_all = e._apply_channel_volume = lambda *a: None
    e._apply_knob = e._save_bindings = lambda *a: None

    e.bind_slider_to_app(0, "firefox")
    assert released == ["spotify"]
    assert e.slider_app[0] == "firefox"
