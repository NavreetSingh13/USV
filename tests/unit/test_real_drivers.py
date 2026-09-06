"""Unit tests for the real HAL drivers, using injected fakes (no hardware).

Validates parsing, staleness gates, sensor-failure behavior, PWM pulse
mapping through the drivers, E-stop debounce, and the INA226 calibration
plumbing — everything that must hold before the drivers are pointed at real
ports on a Raspberry Pi.
"""

from tests.unit.hal_fakes import (
    FakeClock,
    FakeDigitalInput,
    FakeI2CBus,
    FakePwm,
    FakeSerialPort,
)
from usv.config.schema import (
    BatteryConfig,
    CompassConfig,
    EchoSounderConfig,
    EStopConfig,
    GNSSConfig,
    ThrusterConfig,
)
from usv.hal import ina226
from usv.hal.real.gpio_estop import GPIOToggleEStop
from usv.hal.real.ina226_battery import INA226Battery
from usv.hal.real.nmea_compass import NMEACompass
from usv.hal.real.nmea_echo import NMEACompatibleEchoSounder
from usv.hal.real.nmea_gnss import NMEAGNSS
from usv.hal.real.servo_pwm_thrusters import ServoPWMThrusters
from usv.models import DepthRecord, GNSSRecord


def _checksum(body: str) -> str:
    c = 0
    for ch in body:
        c ^= ord(ch)
    return f"{c:02X}"


def _line(sentence_type: str, data: str) -> str:
    body = f"GP{sentence_type},{data}"
    return f"${body}*{_checksum(body)}"


def _sent(sentence_type: str, data: str) -> bytes:
    """A complete NMEA frame with CRLF, ready to be fed to a driver."""
    return (_line(sentence_type, data) + "\r\n").encode("ascii")


GGA = "092750.000,5321.6802,N,00630.3372,W,1,8,1.03,61.7,M,55.2,M,,"
RMC = "092750.000,A,5321.6802,N,00630.3372,W,2.5,120.3,180622,,,A"


# --------------------------------------------------------------------------- #
# GNSS
# --------------------------------------------------------------------------- #
def test_nmea_gnss_parses_and_merges_sentences():
    clock = FakeClock()
    dev = NMEAGNSS(GNSSConfig(), FakeSerialPort(), now_fn=clock.time)
    dev.handle_bytes(_sent("GGA", GGA))
    dev.handle_bytes(_sent("RMC", RMC))

    rec = dev.read()
    assert isinstance(rec, GNSSRecord)
    assert rec.lat == 53.0 + 21.6802 / 60.0
    assert rec.lon == -(6.0 + 30.3372 / 60.0)
    assert rec.num_sats == 8
    assert rec.speed_mps == 2.5 * 0.514444
    assert dev.is_healthy()


def test_nmea_gnss_goes_stale_beyond_max_fix_age():
    clock = FakeClock()
    dev = NMEAGNSS(GNSSConfig(), FakeSerialPort(), now_fn=clock.time)
    dev.handle_bytes(_sent("GGA", GGA))
    assert dev.read() is not None

    clock.advance(2.0)
    assert dev.read() is not None  # 2s < 3s max_fix_age_s
    clock.advance(2.0)
    assert dev.read() is None
    assert not dev.is_healthy()


def test_nmea_gnss_rejects_poor_fix():
    dev = NMEAGNSS(GNSSConfig(), FakeSerialPort(), now_fn=FakeClock().time)
    poor = GGA.replace(",1,8,1.03,", ",0,3,9.99,")
    dev.handle_bytes(_sent("GGA", poor))
    assert dev.read() is None
    assert not dev.is_healthy()


def test_nmea_gnss_rejects_few_satellites():
    dev = NMEAGNSS(GNSSConfig(), FakeSerialPort(), now_fn=FakeClock().time)
    low = GGA.replace(",1,8,1.03,", ",1,3,1.00,")
    dev.handle_bytes(_sent("GGA", low))
    assert dev.read() is None


