# netmon

A field-testing kit for cellular sites. A Raspberry Pi 3B with a 5" 800x480 touchscreen
(DFRobot DFR0550-V2), plugged into a Teltonika RUT200 in a carry case, shows how
good the mobile signal is where you are standing, and whether it actually carries
traffic. It is for choosing where to put a MOVUS gateway (and so its FitMachines).

It shows the RUT200's **RSSI, RSRP, RSRQ and SINR**, each rated Excellent to Poor,
plus **latency**, **packet loss** and **HTTP and HTTPS** checks. A **survey** command
records a named spot and adds a summary row to a CSV for the site report.
Python, Tkinter, SQLite, in under 1 GB of RAM.

```
● ONLINE  Internet (1.1.1.1)                  ● SURVEY Pump room 42s  3m  16:43:49
┌── PI HEALTH ────── OK ─┬── LATENCY ──────── OK ─┬── CELLULAR ─────────────── OK ─┐
│ user@hostname  Ethernet│ 38.8 ms      Internet  │ Good                       LTE │
│ 192.168.X.X            │ avg 41.1 p95 62.7 …    │ Telstra                        │
│ 52 °C        up 3d 4h  │ ╭─╮                    │ RSSI       -67 dBm  Good       │
│ power OK · SD OK       │ ─╯ ╰──────────         │ RSRP       -89 dBm  Good       │
│ cpu      ██░░░░   12%  │   ▮  ▮▮      ▮ (loss)  │ RSRQ       -11 dB   Good       │
│ ram      ███░░░   38%  │                        │ SINR        14 dB   Good       │
│ sd       ██░░░░ 21G free                        │ speed   12.3↓ 4.10↑ · 5m       │
│ wear est ▌░░░░░   0.4% │                        │                                 │
├── JITTER ─┬── PACKET LOSS ┬── DNS ──┬── HTTP ──┬── HTTPS ──┬── LINK ─────────────┤
│ 2.4 ms    │ 0 %           │ 24 ms   │ 88 ms    │ 212 ms    │ 100 Mbps            │
├── TARGETS ───────────────────────────────────────────────────────────────────────┤
│ TARGET    HOST          NOW   AVG   P95   JIT  LOSS%    1H     24H  STATE        │
│ RUT200    192.168.1.1   0.9   1.1   1.7   0.2      0   100     100  OK           │
│ Internet  1.1.1.1      38.8  41.1  62.7   4.4      0   100     100  OK           │
│ Google    8.8.8.8      40.9  43.3  63.6   4.0      0   100     100  OK           │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## Install

On the Pi:

```bash
git clone <this repo> ~/netmon && cd ~/netmon && bash scripts/install.sh
```

The installer is idempotent. It installs `python3-tk`, builds a virtualenv,
enables unprivileged ICMP, creates the history directory, adds a desktop
autostart entry, and finishes by running the self-test.

> If you copied these files from Windows, the shell scripts may have CRLF line
> endings and will fail with `bad interpreter`. Fix once with
> `sudo apt install dos2unix && dos2unix scripts/*.sh`.

Then:

```bash
python -m netmon              # dashboard (collector runs inside it)
python -m netmon --windowed   # same, in a window — useful over VNC
python -m netmon --headless   # collector only, no display
python -m netmon --selftest   # check the environment and probe once
python -m netmon --report     # availability summary from the stored history
```

To update later, run this on the Pi. It pulls the latest changes for the current
branch, updates Python packages if needed, and restarts netmon. It never discards
local edits; if one conflicts with an update, it stops and says so.

```bash
bash scripts/update.sh
```

On the panel: **tap the header** for a menu (run a speed test, exit), and **tap
anywhere else** to change the time window. With a keyboard or over VNC: `←`/`→` or
`1`–`4` for the window, `b` for a speed test, `f` for fullscreen, `q` to quit.

---

## Setting up the field kit

1. **Connect the Pi's Ethernet port to a LAN port on the RUT200.** The router is
   the Pi's default gateway, so `host: auto` finds it.
2. **Make sure SSH is on** in the RUT200's web interface (System → Administration →
   Access Control), for the LAN. The user is `root` and the password is the
   router's admin password.
3. **Save that password on the Pi**, in a file outside the repository that only your
   user can read. It must not go in `config.yaml`, which is tracked in git:

   ```bash
   mkdir -p ~/.config/netmon && install -m 600 /dev/null ~/.config/netmon/rut200-password
   ```

   ```bash
   nano ~/.config/netmon/rut200-password
   ```

   Type the password on one line, save, and exit. To use an SSH key instead, leave
   the file out and add the Pi's public key to the RUT200.
4. **Check it:** `.venv/bin/python -m netmon --selftest` prints a `cellular` line
   with the operator, network type and four readings, or the reason it failed.

The signal is read with Teltonika's `gsmctl` (`-q` RSSI, `-W` RSRP, `-M` RSRQ, `-Z`
SINR, `-o` operator, `-t` network type), every 10 s. These flags come from
Teltonika's documentation and have not yet been tried against a real RUT200 here;
if a reading stays `--`, run `gsmctl -W` on the router over SSH and send the output.

### Surveying a spot

With the dashboard running, put the case where the gateway might go, leave it
still, and run (over SSH, or with a keyboard):

```bash
bash scripts/survey.sh "Pump room"
```

It records 60 s (or `bash scripts/survey.sh "Pump room" 120`), shows
`● SURVEY Pump room` in the panel's header meanwhile, then prints a summary and
appends a row to `~/netmon-surveys.csv`: the averaged RSSI, RSRP, RSRQ and SINR,
latency, jitter, loss, HTTP and HTTPS success, and an overall rating of **Good**,
**Fair** or **Poor** with a one-line recommendation. Copy the CSV off with `scp`
for the site report.

### How the signal is rated

Each reading is rated against three thresholds in `config.yaml`; anything below
the last is Poor:

| Reading | Excellent | Good | Fair | Poor |
|---|---|---|---|---|
| RSSI | ≥ −65 dBm | ≥ −75 | ≥ −85 | below |
| RSRP | ≥ −80 dBm | ≥ −90 | ≥ −100 | below |
| RSRQ | ≥ −10 dB | ≥ −15 | ≥ −20 | below |
| SINR | ≥ 20 dB | ≥ 13 | ≥ 0 | below |

These are the bands commonly used for LTE. The overall rating is the worse of RSRP
(signal strength) and SINR (signal cleanliness); RSRQ is shown but not counted,
because it drops whenever the cell is busy. On 3G, RSSI stands in. A survey's
rating also takes in loss, latency and the HTTP/HTTPS results, so a strong signal
that does not carry traffic is not rated Good.

### Mobile data

On a SIM, everything netmon sends is billed. With the defaults, pings to two
internet targets once a second use roughly 30 MB a day, and the HTTP/HTTPS
checks about 20 MB a day; the RUT200 ping stays on the LAN and costs nothing.
Speed tests do not run on a schedule: one test uses tens of MB, so run them from
the menu where you need one.

## The header

The header is one plain-English verdict. It walks outward from the Pi and reports the first thing broken, since everything beyond it is only
broken as a consequence:

| Verdict | Meaning | Look at |
|---|---|---|
| `LINK DOWN` | no carrier on the interface | cable, Wi-Fi |
| `NO IP ADDRESS` | no DHCP lease | router, DHCP |
| `NO ROUTE` | an address but no default gateway | network config |
| `LAN FAULT` | the router does not answer | your network |
| `ISP / UPSTREAM FAULT` | the router answers, nothing past it does | your provider |
| `DNS FAULT` | pings work, names do not resolve | DNS settings |
| `NO CELL SIGNAL` | the RUT200 has no mobile service | location, SIM, antenna |
| `TCP FAULT` | pings work, TCP connections do not | firewall, filtering |
| `WEB FAULT` | pings work, an HTTP or HTTPS check fails | filtering, captive portal |
| `WEAK CELL SIGNAL` | online, but the signal is rated Poor | move the kit or add an antenna |
| `NO MODEM DATA` | online, but the RUT200's signal cannot be read | SSH password, SSH enabled |

---

## What it measures, and why these definitions

Latency and the cellular signal fill the top row, beside the Pi's own health. The
Pi health tile also shows `user@hostname`, the IP address and the connection type,
so you can read off what to `ssh` to.

| Metric | How it is measured | Where it comes from |
|---|---|---|
| **Latency** | round-trip time of each ICMP echo, 1 Hz | `icmplib` |
| **Packet loss** | echoes sent − answered, over a rolling 60-round window | `icmplib` |
| **Jitter** | mean absolute difference between *consecutive* RTTs | derived |
| **Cellular** | RSSI, RSRP, RSRQ, SINR, operator and network type of the RUT200, every 10 s | `gsmctl` over SSH |
| **HTTP / HTTPS** | a timed GET to each URL, every 30 s; HTTPS checks the certificate | `asyncio`, `ssl` |
| **Speed** | capacity, by filling the link — on demand only | `speedtest-cli` or `iperf3` |
| **TCP** | real SYN/SYN-ACK/ACK handshake time, retransmit rate | `asyncio`, `/proc/net/snmp` |
| **DNS** | a timed lookup through the system resolver, every 15 s | `getaddrinfo` |
| **Link** | carrier, negotiated speed, Wi-Fi signal | sysfs, `/proc/net/wireless`, `psutil` |
| **Availability** | answered echoes ÷ sent echoes, over 1 h and 24 h | SQLite |
| **Error rate** | `errin+errout+dropin+dropout` per second, and as a share of packets | `psutil` |
| **Outages** | count over 24 h and the last one's length; survives restarts | SQLite |
| **Pi health** | SoC temperature, under-voltage and throttling flags, CPU, RAM, uptime | sysfs, `vcgencmd`, `psutil` |
| **SD card** | free space, total written, estimated wear, filesystem errors, read-only state | `disk_usage`, `/sys/fs/ext4`, `/proc/mounts` |

A few definitions, to be explicit:

**A speed test is the only thing that fills the link.** It runs only when you ask,
and the charts shade the period of each test, so the latency spike it causes is
not mistaken for a network problem.

**Jitter is the mean consecutive delta, not the standard deviation.** It is
packet *delay variation* — what actually breaks a voice call. A link with a
steady 200 ms RTT has high latency and near-zero jitter.

**Loss is counted per round, not per window-average.** A burst where 2 of 5
echoes come back is 40 % loss for that round, so partial loss is visible rather
than smeared.

**SD wear is an estimate.** Consumer SD cards keep their wear-levelling data inside
their own controller and do not report it to Linux, so real wear cannot be read.
`wear est` is the total ext4 has written to the card, as a share of `card size x
probes.system.sd_rated_cycles`. It starts from when the filesystem was created, so
it misses earlier use of the card, and the rating is only a rough allowance. Treat
it as a trend. `SD READ-ONLY` and `SD ... errors` are the real warning signs: back
the card up and replace it.

**One lost echo is not an alarm.** At one echo a second over a 60-second window,
a single lost echo is 1.67 %, so the warning starts at 2 % (two lost echoes).

**Availability is not rounded to 100 %.** 99.974 % is about four outage-minutes
a day; rounding it away hides exactly the thing being watched.

---

## Configuration

Everything lives in `config.yaml`; every key has a working default and unknown
keys are reported at startup rather than ignored. The parts worth changing:

```yaml
targets:
  - { name: RUT200,   host: auto,    primary: false }   # auto = default gateway
  - { name: Internet, host: 1.1.1.1, primary: true  }   # primary drives the big tiles

probes:
  ping:      { interval: 1.0, count: 1, loss_window: 60, outage_after: 3 }
  cellular:  { host: auto, user: root, password_file: ~/.config/netmon/rut200-password }
  web:       { targets: [{ name: HTTPS, url: "https://www.gstatic.com/generate_204" }] }
  bandwidth: { method: speedtest, scheduled: false }    # or iperf3

thresholds:
  latency_warn_ms: 40     # amber
  latency_crit_ms: 120    # red
  loss_warn_pct: 2.0
```

Pinging the RUT200 *and* something external is the useful pattern: when both
go red the problem is between the Pi and the router; when only the external one
does, it is the cellular link or beyond.

### Capacity test: prefer iperf3

`speedtest` measures the whole path to the internet, takes ~30 s, and is the
heaviest thing this program does. If you have any always-on machine on the LAN,
run `iperf3 -s` there and use it instead — it measures your own link, finishes
in seconds, and costs almost no memory:

```yaml
probes:
  bandwidth:
    method: iperf3
    iperf3_server: "192.168.1.50"
```

### What a Pi 3B can measure

The Pi 3B's Ethernet is 100 Mbps (about 94 Mbps in practice) and shares the USB 2.0
bus; its Wi-Fi is 2.4 GHz only and usually slower still. A capacity test reports the
slower of your line and the Pi, so on a faster plan it reads about 94 Mbps however
fast the line is. Through the RUT200, the cellular link is usually the slower of
the two, so the Pi is rarely the limit. Latency, loss, jitter,
DNS and the signal readings are not affected either way.

---

## Running it unattended

**With the panel attached** (the normal case): the installer's autostart entry
runs the dashboard when the desktop session starts. Enable desktop autologin
first — `sudo raspi-config` → System Options → Boot / Auto Login → Desktop
Autologin. The installer turns screen blanking off through `raspi-config`, and
`scripts/start-dashboard.sh` also disables it under X11. It can start before the
network is up: the interface and gateway follow the default route once there is one.

**Headless**: `bash scripts/install.sh --headless-service` installs
`systemd/netmon-collector.service` for the current user and enables it.

> Do **not** run the collector service and the dashboard at the same time. The
> dashboard collects too, so both running means every target is probed twice and
> two processes write the same SQLite file.

### Unprivileged ICMP

netmon never needs root. On Linux, a process may open an ICMP *datagram* socket
if its group is inside `net.ipv4.ping_group_range`; the installer opens that
range for everyone:

```bash
echo 'net.ipv4.ping_group_range = 0 2147483647' | sudo tee /etc/sysctl.d/99-netmon-icmp.conf
sudo sysctl -p /etc/sysctl.d/99-netmon-icmp.conf
```

If that is not available, netmon falls back to the system `ping` binary on its
own — slower, one process per round, but it works. `--selftest` says which
backend is in use.

---

## Resource use and the SD card

Measured on a Pi 3B+, the 3B's close sibling: roughly 60–70 MB resident for the whole thing (one Python
process, Tk, ~1800 samples per series in memory) and a few percent of one core
at the default 1 Hz. Capacity tests are the only heavy moment.

SD cards die from small frequent writes, so the history is deliberately
conservative:

* inserts are buffered and committed once every 5 s, not per sample;
* 1 Hz raw rows are folded into per-minute aggregates and deleted after 6 hours,
  so the file reaches a steady size (a few MB) instead of growing; each rollup
  reads only the minutes that are new, in a worker thread, so it neither rewrites
  old rows nor delays the probes;
* WAL journaling with `synchronous=NORMAL` — a power cut can cost the last few
  seconds of samples and nothing else.

Set `general.db_path` to a USB stick if you want to be stricter, or raise
`probes.ping.interval` to 2–5 s if you do not need per-second resolution.

---

## Layout of the code

```
netmon/
  __main__.py      CLI: dashboard / --headless / --selftest / --report / --survey
  config.py        YAML over dataclass defaults, with guard rails
  verdict.py       the header's plain-English diagnosis
  signal_quality.py  Excellent / Good / Fair / Poor ratings for the cell signal
  survey.py        record a named spot and append a summary to the survey CSV
  collector.py     asyncio scheduler in a background thread
  state.py         in-RAM history + the snapshot the UI reads
  storage.py       SQLite: buffered writes, rollup, purge, availability
  probes/
    ping.py        latency, loss, jitter   (icmplib, system ping fallback)
    iface.py       throughput, errors, address, link state, Wi-Fi signal
    tcp.py         handshake time, retransmits
    dns.py         timed lookup through the system resolver
    cellular.py    the RUT200's signal, via gsmctl over SSH
    web.py         HTTP and HTTPS checks
    system.py      Pi temperature, under-voltage, throttling, CPU, RAM utilisation, SD card wear estimate and state change to Read-Only
    bandwidth.py   capacity (speedtest / iperf3), in a worker thread
  ui/
    theme.py       dark palette, status levels, fonts
    widgets.py     canvas charts and tiles — no matplotlib
    app.py         the 800x480 layout
```

The collector runs in a background thread and the dashboard in the Tk main
thread; they share one `LiveState` behind a lock, and the UI only ever reads
copied snapshots. One process means one interpreter on a 1 GB board, and
`--headless` covers the no-screen case.

The charts are hand-drawn on a Tk canvas because a matplotlib redraw costs
tenths of a second and tens of megabytes on this hardware. Samples are bucketed
into one column per ~2 px and drawn as a min/max range band behind a mean line,
so a 30-minute window does not alias its spikes away. Every y axis starts at
zero.

---

## Troubleshooting

| Symptom | Cause |
|---|---|
| everything reads NO REPLY | ICMP blocked — run `--selftest`, check the sysctl above |
| `ModuleNotFoundError: tkinter` | `sudo apt install python3-tk` (and the venv needs `--system-site-packages`) |
| cellular tile says `SSH login refused` | wrong password in `~/.config/netmon/rut200-password` |
| cellular tile says `SSH is off on the router` | enable SSH for the LAN in the RUT200's Access Control page |
| cellular tile says `router's SSH key changed` | a different RUT200: `rm ~/.local/share/netmon/rut200_known_hosts` |
| cellular readings stay `--` | run `gsmctl -q` and `gsmctl -W` on the router and compare |
| HTTPS says `cert error` | a captive portal or filtering proxy is intercepting traffic |
| survey says netmon is not running | start the dashboard first: the survey only reads its measurements |
| capacity test always fails | `pip install speedtest-cli`, or switch to `method: iperf3` |
| `UNDER-VOLTAGE` or `power dipped` in the Pi health tile | use a better power supply; it can cause network errors too |
| `SD READ-ONLY` or `SD ... errors` in the Pi health tile | the card may be failing: back it up and replace it |
| `SD written` shows `--` | the root filesystem is not ext4, so there is no write total to read |
| `power unknown` in the Pi health tile | `vcgencmd` missing or not permitted — add the user to the `video` group |
| screen blanks after 10 min | `sudo raspi-config nonint do_blanking 1`, then reboot |
| `bad interpreter` on a script | CRLF line endings — `dos2unix scripts/*.sh` |

---

## The display

The DFRobot DFR0550-V2 is a 5" 800x480 IPS panel with 5-point capacitive touch. It
connects with the supplied ribbon cable to the Pi's DISPLAY (DSI) port and draws its
power from the Pi. Set the backlight with the small dial on the back of the panel.

netmon only needs a desktop session at 800x480. `python -m netmon --selftest` lists
the framebuffers it can see and the session type.

| Symptom | Cause |
|---|---|
| panel stays blank | check the ribbon at both ends; DFRobot publishes no `config.txt` lines for the V2 |
| touch weak or not responding | check the power supply, and that the resolution is 800x480; DFRobot's FAQ also suggests trying an older OS |
| `screen is ...x... but the layout needs` in the log | the desktop is not running at 800x480: check the display settings |
