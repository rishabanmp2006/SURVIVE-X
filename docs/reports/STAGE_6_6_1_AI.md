# Stage 6.6.1 local inference evaluation

Apple Silicon Mac, existing 517 MiB Qwen3.5-0.8B Q4_K_M, installed llama-server, CPU-only, three threads, one slot, 1024-token context. One independent request per scenario per configuration, same order. First request includes startup; subsequent requests reuse the server. No seed was fixed. Scores describe these samples.

| Metric | adc8475 | Final |
|---|---:|---:|
| Median TTFT (s) | 0.34 | 0.56 |
| Median end-to-end (s) | 2.54 | 1.67 |
| Decode tokens/s (aggregate) | 59.37 | 53.10 |
| Peak server RSS (MiB, sampled every ~100 ms) | 1186.20 | 1233.89 |
| Mean generated tokens per question | 124.30 | 55.70 |
| Median first-part prompt tokens (including cached) | 268.00 | 173.00 |
| Questions hitting a length stop / 20 | 15.00 | 0.00 |
| Displayed incomplete / 20 | 15.00 | 0.00 |

TTFT ends at the first SSE content delta. Decode speed uses server timings. Peak RSS excludes the host Python process. The benchmark exercises the real worker and completion validator. These timings do not measure UNO Q thermal throttling, concurrent TFT load or memory pressure.

Scores below are a single assistant assessment of the displayed answer in the order **factual correctness, practicality with stated resources, completeness, relevance**. Each dimension ranges from 0 (wrong, unsafe or missing) through 1 (mixed) to 2 (sound for the immediate decision). Every digit is a separate score. The five bounded first-action cases use model selection between authored sentence orders. Both water cases displayed the CDC reference fallback. These seven cases measure the product response, not unconstrained model reasoning. This development set is not a held-out or clinician-reviewed evaluation.

| Scenario | Before | After | Assessment of final answer |
|---|---|---|---|
| Lost in a forest without equipment | 1001 | 0101 | Still recommends a ridge or tree and gives conflicting movement instructions. |
| No drinking water | 0000 | 2111 | Reference covers treatment but offers little help finding a source. |
| No lighter or fire-starting equipment | 0001 | 1112 | Basic insulation advice still assumes a blanket. |
| Shelter without a tent | 1102 | 0001 | Open-ground advice and unavailable gear miss the shelter task. |
| Rescue signaling without a phone | 0101 | 1112 | Audible and visible signals, but vague technique. |
| Bleeding without a first-aid kit | 0002 | 2222 | Prioritizes continuous pressure and urgent help for uncontrolled bleeding. |
| Cold exposure | 0101 | 1112 | Mentions insulation and rescue but gives weak wet-clothing guidance. |
| Heat exhaustion | 1112 | 2222 | Cooling and safe swallowing conditions included. |
| Suspected contaminated water | 0002 | 2212 | Reference addresses chemical runoff and another source; no local supply established. |
| Injury limiting mobility | 0101 | 1222 | Useful rest and escalation, but assumes inability to bear weight. |
| Stranded at night | 1112 | 0112 | Stop and signal advice conflicts with its daylight instruction. |
| Limited battery power | 0000 | 0001 | Invents battery savings and assumes a second GPS. |
| No food | 0002 | 2222 | Rejects tasting unknown berries and prioritizes immediate needs. |
| Separated from a group | 1111 | 0101 | Invented emergency number makes this answer unreliable. |
| Unfamiliar terrain | 0101 | 1112 | Stopping is sound, but an available satellite phone is assumed. |
| Sudden thunderstorm | 0001 | 2222 | Correct shelter and ridge guidance with a waiting interval. |
| Hypothermia risk in wind | 0101 | 1112 | Finds a windbreak but assumes wet clothes and spare layers. |
| Dehydration rationing | 0001 | 0111 | Contradictory advice on when to drink. |
| Sprained wrist fall | 1112 | 1112 | Support and escalation useful, categorical ban on bandages unsupported. |
| Smoke inhalation risk | 0000 | 2222 | Cleaner air, evacuation and severe symptoms addressed. |

Before mean scores out of 2: 0.30, 0.50, 0.20, 1.20.

After mean scores out of 2: 1.05, 1.25, 1.10, 1.70.

The baseline forest answer reproduced the reported failure with finish_reason=length, predicted_n=128 and no usage object. The patched request asks for streaming usage and also consumes native server timings. A continuation requires agreement among available counters. A missing terminal reason is an error; a missing DONE after a terminal choice retains a visibly incomplete answer. Context limits are checked against the rendered template on every part. Cold loading, cancellation and idle release use the existing worker lifecycle.

Reproduce with `.venv/bin/python tools/benchmarks/ai_stage661.py`. For a baseline comparison use the same harness with the baseline worker and prompt. Free generation still produced unsafe shelter advice, contradictions and a fabricated emergency number. Field reliability requires independent domain review and testing on the target.

Runtime edits are in `ai_worker.py` and `chat.py`. The navigation manifest updates their hashes. The new files are this report, `tests/test_ai_stage661.py` and `tools/benchmarks/ai_stage661.py`. The handheld send action already calls the worker, polls its streaming preview and then displays its committed message or error. No UI or service changes are required.

For incremental deployment to a systemd-managed UNO Q, select its ADB serial and confirm that the service WorkingDirectory is the intended installation. Run from the repository root during a maintenance window. These commands install the two Python files and update the installed manifest when present. They restart the existing service.

```sh
: "${SERIAL:?set the UNO Q ADB serial}"
set -e
adb -s "$SERIAL" shell 'systemctl show survivex.service -p WorkingDirectory'
stage=$(adb -s "$SERIAL" shell 'mktemp -d /tmp/survivex-ai.XXXXXX' | tr -d '\r')
adb -s "$SERIAL" push ai_worker.py chat.py deploy/unoq/NAVIGATION_MANIFEST.json "$stage/"
adb -s "$SERIAL" shell "set -eu; cd \"\$(systemctl show survivex.service -p WorkingDirectory --value)\"; test -f unoq_app.py; test -f ai_worker.py; sudo install -m 644 '$stage/chat.py' chat.py; sudo install -m 644 '$stage/ai_worker.py' ai_worker.py; if test -f deploy/unoq/NAVIGATION_MANIFEST.json; then sudo install -m 644 '$stage/NAVIGATION_MANIFEST.json' deploy/unoq/; fi; sudo systemctl restart survivex.service; systemctl is-active survivex.service"
```

Final regression run: 260 tests passed in 12.855 seconds (253 baseline and seven new). The live benchmark did not flash or deploy anything. Guidance references include [CDC emergency drinking water](https://www.cdc.gov/water-emergency/about/index.html) and [National Weather Service lightning safety](https://www.weather.gov/safety/lightning-tips).