# --------------------------------------------------------------------------- #
# Echo sounder
# --------------------------------------------------------------------------- #
def test_echo_dpt_depth_read():
    clock = FakeClock()
    dev = NMEACompatibleEchoSounder(
        EchoSounderConfig(), FakeSerialPort(), now_fn=clock.time
    )
    dev.handle_bytes(_sent("DPT", "3.57,0.1,20.0"))
    rec = dev.read()
    assert isinstance(rec, DepthRecord)
    assert rec.depth_m == 3.57
    assert rec.lat == 0.0  # stamped by executor with the loop GNSS fix
    assert dev.is_healthy()


def test_echo_protocol_nmea_dbt_ignores_dpt():
    cfg = EchoSounderConfig(protocol="nmea_dbt")
    dev = NMEACompatibleEchoSounder(cfg, FakeSerialPort(), now_fn=FakeClock().time)
    dev.handle_bytes(_sent("DPT", "3.57,0.1,20.0"))
    assert dev.read() is None
    dev.handle_bytes(_sent("DBT", "5.0,f,1.5,M,0.8,F"))
    assert dev.read().depth_m == 1.5


def test_echo_staleness_after_max_sample_age():
    clock = FakeClock()
    dev = NMEACompatibleEchoSounder(
        EchoSounderConfig(), FakeSerialPort(), now_fn=clock.time
    )
    dev.handle_bytes(_sent("DPT", "3.57,0.1,20.0"))
    clock.advance(1.0)
    assert dev.read() is not None
    clock.advance(2.0)
    assert dev.read() is None


def test_echo_rejects_negative_depth():
    dev = NMEACompatibleEchoSounder(
        EchoSounderConfig(), FakeSerialPort(), now_fn=FakeClock().time
    )
    dev.handle_bytes(_sent("DPT", "-1.0,0.0,20.0"))
    assert dev.read() is None


# --------------------------------------------------------------------------- #
# Compass
# --------------------------------------------------------------------------- #
def test_compass_hdt_and_hdg():
    clock = FakeClock()
    dev = NMEACompass(CompassConfig(), FakeSerialPort(), now_fn=clock.time)
    dev.handle_bytes(_sent("HDT", "95.2,T"))
    assert dev.read_heading_deg() == 95.2
    dev.handle_bytes(_sent("HDG", "350.0"))
    assert dev.read_heading_deg() == 350.0
    assert dev.is_healthy()


def test_compass_stale_heading_is_none():
    clock = FakeClock()
    dev = NMEACompass(CompassConfig(), FakeSerialPort(), now_fn=clock.time)
    dev.handle_bytes(_sent("HDT", "95.2,T"))
    clock.advance(2.0)  # > max_age_s 1.0
    assert dev.read_heading_deg() is None


# --------------------------------------------------------------------------- #
# Battery (INA226)
# --------------------------------------------------------------------------- #
def _battery(fake: FakeI2CBus, config: BatteryConfig | None = None):
    clock = FakeClock()
    dev = INA226Battery(
        config or BatteryConfig(),
        fake,
        now_fn=lambda: f"t={clock.time():.3f}",
    )
    return dev


def test_ina226_calibration_and_scaling():
    bus = FakeI2CBus()
    bus.registers[ina226.REG_DEVICE_ID] = 0x8927
    bus.registers[ina226.REG_BUS_VOLTAGE] = 16000  # 20.0 V
    bus.registers[ina226.REG_CURRENT] = 256
    bus.registers[ina226.REG_POWER] = 100

    dev = _battery(bus)
    lsb = ina226.current_lsb_a(60.0)

    assert dev.read_voltage() == 20.0
    assert dev.read_current() == 256 * lsb
    assert dev.read_power() == 100 * 25 * lsb
    assert dev.is_healthy()

    # Calibration register must have been written with the configured shunt.
    written_cal = [w for w in bus.writes if w[1] == ina226.REG_CALIBRATION]
    assert written_cal, "calibration register was never written"
    assert written_cal[0][2] == ina226.calibration_word(lsb, 0.002)


def test_ina226_percent_from_voltage():
    bus = FakeI2CBus()
    bus.registers[ina226.REG_DEVICE_ID] = 0x8927
    bus.registers[ina226.REG_BUS_VOLTAGE] = 16000  # 20.0 V
    dev = _battery(bus)
    assert dev.read_percent() == (20.0 - 18.0) / (25.2 - 18.0) * 100.0


def test_ina226_wrong_device_id_marks_unhealthy():
    bus = FakeI2CBus()
    bus.registers[ina226.REG_DEVICE_ID] = 0x1234
    dev = _battery(bus)
    dev.read_voltage()
    assert not dev.is_healthy()


