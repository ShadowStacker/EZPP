# EZPP specification — protocol v1 and recording format v1

Status: **1.0** (milestones 1–9 implemented). This document is the contract
between the firmware (`firmware/`) and the PC app (`app/`). Change it first,
then the code. Any incompatible change bumps the protocol or format version.

---

## 1. Overview

```
Teensy 4.0  ── USB "Dual Serial" ──►  PC app
   command port (text, both ways)
   data port    (binary packets, device → PC only)
```

- All binary numbers are **little-endian**.
- All times are **int64 nanoseconds since device boot** ("device time").
- The device sends **raw** sensor values. Conversion to amps/volts happens on
  the PC, using the capability descriptor (§4) and calibration (§5). This keeps
  the firmware simple and lets recordings be reprocessed later.

## 2. Transport

The firmware is built with `USB_DUAL_SERIAL` (USB VID `0x16C0`, PID `0x048B`).
Windows shows two COM ports with no driver install.

| Port | Firmware object | Direction | Content |
|---|---|---|---|
| Command | `Serial` | both | text lines (§3) |
| Data | `SerialUSB1` | device → PC | binary packets (§2.1) |

Windows does not guarantee COM-port numbering, so the app **probes**: it sends
`*IDN?\n` on each candidate port. The command port answers; the data port
ignores all input.

Future transports (Teensy 4.1 Ethernet, ESP32 WiFi) carry the same command
lines and the same packets over two TCP connections. Nothing above the
transport changes.

### 2.1 Packet envelope (data port)

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 2 | `sync` | `0xA5 0x5A` |
| 2 | 1 | `version` | protocol major version, currently `1` |
| 3 | 1 | `type` | §2.3 |
| 4 | 2 | `length` | payload bytes, 0 … 4096 |
| 6 | 2 | `seq` | +1 per packet sent, wraps at 65535 |
| 8 | N | payload | |
| 8+N | 2 | `crc` | CRC-16/CCITT-FALSE over bytes 0 … 8+N−1 |

**CRC-16/CCITT-FALSE:** polynomial `0x1021`, initial value `0xFFFF`, no
reflection, no final XOR. Check value: CRC of ASCII `123456789` = `0x29B1`.

**Golden packet** (TIME_SYNC, seq 1, t = 1 000 000 000 ns), used by both test suites:

```
a5 5a 01 02 08 00 01 00 00 ca 9a 3b 00 00 00 00 20 aa
```

### 2.2 Receiver rules

1. Search for `A5 5A`. Read the header. If `length` > 4096 or `version` is
   unknown, skip one byte and search again.
2. Wait for the whole packet. If the CRC fails, skip one byte and search again.
3. A jump in `seq` means packets were lost: add the jump to the dropped-packet
   count and mark a gap in the affected streams. Never join across a gap
   silently.
4. Unknown packet `type` with a valid CRC: ignore it (forward compatibility).
5. A payload may be longer than the layout the receiver knows: later firmware
   adds fields only at the end. Ignore the extra bytes.

### 2.3 Packet types

| Type | Name | Since | Payload |
|---|---|---|---|
| `0x01` | HELLO | M1 | `u16 proto_version`, `u16 reserved`, then the capability descriptor as UTF-8 JSON (§4) |
| `0x02` | TIME_SYNC | M1 | `i64 t_ns` |
| `0x10` | ACS_BLOCK | M2 | see below |
| `0x11` | INA_BLOCK | M3 | see below |
| `0x20` | EVENT | M1 | `i64 t_ns`, `u8 kind`, `u8 a`, `u16 b`, `i32 value` |
| `0x30` | UART_LINE | M5 | `i64 t_ns`, `u8 flags`, `u8 reserved`, then the line as bytes (see below) |
| `0x40` | STATUS | M1 | see below |
| `0x7F` | ERROR | M1 | `u16 code`, then UTF-8 message |

**ACS_BLOCK (0x10)** — a run of evenly spaced fast-path samples:

| Field | Type | Notes |
|---|---|---|
| `t0_ns` | i64 | device time of the first sample |
| `dt_ns` | u32 | sample spacing |
| `n` | u16 | number of samples (1 … 1024) |
| `supply_raw` | u16 | ADC reading of the ACS724 supply monitor (5 V ÷ 2), 0xFFFF if not measured |
| `samples` | u16 × n | raw ADC counts of the ACS724 output (after the ×⅔ divider) |

Consecutive blocks are contiguous: block k+1 starts at `t0 + n·dt` of block
k, within the jitter of the sample timer. Samples lost to a buffer overrun are
reported as a dropped block (STATUS `overruns`), never silently.

**INA_BLOCK (0x11)** — INA3221 readings, one record per channel per
conversion cycle (normally 32 cycles per packet, or fewer every 50 ms):

