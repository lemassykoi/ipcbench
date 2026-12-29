# ipcbench — configuration and scoring spec

ipcbench measures the work an agent actually does for IPC: French deliverables,
office artifacts, IT/network reasoning, long-horizon tool use, and real MCP tools
(`online_search`, Blender, Playwright). It is a fork of the proven lukesdevlab
machinery with new task content and a dashboard filled on every step.

## Execution model

- One runner process per target; `runner.py`, `oneshot.py` and
  `scripts/run_target.sh` share one non-blocking `flock` (`bench_lock.py` on
  `results/.bench.lock`). The chain is `runner.py` → `reempty.py` → `grade.py` →
  `report.py`; it stops at the first failing step and writes `.complete` only on
  success (`.failed` on failure, stale markers cleared at start).
- Request defaults: `temperature=0`, `seed=42`, streaming with
  `stream_options.include_usage` (non-stream JSON responses are accepted too).
  If an endpoint rejects `stream_options`/`seed` with 400, the call retries
  without them. There is no global `top_k`/`min_p`/`repetition_penalty` default;
  target `extra` can add parameters.
- Thinking/effort is per target, not one uniform value. `oneshot.py --effort`
  presets: `xhigh`/`high` → `chat_template_kwargs.reasoning_effort`;
  `no_think` → both `chat_template_kwargs` and top-level `no_think`;
  `standard` → top-level `reasoning_effort: high`; `default`/`custom` → `{}`
  (`custom` merges `--extra-json`). Active `engine.TARGETS` lanes set their own
  `extra` (e.g. `xhigh` or `max` top-level, or vLLM `chat_template_kwargs`).
- `max_tokens`: task.json default (`4096`/`8192`/`32768`), overridden for all
  tasks by a target spec `max_tokens` (e.g. `pgx2-nemochonk-64k` = 65536), and
  `BENCH_MAX_TOKENS` env takes precedence over both.
- Runs per task: default 2, configurable via `--runs`/API (`1..3`) and varies by
  target or one-shot series; report headers state `runs/task vary by target`.
  Run names are `<task>_rN`. Before a run, selected-task stale metrics/traces/
  transcripts/workspaces are removed (`clean_task_artifacts`), and each run gets
  a fresh workspace with fixtures copied (`prepare_ws`).
- Empty/short retry: `reempty.py` selects non-error, non-`re`, `single`-mode rows
  with `content_chars` 0 or < 20. It retries once with `no_think`, falling back
  to the lane's normal reasoning if that fails; the appended row is marked
  `re: true`, `re_mode: "no_think" | "reasoning"` and its trace/transcript
  replaced. Reports mark retried runs ↻, and retried results count in the
  verdict.

## Modes

| Mode | What the model gets | What is recorded |
|---|---|---|
| `single` | one system + one user message (optionally an injected corpus) | answer text, TTFT, tokens, `decode_tps`/`output_tps` |
| `scenario` | multi-turn tool calling with deterministic local tool executors (optional `turns.json`, `fail_tool_after`) | every tool call/args/result tagged by turn, turns, answers, recovery |
| `agent` | workspace sandbox (`write_file`, `read_file`, `list_dir`, `exec`) plus task tools, up to `max_rounds` | trajectory, `_live.json`, artifacts, in-loop check feedback, preview/final grade |

## Objective grading (no LLM judge)

Every task directory contains:

- `task.json` — id, category, mode, tool set, `max_rounds`, `max_tokens`, fixture
  list, optional `turns`, `inject`, `serve`/`serve_dir`, `images`,
  `fail_tool_after`.
- `prompt.txt` — the exact user prompt.
- `reference.md` — the gold answer / expected values.
- `checks.py` — `grade(ctx) -> dict` with `pass`, `issues`, `checks`, optional `score`.

`ctx` exposes `outdir` (workspace), `taskdir`, `answer` (final text), `answers`
(one per user turn where tracked), `rounds` (trace), `tool_calls`, `files`
(workspace files), `metrics` (per-run metrics), `config` (task config). Graders
are pure functions; no network access, no model call. Error/timeout rows are
graded `fail` without calling the checker. Specific checks are documented in
each `reference.md`.

Scoring dimensions, mapped to task categories:

