"""Unit tests for observed model profiles from Bifrost logs.db."""

from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import bifrost_profiles  # noqa: E402


def _ts(moment: dt.datetime) -> str:
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f000+00:00")


def _make_db(path: str, rows: list[tuple]) -> None:
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE logs (provider TEXT, model TEXT, status TEXT, latency REAL, "
        "token_usage TEXT, object_type TEXT, timestamp TEXT)"
    )
    con.executemany(
        "INSERT INTO logs (provider, model, status, latency, token_usage, object_type, timestamp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    con.close()


def _usage(prompt: int, cached: int) -> str:
    return json.dumps(
        {"prompt_tokens": prompt, "prompt_tokens_details": {"cached_read_tokens": cached}}
    )


class TestPureStats(unittest.TestCase):
    def test_percentile(self) -> None:
        self.assertIsNone(bifrost_profiles.percentile([], 50))
        self.assertEqual(bifrost_profiles.percentile([100.0], 95), 100.0)
        self.assertEqual(bifrost_profiles.percentile([100, 200, 300], 50), 200.0)
        self.assertAlmostEqual(bifrost_profiles.percentile([100, 200, 300], 95), 290.0)

    def test_parse_token_usage(self) -> None:
        self.assertEqual(bifrost_profiles.parse_token_usage(_usage(100, 40)), (100, 40))
        self.assertIsNone(bifrost_profiles.parse_token_usage(""))
        self.assertIsNone(bifrost_profiles.parse_token_usage("not json"))
        self.assertIsNone(bifrost_profiles.parse_token_usage("{}"))
        self.assertEqual(
            bifrost_profiles.parse_token_usage(json.dumps({"prompt_tokens": 50})), (50, 0)
        )

    def test_summarize_rows(self) -> None:
        rows = [
            ("success", 100.0, _usage(1000, 800)),
            ("success", 300.0, _usage(1000, 200)),
            ("error", 50.0, ""),
            ("cancelled", 20.0, ""),
        ]
        stats = bifrost_profiles.summarize_rows(rows)
        self.assertEqual(stats["requests"], 4)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["success_rate"], 0.5)
        self.assertEqual(stats["latency_p50_ms"], 200.0)
        self.assertEqual(stats["latency_p95_ms"], 290.0)
        self.assertEqual(stats["cache_hit_ratio"], 0.5)

    def test_no_success_and_no_tokens(self) -> None:
        stats = bifrost_profiles.summarize_rows([("error", 10.0, "")])
        self.assertEqual(stats["requests"], 1)
        self.assertEqual(stats["errors"], 1)
        self.assertEqual(stats["success_rate"], 0.0)
        self.assertIsNone(stats["latency_p50_ms"])
        self.assertIsNone(stats["latency_p95_ms"])
        self.assertIsNone(stats["cache_hit_ratio"])

    def test_build_profiles_groups_and_skips_empty_model(self) -> None:
        now = dt.datetime(2026, 12, 31, 0, 0, tzinfo=dt.timezone.utc)
        rows = [
            ("prov-a", "m1", "success", 100.0, _usage(100, 50)),
            ("prov-a", "m1", "success", 200.0, _usage(100, 50)),
            ("prov-b", "m2", "error", 5.0, ""),
            ("prov-a", "", "success", 10.0, ""),
        ]
        data = bifrost_profiles.build_profiles(rows, window_hours=12, now=now)
        self.assertEqual(data["window_hours"], 12)
        self.assertEqual(data["generated_at"], now.isoformat())
        self.assertEqual(sorted(data["models"]), ["prov-a/m1", "prov-b/m2"])
        self.assertEqual(data["models"]["prov-a/m1"]["requests"], 2)
        self.assertEqual(data["models"]["prov-a/m1"]["cache_hit_ratio"], 0.5)
        self.assertEqual(data["models"]["prov-b/m2"]["errors"], 1)