| Field | Type | Notes |
|---|---|---|
| `t0_ns` | i64 | device time of the earliest record |
| `count` | u16 | number of records (≤ 340) |
| `reserved` | u16 | 0 |
| then `count` records of 12 bytes: | | |
| `dt_ns` | u32 | record time = `t0_ns + dt_ns`: the middle of the time span the value represents |
| `channel` | u8 | 1, 2 or 3 |
| `range` | u8 | range when measured: 0 LOW, 1 MID, 2 HIGH |
| `flags` | u8 | see below |
| `cycle` | u8 | conversion-cycle counter (wraps at 256); the three records of one cycle share it |
| `shunt_raw` | i16 | shunt voltage, 40 µV per count (−4096 … 4095) |
| `bus_raw` | i16 | voltage at the channel's IN− pin, 8 mV per count; 0 unless flag bit3 |

| Flag bit | Meaning |
|---|---|
| 0 `VALID` | usable: not overflowed and no range switch during the measurement |
| 1 `OVERFLOW` | shunt voltage at the end of the ADC range (`shunt_raw` ≥ 4095 or ≤ −4096) |
| 2 `RANGE_SWITCH` | the range changed during (or up to 100 µs before) the conversion cycle |
| 3 `BUS_VALID` | `bus_raw` holds a measurement |
| 4 `SIMULATED` | produced by the on-device simulator (`SIM ON`) |

