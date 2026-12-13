"""Protocol framing and decoding (docs/spec.md §2). Vectors match firmware/test/test_core."""

import struct

import numpy as np
import pytest

from ezpp.protocol import (
    AcsBlock, Event, EventKind, Hello, Packet, PacketType, Status, StreamDecoder, crc16,
    encode_acs_block, encode_event, encode_hello, encode_packet, encode_status, parse,
)

GOLDEN = bytes.fromhex("a55a01020800010000ca9a3b0000000020aa")


def test_crc_check_value():
    assert crc16(b"123456789") == 0x29B1


def test_golden_time_sync_packet():
    pkt = encode_packet(PacketType.TIME_SYNC, 1, struct.pack("<q", 1_000_000_000))
    assert pkt == GOLDEN
    (p,) = StreamDecoder().feed(GOLDEN)
    assert parse(p).t_ns == 1_000_000_000


def test_payload_round_trips():
    samples = np.arange(256, dtype=np.uint16)
    pkts = [
        encode_packet(PacketType.HELLO, 1, encode_hello({"proto": 1, "sensors": []})),
        encode_packet(PacketType.ACS_BLOCK, 2, encode_acs_block(123, 10_000, samples, 3102)),
        encode_packet(PacketType.EVENT, 3, encode_event(5, EventKind.STREAM, 1)),
        encode_packet(PacketType.STATUS, 4, encode_status(Status(9, 10, 1, 2, 500, 41.25, 100_000))),
    ]
    out = [parse(p) for p in StreamDecoder().feed(b"".join(pkts))]
    assert isinstance(out[0], Hello) and out[0].descriptor == {"proto": 1, "sensors": []}
    assert isinstance(out[1], AcsBlock)
    assert (out[1].t0_ns, out[1].dt_ns, out[1].supply_raw) == (123, 10_000, 3102)
    assert np.array_equal(out[1].samples, samples)
    assert out[2] == Event(5, EventKind.STREAM, 1, 0, 0)
    assert out[3] == Status(9, 10, 1, 2, 500, 41.25, 100_000)


def test_supply_not_measured_is_none():
    p = encode_packet(PacketType.ACS_BLOCK, 1, encode_acs_block(0, 1, np.zeros(4, np.uint16), None))
    (pkt,) = StreamDecoder().feed(p)
    assert parse(pkt).supply_raw is None


def test_byte_at_a_time_and_junk_prefix():
    d = StreamDecoder()
    stream = b"\x00\xa5\xff junk \xa5" + GOLDEN + GOLDEN
    got = []
    for b in stream:
        got += d.feed(bytes([b]))
    assert len(got) == 2
    assert d.stats.resync_bytes == len(stream) - 2 * len(GOLDEN)


def test_corrupted_packet_is_skipped_and_stream_recovers():
    good = [encode_packet(PacketType.TIME_SYNC, i, struct.pack("<q", i)) for i in range(1, 6)]
    bad = bytearray(good[2])
    bad[10] ^= 0xFF
    d = StreamDecoder()
    out = d.feed(b"".join([good[0], good[1], bytes(bad), good[3], good[4]]))
    assert [p.seq for p in out] == [1, 2, 4, 5]
    assert d.stats.crc_errors >= 1
    assert d.stats.lost_packets == 1  # seq 3 never arrived


def test_sequence_gap_and_wrap():
    d = StreamDecoder()
    seqs = [65534, 65535, 0, 3]
    d.feed(b"".join(encode_packet(PacketType.TIME_SYNC, s, b"\0" * 8) for s in seqs))
    assert d.stats.seq_gaps == 1
    assert d.stats.lost_packets == 2  # 1 and 2 missing; the wrap itself is not a gap


def test_bad_length_does_not_stall():
    junk = b"\xa5\x5a\x01\x10\xff\xff\x00\x00"  # length 65535 > max
    d = StreamDecoder()
    out = d.feed(junk + GOLDEN)
    assert len(out) == 1


def test_unknown_type_is_counted_not_fatal():
    d = StreamDecoder()
    out = d.feed(encode_packet(0x55, 1, b"abc") + GOLDEN)
    assert len(out) == 2 and parse(out[0]) is None
    assert d.stats.unknown_types == 1


def test_oversized_payload_rejected():
    with pytest.raises(ValueError):
        encode_packet(PacketType.UART_LINE, 1, b"x" * 5000)


def test_ina_block_roundtrip():
    from ezpp.protocol import InaBlock, encode_ina_block
    payload = encode_ina_block([5_000_000, 5_294_000, 6_022_000], [1, 2, 3], [0, 0, 0],
                               [9, 9, 11], [4, 4, 4], [3, -7, 4095], [500, 499, 480])
    obj = parse(Packet(PacketType.INA_BLOCK, 1, payload))
    assert isinstance(obj, InaBlock)
    assert obj.t0_ns == 5_000_000
    assert list(obj.times_ns()) == [5_000_000, 5_294_000, 6_022_000]
    assert list(obj.records["shunt"]) == [3, -7, 4095]
    assert list(obj.records["ch"]) == [1, 2, 3]


def test_status_with_and_without_ina_missed():
    st = Status(1, 2, 3, 4, 500, 25.5, 100_000, ina_missed=9, events_lost=2)
    payload = encode_status(st)
    assert len(payload) == 36
    assert parse(Packet(PacketType.STATUS, 1, payload)) == st
    v2 = parse(Packet(PacketType.STATUS, 1, payload[:32]))     # firmware 0.2.0 / 0.3.0
    assert v2.ina_missed == 9 and v2.events_lost == 0
    old = parse(Packet(PacketType.STATUS, 1, payload[:28]))   # firmware 0.1.0
    assert old.ina_missed == 0 and old.acs_rate_hz == 100_000


def test_uart_line_golden_bytes():
    # Same bytes as firmware/test/test_core: test_uart_line_golden_packet
    from ezpp.protocol import UartFlag, UartLine, encode_uart_line
    pkt = encode_packet(PacketType.UART_LINE, 5, encode_uart_line(1_000_000_000, "Hi", UartFlag.SIMULATED))
    assert pkt[:-2].hex(" ") == "a5 5a 01 30 0c 00 05 00 00 ca 9a 3b 00 00 00 00 02 00 48 69"
    dec = StreamDecoder().feed(pkt)
    obj = parse(dec[0])
    assert obj == UartLine(1_000_000_000, "Hi", UartFlag.SIMULATED)
    # Bytes that are not UTF-8 do not break the line
    bad = parse(Packet(PacketType.UART_LINE, 1, encode_uart_line(1, b"caf\xe9 ok")))
    assert bad.text.endswith(" ok")
