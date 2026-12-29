# ipcbench — real-work agent benchmark
_seed 42 · temp 0 · runs/task vary by target · 2026-12-29 06:59_

## Per-task results

| Task | Category | PGX1 vLLM Qwen4-35B-A3B-NVFP4 (proxy :11474 — fleet daily) | PGX1 Basalt v0.10.0 Qwen4-35B-A3B-NVFP4 (proxy :11474) | PGX2 flare v0.7.2 Qwen4-35B-A3B FLARE core (proxy :11474) | PGX2 flare FROZEN v0.7.2+#736 Qwen4-35B-A3B FLARE core (proxy :11474) | 3090 Strata Qwen4-35B-A3B-UD-Q6_K_XL (proxy :8014) | PGX2 Nemochonk Nano 95B-A7B Basalt v0.9.0 MXFP4 (proxy :11474 - trial; was vLLM-fork NVFP4) | PGX2 Nemochonk Nano 95B-A7B Basalt v0.9.0 MXFP4 - 64K output budget (max_tokens=65536) - trial | 3090 Strata Qwen3.8-Flash-Next IQ4_XS (1M) | PGX1 GB10 vLLM Qwen3.8-Flash-Next-FP4-Local (single-box, archived baseline) | Qwen3.8-Flash-Next FP4-Local — vLLM TP2 (both PGX boxes, :11474) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `blender-ipc-sensor` | complex-tool-use | ✅ 36.5 t/s · 51.5r · 55.5 tools | ✅ 77.9 t/s · 53.5r · 57.0 tools | ✅ 50.2 t/s · 46.5r · 49.0 tools | ✅ 55.6 t/s · 42.0r · 46.5 tools | ✅ 66.6 t/s · 50.5r · 52.5 tools | ✅ 24.8 t/s · 62.0r · 86.0 tools | ✅ 30.4 t/s · 50.5r · 68.0 tools | ⚠️ 83.8 t/s · 29.0r · 34.0 tools | ⚠️ 40.7 t/s · 29.0r · 32.0 tools | ⚠️ 31.4 t/s · 63.5r · 71.0 tools |
| `fr-devis-docx` | french-business | ✅ 52.4 t/s · 11.0r · 13.0 tools | ✅ 143.5 t/s · 11.5r · 13.5 tools | ✅ 122.9 t/s · 18.0r · 19.5 tools | ✅ 126.3 t/s · 11.5r · 13.5 tools | ✅ 175.7 t/s · 12.0r · 14.5 tools | ✅ 49.2 t/s · 8.5r · 11.5 tools | ✅ 50.3 t/s · 8.0r · 11.5 tools | ✅ 78.3 t/s · 17.5r · 22.0 tools | ✅ 39.1 t/s · 16.0r · 20.5 tools | ✅ 55.3 t/s · 18.0r · 21.5 tools |
| `long-context-log-dig` | long-context-fidelity | ✅ 53.3 t/s · 1.0r · 0 tools | ✅ 156.5 t/s · 1.0r · 0 tools | ✅ 117.5 t/s · 1.0r · 0 tools | ✅ 116.5 t/s · 1.0r · 0 tools | ✅ 173.6 t/s · 1.0r · 0 tools | ✅ 51.4 t/s · 1.0r · 0 tools | ✅ 50.6 t/s · 1.0r · 0 tools | ✅ 90.0 t/s · 1.0r · 0 tools | ✅ 51.3 t/s · 1.0r · 0 tools | ✅ 63.3 t/s · 1.0r · 0 tools |
| `netgear-port-remap` | long-agentic-coding | ✅ 51.2 t/s · 8.0r · 11.0 tools | ✅ 123.0 t/s · 9.0r · 11.0 tools | ✅ 112.1 t/s · 9.0r · 10.5 tools | ✅ 108.4 t/s · 9.0r · 10.0 tools | ✅ 169.2 t/s · 9.0r · 11.0 tools | ✅ 46.6 t/s · 9.0r · 9.0 tools | ✅ 47.4 t/s · 8.0r · 9.5 tools | ✅ 83.9 t/s · 14.5r · 16.5 tools | ✅ 44.2 t/s · 12.0r · 12.5 tools | ✅ 59.8 t/s · 16.0r · 15.0 tools |
| `online-veille-reglementaire` | simple-tool-use | ✅ 48.3 t/s · 2.0r · 1.0 tools | ✅ 104.7 t/s · 2.0r · 1.0 tools | ✅ 91.5 t/s · 2.0r · 1.0 tools | ✅ 82.6 t/s · 2.0r · 1.0 tools | ✅ 151.3 t/s · 2.0r · 1.0 tools | ⚠️ 50.5 t/s · 2.0r · 1.0 tools · ⚠output | ✅ 49.5 t/s · 2.0r · 1.0 tools | ✅ 71.9 t/s · 2.0r · 1.0 tools | ✅ 37.2 t/s · 2.0r · 1.0 tools | ✅ 48.9 t/s · 2.0r · 1.0 tools |
| `pfsense-rule-triage` | infra-reasoning | ✅ 51.0 t/s · 2.0r · 2.0 tools | ✅ 111.5 t/s · 2.0r · 2.0 tools | ✅ 91.8 t/s · 2.0r · 2.0 tools | ⚠️ 89.7 t/s · 2.0r · 2.0 tools | ✅ 188.1 t/s · 2.0r · 2.0 tools | ❌ 49.7 t/s · 2.0r · 2.0 tools · ⚠output | ✅ 49.4 t/s · 2.0r · 2.0 tools | ✅ 86.7 t/s · 2.0r · 2.0 tools | ✅ 38.1 t/s · 2.0r · 2.0 tools | ✅ 54.2 t/s · 2.0r · 2.0 tools |
| `playwright-captcha` | hard-browser-use | ❌ 41.2 t/s · 17.5r · 19.5 tools | ❌ 73.0 t/s · 15.5r · 19.0 tools | ❌ 61.7 t/s · 15.0r · 20.0 tools | ❌ 68.5 t/s · 17.5r · 20.5 tools | ❌ 99.3 t/s · 18.5r · 23.5 tools | ❌ 36.3 t/s · 19.0r · 22.5 tools | ❌ 37.2 t/s · 19.0r · 24.0 tools | ❌ 58.4 t/s · 19.0r · 18.0 tools | ❌ 26.4 t/s · 19.0r · 22.5 tools | ❌ 29.0 t/s · 19.0r · 23.5 tools |
| `tool-discipline-ipc` | tool-discipline | ✅ 46.6 t/s · 7.0r · 3.0 tools | ✅ 106.2 t/s · 7.0r · 3.0 tools | ✅ 82.9 t/s · 7.0r · 4.0 tools | ✅ 86.2 t/s · 7.0r · 3.0 tools | ✅ 132.5 t/s · 7.0r · 3.0 tools | ✅ 44.9 t/s · 7.0r · 3.0 tools | ✅ 45.0 t/s · 7.0r · 3.0 tools | ✅ 67.3 t/s · 7.0r · 3.5 tools | ✅ 37.3 t/s · 7.0r · 3.0 tools | ✅ 46.3 t/s · 7.0r · 3.5 tools |