The INA3221 converts continuously in the order shunt 1, bus 1, shunt 2, bus 2,
shunt 3, bus 3 (repeated `avg` times when averaging), then raises its
conversion-ready flag. The firmware notices the flag, reads the three shunt
registers first and stamps each value with the middle of its conversion window.
A cycle it notices too late to read safely is not sent; it is counted in
STATUS `ina_missed` instead. Records of a channel whose shunt is bypassed in
the current range are still sent (they read the bypass FET's share) and are
ignored when the ranges are joined (§4).

**UART_LINE (0x30)** — one line the DUT printed on its serial port (§3.2):

| Field | Type | Notes |
|---|---|---|
| `t_ns` | i64 | arrival of the line's first character |
| `flags` | u8 | bit 0 `PARTIAL`: no line end (cut at `max_line` bytes, or the DUT went quiet for 250 ms mid-line; the rest follows as the next line). bit 1 `SIMULATED` |
| `reserved` | u8 | 0 |
| text | bytes | as received, without CR / LF and NUL bytes; usually UTF-8 or ASCII, may hold ANSI colour codes |

**EVENT kinds:**

| kind | Name | a | b | value |
|---|---|---|---|---|
| 1 | RANGE | new range (0 LOW, 1 MID, 2 HIGH) | old range | 1 if auto-ranging switched, 0 if a command did |
| 2 | MARKER | input 0–3 (M0–M3) | level | edges on this input since stream start. A level report (at stream start, or when the input is enabled) repeats the count, so a jump of more than 1 means lost events |
| 3 | LTC_TICK | 1 = discharge (current towards the DUT), 0 = charge | 1 if simulated | net ticks since stream start (discharge +1, charge −1) |
| 4 | TRIGGER | source: 1 current, 2 marker, 3 external input, 4 forced | trigger count (wraps) | current in µA at the trigger (source 1, RISE / FALL), pulse width in µs (LONGER / SHORTER), else 0 |
| 5 | DUT_POWER | 0 off / 1 on | 0 | 0 |
| 6 | FAULT | fault code (below) | 0 | detail |
| 7 | STREAM | 0 stopped / 1 started | 0 | 0 |

EVENT times are when the thing happened, which can be a little before the
packet is sent (a range switch made inside the sampling interrupt, for example).

**FAULT codes:** 1 = overcurrent: the DUT was switched off; `value` is the
current in mA that tripped it (from the ACS724, so ±10 mA or so).

**ERROR (0x7F)** reports trouble the device noticed on its own while streaming,
with the same codes as the command port, e.g. `104 INA3221 I2C error (3 so far)`
(at most once a second).

**STATUS (0x40)**, sent once per second while streaming:

| Field | Type | Notes |
|---|---|---|
| `t_ns` | i64 | |
| `packets_sent` | u32 | |
| `packets_dropped` | u32 | packets the device had to discard (USB too slow) |
| `overruns` | u32 | sample blocks lost because the ring buffer was full |
| `buf_fill_permille` | u16 | ring-buffer fill, 0–1000 |
| `temp_centi_c` | i16 | MCU temperature × 100 |
| `acs_rate_hz` | u32 | current ACS sample rate |
| `ina_missed` | u32 | INA3221 cycles not delivered since stream start (fw ≥ 0.2.0) |
| `events_lost` | u32 | EVENTs dropped since stream start because the device's queue (256) was full (fw ≥ 0.4.0) |

## 3. Command protocol (command port)

- One command per line, ASCII, terminated by `\n` (a preceding `\r` is ignored).
  Maximum 255 characters.
- Keywords are case-insensitive. Queries end in `?`.
- Every command gets exactly one reply line: `OK` or `OK <data>`, or
  `ERR <code> <message>`.
- The PC sends one command at a time and waits for its reply (timeout 1 s).

**Error codes:** 100 syntax, 101 unknown command, 102 invalid argument,
103 not allowed in this state, 104 hardware error, 105 not implemented yet.

| Command | Reply | Since | Notes |
|---|---|---|---|
| `*IDN?` | `OK EZPP,<board>,<serial>,<fw>` | M1 | |
| `SYS:VER?` | `OK <proto>,<fw>` | M1 | |
| `SYS:DESC?` | `OK <json>` | M1 | capability descriptor on one line |
| `SYS:STATUS?` | `OK <sent>,<dropped>,<overruns>,<fill‰>,<temp °C>,<ina_missed>` | M1 | last field since M3 |
| `STREAM START` | `OK` | M1 | sends HELLO, EVENT STREAM=1, then data |
| `STREAM STOP` | `OK` | M1 | sends EVENT STREAM=0 |
| `STREAM?` | `OK 0` / `OK 1` | M1 | |
| `ACS:RATE <hz>` | `OK` | M2 | 1 000 … 250 000; not while streaming (103) |
| `ACS:RATE?` | `OK <hz>` | M2 | |
| `ACS:AVG <n>` | `OK` | M2 | ADC hardware averaging: 1, 4, 8, 16, 32 |
| `ACS:AVG?` | `OK <n>` | M2 | |
| `SIM ON` / `SIM OFF` | `OK` | M2 | on-device synthetic waveform instead of the ADC; for testing without sensors |
| `SIM?` | `OK 0` / `OK 1` | M2 | |
| `SIM:LOAD <mA>` | `OK` | M4 | SIM mode only: adds a constant load to the waveform (0 … 3000, decimals allowed since M6), to try out auto-ranging and the overcurrent cut-off |
| `SIM:LOAD?` | `OK <mA>` | M4 | |
| `SIM:WAVE ON` / `OFF` | `OK` | M6 | SIM mode only: OFF leaves just the `SIM:LOAD` current (a "reference resistor", for trying the calibration); default ON |
| `SIM:WAVE?` | `OK 0` / `OK 1` | M6 | |
| `RANGE LOW` / `MID` / `HIGH` | `OK` | M3 | manual range (turns auto-ranging off); allowed while streaming; sends EVENT RANGE. Starts in HIGH |
| `RANGE AUTO` | `OK` | M4 | auto-ranging (§3.1); needs the INA3221 (`ERR 103` without it) |
| `RANGE?` | `OK LOW` / `MID` / `HIGH` | M3 | the range in use, also in auto mode |
| `RANGE:AUTO?` | `OK 0` / `OK 1` | M4 | |
| `INA?` | `OK <present 0/1>,<missed>,<i2c_errors>` | M3 | |
| `INA:READ?` | `OK <sh1>,<sh2>,<sh3>,<bus1>,<bus2>,<bus3>` | M3 | latest values: shunt in mV, bus in V; for checking the wiring |
| `INA:CT <shunt_us> [<bus_us>]` | `OK` | M3 | 332, 588, 1100, 2116, 4156, 8244 (bus also 140, 204); not while streaming |
| `INA:CT?` | `OK <shunt_us>,<bus_us>` | M3 | default 588,140 |
| `INA:AVG <n>` | `OK` | M3 | 1, 4, 16, 64, 128, 256, 512, 1024; not while streaming |
| `INA:AVG?` | `OK <n>` | M3 | |
| `INA:BUS ON` / `OFF` | `OK` | M3 | measure bus voltages too (default ON); not while streaming |
| `INA:BUS?` | `OK 0` / `OK 1` | M3 | |
| `DUT:PWR ON` / `OFF` | `OK` | M4 | DUT power switch; ON also clears a fault. On at power-up. Sends EVENT DUT_POWER |
| `DUT:PWR CYCLE [<ms>]` | `OK` | M4 | off, then on again after `ms` (10 … 60 000, default 1000) |
| `DUT:PWR?` | `OK 0` / `OK 1` | M4 | |
| `DUT:LIMIT <mA>` | `OK` | M4 | overcurrent cut-off, 50 … 3000, default 1000 |
| `DUT:LIMIT?` | `OK <mA>` | M4 | |
| `DUT:FAULT?` | `OK 0` / `OK 1,<mA>` | M4 | the last overcurrent trip, until `DUT:PWR ON` |
| `LTC?` | `OK <net>,<discharge>,<charge>` | M5 | LTC4150 ticks since stream start (or power-up) |
| `MARK:EN <mask>` | `OK` | M5 | marker inputs to use, bit i = Mi (0 … 15); default 0. Newly enabled inputs send EVENT MARKER with their level |
| `MARK:EN?` | `OK <mask>` | M5 | |
| `MARK?` | `OK <m0>,<m1>,<m2>,<m3>` | M5 | levels now: `0`, `1`, or `-` for an input that is off |
| `UART ON` / `OFF` | `OK` | M5 | DUT serial-log capture on pin 0; default OFF |
| `UART?` | `OK <on>,<baud>,<lines>,<bytes>` | M5 | lines and bytes received since power-up |
| `UART:BAUD <baud>` | `OK` | M5 | 300 … 3 000 000, default 115 200, 8N1; allowed while streaming |
| `UART:BAUD?` | `OK <baud>` | M5 | |
| `UART:LAST?` | `OK <line>` | M5 | the latest complete line (`OK` alone if none), for checking the wiring without streaming |
| `CAL:GET?` | `OK <json>` | M6 | the calibration in use (§5) |
| `CAL:INA <ch> <gain> <offset_A>` | `OK` | M6 | channel 1 … 3; gain 0.8 … 1.25, offset within ±0.05 A |
| `CAL:ACS <zero_V> <sens_V_per_A>` | `OK` | M6 | 2.3 … 2.7 V, 0.3 … 0.5 V/A |
| `CAL:VBUS <gain>` | `OK` | M6 | 0.9 … 1.1 |
| `CAL:DATE <unix>` | `OK` | M6 | seconds since 1970 (the PC's clock; the device has none) |
| `CAL:NOTE <text>` | `OK` | M6 | up to 31 printable ASCII characters, e.g. the meter used |
| `CAL:DEFAULTS` | `OK` | M6 | nominal values (not saved until `CAL:SAVE`) |
| `CAL:SAVE` | `OK` | M6 | writes the calibration to EEPROM and reads it back; not while streaming (`ERR 103`: the flash write stalls sampling); `ERR 104` if it does not verify |
| `TRIG:SRC OFF` / `CURRENT` / `MARKER <0..3>` / `EXT` | `OK` | M8 | what the device trigger watches (§3.3); default OFF |
| `TRIG:COND RISE` / `FALL` / `LONGER` / `SHORTER` | `OK` | M8 | rises above, falls below, stays above for longer than, pulse shorter than |
| `TRIG:LEVEL <mA>` | `OK` | M8 | CURRENT: −3000 … 3000, default 50 |
| `TRIG:HYST <mA>` | `OK` | M8 | CURRENT: 0 … 1000, default 5 |
| `TRIG:TIME <µs>` | `OK` | M8 | LONGER / SHORTER: 1 … 60 000 000, default 1000 |
| `TRIG:HOLDOFF <ms>` | `OK` | M8 | no new trigger this long after one; 0 … 3 600 000, default 0 |
| `TRIG:MODE NORMAL` / `SINGLE` | `OK` | M8 | SINGLE disarms after the first trigger |
| `TRIG:ARM` / `TRIG:DISARM` | `OK` | M8 | |
| `TRIG:FORCE` | `OK` | M8 | a trigger now (source 4); only while streaming |
| `TRIG?` | `OK <armed>,<count>` | M8 | count since stream start |
| `TRIG:CONF?` | `OK <json>` | M8 | `{"source":"CURRENT","marker":0,"cond":"RISE","level_mA":50,"hyst_mA":5,"time_us":1000,"holdoff_ms":0,"mode":"NORMAL","armed":true,"count":3}` |

The `CAL:` setters change the calibration in use at once (it becomes
"unsaved"); a power cycle without `CAL:SAVE` brings back the saved one.

### 3.1 Auto-ranging (M4)

Auto-ranging acts while streaming (the decisions need fresh measurements).
Two paths decide; thresholds are in the descriptor (`autorange`):

- **Fast, up only.** Every ACS724 sample updates a 16-sample average (160 µs
  at 100 kSPS). Above `fast_up_mA[0]` (12 mA) the range leaves LOW, above
  `fast_up_mA[1]` (140 mA) it goes to HIGH, straight from the sampling
  interrupt. These sit below each range's full scale (16 mA, 163 mA), so a
  spike is caught before its shunt overloads for long. The ACS724's zero is
  tracked against the INA3221 whenever the current is steady, and the fast
  path waits until that has settled (about 32 steady cycles).
- **Precise, up and down.** Once per INA3221 cycle, on the joined current (§4):
  up past `up_mA` (6 mA leaving LOW, 90 mA leaving MID) or when the range's own
  shunt overflowed; down one range when the current stayed below `down_mA`
  (4 mA to LOW, 60 mA to MID) for `hold_ms` (5 ms) and the last switch is at
  least that old. Cycles that straddle a switch are ignored.

**Overcurrent cut-off:** when the ACS724's 16-sample average passes
`DUT:LIMIT`, the DUT power switch opens from the sampling interrupt and the
device sends EVENT FAULT (overcurrent) and EVENT DUT_POWER 0. Like
auto-ranging it acts while streaming; the polyfuse protects at other times.

### 3.2 Markers, LTC4150 and the DUT's serial log (M5)

All three time-stamp what the DUT does, on the same device clock as the
current, so the app can line them up with the trace. With `SIM ON` the
simulated node drives them too (in step with its waveform): M0 high while
transmitting, M1 while receiving, M2 during BLE spikes, Meshtastic-style log
lines, and LTC4150 ticks from the simulated current. LTC4150 ticks and log
lines come with `SIMULATED` set; markers only while enabled, log lines only
with `UART ON`. A switched-off DUT prints nothing and its markers stay low.

- **Markers** (M0–M3, pins 20–23, 3.3 V logic): every edge is time-stamped in
  its interrupt (well under 1 µs). A pulse too short to see both edges is
  still reported as two edges at the same time. The inputs have no pull
  resistors, so they draw no current from the DUT; an enabled input that is
  not connected floats, and one that fires more than 5000 times a second is
  switched off (ERROR 104).
- **LTC4150** (INT pin 2, POL pin 3): each INT pulse is `C_per_tick` coulombs
  (0.6144 C = 0.1707 mAh with the breakout's 0.05 Ω). Time-stamped in its
  interrupt. Far too coarse for short events (at 10 mA a tick takes a minute),
  it is an independent check on the charge over long runs.
- **Serial log** (Serial1, DUT TX → pin 0, 8N1): bytes are assembled into lines
  on the device; a line is stamped with the arrival of its first character,
  estimated to within about a millisecond. RX has no pull-up, so the
  capture feeds no current into the DUT. Lines go out only while streaming;
  `UART:LAST?` works at any time.

### 3.3 Triggers (M8)

The device checks one trigger condition while streaming, on every sample:

- **CURRENT**: the ACS724's 16-sample average (the same one the fast range
  path uses), against `TRIG:LEVEL` with `TRIG:HYST`: "high" starts at the
  level and ends below level − hysteresis (mirrored for FALL). Times are
  counted in samples, so a trigger's time is exact to the sample.
- **MARKER** / **EXT**: a marker input, or the external trigger input (pin 9,
  3.3 V logic, pulled down); high = 1.

Conditions: RISE / FALL (the crossing), LONGER (high for longer than
`TRIG:TIME`; the event is stamped with the start of the pulse, once the
time has passed), SHORTER (a high pulse shorter than `TRIG:TIME`, stamped
with its start, reported when it ends). `TRIG:HOLDOFF` ignores triggers that
close after one; SINGLE disarms after one. Each trigger is an EVENT TRIGGER
(§2.3) and a 100 µs high pulse on the trigger output (pin 8), to start other
instruments. The device only finds triggers; what to record around them is
the app's job (§6.1). The logic is `lib/ezpp_core/trigger.cpp`; the app's
simulator uses the same in Python (`app/src/ezpp/core/trigger.py`).

## 4. Capability descriptor

Sent in HELLO and returned by `SYS:DESC?`. The app builds its channel list and
conversions from it, so a new sensor needs no app-core changes.

```json
{
  "proto": 1, "fw": "0.2.0", "board": "teensy40", "serial": "13024871",
  "ranges": ["LOW", "MID", "HIGH"],
  "sensors": [
    { "id": "acs724", "kind": "fast_current", "pin": "A0",
      "adc_bits": 12, "vref_V": 3.3, "divider": 0.6667,
      "sens_V_per_A": 0.400, "zero_V": 2.5, "ratiometric": true,
      "supply_pin": "A1", "supply_divider": 0.5,
      "rate_hz": 100000, "avg": 4 },
    { "id": "ina3221", "kind": "precise_current", "present": true, "addr": 64,
      "shunt_lsb_V": 4e-05, "bus_lsb_V": 0.008, "shunt_raw_max": 4095,
      "ct_shunt_us": 588, "ct_bus_us": 140, "avg": 1, "bus_on": true,
      "cycle_us": 2184, "window_us": 588, "vdut_ch": 3,
      "channels": [
        { "ch": 1, "shunt_ohm": 0.1,  "ranges": [0, 1, 2] },
        { "ch": 2, "shunt_ohm": 1.0,  "ranges": [0, 1] },
        { "ch": 3, "shunt_ohm": 10.0, "ranges": [0] } ] },
    { "id": "ltc4150", "kind": "coulomb_counter", "int_pin": 2, "pol_pin": 3,
      "sense_ohm": 0.05, "C_per_tick": 0.614439 }
  ],
  "sim": false
}
```

**ACS724 conversion** (before calibration):

```
v_out    = raw / (2^adc_bits − 1) · vref_V / divider          # volts at the ACS724 pin
v_supply = supply_raw / (2^adc_bits − 1) · vref_V / supply_divider   (if measured)
k        = v_supply / 5.0 if ratiometric and measured, else 1
current  = (v_out − zero_V · k) / (sens_V_per_A · k)          # amps
```

**INA3221 conversion and range joining** (before calibration):

```
current_ch = shunt_raw · shunt_lsb_V / shunt_ohm                 # amps
v_dut      = bus_raw of channel vdut_ch · bus_lsb_V                # volts, if BUS_VALID
```

Each channel lists the `ranges` in which its shunt carries the current (is not
bypassed). For every conversion cycle the joined current is the channel with
the **largest** `shunt_ohm` (finest resolution) that is in circuit in the
record's range and has `VALID` set. If no channel qualifies (for example during
a range switch) the cycle is a gap. So in LOW range a 122 mA pulse that
overflows the 10 Ω channel is still measured, on the 1 Ω channel.

`present` is false when no INA3221 answered at power-up (it is true with
`SIM ON`).

**LTC4150:** charge = net ticks · `C_per_tick` coulombs (÷ 3.6 for mAh). There
is no presence flag: the chip cannot be detected until it ticks.

Since M4 the descriptor also has, at the top level:

```json
"autorange": { "up_mA": [6, 90], "down_mA": [4, 60], "fast_up_mA": [12, 140], "hold_ms": 5 },
"dut_power": { "limit_mA": 1000 }
```

and since M5:

```json
"markers": { "pins": [20, 21, 22, 23], "enabled": 0 },
"uart": { "rx_pin": 0, "on": false, "baud": 115200, "max_line": 480 }
```

and since M8:

```json
"trigger": { "out_pin": 8, "in_pin": 9, "sources": ["CURRENT", "MARKER", "EXT"] }
```

### 4.1 Fusion (M8, app)

One current trace from both paths (`app/src/ezpp/core/fusion.py`):

1. *Correction*: for every INA3221 reading, the difference to the ACS724's
   mean over the same conversion window estimates the ACS724's offset; a
   running median of 9, interpolated in time, is added to every ACS724
   sample. The fused trace thus has the INA3221's accuracy and the
   ACS724's speed.
2. *Noise gate*: where the corrected ACS724, averaged over 16 samples, agrees
   with the (interpolated) INA3221 within 4 σ of its noise, the current is
   steady and the INA3221's value is used, so µA-level currents are not
   buried in the ACS724's ~3 mA noise. Spikes and edges keep the ACS724.

Without an INA3221 the fused trace is the ACS724. Recordings keep both paths
raw; the fused trace is computed when viewed. Zoomed out (overview levels),
each bin's ACS724 envelope is moved onto the INA3221 mean.

### 4.2 Power states (M8, app)

A list of states, each a current band (optionally only while a marker input
is high, or between two UART rules) with a minimum duration
(`app/src/ezpp/core/states.py`). The fused trace, in 1 ms bins, is classified
top to bottom: a stretch gets the first state whose rule holds for at least
its minimum duration; shorter stretches fall through to the states below;
the rest is "Other". The app shows a state lane and time, average current
and charge per state.

## 5. Calibration (M6)

The device keeps sending **raw** values; the calibration lives in its EEPROM,
the app reads it on connect (`CAL:GET?`), applies it, and copies it into every
recording, so a recording can be reprocessed with a better calibration later.
The firmware uses it only for its own decisions: the ACS724 transfer sets the
fast path's trip levels and the overcurrent cut-off, and the INA3221 gains
the auto-ranging decisions.

**Model** (all applied after the conversions in §4):

```
INA3221 channel ch:  amps  = gain[ch] · raw_amps − offset_A[ch]     raw_amps = shunt_raw · shunt_lsb_V / shunt_ohm
ACS724:              zero_V and sens_V_per_A replace the descriptor's nominal values (at a 5 V supply)
DUT voltage:         volts = vbus_gain · bus_raw · bus_lsb_V
```

The offsets include the INA3221's own input current (its bus inputs draw a
few µA from the measured path), so they hold for the supply voltage they were
measured at. The app's **Zero** button still works on top, for the ACS724's
drift with temperature.

