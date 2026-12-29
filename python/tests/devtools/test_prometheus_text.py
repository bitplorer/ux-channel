"""PrometheusMetrics writes valid Prometheus text (#419)."""

from __future__ import annotations

import re

from ux_channel.devtools.metrics_prom import PrometheusMetrics

NAME = r"[a-zA-Z_:][a-zA-Z0-9_:]*"
LABEL = r'[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\\n]|\\[\\"n])*"'
SAMPLE = re.compile(rf"({NAME})(?:\{{({LABEL}(?:,{LABEL})*)\}})? (\S+)")
SUFFIXES = {"counter": [""], "summary": ["_sum", "_count"]}


def read(text):
    """``{(name, labels): value}`` of a text that keeps the rules of the format."""
    assert text.endswith("\n")
    found, seen, family, kind = {}, set(), None, None
    for line in text.removesuffix("\n").split("\n"):
        if line.startswith("#"):
            family, kind = re.fullmatch(rf"# TYPE ({NAME}) (counter|summary)", line).groups()
            assert family not in seen, f"a second TYPE line for {family}"
            seen.add(family)
            continue
        name, labels, value = SAMPLE.fullmatch(line).groups()
        assert name in [family + suffix for suffix in SUFFIXES[kind]], f"{name} stands under {family}"
        assert (name, labels) not in found
        found[name, labels] = float(value)
    return found


def test_the_whole_text_is_valid():
    m = PrometheusMetrics()
    for action in ("A", "B"):
        m.incr("ux_channel.actions", action=action, ok="true")
        m.timing("ux_channel.action_ms", 2, action=action, ok="true")
    m.timing("ux_channel.action_ms", 5, action="A", ok="true")
    m.incr("ux_channel.actions")
    m.incr("ux_channel.actions_late")  # as plain text it sorts between "actions" and "actions{"
    m.incr("2-way: calls", 3)
    m.incr("odd", label='a "b"\\\n{c}, d="e"', größe="é")
    assert read(m.render_prometheus()) == {
        ("ux_channel_actions", None): 1,
        ("ux_channel_actions", 'action="A",ok="true"'): 1,
        ("ux_channel_actions", 'action="B",ok="true"'): 1,
        ("ux_channel_actions_late", None): 1,
        ("ux_channel_action_ms_sum", 'action="A",ok="true"'): 7,
        ("ux_channel_action_ms_count", 'action="A",ok="true"'): 2,
        ("ux_channel_action_ms_sum", 'action="B",ok="true"'): 2,
        ("ux_channel_action_ms_count", 'action="B",ok="true"'): 1,
        ("_2_way__calls", None): 3,
        ("odd", r'gr__e="é",label="a \"b\"\\\n{c}, d=\"e\""'): 1,
    }
