"""Offline coverage. No desk startup, network, broker credentials or real orders."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from atrade import attention as a, client, gates, orders, plugins, server
from scripts import assetfeed_worker as worker, attention as cli

DAY = date(2026, 12, 29)
NAME = "crowd-attention"
RUN = f"/api/scanners/{NAME}/run"
TOGGLE = f"/api/plugins/{NAME}/enabled"


class Scoring(unittest.TestCase):
    def setUp(self):
        self.doc = cli.demo_data("SPY", DAY)

    def test_demo(self):
        result = a.score(self.doc, "SPY", DAY)
        self.assertEqual((result["count"], result["baseline"], result["ratio"],
                          result["mood"], result["spike"]), (30, 10, 3, 72, True))

    def test_dedup_and_privacy(self):
        rows = [dict(symbol="SPY", date=d, authors=[" alice ", "alice", "bob"],
                     complete=True) for d in a.dates(DAY)]
        doc = cli.authors("SPY", rows, DAY)
        self.assertNotIn("alice", json.dumps(doc))
        self.assertEqual(a.score(doc, "SPY", DAY)["count"], 2)
        rows[-1]["complete"] = False
        with self.assertRaises(ValueError):
            cli.authors("SPY", rows, DAY)

    def test_threshold_and_zero(self):
        for base, n, expected in [(9, 19, False), (10, 20, True), (11, 21, False),
                                  (0, 80, None), (11, 22, True)]:
            for row in self.doc["days"]:
                row["count"] = base
            self.doc["days"][-1]["count"] = n
            self.assertIs(a.score(self.doc, "SPY", DAY)["spike"], expected)

    def test_stale_duplicate_partial_wrong_source(self):
        for k, v in [("date", "2026-12-27"), ("date", "2026-12-29"),
                     ("count", None), ("count", True), ("count", -1), ("count", 1.2),
                     ("mood", float("nan")), ("mood", 101)]:
            doc = cli.demo_data("SPY", DAY)
            doc["days"][-1][k] = v
            with self.assertRaises(ValueError):
                a.score(doc, "SPY", DAY)
        for change in (dict(symbol="AAPL"), dict(metric="mentions"), dict(days=[])):
            with self.assertRaises(ValueError):
                a.score(dict(self.doc, **change), "SPY", DAY)


class Desk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.cache = self.home / "attention"
        self.cache.mkdir()
        self.path = self.cache / "SPY.json"
        self.path.write_text(json.dumps(cli.demo_data("SPY", DAY)))
        for change in (patch.object(gates, "STATE_DIR", self.home),
                       patch.object(gates, "STATE_PATH", self.home / "gates.json"),
                       patch.object(plugins, "REGISTRY", plugins.Registry()),
                       patch.object(a, "today_utc", return_value=DAY),
                       patch.object(cli, "HOME", self.home), patch.object(cli, "CACHE", self.cache)):
            change.start()
            self.addCleanup(change.stop)
        self.c = TestClient(server.app)
        self.addCleanup(self.c.close)
        self.dir = self.home / "scanners" / NAME
        self.dir.mkdir(parents=True)
        (self.dir / "plugin.yaml").write_text("enabled: true\n")
        (self.dir / "__init__.py").write_text("raise RuntimeError('must never run')")

    def run_scan(self, **kw):
        return self.c.post(RUN, json={"symbol": "SPY", **kw})

    def toggle(self, on=True):
        response = self.c.post(TOGGLE, json={"enabled": on})
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["enabled"], on)

    def test_opt_in_run_disable_reload(self):
        self.assertEqual(self.run_scan().status_code, 404)
        self.toggle()
        meta = self.c.get("/api/plugins").json()
        self.assertTrue(meta["scanners"][0]["runnable"])
        self.assertNotIn("fn", meta["scanners"][0])
        self.assertTrue(any(p.get("scanner") == NAME for p in meta["panels"]))
        self.c.post("/api/plugins/reload")
        self.assertEqual(self.run_scan().json()["ratio"], 3)
        self.toggle(False)
        self.assertEqual(self.run_scan().status_code, 404)
        self.toggle()
        (self.home / "plugins.json").write_text('{"enabled": true}')
        self.c.post("/api/plugins/reload")
        self.assertEqual(self.run_scan().status_code, 404)

    def test_no_integration_side_effects(self):
        reg = plugins.registry()
        before = list(reg.risk_rules)
        self.assertEqual(len(before), 7)
        with (patch.object(client, "trading") as trading, patch.object(orders, "submit") as submit,
              patch.object(gates, "open_gate") as arm, patch.object(reg, "fire") as fire,
              patch.object(subprocess, "run") as run, patch("socket.create_connection") as net):
            self.toggle()
            state = (self.home / "plugins.json").read_bytes()
            self.assertEqual(self.run_scan().status_code, 200)
            self.assertEqual((self.home / "plugins.json").read_bytes(), state)
            self.assertFalse(gates.STATE_PATH.exists())
            self.toggle(False)
            for call in (trading, submit, arm, fire, run, net):
                call.assert_not_called()
        self.assertEqual(reg.risk_rules, before)
        self.assertFalse(gates.check("live").allowed)
        args = dict(symbol="SPY", qty=999, legs=[dict(ratio=1, symbol="SPY", bid=1, ask=1.1, mid=1.05)],
                    analytics={"loss_unbounded": True}, strategy={"risk": "undefined"}, source="test")
        vetoes = reg.check_risk(mode="live", **args)
        self.assertTrue(any(v.rule.endswith(":limit_size") for v in vetoes))
        self.assertTrue(any(v.rule.endswith(":undefined_risk") for v in vetoes))

    def test_input_validation(self):
        self.toggle()
        for body in ({"symbol": "../x"}, {"symbol": ""}, {"symbol": "A B"},
                     {"symbol": 2}, {"qty": 5}, {"url": "https://example.org"}):
            self.assertEqual(self.run_scan(**body).status_code, 422)
        self.assertEqual(self.c.post(TOGGLE, json={"enabled": "false"}).status_code, 422)
        self.assertEqual(self.c.get(RUN).status_code, 405)

    def test_bad_snapshots(self):
        self.toggle()
        for raw in ("{", "x" * 16385, "null", json.dumps(cli.demo_data("SPY", date(2026, 12, 20)))):
            self.path.write_text(raw)
            self.assertEqual(self.run_scan().status_code, 503)
        self.path.unlink()
        self.assertEqual(self.run_scan().status_code, 503)
        self.path.symlink_to(self.home / "plugins.json")
        self.assertEqual(self.run_scan().status_code, 503)

    def test_legacy_toggle_and_no_web_callback(self):
        path = self.home / "plugins" / "legacy"
        path.mkdir(parents=True)
        (path / "plugin.yaml").write_text("enabled: false")
        (path / "__init__.py").write_text('def register(ctx): ctx.register_scanner("other", print)')
        r = plugins.registry()
        self.assertFalse(r.plugins["legacy"].enabled)
        r.toggle("legacy", True)
        self.assertTrue(r.plugins["legacy"].enabled)
        self.assertIn("other", r.scanners)
        self.assertEqual(self.c.post("/api/scanners/other/run", json={"symbol": "SPY"}).status_code, 404)
        self.toggle()
        r.scanners[NAME]["fn"] = mock = Mock()
        self.assertEqual(self.run_scan().status_code, 404)
        mock.assert_not_called()

    def test_no_key_storage(self):
        ctx = plugins.PluginContext(plugins.registry(), NAME)
        with self.assertRaises(ValueError):
            ctx.register_config({"api_key": {"type": "str", "default": "fake-private"}})
        route = f"/api/plugins/{NAME}/config"
        self.assertEqual(self.c.post(route, json={"values": {"token": "fake-private"}}).status_code, 400)
        self.assertNotIn("fake-private", self.c.get("/api/plugins").text)
        self.assertNotIn("fake-private", self.c.get(route).text)

    def test_real_cli_local_import_and_invalid_update(self):
        payload = self.home / "authors.json"
        data = [dict(date=d, symbol="AAPL", complete=True, authors=["abc", "abc", "def"])
                for d in a.dates(datetime.now(timezone.utc).date())]
        payload.write_text(json.dumps(data))
        cmd = [sys.executable, "scripts/attention.py", "--authors", str(payload), "AAPL"]
        env = dict(os.environ, ALPACA_DESK_HOME=str(self.home))
        subprocess.run(cmd, env=env, capture_output=True, check=True)
        path = self.cache / "AAPL.json"
        before = path.read_bytes()
        self.assertNotIn(b"abc", before)
        self.assertEqual(json.loads(before)["days"][0]["count"], 2)
        payload.write_text("[]")
        self.assertNotEqual(subprocess.run(cmd, env=env, capture_output=True).returncode, 0)
        self.assertEqual(path.read_bytes(), before)

    def test_raising_rule_still_vetoes(self):
        self.toggle()
        reg = plugins.registry()
        reg.risk_rules.append(("broken", Mock(side_effect=RuntimeError("invalid"))))
        vetoes = reg.check_risk(mode="paper", source="test", symbol="SPY", qty=1, legs=[],
                                analytics={}, strategy={})
        self.assertIn("broken", [v.rule for v in vetoes])

    def test_cache_and_cooldown(self):
        with patch.dict(os.environ, ASSETFEED_API_KEY="fake"), patch.object(cli, "fetch") as fetch:
            doc = dict(cli.demo_data("SPY", DAY), source="assetfeed", metric="mentions")
            fetch.return_value = doc
            cli.save(self.path, cli.collect("SPY", DAY))
            self.assertEqual(cli.collect("SPY", DAY), doc)
            with self.assertRaises(SystemExit):
                cli.collect("AAPL", DAY)
            fetch.assert_called_once_with("SPY")


class Provider(unittest.TestCase):
    def setUp(self):
        conn = patch.object(worker.http.client, "HTTPSConnection")
        self.connection = conn.start()
        self.addCleanup(conn.stop)
        self.http = self.connection.return_value
        self.reply = self.http.getresponse.return_value
        self.reply.status = 200

    def data(self, kind, **changes):
        data = dict(asset={"class": "stock", "identifier": "SPY"}, kind=kind,
                    series=[dict(date=d, value=25) for d in a.dates(DAY)])
        data.update(changes)
        return json.dumps(dict(success=True, data=data)).encode()

    def test_requests_and_label(self):
        self.reply.read.side_effect = [self.data("mentions"), self.data("index")]
        doc = worker.snapshot("SPY", "fake", DAY)
        self.assertEqual(a.score(doc, "SPY", DAY)["metric"], "mentions")
        self.assertEqual(self.connection.call_count, 2)
        self.connection.assert_called_with("api.assetfeed.com", timeout=4)
        for call in self.http.request.call_args_list:
            self.assertEqual(call.args[0], "GET")
            self.assertIn("identifier=SPY", call.args[1])
            self.assertNotIn("fake", call.args[1])

    def test_no_redirect_retry_or_bad_data(self):
        for code in (302, 403, 429, 500):
            self.reply.status = code
            with self.assertRaises(ValueError):
                worker.snapshot("SPY", "fake", DAY)
        self.assertEqual(self.http.request.call_count, 4)
        self.reply.status = 200
        for payload in [self.data("index"), self.data("mentions", asset={"class":"stock","identifier":"AAPL"}),
                        self.data("mentions", series=[]), b"{" , b"x"*65537]:
            self.reply.read.return_value = payload
            with self.assertRaises(ValueError):
                worker.snapshot("SPY", "fake", DAY)

    def test_worker_isolation_timeout(self):
        with patch.dict(os.environ, ASSETFEED_API_KEY="fake", ALPACA_SECRET_KEY="private"), \
                patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("worker",12)) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                cli.fetch("SPY")
            self.assertEqual(run.call_args.kwargs["env"], {})
            self.assertEqual(run.call_args.kwargs["timeout"], 12)
            self.assertEqual(run.call_args.kwargs["input"], b"fake")
            self.assertNotIn("fake", run.call_args.args[0])