**`CAL:GET?`** returns one line of JSON:

```json
{"version":1,"source":"eeprom","eeprom":"ok","date":1765584000,"note":"Fluke 87V",
 "ina":[{"ch":1,"gain":0.99668,"offset_A":0.000389},{"ch":2,"gain":0.99297,"offset_A":-4.24e-05},
        {"ch":3,"gain":1.0045,"offset_A":3.79e-06}],
 "acs":{"zero_V":2.4974,"sens_V_per_A":0.4028},"vbus_gain":1.004}
```

`source` is `eeprom` (as saved), `default` (nominal values: nothing valid was
saved) or `unsaved` (changed since). `eeprom` says what power-up found there:
`ok`, `blank`, `bad CRC`, `unknown version`, `bad magic` or
`implausible values`.

**EEPROM record** (address 0, 82 bytes, little-endian):

| Offset | Type | Field |
|---|---|---|
| 0 | u32 | magic `0x4C435A45` ("EZCL") |
| 4 | u16 | version, 1 |
| 6 | u16 | size, 82 |
| 8 | u32 | date (seconds since 1970) |
| 12 | f32 × 3 | INA3221 gain, CH1 … CH3 |
| 24 | f32 × 3 | INA3221 offset_A, CH1 … CH3 |
| 36 | f32 | ACS724 zero_V |
| 40 | f32 | ACS724 sens_V_per_A |
| 44 | f32 | vbus_gain |
| 48 | char × 32 | note, NUL-terminated |
| 80 | u16 | CRC-16/CCITT-FALSE of bytes 0 … 79 |

