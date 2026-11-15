#!/usr/bin/env python3
"""
Rate soak: stream the Pluto at several sample rates, some minutes each, and find
which rates it holds and which make it stall, drop, overheat or hang.

For each rate it reads the radio flat out (no DSP, so the Pi isn't the limit)
and watches, every second:

  stream   the share of the samples that arrived, gaps without samples (stalls)
           and reconnects
  link     a ping to the board and the Pi's cable link
  board    over SSH every 10 s: its uptime (a drop means it rebooted by itself),
           the AD9361 and FPGA temperatures, its load, and whether iqstream is
           stuck in the kernel (state D: the capture hardware hung)

If the stream stays gone for --hang seconds, the board counts as hung: its
state, dmesg and iqstream log are saved, it's rebooted over SSH (unless
--no-reboot), and the soak carries on with the next rate once it's back.

    python3 radio/rate_soak.py --device packed:192.168.3.2
    python3 radio/rate_soak.py --device packed:192.168.3.2 --rates 15 20 21.6 --each 20m
    python3 radio/rate_soak.py --device packed:192.168.3.2 --pattern   # iqstream's test pattern:
                                                    # the board's CPU and network only, not the radio chip

Output, in recordings/ratesoak_<UTC time>/: summary.txt, seconds.csv (one row a
second), events.csv, and hang_<rate>.txt for any hang.
"""

import argparse
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from atcsdr import pluto
from atcsdr.airband import parse_duration
from linkwatch import carrier, ping, route_dev, span

CENTER = 126.825e6           # the listening station's tuning
STALL_S = 1.0                # a gap this long without samples is a stall
OPEN_S = 30.0                # allowed for the first open at each rate (copying iqstream, configuring)
BOARD_EVERY_S = 10
BOOT_WAIT_S = 180
SHORT_PCT = 98
STATION_MSPS = 20.0
TTY = sys.stdout.isatty()

# One SSH call: temperatures, uptime, load, and iqstream's process state.
BOARD_CMD = r"""
for d in /sys/bus/iio/devices/iio:device*; do
  case "$(cat $d/name 2>/dev/null)" in
    ad9361-phy) echo "ad9361 $(cat $d/in_temp0_input 2>/dev/null)";;
    xadc) echo "xadc $(cat $d/in_temp0_raw 2>/dev/null) $(cat $d/in_temp0_offset 2>/dev/null) $(cat $d/in_temp0_scale 2>/dev/null)";;
  esac
done
echo "up $(cut -d' ' -f1 /proc/uptime)"
echo "load $(cut -d' ' -f1 /proc/loadavg)"
for p in $(pidof iqstream); do awk '/^State/{print "iq", $2}' /proc/$p/status; done
"""
HANG_CMD = ("for p in $(pidof iqstream); do echo \"iqstream $p:\"; grep -E 'State|wchan' /proc/$p/status; "
            "cat /proc/$p/wchan 2>/dev/null; echo; done; echo '--- iqstream.log'; cat /tmp/iqstream.log; "
            "echo '--- dmesg'; dmesg | tail -40")


def _terminate(*_):
    raise KeyboardInterrupt


def utc(t=None, files=False):
    d = datetime.fromtimestamp(t or time.time(), timezone.utc)
    return d.strftime("%Y-%m-%dT%H-%M-%SZ" if files else "%Y-%m-%dT%H:%M:%SZ")


def parse_board(text):
    """BOARD_CMD's output -> dict(up, ad9361_c, fpga_c, load, iq)."""
    got = {}
    for line in text.splitlines():
        part = line.split()
        if not part:
            continue
        try:
            if part[0] == "ad9361" and len(part) > 1:
                got["ad9361_c"] = float(part[1]) / 1000
            elif part[0] == "xadc" and len(part) > 3:
                raw, off, scale = map(float, part[1:4])
                got["fpga_c"] = (raw + off) * scale / 1000
            elif part[0] == "up":
                got["up"] = float(part[1])
            elif part[0] == "load":
                got["load"] = float(part[1])
            elif part[0] == "iq":
                got["iq"] = got.get("iq", "") + part[1]
        except (ValueError, IndexError):
            pass
    return got


def pi_temp():
    try:
        return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
    except (OSError, ValueError):
        return None


class Board:
    """The board over SSH (None-safe: without SSH every call returns nothing)."""

    def __init__(self, host):
        self.shell, self.why = None, ""
        if not host:
            self.why = "no network address"
            return
        try:
            from atcsdr.iqstream import RadioShell
            self.shell = RadioShell(host)
        except OSError as e:
            self.why = str(e)

    def _text(self, cmd, timeout=10):
        if not self.shell:
            return ""
        try:
            return self.shell.text(cmd, timeout)
        except Exception:                                 # timeouts, the board rebooting
            return ""

    def read(self):
        return parse_board(self._text(BOARD_CMD))

    def hang_report(self):
        return self._text(HANG_CMD, 20)

    def reboot(self):
        if self.shell:
            try:
                self.shell.run("reboot", timeout=10)
            except Exception:
                pass


