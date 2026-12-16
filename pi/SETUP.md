# Raspberry Pi listening station: setup from a blank SD card

This guide takes a new Raspberry Pi 5 and a Pluto clone and turns them into a station that
records all 43 Bay Area airband channels for days at a time. It covers flashing the SD card,
wiring, giving the radio a fixed address, installing this repository, remote access with
Raspberry Pi Connect, the checks to run, and how to start and watch a multi-day collection.

It takes about an hour and a half of hands-on time, plus a 30-minute test run at the end.
For what each script does in detail, see the [README](../README.md).

## Contents

1. [What you need](#1-what-you-need)
2. [How the station works](#2-how-the-station-works)
3. [Flash Raspberry Pi OS onto the SD card](#3-flash-raspberry-pi-os-onto-the-sd-card)
4. [Assemble and wire](#4-assemble-and-wire)
5. [First boot](#5-first-boot)
6. [Raspberry Pi Connect (remote access)](#6-raspberry-pi-connect-remote-access)
7. [Give the radio a fixed Ethernet address](#7-give-the-radio-a-fixed-ethernet-address)
8. [Install the code and configure the Pi](#8-install-the-code-and-configure-the-pi)
9. [Load the streamer onto the radio (iqstream)](#9-load-the-streamer-onto-the-radio-iqstream)
10. [Checks before a long run](#10-checks-before-a-long-run)
11. [Run a multi-day collection](#11-run-a-multi-day-collection)
12. [Troubleshooting](#12-troubleshooting)
13. [Quick reference](#13-quick-reference)

---

## 1. What you need

| Item | Notes |
|---|---|
| Raspberry Pi 5 (4 GB or 8 GB) | The receiver uses all four cores. |
| Official Raspberry Pi **active cooler** | Four busy cores heat a Pi 5 quickly, and a hot Pi throttles and falls behind. |
| Official Raspberry Pi **27 W USB-C power supply** | Needed so the Pi can supply enough USB current to power the radio (see [4.3](#43-powering-the-radio-from-the-pi-the-ferrite-usb-cable)). |
| microSD card, **64 GB or larger**, A2 class | Recordings take about 1 GB per day or less, but leave plenty of room. |
| Pluto clone: Zynq 7020 + AD9361 (HamGeek style) | Has two USB-C ports (**USB 2.0** and **UART + JTAG**) and a gigabit **RJ45** port. |
| **Ferrite-choked USB-A to USB-C cable** | Powers the radio from the Pi. The ferrite keeps the Pi's electrical noise out of the radio. |
| Cat 6 (or 5e) Ethernet cable, short | Carries the samples from the radio to the Pi. |
| Airband antenna: vertical quarter-wave, about 60 cm (24 in), with SMA coax | Goes on the radio's **RX1** port. |
| A computer with an SD card reader | For flashing the card. |
| Wi-Fi with internet access | The Pi's Ethernet port is taken by the radio, so internet and remote access go over Wi-Fi. |
| *(First boot only, optional)* monitor, micro-HDMI cable, USB keyboard and mouse | Needed if the Wi-Fi uses a username and password (enterprise Wi-Fi such as eduroam). |
| *(Optional)* a plain USB-C data cable | For configuring the radio, if the ferrite cable turns out to be power-only. |

## 2. How the station works

```
antenna -> radio (digitizes 118-137 MHz at 20 MSPS)
        -> Ethernet (about 80 MB/s of raw samples, through iqstream)
        -> Pi: split into 800 channels, demodulate the 43 ATC channels, one squelch per channel
        -> one MP3 per transmission (plus a cleaned copy), UTC-stamped, in recordings/
```

- **The radio** is a Pluto-compatible SDR. It digitizes 20 MHz of the airband at once, enough
  to cover every Bay Area tower, ground and approach channel in a single window.
- **Ethernet, not USB, carries the samples.** USB 2.0 tops out near 8 MSPS. The full band needs
  20 MSPS, which only the gigabit Ethernet link can carry. The radio's built-in streamer
  (`iiod`) can't sustain that rate, so this project sends a small streamer of its own,
  **iqstream**, to the radio's memory each time a recording starts.
- **USB carries only power.** The radio gets 5 V from one of the Pi's USB ports through the
  ferrite cable.
- **The Pi** does all the signal processing (cores 0 and 1 run the receiver, core 3 writes
  MP3s) and stores the recordings on the SD card.
- **Wi-Fi** gives the Pi its internet connection, clock sync and Raspberry Pi Connect, so
  you can check on a run from any browser.

Addresses used throughout this guide:

| Device | Interface | Address |
|---|---|---|
| Pi | `eth0` (cable to the radio) | `192.168.3.1/24`, static, no gateway |
| Radio | RJ45 | `192.168.3.2`, netmask `255.255.255.0` |
| Pi | `wlan0` (Wi-Fi) | from your network (DHCP) |
| Radio over USB (only if the USB cable carries data) | USB network | `192.168.2.1` (factory default) |

## 3. Flash Raspberry Pi OS onto the SD card

**OS choice: Raspberry Pi OS (64-bit), the Desktop edition.** This is the current stable
release, based on **Debian 13 "Trixie"**. The Desktop edition (rather than Lite) gives you a
graphical desktop, which Raspberry Pi Connect can screen-share, and it comes with Connect
preinstalled. The "Full" edition only adds office and education apps the station doesn't
need.

1. On your computer, install **Raspberry Pi Imager** from
   <https://www.raspberrypi.com/software/> and open it.
2. **Device:** *Raspberry Pi 5*.
3. **Operating system:** *Raspberry Pi OS (64-bit)*, the top entry. Its description should
   say it's a port of Debian Trixie with the Raspberry Pi Desktop.
4. **Storage:** the microSD card. Check that it's the card and not another drive, because
   it will be erased.
5. **Customisation:** Imager offers to customise the OS settings. Accept and fill in:

   | Setting | Value |
   |---|---|
   | Hostname | e.g. `atc-pi` (then reachable on the local network as `atc-pi.local`) |
   | Username / password | e.g. `pi` and a strong password. The examples below assume `/home/pi`. |
   | Wi-Fi | your network's name and password, and the right country |
   | Locale | your time zone and keyboard layout. Recordings are named in UTC regardless. |
   | Remote access | turn on **SSH** with password authentication (a backup way in on the local network) |
   | Raspberry Pi Connect | turn it on if your Imager version offers this step. Otherwise set it up after first boot ([section 6](#6-raspberry-pi-connect-remote-access)). |

   > **Enterprise Wi-Fi (eduroam and similar):** Imager can only store networks that use a
   > single password. For networks that need a username and password, skip the Wi-Fi field.
   > Join the network from the desktop's network menu on first boot, with a monitor and
   > keyboard attached.

6. **Write**, confirm, and wait for the write and verification to finish. Then eject the
   card.

## 4. Assemble and wire

### 4.1 Cooler and card

1. Fit the active cooler: peel the backing off the thermal pads, push its two pins into the
   Pi's mounting holes, and plug its fan lead into the 4-pin **FAN** connector.
2. Insert the flashed microSD card (contacts facing the board).

### 4.2 Wiring diagram

![Station wiring: Pi 5 powered by the 27 W supply; Cat 6 Ethernet from the Pi to the radio's RJ45; ferrite USB cable from a black USB 2.0 port on the Pi to the radio's USB 2.0 Type-C port; antenna on RX1; internet over Wi-Fi](wiring.svg)

| From | To | Cable | Purpose |
|---|---|---|---|
| Wall outlet | Pi **USB-C power** port | Official 27 W supply | Powers the Pi |
| Pi **Ethernet** | Radio **RJ45** | Cat 6 | Sample data, configuration, iqstream |
| Pi **USB 2.0 (black)** port | Radio **USB 2.0** Type-C port | **Ferrite USB-A to USB-C** | Powers the radio |
| Radio **RX1** | Antenna | SMA coax | Airband signal |
| *(none)* | Radio **UART + JTAG** port | leave empty | Serial console only |
| *(none)* | Pi **USB 3.0 (blue)** ports | leave empty | They radiate more noise |

**Order:** connect everything except the Pi's power supply, then plug the supply in last.
The radio starts when the Pi does. It takes about 30 seconds to boot, until its LED blinks
steadily.

You can wire everything now. The radio won't answer on Ethernet until it has the address
`192.168.3.2`, which you set in [section 7](#7-give-the-radio-a-fixed-ethernet-address).

### 4.3 Powering the radio from the Pi: the ferrite USB cable

Some background, because getting this wrong causes the hardest problems to diagnose.

**Why a ferrite.** Every cable attached to a radio acts as an antenna. The Pi's processor,
memory, USB controller and the switching regulators in both power supplies give off
broadband electrical noise. Without a choke, the USB cable picks that noise up and carries it
straight into the radio's power input and ground, right next to its RF front end. The result
is a raised noise floor or steady "carriers" on some channels, which make weak aircraft
inaudible or hold squelches open. A ferrite core around the cable chokes off noise currents
that flow along the cable's outside, at VHF, while passing the DC power untouched.

- Use the **ferrite-choked USB-A to USB-C cable** for the radio's power. Don't substitute an
  ordinary phone cable.
- Put the ferrite **at the radio end**. If the cable has a ferrite at each end, keep both. If
  you're adding a clip-on ferrite, snap it on within a few centimetres of the radio's USB-C
  plug. If the core is big enough, loop the cable through it two or three times.
- Plug it into the radio's **USB 2.0** Type-C port. The **UART + JTAG** port is a serial
  console and stays empty.
- Plug the Pi end into a **black USB 2.0 port**, not a blue USB 3.0 one. USB 3.0 transfers
  radiate wideband noise, and the station has nothing that needs USB 3.0 speed.
- Keep the USB and Ethernet cables short and away from the antenna coax, and keep the
  antenna away from the Pi.
- Don't power the radio from a separate phone charger. Cheap chargers are noisy, and a second
  supply can create a ground loop through the Ethernet cable.

**Why the 27 W supply matters.** A Pi 5 limits the total current on its USB ports to
**600 mA** unless its power supply confirms over USB-C that it can deliver 5 A. The official
27 W supply does, and the limit rises to **1.6 A**. A Zynq 7020 + AD9361 board can draw close
to an amp while streaming, so on a lesser supply the radio may brown out or reboot under
load. You'll check this in [section 10](#10-checks-before-a-long-run).

**If the ferrite cable also carries data**, the radio additionally appears on the Pi as a USB
device: a `PlutoSDR` drive and a USB network link with the radio at `192.168.2.1`. That's
harmless, because the station's scripts use the Ethernet address saved in `pi/pluto.conf`.
It's also handy: [section 7](#7-give-the-radio-a-fixed-ethernet-address) uses that drive to
set the radio's Ethernet address.

## 5. First boot

1. Plug in the 27 W supply. The first boot takes a couple of minutes while the Pi expands the
   file system and applies your Imager settings. It may restart once by itself.
2. Get a terminal on the Pi in any of these ways:
   - **Monitor and keyboard:** log in to the desktop and open *Terminal*.
   - **SSH from a computer on the same network:** `ssh pi@atc-pi.local`.
   - **Raspberry Pi Connect**, if you turned it on in Imager: see
     [section 6](#6-raspberry-pi-connect-remote-access).
3. Check that the release is Trixie and the system is 64-bit:

   ```sh
   cat /etc/os-release | grep -E 'PRETTY_NAME|VERSION_CODENAME'   # ... Debian GNU/Linux 13 (trixie)
   uname -m                                                       # aarch64
   ```

4. Bring everything up to date, and install `git` and `tmux`. `tmux` keeps a long run going
   after you disconnect.

   ```sh
   sudo apt update && sudo apt full-upgrade -y
   sudo apt install -y git tmux
   sudo reboot
   ```

5. After the reboot, check that the clock is synchronised. Every clip and log is named by UTC
   time.

   ```sh
   timedatectl          # "System clock synchronized: yes"
   ```

## 6. Raspberry Pi Connect (remote access)

[Raspberry Pi Connect](https://www.raspberrypi.com/documentation/services/connect.html) is
Raspberry Pi's free remote-access service. The Pi keeps an outgoing connection to Raspberry
Pi's relay, and you open the Pi from any browser at <https://connect.raspberrypi.com>. Nothing
needs to be opened on the network the Pi is on, and it works from anywhere. It gives you:

- **Remote shell:** a terminal on the Pi, in the browser. This is all a collection needs.
- **Screen sharing:** the Pi's desktop, in the browser.

The `rpi-connect` package is preinstalled on the Desktop edition.

### 6.1 Sign in the Pi

**From the desktop:** click the Connect icon in the top-right of the taskbar, choose
**Turn On Raspberry Pi Connect**, then **Sign In**. A browser opens. Sign in with your
Raspberry Pi ID (or create one), name the device, e.g. `atc-pi`, and confirm.

**From a terminal** (over SSH, for example):

```sh
rpi-connect on           # start the service (if the Imager step didn't)
rpi-connect signin       # prints a link: open it on any device, sign in, name the Pi
rpi-connect status       # signed in, with screen sharing and remote shell listed
```

If it says the command isn't found (on a Lite image, say), install it first:
`sudo apt install -y rpi-connect`.

### 6.2 Keep Connect running after a reboot

Connect runs as a service of your user account, so it only runs while that user is logged
in. The Desktop edition logs your user in automatically at boot, which covers this. To keep
Connect running even if auto-login is off or no desktop starts, turn on "lingering" for your
user:

```sh
loginctl enable-linger      # your user's services start at boot without a login
```

Reboot once and confirm the Pi shows as online at <https://connect.raspberrypi.com>.

### 6.3 Connect from your laptop

1. Go to <https://connect.raspberrypi.com> and sign in with the same Raspberry Pi ID.
2. Your Pi is listed under **Devices**. Choose **Connect via → Remote shell** for a terminal,
   or **Screen sharing** for the desktop.

Notes:

- **A browser tab closing ends that shell.** Start long jobs inside `tmux`
  ([section 11](#11-run-a-multi-day-collection)) and they keep running. Reattach any time with
  `tmux attach`.
- **Screen sharing needs a desktop session.** If it isn't offered with no monitor attached,
  use the remote shell, which needs nothing.
- **Connect is for shell and screen access, not file transfer.** Copy recordings off with
  `rsync` or `scp` from a computer on the same network, or with a USB drive
  ([11.5](#115-copy-the-recordings-off)).
- **Anyone with your Raspberry Pi ID can open the Pi.** Use a strong password and turn on
  two-factor authentication for the ID.

## 7. Give the radio a fixed Ethernet address

The radio reads its network settings from a `config.txt` file on a small USB drive that it
presents when plugged into a computer. Set its Ethernet address to `192.168.3.2` once, and it
keeps it. You only need to do this for a new radio, or after a firmware update or factory
reset.

1. Get the radio's USB drive up:
   - **If the ferrite cable carries data:** with the radio plugged into the Pi as wired, a
     `PlutoSDR` drive appears on the Pi's desktop, mounted under `/media/pi/PlutoSDR`.
   - **If not:** temporarily connect the radio's **USB 2.0** port to the Pi, or to any
     computer, with a plain USB-C data cable.
2. Open `config.txt` on that drive and set, under `[NETWORK]`:

   ```ini
   [NETWORK]
   ipaddr_eth = 192.168.3.2
   netmask_eth = 255.255.255.0
   ```

   Leave the other lines as they are. From a terminal on the Pi:

   ```sh
   nano /media/pi/PlutoSDR/config.txt      # edit, Ctrl-O to save, Ctrl-X to quit
   ```

3. Save, then **eject** the drive (the eject icon in the desktop file manager, or
   `sudo eject /media/pi/PlutoSDR`). The radio applies the settings and reboots, which takes
   about 30 seconds.
4. If you used a temporary data cable, put the ferrite power cable back.

**Tuning range.** A stock ADALM-PLUTO's AD9363 tunes only 325 MHz–3.8 GHz and has to be
unlocked for airband. The clone's AD9361 already covers 70 MHz–6 GHz, so normally there's
nothing to do. The setup script checks it by tuning 120 MHz. If that check fails, follow
[Pluto: unlock the tuning range](../README.md#pluto-unlock-the-tuning-range) in the README.

## 8. Install the code and configure the Pi

Run this section from a terminal that does **not** go over the Pi's Ethernet port: a
Connect remote shell, SSH over Wi-Fi, or the desktop. The setup takes over `eth0` for the
radio, and refuses to run from an SSH session on that port.

### 8.1 Clone the repository

```sh
cd ~
git clone https://github.com/Andrew-Ji10/ATC_SDR.git
cd ~/ATC_SDR
```

### 8.2 Run the setup script

```sh
bash pi/setup.sh --pluto 192.168.3.2 --eth-ip 192.168.3.1/24
```

It takes 5–10 minutes the first time and does the following:

1. **System packages** with `apt`: Python, numpy, scipy, the libiio radio library and its
   tools (`iio_info`), `lame` for MP3s, `sshpass` for logging into the radio, and the
   RTL-SDR tools (for optional ADS-B).
2. **The Ethernet port:** with `--eth-ip`, it creates a NetworkManager connection named
   `pluto-link` that gives `eth0` the static address `192.168.3.1/24`. It has **no gateway**,
   so internet traffic keeps going over Wi-Fi and only traffic for `192.168.3.x` uses the
   cable. It comes back by itself after every reboot.
3. **USB permissions** (a udev rule) so the radio can be used over USB without `sudo`. This
   is only needed for configuration.
4. **A Python environment** in `~/ATC_SDR/.venv` with noisereduce (cleaned clips), numba
   (the compiled receiver), pyModeS (ADS-B), pytest, and Zig's C compiler (to build
   iqstream).
5. **Builds iqstream** into `build/` ([section 9](#9-load-the-streamer-onto-the-radio-iqstream)).
6. **Saves the radio's address** in `pi/pluto.conf` (`PLUTO="ip:192.168.3.2"`). Every
   other `pi/` script reads it from there, so you never type it again.
7. **Checks** everything: the Python modules, `lame`, a ping to the radio, opening it
   through libiio, and that it tunes 120 MHz.

It ends with **"Everything is ready"** or a list of what failed. You can re-run it at any
time: it only adds what's missing. Run just the checks with:

```sh
bash pi/setup.sh --check
```

If it added your user to the `plugdev` group, log out and back in (or reboot) before using
an RTL-SDR.

### 8.3 Confirm the link by hand (optional)

```sh
nmcli connection show pluto-link | grep -E 'ipv4.addresses|never-default'
ping -c 3 192.168.3.2                         # replies in well under 1 ms
iio_attr -u ip:192.168.3.2 -C | grep model    # ad9361-phy,model: ad9361
ssh root@192.168.3.2                          # the radio's shell; password: analog
```

## 9. Load the streamer onto the radio (iqstream)

Nothing is permanently flashed to the radio. That's deliberate:

- `pi/build_iqstream.sh` (run by setup) cross-compiles
  [radio/iqstream/iqstream.c](../radio/iqstream/iqstream.c) on the Pi into
  `build/iqstream-armhf`, a static binary for the radio's 32-bit ARM processor.
- Each time a recording starts, the Pi logs into the radio over SSH as `root` (default
  password `analog`, via `sshpass`). If the radio's copy is missing or out of date, the Pi
  copies the binary to the radio's **RAM** (`/tmp`) and starts it.
- A radio reboot erases it, and the next recording copies it again. The radio's flash and
  firmware are never touched.

Rebuild after pulling code changes to iqstream (setup does this too):

```sh
bash pi/build_iqstream.sh
```

Then check the whole path, which takes about 2 minutes:

```sh
pi/iqstream_test.sh
```

This tests, in order: a loopback on the Pi (every sample checked exactly); the radio sending a
test pattern at 21.6 MSPS (the network alone); then the radio's real samples at 19.2 and
21.6 MSPS. The report is in `recordings/iqstream_<time>/report.txt`. Everything at
20 MSPS and above should show essentially 100% of samples received.

*(Optional)* To skip the password prompt for the radio, install an SSH key on it:
`ssh-copy-id root@192.168.3.2`. The key lives in the radio's RAM file system on stock
firmware, so it may not survive the radio rebooting. The scripts fall back to the password
either way.

## 10. Checks before a long run

Do these with the antenna in its final position.

### 10.1 Power, temperature and the test suite (5 minutes)

```sh
vcgencmd get_throttled       # throttled=0x0: no under-voltage or throttling, ever since boot
vcgencmd measure_temp        # idle with the active cooler: about 40-50 C
df -h ~                      # free space on the SD card
cd ~/ATC_SDR && .venv/bin/python -m pytest -q     # about a minute; no radio needed
```

Anything other than `throttled=0x0` means under-voltage or overheating: check that it's the
27 W supply, and that the cooler's fan lead is plugged in.

### 10.2 Pick the RF gain (10 minutes, in the daytime)

```sh
pi/gain_sweep.sh
```

This switches the radio's gain every 2 seconds across live traffic and compares the SNR of the
same transmissions at each gain. It recommends a `--gain` in
`recordings/gain_sweep_<time>/report.txt`. Run it in the daytime, when the towers are busy.
The default gain is 40 dB. Note the recommendation for [section 11](#11-run-a-multi-day-collection).

### 10.3 A 30-minute run of the real thing

```sh
pi/atc_listen.sh 30m --gain <recommended gain>
```

At the end, read `recordings/listen_<UTC time>/summary.txt`:

- **uptime** should be close to 100%: seconds fully received and kept up with.
- **reconnects** should be 0.
- **storage** projects the space used per day, week and month. Multiply by the length of the
  planned run and check it fits on the card with plenty to spare.
- `vcgencmd get_throttled` should still be `0x0`.

### 10.4 Optional: stability soak (overnight)

These tell you whether the radio or the link drops out over hours, before you trust it
with days:

```sh
pi/rate_soak.sh                # several sample rates, 10 min each: stalls, link drops, radio hangs
pi/board_watch.sh 8h           # the radio's health with no streaming: is it stable when idle?
```

## 11. Run a multi-day collection

The collection is `pi/atc_listen.sh` with a long duration: all 43 channels, a plain and a
cleaned MP3 for each transmission, and a health log every second. Durations look like `90s`,
`30m`, `8h`, `1d`, `3d`, or `0` for "until stopped".

### 11.1 Start it inside tmux

A Connect remote shell (or SSH session) ends when you close it, and so does anything running
in it. Run the collection in a **tmux** session, which keeps going on the Pi on its own:

```sh
tmux new -s atc                             # a new session named atc
cd ~/ATC_SDR
pi/atc_listen.sh 3d --gain <recommended gain>
```

It prints where it's saving (`recordings/listen_<UTC time>/`). A status line then shows the
share of samples received, how busy the receiver is, the clips saved and the CPU temperature,
with a line for each transmission.

**Detach** and leave it running: press `Ctrl-b`, then `d`. You can now close the browser tab
or SSH session.

### 11.2 Watch the radio alongside (recommended)

A second tmux window can log the radio's own health (its uptime, temperatures, memory,
Ethernet errors, kernel messages). If the stream ever dies, this shows what the radio was
doing at the time:

```sh
tmux attach -t atc
# Ctrl-b then c: a new window
cd ~/ATC_SDR && pi/board_watch.sh 3d --streaming
# Ctrl-b then d: detach again
```

Its output goes in `recordings/boardwatch_<UTC time>/`.

### 11.3 Check on it

From any browser, open a remote shell through Connect and:

```sh
tmux attach -t atc                      # see the live status. Ctrl-b d to leave it running.
tmux ls                                 # is the session still there?
tail -n 5 ~/ATC_SDR/recordings/listen_*/health.csv   # the last few seconds of health
ls ~/ATC_SDR/recordings/listen_*/clips | wc -l       # clips so far
df -h ~                                 # free space
vcgencmd measure_temp; vcgencmd get_throttled
```

In `health.csv`, `stream_pct` should sit near 100, `receiver_busy` well under 1.0, and
`reconnects` should stay flat. If the radio or link drops, the receiver reconnects by itself
and records the event in `events.csv`.

### 11.4 Stop it and read the results

The run stops on its own at the end of its duration. To stop it early, attach and press
`Ctrl-c`. It still writes the summary. Either way, the folder
`recordings/listen_<UTC time>/` holds:

| File | Contents |
|---|---|
| `clips/` | one MP3 per transmission, e.g. `2026-11-01T03-12-05.250Z_120.500MHz_SFO_Twr.mp3` |
| `clips_clean/` | the same clips with the static reduced |
| `transmissions.csv` | every transmission: time, frequency, channel, length, strength |
| `health.csv` | one row per second: % of samples received, receiver load, backlog, drops, reconnects, CPU temperature |
| `events.csv` | reconnects and other events |
| `summary.txt` | start and stop times, uptime, per-channel traffic, storage, gain and squelch settings, and the LiveATC archive slots the run covers (to compare with [radio/liveatc_compare.py](../radio/liveatc_compare.py)) |

**A power cut or reboot ends the run, and it does not restart by itself.** Afterwards, start
a new one as in 11.1. The clips recorded up to that point are kept.

### 11.5 Copy the recordings off

From a computer on the same network as the Pi:

```sh
rsync -av --progress pi@atc-pi.local:ATC_SDR/recordings/listen_2026-12-16T18-00-00Z ./
```

Or plug a USB drive into the Pi and copy the folder from the desktop's file manager.

## 12. Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `no ping reply from 192.168.3.2` | Radio not booted yet (wait 30 s), Ethernet cable not seated, the radio's `config.txt` not saved or not ejected ([section 7](#7-give-the-radio-a-fixed-ethernet-address)), or `pluto-link` not up: `nmcli connection up pluto-link`. |
| Setup refuses: "This SSH session runs over eth0" | You're connected over the Ethernet port. Use Wi-Fi, Pi Connect or the desktop. |
| `won't tune to 120 MHz` | The radio is in AD9363 mode. See [Pluto: unlock the tuning range](../README.md#pluto-unlock-the-tuning-range). |
| Radio reboots or drops out under load; `vcgencmd get_throttled` isn't `0x0` | Not enough power: use the official 27 W supply. The radio must be on the Pi's USB through the ferrite cable, not a hub. |
| High noise floor, or steady carriers on some channels | Electrical noise getting in: check the ferrite is on and at the radio end, the radio is on a black USB 2.0 port, nothing is in the blue ports, and the antenna is away from the Pi. `pi/characterize.sh` lists channels whose noise floor sits far above the rest. |
| `can't log into the radio with a key, and sshpass isn't installed` | Re-run `bash pi/setup.sh`. |
| `stream_pct` below 100, or `receiver_busy` near 1.0 | The Pi is falling behind: check the temperature and throttling (cooler fan plugged in?), and that nothing else heavy is running. |
| The Pi doesn't show online in Connect after a reboot | `rpi-connect status`; `rpi-connect on`; `loginctl enable-linger`; check Wi-Fi with `nmcli device status`. `rpi-connect doctor` tests the connection to the relay. |
| Clip names have the wrong time | The clock isn't synchronised: check `timedatectl`, and that Wi-Fi has internet access. |
| No `PlutoSDR` drive on the Pi | The ferrite cable is power-only. Use a USB-C data cable for [section 7](#7-give-the-radio-a-fixed-ethernet-address). |

## 13. Quick reference

```sh
# one-time
git clone https://github.com/Andrew-Ji10/ATC_SDR.git ~/ATC_SDR && cd ~/ATC_SDR
bash pi/setup.sh --pluto 192.168.3.2 --eth-ip 192.168.3.1/24
pi/iqstream_test.sh
pi/gain_sweep.sh

# any time
bash pi/setup.sh --check
pi/atc_listen.sh 30m --gain 40              # short test

# multi-day collection
tmux new -s atc
pi/atc_listen.sh 3d --gain 40               # Ctrl-b d to detach
tmux attach -t atc                          # check on it later

# Pi Connect
rpi-connect status | on | signin | doctor
```
