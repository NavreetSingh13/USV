"""Tests for the screen-Pi config loader and its validation.

The pattern throughout: assert on the *message* as well as the raise, because
these messages are what an operator reads at 06:00 in a raincoat. A validation
error that says "min_width must be >= 480" and one that says why the console
cannot show a map and the telemetry at once are not equally useful, and only
one of them is testable.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from kiosk.config import (
    BINDABLE_BUTTONS,
    MIN_ARM_HOLD_MS,
    MIN_DEBOUNCE_MS,
    MIN_TOUCH_TARGET_PX,
    SCREEN_CONFIG_VERSION,
    ScreenConfig,
    ScreenConfigError,
    load_screen_config,
)

# --------------------------------------------------------------------------- #
# Defaults
# --------------------------------------------------------------------------- #


def test_defaults_are_a_working_kiosk():
    """A missing config file must not be an error. The built-in defaults have
    to be safe on their own, or a fresh install boots into something that can
    arm a boat with one tap."""
    cfg = load_screen_config("does/not/exist.yaml")
    assert cfg.fullscreen is False
    assert cfg.require_two_step_arm is True
    assert cfg.abort_immediate is True
    cfg.validate()  # must not raise


def test_defaults_pass_their_own_validation():
    ScreenConfig().validate()


def test_default_arm_gesture_is_not_a_tap():
    cfg = ScreenConfig()
    assert cfg.arm_hold_ms >= MIN_ARM_HOLD_MS
    assert cfg.button_debounce_ms >= MIN_DEBOUNCE_MS
    assert cfg.touch_target_px >= MIN_TOUCH_TARGET_PX


# --------------------------------------------------------------------------- #
# Button parsing
# --------------------------------------------------------------------------- #


def test_button_map_parses_action_to_gpio():
    cfg = ScreenConfig(gpio_buttons="ABORT=17,HOLD=27,RETURN_HOME=22")
    assert cfg.button_map() == {"ABORT": 17, "HOLD": 27, "RETURN_HOME": 22}


def test_button_map_tolerates_whitespace_and_case():
    cfg = ScreenConfig(gpio_buttons=" abort = 17 , Hold=27 ")
    assert cfg.button_map() == {"ABORT": 17, "HOLD": 27}


def test_empty_button_string_is_a_touch_only_kiosk():
    assert ScreenConfig(gpio_buttons="").button_map() == {}


def test_button_map_rejects_missing_equals():
    with pytest.raises(ScreenConfigError, match="must be ACTION=GPIO"):
        ScreenConfig(gpio_buttons="ABORT17").button_map()


def test_button_map_rejects_unknown_action_and_lists_the_valid_ones():
    with pytest.raises(ScreenConfigError) as exc:
        ScreenConfig(gpio_buttons="LAUNCH=17").button_map()
    message = str(exc.value)
    assert "LAUNCH" in message
    for name in BINDABLE_BUTTONS:
        assert name in message


def test_button_map_rejects_non_integer_gpio():
    with pytest.raises(ScreenConfigError, match="non-integer GPIO"):
        ScreenConfig(gpio_buttons="ABORT=seventeen").button_map()


def test_button_map_rejects_gpio_outside_the_header():
    with pytest.raises(ScreenConfigError, match="not a valid user GPIO"):
        ScreenConfig(gpio_buttons="ABORT=99").button_map()


def test_button_map_rejects_one_pin_bound_twice():
    """Two actions on one pin means one of them silently never fires, and the
    operator finds out which when they reach for ABORT."""
    with pytest.raises(ScreenConfigError, match="more than one button"):
        ScreenConfig(gpio_buttons="ABORT=17,HOLD=17").button_map()


# --------------------------------------------------------------------------- #
# Validation — the safety interlocks
# --------------------------------------------------------------------------- #


def test_abort_cannot_be_made_slow():
    with pytest.raises(ScreenConfigError, match="must stay true"):
        ScreenConfig(abort_immediate=False).validate()


def test_arm_hold_below_the_floor_is_refused():
    with pytest.raises(ScreenConfigError, match="indistinguishable"):
        ScreenConfig(arm_hold_ms=300).validate()


def test_safety_hold_below_the_floor_is_refused():
    with pytest.raises(ScreenConfigError, match="a hold is a tap"):
        ScreenConfig(safety_hold_ms=200).validate()


def test_debounce_below_the_floor_is_refused():
    with pytest.raises(ScreenConfigError, match="ESC PWM"):
        ScreenConfig(button_debounce_ms=5).validate()


def test_touch_target_below_the_floor_is_refused():
    with pytest.raises(ScreenConfigError, match="wet finger"):
        ScreenConfig(touch_target_px=20).validate()


def test_single_tap_arm_with_no_buttons_is_refused():
    """The one genuinely fatal combination: no gesture *and* no physical
    buttons means a single mis-tap arms the thrusters."""
    with pytest.raises(ScreenConfigError, match="would arm the boat"):
        ScreenConfig(require_two_step_arm=False, gpio_buttons="").validate()


def test_single_tap_arm_is_allowed_when_buttons_exist():
    """Without the touch gesture, real buttons are an acceptable alternative —
    a physical button cannot be hit by a sleeve."""
    ScreenConfig(require_two_step_arm=False, gpio_buttons="ABORT=17,HOLD=27").validate()


@pytest.mark.parametrize("pin", [0, 2])
def test_pullup_rejects_reserved_pins(pin):
    """BCM 0 and 2 are HWDW/ID_SD on the 40-pin header. A button on ID_SD
    fights the Pi's own identification pull-up."""
    with pytest.raises(ScreenConfigError, match="reserved"):
        ScreenConfig(gpio_buttons=f"ABORT={pin}").validate()


