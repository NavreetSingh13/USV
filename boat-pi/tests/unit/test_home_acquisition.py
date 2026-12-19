from usv.config.schema import HomeAcquisitionConfig
from usv.hal.simulated import SimGNSS, SimulatedHardware
from usv.navigation.home_acquisition import HomeAcquisitor


def _cfg(**overrides):
    defaults = {
        "min_samples": 5,
        "max_duration_s": 30.0,
        "max_std_dev_m": 5.0,
        "min_satellites": 4,
        "max_hdop": 3.0,
        "sample_interval_s": 0.0,
        "min_fix_quality": 1,
    }
    defaults.update(overrides)
    return HomeAcquisitionConfig(**defaults)


def test_acquires_stable_home():
    hw = SimulatedHardware(seed=1)
    gnss = SimGNSS(hw)
    acq = HomeAcquisitor(gnss, _cfg())
    result = acq.acquire(max_duration_s=5.0)
    assert result.home is not None
    assert result.home.valid
    assert result.home.num_samples >= 5
    assert result.home.std_dev_m <= 5.0


def test_acquire_fails_on_gnss_fault():
    hw = SimulatedHardware(seed=2)
    hw.inject_gnss_fault = True
    gnss = SimGNSS(hw)
    acq = HomeAcquisitor(gnss, _cfg())
    result = acq.acquire(max_duration_s=1.0)
    assert result.home is None


def test_acquire_fails_with_too_few_samples_soon():
    hw = SimulatedHardware(seed=3)
    gnss = SimGNSS(hw)
    acq = HomeAcquisitor(
        gnss,
        _cfg(min_samples=50, sample_interval_s=0.02),
    )
    # Small max_duration -> can't gather 50 samples
    result = acq.acquire(max_duration_s=0.5)
    assert result.home is None
    assert result.samples_collected < 50


def test_acquire_rejects_high_std_dev():
    import time

    hw = SimulatedHardware(seed=4)
    gnss = SimGNSS(hw)

    class DriftyGNSS:
        def read(self):
            # Return positions far apart each sample to drive std dev up
            rec = gnss.read()
            rec.lat = 37.0 + (time.monotonic() % 1.0) * 0.01
            rec.lon = -122.0 + (time.monotonic() % 1.0) * 0.01
            return rec

        def is_healthy(self):
            return True

    acq = HomeAcquisitor(DriftyGNSS(), _cfg(max_std_dev_m=0.001))
    result = acq.acquire(max_duration_s=3.0)
    assert result.home is None
    assert "std dev" in result.reason


def test_fix_quality_filter():
    hw = SimulatedHardware(seed=5)
    gnss = SimGNSS(hw)
    acq = HomeAcquisitor(gnss, _cfg(min_fix_quality=10))
    result = acq.acquire(max_duration_s=2.0)
    assert result.home is None


def test_num_sats_filter():
    hw = SimulatedHardware(seed=6)
    gnss = SimGNSS(hw)
    acq = HomeAcquisitor(gnss, _cfg(min_satellites=99))
    result = acq.acquire(max_duration_s=2.0)
    assert result.home is None
