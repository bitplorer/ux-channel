"""Scaffold create-app — plug-and-play DX."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pytest

import ux_channel
from ux_channel.scaffold import (
    ScaffoldOptions,
    available_templates,
    create_app,
    validate_scaffold,
)


class TestScaffoldTemplates(unittest.TestCase):
    def test_template_list(self):
        t = available_templates()
        self.assertEqual(t, ["minimal", "live", "webrtc", "media", "full"])

    def test_each_template_creates_valid_tree(self):
        for name in available_templates():
            with self.subTest(template=name):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td) / name
                    create_app(
                        ScaffoldOptions(
                            app_name=name,
                            dest=root,
                            template=name,
                            force=True,
                        )
                    )
                    report = validate_scaffold(root, template=name)
                    self.assertTrue(report["ok"], report)
                    main = (root / "app" / "main.py").read_text()
                    self.assertIn("Channel(app)", main)
                    self.assertIn("get_channel_config", main)
                    # compile
                    compile(main, "main.py", "exec")
                    cfg = (root / "app" / "config.py").read_text()
                    self.assertIn("ChannelConfig", cfg)

    def test_webrtc_template_has_media_hooks(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "w"
            create_app(ScaffoldOptions(app_name="w", dest=root, template="webrtc"))
            main = (root / "app" / "main.py").read_text()
            # Elegant DX: ch.webrtc.page (embeds scripts + UxWebRTC panel)
            # Legacy raw template still has UxWebRTC/startMedia in _PAGE string.
            self.assertTrue(
                "webrtc.plugin" in main or "UxWebRTC" in main or "webrtc.session" in main,
                "expected plugin DX or raw UxWebRTC client",
            )
            self.assertTrue(
                "scripts_html" in main or "scripts(" in main or "UxWebRTC" in main,
                "scripts via plugin or ch.scripts",
            )

    def test_refuse_nonempty_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "x"
            root.mkdir()
            (root / "stale.txt").write_text("nope")
            with self.assertRaises(FileExistsError):
                create_app(ScaffoldOptions(app_name="x", dest=root, template="minimal"))

    def test_cli_create_app(self):
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "cliapp"
            r = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "ux_channel",
                    "create-app",
                    "cliapp",
                    "--dir",
                    str(dest),
                    "-t",
                    "minimal",
                    "--force",
                ],
                capture_output=True,
                text=True,
                cwd=td,
            )
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((dest / "app" / "main.py").is_file())


    def test_bridge_flag_opts_the_page_into_ux_bridge_js(self):
        """``create-app --bridge`` pages load ux-bridge.js; pages without it do not."""
        src = str(Path(ux_channel.__file__).resolve().parents[1])
        render = (
            "from fastapi.testclient import TestClient\n"
            "from app.main import app\n"
            "print(TestClient(app).get('/').text)\n"
        )
        for template in ("minimal", "live"):
            for bridges, expected in (([], 0), (["--bridge", "chartjs"], 1)):
                with self.subTest(template=template, bridges=bridges), tempfile.TemporaryDirectory() as td:
                    dest = Path(td) / "app_root"
                    env = {**os.environ, "PYTHONPATH": src}
                    made = subprocess.run(
                        [sys.executable, "-m", "ux_channel", "create-app", "demo",
                         "--dir", str(dest), "-t", template, "--force", *bridges],
                        capture_output=True, text=True, cwd=td, env=env,
                    )
                    self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
                    page = subprocess.run(
                        [sys.executable, "-c", render],
                        capture_output=True, text=True, cwd=dest,
                        env={**env, "PYTHONPATH": os.pathsep.join([src, str(dest)])},
                    )
                    self.assertEqual(page.returncode, 0, page.stderr)
                    self.assertEqual(page.stdout.count("ux-bridge.js"), expected)
                    self.assertEqual(page.stdout.count("ux-channel.js"), 1)


def test_generated_files_have_unix_line_ends_on_windows(tmp_path, monkeypatch):
    write_text = Path.write_text

    def as_on_windows(self, data, encoding=None, errors=None, newline=None):
        return write_text(self, data, encoding, errors, "\r\n" if newline is None else newline)

    monkeypatch.setattr(Path, "write_text", as_on_windows)
    root = create_app(ScaffoldOptions(app_name="demo", dest=tmp_path / "demo", template="full"))
    files = [p for p in root.rglob("*") if p.is_file()]
    assert {root / "scripts" / "run.sh", root / ".env", root / "requirements.txt"} <= set(files)
    assert [p.name for p in files if b"\r" in p.read_bytes()] == []


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("with_ux_dom", [False, True])
def test_the_requirements_take_our_packages_from_github(with_ux_dom, tmp_path):
    root = create_app(ScaffoldOptions(app_name="demo", dest=tmp_path / "demo", with_ux_dom=with_ux_dom))
    lines = (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
    ours = [line for line in lines if line.startswith("ux-")]
    assert len(ours) == 1 + with_ux_dom
    assert all(" @ git+https://github.com/bitplorer/ux-" in line for line in ours)
