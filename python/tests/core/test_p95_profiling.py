"""Systematic p95 + flamegraph artifacts for ux-channel (maintainer-facing)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ux_channel.transport.concurrency import dispatch_parallel
from ux_channel.devtools.profiling import measure_latency, run_suite, write_html_report
from ux_channel.host.registry import ActionRegistry
from ux_channel.protocol.types import Intent, Result


class TestP95Profiling(unittest.TestCase):
    def test_suite_writes_flamegraph_artifacts(self):
        reg = ActionRegistry(
            secret="test-secret-key-32chars-minimum!!!!", require_cap=False
        )

        @reg.action("echo")
        def echo(ctx, n: int = 0):
            return Result.success(n=n)

        intents = [
            Intent(action="echo", args={"n": i}, request_id=f"r{i}") for i in range(20)
        ]

        def one():
            reg.dispatch(Intent(action="echo", args={"n": 0}, request_id="x"))

        def many():
            dispatch_parallel(reg, intents)

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        report = run_suite(
            [("dispatch_one", one), ("dispatch_parallel_20", many)],
            out_dir=out,
            title="ux-channel p95 test",
            rounds=30,
            warmup=3,
            profile_rounds=12,
        )
        self.assertTrue((out / "cprofile.txt").is_file())
        self.assertTrue((out / "profile.speedscope.json").is_file())
        self.assertTrue((out / "report.html").is_file())
        ss = json.loads((out / "profile.speedscope.json").read_text())
        self.assertIn("profiles", ss)
        self.assertEqual(json.loads((out / "latency.json").read_text()), report)
        self.assertEqual(
            [(lat["name"], lat["n"]) for lat in report["latencies"]],
            [("dispatch_one", 30), ("dispatch_parallel_20", 30)],
        )
        for lat in report["latencies"]:
            self.assertLessEqual(lat["p50_ms"], lat["p95_ms"], msg=lat)

    def test_public_api_dispatch_no_concurrency_api(self):
        reg = ActionRegistry(
            secret="test-secret-key-32chars-minimum!!!!", require_cap=False
        )

        @reg.action("ok")
        def ok(ctx):
            return Result.success()

        r = reg.dispatch(Intent(action="ok", args={}, request_id="1"))
        self.assertTrue(r.ok)


def test_the_html_report_escapes_its_texts(tmp_path):
    latency = measure_latency(lambda: None, name="<lambda>&n", rounds=1, warmup=0)
    path = write_html_report(tmp_path / "r.html", title="<t>&", latencies=[latency], pstats_text="<p>&", notes="<n>&")
    page = path.read_text(encoding="utf-8")
    assert [page.count(text) for text in ("<lambda>", "<t>", "<p>&", "<n>")] == [0, 0, 0, 0]
    assert [page.count(text) for text in ("&lt;lambda&gt;&amp;n", "&lt;t&gt;&amp;", "&lt;p&gt;&amp;", "&lt;n&gt;&amp;")] == [2, 2, 1, 1]


def test_dispatch_work_does_not_grow_with_earlier_dispatches(steps):
    reg = ActionRegistry(
        secret="test-secret-key-32chars-minimum!!!!", require_cap=False
    )
    reg.action("echo")(lambda n=0: Result.success(n=n))

    def one():
        assert reg.dispatch(Intent(action="echo", args={"n": 0}, request_id="x")).ok

    one()  # imports and caches
    first = steps(one)
    for _ in range(300):
        one()
    assert steps(one) / first < 1.1


if __name__ == "__main__":
    unittest.main()
