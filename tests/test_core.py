import pytest

from pipemixer.audio.pipewire_controller import PipeWireController
from pipemixer.midi.midi_engine import decode_relative_knob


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

def test_input_mute_is_remembered_and_released(pw):
    pw.last_values = {}
    pw.last_input_values = {}
    pw.last_input_muted = set()
    calls = []
    pw._apply_input_mute = lambda app, muted: calls.append((app, muted))
    pw._apply_volume_by_name = lambda app, vol: None

    pw.set_input_mute("discord", True)
    assert "discord" in pw.last_input_muted

    pw.release("discord")  # unbinding must unmute and forget
    assert "discord" not in pw.last_input_muted
    assert calls == [("discord", True), ("discord", False)]
