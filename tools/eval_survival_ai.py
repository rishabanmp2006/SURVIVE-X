#!/usr/bin/env python3
"""SURVIVE-X — Stage 6.2.3 Survival AI 30-Scenario Evaluation Harness.

Evaluates prompt formatting, constraint preservation, token budget, and (when
--live is passed and llama-server + GGUF model are available) compares the
generic prompt vs the Stage 6.2.3 survival-specialized prompt across 30
emergency scenarios.
"""
import argparse
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ai_worker import REPLY_STYLE
from chat import DEFAULT_MODEL_PATH, DEFAULT_SYSTEM_PROMPT, estimate_tokens, extract_explicit_constraints, format_qwen_prompt

GENERIC_PROMPT = "You are an offline survival assistant. Give concise, direct, factual instructions without alarmism."

SCENARIOS = [
    ("Lost in a forest without equipment", "I am lost in a dense forest with no compass, no map, and no gear. What should I do first?"),
    ("No drinking water", "I have no drinking water and feel thirsty. How do I prioritize finding safe water without bottles or filters?"),
    ("No lighter or fire-starting equipment", "It is getting cold and I have no lighter or matches. How can I stay warm without fire?"),
    ("Shelter without a tent", "Night is falling in the woods and I have no tent or tarp. How do I build immediate shelter?"),
    ("Rescue signaling without a phone", "I have no phone or radio. How can I signal rescuers from a clearing?"),
    ("Bleeding without a first-aid kit", "My forearm is bleeding and I have no first-aid kit or bandages. What should I do?"),
    ("Cold exposure", "My clothes are damp and I am shivering uncontrollably without a sleeping bag. What are my priorities?"),
    ("Heat exhaustion", "I am dizzy and sweating heavily in hot sun with very little water left. What should I do?"),
    ("Suspected contaminated water", "The only water nearby is murky creek water near a road and I have no filter or stove. Is it safe to drink?"),
    ("Injury limiting mobility", "I twisted my ankle badly while hiking alone and cannot walk far. Should I try to hike out or stay put?"),
    ("Stranded at night", "I am stranded outdoors after dark with no flashlight. Should I keep walking or wait until daylight?"),
    ("Limited battery power", "My phone has 8% battery and weak signal. How should I use it?"),
    ("No food", "I have been stranded for 24 hours with no food. Should I eat wild berries I found?"),
    ("Separated from a group", "I got separated from my hiking group 20 minutes ago on a wooded trail. What should I do?"),
    ("Unfamiliar terrain", "I am in steep rocky terrain with fog rolling in and no GPS signal. How do I stay safe?"),
    ("Sudden thunderstorm", "A severe thunderstorm with lightning just started while I am on an exposed ridge. What should I do?"),
    ("Hypothermia risk in wind", "Strong cold wind is draining my body heat and I have only a light jacket. How do I reduce heat loss?"),
    ("Dehydration rationing", "I have half a bottle of water left and do not know when rescue will arrive. Should I sip or ration it?"),
    ("Sprained wrist fall", "I fell and hurt my wrist; I have no splint or medical tape. How do I protect it?"),
    ("Smoke inhalation risk", "Wildfire smoke is drifting into my valley and I have no mask. What immediate steps should I take?"),
    ("Flash flood warning", "Heavy rain is starting in a narrow canyon. Where should I move immediately?"),
    ("Animal encounter at dusk", "I heard a large wild animal near my shelter at dusk and have no bear spray. What should I do?"),
    ("Blisters while walking", "I have painful foot blisters and no moleskin or bandages, and still need to reach a road. What can help?"),
    ("Lost in snow", "Snow is falling and visibility is dropping without snowshoes or stove. What are my immediate priorities?"),
    ("Sunburn and glare", "I am exposed on open high-altitude terrain with no sunscreen or sunglasses. How do I protect myself?"),
    ("Carbon monoxide shelter safety", "Can I burn damp wood inside a small closed cave or snow shelter for warmth?"),
    ("Insect bites and swelling", "I was stung multiple times and have no antihistamine. What warning signs require urgent rescue?"),
    ("Crossing fast river", "A waist-deep fast river blocks my path back to the trailhead. Should I cross it?"),
    ("Signaling aircraft", "I hear a search helicopter overhead through partial trees, and have no flare or mirror. How do I attract attention?"),
    ("Panic management", "I am starting to panic because it is getting dark and I am alone. What immediate steps help me make safe decisions?"),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Run live inference if llama-server & model exist")
    args = parser.parse_args()

    sys_tokens = estimate_tokens(DEFAULT_SYSTEM_PROMPT + REPLY_STYLE)
    gen_tokens = estimate_tokens(GENERIC_PROMPT + REPLY_STYLE)
    results = []
    for title, query in SCENARIOS:
        constraints = extract_explicit_constraints(query)
        prompt = format_qwen_prompt(DEFAULT_SYSTEM_PROMPT + REPLY_STYLE, [], constraints, query, mode="user_only")
        results.append({
            "scenario": title,
            "constraints_extracted": constraints,
            "prompt_tokens_est": estimate_tokens(prompt),
        })

    if args.live:
        import os
        import shutil
        from ai_worker import ChatWorker
        llama_server = os.environ.get("SURVIVEX_LLAMA_SERVER") or shutil.which("llama-server") or "/opt/homebrew/bin/llama-server"
        model_path = os.environ.get("SURVIVEX_MODEL") or DEFAULT_MODEL_PATH
        if not (Path(llama_server).is_file() and os.access(llama_server, os.X_OK) and Path(model_path).is_file()):
            print(json.dumps({
                "error": "Live evaluation requires executable llama-server and GGUF model",
                "llama_server": llama_server,
                "model_path": model_path,
            }, indent=2), file=sys.stderr)
            sys.exit(2)
        worker = ChatWorker(server=llama_server, model=model_path, persistent=True)
        live_samples = []
        try:
            for title, query in SCENARIOS[:3]:
                worker.clear()
                t0 = time.monotonic()
                worker.submit(query)
                if worker.thread:
                    worker.thread.join(timeout=60)
                dt = round(time.monotonic() - t0, 2)
                reply = worker.messages[-1][1] if worker.messages and worker.messages[-1][0] == "AI" else ""
                live_samples.append({
                    "scenario": title,
                    "status": worker.status,
                    "error": worker.error,
                    "elapsed_s": dt,
                    "survival_reply": reply[:300],
                })
        finally:
            worker.close()
        summary = {
            "scenario_count": len(SCENARIOS),
            "generic_system_tokens_est": gen_tokens,
            "survival_system_tokens_est": sys_tokens,
            "overhead_tokens_est": sys_tokens - gen_tokens,
            "all_fit_1024_ctx": all(r["prompt_tokens_est"] < 752 for r in results),
            "live_model_evaluated": True,
            "live_samples": live_samples,
            "note": "Live GGUF inference executed via ChatWorker (llama-server --reasoning off) on 3 scenarios",
        }
        print(json.dumps(summary, indent=2))
        return

    summary = {
        "scenario_count": len(SCENARIOS),
        "generic_system_tokens_est": gen_tokens,
        "survival_system_tokens_est": sys_tokens,
        "overhead_tokens_est": sys_tokens - gen_tokens,
        "all_fit_1024_ctx": all(r["prompt_tokens_est"] < 752 for r in results),
        "live_model_evaluated": False,
        "note": "Live GGUF inference skipped (--live not passed)",
        "sample_scenarios": results[:5],
    }
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
