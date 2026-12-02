# Live presence (Postgres)

Student `/api/student/state` and `/api/student/heartbeat` both call `touch_live_session_heartbeat`. With an Artifact open, a class of 24–28 students hits that write on every poll. On alc that write was `UPDATE live_session_attendees` on `/data/lloves.sqlite`, shared with the Math Game Show connection, and Postgres is the store that can take that concurrency.

## What moves

| | Postgres (when a URL is set) | Sqlite (always) |
|--|--|--|
| Heartbeat `last_heartbeat_at`, `left_at` clear on resume | source of truth | not written on the poll |
| Stale sweep during polls and staff `/state` | source of truth | skipped |
| Session `active` / `ended` for the poll gate | mirrored | still the catalogue row |
| Join insert (once per person) | mirrored after the insert | still inserts the row |
| Users, rosters, prompts, grades, packs | no | yes |

`/health` adds `live_presence`: `postgres`, `postgres-down`, or `sqlite`. `school` stays `LLOVES`.

## URL

`LovesDB` calls `resolve_live_database_url`:

1. Explicit argument (`""` forces sqlite, used by tests).
2. `LIVE_DATABASE_URL`.
3. `DATABASE_URL` if it starts with `postgres://` or `postgresql://`.

Connections use autocommit and `prepare_threshold=None` so Fly's PgBouncer transaction pool (the URL `fly mpg attach` injects) does not break on prepared statements.

### Connect breaker (MCK-590)

Each `LivePresenceStore` keeps a breaker on **fresh** `psycopg.connect` calls (reused idle pool connections do not reset it). After enough dial failures the circuit opens so polls fail fast instead of queuing on serial TCP timeouts. Boot DDL, schema ensure, and active-session backfill bypass the breaker.

| Variable | Default | Meaning |
|--|--|--|
| `LIVE_PG_BREAKER_ENABLED` | `1` | Set `0` / `false` / `off` to disable the breaker (old dial behaviour). Requires a Fly machine restart. |
| `LIVE_PG_FORCE_OPEN` | unset | Set `1` to force the breaker open for testing or emergency drain (hot paths refuse pooled checkouts too). Requires a Fly restart. Boot DDL still dials Postgres with ``bypass_breaker=True``; a machine restart does not come up while Postgres is unreachable, even with this flag set. |
| `LIVE_PG_CONNECT_TIMEOUT` | `2` | Whole seconds for `connect_timeout` (overridable via env). psycopg floors values below 2 to 2 seconds. The app logs a one-time warning when the env value is not an integer ≥ 2. |
| `LIVE_PG_BREAKER_COOLDOWN_S` | `20` | Open-circuit seconds (clamped 15–30) before one half-open probe. |

The breaker trips after **three consecutive** dial failures or **two within ten seconds**. Only connect-phase errors count (timeout, refused, operational dial failures). Query errors such as `UniqueViolation` and pool-busy waits do not trip it. While open, callers get the same retry or degrade paths as today (`LivePresenceCircuitOpen` is a `LivePresenceUnavailable` subclass). Board reads and writes return HTTP 503 with `{retry: true}` and `Retry-After`. End Class propagates presence failures so a teacher can retry instead of seeing success while Postgres still shows the session active.

Stale sweeps, roster overlay, and explicit Leave treat a Postgres blip as **not** absence. End-class attendance ids come from sqlite `live_session_attendees`, not Postgres `left_at`.

The presence pool is shared with live boards (`PostgresBoardOps`) and visit-token heartbeats. Login, class PIN, and catch-up link validation use sqlite and do not use this pool.

The app pool is LIFO inside each gunicorn worker. Production is 3 workers × 8 threads on one 1 GB machine (`lms/serve_capacity.py`). The pool matches 8 connections per worker so board reads and heartbeats are not capped at four seats. When the pool is still saturated, board delta GETs return HTTP 503 with ``Retry-After``; live ``/state`` polls return retry JSON. A connection that has not run a query for 15 seconds is closed and replaced. That is shorter than PgBouncer `client_idle_timeout`, which otherwise answers the next poll with `ProtocolViolation: client_idle_timeout` and `LivePresenceUnavailable`. If a dead socket still gets checked out, that one statement is retried on a new connection unless the connect breaker is open. `tcp_user_timeout` is 8 seconds so a silent socket cannot hold a thread until the 120s worker timeout.

Student `/api/student/state` checks the visit token before the view. That gate, landing auto-resume, and staff `/state` turn a presence blip into a JSON retry or the last sqlite roster. They do not render Flask's HTML 500. `/health` reads the cached presence label and does not ping Postgres or open a fresh connect. The idle-timeout recycle stays. A later hang was accepted sockets filling a 1×2 worker (`worker_connections` default 1000). The image command is 3 workers × 8 threads, timeout 120, keepalive 0, 32 connections per worker, and listen backlog 64. For 8 seconds after a gunicorn worker loads, `/state` is retry JSON so a restart backlog cannot pin the threads. `/health` is not part of that shed. A soft `fly machines restart` under live polls still re-attaches before workers serve; recovery is a fresh launch (`fly machines update`) or an image deploy. See `lms/DEPLOY.md`.

## Boot

On process start the store copies **active** `live_class_sessions` and their attendees from sqlite. A class already running survives the cutover. Heartbeats after that do not `UPDATE live_session_attendees`.

## alc attach

`fly.toml` does not set `LIVE_DATABASE_URL` or `DATABASE_URL`. The postgres-capable image can be on the machine while `/health` still says `sqlite`.

Attach is manual: Actions → **Attach live Postgres** (`.github/workflows/attach-live-postgres.yml`) → Run workflow. That job lists Managed Postgres, creates `lloves-live` in `yyz` on Basic when that name is missing, runs `fly mpg attach` so `DATABASE_URL` is a postgres URL, and rolls `lloves-lms` only when `/health` is not yet `postgres`. It fails unless `live_presence` is `postgres`.

Merging the workflow file does not attach. Basic is a paid plan (2 shared vCPUs, 1 GB). Current `fly mpg create` does not prompt when `--name`, `--org`, `--region`, and `--plan` are set. If the token cannot authorize that charge, the job stops and prints:

```bash
fly mpg create --name lloves-live --org <org> --region yyz --plan basic --pg-major-version 16 --volume-size 10
fly mpg attach <cluster-id> --app lloves-lms
curl -s https://alc.mckenzian.com/health
```

Expect `"live_presence": "postgres"`. Until that curl says so, alc is still the sqlite hot path (WAL, autocommit, shared process lock).

## Local / CI

Shard 3 runs `test_live_presence_load` against the job Postgres service on `LIVE_PRESENCE_TEST_URL`.

```bash
python3 -m unittest lms.test_live_presence_load -v
```

`LIVE_PRESENCE_TEST_URL` defaults to `postgresql://lloves:lloves@127.0.0.1:5432/lloves_live`. The four LMS shards in feature-branch CI (`.github/workflows/ci.yml`) and in Deploy (`.github/workflows/deploy.yml`) each start Postgres 16, wait until `pg_isready` succeeds, and set that URL. The suite does not export `LIVE_DATABASE_URL` or `DATABASE_URL`: those would attach Postgres to every `create_app()` and pull the sqlite heartbeat bars off sqlite. The run writes `lc-qa/artifact-load-postgres.md` and `.log`.