class Soak:
    """Runs the rates in turn. make_radio(rate) opens the radio (raises OSError)."""

    def __init__(self, make_radio, out, host=None, board=None, each_s=600, rest_s=30,
                 hang_s=60, reboot=True, log=print):
        self.make_radio, self.out, self.host = make_radio, Path(out), host
        self.board = board or Board(None)
        self.each_s, self.rest_s, self.hang_s, self.reboot = each_s, rest_s, hang_s, reboot
        self.log = log
        self.dev = route_dev(host) if host else None
        self.state = {}                                   # the board's latest reading
        self.board_reboots = 0
        self._expect_reboot = False
        self.rows = open(self.out / "seconds.csv", "w", buffering=1)
        self.rows.write("time_utc,msps,received_pct,gap_s,ping_ms,link,board_up_s,ad9361_c,fpga_c,"
                        "board_load,iqstream_state,pi_c\n")
        self._stop_board = threading.Event()
        if self.board.shell:
            threading.Thread(target=self._watch_board, daemon=True).start()

    def _watch_board(self):
        last_up = None
        while not self._stop_board.wait(0 if last_up is None else BOARD_EVERY_S):
            s = self.board.read()
            if not s:
                continue
            up = s.get("up")
            if up is not None and last_up is not None and up < last_up:
                if self._expect_reboot:
                    self._expect_reboot = False
                else:
                    self.board_reboots += 1
                    self.log(f"board: REBOOTED by itself (up {up:.0f} s)")
            last_up = up if up is not None else last_up
            self.state = s

    def close(self):
        self._stop_board.set()
        self.rows.close()

    def run(self, rates, stop):
        results = []
        for i, msps in enumerate(rates):
            if stop.is_set():
                break
            r = self.one(msps, stop)
            results.append(r)
            if r["hung"]:
                if not self._recover(stop):
                    r["note"] = "board didn't come back: power-cycle it"
                    break
            if i < len(rates) - 1 and self.rest_s and not stop.is_set():
                self.log(f"resting {self.rest_s:.0f} s")
                stop.wait(self.rest_s)
        return results

    def one(self, msps, stop):
        rate = int(msps * 1e6)
        r = dict(msps=msps, seconds=0.0, samples=0, gaps=[], errors=0, opens=0, hung=False,
                 board_reboots=0, link_drops=0, pings=0, ping_lost=0, short_s=0,
                 ad9361_max=None, fpga_max=None, pi_max=None, load_max=None, note="")
        st = dict(first=None, last=None, samples=0)
        done = threading.Event()
        reboots0 = self.board_reboots
        self.log(f"--- {msps:g} MSPS ({4 * msps:.0f} MB/s) for {span(self.each_s)}")

        def reader():
            radio, failing = None, 0
            while not done.is_set():
                if radio is None:
                    try:
                        radio = self.make_radio(rate)
                    except OSError as e:
                        failing += 1
                        if failing <= 3 or failing % 30 == 0:
                            self.log(f"stream: can't open ({e})")
                        done.wait(1)
                        continue
                    r["opens"] += 1
                    if r["opens"] > 1:
                        self.log("stream: reconnected")
                error = None
                try:
                    n = len(radio.read()) // 2
                except OSError as e:
                    error = str(e)
                if error is None:
                    now = time.time()
                    if st["last"] is not None and now - st["last"] > STALL_S:
                        r["gaps"].append(now - st["last"])
                        self.log(f"stream: no samples for {now - st['last']:.1f} s")
                    st["first"] = st["first"] or now
                    st["last"] = now
                    st["samples"] += n
                    failing = 0
                    continue
                r["errors"] += 1
                if r["errors"] <= 5 or r["errors"] % 20 == 0:
                    self.log(f"stream: {error}; reconnecting")
                radio.close()                             # outside the except block (see pluto.Pluto)
                radio = None
                done.wait(1)
            if radio is not None:
                radio.close()

        t0 = time.time()
        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        link = carrier(self.dev) if self.dev else None
        seen, tick = 0, t0
        try:
            while not stop.is_set() and time.time() - t0 < self.each_s:
                tick += 1
                stop.wait(max(0.0, tick - time.time()))
                now = time.time()
                got, seen = st["samples"] - seen, st["samples"]
                pct = 100 * got / rate
                if st["first"] and now - st["first"] > 2 and pct < SHORT_PCT:
                    r["short_s"] += 1
                ref = st["last"] or t0 + OPEN_S
                gap = max(0.0, now - ref) if st["last"] else 0.0
                rtt = ping(self.host) if self.host else None
                if self.host:
                    r["pings"] += 1
                    r["ping_lost"] += rtt is None
                if self.dev:
                    c = carrier(self.dev)
                    if c != link:
                        if c == 0:
                            r["link_drops"] += 1
                        self.log(f"cable: link {'up' if c else 'DOWN'} on {self.dev}")
                        link = c
                s, pc = self.state, pi_temp()
                for key, val in (("ad9361_max", s.get("ad9361_c")), ("fpga_max", s.get("fpga_c")),
                                 ("pi_max", pc), ("load_max", s.get("load"))):
                    if val is not None:
                        r[key] = max(r[key] if r[key] is not None else val, val)
                self.rows.write(f"{utc(now)},{msps:g},{pct:.1f},{gap:.1f},{'' if rtt is None else rtt},"
                                f"{'' if link is None else link},{s.get('up', '')},"
                                f"{_f(s.get('ad9361_c'))},{_f(s.get('fpga_c'))},{s.get('load', '')},"
                                f"{s.get('iq', '')},{_f(pc)}\n")
                if TTY:
                    temps = " ".join(f"{k} {s[v]:.0f} C" for k, v in (("radio", "ad9361_c"), ("fpga", "fpga_c"))
                                     if v in s)
                    print(f"\r\033[K  {msps:5g} MSPS  {now - t0:5.0f} s  stream {pct:5.1f}%  "
                          f"gaps {len(r['gaps'])}  reconnects {max(r['opens'] - 1, 0)}  {temps}"
                          + (f"  iqstream {s['iq']}" if s.get("iq") else ""), end="", flush=True)
                if now - ref > self.hang_s:
                    r["hung"] = True
                    self.log(f"HUNG: no samples for {now - ref:.0f} s at {msps:g} MSPS")
                    break
        except KeyboardInterrupt:
            stop.set()
        end = time.time()
        done.set()
        thread.join(timeout=15)
        if st["last"] and end - st["last"] > STALL_S and not r["hung"]:
            r["gaps"].append(end - st["last"])
        r["seconds"] = end - t0
        r["samples"] = st["samples"]
        r["span"] = (end - st["first"]) if st["first"] else 0.0
        r["board_reboots"] = self.board_reboots - reboots0
        if r["hung"]:
            text = self.board.hang_report()
            path = self.out / f"hang_{msps:g}.txt"
            path.write_text(f"{utc()} hung at {msps:g} MSPS\nboard: {self.state}\n\n{text}\n")
            stuck = "D" in self.state.get("iq", "")
            r["note"] = "iqstream stuck in the kernel (D): capture hardware hung" if stuck else "stream gone"
            self.log(f"saved the board's state to {path.name}" + (f" ({r['note']})" if stuck else ""))
        return r

    def _recover(self, stop):
        """Reboot the hung board and wait for it. True when it's back."""
        if not self.reboot or not self.board.shell:
            self.log("not rebooting the board " + ("(--no-reboot)" if not self.reboot else
                                                   f"(no SSH: {self.board.why})") + ": stopping here")
            return False
        self.log("rebooting the board")
        self._expect_reboot = True
        self.board.reboot()
        time.sleep(10)
        t0 = time.time()
        while not stop.is_set() and time.time() - t0 < BOOT_WAIT_S:
            if (not self.host or ping(self.host) is not None) and self.board.read():
                self.log(f"board back after {time.time() - t0 + 10:.0f} s")
                stop.wait(5)                              # let iiod start
                return True
            stop.wait(2)
        self.log("the board didn't come back within 3 min: power-cycle it")
        return False


