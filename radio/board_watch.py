#!/usr/bin/env python3
"""
Board watch: the radio board's health over time, without streaming samples.
For finding what makes the board hang, drop off or reboot. Run it on its own
(is the board stable when idle?) or in a second window next to atc_listen /
rate_soak (what does the board look like at the moment the stream dies?).

  every 1 s   ping the board; the Pi's cable link, its flap counter and error
              counters; the Pi's address on that port (every 5 s)
  every 10 s  over SSH: the board's uptime (a drop = it rebooted), load, free
              memory, AD9361 and FPGA temperatures, its own Ethernet link
              (flaps, errors), whether iiod is running, any iqstream and its
              state (D = stuck in the kernel), whether the receive buffer is
              left on, and new kernel messages (all saved to dmesg.log)
  every 30 s  iiod: open a libiio context and read a setting, as the
              receivers do before streaming (does iiod still answer?)

    python3 radio/board_watch.py --host 192.168.3.2                 # 1 hour
    python3 radio/board_watch.py --host 192.168.3.2 --duration 8h
    python3 radio/board_watch.py --host 192.168.3.2 --duration 0    # until Ctrl-C

Output, in recordings/boardwatch_<UTC time>/: summary.txt (with a verdict),
events.csv, ping.csv (each second), board.csv (each SSH poll), dmesg.log.
"""

import argparse
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atcsdr.airband import parse_duration
from linkwatch import carrier, ping, route_dev, span

OUTAGE_PINGS = 3
TTY = sys.stdout.isatty()

STATUS_CMD = r"""
echo "up $(cut -d' ' -f1 /proc/uptime)"
echo "load $(cut -d' ' -f1 /proc/loadavg)"
echo "mem $(awk '/MemAvailable/{print $2}' /proc/meminfo)"
for d in /sys/bus/iio/devices/iio:device*; do
  case "$(cat $d/name 2>/dev/null)" in
    ad9361-phy) echo "ad9361 $(cat $d/in_temp0_input 2>/dev/null)";;
    xadc) echo "xadc $(cat $d/in_temp0_raw 2>/dev/null) $(cat $d/in_temp0_offset 2>/dev/null) $(cat $d/in_temp0_scale 2>/dev/null)";;
    cf-ad9361-lpc) echo "rxbuf $(cat $d/buffer/enable 2>/dev/null)";;
  esac
done
for i in /sys/class/net/eth*; do
  [ -e "$i" ] || continue
  echo "eth ${i##*/} $(cat $i/carrier 2>/dev/null || echo -) $(cat $i/speed 2>/dev/null || echo -) $(cat $i/carrier_changes 2>/dev/null || echo -) $(cat $i/statistics/rx_errors) $(cat $i/statistics/tx_errors) $(cat $i/statistics/rx_dropped)"
done
echo "iiod $(pidof iiod)"
for p in $(pidof iqstream); do awk -v p=$p '/^State/{print "iq", p, $2}' /proc/$p/status; done
echo "--dmesg"
dmesg | tail -n 40
"""
FIRMWARE_CMD = ("cat /opt/VERSIONS 2>/dev/null | head -5; uname -r; "
                "fw_printenv attr_name attr_val ipaddr_eth 2>/dev/null; ls /mnt/jffs2 2>/dev/null")


def _terminate(*_):
    raise KeyboardInterrupt


def utc(t=None, files=False):
    d = datetime.fromtimestamp(t or time.time(), timezone.utc)
    return d.strftime("%Y-%m-%dT%H-%M-%SZ" if files else "%Y-%m-%dT%H:%M:%SZ")


