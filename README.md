# EZPP — Easy Power Profiler

A low-cost current and power profiler for battery-powered devices (built for
nRF52 and ESP32 LoRa mesh nodes), made from inexpensive modules around a
**Teensy 4.0**, with a Windows app for control, live view and analysis.

> **Status: all nine milestones done (version 1.0.0).** The firmware streams the ACS724 fast path and
> the INA3221 precise path over USB, switches ranges by itself (auto-ranging)
> or on command, controls the DUT's power with an overcurrent cut-off,
> time-stamps what the DUT does (its serial log, four marker inputs, the
> LTC4150 coulomb counter) and keeps a calibration in its EEPROM. The app
> shows both traces live, joins the three shunt ranges into one accurate
> trace, lines the DUT's log up with the current (UART rules turn log lines
> into events), cross-checks the charge three ways, has a calibration wizard,
> records to `.h5` files that reopen with fast zoom from hours down to single
> samples, fuses both current paths into one trace, names power states, and
> captures around device triggers like an oscilloscope; recordings export to
> CSV, Parquet, JSON and images, and compare side by side. There is a
> Windows `.exe`. Not yet tested on real hardware: see [Roadmap](#roadmap).

## Repository layout

| Path | What |
|---|---|
| [`docs/spec.md`](docs/spec.md) | **The contract**: USB protocol, commands, capability descriptor, recording format |
| [`firmware/`](firmware) | Teensy 4.0 firmware (PlatformIO) |
| [`app/`](app) | PC app (Python, PySide6 + pyqtgraph) |

## Hardware

Everything is optional except the Teensy: the firmware uses whatever it finds,
and the **on-device test signal** (below) exercises the whole chain without
any sensor.

### ACS724 (fast path)

```
ACS724 VCC  ── Teensy VIN (5 V from USB)
ACS724 GND  ── Teensy GND
ACS724 OUT  ── 10 kΩ ──┬── Teensy pin 14 (A0)        ← never connect OUT directly:
                       ├── 20 kΩ ── GND                it swings up to 4.5 V and the
                       └── 1 nF ── GND                 Teensy pins are 3.3 V only
Teensy VIN  ── 10 kΩ ──┬── Teensy pin 15 (A1)        (5 V supply monitor, ×½)
                       └── 10 kΩ ── GND
ACS724 IP+ / IP−  in series with the device you are measuring
```

### INA3221 (precise path) and range switching

```
INA3221 VCC ── Teensy 3.3V          INA3221 SDA ── Teensy pin 18
INA3221 GND ── Teensy GND           INA3221 SCL ── Teensy pin 19
(address 0x40: A0 pin to GND, the default on most modules)

Current path, all on the high side, in this order:
DUT supply + ─ polyfuse ─ LTC4150 ─ CH1 0.1 Ω ─ CH2 1 Ω ─ CH3 10 Ω ─ ACS724 ─ DUT +
```

- **Shunts:** most INA3221 modules come with 0.1 Ω (`R100`) on all three
  channels. Replace CH2 with 1 Ω and CH3 with 10 Ω. If you fit different
  values, change `kInaShuntOhm` in [`firmware/src/config.h`](firmware/src/config.h):
  the app reads them from the device.
- **Bypass FETs:** across CH2's 1 Ω (with an SS14 Schottky) and across CH3's
  10 Ω (with a BAT54). Each is an AO3401 P-FET across the shunt, gate pulled up to the
  upstream side with 10 kΩ, pulled down by a 2N7002 whose gate goes to the
  Teensy through 100 Ω. Teensy **pin 4 = BYP_LO** (shorts the 10 Ω),
  **pin 5 = BYP_MID** (shorts the 1 Ω). Pin high = shunt bypassed.

| Range | Pin 4 | Pin 5 | Measured on | Good for | Resolution |
|---|---|---|---|---|---|
| LOW | low | low | CH3, 10 Ω | up to ~6 mA (16 mA full scale) | 4 µA |
| MID | high | low | CH2, 1 Ω | up to ~100 mA | 40 µA |
| HIGH | high | high | CH1, 0.1 Ω | up to ~1 A (lowest voltage drop) | 400 µA |

The firmware starts in **HIGH**, manual. In a lower range, a current above
the range saturates the fine channel; the app then uses the next channel that
still carries the current (in LOW, a 122 mA transmit pulse is measured on CH2).

**Auto-ranging** (`RANGE AUTO`, while streaming) uses both sensors: the
ACS724 trips the range up within about 0.2 ms when a spike would overload the
shunt (above 12 mA in LOW, 140 mA in MID), and the INA3221 moves it up past
6 mA / 90 mA, or down after the current stayed below 4 mA / 60 mA for 5 ms.
Details in [`docs/spec.md` §3.1](docs/spec.md#31-auto-ranging-m4).

### DUT power switch

A third AO3401 + 2N7002 pair, last in the current path (after the ACS724),
driven by Teensy **pin 6** (high = DUT on). The DUT is switched on as soon as
the firmware starts. While streaming, the firmware switches it off within
about 0.2 ms if the current passes the limit (`DUT:LIMIT`, default 1000 mA).
Without the FET fitted, pin 6 simply does nothing.

### What the DUT is doing: serial log, markers, LTC4150

The DUT's ground must be the Teensy's ground (it already is if the INA3221 is
fitted: its bus inputs need it). Signals from the DUT are 3.3 V logic: the
Teensy 4.0's pins are **not 5 V tolerant**.

```
DUT TX (serial log)  ── 1 kΩ ── Teensy pin 0 (RX1)      pin 1 stays unconnected
DUT GPIOs            ── 1 kΩ ── Teensy pins 20–23 (markers M0–M3)
LTC4150 INT ── Teensy pin 2       LTC4150 POL ── Teensy pin 3
LTC4150 VIO ── Teensy 3.3V        LTC4150 GND ── Teensy GND
```

- **Serial log:** turn on *Capture* in the app's UART log tab (or `UART ON`),
  at the DUT's baud rate (115200 for Meshtastic). Each line is time-stamped
  with the arrival of its first character. The RX pin has no pull-up and
  pin 1 is never driven, so the capture feeds no current into the DUT, and a
  switched-off DUT is not powered through its TX pin.
- **Markers:** make the DUT's firmware set a GPIO while it is in a state you
  want to see (radio on, a task running). Every edge is time-stamped in an
  interrupt. Turn on only the inputs that are wired (*Rules & markers…* in the
  app, or `MARK:EN`): they have no pull resistors, so they draw nothing from
  the DUT, and an unconnected one floats.
- **LTC4150** (e.g. the SparkFun breakout, 0.05 Ω): sits right after the polyfuse in the current
  path (see the diagram above). It ticks once per 0.1707 mAh, independently of
  everything else, so over a long run it checks the INA3221 and ACS724
  totals. Leave its INT/CLR jumper closed so INT pulses by itself.

### Trigger in and out

Teensy **pin 8** gives a 100 µs high pulse on every device trigger (to start
an oscilloscope or another logger); **pin 9** is an external trigger input
(3.3 V logic, pulled down). See [`docs/spec.md` §3.3](docs/spec.md#33-triggers-m8).

The remaining pins are reserved for later milestones; see
[`firmware/src/config.h`](firmware/src/config.h).

## Firmware

Install [PlatformIO](https://platformio.org/install) (the VS Code extension is
easiest, or `pip install platformio`), then:

```bash
cd firmware
pio run -e teensy40 -t upload     # build and flash (press the Teensy button if asked)
pio test -e native                # unit tests on your PC, no hardware needed
```

The Teensy appears as **two COM ports**: one for text commands, one for the
binary data stream. You can talk to the command port with any serial terminal
(e.g. `pio device monitor`):

```
*IDN?            → OK EZPP,teensy40,13024871,1.0.0
INA?             → OK 1,0,0          (1 = INA3221 found)
INA:READ?        → OK 1.240,0.880,0.000,4.976,4.968,4.960
                   (shunt mV on CH1–CH3, then bus volts: handy for checking wiring)
RANGE AUTO       → OK      (or LOW / MID / HIGH for a fixed range)
DUT:PWR CYCLE 500 → OK     (DUT off for 0.5 s, then on again)
ACS:RATE 50000   → OK
SIM ON           → OK      (on-device test signal instead of the sensors)
SIM:LOAD 50      → OK      (adds 50 mA to the test signal: watch it range up)
UART:BAUD 115200 → OK
UART ON          → OK      (capture the DUT's serial log)
UART:LAST?       → OK DEBUG | 00:00:19 19 [RadioIf] Started Tx (id=0x3f2a9c11 len=48)
TRIG:SRC CURRENT → OK      (device trigger: current rises above 50 mA …)
TRIG:LEVEL 50    → OK
TRIG:ARM         → OK      (… pulses pin 8 and sends an EVENT TRIGGER)
MARK:EN 3        → OK      (use marker inputs M0 and M1)
LTC?             → OK 2,2,0
CAL:GET?         → OK {"version":1,"source":"eeprom",...}   (the calibration, see the wizard below)
STREAM START     → OK
```

All commands are listed in [`docs/spec.md` §3](docs/spec.md#3-command-protocol-command-port).

## App

**Windows:** download `EZPP-<version>-windows.zip` from the
[Releases](https://github.com/ShadowStacker/EZPP/releases) page (or, between
releases, from the `ezpp-windows` artifact of the latest CI run), unzip it
anywhere and run `EZPP\EZPP.exe`. No Python needed. `EZPP.exe --self-test
report.txt` checks an installation without hardware.

**From source** (any OS), with Python 3.10 or newer:

```bash
pip install -e app            # [dev]: tests; [parquet]: Parquet export; [exe]: build the .exe
ezpp                          # or: python -m ezpp
ezpp --sim                    # start straight away with the built-in simulator
```

- **Simulator (no hardware):** pick it in the device list. It speaks the same
  protocol as the Teensy and produces a LoRa-mesh-node waveform (sleep, BLE
  spikes, 122 mA transmit, 6 mA receive).
- **On-device test signal:** connect to the real Teensy, tick *Test signal*, press
  Start. The firmware sends the same synthetic waveform, which tests the USB
  link and the app without any sensor attached.
- **Range:** AUTO, or a fixed LOW / MID / HIGH, also while streaming. In AUTO
  the box shows the range in use, e.g. "Range AUTO · MID".
- **Range lane** (under the plot): which range was in use when (green LOW,
  blue MID, amber HIGH), red ticks where an INA3221 reading could not be used
  because it straddled a range switch, and a dark-red strip while the DUT was
  switched off (a red marker where an overcurrent fault hit).
- **DUT on / off, Power cycle:** the DUT power switch. After an overcurrent
  fault the button turns red; press it to switch the DUT on again.
- **Traces:** amber is the ACS724 (fast, shows every spike), blue is the
  INA3221 (slower, ~460 readings/s, but far more accurate). The Now, Average
  and Minimum cards use the INA3221 when it is present; Peak always uses the
  ACS724, because only it is fast enough to catch short spikes.
- **UART log** (bottom tabs): the DUT's serial log, with each line's level and
  the UART rules it matched. *Capture* and the baud rate are the device's
  settings. Click a line to show that moment on the plot (the view stops
  following; *● Live* goes back). *Rules & markers…* edits the rules (with
  Meshtastic and MeshCore presets and a box to try a line) and names the
  marker inputs. A matching line becomes an event: a label on the UART lane,
  a dashed line on the plot, a row in the **Events** tab, which lists
  everything (rule matches, marker edges, range switches, DUT power, faults,
  LTC4150 ticks).
- **Lanes** under the range lane: UART (a tick per line, rule names), one per
  marker input (named, e.g. "M0 TX"), and LTC4150 ticks.
- **Charge cross-check:** charge since Start from the INA3221 (the
  reference), the ACS724 and the LTC4150. The LTC4150 is coarse (one tick per
  0.1707 mAh), so it agrees to within a tick; it says *waiting* until it can.
- With the simulator (or *Test signal*), the simulated node also prints a
  Meshtastic-style log and drives M0 (transmit), M1 (receive) and M2 (BLE
  spikes), so all of this can be tried without hardware.
- The app remembers the rules, marker names and capture settings.
- **Device › Calibrate…:** a six-step wizard. You need a multimeter and a few
  resistors (0.1 % if you can; e.g. 1 kΩ, 390 Ω, 100 Ω, 47 Ω, 22 Ω 1 W at
  3.3 V). Step 1 measures every channel's offset with the DUT switched off;
  steps 2–4 lock the LOW, MID and HIGH ranges while you type in what the
  multimeter (in series with a resistor) shows, and fit each shunt's gain;
  step 5 fits the ACS724 from the same points; step 6 saves to the device's
  EEPROM. Skipped steps keep their values. The device still sends raw
  readings: the app applies the calibration, so recordings can be
  reprocessed. The status bar shows its date ("uncalibrated" until then).
  The simulator is deliberately 0.3–0.7 % off and has a "Simulator: load"
  box in the wizard, so you can try it without hardware.
- **● Rec** records everything that arrives (both current paths raw, events,
  the serial log, the descriptor, calibration and settings) to an `.h5` file
  in `Documents/EZPP` (you can change the folder, and name the DUT). The
  button shows the time and size while recording; press it again or stop the
  stream to finish. About 375 MB per hour at 100 kSPS. The file is flushed
  every second and can be opened while it is still growing; a crash loses at
  most the last second or two. Format: [`docs/spec.md` §6](docs/spec.md#6-recording-format-h5-format-10-m7).
- **Capture modes** (the ● Rec dialog): *Continuous*; *Triggered*, like an
  oscilloscope: a window (e.g. 200 ms before to 2 s after) around each
  trigger, which is a device trigger (current rises above / falls below a
  level, stays above for longer than, a pulse shorter than; a marker input;
  the external input), a UART rule or the DUT being switched on, optionally
  "and then within 500 ms: UART rule tx-start", with hold-off and single /
  normal re-arm; *Interval* (e.g. 10 s every 15 min); *Battery run-down*
  (1-second statistics until the DUT voltage falls below a cut-off, for days).
  Stop conditions: duration, captures, charge used, V_DUT, a UART rule, free
  disk. Presets: TX burst, Boot sequence, Brown-out hunt, Overnight sleep
  audit, Battery run-down. Between captures only the raw samples are
  dropped; statistics, events and the log are kept, so charge totals have
  no gaps.
- **Fused trace** (amber): both current paths in one. The ACS724 (fast,
  every spike, but ~3 mA of noise and an offset that drifts) is shifted onto
  the INA3221 (accurate to µA, but slow), and where the current is steady the
  INA3221's value is used. Click the legend to show the INA3221 (blue) or the
  raw ACS724 (purple) on their own. Zoomed far out in a recording, the band
  is each bin's ACS724 range moved onto the INA3221 mean.
- **Power states** (*Analysis › Power states…*): current bands such as TX
  ≥ 50 mA, RX 5–50 mA, Sleep < 100 µA, optionally tied to a marker input or
  to the time between two UART rules, with a minimum duration. The state lane
  and the **States** tab show time, average current and charge per state for
  the span on screen, live and in recordings.
- **File › Open recording…** opens a recording in its own window: wheel to
  zoom, drag to pan, *Fit all*. Zoomed out it reads a pre-computed overview,
  zoomed in the raw samples, so an hour-long file stays instant. Cards show
  the visible span's average, minimum, peak, charge, energy and voltage; the
  lanes, UART log and Events work as in the live view (click a line to
  centre it). UART rules are re-run with your current rules, so improving
  them improves old recordings too. The *Captures* tab lists the captures
  (click to zoom to one); *Discharge* plots the DUT voltage against the
  charge used (for run-downs).
- **Export…** (in a recording's window): the whole recording, the visible
  window, a *Selection A → B* (tick it, then drag the span; the cards then
  show the selection) or each capture to its own file, as CSV (1 kHz rows
  with min/max, every sample, per second or per power-state stretch; units,
  delimiter and columns to choose; events as a second file), Parquet (from
  source with `pip install -e "app[parquet]"`), a summary JSON (averages,
  totals, states, battery life), the UART log with the current at each
  line, a plot image (PNG or SVG), or a trimmed `.h5`.
- **File › Compare recordings…:** pick A and B, align them on a UART rule
  (e.g. tx-start), a marker's rising edge, the triggers or the start, and
  see both currents averaged over their cycles, plus average and sleep
  current, charge per cycle, cycle period, peak, battery life and each
  state's share of the charge. *Export comparison* writes a CSV and a PNG.
- **Zero:** removes the ACS724's offset. With an INA3221 it lines the ACS724
  up with the INA3221, so the device under test can stay on; without one,
  switch the device off first. Use it for the ACS724's drift; the wizard
  does the full calibration.

Run the tests with `pytest app`.

### Bench test (real hardware)

`ezpp-bench` walks through a check of a freshly built EZPP and writes a
Markdown report plus a JSON file with every number. Close the app first (only
one program can open the ports), put a steady load in the current path (a
resistor is ideal) and run:

```bash
ezpp-bench                 # asks before each step; --sim for a dry run
```

It checks the firmware version and that the INA3221 answers, tests the USB
link with the on-device test signal, zeroes the ACS724 with the DUT off, then
for each load you connect measures in HIGH, MID and LOW and checks the current
direction (IN+/IN− swapped), the shunt values (a 0.1 Ω left on CH2 or CH3 shows
up as a 10× error), the bypass FETs, and that the ACS724 agrees with the
INA3221. With two or more loads it also fits the ACS724's gain and offset.
Suggested loads at 3.3 V: 330 Ω (≈ 10 mA: all three shunts compared in LOW),
68 Ω (≈ 50 mA: CH2 against CH1 in MID) and 10 Ω (≈ 330 mA, a 2 W resistor:
HIGH and the ACS724 gain).

## Roadmap

| # | Firmware | App | Status |
|---|---|---|---|
| 1 | Dual Serial, commands, status packets | Protocol decoder, simulator, connect | ✅ |
| 2 | ACS724 sampling (timer-triggered ADC) | Live plot, stats | ✅ |
| 3 | INA3221 driver + INA packets, manual ranges | Conversion, range joining, INA trace | ✅ |
| 4 | Auto-ranging, DUT power switch, overcurrent cut-off | Range lane, invalid-sample marking, DUT controls | ✅ |
| 5 | LTC4150, markers, DUT serial-log capture | Events, serial-log pane, rules | ✅ |
| 6 | Calibration in EEPROM | Calibration wizard | ✅ |
| 7 | | `.h5` recording, reopening, fast zoom | ✅ |
| 8 | Triggers on the device | Fusion, states, capture modes | ✅ |
| 9 | | Export, Compare, Windows `.exe` | ✅ |