A record that fails any check (magic, version, size, CRC, the plausible ranges
of the `CAL:` commands) is ignored and the nominal values are used.

**Procedure** (the app's calibration wizard; a multimeter in series with a
resistor load is the reference):

1. *Zero*: DUT switched off, LOW range (every shunt in circuit): 5 s of every
   channel's reading at 0 A, the ACS724's zero, optionally the supply voltage
   from the multimeter (bus gain).
2. *LOW*, 3. *MID*, 4. *HIGH*: the range locked, a few loads; each point pairs
   the multimeter reading with a 2 s raw average. The range's channel gain is
   a least-squares fit through the zero point: `ref = gain · (raw − raw₀)`,
   and `offset_A = gain · raw₀`.
5. *ACS724*: a straight line through the zero and every point: zero and
   sensitivity.
6. *Review* and `CAL:SAVE`. Steps that were skipped keep their values.

## 6. Recording format (`.h5`, format 1.0, M7)

One HDF5 file per recording, written by the app. Types are numpy names
(`int64` = 8-byte signed, `uint8` = 1-byte unsigned), little-endian. Times
(`*_ns`) are device time (§1); a viewer shows them relative to `t_start_ns`.

```
/                 attrs: format="ezpp", format_version="1.0", app_version, created (ISO 8601),
                         t_start_ns, wall_time_start (Unix s), complete (bool); at the end also
                         t_end_ns, duration_s, wall_time_end, packets_lost, ina_invalid
/meta             attrs: descriptor (JSON, §4), calibration (JSON, the CAL:GET? layout, §5),
                         settings (JSON: range, UART and marker setup, UART rules, …), dut_name, notes
/acs/raw          uint16[N]   raw ADC counts; compressed, chunks of ~1 s (2^14 … 2^18 samples)
/acs/segments     table: first_sample uint64, t0_ns int64, dt_ns uint32   one row per unbroken run
/acs/supply       table: first_sample uint64, supply_raw uint16            when it changes; 0xFFFF = not measured
/acs/offsets      table: t_ns int64, offset_A float64                      the app's Zero (ACS724), from t_ns on
/ina/samples      table: t_ns int64, ch uint8, range uint8, flags uint8, cycle uint8, shunt int16, bus int16
/events           table: t_ns int64, kind uint8, a uint8, b uint16, value int32          (EVENT, §2.3)
/uart/lines       table: t_ns int64, flags uint8, offset uint64, length uint32           (UART_LINE)
/uart/text        uint8[]     the lines' bytes, back to back; a line is text[offset : offset+length]
/captures         table: start_ns int64, end_ns int64, trigger_ns int64, description S64   one per capture (§6.1)
/end              one row when closed properly: t_end_ns int64, duration_s, wall_time_end (float64),
                  packets_lost int64, ina_invalid int64, captures int64, stop_reason S64
/stats/1s         table: t_ns int64, mean, min, max, charge_C, energy_J, v_mean (float64)
/overview/acs/L1…L5    float32[n, 3]: min, max, mean amps per bin of 1 ms, 10 ms, 100 ms, 1 s, 10 s
/overview/ina/L2…L5    the same for the joined INA3221 current (10 ms … 10 s)
/overview/vdut/L2…L5   the same for the DUT voltage
```

