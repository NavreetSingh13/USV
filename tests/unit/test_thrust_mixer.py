from usv.control import differential_mix


def test_straight_forward():
    left, right = differential_mix(50.0, 0.0)
    assert left == right == 50.0


def test_turn_right_reduces_left():
    left, right = differential_mix(50.0, 20.0)
    assert left < right


def test_clamped_to_range():
    left, right = differential_mix(100.0, 100.0)
    assert -100.0 <= left <= 100.0
    assert -100.0 <= right <= 100.0
