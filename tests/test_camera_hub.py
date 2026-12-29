#!/usr/bin/env python3
"""
NVR Camera Hub — Automated Test Suite & Clean-Room OPSEC Audit
==============================================================
Run via: python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import datetime
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from camera_hub import CamHubServer
from config import load_hub_config, public_dvrs_view
from dahua_cgi import clock_drift_note, parse_find_next_body, validate_clip_path, validate_datetime
from gen_go2rtc_config import build_go2rtc_yaml


class TestConfigAndGo2Rtc(unittest.TestCase):
    def test_example_config_and_credential_stripping(self) -> None:
        cfg = load_hub_config(str(REPO_ROOT / "dvrs.example.json"))
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(len(cfg.dvrs), 3)
        pub = public_dvrs_view(cfg)
        dumped = json.dumps(pub)
        self.assertNotIn("CHANGE_ME", dumped)
        self.assertNotIn("password", dumped)
        self.assertNotIn("rtsp://", dumped)

    def test_go2rtc_yaml_defaults_localhost(self) -> None:
        cfg = load_hub_config(str(REPO_ROOT / "dvrs.example.json"))
        yml = build_go2rtc_yaml(cfg, lan=False, allow_cors=False)
        self.assertIn('listen: "127.0.0.1:1984"', yml)
        self.assertNotIn("origin:", yml)
        self.assertIn("nvr1_ch1_main:", yml)
        self.assertIn("dvr2_ch1_sub: ffmpeg:dvr2_ch1_sub_raw#video=h264", yml)
        self.assertIn("rtsp1_ch1_main:", yml)


class TestDahuaCgi(unittest.TestCase):
    def test_clip_path_validation(self) -> None:
        valid = "/mnt/dvr/2026-01-01/001/dav/12/12.00.00-12.10.00[R][0@0][0].dav"
        self.assertEqual(validate_clip_path(valid), valid)
        for bad in (
            "/mnt/dvr/../etc/passwd.dav",
            "/mnt/dvr/clip.dav?injected=1",
            "/mnt/dvr/clip.dav#frag",
            "/etc/passwd",
        ):
            with self.assertRaises(ValueError):
                validate_clip_path(bad)

    def test_datetime_validation(self) -> None:
        self.assertEqual(validate_datetime("2026-01-15 08:30:00"), "2026-01-15 08:30:00")
        with self.assertRaises(ValueError):
            validate_datetime("2026-01-15; rm -rf /")

    def test_find_next_parser_filters_main_stream(self) -> None:
        body = (
            "found=2\n"
            "items[0].FilePath=/mnt/dvr/2026-01-01/main.dav\n"
            "items[0].StartTime=2026-01-01 10:00:00\n"
            "items[0].EndTime=2026-01-01 10:05:00\n"
            "items[0].Length=5242880\n"
            "items[0].VideoStream=Main\n"
            "items[0].Events[0]=VideoMotion\n"
            "items[1].FilePath=/mnt/dvr/2026-01-01/sub.dav\n"
            "items[1].VideoStream=Extra1\n"
        )
        found, clips = parse_find_next_body(body, 3)
        self.assertEqual(found, 2)
        self.assertEqual(len(clips), 1)
        self.assertEqual(clips[0]["channel"], 3)
        self.assertEqual(clips[0]["size_mb"], 5.0)
        self.assertEqual(clips[0]["event"], "VideoMotion")

    def test_clock_drift_note(self) -> None:
        ref = datetime.datetime(2026, 1, 1, 10, 0, 0)
        self.assertEqual(clock_drift_note("2026-01-01 10:01:00", now=ref), "")
        self.assertIn("+12m", clock_drift_note("2026-01-01 10:12:00", now=ref))


class TestHttpEndpoints(unittest.TestCase):
    def test_headers_dvrs_and_bad_clip_rejection(self) -> None:
        cfg = load_hub_config(str(REPO_ROOT / "dvrs.example.json"), host_override="127.0.0.1", port_override=0)
        srv = CamHubServer(cfg)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/dvrs") as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
                data = json.loads(resp.read())
                self.assertEqual(len(data), 3)

            # Traversal clip path must return 400
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/clip?dvr=nvr1&path=/mnt/dvr/../etc/passwd.dav")
                self.fail("Expected HTTP 400")
            except urllib.error.HTTPError as err:
                self.assertEqual(err.code, 400)

            # Non-Dahua search must return 400
            try:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/search?dvr=dvr2&channel=1&start=2026-01-01%2000:00:00&end=2026-01-01%2023:59:59"
                )
                self.fail("Expected HTTP 400")
            except urllib.error.HTTPError as err:
                self.assertEqual(err.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()


class TestCleanRoomOpsec(unittest.TestCase):
    def test_no_private_strings_in_repo(self) -> None:
        forbidden = (
            "rockwell",
            "rwrvr",
            "rvpark720",
            "rock2025",
            "10.10.2.",
            "10.10.100.",
            "10.5.5.",
            "fhawx",
            "wendy",
            "bathhouse",
        )
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part in (".git", "__pycache__") for part in path.parts):
                continue
            if path.resolve() == Path(__file__).resolve():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
            for needle in forbidden:
                self.assertNotIn(needle, text, f"OPSEC leak: '{needle}' found in {path}")


if __name__ == "__main__":
    unittest.main()
