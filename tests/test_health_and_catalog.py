"""Synthetic unit tests for adaptive TTL health state and Codex catalog sync."""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import sys
import tempfile
import unittest

SCRIPTS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts"))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import bifrost_health  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "sync_codex_catalog", os.path.join(SCRIPTS_DIR, "sync-codex-catalog.py")
)
sync_codex_catalog = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(sync_codex_catalog)


class TestAdaptiveHealth(unittest.TestCase):
    def test_backoff_and_automatic_ttl_recovery(self) -> None:
        store = {"schema_version": 1, "entries": {}}
        t0 = 1_700_000_000.0

        rec1 = bifrost_health.record_result(
            store, "prov-a/model-1", ok=False, http_status=503, message="service unavailable", now_ts=t0
        )
        self.assertEqual(rec1["status"], "degraded")
        self.assertEqual(rec1["reason_class"], "transient_5xx")
        self.assertEqual(rec1["ttl_seconds"], 300)

        # Active during cooldown
        st, detail = bifrost_health.effective_status(rec1, now_ts=t0 + 60)
        self.assertEqual(st, "degraded")
        self.assertIn("transient_5xx", detail)

        # Automatically recovers to unknown after TTL expiry (never permanently banned)
        st_after, _ = bifrost_health.effective_status(rec1, now_ts=t0 + 301)
        self.assertEqual(st_after, "unknown")

        # Second consecutive failure increases backoff
        rec2 = bifrost_health.record_result(
            store, "prov-a/model-1", ok=False, http_status=503, now_ts=t0 + 305
        )
        self.assertEqual(rec2["consecutive_failures"], 2)
        self.assertEqual(rec2["ttl_seconds"], 900)

        # Success clears degradation immediately
        rec_ok = bifrost_health.record_result(
            store, "prov-a/model-1", ok=True, http_status=200, now_ts=t0 + 400
        )
        self.assertEqual(rec_ok["status"], "ok")
        self.assertEqual(rec_ok["consecutive_failures"], 0)
        self.assertEqual(bifrost_health.effective_status(rec_ok, now_ts=t0 + 405)[0], "ok")

    def test_passive_logs_db_ingestion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "logs.db")
            con = sqlite3.connect(db)
            con.execute(
                "CREATE TABLE logs (provider TEXT, model TEXT, object_type TEXT, status TEXT, error_details TEXT, timestamp TEXT)"
            )
            con.executemany(
                "INSERT INTO logs VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("prov-a", "bad-model", "responses", "error", '{"status_code":503}', "2026-12-22 01:00:00"),
                    ("prov-a", "bad-model", "responses", "error", '{"status_code":503}', "2026-12-22 01:05:00"),
                    ("prov-a", "good-model", "responses", "error", '{"status_code":503}', "2026-12-22 01:00:00"),
                    ("prov-a", "good-model", "responses", "success", "", "2026-12-22 01:10:00"),
                ],
            )
            con.commit()
            con.close()

            store = {"schema_version": 1, "entries": {}}
            now = 1_797_905_400.0  # 2026-12-22 02:10:00 UTC
            n = bifrost_health.ingest_from_logs(store, db, lookback_hours=6.0, now_ts=now)
            self.assertEqual(n, 2)
            self.assertEqual(store["entries"]["prov-a/bad-model"]["status"], "degraded")
            self.assertEqual(store["entries"]["prov-a/good-model"]["status"], "ok")

            # Models containing '/' (e.g. org/model) must keep their provider prefix (no cross-provider collision!)
            con = sqlite3.connect(db)
            con.execute(
                "INSERT INTO logs VALUES ('prov-x', 'org/m1', 'responses', 'error', '{\"status_code\":429}', '2026-12-22 02:04:00')"
            )
            con.execute(
                "INSERT INTO logs VALUES ('prov-x', 'org/m1', 'responses', 'error', '{\"status_code\":429}', '2026-12-22 02:05:00')"
            )
            con.execute(
                "INSERT INTO logs VALUES ('prov-y', 'org/m1', 'responses', 'success', '', '2026-12-22 02:06:00')"
            )
            con.commit()
            con.close()
            store2 = {"schema_version": 1, "entries": {}}
            bifrost_health.ingest_from_logs(store2, db, lookback_hours=6.0, now_ts=now)
            self.assertEqual(store2["entries"]["prov-x/org/m1"]["status"], "degraded")
            self.assertEqual(store2["entries"]["prov-y/org/m1"]["status"], "ok")

    def test_rejects_unsupported_future_health_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hp = os.path.join(tmp, "health.json")
            with open(hp, "w", encoding="utf-8") as fh:
                fh.write('{"schema_version": 99, "entries": {}}\n')
            with self.assertRaises(SystemExit):
                bifrost_health.load_health(hp)


class TestCodexCatalogSync(unittest.TestCase):
    def test_hide_degraded_vs_show_all_and_context_inference(self) -> None:
        t0 = 1_700_000_000.0
        store = {"schema_version": 1, "entries": {}}
        bifrost_health.record_result(
            store, "gw/flaky-model", ok=False, http_status=503, now_ts=t0
        )
        raw = [
            {"id": "gw-anthropic/claude-fable-5-2"},
            {"id": "gw/flaky-model"},
            {"id": "gw/gpt-image-1"},
        ]

        # Default hides degraded models during active TTL and skips non-chat media models
        entries, stats = sync_codex_catalog.build_catalog_entries(
            raw, store, show_all=False, now_ts=t0 + 60
        )
        self.assertEqual(stats["included"], 1)
        self.assertEqual(stats["hidden_degraded"], 1)
        self.assertEqual(stats["skipped_non_chat"], 1)
        self.assertEqual(entries[0]["slug"], "gw-anthropic/claude-fable-5-2")
        self.assertEqual(entries[0]["context_window"], 1_000_000)
        self.assertEqual(entries[0]["max_context_window"], 1_000_000)
        # Codex CLI 0.178+ required schema fields
        self.assertIsInstance(entries[0]["support_verbosity"], bool)
        self.assertEqual(entries[0]["truncation_policy"], {"mode": "tokens", "limit": 10000})
        self.assertEqual(entries[0]["experimental_supported_tools"], [])

        # --default-context-window caps default while keeping max_context_window at full model capacity
        capped, _ = sync_codex_catalog.build_catalog_entries(
            raw, store, show_all=False, default_context_window=272_000, now_ts=t0 + 60
        )
        self.assertEqual(capped[0]["context_window"], 272_000)
        self.assertEqual(capped[0]["max_context_window"], 1_000_000)

        # --show-all keeps degraded entry with badge and demotes priority (+10000)
        all_entries, stats_all = sync_codex_catalog.build_catalog_entries(
            raw, store, show_all=True, now_ts=t0 + 60
        )
        self.assertEqual(stats_all["included"], 2)
        flaky = next(e for e in all_entries if e["slug"] == "gw/flaky-model")
        healthy = next(e for e in all_entries if e["slug"] == "gw-anthropic/claude-fable-5-2")
        self.assertIn("[!", flaky["display_name"])
        self.assertGreater(flaky["priority"], healthy["priority"] + 5000)

        # After TTL expires, flaky model automatically re-appears even without --show-all
        recovered, stats_rec = sync_codex_catalog.build_catalog_entries(
            raw, store, show_all=False, now_ts=t0 + 600
        )
        self.assertEqual(stats_rec["included"], 2)
        self.assertEqual(stats_rec["hidden_degraded"], 0)
        self.assertEqual({e["slug"] for e in recovered}, {"gw-anthropic/claude-fable-5-2", "gw/flaky-model"})


if __name__ == "__main__":
    unittest.main()
