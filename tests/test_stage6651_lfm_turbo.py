"""Tests for Stage 6.6.5.1 — LFM2.5 Turbo Optimization & Compass Diag Entry-Point Repair."""

import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")

import ai_worker
import benchmark_lfm_unoq as bench
import chat
import navigation as nav
from sensor_sources import SensorSources
import unoq_app
from unoq_bridge import BridgeLink


REPO_ROOT = Path(__file__).resolve().parent.parent


class _CompDiagMockBridge:
    def __init__(self):
        self.handler = None
        self.seq = 0
        self.session = ""
        self.samples = 0

    def provide(self, name, cb):
        assert name == "sx_event"
        self.handler = cb

    def connect(self, timeout):
        return True

    def disconnect(self):
        pass

    def emit(self, kind, session="", fid=0, action=""):
        self.seq += 1
        self.handler(kind, session, fid, action, self.seq)

    def call(self, name, *args, **kwargs):
        if name == "sx_sensor_heartbeat":
            self.session = args[0]
            self.samples += 1
            t_ms = int(time.monotonic() * 1000) & 0xFFFFFFFF
            self.emit("compass", self.session, t_ms, "200,0,0")
            return f"OK,{self.samples},15,200,0,0"
        if name == "sx_mag_telemetry":
            return json.dumps({
                "id": 128, "phase": 3, "err": 0, "drdy": self.samples, "ovl": 0,
                "valid": self.samples, "emit": self.samples, "rec": 0, "age": 15,
                "target_deg": 0.0, "shown_deg": 0.0, "anim": 1, "screen": "BOOT",
            })
        if name == "sx_nav_lease":
            return "OK,99999,0.0"
        return True


