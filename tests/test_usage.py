"""Verify subscription usage and machine resource readings."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import resources, server, usage
from app.agent_stream import run_streamed


def codex_event(timestamp: str, primary: float, secondary: float, reset: int = 2_000_000_000) -> str:
    """Return one Codex rollout token_count line with the given used percents."""
    limits = {"limit_id": "codex", "plan_type": "plus", "primary": {"used_percent": primary, "window_minutes": 300, "resets_at": reset}, "secondary": {"used_percent": secondary, "window_minutes": 10080, "resets_at": reset}}
    return json.dumps({"timestamp": timestamp, "type": "event_msg", "payload": {"type": "token_count", "rate_limits": limits}})


def claude_event(five: float | None, seven: float | None) -> dict:
    """Return a Claude rate_limit_event carrying the given utilization fractions."""
    windows = {}
    if five is not None:
        windows["five_hour"] = {"utilization": five, "resetsAt": 2_000_000_000, "status": "allowed"}
    if seven is not None:
        windows["seven_day"] = {"utilization": seven, "resetsAt": 2_000_100_000, "status": "allowed"}
    return {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": windows}}


class CodexUsageTest(unittest.TestCase):
    """Check reading rate limits from Codex rollout files."""

    def test_latest_non_empty_reading_of_the_newest_file_is_used(self):
        """Return the last rate limits of the newest rollout, skipping later events without them and broken lines."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old = root / "2026" / "11" / "17" / "rollout-old.jsonl"
            new = root / "2026" / "11" / "18" / "rollout-new.jsonl"
            for path in (old, new):
                path.parent.mkdir(parents=True)
            old.write_text(codex_event("2026-11-17T01:00:00Z", 10, 40) + "\n", encoding="utf-8")
            empty = json.dumps({"timestamp": "2026-11-18T03:00:00Z", "type": "event_msg", "payload": {"type": "token_count", "rate_limits": None}})
            new.write_text("{broken\n" + codex_event("2026-11-18T01:00:00Z", 5, 41) + "\n" + codex_event("2026-11-18T02:00:00Z", 20, 50) + "\n" + empty + "\n{also broken", encoding="utf-8")
            os.utime(old, (1, 1))
            reading = usage.read_codex_usage(root, now=1_900_000_000)
            self.assertEqual(reading["plan"], "plus")
            self.assertEqual(reading["observed_at"], "2026-11-18T02:00:00Z")
            self.assertEqual([(item["id"], item["label"], item["used_percent"], item["expired"]) for item in reading["windows"]], [("five_hour", "5時間", 20.0, False), ("weekly", "週", 50.0, False)])
            self.assertTrue(all(item["expired"] for item in usage.read_codex_usage(root, now=2_100_000_000)["windows"]))

    def test_missing_records_give_none(self):
        """Return None when the sessions folder is missing or has no rate limits."""
        with tempfile.TemporaryDirectory() as temporary:
            self.assertIsNone(usage.read_codex_usage(Path(temporary) / "none"))
            (Path(temporary) / "2026" / "11" / "18").mkdir(parents=True)
            (Path(temporary) / "2026" / "11" / "18" / "rollout-x.jsonl").write_text('{"type":"session_meta"}\n', encoding="utf-8")
            self.assertIsNone(usage.read_codex_usage(Path(temporary)))


class ClaudeUsageTest(unittest.TestCase):
    """Check saving and refreshing Claude readings."""

    def setUp(self):
        """Point the usage store at a temporary folder; return nothing."""
        self.temporary = tempfile.TemporaryDirectory()
        patcher = patch.object(usage, "STORE", Path(self.temporary.name) / ".usage")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temporary.cleanup)

    def test_events_are_saved_as_percent_and_merged(self):
        """Store fractions as percents, keep the window an event leaves out, and ignore other events."""
        usage.record_claude_event(claude_event(0.13, 0.43), now=1_900_000_000)
        usage.record_claude_event({"type": "assistant"}, now=1_900_000_001)
        usage.record_claude_event(claude_event(None, 0.5), now=1_900_000_100)
        reading = usage.read_claude_usage(now=1_900_000_200)
        self.assertEqual([(item["id"], item["used_percent"]) for item in reading["windows"]], [("five_hour", 13.0), ("seven_day", 50.0)])
        self.assertTrue(reading["observed_at"].startswith("2030-03-17"))

    def test_nothing_is_saved_without_a_store(self):
        """Do nothing when no store folder is configured."""
        with patch.object(usage, "STORE", None):
            usage.record_claude_event(claude_event(0.1, 0.2))
            self.assertIsNone(usage.read_claude_usage())

    def test_streamed_claude_run_records_its_rate_limit(self):
        """Save the reading from a rate_limit_event that appears in a running Claude CLI's output."""
        script = Path(self.temporary.name) / "fake-claude"
        script.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nprint({json.dumps(json.dumps(claude_event(0.25, 0.75)))})\n", encoding="utf-8")
        script.chmod(0o755)
        run_streamed([str(script)], "", self.temporary.name, "claude", lambda activity: None)
        self.assertEqual([item["used_percent"] for item in usage.read_claude_usage()["windows"]], [25.0, 75.0])

    def test_refresh_calls_the_cli_once_within_the_throttle_window(self):
        """Read usage through one CLI call and reuse it for a refresh made right after."""
        counter = Path(self.temporary.name) / "calls"
        script = Path(self.temporary.name) / "fake-claude"
        script.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nopen({str(counter)!r}, 'a').write('x')\nprint({json.dumps(json.dumps(claude_event(0.1, 0.2)))})\n", encoding="utf-8")
        script.chmod(0o755)
        first = usage.refresh_claude_usage(str(script), now=1_900_000_000)
        second = usage.refresh_claude_usage(str(script), now=1_900_000_010)
        self.assertEqual(counter.read_text(), "x")
        self.assertEqual(first, second)
        usage.refresh_claude_usage(str(script), now=1_900_000_100)
        self.assertEqual(counter.read_text(), "xx")

    def test_refresh_reports_a_cli_that_gives_no_reading(self):
        """Raise the CLI's error text when it returns no rate limit event."""
        script = Path(self.temporary.name) / "fake-claude"
        script.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.stderr.write('認証が必要です')\nsys.exit(1)\n", encoding="utf-8")
        script.chmod(0o755)
        with self.assertRaisesRegex(RuntimeError, "認証が必要です"):
            usage.refresh_claude_usage(str(script))


