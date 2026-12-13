# EZPP — Easy Power Profiler

A low-cost current and power profiler for battery-powered devices (built for
nRF52 and ESP32 LoRa mesh nodes), made from inexpensive modules around a
**Teensy 4.0**, with a Windows app for control, live view and analysis.

> **Status: milestones 1–3.** The firmware streams the ACS724 fast path and
> the INA3221 precise path over USB, with manual range switching (LOW / MID /
> HIGH). The app shows both traces live, joins the three shunt ranges into one
> accurate trace, and reports current, voltage and power. Auto-ranging,
> recording and the rest of the design are next (see [Roadmap](#roadmap)).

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

The firmware starts in **HIGH**. In a lower range, a current above the range
saturates the fine channel; the app then automatically uses the next channel
that still carries the current (in LOW, a 122 mA transmit pulse is measured
on CH2). Automatic switching arrives in milestone 4.

The other pins are already reserved for later milestones; see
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
*IDN?            → OK EZPP,teensy40,13024871,0.2.0
INA?             → OK 1,0,0          (1 = INA3221 found)
INA:READ?        → OK 1.240,0.880,0.000,4.976,4.968,4.960
                   (shunt mV on CH1–CH3, then bus volts: handy for checking wiring)
RANGE MID        → OK
ACS:RATE 50000   → OK
SIM ON           → OK      (on-device test signal instead of the sensors)
STREAM START     → OK
```

All commands are listed in [`docs/spec.md` §3](docs/spec.md#3-command-protocol-command-port).

## App

Needs Python 3.10 or newer.

```bash
pip install -e app            # add [dev] for the test tools: pip install -e "app[dev]"
ezpp                          # or: python -m ezpp
ezpp --sim                    # start straight away with the built-in simulator
```

- **Simulator (no hardware):** pick it in the device list. It speaks the same
  protocol as the Teensy and produces a LoRa-mesh-node waveform (sleep, BLE
  spikes, 122 mA transmit, 6 mA receive).
- **On-device test signal:** connect to the real Teensy, tick the box, press
  Start. The firmware sends the same synthetic waveform, which tests the USB
  link and the app without any sensor attached.
- **Range:** pick LOW / MID / HIGH in the toolbar, also while streaming.
- **Traces:** amber is the ACS724 (fast, shows every spike), blue is the
  INA3221 (slower, ~460 readings/s, but far more accurate). The Now, Average
  and Minimum cards use the INA3221 when it is present; Peak always uses the
  ACS724, because only it is fast enough to catch short spikes.
- **Zero:** removes the ACS724's offset. With an INA3221 it lines the ACS724
  up with the INA3221, so the device under test can stay on; without one,
  switch the device off first. Full calibration arrives in milestone 6.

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
| 4 | Auto-ranging, DUT power switch | Range lane, invalid-sample marking | |
| 5 | LTC4150, markers, DUT serial-log capture | Events, serial-log pane, rules | |
| 6 | Calibration in EEPROM | Calibration wizard | |
| 7 | | `.h5` recording, reopening, fast zoom | |
| 8 | Triggers on the device | Fusion, states, capture modes | |
| 9 | | Export, Compare, Windows `.exe` | |
