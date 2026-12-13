"""EZPP protocol v1: packet framing, encoding and payload parsing.

The single source of truth is docs/spec.md §2. Keep the two in step.
"""

from __future__ import annotations

import binascii
import json
import struct
from dataclasses import dataclass, field
from enum import IntEnum

import numpy as np

PROTO_VERSION = 1
SYNC = b"\xa5\x5a"
HEADER = struct.Struct("<2sBBHH")  # sync, version, type, length, seq
HEADER_SIZE = HEADER.size  # 8
CRC_SIZE = 2
MAX_PAYLOAD = 4096


class PacketType(IntEnum):
    HELLO = 0x01
    TIME_SYNC = 0x02
    ACS_BLOCK = 0x10
    INA_BLOCK = 0x11
    EVENT = 0x20
    UART_LINE = 0x30
    STATUS = 0x40
    ERROR = 0x7F


class EventKind(IntEnum):
    RANGE = 1
    MARKER = 2
    LTC_TICK = 3
    TRIGGER = 4
    DUT_POWER = 5
    FAULT = 6
    STREAM = 7


def crc16(data: bytes | bytearray | memoryview, crc: int = 0xFFFF) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF). Check value 0x29B1."""
    return binascii.crc_hqx(data, crc)


def encode_packet(ptype: int, seq: int, payload: bytes = b"") -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload too large: {len(payload)} > {MAX_PAYLOAD}")
    head = HEADER.pack(SYNC, PROTO_VERSION, int(ptype), len(payload), seq & 0xFFFF)
    body = head + payload
    return body + struct.pack("<H", crc16(body))


@dataclass(slots=True)
class Packet:
    type: int
    seq: int
    payload: bytes


# ---------------------------------------------------------------- payloads

_ACS_HEAD = struct.Struct("<qIHH")
_EVENT = struct.Struct("<qBBHi")
_STATUS = struct.Struct("<qIIIHhI")


@dataclass(slots=True)
class Hello:
    proto_version: int
    descriptor: dict


@dataclass(slots=True)
class AcsBlock:
    t0_ns: int
    dt_ns: int
    supply_raw: int | None  # None when not measured (0xFFFF)
    samples: np.ndarray  # uint16


@dataclass(slots=True)
class Event:
    t_ns: int
    kind: int
    a: int
    b: int
    value: int


@dataclass(slots=True)
class Status:
    t_ns: int
    packets_sent: int
    packets_dropped: int
    overruns: int
    buf_fill_permille: int
    temp_c: float
    acs_rate_hz: int


@dataclass(slots=True)
class ErrorMsg:
    code: int
    message: str


@dataclass(slots=True)
class UartLine:
    t_ns: int
    text: str


@dataclass(slots=True)
class TimeSync:
    t_ns: int


def encode_hello(descriptor: dict) -> bytes:
    return struct.pack("<HH", PROTO_VERSION, 0) + json.dumps(descriptor, separators=(",", ":")).encode()


def encode_acs_block(t0_ns: int, dt_ns: int, samples: np.ndarray, supply_raw: int | None) -> bytes:
    s = np.asarray(samples, dtype="<u2")
    sup = 0xFFFF if supply_raw is None else supply_raw
    return _ACS_HEAD.pack(t0_ns, dt_ns, len(s), sup) + s.tobytes()


def encode_event(t_ns: int, kind: int, a: int = 0, b: int = 0, value: int = 0) -> bytes:
    return _EVENT.pack(t_ns, kind, a, b, value)


def encode_status(s: Status) -> bytes:
    return _STATUS.pack(
        s.t_ns, s.packets_sent, s.packets_dropped, s.overruns,
        s.buf_fill_permille, int(round(s.temp_c * 100)), s.acs_rate_hz,
    )


def parse(pkt: Packet):
    """Turn a packet into a typed payload object. Unknown types return None."""
    p = pkt.payload
    t = pkt.type
    if t == PacketType.ACS_BLOCK:
        t0, dt, n, sup = _ACS_HEAD.unpack_from(p, 0)
        samples = np.frombuffer(p, dtype="<u2", count=n, offset=_ACS_HEAD.size)
        return AcsBlock(t0, dt, None if sup == 0xFFFF else sup, samples)
    if t == PacketType.STATUS:
        t_ns, sent, dropped, over, fill, temp, rate = _STATUS.unpack_from(p, 0)
        return Status(t_ns, sent, dropped, over, fill, temp / 100.0, rate)
    if t == PacketType.EVENT:
        return Event(*_EVENT.unpack_from(p, 0))
    if t == PacketType.TIME_SYNC:
        return TimeSync(struct.unpack_from("<q", p, 0)[0])
    if t == PacketType.HELLO:
        ver, _ = struct.unpack_from("<HH", p, 0)
        return Hello(ver, json.loads(bytes(p[4:]).decode("utf-8")))
    if t == PacketType.UART_LINE:
        t_ns = struct.unpack_from("<q", p, 0)[0]
        return UartLine(t_ns, bytes(p[8:]).decode("utf-8", errors="replace"))
    if t == PacketType.ERROR:
        code = struct.unpack_from("<H", p, 0)[0]
        return ErrorMsg(code, bytes(p[2:]).decode("utf-8", errors="replace"))
    return None


# ----------------------------------------------------------------- decoder

@dataclass
class DecoderStats:
    packets: int = 0
    bytes_in: int = 0
    crc_errors: int = 0
    resync_bytes: int = 0  # bytes skipped while searching for a packet start
    seq_gaps: int = 0  # number of gaps seen
    lost_packets: int = 0  # packets missing according to sequence numbers
    unknown_types: int = 0
    version_errors: int = 0
    by_type: dict = field(default_factory=dict)


class StreamDecoder:
    """Turns a byte stream into packets, following the receiver rules in spec §2.2.

    Robust to corruption: on a bad header or CRC it skips one byte and searches
    for the next sync. Sequence-number jumps are counted as lost packets.
    """

    def __init__(self) -> None:
        self._buf = bytearray()
        self._last_seq: int | None = None
        self.stats = DecoderStats()

    def reset_sequence(self) -> None:
        self._last_seq = None

    def feed(self, data: bytes | bytearray | memoryview) -> list[Packet]:
        self.stats.bytes_in += len(data)
        buf = self._buf
        buf += data
        out: list[Packet] = []
        pos = 0
        n = len(buf)
        while True:
            i = buf.find(SYNC, pos)
            if i < 0:
                # Keep a trailing 0xA5 that may start the next sync.
                keep = 1 if n and buf[-1] == 0xA5 else 0
                self.stats.resync_bytes += (n - pos) - keep
                pos = n - keep
                break
            if i > pos:
                self.stats.resync_bytes += i - pos
                pos = i
            if n - pos < HEADER_SIZE:
                break
            _, ver, ptype, length, seq = HEADER.unpack_from(buf, pos)
            if ver != PROTO_VERSION or length > MAX_PAYLOAD:
                if ver != PROTO_VERSION:
                    self.stats.version_errors += 1
                pos += 1
                self.stats.resync_bytes += 1
                continue
            total = HEADER_SIZE + length + CRC_SIZE
            if n - pos < total:
                break
            end = pos + HEADER_SIZE + length
            crc_rx = buf[end] | (buf[end + 1] << 8)
            if crc16(memoryview(buf)[pos:end]) != crc_rx:
                self.stats.crc_errors += 1
                pos += 1
                self.stats.resync_bytes += 1
                continue
            payload = bytes(buf[pos + HEADER_SIZE:end])
            pos += total
            self._track_seq(seq)
            self.stats.packets += 1
            self.stats.by_type[ptype] = self.stats.by_type.get(ptype, 0) + 1
            if ptype not in PacketType._value2member_map_:
                self.stats.unknown_types += 1
            out.append(Packet(ptype, seq, payload))
        del buf[:pos]
        return out

    def _track_seq(self, seq: int) -> None:
        if self._last_seq is not None:
            gap = (seq - self._last_seq - 1) & 0xFFFF
            if gap:
                self.stats.seq_gaps += 1
                self.stats.lost_packets += gap
        self._last_seq = seq
