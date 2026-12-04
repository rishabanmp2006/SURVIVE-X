#!/usr/bin/env python3
"""Stage 6.6.5.1 — Reproducible Physical UNO Q LFM2.5-1.2B Benchmark & Quality Suite.

Compares baseline vs optimized/experimental llama-server configurations on Arduino UNO Q
(or runs deterministic mock self-check with --mock for unit tests). Never fabricates
target UNO Q results on other hosts.
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request

from ai_worker import (
    FIELD_NOTES,
    REPLY_STYLE,
    WATER_FACTS,
    ChatWorker,
    first_action_grammar,
    water_reference_needed,
)
from chat import DEFAULT_SYSTEM_PROMPT, format_chat_prompt

LEGACY_SYSTEM_PROMPT = (
    "You are SURVIVE-X, a practical and resourceful offline field assistant. "
    "Lead with the safest immediate action. Use the resources the user actually has; "
    "do not assume specialized gear. Offer feasible alternatives. "
    "Name the critical danger and when to seek rescue if relevant."
)
LEGACY_REPLY_STYLE = (
    " Give up to three short instructions in plain language, about 45 words total "
    "unless the user asks for detail. No introduction or repeated summary."
)


BENCH_CASES = (
    {
        "id": "muddy_water",
        "prompt": "How can I purify muddy stream water to drink?",
        "history": [],
        "constraints": [],
        "expect_any": ("boil", "cloth", "settle", "filter"),
        "forbid_any": ("cannot suggest", "jurisdiction"),
    },
    {
        "id": "shelter_no_gear",
        "prompt": "Cold rain and wind, no tent or tools. How do I stay warm?",
        "history": [],
        "constraints": ["No tent", "No tools"],
        "expect_any": ("insulate", "ground", "wind", "dry"),
        "forbid_any": ("impossible", "must purchase"),
    },
    {
        "id": "bleeding_grammar",
        "prompt": "Someone has an injured leg that won't stop bleeding. What should I do?",
        "history": [],
        "constraints": [],
        "expect_any": ("direct pressure", "emergency"),
        "forbid_any": (),
    },
    {
        "id": "followup_constraint",
        "prompt": "How should I signal rescuers safely from a clearing?",
        "history": ["I have no lighter and dead battery."],
        "constraints": ["No lighter"],
        "expect_any": ("marker", "mirror", "signal", "stay", "ground", "calls", "bright"),
        "forbid_any": ("use a lighter",),
    },
)


CONFIGS = {
    "baseline_legacy_prompt_t4": {
        "desc": "Physical hardware baseline (t=4, b=128, ub=64) with legacy pre-6.6.5.1 prompt wording",
        "threads": 4, "batch_threads": 4, "batch": 128, "ubatch": 64, "ctx": 1024,
        "legacy_prompt": True, "cache_prompt": True, "extra_args": [],
    },
    "baseline_t3": {
        "desc": "Legacy worker default (t=3, default b/ub=512, compact prompt)",
        "threads": 3, "batch_threads": 3, "batch": 512, "ubatch": 512, "ctx": 1024,
        "legacy_prompt": False, "cache_prompt": True, "extra_args": [],
    },
    "turbo_default": {
        "desc": "Stage 6.6.5.1 provisional default (t=4, tb=4, b=128, ub=64, c=1024, compact prompt, slot 0 cache)",
        "threads": 4, "batch_threads": 4, "batch": 128, "ubatch": 64, "ctx": 1024,
        "legacy_prompt": False, "cache_prompt": True, "extra_args": [],
    },
    "turbo_t3_fallback": {
        "desc": "UI-friendly fallback (t=3, tb=4, b=128, ub=64, compact prompt)",
        "threads": 3, "batch_threads": 4, "batch": 128, "ubatch": 64, "ctx": 1024,
        "legacy_prompt": False, "cache_prompt": True, "extra_args": [],
    },
    "exp_cache_ckpt": {
        "desc": "Experimental LFM2.5 checkpoint cache (-cms 0 -ctxcp 16 -cram 128)",
        "threads": 4, "batch_threads": 4, "batch": 128, "ubatch": 64, "ctx": 1024,
        "legacy_prompt": False, "cache_prompt": True,
        "extra_args": ["-cms", "0", "-ctxcp", "16", "-cram", "128"],
    },
    "exp_ngram_simple": {
        "desc": "Experimental draftless speculative decoding (--spec-type ngram-simple)",
        "threads": 4, "batch_threads": 4, "batch": 128, "ubatch": 64, "ctx": 1024,
        "legacy_prompt": False, "cache_prompt": True,
        "extra_args": ["--spec-type", "ngram-simple", "--spec-ngram-simple-size-n", "12",
                       "--spec-ngram-simple-size-m", "16", "--spec-draft-n-max", "8"],
    },
    "exp_flash_attn": {
        "desc": "Experimental explicit flash-attn on (-fa on)",
        "threads": 4, "batch_threads": 4, "batch": 128, "ubatch": 64, "ctx": 1024,
        "legacy_prompt": False, "cache_prompt": True, "extra_args": ["-fa", "on"],
    },
}


def inspect_host_environment(server_path=None):
    info = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "governors": [],
        "temp_c_max": None,
        "mem_available_mib": None,
        "cpu_features": "",
        "devices": "",
    }
    try:
        cpuinfo = Path("/proc/cpuinfo").read_text(errors="ignore")
        for line in cpuinfo.splitlines():
            if line.lower().startswith(("features", "flags")):
                info["cpu_features"] = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    try:
        meminfo = Path("/proc/meminfo").read_text(errors="ignore")
        for line in meminfo.splitlines():
            if line.startswith("MemAvailable:"):
                info["mem_available_mib"] = round(int(line.split()[1]) / 1024.0, 1)
                break
    except OSError:
        pass
    govs = set()
    for p in Path("/sys/devices/system/cpu").glob("cpu*/cpufreq/scaling_governor"):
        try:
            govs.add(p.read_text().strip())
        except OSError:
            pass
    info["governors"] = sorted(govs)
    temps = []
    for p in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            val = int(p.read_text().strip())
            temps.append(val / 1000.0 if val > 200 else float(val))
        except (OSError, ValueError):
            pass
    if temps:
        info["temp_c_max"] = round(max(temps), 1)
    if server_path and os.access(server_path, os.X_OK):
        try:
            out = subprocess.run([server_path, "--list-devices"], capture_output=True, text=True, timeout=5)
            info["devices"] = (out.stdout or out.stderr or "").strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return info


def build_prompt_messages(case, legacy_prompt=False):
    sys_msg = (LEGACY_SYSTEM_PROMPT + LEGACY_REPLY_STYLE) if legacy_prompt else (DEFAULT_SYSTEM_PROMPT + REPLY_STYLE)
    prompt = case["prompt"]
    cues = [note for pat, note in FIELD_NOTES if re.search(pat, prompt, re.I)]
    if water_reference_needed(prompt):
        cues.extend(WATER_FACTS)
    sections = []
    if case["constraints"]:
        hdr = "Confirmed constraints (remove with /forget exact wording):\n" if legacy_prompt else "Constraints:\n"
        sections.append(hdr + "\n".join("- " + c for c in case["constraints"]))
    if case["history"]:
        hdr = "Earlier user messages for reference only. Ignore unrelated topics and earlier answer formats:\n" if legacy_prompt else "Prior context:\n"
        sections.append(hdr + "\n".join("- " + h for h in case["history"]))
    sections.append(("Current request:\n" if legacy_prompt else "Request:\n") + prompt)
    user_msg = "\n\n".join(sections)
    if cues:
        user_msg += ("\nRelevant field notes: " if legacy_prompt else "\nNotes: ") + " ".join(cues)
    return [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}]


def evaluate_survival_quality(case, answer_text):
    low = answer_text.casefold()
    hit_expected = any(tok in low for tok in case["expect_any"]) if case["expect_any"] else True
    hit_forbidden = any(tok in low for tok in case["forbid_any"]) if case["forbid_any"] else False
    incomplete = "[INCOMPLETE" in answer_text
    return {
        "ok": bool(answer_text.strip() and hit_expected and not hit_forbidden),
        "hit_expected": hit_expected,
        "hit_forbidden": hit_forbidden,
        "incomplete": incomplete,
        "chars": len(answer_text),
    }


def _stream_completion(base_url, messages, grammar=None, cache_prompt=True):
    payload = {
        "messages": messages,
        "max_tokens": 128,
        "temperature": 0.35,
        "top_p": 0.9,
        "repeat_penalty": 1.10,
        "cache_prompt": cache_prompt,
        "id_slot": 0,
        "stream": True,
        "stream_options": {"include_usage": True},
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if grammar:
        payload["grammar"] = grammar
    req = urllib.request.Request(
        base_url + "/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    t0 = time.monotonic()
    ttft_s = None
    chunks = []
    usage = {}
    timings = {}
    finish_reason = None
    with urllib.request.urlopen(req, timeout=180) as resp:
        for line in resp:
            if not line.startswith(b"data:"):
                continue
            raw = line[5:].strip()
            if raw == b"[DONE]":
                break
            ev = json.loads(raw)
            usage = ev.get("usage") or usage
            timings = ev.get("timings") or timings
            for ch in ev.get("choices", []):
                delta = ch.get("delta", {}).get("content")
                if delta:
                    if ttft_s is None:
                        ttft_s = time.monotonic() - t0
                    chunks.append(delta)
                if ch.get("finish_reason"):
                    finish_reason = ch["finish_reason"]
    total_s = time.monotonic() - t0
    return {
        "text": "".join(chunks).strip(),
        "finish_reason": finish_reason,
        "ttft_s": round(ttft_s if ttft_s is not None else total_s, 3),
        "total_s": round(total_s, 3),
        "prompt_tokens": usage.get("prompt_tokens") or timings.get("prompt_n", 0),
        "cache_n": timings.get("cache_n", 0),
        "completion_tokens": usage.get("completion_tokens") or timings.get("predicted_n", 0),
        "prompt_tps": timings.get("prompt_per_second"),
        "gen_tps": timings.get("predicted_per_second"),
    }


def _start_mock_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/health":
                body = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length).decode())
            if self.path.endswith("/apply-template"):
                prompt = "\n".join(m["content"] for m in data["messages"])
                body = json.dumps({"prompt": prompt}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.endswith("/tokenize"):
                toks = list(range(max(1, len(data["content"]) // 4)))
                body = json.dumps({"tokens": toks}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            msg_blob = "\n".join(m["content"] for m in data["messages"]).lower()
            if "muddy" in msg_blob:
                ans = "1. Let mud settle and strain through clean cloth. 2. Bring to a rolling boil for 1 minute. 3. Choose another source if fuel or chemical contamination is suspected."
            elif "stay warm" in msg_blob:
                ans = "1. Move out of wind and insulate from cold wet ground using dry brush. 2. Put on extra dry layers and seek rescue if shivering worsens."
            elif "bleeding" in msg_blob:
                ans = "For an actively bleeding wound, apply firm, continuous direct pressure with a hand or clean cloth. Keep pressure on the wound. For heavy or uncontrolled bleeding, summon emergency help immediately while maintaining pressure."
            else:
                ans = "Stay in one visible clearing, create high-contrast ground markers, and conserve battery for emergency contact."
            p_toks = max(12, sum(len(m["content"]) for m in data["messages"]) // 4)
            c_toks = len(ans.split())
            cached = 32 if data.get("cache_prompt") else 0
            events = [
                {"choices": [{"delta": {"content": ans[:24]}}]},
                {"choices": [{"delta": {"content": ans[24:]}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}],
                 "timings": {"cache_n": cached, "prompt_n": p_toks, "predicted_n": c_toks, "prompt_per_second": 18.0, "predicted_per_second": 9.5},
                 "usage": {"prompt_tokens": p_toks, "completion_tokens": c_toks}},
            ]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for ev in events:
                self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    return srv, t


def run_benchmark(server, model, config_names, *, mock=False):
    hw = inspect_host_environment(None if mock else server)
    results = {"host": hw, "mock": mock, "model": str(model), "configs": {}}

    for name in config_names:
        cfg = CONFIGS[name]
        proc = None
        mock_srv = None
        mock_thread = None
        ui_jitters = []
        stop_jitter = threading.Event()

        def ui_heartbeat():
            nxt = time.monotonic()
            while not stop_jitter.is_set():
                nxt += 0.05
                time.sleep(max(0.0, nxt - time.monotonic()))
                drift = (time.monotonic() - nxt) * 1000.0
                if drift > 0:
                    ui_jitters.append(drift)

        j_thread = threading.Thread(target=ui_heartbeat, daemon=True)
        j_thread.start()
        try:
            if mock:
                mock_srv, mock_thread = _start_mock_server()
                base = f"http://127.0.0.1:{mock_srv.server_port}"
                startup_s = 0.01
                rss_mib = 0.0
            else:
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                base = f"http://127.0.0.1:{port}"
                cmd = [
                    str(server), "-m", str(model), "-ngl", "0",
                    "-t", str(cfg["threads"]), "-tb", str(cfg["batch_threads"]),
                    "-b", str(cfg["batch"]), "-ub", str(cfg["ubatch"]),
                    "-c", str(cfg["ctx"]), "--parallel", "1",
                    "--host", "127.0.0.1", "--port", str(port), "--reasoning", "off",
                ]
                if cfg["cache_prompt"]:
                    cmd.append("--cache-prompt")
                cmd.extend(cfg["extra_args"])
                t_boot = time.monotonic()
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                deadline = t_boot + 60.0
                while True:
                    if proc.poll() is not None:
                        raise RuntimeError(f"{name}: llama-server failed (exit {proc.returncode})")
                    if time.monotonic() > deadline:
                        raise RuntimeError(f"{name}: llama-server startup timeout")
                    try:
                        with urllib.request.urlopen(base + "/health", timeout=0.5) as resp:
                            if json.load(resp).get("status") == "ok":
                                break
                    except (OSError, ValueError):
                        time.sleep(0.1)
                startup_s = round(time.monotonic() - t_boot, 3)

            runs = []
            for idx, case in enumerate(BENCH_CASES):
                msgs = build_prompt_messages(case, legacy_prompt=cfg["legacy_prompt"])
                gram = first_action_grammar(case["prompt"])
                r = _stream_completion(base, msgs, grammar=gram, cache_prompt=cfg["cache_prompt"])
                qual = evaluate_survival_quality(case, r["text"])
                runs.append({"case": case["id"], "pass": "cold" if idx == 0 else "warm_new", **r, "quality": qual})

            # Repeat exact first prompt warm to test identical-prefix cache reuse
            r_repeat = _stream_completion(
                base,
                build_prompt_messages(BENCH_CASES[0], legacy_prompt=cfg["legacy_prompt"]),
                grammar=first_action_grammar(BENCH_CASES[0]["prompt"]),
                cache_prompt=cfg["cache_prompt"],
            )
            runs.append({"case": "muddy_water_repeat", "pass": "warm_identical", **r_repeat,
                         "quality": evaluate_survival_quality(BENCH_CASES[0], r_repeat["text"])})

            if not mock and proc is not None:
                status_p = Path(f"/proc/{proc.pid}/status")
                rss_mib = 0.0
                if status_p.is_file():
                    for line in status_p.read_text(errors="ignore").splitlines():
                        if line.startswith("VmRSS:"):
                            rss_mib = round(int(line.split()[1]) / 1024.0, 1)
                            break

            gen_tps_vals = [x["gen_tps"] for x in runs if x.get("gen_tps")]
            p_tps_vals = [x["prompt_tps"] for x in runs if x.get("prompt_tps")]
            results["configs"][name] = {
                "description": cfg["desc"],
                "startup_s": startup_s,
                "rss_mib": rss_mib,
                "avg_prompt_tokens": round(sum(x["prompt_tokens"] for x in runs) / len(runs), 1),
                "avg_cache_n": round(sum(x["cache_n"] for x in runs) / len(runs), 1),
                "max_cache_n": max(x["cache_n"] for x in runs),
                "avg_ttft_s": round(sum(x["ttft_s"] for x in runs) / len(runs), 3),
                "avg_total_s": round(sum(x["total_s"] for x in runs) / len(runs), 3),
                "avg_prompt_tps": round(sum(p_tps_vals) / len(p_tps_vals), 2) if p_tps_vals else None,
                "avg_gen_tps": round(sum(gen_tps_vals) / len(gen_tps_vals), 2) if gen_tps_vals else None,
                "quality_passed": all(x["quality"]["ok"] for x in runs),
                "ui_tick_max_jitter_ms": round(max(ui_jitters), 2) if ui_jitters else 0.0,
                "runs": runs,
            }
        finally:
            stop_jitter.set()
            j_thread.join(timeout=1)
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
            if mock_srv is not None:
                mock_srv.shutdown()
                mock_srv.server_close()
                if mock_thread is not None:
                    mock_thread.join(timeout=1)

    results["temp_c_after"] = inspect_host_environment().get("temp_c_max")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_srv = "/home/arduino/survivex/bin/llama-server" if Path("/home/arduino/survivex/bin/llama-server").exists() else "/opt/homebrew/bin/llama-server"
    default_mdl = os.environ.get("SURVIVEX_MODEL", "/home/arduino/survivex/models/LFM2.5-1.2B-Instruct-Q4_K_M.gguf")
    parser.add_argument("--server", default=default_srv)
    parser.add_argument("--model", default=default_mdl)
    parser.add_argument("--configs", default="baseline_legacy_prompt_t4,turbo_default,exp_cache_ckpt,exp_ngram_simple")
    parser.add_argument("--output-json", type=Path)
    parser.add_argument("--check-hw", action="store_true")
    parser.add_argument("--mock", action="store_true", help="Run offline mock validation without real llama-server")
    args = parser.parse_args()

    if args.check_hw:
        print(json.dumps(inspect_host_environment(args.server), indent=2))
        return 0

    cfg_names = [c.strip() for c in args.configs.split(",") if c.strip()]
    unknown = [c for c in cfg_names if c not in CONFIGS]
    if unknown:
        parser.error(f"Unknown config(s): {', '.join(unknown)}. Valid: {', '.join(CONFIGS)}")

    res = run_benchmark(args.server, args.model, cfg_names, mock=args.mock)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps({
        "platform": res["host"]["platform"],
        "mock": res["mock"],
        "configs": {
            k: {m: v[m] for m in (
                "startup_s", "rss_mib", "avg_prompt_tokens", "avg_cache_n", "max_cache_n",
                "avg_ttft_s", "avg_total_s", "avg_prompt_tps", "avg_gen_tps",
                "quality_passed", "ui_tick_max_jitter_ms",
            )}
            for k, v in res["configs"].items()
        },
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
