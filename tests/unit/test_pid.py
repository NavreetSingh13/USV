import pytest

from usv.control import PIDController


def test_pid_zero_error_zero_output():
    pid = PIDController(kp=1.0, ki=0.0, kd=0.0)
    assert pid.update(0.0, dt=0.1) == 0.0


def test_pid_proportional_response():
    pid = PIDController(kp=2.0, ki=0.0, kd=0.0)
    assert pid.update(5.0, dt=0.1) == pytest.approx(10.0)


def test_pid_output_clamped():
    pid = PIDController(kp=100.0, ki=0.0, kd=0.0, output_min=-100, output_max=100)
    assert pid.update(1000.0, dt=0.1) == 100.0


def test_pid_rejects_nonpositive_dt():
    pid = PIDController(kp=1.0, ki=0.0, kd=0.0)
    with pytest.raises(ValueError):
        pid.update(1.0, dt=0.0)


def test_pid_integral_windup_limited():
    pid = PIDController(kp=0.0, ki=1.0, kd=0.0, integral_limit=5.0, output_max=1000)
    for _ in range(100):
        pid.update(10.0, dt=1.0)
    assert pid._integral <= 5.0