- **Raw data is always stored**, with the descriptor and calibration it was
  taken with, so a viewer converts it again (§4, §5) and a recording can be
  reprocessed with a better calibration. The ACS724 sample `i` of segment
  `k` was taken at `t0_ns[k] + (i − first_sample[k]) · dt_ns[k]`.
- **Gaps are explicit:** a new `/acs/segments` row starts after any lost data;
  overview bins with no data are NaN.
- **Overview levels** are dense: row `i` covers
  `[t_start_ns + i·w, t_start_ns + (i+1)·w)` (attributes `bin_ns`,
  `t_start_ns`). They hold amps as converted while recording (calibration and
  Zero at the time), for fast zooming out; a viewer reads raw samples when a
  screen pixel is narrower than 1 ms. `/stats/1s` uses the INA3221 when
  present (else the ACS724); charge and energy treat a second's mean as
  holding for the whole second.
- **Crash safety:** single-writer / multiple-reader (SWMR) mode, flushed every
  second, so the file can be read while it grows and survives a crash.
  Compressed datasets (`/acs/raw`, `/ina/samples`) are written a whole chunk
  at a time, so a crash loses at most the newest chunk (about 1–3 s); the
  rest are uncompressed and written in place. A file was closed properly if
  `/end` has its row (the root attributes repeat it when they can: they
  cannot change in SWMR mode, nor while another program has the file open).
