# EZPP specification — protocol v1 and recording format v1

Status: **draft 1** (milestones 1–2 implemented). This document is the contract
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

### 2.3 Packet types

| Type | Name | Since | Payload |
|---|---|---|---|
| `0x01` | HELLO | M1 | `u16 proto_version`, `u16 reserved`, then the capability descriptor as UTF-8 JSON (§4) |
| `0x02` | TIME_SYNC | M1 | `i64 t_ns` |
| `0x10` | ACS_BLOCK | M2 | see below |
| `0x11` | INA_BLOCK | M3 | see below (reserved) |
| `0x20` | EVENT | M1 | `i64 t_ns`, `u8 kind`, `u8 a`, `u16 b`, `i32 value` |
| `0x30` | UART_LINE | M5 | `i64 t_ns`, then the line as bytes (no line ending) |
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

**INA_BLOCK (0x11, reserved for M3):** `i64 t0_ns`, `u16 count`, then `count`
records of 9 bytes: `u32 dt_ns` (offset from t0), `u8 channel`, `u8 range`,
`u8 flags` (bit0 valid, bit1 overflow, bit2 after-range-switch),
`i16 shunt_raw`, then `i16 bus_raw` follows **only if** flags bit3 is set.
(Exact layout to be confirmed when M3 is implemented.)

**EVENT kinds:**

| kind | Name | a | b | value |
|---|---|---|---|---|
| 1 | RANGE | new range (0 LOW, 1 MID, 2 HIGH) | old range | 0 |
| 2 | MARKER | pin index 0–3 | new level | 0 |
| 3 | LTC_TICK | polarity (1 = discharge) | 0 | running tick count |
| 4 | TRIGGER | trigger id | 0 | 0 |
| 5 | DUT_POWER | 0 off / 1 on | 0 | 0 |
| 6 | FAULT | fault code | 0 | detail |
| 7 | STREAM | 0 stopped / 1 started | 0 | 0 |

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
| `SYS:STATUS?` | `OK <sent>,<dropped>,<overruns>,<fill‰>,<temp °C>` | M1 | |
| `STREAM START` | `OK` | M1 | sends HELLO, EVENT STREAM=1, then data |
| `STREAM STOP` | `OK` | M1 | sends EVENT STREAM=0 |
| `STREAM?` | `OK 0` / `OK 1` | M1 | |
| `ACS:RATE <hz>` | `OK` | M2 | 1 000 … 250 000; not while streaming (103) |
| `ACS:RATE?` | `OK <hz>` | M2 | |
| `ACS:AVG <n>` | `OK` | M2 | ADC hardware averaging: 1, 4, 8, 16, 32 |
| `ACS:AVG?` | `OK <n>` | M2 | |
| `SIM ON` / `SIM OFF` | `OK` | M2 | on-device synthetic waveform instead of the ADC; for testing without sensors |
| `SIM?` | `OK 0` / `OK 1` | M2 | |
| `RANGE …`, `DUT:PWR …`, `INA:…`, `CAL:…`, `UART:…`, `TRIG:…` | | M3+ | reserved; currently `ERR 105` |

## 4. Capability descriptor

Sent in HELLO and returned by `SYS:DESC?`. The app builds its channel list and
conversions from it, so a new sensor needs no app-core changes.

```json
{
  "proto": 1, "fw": "0.1.0", "board": "teensy40", "serial": "13024871",
  "sensors": [
    { "id": "acs724", "kind": "fast_current", "pin": "A0",
      "adc_bits": 12, "vref_V": 3.3, "divider": 0.6667,
      "sens_V_per_A": 0.400, "zero_V": 2.5, "ratiometric": true,
      "supply_pin": "A1", "supply_divider": 0.5,
      "rate_hz": 100000, "avg": 4 }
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

Later milestones add entries such as `ina3221`, `ltc4150`, `markers`, `uart`.

## 5. Calibration (M6)

A gain and an offset per sensor per range, the ACS724 zero and sensitivity,
the date and a CRC. Stored in the Teensy's EEPROM as a versioned struct,
read by the app on connect (`CAL:GET?`), and copied into every recording.

## 6. Recording format (`.h5`, format v1)

One HDF5 file per recording. Written by the app (milestone 7). Types below
are numpy names (`int64` = 8-byte signed, `uint8` = 1-byte unsigned).

```
/                 attrs: format="ezpp", format_version="1.0", app_version, created (ISO 8601)
/meta             attrs: descriptor (JSON), calibration (JSON), settings (JSON), dut_name, notes
/acs/raw          uint16[N]          chunked (1 M samples), compressed
/acs/segments     table: first_sample uint64, t0_ns int64, dt_ns uint32  — one row per unbroken run
/ina/samples      table: t_ns int64, ch uint8, range uint8, flags uint8, shunt int16, bus int16
/events           table: t_ns int64, kind uint8, a uint8, b uint16, value int32
/uart             table: t_ns int64, text (variable-length UTF-8)
/captures         table: start_ns int64, end_ns int64, trigger_ns int64, description
/stats/1s         table: t_ns int64, mean, min, max, charge_C, energy_J, v_mean (float64)
/overview/L1…L6   table: t0_ns int64, min float32, max float32, mean float32 — 10 kHz, 1 kHz, 100 Hz, 10 Hz, 1 Hz, 0.1 Hz
```

Rules:

- **Raw data is always stored.** The fused trace is recomputed when viewed
  (optional cache, off by default), so better settings apply to old files.
- **Gaps are explicit:** a new `/acs/segments` row starts after any lost data.
- **Compression:** LZ4-class via `hdf5plugin` (fallback: gzip level 1).
- **Crash safety:** single-writer/multiple-reader mode, flushed every second.
  Optional raw packet journal (`.bin`) that a recovery tool can rebuild.
- Readers must ignore groups and attributes they do not know.

## 7. Versioning

- Protocol: `version` byte in every packet + `proto` in the descriptor. The
  app refuses a different major version and says so.
- Firmware: semantic version in `*IDN?`.
- Recording: `format_version` attribute; minor versions only add things.
