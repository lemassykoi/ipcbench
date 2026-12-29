# ipcbench remediation — STATE

Started 2026-12-29 from the deep review. Working repo: VM `~/bench/ipcbench`
(10.0.0.239). Source of truth = this repo; push to GitHub after every finding
via clone-from-VM on NiPoGi.

## Process
- One finding at a time, numbered as in the review (F1..F24) + F25 (new, bench status UX).
- Delegate implementation of ONE finding to a subagent with a detailed brief;
  subagent reports changes/tests/risks; main agent verifies on the VM, updates
  this file, commits code + STATE.md, pushes.
- Constraints: do NOT start any bench run while fixing; do NOT hand-edit `results/`.
  Bench must be idle before any edit/test on the VM.

## Baseline already committed (2026-12-29)
- `3098ad5` targets: pgx1-basalt update to model qwen4-35b-a3b-nvfp4 / Basalt v0.10.0
- `13ed268` checks: accent-fold French grader patterns; broaden tool-discipline failure match
- `04e1260` report: refresh generated REPORT.md snapshot (2026-12-29)
- backup engine.py.bak moved out of repo to `~/bench/backups/`

## Checklist

| ID | Sev | Finding | Status | Commit | Notes |
|----|-----|---------|--------|--------|-------|
| F1 | P0 | Workspaces never reset on rerun (`runner.prepare_ws`) → stale deliverables fake passes | done | fa4feb6 | prepare_ws validates name/path/symlink, rmtree+recreate, fixtures copied; tests/test_prepare_ws.py 4 tests OK |
| F2 | P0 | Scenario tool calls lack `turn` → tool-discipline checks vacuous (`no_tool_turn2`, `no_blind_loop`) | done | d796070 | dispatch tags turn (normal+forced), checks use turns with legacy inference from rounds; tests/test_scenario_turns.py 13 tests OK |
| F3 | P0 | `exec` sandbox/path escape (relative `..`, `python3 -c`, file://, arbitrary args) | done | ae31cce | validate_exec_cmd + safe_join hardening (traversal, -c/-m/-e, brave flags/file URL, symlinks); tests/test_mcp_fs.py; residual: OS sandbox for model-written scripts still open (no bwrap/docker on VM) |
| F4 | P0 | Weak / reward-hackable graders (fr-devis norm, blender dims/binding, captcha token in ws, online restraint, pfsense keyword bag, netgear regex) | done | df39d7e, 30aea8d | F4a: text/html graders structured + tests. F4b: blender bound materials+dims(AABB ±30%)+blend magic+execute_code; captcha served from fixtures/captcha via serve_dir (challenge.html no longer in ws), typed_code/circle_clicks/screenshot_calls/fixture_not_in_workspace checks. 71 tests OK. Residual: page source still fetchable via browser_evaluate/inline script (follow-up); old playwright passes now fail on fixture_not_in_workspace (harness artifact) |
| F5 | P0 | Grading version drift: regrade canonical targets after checks change; store checks hash in GRADES | done | 6f4041d | grade.py adds grader.checks_digest + per-task sha256; 10 canonical targets regraded (shared digest 6024fe7a…), old GRADES backed up outside repo (~/bench/backups/grades-pre-F5-20261229); REPORT.md regenerated; playwright old runs fail fixture_not_in_workspace as expected |
| F6 | P1 | Single-runner lock non-atomic & bypassable by CLI; add flock | done | 65d42ab | bench_lock.py flock on results/.bench.lock (BENCH_LOCK_PATH override), wired runner/oneshot/run_target.sh via BENCH_LOCK_HELD; tests/test_bench_lock.py 8 tests, 82 total OK |
| F7 | P1 | `.complete` written even on failure (run_target.sh, oneshot.py) | done | 8084d67 | run_target stops on first failing step, propagates rc, .complete only on all-ok; oneshot clears stale markers, writes .failed, .complete only on success; tests/test_complete_marker.py; 89 tests OK |
| F8 | P1 | Stale `_live.json` after abort shows phantom live task | done | 32ecf6d | status.py filters live by pid+runner cmdline+target; abort cleans stale _live.json (cleaned count); runner SIGTERM handler raises SystemExit so finally removes live; tests/test_live_status.py; 96 tests OK |
| F9 | P1 | `/api/run` on adhoc slug broken (key_env not passed); dead historical targets accepted | done | 56cb1a5 | engine.HISTORY_TARGETS + is_runnable_target; check_run_target rejects history(400)/adhoc(400 use /api/oneshot)/unknown(404); /api/engines runnable flags; UI filters; get_key clear missing-env error; runner blocks history; tests/test_run_guards.py; 112 tests OK |
| F10 | P1 | `/api/oneshot` ignores sample_host; pgx2-nemochonk-64k env not wired via /api/run | done | a83fddc | /api/oneshot validates+forwards --sample-host & logs it; TARGETS pgx2-nemochonk-64k max_tokens=65536; runner.apply_target_overrides (env BENCH_MAX_TOKENS > target > task.json), reempty consistent; tests/test_target_overrides.py; 127 tests OK |
| F11 | P1 | `reempty.py` no_think retry silent in REPORT; method claims same settings/2 runs always | done | 7078ed7 | grade runs carry re_mode; report cells append ↻no_think/↻reasoning/↻retry + legend; header 'runs/task vary by target'; method accurate; canonical regraded (same digest); tests/test_report_retries.py; 131 tests OK |
| F12 | P1 | `report.py` table too wide, mixes adhoc/aborted/1-run experiments | done | b4df5bd | canonical targets only in main matrix/summary (10 cols), compact complete full-suite experiment section, omitted counts footer, --all legacy flag, grader digest note; tests/test_report_layout.py; 133 tests OK |
| F13 | P1 | `chat()` strip_images mutates history permanently on any transient error | done | e47e23a | chat only strips on HTTP 400/422 image-rejection w/ image content, logs + marks images_stripped in metrics/trace; transient/5xx/other 400 re-raise untouched; call_with_retry skips deterministic 4xx (except 408/429); tests/test_chat_images.py 19 tests; 152 total OK |
| F14 | P1 | Exception path discards partial trace/rounds | done | 06f05df | TaskRunError carries partial trace/rec from run_single/scenario/agent after cleanup; main persists partial trace, metrics error row, partial transcript and continues; tests/test_partial_trace.py 5 tests; 157 total OK |
| F15 | P1 | `grade.py` last-row-wins; stale `_rN` from previous runs pollute verdicts | done | f2f5be8 | runner.clean_task_artifacts(outdir, selected ids) before run: atomic metrics compact, remove stale traces/transcripts/workspaces for selected tasks only, symlink-safe; tests/test_stale_runs.py 5 tests; 162 total OK; active canonical clean, historical dup rows left untouched |
| F16 | P1 | Dashboard XSS/token: localStorage bearer + /media HTML without CSP | done | 787eb3e | /media allowlist images only (nosniff), CSP+security headers on responses, localStorage benchtok removed, esc() audit+jsStr; tests/test_dashboard_security.py 8 tests; 170 total OK; dashboard restart pending manual |
| F17 | P1 | `decode_tps` mislabeled: scenario/agent uses end-to-end wall incl. tool time | done | 864eaf4 | engine.decode_tps_from_calls; runner.apply_throughput sets pure decode_tps + output_tps; grade runs carry output_tps; report/dashboard prefer output_tps fallback legacy decode_tps; labels updated; tests/test_decode_vs_output_tps.py 10 tests; 180 total OK |
| F18 | P1 | No grader test suite | done | 6eea685 | tests/test_graders_core.py (long-context + tool-discipline), test_grader_contract.py all 8 tasks, extra mutants, hermetic complete-marker test, scripts/run_tests.sh; 206 tests OK twice, no results writes/network/leftover procs |
| F19 | P2 | Dead historical targets in TARGETS, dead code, cleanup | done | 24c9185 | TARGETS=7 active; HISTORY dict=10 retired (+HISTORY_TARGETS set), find_target returns None for history, dead calibrate/pad_to/FILLER/CALIB_PATH/OUTPUT_TOKENS removed, runner unused NO_THINK gone; Myron not added (docs 12-29 show Basalt v0.12 restored, Myron stopped; active lane labels stale noted as follow-up); tests/test_targets_cleanup.py; 217 tests OK |
| F20 | P2 | `engine.call()` SSE-only (non-stream JSON silently empty); nonstandard params | done | ada0f09 | non-stream JSON normalized (content/reasoning/tool_calls/usage/finish, ttft None) + clear RuntimeError on invalid body; default body drops top_k/min_p/repetition_penalty (extra can re-add), 400 fallback drops stream_options/seed if unsupported; tests/test_engine_call_compat.py 11 tests; 228 total OK |
| F21 | P2 | `oneshot.py --slug` accepts `..` | done | c494d37 | validate_slug (alnum start, ^[A-Za-z0-9][A-Za-z0-9._-]*$, <=128, no ..) + _safe_result_paths containment for .adhoc spec & results dir; tests/test_oneshot_slug.py 12 tests; 240 total OK |
| F22 | P2 | Docs drift: README missing swap script/Hy4 comparison, prompt typos | done | 73e3634 | README/config reconciled with F1-F21 (active/history, lock, markers, report, tests, metrics, security); prompt typos fixed (fr-devis, long-context, tool-discipline, veille ref); run_target writes .failed on failure; tests/test_docs.py 8 tests; 248 total OK |
| F23 | P2 | Sampler/dump_res concurrent list race (minor) | done | 2dd9c7e | Sampler._lock/_record/snapshot; runner.dump_resources uses snapshot + atomic tmp replace; join(15s) before final dump; tests/test_sampler_race.py 6 tests; 254 total OK |
| F24 | P2 | `/api/tail` whitelist allows `..` within ROOT (guard blocks escape) | done | f60db7c | tail_allowed(): relative canonical segments only (no ..,.,//,\,abs,ctrl), extension whitelist; 403 before _guard; tests/test_tail_whitelist.py 4 tests; 258 total OK |
| F25 | P1 | Bench status UX: run config visibility (model/endpoint/effort/runs/seed/temp/max_tokens), progress, completion vs stale live, aborted state in dashboard | done | 7a8cfb6 | status.py config metadata (active/history/adhoc, no secrets), lifecycle state running/completed/failed/interrupted/idle with failed_step/timestamps, separate output_tps/decode_tps; status.html state chips+config lines+config/lifecycle blocks+aligned columns; tests/test_status_ux.py 20 tests; 278 total OK; real scan 55 completed/5 interrupted |

## Notes / open questions
- 2026-12-29 operator asked why 3090-muse results differ across runs despite seed=42/temp=0.
  Verdict: same 8/8, but trajectories (turns/ctok/tps) differ; deterministic seed does not
  guarantee bit-identical output across engines/batching/tool/network runs. Surface request
  config + determinism caveat in run metadata/status/report (tie-in F25/F11/F12).
- No new benches are to be started during remediation.

## Residual follow-ups (not blocking; recorded 2026-12-29)
- F3 residual: model-written Python/Node scripts still execute with `clement` privileges on VM (no bwrap/firejail/docker/podman installed; request-level path/arg validation fixed). Consider dedicated unprivileged sandbox user/container before untrusted runs.
- F4 residual: captcha source page still introspectable via browser_evaluate/inline script over HTTP (serve_dir fix stops workspace leak); consider server-side token randomization/obfuscation.
- F19: active lane LABEL strings may be stale vs llm-lab docs (Basalt v0.12 restored, Myron stopped, 3090 Muse lane etc.); config display now shows true endpoint/model/effort, but LABEL refresh needs operator input. Myron v2 target intentionally not added (lane stopped per docs 2026-12-29).
- Historical playwright GRADES fail new `fixture_not_in_workspace` (old harness copied challenge.html); historical targets have duplicate legacy metrics rows; non-canonical adhoc GRADES lack grader stamp. New runs are clean.
- bench-dashboard service must be restarted manually (needs operator) to load F16/F25 header/CSP/media/status UX changes; no restart performed.
- F22 prompt typo fixes changed future prompt text slightly (semantically equivalent); canonical results pre-date that text change.