- **Compression:** LZ4 via `hdf5plugin` (gzip level 1 without it). About
  100 kB/s at 100 kSPS, i.e. ~375 MB per hour.
- Readers must ignore groups and attributes they do not know.

### 6.1 Capture modes (M8)

`/meta` `settings.capture` holds the capture setup
(`app/src/ezpp/record/capture.py`):

| mode | raw samples (`/acs/raw`, `/ina/samples`) | everything else |
|---|---|---|
| continuous | all | all |
| triggered | inside a window around each trigger: `pre_s` before to `post_s` after | all |
| interval | `length_s` every `every_s` | all |
| rundown | inside trigger windows, if a trigger is set; no 1 ms / 10 ms overview levels (days of data) | all |

"Everything else" is the events, the serial log, `/stats/1s` and the
overview, so charge totals have no gaps between captures. A capture's trigger
is a device trigger (§3.3), a UART rule, or the DUT being switched on,
optionally followed by a second condition (a UART rule matching from 50 ms
before to `then_s` after it, in either order); with a hold-off and re-arm
(every match, or single). The recording stops at the first stop condition:
duration, number of captures, charge used, DUT voltage below a level for a
second, a UART rule, free disk space; `/end` `stop_reason` says which.

### 6.2 Exports (M9, app)

Made from a recording, for a span (whole, visible, a selection, or each
capture to its own file), by `app/src/ezpp/record/export.py`. The current
is always the fused trace (§4.1), recomputed from the raw data with the
recording's calibration.

