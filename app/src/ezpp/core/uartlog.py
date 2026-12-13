"""The DUT's serial log: cleaning lines up, reading their log level, and
UART rules.

A rule is a regular expression with a name. Every line the DUT prints is
checked against the enabled rules; a match becomes an event on the timeline
(the UART lane, a line on the plot, the Events list). Later milestones add
more actions (fire the trigger, stop a recording); the field is there already.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

# CSI sequences (colours, cursor moves) and other escape sequences
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_LEVEL = re.compile(
    r"^\s*(?:(?P<word>TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|CRIT(?:ICAL)?)\b\s*\|?\s*"
    r"|(?P<letter>[EWIDV]) \(\d+\) )")
_LETTERS = {"E": "ERROR", "W": "WARN", "I": "INFO", "D": "DEBUG", "V": "TRACE"}
_NORMAL = {"WARNING": "WARN", "CRITICAL": "CRIT"}

ACTIONS = ("marker",)  # later: "trigger", "stop recording"


def clean(text: str) -> str:
    """Remove ANSI colour codes and control characters (tabs become spaces)."""
    return _CONTROL.sub("", _ANSI.sub("", text).replace("\t", "    "))


def split_level(text: str) -> tuple[str, str]:
    """('DEBUG', 'rest of line') for Meshtastic-style 'DEBUG | …' lines and
    ESP-IDF-style 'W (1234) tag: …' lines; ('', text) when there is none."""
    m = _LEVEL.match(text)
    if not m:
        return "", text
    if m.group("word"):
        lvl = m.group("word")
        return _NORMAL.get(lvl, lvl), text[m.end():]
    return _LETTERS[m.group("letter")], text


@dataclass
class Rule:
    name: str
    pattern: str
    enabled: bool = True
    action: str = "marker"

    def __post_init__(self) -> None:
        self._re: re.Pattern | None = None
        self._re_src: str | None = None
        self.matches = 0

    def regex(self) -> re.Pattern | None:
        """The compiled pattern, or None if it is not a valid expression."""
        if self._re_src != self.pattern:
            self._re_src = self.pattern
            try:
                self._re = re.compile(self.pattern) if self.pattern else None
            except re.error:
                self._re = None
        return self._re

    def error(self) -> str | None:
        if not self.pattern:
            return "empty pattern"
        try:
            re.compile(self.pattern)
        except re.error as e:
            return str(e)
        return None

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items()}


@dataclass
class RuleHit:
    rule: str
    detail: str   # the first group the pattern captured, or the matched text


@dataclass
class RuleSet:
    rules: list[Rule] = field(default_factory=list)

    def match(self, text: str) -> list[RuleHit]:
        hits = []
        for r in self.rules:
            if not r.enabled:
                continue
            rx = r.regex()
            m = rx.search(text) if rx else None
            if m:
                r.matches += 1
                groups = [g for g in m.groups() if g]
                hits.append(RuleHit(r.name, groups[0] if groups else m.group(0)))
        return hits

    def reset_counts(self) -> None:
        for r in self.rules:
            r.matches = 0

    def to_json(self) -> str:
        return json.dumps([r.to_dict() for r in self.rules])

    @classmethod
    def from_json(cls, text: str) -> RuleSet:
        rules = []
        for d in json.loads(text):
            rules.append(Rule(str(d.get("name", "")), str(d.get("pattern", "")),
                              bool(d.get("enabled", True)), str(d.get("action", "marker"))))
        return cls(rules)

    @classmethod
    def preset(cls, name: str) -> RuleSet:
        return cls([Rule(*r) for r in PRESETS.get(name, [])])


# Starting points; check them against your node's log (firmware versions
# word things differently) and adjust in the rules dialog.
PRESETS: dict[str, list[tuple[str, str]]] = {
    "Meshtastic": [
        ("tx-start", r"Started Tx \(id=(0x[0-9a-fA-F]+)"),
        ("tx-done", r"Completed sending"),
        ("rx", r"Lora RX \(id=(0x[0-9a-fA-F]+)"),
        ("sleep", r"(?i)enter(?:ing)? (?:light|deep) ?sleep"),
        ("fault", r"(?i)brownout|reboot|panic|guru meditation|assert"),
    ],
    "MeshCore": [
        ("tx", r"\bTX, len=(\d+)"),
        ("rx", r"\bRX, len=(\d+)"),
        ("fault", r"(?i)brownout|reboot|panic|guru meditation|assert"),
    ],
    "None": [],
}
DEFAULT_PRESET = "Meshtastic"


@dataclass
class UartEntry:
    """One line of the DUT's log, ready to show."""
    t: float             # seconds since stream start
    t_ns: int            # device time
    level: str
    text: str            # cleaned, whole line (what the rules see)
    flags: int
    hits: list[RuleHit]
    message: str = ""    # the line without its level prefix, for display
