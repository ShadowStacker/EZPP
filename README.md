# EZPP — Easy Power Profiler

A low-cost current and power profiler for battery-powered devices (built for
nRF52 and ESP32 LoRa mesh nodes), made from inexpensive modules around a
**Teensy 4.0**, with a Windows app for control, live view and analysis.

> **Status: milestones 1–2.** The firmware streams the ACS724 fast current
> path over USB, and the app connects, plots it live and shows basic stats.
> The accurate INA3221 path, auto-ranging, recording and the rest of the
> design are next (see [Roadmap](#roadmap)).

## Repository layout

| Path | What |
|---|---|
| [`docs/spec.md`](docs/spec.md) | **The contract**: USB protocol, commands, capability descriptor, recording format |
| [`firmware/`](firmware) | Teensy 4.0 firmware (PlatformIO) |
| [`app/`](app) | PC app (Python, PySide6 + pyqtgraph) |

## Hardware for milestones 1–2

You only need the Teensy 4.0 and the ACS724 module. Without the ACS724 you
can still test everything with the **on-device test signal** (below).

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
*IDN?            → OK EZPP,teensy40,13024871,0.1.0
ACS:RATE 50000   → OK
SIM ON           → OK      (on-device test signal instead of the ADC)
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
- **Zero:** with the device under test switched off, press Zero to remove the
  ACS724's offset. Full calibration arrives in milestone 6.

Run the tests with `pytest app`.

## Roadmap

| # | Firmware | App | Status |
|---|---|---|---|
| 1 | Dual Serial, commands, status packets | Protocol decoder, simulator, connect | ✅ |
| 2 | ACS724 sampling (timer-triggered ADC) | Live plot, stats | ✅ |
| 3 | INA3221 driver + INA packets | Calibration conversion, range joining | |
| 4 | Range FETs + auto-ranging | Range lane, invalid-sample marking | |
| 5 | LTC4150, markers, DUT serial-log capture | Events, serial-log pane, rules | |
| 6 | Calibration in EEPROM | Calibration wizard | |
| 7 | | `.h5` recording, reopening, fast zoom | |
| 8 | Triggers on the device | Fusion, states, capture modes | |
| 9 | | Export, Compare, Windows `.exe` | |