def test_reserved_pin_is_allowed_when_pullup_is_off():
    """The restriction is a consequence of the pull-up, not a law of nature.
    If someone has genuinely wired it active-high, the check should not fire."""
    ScreenConfig(gpio_buttons="ABORT=0", button_pullup=False).validate()


# --------------------------------------------------------------------------- #
# Validation — bounds
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"min_width": 320}, "480x320"),
        ({"text_scale": 0.1}, "text_scale"),
        ({"text_scale": 9.0}, "text_scale"),
        ({"log_panel_rows": 2}, "log_panel_rows"),
        ({"cursor_hide_ms": -1}, "cursor_hide_ms"),
        ({"arm_countdown_s": -1}, "arm_countdown_s"),
        ({"arm_countdown_s": 99}, "arm_countdown_s"),
        ({"ui_watchdog_s": 0}, "ui_watchdog_s"),
        ({"ui_restart_max": -1}, "ui_restart_max"),
        ({"restart_backoff_s": -1}, "restart_backoff_s"),
        ({"restart_window_s": 0}, "restart_window_s"),
        ({"health_interval_s": 0}, "health_interval_s"),
        ({"storage_warn_free_mb": 0}, "storage_warn_free_mb"),
        ({"link_budget_kbps": 0}, "link_budget_kbps"),
        ({"video_budget_pct": 99}, "no airtime left"),
        ({"telemetry_bytes": 10}, "telemetry_bytes"),
        ({"idle_lock_s": -1}, "idle_lock_s"),
        ({"idle_lock_dim": 0.0}, "near-black"),
        ({"video_max_minutes": 0}, "video_max_minutes"),
        ({"video_max_mb": 1}, "video_max_mb"),
        ({"log_max_mb": 0}, "log_max_mb"),
    ],
)
def test_out_of_range_values_are_refused(kwargs, match):
    with pytest.raises(ScreenConfigError, match=match):
        ScreenConfig(**kwargs).validate()


def test_storage_path_must_be_absolute():
    with pytest.raises(ScreenConfigError, match="absolute path"):
        ScreenConfig(storage_path="./output").validate()


def test_watchdog_longer_than_the_crash_loop_window_is_refused():
    """Otherwise a kiosk that freezes is restarted inside the very window
    that defines what counts as a crash loop, so the budget can never trip."""
    with pytest.raises(ScreenConfigError, match="exceeds"):
        ScreenConfig(ui_watchdog_s=60.0, restart_window_s=30.0).validate()


def test_crit_thresholds_must_sit_under_warn():
    with pytest.raises(ScreenConfigError, match="30 <= warn"):
        ScreenConfig(cpu_temp_warn_c=90.0, cpu_temp_crit_c=80.0).validate()
    with pytest.raises(ScreenConfigError, match="30 <= warn"):
        ScreenConfig(cpu_temp_warn_c=20.0, cpu_temp_crit_c=25.0).validate()


def test_crit_thresholds_must_sit_under_warn_for_storage():
    with pytest.raises(ScreenConfigError, match="storage_crit_free_mb"):
        ScreenConfig(storage_warn_free_mb=1000, storage_crit_free_mb=2000).validate()


def test_crit_thresholds_must_sit_under_warn_for_ram():
    with pytest.raises(ScreenConfigError, match="ram_crit_free_mb"):
        ScreenConfig(ram_warn_free_mb=200, ram_crit_free_mb=400).validate()


def test_pi5_thermal_trip_point_is_inside_the_valid_range():
    """A Pi 5 throttles at 80 C. Defaults must bracket that, or the warning
    can never fire before the hardware starts dropping frames."""
    cfg = ScreenConfig()
    assert cfg.cpu_temp_warn_c < 80.0 < cfg.cpu_temp_crit_c


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #


