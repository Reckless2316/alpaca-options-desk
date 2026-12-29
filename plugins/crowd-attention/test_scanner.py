"""Offline tests for the crowd-attention scanner. No network, no real key.

    python plugins/crowd-attention/test_scanner.py
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from datetime import date, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))


def load_plugin():
    spec = importlib.util.spec_from_file_location("crowd_attention", HERE / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def week(end: date, weekday_values, weekend_value=10):
    """Seven days ending on ``end``; weekdays take ``weekday_values`` in order."""
    values = iter(weekday_values)
    out = []
    for back in range(6, -1, -1):
        d = end - timedelta(days=back)
        out.append({"date": d.isoformat(),
                    "value": weekend_value if d.weekday() >= 5 else next(values)})
    return out


TUESDAY = date(2026, 6, 9)


class FakeApi:
    def __init__(self, series):
        self.series = series          # {(identifier, kind): list | Exception}
        self.calls = []

    def __call__(self, request, timeout=None):
        url = urlparse(request.full_url)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.calls.append((url.netloc + url.path, q, dict(request.header_items())))
        answer = self.series[(q["identifier"], q["kind"])]
        if isinstance(answer, Exception):
            raise answer
        body = {"success": True, "data": {"kind": q["kind"], "series": answer}, "meta": None}
        return io.BytesIO(json.dumps(body).encode())


def http_error(code):
    return urllib.error.HTTPError("https://api.assetfeed.com", code, "x", {}, io.BytesIO(b"{}"))


class ScannerTest(unittest.TestCase):
    def setUp(self):
        self.plugin = load_plugin()
        env = mock.patch.dict(os.environ, {"ASSETFEED_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)

    def scan(self, api, symbols):
        return self.plugin.scan(symbols, opener=api)

    def test_flags_a_jump_and_adds_mood(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [100, 110, 90, 100, 300]),
                       ("AAPL", "index"): week(TUESDAY, [50, 50, 50, 50, 72])})
        [row] = self.scan(api, ["aapl"])
        self.assertEqual(
            row, {"symbol": "AAPL", "date": "2026-06-09", "mentions": 300, "usual": 100,
                  "ratio": 3.0, "flag": True, "mood": 72, "note": ""})

    def test_requests_seven_days_with_the_key_in_a_header(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [100] * 5)})
        self.scan(api, ["AAPL"])
        [(path, query, headers)] = api.calls
        self.assertEqual(path, "api.assetfeed.com/api/v2/get_chart_data")
        self.assertEqual(query, {"class": "stock", "identifier": "AAPL",
                                 "kind": "mentions", "days": "7"})
        self.assertEqual(headers["Authorization"], "Bearer test-key")

    def test_mood_is_only_requested_for_flagged_tickers(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [100] * 5)})
        [row] = self.scan(api, ["AAPL"])
        self.assertEqual((row["flag"], row["mood"]), (False, None))
        self.assertEqual([c[1]["kind"] for c in api.calls], ["mentions"])

    def test_known_etfs_are_asked_as_etf(self):
        api = FakeApi({("SPY", "mentions"): week(TUESDAY, [100] * 5)})
        self.scan(api, ["SPY"])
        self.assertEqual(api.calls[0][1]["class"], "etf")

    def test_no_false_spike_whatever_day_the_window_ends_on(self):
        for back in range(7):
            end = TUESDAY + timedelta(days=back)
            with self.subTest(end=end.strftime("%A")):
                api = FakeApi({("AAPL", "mentions"): week(end, [1000] * 5, weekend_value=200)})
                [row] = self.scan(api, ["AAPL"])
                self.assertEqual((row["flag"], row["ratio"]), (False, 1.0))
                self.assertLess(date.fromisoformat(row["date"]).weekday(), 5)

    def test_window_ending_the_day_before_yesterday(self):
        end = date.today() - timedelta(days=2)
        api = FakeApi({("AAPL", "mentions"): week(end, [100] * 5)})
        [row] = self.scan(api, ["AAPL"])
        self.assertEqual((row["usual"], row["ratio"], row["note"]), (100, 1.0, ""))
        self.assertLessEqual(date.fromisoformat(row["date"]), end)

    def test_one_quiet_holiday_does_not_move_the_usual_level(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [100, 5, 100, 100, 150])})
        [row] = self.scan(api, ["AAPL"])
        self.assertEqual((row["usual"], row["ratio"], row["flag"]), (100, 1.5, False))

    def test_small_counts_are_not_flagged(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [3, 3, 3, 3, 12])})
        [row] = self.scan(api, ["AAPL"])
        self.assertFalse(row["flag"])

    def test_null_days_are_skipped_not_counted_as_zero(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [100, 100, 100, 300, None]),
                       ("AAPL", "index"): week(TUESDAY, [50, 50, 50, None, 50])})
        [row] = self.scan(api, ["AAPL"])
        self.assertEqual((row["date"], row["mentions"], row["usual"]), ("2026-06-08", 300, 100))
        self.assertIsNone(row["mood"])
        self.assertIn("mood: n/a", self.plugin.format_rows([row]))

    def test_a_null_day_in_the_middle_does_not_lower_the_usual_level(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [100, None, 100, 100, 100])})
        [row] = self.scan(api, ["AAPL"])
        self.assertEqual((row["usual"], row["ratio"]), (100, 1.0))

    def test_too_few_days_means_no_comparison(self):
        api = FakeApi({("AAPL", "mentions"): week(TUESDAY, [None, None, 100, 100, 900])})
        [row] = self.scan(api, ["AAPL"])
        self.assertEqual((row["ratio"], row["usual"], row["flag"]), (None, None, False))
        self.assertEqual(row["note"], "too few weekdays to compare")

    def test_one_bad_ticker_does_not_stop_the_screen(self):
        api = FakeApi({("ZZZZ", "mentions"): http_error(422),
                       ("AAPL", "mentions"): week(TUESDAY, [100] * 5)})
        rows = self.scan(api, ["ZZZZ", "AAPL"])
        self.assertEqual(rows[0]["note"], "no data (HTTP 422)")
        self.assertEqual(rows[1]["ratio"], 1.0)

    def test_stops_when_the_key_is_refused(self):
        api = FakeApi({("AAPL", "mentions"): http_error(429)})
        with self.assertRaisesRegex(self.plugin.ScanError, "429"):
            self.scan(api, ["AAPL", "MSFT"])
        self.assertEqual(len(api.calls), 1)

    def test_refused_key_and_request_limit_are_named(self):
        for code, words in ((401, "refused the API key"), (403, "refused the API key"),
                            (429, "request limit reached")):
            with self.subTest(code=code):
                api = FakeApi({("AAPL", "mentions"): http_error(code)})
                with self.assertRaisesRegex(self.plugin.ScanError, words):
                    self.scan(api, ["AAPL"])

    def test_days_can_be_raised_and_a_refusal_says_so(self):
        api = FakeApi({("AAPL", "mentions"): http_error(403)})
        with mock.patch.dict(os.environ, {"ASSETFEED_DAYS": "30"}):
            with self.assertRaisesRegex(self.plugin.ScanError, "30 days.*ASSETFEED_DAYS"):
                self.scan(api, ["AAPL"])
        self.assertEqual(api.calls[0][1]["days"], "30")

    def test_missing_key_is_explained_before_any_request(self):
        api = FakeApi({})
        with mock.patch.dict(os.environ, {"ASSETFEED_API_KEY": ""}):
            with self.assertRaisesRegex(self.plugin.ScanError, "ASSETFEED_API_KEY"):
                self.scan(api, ["AAPL"])
        self.assertEqual(api.calls, [])

    def test_command_line_explains_a_missing_key_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            # A blank variable wins over any .env, so no request can be made.
            env = dict(os.environ, ALPACA_DESK_HOME=tmp, ASSETFEED_API_KEY="")
            done = subprocess.run(
                [sys.executable, str(HERE / "__init__.py"), "AAPL"],
                capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stderr.strip(), "ASSETFEED_API_KEY is not set.")

    def test_desk_loads_it_as_a_scanner_with_saved_settings(self):
        from atrade import gates, plugins
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gates, "STATE_DIR", Path(tmp)):
            plugins.set_config("crowd-attention", {"symbols": "msft"})
            reg = plugins.Registry().load()
            self.assertIsNone(reg.plugins["crowd-attention"].error)
            api = FakeApi({("MSFT", "mentions"): week(TUESDAY, [100] * 5)})
            [row] = reg.scanners["crowd-attention"]["fn"](opener=api)
        self.assertEqual(row["symbol"], "MSFT")


if __name__ == "__main__":
    unittest.main()
