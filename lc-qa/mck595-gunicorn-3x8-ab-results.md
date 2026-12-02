# MCK-595 — gunicorn 3×8 vs 4×8 load evidence

Recorded at HEAD before this doc commit. Slide-forward harness matches CI
(`.github/workflows/ci.yml` `slide-load` job): 1 minute, 2 classes × 15 students,
`--slide-forward`, `--cpu-quota 100`, `--gate`, `--min-classes 2`.

**Baseline A (4×8):** On the same tree as B, set `WORKERS = 4` in
`lms/serve_capacity.py` for each run (gunicorn argv is built from that module,
not `--code-root` alone). Restore `WORKERS = 3` after each A run.

**Config B (3×8):** Committed `serve_capacity.WORKERS = 3`.

No `mem.max` cgroup on the runner; total RSS still tracks worker count.

## Commands

### Prerequisites

Postgres 16 with `lloves_live` on loopback (CI uses `postgresql://lloves:lloves@127.0.0.1:5432/lloves_live`).

```bash
cd /path/to/LLOVES-School
export ALLOW_DEV_VERIFICATION_CODE=1
export PRESENCE=postgresql://lloves:lloves@127.0.0.1:5432/lloves_live
mkdir -p lc-qa/mck595-load
```

### A — 4×8 (three runs)

```bash
cp lms/serve_capacity.py /tmp/serve_capacity-mck595-b.py
for i in 1 2 3; do
  sed -i 's/^WORKERS = 3$/WORKERS = 4/' lms/serve_capacity.py
  python3 scripts/load_class.py \
    --minutes 1 \
    --classes 2 \
    --students 15 \
    --items 2 \
    --round-minutes 0.25 \
    --slide-forward \
    --cpu-quota 100 \
    --gate \
    --min-classes 2 \
    --presence-url "$PRESENCE" \
    --out "lc-qa/mck595-load/A-4x8-run${i}-v2"
  sed -i 's/^WORKERS = 4$/WORKERS = 3/' lms/serve_capacity.py
done
cp /tmp/serve_capacity-mck595-b.py lms/serve_capacity.py
```

### B — 3×8 (three runs)

```bash
for i in 1 2 3; do
  python3 scripts/load_class.py \
    --minutes 1 \
    --classes 2 \
    --students 15 \
    --items 2 \
    --round-minutes 0.25 \
    --slide-forward \
    --cpu-quota 100 \
    --gate \
    --min-classes 2 \
    --presence-url "$PRESENCE" \
    --out "lc-qa/mck595-load/B-3x8-run${i}"
done
```

Slide-gate p95 uses `slide_state_p95_ms(..., after_s=15)` from `load_class.py`
(student/staff `/state` kinds). Student `/state` percentiles include all
`student_state_*` recorder kinds with HTTP status &lt; 500.

## Results (six runs)

| Config | Run | Gate | Student `/state` p50 (ms) | p95 | p99 | Slide-gate p95 (ms) | Total RSS (MB) | Headroom (%) | Max worker RSS (MB) |
|---|---|---|---|---|---|---|---|---|---|
| A 4×8 | 1 | passed | 104.4 | 482.2 | 684.5 | 504.9 | 741.7 | 27.6 | 181.5 |
| A 4×8 | 2 | passed | 98.8 | 390.2 | 545.6 | 390.2 | 732.7 | 28.4 | 180.8 |
| A 4×8 | 3 | passed | 106.5 | 385.3 | 540.4 | 376.9 | 741.2 | 27.6 | 181.0 |
| B 3×8 | 1 | passed | 97.4 | 340.6 | 410.7 | 340.0 | 570.5 | 44.3 | 181.5 |
| B 3×8 | 2 | passed | 96.4 | 370.4 | 461.7 | 370.4 | 570.0 | 44.3 | 181.8 |
| B 3×8 | 3 | passed | 104.5 | 334.9 | 450.2 | 332.7 | 579.0 | 43.5 | 187.7 |

### Medians

| Metric | A 4×8 | B 3×8 |
|---|---|---|
| Slide-gate p95 (ms) | 390.2 | 340.0 |
| Student `/state` p95 (ms) | 390.2 | 340.6 |
| Total RSS (MB) | 741.2 | 570.5 |
| Headroom (%) | 27.6 | 44.3 |

**Criteria:** slide-gate p95 &lt; 800 ms and `gate: passed` on all runs; B p95 not worse than A; headroom ≥ 25% on B — **met**.

**Boot `/health`:** Harness polls `GET /health` every 1s (up to 120s) before load; all six runs reached HTTP 200 (no “server did not come up”).

### Postgres / poll totals (reference)

| | 4×8 | 3×8 |
|---|---|---|
| Presence pool connections (8 per worker) | 32 | 24 |
| `POLL_IN_FLIGHT` (5 per process) | 20 | 15 |