Legend: ✅ all runs pass · ⚠️ mixed · ❌ all runs fail · ⚠output = empty/malformed output seen · ↻no_think / ↻reasoning / ↻retry = reempty retry with different effort (no_think first, else base reasoning) · t/s = output tokens/s (end-to-end, includes tool time for agent/scenario); decode_tps in metrics.jsonl is pure generation rate.

## Summary

| Target | Pass | Partial | Fail | Runs | Median output tok/s |
|---|---|---|---|---|---|
| PGX1 vLLM Qwen4-35B-A3B-NVFP4 (proxy :11474 — fleet daily) | 7 | 0 | 1 | 16 | 49.9 |
| PGX1 Basalt v0.10.0 Qwen4-35B-A3B-NVFP4 (proxy :11474) | 7 | 0 | 1 | 16 | 109.5 |
| PGX2 flare v0.7.2 Qwen4-35B-A3B FLARE core (proxy :11474) | 7 | 0 | 1 | 16 | 91.8 |
| PGX2 flare FROZEN v0.7.2+#736 Qwen4-35B-A3B FLARE core (proxy :11474) | 6 | 1 | 1 | 16 | 87.5 |
| 3090 Strata Qwen4-35B-A3B-UD-Q6_K_XL (proxy :8014) | 7 | 0 | 1 | 16 | 160.9 |
| PGX2 Nemochonk Nano 95B-A7B Basalt v0.9.0 MXFP4 (proxy :11474 - trial; was vLLM-fork NVFP4) | 5 | 1 | 2 | 16 | 47.7 |
| PGX2 Nemochonk Nano 95B-A7B Basalt v0.9.0 MXFP4 - 64K output budget (max_tokens=65536) - trial | 7 | 0 | 1 | 16 | 48.3 |
| 3090 Strata Qwen3.8-Flash-Next IQ4_XS (1M) | 6 | 1 | 1 | 16 | 80.6 |
| PGX1 GB10 vLLM Qwen3.8-Flash-Next-FP4-Local (single-box, archived baseline) | 6 | 1 | 1 | 16 | 38.4 |
| Qwen3.8-Flash-Next FP4-Local — vLLM TP2 (both PGX boxes, :11474) | 6 | 1 | 1 | 16 | 52.2 |

