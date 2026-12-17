"""Tests for argument parsing and the ``--hardware-test`` self-test mode."""

from main import main


def test_hardware_test_simulated_returns_zero():
    result = main(
        [
            "--simulate",
            "--hardware-test",
            "--config",
            "config/default.yaml",
        ]
    )
    assert result == 0


def test_hardware_test_flag_is_parsed():
    from usv.cli import parse_args

    args = parse_args(["--hardware-test"])
    assert args.hardware_test is True
    args2 = parse_args([])
    assert args2.hardware_test is False