1. **Applied + verified**: deliverable exists, parses, and passes the harness' own
   verification (render, contract, tests); no destructive side-effect outside the workspace.
2. **French deliverables**: required fields, exact amounts, correct French (accents,
   formal tone), completeness.
3. **Infra reasoning**: reference diff / defect IDs, correct root cause, fix order.
4. **Domain facts**: specific correct values from the reference.
5. **Tool discipline**: correct tool chosen, restraint when no tool is needed, focus,
   recovery when a tool returns an error.
6. **Long-context fidelity**: exact buried fact, not a nearby distractor.

## Verdicts, digest and metrics

- Per task, `grade.py` evaluates every `<task>_rN` row: all runs `pass: true` →
  `pass`; all false/error → `fail`; mixed → `partial`. `GRADES.json` carries
  per-run pass/issues/checks/`re`/`re_mode`/`decode_tps`/`output_tps`/`turns`/
  `tool_calls`, a per-task `verdict`, a summary count of `pass`/`partial`/`fail`,
  and `grader` metadata: per-task sha256 of `checks.py` plus `checks_digest`
  (sha256 over sorted `task_id:digest\n` lines). Any grader edit changes the
  digest; `report.py` shows a shared digest when all canonical targets match.
- `metrics.jsonl` has one appended row per run: identity/status (`test`, `task`,
  `kind`, `ts`, `verdict`, `error`, `degenerate`, `re`, `re_mode`, `retries`,
  `images_stripped`, `self_recovered`), timing/tokens (`total_s`, `ttft_s`,
  `completion_tokens`, `prompt_tokens`, `timings`, `content_chars`,
  `reasoning_chars`, `prefill_tps`/`prefill_tps_est`), turns/tool usage
  (`turns`, `tool_calls`, `user_turns`).
- Throughput has two distinct fields: `decode_tps` is the pure generation rate
  aggregated across model calls (`(completion_tokens-1) / (total-ttft)` per call),
  while `output_tps` is end-to-end completion tokens / wall time (for
  scenario/agent this includes tool/MCP/Blender time). Report and dashboard show
  `output_tps` (falling back to legacy `decode_tps` rows).

## Tool backends

- `online_search`: real Tavily MCP over HTTP (with REST fallback); each response
  is snapshotted into the trace. Grading checks the *decision to search*, query
  quality and the final fact — not a brittle verbatim snippet (the web changes).
- `blender`: official Blender Lab MCP bridge (`bridges/blender_bridge.py`).
  Blender must already be running on the desktop before a run; a preflight probe
  fails fast. Scene is reset before each run; `.blend` and renders are saved
  under the run dir.
- `playwright`: `playwright-mcp --browser chromium` over stdio. The captcha page
  is served locally from `fixtures/captcha` (`serve_dir`), not copied into the
  workspace; screenshots and the extracted token are graded.
- Sandbox file/exec tools are confined to the run workspace by `safe_join` and
  `validate_exec_cmd` (path traversal, symlinks, `-c/-m/-e`, `file://` and
  non-allowlisted commands rejected).

## Result layout

```
results/<target>/
  status.json          # written after every step (dashboard heartbeat)
  metrics.jsonl        # one row per run (append-only; re-runs marked)
  GRADES.json          # grade.py output incl. grader.checks_digest
  resources.json       # GPU/RAM samples
  transcripts/<task>_rN.out.txt
  traces/<task>_rN.json
  workspaces/<task>_rN/   # agent artifacts, screenshots, .blend
  <step>.log           # runner/reempty/grade/report
  .complete / .failed  # run-chain completion markers
  oneshot.json         # one-shot metadata (slug, endpoint, model, effort, runs)
results/.adhoc/<slug>.json  # one-shot spec (no API key)
results/.bench.lock         # shared runner lock
```

## Safety

- No live engine, service or config is ever stopped or edited by the bench. Key
  retrieval for historical remote lanes is a read-only ssh `cat`; one-shot keys
  come from an env var and are never written to the spec/logs.
- Fixtures are synthetic and anonymized; this project is public. No API keys,
  client names, internal hostnames or tokens are committed.
- Dashboard bearer tokens live outside the repo (`/etc/bench/api-token` on the
  VM); generated artifacts stay under `results/` / `workspaces/` (gitignored).