def _f(v):
    return "" if v is None else f"{v:.1f}"


def verdict_of(r):
    pct = 100 * r["samples"] / (r["msps"] * 1e6 * r["span"]) if r["span"] else 0.0
    if r["hung"]:
        return pct, "HUNG"
    if r["board_reboots"]:
        return pct, "BOARD REBOOTED"
    if r["link_drops"]:
        return pct, "LINK DROPPED"
    if r["errors"] or r["gaps"]:
        return pct, "DROPS"
    if pct < 99:
        return pct, "SHORT"
    return pct, "OK"


def summary(results, head):
    lines = head + ["",
                    "  MSPS  MB/s    min  received  gaps (longest)  reconnects  radio C  FPGA C  Pi C  "
                    "ping lost  result"]
    for r in results:
        pct, word = verdict_of(r)
        longest = f"{len(r['gaps'])} ({max(r['gaps']):.1f} s)" if r["gaps"] else "0"
        lines.append(f"  {r['msps']:4g}  {4 * r['msps']:4.0f}  {r['seconds'] / 60:5.1f}  {pct:7.2f}%  "
                     f"{longest:>14}  {max(r['opens'] - 1, 0):10d}  {_t(r['ad9361_max']):>7}  "
                     f"{_t(r['fpga_max']):>6}  {_t(r['pi_max']):>4}  {r['ping_lost']:5d}/{r['pings']:<4d} "
                     f"{word}" + (f": {r['note']}" if r["note"] else ""))
    ok = [r["msps"] for r in results if verdict_of(r)[1] == "OK"]
    bad = [r for r in results if verdict_of(r)[1] != "OK"]
    lines.append("")
    if not bad:
        lines.append(f"Verdict: every rate held, up to {max(ok):g} MSPS.")
    else:
        first = min(bad, key=lambda r: r["msps"])
        clean_below = [m for m in ok if m < first["msps"]]
        lines.append(f"Verdict: trouble from {first['msps']:g} MSPS ({verdict_of(first)[1].lower()})"
                     + (f"; clean up to {max(clean_below):g} MSPS." if clean_below else "."))
        hot = [r for r in bad if r["hung"] or r["board_reboots"]]
        if hot:
            lines.append("  The board itself failed (hang or reboot): suspect its power supply or heat, "
                         "not the network.")
    lines.append(f"  The listening station needs {STATION_MSPS:g} MSPS. Per-second detail: seconds.csv; "
                 "events: events.csv.")
    return "\n".join(lines)


