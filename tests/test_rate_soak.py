import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "radio"))

import rate_soak as R

CHUNK = 1 << 15


class FakeRadio:
    """Chunks at `rate` in real time; dies after `dies_after` s (then won't reopen if `dead`)."""

    def __init__(self, rate, dies_after=None, dead=None):
        self.rate, self.t0, self.dies_after, self.dead = rate, time.time(), dies_after, dead
        if dead is not None and dead.is_set():
            raise OSError("iqstream connection closed")
        self.next = self.t0

    def read(self):
        if self.dies_after is not None and time.time() - self.t0 > self.dies_after:
            if self.dead is not None:
                self.dead.set()
            raise OSError("no samples from iqstream for 10 s")
        self.next += CHUNK / self.rate
        time.sleep(max(0.0, self.next - time.time()))
        return np.zeros(2 * CHUNK, np.int16)

    def close(self):
        pass


def test_a_steady_radio_holds_every_rate(tmp_path):
    soak = R.Soak(lambda rate: FakeRadio(rate), tmp_path, each_s=3, rest_s=0, log=lambda t: None)
    results = soak.run([0.5, 1.0], threading.Event())
    soak.close()
    assert [r["msps"] for r in results] == [0.5, 1.0]
    for r in results:
        pct, word = R.verdict_of(r)
        assert word == "OK" and pct == pytest.approx(100, abs=3)
    text = R.summary(results, ["head"])
    assert "every rate held, up to 1 MSPS" in text
    assert (tmp_path / "seconds.csv").read_text().count("\n") >= 5


def test_a_radio_that_dies_for_good_is_called_hung_and_the_soak_stops(tmp_path):
    dead = threading.Event()
    soak = R.Soak(lambda rate: FakeRadio(rate, dies_after=1.0, dead=dead), tmp_path,
                  each_s=20, rest_s=0, hang_s=2, log=lambda t: None)
    t0 = time.time()
    results = soak.run([1.0, 2.0], threading.Event())
    soak.close()
    assert time.time() - t0 < 15
    assert len(results) == 1 and results[0]["hung"]             # no SSH: no reboot, so it stops there
    assert R.verdict_of(results[0])[1] == "HUNG"
    assert (tmp_path / "hang_1.txt").exists()
    assert "trouble from 1 MSPS (hung)" in R.summary(results, ["head"])


def test_a_drop_that_recovers_counts_as_drops_not_a_hang(tmp_path):
    opens = []

    def make(rate):
        opens.append(rate)
        return FakeRadio(rate, dies_after=1.0 if len(opens) == 1 else None)

    soak = R.Soak(make, tmp_path, each_s=4, rest_s=0, hang_s=10, log=lambda t: None)
    (r,) = soak.run([1.0], threading.Event())
    soak.close()
    assert not r["hung"] and r["errors"] == 1 and r["opens"] == 2
    assert R.verdict_of(r)[1] == "DROPS"


def test_board_readings_parse():
    text = ("ad9361 41250\nxadc 2650 -2219 123.040771484\nup 1234.56\nload 0.87\niq S\n")
    got = R.parse_board(text)
    assert got["ad9361_c"] == pytest.approx(41.25)
    assert got["fpga_c"] == pytest.approx((2650 - 2219) * 123.040771484 / 1000)
    assert got["up"] == pytest.approx(1234.56) and got["load"] == pytest.approx(0.87)
    assert got["iq"] == "S"
    assert R.parse_board("") == {}