class TestLogsDb(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "logs.db")
        self.now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
        recent = self.now - dt.timedelta(hours=1)
        recent2 = self.now - dt.timedelta(hours=2)
        old = self.now - dt.timedelta(hours=48)
        old_with_offset = (self.now - dt.timedelta(hours=25)).astimezone(dt.timezone(dt.timedelta(hours=3)))
        _make_db(
            self.db,
            [
                ("prov-a", "m1", "success", 100.0, _usage(1000, 800), "responses", _ts(recent)),
                ("prov-a", "m1", "success", 300.0, _usage(1000, 200), "responses", _ts(recent2)),
                ("prov-a", "m1", "error", 50.0, "", "responses", _ts(recent)),
                ("prov-a", "m1", "cancelled", 20.0, "", "responses", _ts(recent)),
                ("prov-a", "m1", "success", 999.0, _usage(9999, 0), "list", _ts(recent)),
                ("prov-a", "", "success", 10.0, _usage(10, 0), "responses", _ts(recent)),
                ("prov-a", "m1", "success", 5000.0, _usage(9999, 0), "responses", _ts(old)),
                ("prov-b", "m2", "success", 40.0, "", "responses", _ts(recent)),
                ("prov-c", "m3", "success", 70.0, "", "responses", old_with_offset.isoformat()),
            ],
        )

    def test_load_rows_filters_window_and_list_objects(self) -> None:
        rows = bifrost_profiles.load_rows(self.db, hours=24, now=self.now)
        pairs = sorted((r[0], r[1]) for r in rows)
        self.assertEqual(pairs.count(("prov-a", "m1")), 4)
        self.assertEqual(pairs.count(("prov-b", "m2")), 1)
        self.assertNotIn(("prov-c", "m3"), pairs)
        self.assertNotIn(("prov-a", ""), pairs)

    def test_load_rows_missing_db(self) -> None:
        self.assertEqual(bifrost_profiles.load_rows(os.path.join(self.tmp.name, "nope.db")), [])

    def test_profiles_from_db(self) -> None:
        rows = bifrost_profiles.load_rows(self.db, hours=24, now=self.now)
        data = bifrost_profiles.build_profiles(rows, window_hours=24, now=self.now)
        m1 = data["models"]["prov-a/m1"]
        self.assertEqual(m1["requests"], 4)
        self.assertEqual(m1["errors"], 1)
        self.assertEqual(m1["success_rate"], 0.5)
        self.assertEqual(m1["latency_p50_ms"], 200.0)
        self.assertEqual(m1["latency_p95_ms"], 290.0)
        self.assertEqual(m1["cache_hit_ratio"], 0.5)
        m2 = data["models"]["prov-b/m2"]
        self.assertEqual(m2["requests"], 1)
        self.assertEqual(m2["success_rate"], 1.0)
        self.assertEqual(m2["latency_p50_ms"], 40.0)
        self.assertIsNone(m2["cache_hit_ratio"])

    def test_write_profiles_atomic(self) -> None:
        out = os.path.join(self.tmp.name, "cache", "bifrost", "profiles.json")
        bifrost_profiles.write_profiles({"models": {}}, out)
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"models": {}})
        leftovers = [f for f in os.listdir(os.path.dirname(out)) if f.startswith(".profiles.")]
        self.assertEqual(leftovers, [])

    def test_cli_json_writes_file(self) -> None:
        out = os.path.join(self.tmp.name, "profiles.json")
        buf = StringIO()
        with redirect_stdout(buf):
            rc = bifrost_profiles.main(
                ["--logs-db", self.db, "--hours", "24", "--out", out, "--json"]
            )
        self.assertEqual(rc, 0)
        printed = json.loads(buf.getvalue())
        self.assertIn("prov-a/m1", printed["models"])
        with open(out, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["window_hours"], 24)
        self.assertIn("generated_at", saved)

    def test_cli_table_default(self) -> None:
        out = os.path.join(self.tmp.name, "profiles.json")
        buf = StringIO()
        with redirect_stdout(buf):
            rc = bifrost_profiles.main(["--logs-db", self.db, "--out", out])
        self.assertEqual(rc, 0)
        self.assertIn("prov-a/m1", buf.getvalue())
        self.assertIn("Wrote", buf.getvalue())

    def test_cli_rejects_nonpositive_hours(self) -> None:
        buf = StringIO()
        with redirect_stdout(buf), redirect_stderr(StringIO()):
            rc = bifrost_profiles.main(["--logs-db", self.db, "--hours", "0"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
