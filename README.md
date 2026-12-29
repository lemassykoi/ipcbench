# ipcbench

Benchmark suite for the work an agent really does for IPC (French IT services
company — virtualisation, networking, automation, local AI, Linux systems — plus
an alarm/security sub-business): French deliverables, office artifacts,
infrastructure reasoning, long-horizon agentic coding, long-context fidelity, and
**appropriate use of real tools** (online search, Blender, Playwright).

Project root on the bench VM: `~/bench/ipcbench` (**bench.coullons.lan = 10.0.0.239**,
Proxmox R720 VMID 178). Runs are triggered via the dashboard API or
`scripts/run_target.sh`; the desktop/NiPoGi is only a client.

## Layout

- `engine.py` — active `TARGETS` (7 configured lanes) and retired `HISTORY`
  baselines, OpenAI-compatible chat call (streaming SSE or non-stream JSON,
  tool-call normalization, retry/400 fallback), resource sampler.
- `mcp_client.py` — tool backends: workspace `read_file`/`write_file`/`list_dir`/`exec`,
  `online_search` (Tavily MCP), Blender and Playwright MCP sessions, `safe_join`
  workspace confinement.
- `bridges/blender_bridge.py` — official Blender Lab MCP bridge.
- `runner.py` — runs the selected tasks for one target (`single`, `scenario`, `agent`),
  resets each workspace and copies fixtures before every run (`prepare_ws`) and
  removes stale selected-task metrics/traces/transcripts/workspaces
  (`clean_task_artifacts`).
- `reempty.py` — retries empty/short single-mode outputs with `no_think` then the
  lane's normal reasoning fallback; rows are marked `re`/`re_mode` and shown ↻ in
  reports.
- `grade.py` — objective task grading, writes `GRADES.json` with per-run results,
  verdicts and grader metadata (`grader.checks_digest` + per-task `checks.py` sha256).
- `report.py` — builds `REPORT.md`: canonical target matrix/summary (active lanes
  first, then historical baselines with valid grades), separate complete one-shot
  experiments section, omitted incomplete/subset counts.
- `oneshot.py` — one-shot series against an arbitrary OpenAI-compatible endpoint;
  strict slug validation/containment, API key from env only (never persisted).
- `bench_lock.py` — shared non-blocking flock mutex on `results/.bench.lock`.
- `tasks/<id>/` — `task.json`, `prompt.txt`, `reference.md`, `checks.py`, optional
  `turns.json`.
- `fixtures/` — shared synthetic fixtures (diagram, captcha page, logs, rules,
  devis data, long-context corpus).
- `dashboard/` — `status.py` + `status.html` results dashboard and HTTP API.
- `scripts/run_target.sh` — locked run chain; `scripts/run_tests.sh` — test runner.
- `tests/` — stdlib `unittest` suite (hermetic; no live engine/network/results writes).
- `STATE.md` — remediation state/checklist; `config.md` — configuration and scoring spec.
- `results/`, `transcripts/`, `traces/`, `workspaces/` — generated, gitignored.

## Targets

Active runnable lanes live in `engine.TARGETS`: `pgx1-qwen4-vllm`,
`pgx1-basalt`, `pgx2-qwen4-flare`, `pgx2-qwen4-flare-frozen`,
`3090-qwen4-strata`, `pgx2-nemochonk-nvfp4`, `pgx2-nemochonk-64k`.
Retired lanes in `engine.HISTORY` (`4070`, `3090`, `gb10`, `pgx1`, `pgx-tp2`,
`pair-tf`, `pair-qwen`, `pair-hy4`, `pair-glm53`, `3090-v31-yarn524k`) are kept
only as historical baselines for reports; they cannot be run via `runner.py` or
the API. One-shot slugs are separate experiments, not configured targets.

## Running a target

```
./scripts/run_target.sh pgx1-qwen4-vllm              # full suite, 2 runs/task
./scripts/run_target.sh pgx1-qwen4-vllm --only netgear-port-remap,playwright-captcha
./scripts/run_target.sh pgx1-basalt --runs 1
python3 grade.py --target pgx1-qwen4-vllm
python3 report.py
bash scripts/run_tests.sh
```

Run detached (long chains):

```
mkdir -p results/pgx1-qwen4-vllm
setsid nohup ./scripts/run_target.sh pgx1-qwen4-vllm > results/pgx1-qwen4-vllm/run.log 2>&1 < /dev/null &
```