def _t(v):
    return "-" if v is None else f"{v:.0f}"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--device", default="packed:192.168.3.2", help="the radio (default packed:192.168.3.2)")
    p.add_argument("--rates", type=float, nargs="+", default=[5, 10, 15, 18, 20, 21.6],
                   help="MSPS, in the order run (default 5 10 15 18 20 21.6)")
    p.add_argument("--each", type=parse_duration, default=parse_duration("10m"),
                   help="time at each rate (default 10m)")
    p.add_argument("--rest", type=parse_duration, default=parse_duration("30s"),
                   help="pause between rates (default 30s)")
    p.add_argument("--hang", type=float, default=60, help="no samples for this long = hung, s (default 60)")
    p.add_argument("--no-reboot", action="store_true", help="on a hang, stop instead of rebooting the board")
    p.add_argument("--pattern", action="store_true",
                   help="iqstream's test pattern instead of the radio: the board's CPU and network only")
    p.add_argument("--gain", default="40", help="RF gain (default 40)")
    p.add_argument("--out", help="output folder (default recordings/ratesoak_<UTC time>)")
    args = p.parse_args()
    signal.signal(signal.SIGTERM, _terminate)

    uri = args.device
    host = uri.split("?")[0].split(":", 1)[1] if uri.startswith(("ip:", "packed:")) else None
    if args.pattern and not pluto.is_packed(uri):
        sys.exit("--pattern needs a packed:<address> device (iqstream)")
    out = Path(args.out or ROOT / f"recordings/ratesoak_{utc(files=True)}")
    out.mkdir(parents=True, exist_ok=True)
    events = open(out / "events.csv", "w", buffering=1)
    events.write("time_utc,event\n")
    lock = threading.Lock()

    def log(text):
        with lock:
            print(("\r\033[K" if TTY else "") + f"{utc()}  {text}", flush=True)
            events.write(f"{utc()},\"{text}\"\n")

    def make_radio(rate):
        if args.pattern:
            from atcsdr.iqstream import PackedPluto
            return PackedPluto(uri, CENTER, rate, args.gain, test_rate=rate / 1e6)
        buf = (1 << 19) if pluto.is_packed(uri) else max(1 << 14, int(rate * 0.05))
        return pluto.make(uri, CENTER, rate, args.gain, buffer_size=buf)

    board = Board(host)
    total = len(args.rates) * args.each + (len(args.rates) - 1) * args.rest
    print(f"Rate soak: {uri}{' (test pattern)' if args.pattern else ''}, "
          f"{' '.join(f'{r:g}' for r in args.rates)} MSPS, {span(args.each)} each, about {span(total)} in all.\n"
          f"Board over SSH: {'yes' if board.shell else 'no (' + board.why + ')'}; "
          f"on a hang: {'stop' if args.no_reboot else 'reboot it and carry on'}.\nSaving to {out}/", flush=True)

    soak = Soak(make_radio, out, host, board, args.each, args.rest, args.hang, not args.no_reboot, log)
    stop = threading.Event()
    started = time.time()
    try:
        results = soak.run(args.rates, stop)
    except KeyboardInterrupt:
        results = []
    soak.close()
    head = [f"Rate soak {utc(started)} to {utc()}, {uri}" + (" (test pattern)" if args.pattern else "")
            + f", gain {args.gain}, {span(args.each)} a rate",
            f"board reboots it didn't ask for: {soak.board_reboots}"]
    text = summary(results, head) if results else "\n".join(head + ["(stopped before any rate finished)"])
    print("\n\n" + text)
    (out / "summary.txt").write_text(text + "\n")


if __name__ == "__main__":
    main()
