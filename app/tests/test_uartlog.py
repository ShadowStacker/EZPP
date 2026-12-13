"""DUT serial log: cleaning, log levels, UART rules, the simulated node's script."""

from ezpp.core.uartlog import PRESETS, Rule, RuleSet, clean, split_level
from ezpp.device.simulator import RX, SIM_ACTIVITY, START_TX, sim_current_A, sim_log_line

import numpy as np


def test_clean_strips_ansi_and_controls():
    assert clean("\x1b[34mDEBUG\x1b[0m | hi\x07\tthere") == "DEBUG | hi    there"


def test_split_level():
    assert split_level("DEBUG | 00:00:19 19 [Router] x") == ("DEBUG", "00:00:19 19 [Router] x")
    assert split_level("INFO  | y")[0] == "INFO"
    assert split_level("WARNING: low battery")[0] == "WARN"
    assert split_level("E (1234) wifi: failed") == ("ERROR", "E (1234) wifi: failed")
    assert split_level("no level here") == ("", "no level here")


def test_rules_match_and_count():
    rs = RuleSet.preset("Meshtastic")
    line = sim_log_line(START_TX, 3, 3_723_456)
    hits = rs.match(line)
    assert [(h.rule, h.detail) for h in hits] == [("tx-start", "0xe58cf102")]
    assert rs.match(sim_log_line(RX, 3, 3_725_000))[0].rule == "rx"
    assert rs.match("DEBUG | 01:02:03 1 [Power] Wake from light sleep (timer)") == []
    assert rs.match("DEBUG | [Power] Entering light sleep for 1916 ms")[0].rule == "sleep"
    assert rs.match("Brownout detector was triggered")[0].rule == "fault"
    assert next(r for r in rs.rules if r.name == "tx-start").matches == 1
    rs.rules[0].enabled = False
    assert rs.match(line) == []
    rs.reset_counts()
    assert all(r.matches == 0 for r in rs.rules)


def test_bad_pattern_is_reported_not_fatal():
    r = Rule("x", "Sending (packet")
    assert r.error() and r.regex() is None
    assert RuleSet([r]).match("Sending (packet") == []
    assert Rule("y", "").error() == "empty pattern"


def test_rules_json_round_trip():
    rs = RuleSet([Rule("a", r"x(\d+)"), Rule("b", "y", enabled=False)])
    back = RuleSet.from_json(rs.to_json())
    assert back == rs
    assert set(PRESETS) >= {"Meshtastic", "MeshCore", "None"}


def test_sim_script_golden_lines_and_timing():
    # Same strings as firmware/test/test_core: test_sim_activity
    assert sim_log_line(START_TX, 3, 3_723_456) == \
        "DEBUG | 01:02:03 3723 [RadioIf] Started Tx (id=0xe58cf102 len=48)"
    assert sim_log_line(RX, 3, 3_725_000) == \
        "INFO  | 01:02:05 3725 [RadioIf] Lora RX (id=0xbfd6ab58 from=!a3f2c1d0 hop_lim=2 rssi=-93)"
    ms = [a[0] for a in SIM_ACTIVITY]
    assert ms == sorted(ms)
    # M0 is high exactly while the waveform transmits
    up = next(a[0] for a in SIM_ACTIVITY if a[1] == 0 and a[2] == 0 and a[3] == 1)
    down = next(a[0] for a in SIM_ACTIVITY if a[1] == 0 and a[2] == 0 and a[3] == 0)
    assert sim_current_A(np.array([up // 4]))[0] == 122e-3
    assert sim_current_A(np.array([down // 4]))[0] == 9e-3