`scripts/run_target.sh` takes the single-runner lock (`bench_lock.py`, a
non-blocking `flock` on `results/.bench.lock`; concurrent entry points fail
fast with holder metadata), then runs `runner.py` → `reempty.py` → `grade.py` →
`report.py` with per-step logs. It clears stale `.complete`/`.failed` markers at
start, stops at the first failing step, writes `.failed` on failure, and writes
`.complete` only after every step succeeds. `oneshot.py` runs the same chain for
an arbitrary OpenAI-compatible endpoint (API key via named env var only, never
persisted; spec in `results/.adhoc/<slug>.json`).

Progress is visible in the dashboard (`dashboard/status.py`), which reads both
`ipcbench` and `lukesdevlab` results.

Preflight: Blender must already be open on the desktop before
`blender-ipc-sensor`; Playwright Chromium must be installed for
`playwright-captcha`; `online_search` needs the Tavily key at
`~/.config/tavily/api-key`. A failed preflight is recorded as a task error, not
silently skipped.

## Task modes

- `single`: one system + one user message (optionally with an injected corpus);
  no tools.
- `scenario`: multi-turn tool loop with deterministic local tool executors
  (optional `turns.json` and forced tool failure via `fail_tool_after`).
- `agent`: workspace sandbox (`write_file`, `read_file`, `list_dir`, `exec`) plus
  task tools, up to `max_rounds`, in-loop check feedback, optional local fixture
  HTTP server (`serve`/`serve_dir`) and `_live.json` dashboard heartbeat.

## Dashboard & API

Production dashboard: `https://bench.coullons.lan:8047` (HTTPS; plain `http://`
on :8047 gets an empty reply). GET pages/API are unauthenticated on the LAN.
Write endpoints `POST /api/run`, `POST /api/oneshot`, `POST /api/abort` require
`Authorization: Bearer <token>`. Token file: `/etc/bench/api-token` on the VM,
mirrored at `~/.config/bench/api-token` on NiPoGi (keep it secret, never commit).

- `/api/run` accepts only active configured lanes from `engine.TARGETS`
  (optional `runs` 1..3, `only` task list). Historical `engine.HISTORY` targets
  are rejected 400; ad-hoc one-shot slugs are rejected 400 (their API key is
  not persisted — use `/api/oneshot`); unknown targets return 404.
- `/api/oneshot` starts `oneshot.py` for an arbitrary endpoint (label, endpoint,
  model, api_key, optional effort/runs/tasks/sample_host/extra_json).
- `/api/abort` terminates the running job and cleans stale `_live.json` records.

Security: responses send CSP (on HTML) and nosniff/frame/referrer headers;
`/media` serves only allowlisted image types (png/jpg/jpeg/webp/gif) inside the
repo; the bearer token is not persisted in browser storage (typed in a field).
For a local smoke instance use e.g.
`python3 dashboard/status.py --port 8048 --bind 127.0.0.1` (without cert/key it
speaks plain HTTP). Production runs HTTPS with `--cert`/`--key` from
`/etc/bench/tls/bench.coullons.lan.{crt,key}` and `--token-file /etc/bench/api-token`.

## Scoring

See `config.md`. A task verdict is `pass` when every run passes, `fail` when
every run fails, `partial` when runs are mixed (retried runs count).
`report.py` writes the canonical per-task matrix with output tok/s, turns and
tool calls, the summary, a separate complete one-shot experiments section, and
omitted incomplete/subset counts.

## Adding a task

1. `mkdir tasks/<id>` and add:
   - `task.json`: `id`, `category`, `mode`, `tools`, `prompt`, `max_rounds`,
     `max_tokens`, `fixtures`, `reference`, `checks` (optional `turns`, `inject`,
     `serve`/`serve_dir`, `images`, `fail_tool_after`).
   - `prompt.txt`: exact prompt shown to the model.
   - `reference.md`: gold answer and the values the grader checks.
   - `checks.py`: `grade(ctx)` returning
     `{"pass": bool, "issues": [...], "checks": {...}, "score": ...}`.
2. Put any synthetic input files in `fixtures/` and list them in `task.json`.
3. Add nothing else: runner discovers tasks by scanning `tasks/`.

`ctx` passed to `checks.grade` has `outdir` (workspace), `taskdir`, `answer`,
`answers`, `rounds`, `tool_calls`, `files`, `metrics`, `config`. Keep graders
dependency-free (stdlib only) and deterministic.
