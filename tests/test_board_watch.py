import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "radio"))

import board_watch as B

STATUS = """up 4321.50
load 0.42
mem 401234
ad9361 39500
xadc 2650 -2219 123.040771484
rxbuf 1
eth eth0 1 1000 3 0 2 5
iiod 812
iq 900 D
--dmesg
[ 10.0] macb e000b000.ethernet eth0: link up (1000/Full)
[ 20.0] something else
"""


def test_status_parses():
    s, dmesg = B.parse_status(STATUS)
    assert s["up"] == pytest.approx(4321.5) and s["load"] == pytest.approx(0.42) and s["mem"] == 401234
    assert s["ad9361_c"] == pytest.approx(39.5)
    assert s["fpga_c"] == pytest.approx((2650 - 2219) * 123.040771484 / 1000)
    assert s["rxbuf"] == "1" and s["iiod"] is True and s["iq"] == [("900", "D")]
    assert s["eth"]["eth0"] == dict(carrier=1, speed=1000, flaps=3, rx_errors=0, tx_errors=2, rx_dropped=5)
    assert dmesg[-1].endswith("something else") and len(dmesg) == 2
    empty, none = B.parse_status("")
    assert "up" not in empty and none == []


def test_new_kernel_lines_are_only_the_ones_after_the_last_snapshot():
    a = ["[1] a", "[2] b", "[3] c"]
    assert B.new_lines(a, a) == []
    assert B.new_lines(a, ["[2] b", "[3] c", "[4] d", "[5] e"]) == ["[4] d", "[5] e"]
    assert B.new_lines(a, ["[0.1] booted"]) == ["[0.1] booted"]       # rebooted: all new


class FakeShell:
    def __init__(self, texts):
        self.texts = list(texts)

    def text(self, cmd, timeout=60):
        return self.texts.pop(0) if self.texts else ""


def test_polls_catch_a_reboot_a_stuck_iqstream_and_new_kernel_messages(tmp_path):
    later = STATUS.replace("up 4321.50", "up 12.0") + "[ 30.0] axi-dmac: timeout\n"
    events = []
    w = B.Watch("192.0.2.1", tmp_path, FakeShell([STATUS, later, ""]), log=events.append)
    for _ in range(3):
        w.poll_board()
    st = w.st
    assert st["reboots"] == 1 and st["iq_stuck"] == 2 and st["dmesg_new"] == 1
    assert st["poll_fail"] == 1 and st["ssh_outages"] == 1
    assert any("REBOOTED" in e for e in events) and any("STUCK" in e for e in events)
    assert "axi-dmac" in (tmp_path / "dmesg.log").read_text()
    pings = dict(sent=10, lost=0, rtts=[0.3] * 10, outages=[], link_drops=0, addr_lost=0,
                 flaps0=None, flaps=None, err0=None, err=None)
    text = B.summary(["head"], 30, st, pings)
    assert "rebooted by itself 1 time(s): power" in text and "state D" in text


def test_a_clean_idle_watch_says_to_rerun_it_next_to_a_stream():
    st = dict(reboots=0, board_eth_drops=0, iq_stuck=0, iiod_fail=0, iq_seen=0, rxbuf_orphan=0, dmesg_new=0)
    p = dict(link_drops=0, flaps=None, flaps0=None, addr_lost=0, outages=[])
    (v,) = B.verdict(st, p)
    assert "stayed up" in v and "next to atc_listen" in v