- **CSV** (and **Parquet**, with `pyarrow`): rows of 1 ms (mean, min, max),
  every sample, 1 per second (`/stats/1s`) or 1 per power-state stretch.
  Columns: `time_s` (or `time_iso`, `time_unix`), `current_<unit>`,
  `current_min_…`, `current_max_…`, `voltage_V`, `power_…`, `range`,
  `state`, `M0` … `M3` (inputs in use), `charge_…` (running); units SI,
  milli or micro; comma, semicolon or tab. A CSV starts with `# …` lines
  (source, device, calibration, DUT, span, row kind); the events go to
  `<name>_events.csv` (`time_s`, `type`, `detail`).
- **Summary JSON** (`"format": "ezpp-summary", "version": 1`): span,
  duration, average / minimum / peak current, charge (Ah), energy (Wh),
  average voltage and power, per state (time, average, charge, shares,
  count), captures, UART-rule match counts, battery life for a given
  capacity.
- **UART log** (`.txt`): every line with its time and the fused current
  (mean over ±5 ms).
- **Trimmed recording** (`.h5`): the span as a recording of its own (raw
  data, events, log, calibration as they were; summaries recomputed;
  `settings.trimmed_from`).
- **Plot image**: PNG (twice the screen size) or SVG.

### 6.3 Comparing recordings (M9, app)

`app/src/ezpp/core/compare.py`: each recording's cycles are lined up on the
same moment (a UART rule's matches, a marker's rising edges, the capture
triggers, or the start), the fused current is averaged over the cycles on a
1 ms grid, and the figures are put side by side: average current, sleep
current (the "Sleep" state), charge per cycle (over the aligned window),
cycle period, peak, battery life, and each state's share of the charge.

## 7. Versioning

- Protocol: `version` byte in every packet + `proto` in the descriptor. The
  app refuses a different major version and says so.
- Firmware: semantic version in `*IDN?`.
- Recording: `format_version` attribute; minor versions only add things.