def test_ina226_io_failure_returns_zero_and_unhealthy():
    bus = FakeI2CBus()
    bus.registers[ina226.REG_DEVICE_ID] = 0x8927
    dev = _battery(bus)
    assert dev.read_voltage() == 0.0  # calibrates cleanly (no register data)
    bus.fail_next_read = True
    assert dev.read_voltage() == 0.0
    assert not dev.is_healthy()


# --------------------------------------------------------------------------- #
# Thrusters
# --------------------------------------------------------------------------- #
def test_servo_pwm_pulse_mapping():
    clock = FakeClock()
    left, right = FakePwm(), FakePwm()
    cfg = ThrusterConfig(min_pulse_us=1100, neutral_pulse_us=1500, max_pulse_us=1900)
    dev = ServoPWMThrusters(cfg, left, right, now_fn=clock.time)
    dev.enable()
    dev.set_thrust(50.0, -25.0)
    assert left.last_pulse_us == 1700
    assert right.last_pulse_us == 1400
    assert dev.last_left == 50.0
    assert dev.last_right == -25.0


def test_servo_pwm_invert_flips_channel():
    clock = FakeClock()
    left, right = FakePwm(), FakePwm()
    cfg = ThrusterConfig(motor_invert_left=True)
    dev = ServoPWMThrusters(cfg, left, right, now_fn=clock.time)
    dev.enable()
    dev.set_thrust(100.0, 100.0)
    assert left.last_pulse_us == cfg.min_pulse_us  # mirrored
    assert right.last_pulse_us == cfg.max_pulse_us


def test_servo_pwm_ignores_thrust_when_disabled():
    clock = FakeClock()
    left, right = FakePwm(), FakePwm()
    dev = ServoPWMThrusters(ThrusterConfig(), left, right, now_fn=clock.time)
    dev.set_thrust(80.0, 80.0)
    assert dev.last_left == 0.0
    assert dev.last_right == 0.0
    assert left.pulses_us == []
    dev.disable()
    assert dev.last_left == 0.0


def test_servo_pwm_watchdog_neutralizes_on_timeout():
    clock = FakeClock()
    left, right = FakePwm(), FakePwm()
    cfg = ThrusterConfig(command_timeout_s=0.5)
    dev = ServoPWMThrusters(cfg, left, right, now_fn=clock.time)
    dev.enable()
    dev.set_thrust(100.0, -100.0)
    assert right.last_pulse_us == cfg.min_pulse_us

    clock.advance(1.0)  # silent for longer than 0.5s
    dev._maybe_neutralize(clock.time() - 0.0)
    assert left.last_pulse_us == cfg.neutral_pulse_us
    assert right.last_pulse_us == cfg.neutral_pulse_us
    assert dev.last_left == 0.0
    assert not dev.is_healthy()


# --------------------------------------------------------------------------- #
# E-stop
# --------------------------------------------------------------------------- #
def test_estop_active_low_with_debounce():
    clock = FakeClock()
    pin = FakeDigitalInput(value=True)  # electrical high = released
    estop = GPIOToggleEStop(
        pin, EStopConfig(active_low=True, debounce_s=0.05), now_fn=clock.time
    )
    assert not estop.is_triggered()

    pin.value = False  # switch pressed -> electrical low
    assert not estop.is_triggered()  # still within debounce window
    clock.advance(0.06)
    assert estop.is_triggered()


def test_estop_bounce_resets_debounce():
    clock = FakeClock()
    pin = FakeDigitalInput(value=True)
    estop = GPIOToggleEStop(
        pin, EStopConfig(active_low=True, debounce_s=0.05), now_fn=clock.time
    )
    pin.value = False
    estop.is_triggered()
    pin.value = True  # bounce back before debounce elapses
    assert not estop.is_triggered()
    clock.advance(0.06)
    assert not estop.is_triggered()  # released level latched, not triggered


def test_estop_active_high():
    clock = FakeClock()
    pin = FakeDigitalInput(value=True)
    estop = GPIOToggleEStop(
        pin, EStopConfig(active_low=False, debounce_s=0.0), now_fn=clock.time
    )
    assert estop.is_triggered()