def test_load_applies_values_from_the_screen_section(tmp_path: Path, write_text):
    path = write_text(
        tmp_path / "screen.yaml",
        f"""
config_version: {SCREEN_CONFIG_VERSION}
screen:
  fullscreen: true
  arm_hold_ms: 2000
  gpio_buttons: "ABORT=17,HOLD=27"
""",
    )
    cfg = load_screen_config(path)
    assert cfg.arm_hold_ms == 2000
    assert cfg.button_map() == {"ABORT": 17, "HOLD": 27}


def test_load_accepts_a_flat_file_with_no_screen_section(tmp_path: Path, write_text):
    """The console's own config is flat, so an operator copying that style
    should not be punished for it."""
    path = write_text(tmp_path / "screen.yaml", "arm_hold_ms: 2000\n")
    assert load_screen_config(path).arm_hold_ms == 2000


def test_unknown_key_is_an_error_with_a_suggestion(tmp_path: Path, write_text):
    """A typo that silently leaves arm_hold_ms at its default looks
    configured and is not. That is the failure this prevents."""
    path = write_text(tmp_path / "screen.yaml", "arm_hold_mss: 2000\n")
    with pytest.raises(ScreenConfigError) as exc:
        load_screen_config(path)
    assert "unknown config key" in str(exc.value)
    assert "arm_hold_ms" in str(exc.value)


def test_unknown_config_version_is_refused(tmp_path: Path, write_text):
    path = write_text(tmp_path / "screen.yaml", "config_version: 99\n")
    with pytest.raises(ScreenConfigError, match="unsupported config_version"):
        load_screen_config(path)


def test_malformed_yaml_is_refused(tmp_path: Path, write_text):
    path = write_text(tmp_path / "screen.yaml", "screen: [unclosed\n")
    with pytest.raises(ScreenConfigError, match="malformed YAML"):
        load_screen_config(path)


def test_non_mapping_root_is_refused(tmp_path: Path, write_text):
    path = write_text(tmp_path / "screen.yaml", "- just\n- a list\n")
    with pytest.raises(ScreenConfigError, match="must be a mapping"):
        load_screen_config(path)


def test_wrong_type_is_refused_naming_the_field(tmp_path: Path, write_text):
    path = write_text(tmp_path / "screen.yaml", "arm_hold_ms: not-a-number\n")
    with pytest.raises(ScreenConfigError, match="arm_hold_ms"):
        load_screen_config(path)


def test_boolean_strings_are_parsed_strictly(tmp_path: Path, write_text):
    """`no` must become False. Being lax here would let a safety interlock be
    switched off by a well-meaning edit.

    Buttons are bound because turning the arm gesture *off* with no physical
    buttons is refused separately — that check is doing its job, and this test
    is about the boolean, not the combination.
    """
    path = write_text(
        tmp_path / "screen.yaml",
        "require_two_step_arm: 'no'\nshow_log_panel: 'yes'\ngpio_buttons: 'ABORT=17'\n",
    )
    cfg = load_screen_config(path)
    assert cfg.require_two_step_arm is False
    assert cfg.show_log_panel is True


def test_garbage_boolean_is_refused_rather_than_guessed(tmp_path: Path, write_text):
    path = write_text(tmp_path / "screen.yaml", "require_two_step_arm: perhaps\n")
    with pytest.raises(ScreenConfigError, match="require_two_step_arm"):
        load_screen_config(path)


def test_a_bool_is_not_accepted_as_a_number(tmp_path: Path, write_text):
    """`arm_hold_ms: true` is 1 ms of hold, which is a tap, and it is a
    perfectly plausible typo in a YAML file."""
    path = write_text(tmp_path / "screen.yaml", "arm_hold_ms: true\n")
    with pytest.raises(ScreenConfigError, match="arm_hold_ms"):
        load_screen_config(path)


def test_load_onto_an_existing_base_keeps_unset_fields(tmp_path: Path, write_text):
    """The systemd unit and the CLI both layer overrides; a base config that
    lost its other settings would be a nasty surprise."""
    base = ScreenConfig(log_panel_rows=12, min_width=1024)
    path = write_text(tmp_path / "screen.yaml", "arm_hold_ms: 2000\n")
    cfg = load_screen_config(path, base=base)
    assert cfg.log_panel_rows == 12
    assert cfg.min_width == 1024
    assert cfg.arm_hold_ms == 2000


def test_loaded_config_is_validated_not_just_parsed(tmp_path: Path, write_text):
    path = write_text(tmp_path / "screen.yaml", "arm_hold_ms: 10\n")
    with pytest.raises(ScreenConfigError, match="indistinguishable"):
        load_screen_config(path)