## Experiment runs (one-shot)

_Complete ad-hoc one-shot runs covering all tasks (not canonical targets)._

| Label | Model / endpoint | Effort | Runs / tasks | Pass / Partial / Fail | Date |
|---|---|---|---|---|---|
| 3090-muse-strata-full-ab-v2-20261229 | muse-glimmer-1.5-30b @ http://10.0.0.51:8014/v1 | xhigh | 16 / 8 | 8 / 0 / 0 | 2026-12-29 |
| 3090-muse-llamacpp-full-ab-20261229 | muse-glimmer-1.5-30b @ http://10.0.0.51:8014/v1 | xhigh | 16 / 8 | 8 / 0 / 0 | 2026-12-29 |
| cantkow-3bpw-full-high-131k-20261227 | NemoChonk-Flash-422B-A24B-Preview @ http://10.0.0.126:11474/v1 | high | 8 / 8 | 6 / 0 / 2 | 2026-12-27 |
| qwen4-flare-pgx1-ab-1223 | Qwen4-35B-A3B @ http://10.0.0.126:11474/v1 | xhigh | 16 / 8 | 6 / 1 / 1 | 2026-12-23 |
| qwen4-basalt-ab-1223 | qwen4-35b-a3b-nvfp4 @ http://10.0.0.126:11474/v1 | xhigh | 16 / 8 | 8 / 0 / 0 | 2026-12-23 |
| pgx2-muse-glimmer-full-64k-20261223 | muse-glimmer-1.5-30b @ http://10.0.0.193:11474/v1 | xhigh | 8 / 8 | 8 / 0 / 0 | 2026-12-23 |
| 3090-muse-gguf-full-1m-20261223 | muse-glimmer-1.5-30b @ http://10.0.0.51:8014/v1 | xhigh | 8 / 8 | 8 / 0 / 0 | 2026-12-23 |
| pgx1-basalt-v0100-full-20261222 | qwen4-35b-a3b-nvfp4 @ http://10.0.0.126:11474/v1 | xhigh | 8 / 8 | 8 / 0 / 0 | 2026-12-22 |
| 3090-strata-q6-full-20261222 | qwen4-35b-a3b-ud-q6_k_xl @ http://10.0.0.51:8014/v1 | xhigh | 8 / 8 | 8 / 0 / 0 | 2026-12-22 |
| 3090-strata-q6-0189-full-20261222 | qwen4-35b-a3b-ud-q6_k_xl @ http://10.0.0.51:8014/v1 | xhigh | 8 / 8 | 7 / 0 / 1 | 2026-12-22 |

_5 incomplete/aborted dirs omitted (missing/invalid GRADES, failed run, or no completion marker)_ · _35 subset/partial-suite experiment runs omitted (not all tasks)_

## Method

- Shared task definitions, but runs/task vary by target (including one-shot subset targets) and engine settings are target-specific: reasoning-effort presets differ per engine, not one uniform production effort.

- The per-task matrix and summary include only configured targets with a valid `GRADES.json` (active lanes first, then historical baselines); ad-hoc experiments are listed separately.

- Empty/short single-mode outputs are retried by `reempty.py` with a different effort: `no_think` first, falling back to the engine's normal reasoning; retried cells are marked ↻ (↻no_think / ↻reasoning / ↻retry) and retries count in the verdict.

- Verdicts: ✅ all runs pass · ⚠️ mixed · ❌ all runs fail.

- Throughput: per-task t/s and the Summary's "Median output tok/s" are end-to-end output tokens/s (completion tokens / wall time; for agent/scenario this includes tool/MCP/Blender time). `decode_tps` in metrics.jsonl is the pure generation rate across model calls.

- Objective graders only (`tasks/<id>/checks.py`), no LLM judge.

- Grader checks digest (canonical targets): `6024fe7ac5230863`.

- `online_search` uses the real Tavily MCP; Blender and Playwright use real MCP sessions.

- Details, traces and screenshots are available in the shipped dashboard (`dashboard/`).