def _num(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def parse_status(text):
    """STATUS_CMD's output -> (dict of readings, list of dmesg lines)."""
    s, dmesg, in_dmesg = {"eth": {}, "iq": []}, [], False
    for line in text.splitlines():
        if line == "--dmesg":
            in_dmesg = True
            continue
        if in_dmesg:
            if line.strip():
                dmesg.append(line.rstrip())
            continue
        part = line.split()
        if not part:
            continue
        key, rest = part[0], part[1:]
        if key in ("up", "load", "mem") and rest:
            s[key] = _num(rest[0])
        elif key == "ad9361" and rest and _num(rest[0]) is not None:
            s["ad9361_c"] = _num(rest[0]) / 1000
        elif key == "xadc" and len(rest) >= 3 and None not in map(_num, rest[:3]):
            raw, off, scale = map(float, rest[:3])
            s["fpga_c"] = (raw + off) * scale / 1000
        elif key == "rxbuf" and rest:
            s["rxbuf"] = rest[0]
        elif key == "eth" and len(rest) >= 7:
            s["eth"][rest[0]] = dict(carrier=_num(rest[1]), speed=_num(rest[2]), flaps=_num(rest[3]),
                                     rx_errors=_num(rest[4]), tx_errors=_num(rest[5]), rx_dropped=_num(rest[6]))
        elif key == "iiod":
            s["iiod"] = bool(rest)
        elif key == "iq" and len(rest) >= 2:
            s["iq"].append((rest[0], rest[1]))
    return s, dmesg


def new_lines(prev, now):
    """The lines of dmesg snapshot `now` that come after snapshot `prev`."""
    if not prev:
        return list(now)
    last = prev[-1]
    for i in range(len(now) - 1, -1, -1):
        if now[i] == last:
            return now[i + 1:]
    return list(now)                    # it scrolled past, or the board rebooted


def pi_eth(dev):
    """The Pi's counters for `dev`: flaps (carrier_changes) and errors."""
    out = {}
    base = Path(f"/sys/class/net/{dev}")
    for key, rel in (("flaps", "carrier_changes"), ("rx_errors", "statistics/rx_errors"),
                     ("tx_errors", "statistics/tx_errors"), ("rx_dropped", "statistics/rx_dropped"),
                     ("speed", "speed")):
        try:
            out[key] = int((base / rel).read_text())
        except (OSError, ValueError):
            pass
    return out


def pi_address(dev):
    """The Pi's IPv4 addresses on `dev` (Linux), or None if unknown."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", dev],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return re.findall(r"inet (\S+)", out)


def iiod_check(host, timeout=10):
    """(ms, None) if iiod answered a settings read, else (None, why)."""
    try:
        import iio
    except ImportError:
        return None, "no libiio here"
    got = {}

    def run():
        t = time.perf_counter()
        try:
            ctx = iio.Context(f"ip:{host}")
            ch = ctx.find_device("ad9361-phy").find_channel("voltage0", False)
            got["rate"] = ch.attrs["sampling_frequency"].value
            got["ms"] = 1000 * (time.perf_counter() - t)
            del ctx
        except Exception as e:
            got["err"] = str(e) or type(e).__name__

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        return None, f"no answer within {timeout} s"
    return (got["ms"], None) if "ms" in got else (None, got.get("err", "failed"))


class Watch:
    def __init__(self, host, out, shell=None, board_every=10, iiod_every=30, log=print):
        self.host, self.out, self.shell, self.log = host, Path(out), shell, log
        self.board_every, self.iiod_every = board_every, iiod_every
        self.dev = route_dev(host)
        self.lock = threading.Lock()
        self.st = dict(polls=0, poll_fail=0, ssh_down=None, ssh_outages=0, reboots=0, last_up=None,
                       board=None, board0=None, temps={}, mem_min=None, load_max=None,
                       iiod_missing=0, iq_seen=0, iq_stuck=0, rxbuf_orphan=0, dmesg_new=0,
                       iiod_ok=[], iiod_fail=0, iiod_down=False, board_eth_drops=0)
        self.dmesg_prev = None
        self.dmesg_file = open(self.out / "dmesg.log", "w", buffering=1)
        self.board_csv = open(self.out / "board.csv", "w", buffering=1)
        self.board_csv.write("time_utc,ok,up_s,load,mem_kb,ad9361_c,fpga_c,eth,eth_carrier,eth_speed,"
                             "eth_flaps,eth_rx_errors,eth_tx_errors,iiod,iqstream,rxbuf,new_dmesg\n")
        self.stop = threading.Event()

    # -- the board over SSH

    def poll_board(self):
        try:
            text = self.shell.text(STATUS_CMD, timeout=15) if self.shell else ""
        except Exception:
            text = ""
        st, now = self.st, time.time()
        s, dmesg = parse_status(text)
        ok = "up" in s
        with self.lock:
            st["polls"] += 1
            if not ok:
                st["poll_fail"] += 1
                if st["ssh_down"] is None:
                    st["ssh_down"] = now
                    st["ssh_outages"] += 1
                    self.log("board: no answer over SSH")
                self.board_csv.write(f"{utc(now)},0" + "," * 15 + "\n")
                return
            if st["ssh_down"] is not None:
                self.log(f"board: answering over SSH again after {now - st['ssh_down']:.0f} s")
                st["ssh_down"] = None
            up = s["up"]
            if st["last_up"] is not None and up < st["last_up"]:
                st["reboots"] += 1
                self.log(f"board: REBOOTED (up {up:.0f} s)")
            st["last_up"] = up
            prev = st["board"]
            st["board"] = s
            st["board0"] = st["board0"] or s
            for k in ("ad9361_c", "fpga_c"):
                if s.get(k) is not None:
                    st["temps"][k] = max(st["temps"].get(k, s[k]), s[k])
            if s.get("mem") is not None:
                st["mem_min"] = min(st["mem_min"] or s["mem"], s["mem"])
            if s.get("load") is not None:
                st["load_max"] = max(st["load_max"] or s["load"], s["load"])
            if not s.get("iiod"):
                st["iiod_missing"] += 1
                if not prev or prev.get("iiod"):
                    self.log("board: iiod is NOT running")
            elif prev and not prev.get("iiod"):
                self.log("board: iiod running again")
            if s["iq"]:
                st["iq_seen"] += 1
                states = " ".join(f"{p}:{x}" for p, x in s["iq"])
                if any(x == "D" for _, x in s["iq"]):
                    st["iq_stuck"] += 1
                    self.log(f"board: iqstream STUCK in the kernel (state D: {states})")
                elif not prev or not prev["iq"]:
                    self.log(f"board: iqstream running ({states})")
            elif prev and prev["iq"]:
                self.log("board: iqstream stopped")
            if s.get("rxbuf") == "1" and not s["iq"]:
                st["rxbuf_orphan"] += 1
                if not prev or prev.get("rxbuf") != "1" or prev["iq"]:
                    self.log("board: the receive buffer is ON with no iqstream (iiod streaming, or stuck)")
            for name, e in s["eth"].items():
                p = (prev or {}).get("eth", {}).get(name)
                if p:
                    if e["carrier"] == 0 and p["carrier"] != 0:
                        self.log(f"board: its {name} link is DOWN")
                    if e["flaps"] is not None and p["flaps"] is not None and e["flaps"] > p["flaps"]:
                        st["board_eth_drops"] += int(e["flaps"] - p["flaps"])
                        self.log(f"board: its {name} link flapped ({int(e['flaps'] - p['flaps'])} change(s))")
                    for k in ("rx_errors", "tx_errors"):
                        if e[k] is not None and p[k] is not None and e[k] > p[k]:
                            self.log(f"board: {name} {k.replace('_', ' ')} +{int(e[k] - p[k])}")
            fresh = new_lines(self.dmesg_prev, dmesg) if self.dmesg_prev is not None else []
            if self.dmesg_prev is None:
                self.dmesg_file.write(f"=== {utc(now)} at start (last {len(dmesg)} lines)\n" + "\n".join(dmesg) + "\n")
            elif fresh:
                st["dmesg_new"] += len(fresh)
                self.dmesg_file.write(f"=== {utc(now)}\n" + "\n".join(fresh) + "\n")
                self.log(f"board: {len(fresh)} new kernel message(s): {fresh[-1][:110]}")
            self.dmesg_prev = dmesg
            eth = next(iter(s["eth"].items()), (None, {}))
            self.board_csv.write(
                f"{utc(now)},1,{up:.0f},{_f(s.get('load'), 2)},{_f(s.get('mem'), 0)},{_f(s.get('ad9361_c'))},"
                f"{_f(s.get('fpga_c'))},{eth[0] or ''},{_f(eth[1].get('carrier'), 0)},{_f(eth[1].get('speed'), 0)},"
                f"{_f(eth[1].get('flaps'), 0)},{_f(eth[1].get('rx_errors'), 0)},{_f(eth[1].get('tx_errors'), 0)},"
                f"{int(bool(s.get('iiod')))},{' '.join(f'{p}:{x}' for p, x in s['iq'])},{s.get('rxbuf', '')},"
                f"{len(fresh)}\n")

    def _board_loop(self):
        while not self.stop.is_set():
            self.poll_board()
            self.stop.wait(self.board_every)

    def check_iiod(self):
        ms, why = iiod_check(self.host)
        st = self.st
        with self.lock:
            if ms is not None:
                st["iiod_ok"].append(ms)
                if st["iiod_down"]:
                    self.log(f"iiod: answering again ({ms:.0f} ms)")
                st["iiod_down"] = False
            elif why != "no libiio here":
                st["iiod_fail"] += 1
                if not st["iiod_down"]:
                    self.log(f"iiod: NOT answering ({why})")
                st["iiod_down"] = True

    def _iiod_loop(self):
        while not self.stop.wait(self.iiod_every):
            self.check_iiod()

    # -- the main loop: pings and the Pi's side

    def run(self, duration):
        ping_csv = open(self.out / "ping.csv", "w", buffering=1)
        ping_csv.write("time_utc,ping_ms,pi_link,pi_flaps,pi_rx_errors,pi_tx_errors\n")
        threads = []
        if self.shell:
            threads.append(threading.Thread(target=self._board_loop, daemon=True))
        if self.iiod_every:
            threads.append(threading.Thread(target=self._iiod_loop, daemon=True))
        for t in threads:
            t.start()
        p = dict(sent=0, lost=0, rtts=[], run=0, run_start=None, outages=[], link_drops=0,
                 addr_lost=0, flaps0=None, flaps=None, err0=None, err=None)
        link = carrier(self.dev) if self.dev else None
        addr = pi_address(self.dev) if self.dev else None
        e0 = pi_eth(self.dev) if self.dev else {}
        p["flaps0"], p["err0"] = e0.get("flaps"), (e0.get("rx_errors"), e0.get("tx_errors"))
        t0 = tick = time.time()
        k = 0
        try:
            while not duration or time.time() - t0 < duration:
                tick += 1
                k += 1
                now = time.time()
                rtt = ping(self.host)
                p["sent"] += 1
                if rtt is None:
                    p["lost"] += 1
                    p["run"] += 1
                    p["run_start"] = p["run_start"] or now
                    if p["run"] == OUTAGE_PINGS:
                        self.log("ping: no replies (outage started)")
                else:
                    p["rtts"].append(rtt)
                    if p["run"] >= OUTAGE_PINGS:
                        p["outages"].append((p["run_start"], now - p["run_start"]))
                        self.log(f"ping: replies again after {now - p['run_start']:.0f} s")
                    p["run"], p["run_start"] = 0, None
                e = {}
                if self.dev:
                    c = carrier(self.dev)
                    if c != link:
                        if c == 0:
                            p["link_drops"] += 1
                        self.log(f"pi: cable link {'up' if c else 'DOWN'} on {self.dev}")
                        link = c
                    e = pi_eth(self.dev)
                    if e.get("flaps") is not None and p["flaps"] is not None and e["flaps"] > p["flaps"] \
                            and c == link and c:
                        self.log(f"pi: {self.dev} link flapped between checks "
                                 f"({e['flaps'] - p['flaps']} change(s))")
                    p["flaps"] = e.get("flaps", p["flaps"])
                    p["err"] = (e.get("rx_errors"), e.get("tx_errors"))
                    if k % 5 == 0:
                        a = pi_address(self.dev)
                        if a is not None and addr is not None and set(a) != set(addr):
                            if not a:
                                p["addr_lost"] += 1
                            self.log(f"pi: {self.dev} address now {', '.join(a) or 'NONE'} "
                                     f"(was {', '.join(addr) or 'none'})")
                        addr = a if a is not None else addr
                ping_csv.write(f"{utc(now)},{'' if rtt is None else rtt},{'' if link is None else link},"
                               f"{e.get('flaps', '')},{e.get('rx_errors', '')},{e.get('tx_errors', '')}\n")
                if TTY:
                    b = self.st["board"] or {}
                    bits = [f"{now - t0:6.0f} s", f"ping {'---' if rtt is None else f'{rtt:.1f} ms'} "
                            f"(lost {p['lost']})"]
                    if b:
                        bits.append(f"board up {span(b.get('up', 0))}")
                        bits += [f"{n} {b[k2]:.0f} C" for n, k2 in (("radio", "ad9361_c"), ("fpga", "fpga_c"))
                                 if b.get(k2) is not None]
                        if b["iq"]:
                            bits.append("iqstream " + ",".join(x for _, x in b["iq"]))
                    elif self.shell:
                        bits.append("board: waiting for SSH")
                    print("\r\033[K" + "  ".join(bits), end="", flush=True)
                self.stop.wait(max(0.0, tick - time.time()))
        except KeyboardInterrupt:
            pass
        if p["run"] >= OUTAGE_PINGS:
            p["outages"].append((p["run_start"], time.time() - p["run_start"]))
        self.stop.set()
        for t in threads:
            t.join(timeout=20)
        ping_csv.close()
        self.board_csv.close()
        self.dmesg_file.close()
        return time.time() - t0, p


def verdict(st, p, idle=True):
    """What the watch points at, most telling first."""
    out = []
    if st["reboots"]:
        out.append(f"the board rebooted by itself {st['reboots']} time(s): power (supply, cable, brownouts) "
                   "or heat, not the network")
    if p["link_drops"] or (p.get("flaps") or 0) > (p.get("flaps0") or 0) or st["board_eth_drops"]:
        out.append("the Ethernet link itself dropped: the cable, a jack, or the Pi's Energy-Efficient "
                   "Ethernet (sudo ethtool --set-eee eth0 eee off)")
    if p["addr_lost"]:
        out.append("the Pi lost its address on the port: NetworkManager (turn off autoconnect on "
                   "'Wired connection 1')")
    if p["outages"] and not out:
        out.append("pings stopped with no cable drop seen: the board froze (power or heat), or its network "
                   "stack did")
    if st["iq_stuck"]:
        out.append("iqstream was stuck in the kernel (state D): the board's capture hardware hung; "
                   "reboot clears it; see dmesg.log")
    if st["iiod_fail"] and not p["outages"]:
        out.append("iiod stopped answering while the board was up: see dmesg.log")
    if st["iq_seen"] and idle:
        out.append("an iqstream was running though nothing should stream: a leftover holding the receiver")
    if st["rxbuf_orphan"]:
        out.append("the receive buffer was on with no iqstream: something (iiod) kept it streaming")
    if st["dmesg_new"]:
        out.append(f"the board logged {st['dmesg_new']} kernel message(s): read dmesg.log")
    if not out:
        out.append("the board and the link stayed up the whole time" +
                   (": run this again next to atc_listen or rate_soak to see the board when the stream dies"
                    if idle else ""))
    return out


def summary(head, elapsed, st, p, idle=True):
    lines = head + [f"watched {span(elapsed)}", ""]
    sent = p["sent"]
    line = f"ping:   {sent} sent, {p['lost']} lost ({100 * p['lost'] / max(sent, 1):.2f}%)"
    if p["rtts"]:
        line += f"; median {np.median(p['rtts']):.2f} ms, max {max(p['rtts']):.1f} ms"
    lines.append(line)
    if p["outages"]:
        longest = max(o[1] for o in p["outages"])
        lines.append(f"        {len(p['outages'])} outage(s) of {OUTAGE_PINGS}+ s, longest {longest:.0f} s "
                     f"(times in events.csv)")
    flaps = (p["flaps"] - p["flaps0"]) if p.get("flaps") is not None and p.get("flaps0") is not None else None
    lines.append(f"pi:     {p['link_drops']} cable drop(s) seen" +
                 (f", {flaps} link change(s) counted by the port" if flaps is not None else "") +
                 (f", address lost {p['addr_lost']} time(s)" if p["addr_lost"] else ""))
    if p.get("err") and p.get("err0") and None not in p["err"] + p["err0"]:
        lines.append(f"        port errors: rx +{p['err'][0] - p['err0'][0]}, tx +{p['err'][1] - p['err0'][1]}")
    if st["polls"]:
        b, b0 = st["board"] or {}, st["board0"] or {}
        lines.append(f"board:  {st['polls'] - st['poll_fail']}/{st['polls']} SSH polls answered "
                     f"({st['ssh_outages']} gap(s)), {st['reboots']} reboot(s) it did by itself")
        t = st["temps"]
        lines.append("        peak temperature: " + ", ".join(
            f"{n} {t[k]:.0f} C" for n, k in (("AD9361", "ad9361_c"), ("FPGA", "fpga_c")) if k in t)
            + (f"; load max {st['load_max']:.2f}" if st["load_max"] is not None else "")
            + (f"; free memory min {st['mem_min'] / 1024:.0f} MB" if st["mem_min"] else ""))
        for name, e in b.get("eth", {}).items():
            e0 = b0.get("eth", {}).get(name, {})
            d = {k: (e[k] - e0[k]) if e.get(k) is not None and e0.get(k) is not None else None
                 for k in ("flaps", "rx_errors", "tx_errors")}
            lines.append(f"        its {name}: {_f(e.get('speed'), 0)} Mb/s, link changes +{_f(d['flaps'], 0)}, "
                         f"rx errors +{_f(d['rx_errors'], 0)}, tx errors +{_f(d['tx_errors'], 0)}")
        lines.append(f"        iiod missing in {st['iiod_missing']} poll(s); iqstream seen in {st['iq_seen']}, "
                     f"stuck (D) in {st['iq_stuck']}; receive buffer on without iqstream in "
                     f"{st['rxbuf_orphan']}; {st['dmesg_new']} new kernel message(s)")
    else:
        lines.append("board:  not watched over SSH")
    if st["iiod_ok"] or st["iiod_fail"]:
        ok = st["iiod_ok"]
        lines.append(f"iiod:   {len(ok)}/{len(ok) + st['iiod_fail']} checks answered"
                     + (f", median {np.median(ok):.0f} ms, max {max(ok):.0f} ms" if ok else ""))
    lines += ["", "Verdict:"] + [f"  - {v}" for v in verdict(st, p, idle)]
    return "\n".join(lines)


def _f(v, digits=1):
    return "" if v is None else f"{v:.{digits}f}"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", default="192.168.3.2", help="the board's address (default 192.168.3.2)")
    p.add_argument("--duration", type=parse_duration, default=parse_duration("1h"),
                   help="how long: 30m, 8h (default 1h); 0 = until Ctrl-C")
    p.add_argument("--every", type=float, default=10, help="SSH poll interval, s (default 10)")
    p.add_argument("--iiod-every", type=float, default=30, help="iiod check interval, s (default 30; 0 = off)")
    p.add_argument("--streaming", action="store_true",
                   help="something else streams meanwhile (atc_listen, rate_soak): iqstream is expected")
    p.add_argument("--out", help="output folder (default recordings/boardwatch_<UTC time>)")
    args = p.parse_args()
    signal.signal(signal.SIGTERM, _terminate)
    host = args.host.split("?")[0].split(":", 1)[-1]

    out = Path(args.out or ROOT / f"recordings/boardwatch_{utc(files=True)}")
    out.mkdir(parents=True, exist_ok=True)
    events = open(out / "events.csv", "w", buffering=1)
    events.write("time_utc,event\n")
    lock = threading.Lock()

    def log(text):
        with lock:
            print(("\r\033[K" if TTY else "") + f"{utc()}  {text}", flush=True)
            events.write(f"{utc()},\"{text}\"\n")

    shell, why = None, ""
    try:
        from atcsdr.iqstream import RadioShell
        shell = RadioShell(host)
    except OSError as e:
        why = str(e)
    firmware = ""
    if shell:
        try:
            firmware = shell.text(FIRMWARE_CMD, timeout=15).strip()
        except Exception:
            pass
    print(f"Board watch: {host}, " + (f"for {span(args.duration)}" if args.duration else "until Ctrl-C")
          + f"; SSH {'every ' + format(args.every, 'g') + ' s' if shell else 'unavailable (' + why + ')'}, "
          f"iiod {'every ' + format(args.iiod_every, 'g') + ' s' if args.iiod_every else 'off'}.\n"
          f"Saving to {out}/", flush=True)
    if firmware:
        (out / "firmware.txt").write_text(firmware + "\n")
        print("firmware: " + " | ".join(firmware.splitlines()[:6]), flush=True)

    watch = Watch(host, out, shell, args.every, args.iiod_every, log)
    started = time.time()
    elapsed, pings = watch.run(args.duration)
    head = [f"Board watch {utc(started)} to {utc()}, {host}"
            + (" (while something else streamed)" if args.streaming else " (nothing streaming)")]
    text = summary(head, elapsed, watch.st, pings, idle=not args.streaming)
    print("\n\n" + text)
    (out / "summary.txt").write_text(text + "\n")


if __name__ == "__main__":
    main()