class TestStage6651LFMTurbo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="s6651_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. --compass-diag & SensorSources.compass_age_ms Regression
    # ------------------------------------------------------------------
    def test_sensor_sources_delegates_compass_age_and_status(self):
        now = [1000.0]
        srcs = SensorSources(clock=lambda: now[0], monotonic=lambda: now[0])
        self.assertIsNone(srcs.compass_age_ms())
        self.assertEqual(srcs.compass_status(), "UNAVAILABLE")

        srcs.compass_sample(123.4, True, 999.75)
        self.assertAlmostEqual(srcs.compass_age_ms(), 250.0, delta=0.5)
        self.assertEqual(srcs.compass_status(), "LIVE")

        now[0] = 1002.5
        self.assertEqual(srcs.compass_status(), "STALE")

    def test_unoq_app_compass_diag_entrypoint_runs_without_attribute_error(self):
        wp = self.tmp / "waypoints.json"
        wp.write_text(json.dumps({"waypoints": [], "active": None}))
        cal = self.tmp / "compass_cal.json"
        cal.write_text(json.dumps({
            "schema": 2, "is_calibrated": True,
            "offset_x": 0.0, "offset_y": 0.0, "offset_z": 0.0,
            "scale_x": 1.0, "scale_y": 1.0, "scale_z": 1.0,
            "reverse_x": False, "reverse_y": False, "reverse_z": False,
            "swap_xy": False, "mounting_offset_deg": 0.0,
            "ref_field_mag": 200.0, "cal_status": "VERIFIED",
            "calibration_quality": {"sectors_covered": 8, "residual_rms_pct": 1.0},
        }))
        db = self.tmp / "places.db"
        shutil.copy2(REPO_ROOT / "places.db", db)

        sig_handlers = {}
        def fake_signal(sig, handler):
            sig_handlers[sig] = handler

        mock_bridge = _CompDiagMockBridge()
        orig_bridge_link = BridgeLink

        def make_link(*args, **kwargs):
            kwargs["bridge_factory"] = lambda: mock_bridge
            return orig_bridge_link(*args, **kwargs)

        def trigger_stop():
            deadline = time.monotonic() + 3.0
            while mock_bridge.samples < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.35)
            for h in sig_handlers.values():
                h(15, None)

        buf = io.StringIO()
        stopper = threading.Thread(target=trigger_stop, daemon=True)
        stopper.start()
        with (
            patch.object(sys, "argv", [
                "unoq_app.py", "--compass-diag", "--navigation-only", "--no-wireless-gnss",
                "--database", str(db), "--waypoints", str(wp), "--compass-calibration", str(cal),
            ]),
            patch("unoq_app.signal.signal", side_effect=fake_signal),
            patch("unoq_bridge.BridgeLink", side_effect=make_link),
            patch("sys.stdout", buf),
        ):
            rc = unoq_app.main()
        stopper.join(timeout=2)
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("age_ms=", out)
        self.assertIn("status=LIVE", out)

    # ------------------------------------------------------------------
    # 2. Provisional Inference Defaults, Fallbacks & Experimental Flags
    # ------------------------------------------------------------------
    def test_provisional_config_defaults_and_thread_fallback(self):
        fake_srv = self.tmp / "llama-server"
        fake_srv.write_text("#!/bin/sh\necho mock\n")
        fake_flags = {
            "--threads-batch", "--batch-size", "--ubatch-size",
            "--cache-prompt", "--cache-ram", "--checkpoint-min-step",
            "--ctx-checkpoints", "--spec-type", "--spec-ngram-simple-size-n",
            "--spec-ngram-simple-size-m", "--spec-draft-n-max",
        }
        w = ai_worker.ChatWorker(server=str(fake_srv), model=__file__)
        self.addCleanup(w.close)
        with patch.dict(os.environ, {}, clear=False), patch("ai_worker._probe_server_flags", return_value=fake_flags):
            for k in ("SURVIVEX_AI_THREADS", "SURVIVEX_AI_BATCH_THREADS", "SURVIVEX_AI_CMS", "SURVIVEX_AI_SPEC_TYPE"):
                os.environ.pop(k, None)
            cmd = w._build_server_cmd(8080, w._server_config())
            self.assertIn("-t", cmd)
            self.assertEqual(cmd[cmd.index("-t") + 1], "4")
            self.assertEqual(cmd[cmd.index("-tb") + 1], "4")
            self.assertEqual(cmd[cmd.index("-b") + 1], "128")
            self.assertEqual(cmd[cmd.index("-ub") + 1], "64")
            self.assertEqual(cmd[cmd.index("-c") + 1], "1024")
            self.assertEqual(cmd[cmd.index("--parallel") + 1], "1")
            self.assertIn("--cache-prompt", cmd)
            # Experimental flags strictly disabled by default
            self.assertNotIn("--spec-type", cmd)
            self.assertNotIn("-cms", cmd)

            # Verify 3-thread UI responsiveness fallback
            with patch.dict(os.environ, {"SURVIVEX_AI_THREADS": "3"}):
                cmd3 = w._build_server_cmd(8080, w._server_config())
                self.assertEqual(cmd3[cmd3.index("-t") + 1], "3")

    # ------------------------------------------------------------------
    # 3. Prompt Optimization, Cache Safety, Logs & Reduced HTTP Calls
    # ------------------------------------------------------------------
    def test_prompt_efficiency_cache_reset_on_clear_and_usage_skip(self):
        self.assertLessEqual(len(chat.DEFAULT_SYSTEM_PROMPT), 210)
        self.assertLessEqual(len(ai_worker.REPLY_STYLE), 95)

        w = ai_worker.ChatWorker(server="/usr/bin/true", model=__file__)
        w.process = MagicMock()
        w.process.poll.return_value = None
        w.process.pid = 0
        w.base = "http://127.0.0.1:1"
        self.addCleanup(w.close)

        calls = {"template": 0, "tokenize": 0, "cache_flags": []}

        class FakeSSE(io.BytesIO):
            headers = {"Content-Type": "text/event-stream"}

        def post_mock(req, timeout=10):
            url = req.full_url
            if url.endswith("/apply-template"):
                calls["template"] += 1
                return io.BytesIO(b'{"prompt":"formatted"}')
            if url.endswith("/tokenize"):
                calls["tokenize"] += 1
                return io.BytesIO(json.dumps({"tokens": list(range(90))}).encode())
            body = json.loads(req.data.decode())
            calls["cache_flags"].append((body.get("cache_prompt"), body.get("id_slot")))
            if len(calls["cache_flags"]) == 1:
                events = [
                    {"choices": [{"delta": {"content": "1. Filter mud."}}]},
                    {"choices": [{"delta": {}, "finish_reason": "length"}],
                     "timings": {"predicted_n": 128, "cache_n": 0, "prompt_per_second": 7.2, "predicted_per_second": 5.0},
                     "usage": {"prompt_tokens": 90, "completion_tokens": 128}},
                ]
            else:
                events = [
                    {"choices": [{"delta": {"content": "2. Boil vigorously for 1 minute. Avoid chemicals."}}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}],
                     "timings": {"predicted_n": 12, "cache_n": 64, "prompt_per_second": 8.0, "predicted_per_second": 5.1},
                     "usage": {"prompt_tokens": 140, "completion_tokens": 12}},
                ]
            raw = b"".join(b"data: " + json.dumps(ev).encode() + b"\n\n" for ev in events) + b"data: [DONE]\n\n"
            return FakeSSE(raw)

        with patch("ai_worker.urllib.request.urlopen", side_effect=post_mock):
            w._run("How do I stay warm in wind?")
            # Continuation part skipped duplicate apply-template + tokenize because usage.prompt_tokens was present
            self.assertEqual(calls["template"], 1)
            self.assertEqual(calls["tokenize"], 1)
            self.assertEqual(w.last_metrics["cached_tokens"], 64)
            self.assertIsNotNone(w.last_metrics["ttft_s"])

            # Clear conversation -> next turn must pass cache_prompt=False so stale context never leaks
            w.clear()
            w._run("How do I signal rescuers?")
            self.assertFalse(calls["cache_flags"][-1][0])

    def test_valid_lfm_boiling_phrasing_not_discarded_and_stderr_bounded(self):
        self.assertTrue(ai_worker._valid_boiling_guidance("bring water to a boil for at least 1 minute"))
        self.assertTrue(ai_worker._valid_boiling_guidance("boil vigorously for 3 minutes"))
        self.assertFalse(ai_worker._valid_boiling_guidance("warm it in the sun briefly"))

        w = ai_worker.ChatWorker(server="/usr/bin/true", model=__file__)
        fake_pipe = io.BytesIO(b"".join(f"log line {i}\n".encode() for i in range(120)))
        w._drain_stderr(fake_pipe)
        logs = w.recent_logs()
        self.assertEqual(len(logs), 80)
        self.assertEqual(logs[-1], "log line 119")

    # ------------------------------------------------------------------
    # 4. Deployment Metadata & Benchmark Script Validation
    # ------------------------------------------------------------------
    def test_deployment_configs_reference_lfm_and_non_destructive_systemd(self):
        svc = (REPO_ROOT / "deploy" / "unoq" / "survivex.service").read_text()
        manifest = (REPO_ROOT / "deploy" / "unoq" / "DEPLOYMENT_MANIFEST.json").read_text()
        chk = (REPO_ROOT / "deploy" / "unoq" / "check_assets.py").read_text()
        inst = (REPO_ROOT / "deploy" / "unoq" / "install.sh").read_text()

        self.assertIn("LFM2.5-1.2B-Instruct-Q4_K_M.gguf", svc)
        self.assertIn("SURVIVEX_AI_THREADS=4", svc)
        self.assertIn("LFM2.5-1.2B-Instruct-Q4_K_M.gguf", manifest)
        self.assertNotIn("qwen2.5-0.5b", manifest.lower())
        self.assertIn("LFM2.5-1.2B-Instruct-Q4_K_M.gguf", chk)
        self.assertIn("OVERWRITE_SYSTEMD", inst)

    def test_benchmark_lfm_unoq_mock_pipeline(self):
        out_json = self.tmp / "bench.json"
        res = bench.run_benchmark(
            "/usr/bin/true", "LFM2.5-1.2B-Instruct-Q4_K_M.gguf",
            ["baseline_legacy_prompt_t4", "turbo_default", "exp_cache_ckpt", "exp_ngram_simple"],
            mock=True,
        )
        out_json.write_text(json.dumps(res))
        self.assertTrue(res["mock"])
        self.assertTrue(res["configs"]["turbo_default"]["quality_passed"])
        # Optimized prompt is measurably smaller than legacy baseline prompt
        self.assertLess(
            res["configs"]["turbo_default"]["avg_prompt_tokens"],
            res["configs"]["baseline_legacy_prompt_t4"]["avg_prompt_tokens"],
        )


if __name__ == "__main__":
    unittest.main()