class ResourcesTest(unittest.TestCase):
    """Check CPU, GPU, and storage readings."""

    def test_cpu_percent_comes_from_the_difference_between_samples(self):
        """Compute the busy share from two /proc/stat samples and ignore idle and iowait time."""
        before = resources.read_cpu_times("cpu  100 0 100 700 100 0 0 0 0 0\n")
        after = resources.read_cpu_times("cpu  200 0 200 800 100 0 0 0 0 0\n")
        self.assertEqual((before, after), ((200, 1000), (400, 1300)))
        with patch.object(resources, "last_cpu", None), patch.object(resources, "read_cpu_times", side_effect=[(0, 100), (50, 200)]), patch.object(resources.time, "sleep"):
            self.assertEqual(resources.cpu_usage()["percent"], 50.0)
            with patch.object(resources, "read_cpu_times", return_value=(150, 300)):
                self.assertEqual(resources.cpu_usage()["percent"], 100.0)

    def test_gpu_reading_parses_nvidia_smi_and_tolerates_its_absence(self):
        """Parse the CSV rows of nvidia-smi and return an empty list when it is missing or fails."""
        ok = subprocess.CompletedProcess([], 0, "NVIDIA GeForce RTX 5070, 4, 1499, 12227, 29\n", "")
        self.assertEqual(resources.gpu_usage(lambda *a, **k: ok), [{"name": "NVIDIA GeForce RTX 5070", "percent": 4.0, "memory_used_mb": 1499.0, "memory_total_mb": 12227.0, "temperature": 29.0}])
        self.assertEqual(resources.gpu_usage(lambda *a, **k: subprocess.CompletedProcess([], 9, "", "error")), [])

        def missing(*args, **kwargs):
            """Raise as if nvidia-smi were not installed; return nothing."""
            raise FileNotFoundError

        self.assertEqual(resources.gpu_usage(missing), [])

    def test_storage_lists_each_filesystem_once(self):
        """Return one entry for paths on the same filesystem and skip paths that do not exist."""
        with tempfile.TemporaryDirectory() as temporary:
            entries = resources.storage_usage([Path(temporary), Path(temporary) / "child-missing", Path(temporary)])
            self.assertEqual(len(entries), 1)
            self.assertGreater(entries[0]["total"], 0)
            self.assertTrue(0 <= entries[0]["percent"] <= 100)


class UsageApiTest(unittest.TestCase):
    """Check the HTTP routes."""

    def test_every_static_file_is_served_without_listing_it_and_nothing_else(self):
        """Serve each HTML, CSS, and JavaScript file in the static folder, and refuse other files and paths outside it."""
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()

        def status(path: str) -> int:
            """Return the HTTP status of GET path on the test server."""
            try:
                with urlopen(f"http://127.0.0.1:{http.server_port}{path}") as response:
                    return response.status
            except HTTPError as error:
                return error.code

        try:
            names = [path.name for path in server.STATIC_ROOT.iterdir() if path.suffix in server.STATIC_SUFFIXES]
            self.assertIn("usage.mjs", names)
            self.assertEqual({name: status("/" + name) for name in names}, {name: 200 for name in names})
            self.assertEqual([status("/README.md"), status("/../server.py"), status("/%2e%2e/server.py"), status("/missing.js")], [404, 404, 404, 404])
        finally:
            http.shutdown()
            http.server_close()

    def test_usage_and_resource_routes(self):
        """Serve usage and resources as JSON and report a missing Claude CLI as an error."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "codex" / "2026" / "11" / "18"
            root.mkdir(parents=True)
            (root / "rollout-x.jsonl").write_text(codex_event("2026-11-18T02:00:00Z", 7, 33) + "\n", encoding="utf-8")
            http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{http.server_port}"
                with patch.object(usage, "CODEX_SESSIONS", Path(temporary) / "codex"), patch.object(usage, "STORE", Path(temporary) / ".usage"):
                    with urlopen(base + "/api/usage") as response:
                        data = json.load(response)
                    self.assertEqual([item["used_percent"] for item in data["codex"]["windows"]], [7.0, 33.0])
                    self.assertIsNone(data["claude"])
                with urlopen(base + "/api/resources") as response:
                    data = json.load(response)
                self.assertEqual(set(data), {"cpu", "gpu", "storage", "sampled_at"})
                self.assertTrue(data["storage"])
                with patch.dict(server.AGENT.cli_paths, {"claude": None}):
                    with self.assertRaises(HTTPError) as error:
                        urlopen(Request(base + "/api/usage/claude/refresh", data=b"{}", method="POST"))
                    self.assertEqual(error.exception.code, 400)
            finally:
                http.shutdown()
                http.server_close()


if __name__ == "__main__":
    unittest.main()
