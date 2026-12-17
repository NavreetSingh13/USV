"""Home position acquisition.

Collects multiple GNSS samples and computes a stable, validated home
position. Home is NOT taken from the first random GNSS packet — it requires
a valid fix, minimum satellites, maximum HDOP, a minimum sample count, and
position stability (std dev) thresholds.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from usv.config.schema import HomeAcquisitionConfig
from usv.gis.coords import haversine_m
from usv.hal.interfaces import GNSSInterface
from usv.models import FixQuality, HomePosition


@dataclass
class HomeAcquisitionResult:
    home: HomePosition | None
    samples_collected: int
    duration_s: float
    reason: str


class HomeAcquisitor:
    def __init__(
        self,
        gnss: GNSSInterface,
        config: HomeAcquisitionConfig,
    ):
        self._gnss = gnss
        self._config = config
        self._samples: list[tuple[float, float, float]] = []  # (lat, lon, alt)

    def reset(self) -> None:
        self._samples.clear()

    def _fix_ok(self, rec) -> bool:
        quality = FixQuality.from_nmea(rec.fix_quality)
        if quality == FixQuality.NO_FIX:
            return False
        if rec.fix_quality < self._config.min_fix_quality:
            return False
        if rec.num_sats < self._config.min_satellites:
            return False
        return not (rec.hdop > self._config.max_hdop)

    def acquire(self, max_duration_s: float | None = None) -> HomeAcquisitionResult:
        self.reset()
        max_dur = max_duration_s or self._config.max_duration_s
        start = time.monotonic()
        interval = self._config.sample_interval_s
        next_sample = start

        while time.monotonic() - start < max_dur:
            now = time.monotonic()
            if now >= next_sample:
                rec = self._gnss.read()
                if rec is not None and self._fix_ok(rec):
                    self._samples.append((rec.lat, rec.lon, rec.alt_m))
                next_sample = now + interval

            if len(self._samples) >= self._config.min_samples:
                break

            time.sleep(0.01)

        duration = time.monotonic() - start

        if len(self._samples) < self._config.min_samples:
            return HomeAcquisitionResult(
                home=None,
                samples_collected=len(self._samples),
                duration_s=duration,
                reason=(
                    f"collected {len(self._samples)}/{self._config.min_samples} "
                    f"samples within {max_dur:.1f}s"
                ),
            )

        mean_lat = sum(s[0] for s in self._samples) / len(self._samples)
        mean_lon = sum(s[1] for s in self._samples) / len(self._samples)
        mean_alt = sum(s[2] for s in self._samples) / len(self._samples)

        std_sum = 0.0
        for lat, lon, _ in self._samples:
            d = haversine_m(mean_lat, mean_lon, lat, lon)
            std_sum += d * d
        std_dev = math.sqrt(std_sum / len(self._samples)) if std_sum else 0.0

        if std_dev > self._config.max_std_dev_m:
            return HomeAcquisitionResult(
                home=None,
                samples_collected=len(self._samples),
                duration_s=duration,
                reason=f"position std dev {std_dev:.2f}m exceeds {self._config.max_std_dev_m}m",
            )

        home = HomePosition(
            latitude=mean_lat,
            longitude=mean_lon,
            altitude_m=mean_alt,
            num_samples=len(self._samples),
            std_dev_m=std_dev,
            valid=True,
        )
        return HomeAcquisitionResult(
            home=home,
            samples_collected=len(self._samples),
            duration_s=duration,
            reason="stable home position acquired",
        )
