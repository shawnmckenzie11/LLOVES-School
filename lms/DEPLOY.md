# Deploy LLOVES to alc.mckenzian.com (Fly.io + Cloudflare)

Same pattern as Happy Hour (`hh.mckenzian.com`) and IAW (`iaw.mckenzian.com`): Fly runs the app; Cloudflare DNS points the subdomain; GoDaddy stays the registrar only.

| Piece | Where |
|-------|--------|
| LMS | Fly app `lloves-lms`, region `yyz`, port 8080 |
| SQLite + unpacked IMSCC | Volume `lloves_data` at `/data` |
| DNS | Cloudflare — CNAME `alc` → `lloves-lms.fly.dev` |
| TLS | Fly-managed certificate for `alc.mckenzian.com` |
| Public URL | **https://alc.mckenzian.com** |

Marketing at `mckenzian.com` is unchanged.

## Cloudflare (you must add this record)

In **Cloudflare → mckenzian.com → DNS**, add:

| Type | Name | Target | Proxy |
|------|------|--------|-------|
| CNAME | `alc` | `lloves-lms.fly.dev` | **DNS only** (grey cloud) |

Grey cloud avoids double-proxy TLS between Cloudflare and Fly (same as `hh` and `iaw`).

**Student join limiter and client IPs (MCK-120).** The `/auth/student-code` limiter keys each client on the `Fly-Client-IP` header, and only when `FLY_APP_NAME` is set. Without that variable it uses the TCP peer. It never uses `X-Forwarded-For`.
- **Why the header is trusted:** Fly's edge proxy sets `Fly-Client-IP` to the address it accepted the connection from, replacing any client-sent value. Public internet traffic can't spoof it.
- **Where it can be spoofed:** only by something that reaches the Machine without Fly's edge, i.e. inside Fly's private network (6PN): another app in the org over `.internal` or flycast, or `fly proxy` / `fly ssh`. Don't expose the app on 6PN to untrusted apps.
- **Keep the grey cloud for the limiter too:** with Cloudflare proxy mode (orange cloud), Fly would see Cloudflare's IPs. Every student would collapse onto a few keys, so one noisy client would quiet or block everyone. That fails safe, but it's a school-wide outage of joins. If proxy mode is ever needed, switch the limiter to `CF-Connecting-IP` first, accepted only from Cloudflare's published ranges.

## GoDaddy

**Nothing**, if `mckenzian.com` nameservers already point at Cloudflare (they do for `hh` / `iaw` / `paperscraper`). Do not add a second A/CNAME for `alc` in GoDaddy — that fights Cloudflare.

Only touch GoDaddy if nameservers are still GoDaddy’s. Then either switch nameservers to Cloudflare (preferred, matches the other apps) or add the CNAME there instead.

## Google Cloud OAuth (you must add these URIs)

APIs & Services → Credentials → the **Web application** client used by LLOVES.

**Authorized JavaScript origins**

- `http://127.0.0.1:8787` (keep)
- `https://alc.mckenzian.com`

**Authorized redirect URIs**

- `http://127.0.0.1:8787/auth/google/callback` (keep)
- `https://alc.mckenzian.com/auth/google/callback`

Consent screen → **Test users** (while the app is in Testing): add the staff teacher's Gmail (and any other staff Gmail). Otherwise Google blocks sign-in before LLOVES sees them.

Do not turn the consent screen **Internal**.

## After DNS + OAuth

Production sqlite starts empty. Log in as IT (`solutions@mckenzian.com`) at https://alc.mckenzian.com → activate 2026–2027 S1 → register the staff teacher's Gmail → assign MCF3M.

First Google login emails a 6-digit code. **Production requires that code on every staff/IT sign-in** (`FLASK_ENV=production`). Production never shows the code on the verify page. Set Resend or SMTP **secrets** before anyone needs login:

```bash
# Resend (preferred) — paste the key at the prompt; do not echo it into shell history if you can avoid it.
fly secrets set RESEND_API_KEY='re_…' EMAIL_FROM='LLOVES <noreply@mckenzian.com>' --app lloves-lms

# Or SMTP instead of / in addition to Resend
fly secrets set SMTP_SERVER='smtp.example.com' SMTP_PORT='587' \
  SMTP_USERNAME='…' SMTP_PASSWORD='…' --app lloves-lms
```

`ALLOW_DEV_VERIFICATION_CODE` is not set on Fly. Local `.env` may keep it for when email is not configured.

## Deploy commands (from repo root)

```bash
fly apps create lloves-lms --org personal   # once
fly volumes create lloves_data --region yyz --size 15 --app lloves-lms   # once
fly secrets set FLASK_SECRET_KEY="$(openssl rand -hex 32)" \
  GOOGLE_CLIENT_ID='...' GOOGLE_CLIENT_SECRET='...' --app lloves-lms
fly deploy --app lloves-lms
fly certs add alc.mckenzian.com --app lloves-lms
```

Verify:

```bash
curl -s https://alc.mckenzian.com/health
fly certs check alc.mckenzian.com --app lloves-lms
```

## Deploy workflow: only the newest run waits for approval (MCK-126)

Grok Bot fast-forwards `production` to `main` per feature batch. Create or reset the deploy branch once with `git fetch origin && git push origin origin/main:production`.

### One-time GitHub settings (MCK-52) — done 2026-10-13

Shawn configured these on **2026-10-13**. Kept here for audit:

1. **Settings → Environments → production → Deployment branches:** `production` and `main` are on the allowed list (`main` so **Attach live Postgres** can still request the `production` environment from `main`).
2. **Settings → Branches → branch protection for `production`:** restrict who can push (Shawn / Grok Bot only), block branch deletion, and **block force-push** (only fast-forward updates; non-FF pushes are rejected).

### Rollback and hotfix

- **Rollback (revert live to an older release):** revert the bad commit on `main` (PR or direct merge), then **promote** `production` to `main` (fast-forward only — see below). Do not force-push `production`; branch protection blocks non-fast-forward updates.
- **Hotfix:** merge the fix to `main` (CI on the PR), then promote and approve Deploy.

### Promote `main` → `production` (Grok Bot batch deploy)

```bash
git fetch origin
git merge-base --is-ancestor origin/production origin/main \
  || { echo "origin/production is not an ancestor of origin/main; resolve before FF"; exit 1; }
git fetch origin && git push origin origin/main:production
```

Then approve the **Deploy LLOVES LMS** run on GitHub Actions.

A push to `production` runs **Deploy LLOVES LMS** (`.github/workflows/deploy.yml`):

1. **Class hours** first. One plain-English line, and the run stops when a class is live. The same guard runs again inside Deploy to Fly, after the approval wait.
2. **LMS test suite**: four shards (group `deploy-lloves-lms-test-<ref>-<shard>`, cancel-in-progress per shard). The aggregate check is still named **LMS test suite** and is green only when all four shards are green. If this exact SHA already has a full green `ci.yml` run (shards, fan-out guard, 30-seat load budget, and slide forward load all succeeded, none skipped), the shards are not run again.
3. **30-seat load smoke** (group `deploy-lloves-lms-smoke-<ref>`, cancel-in-progress), in parallel with the shards, on its own runner and Postgres. Two classes of 15 on one local gunicorn. It requires 0 errors, HTTP p95 under 400 ms (margin for shared runners), and 0 worker restarts. One automatic retry, and only when every 5xx is a client-timeout 599. A 500-504 or a database error fails immediately. `load_%` databases are dropped between attempts. The per-run presence db is created after the loopback check and always dropped. Results stay as the `load-smoke` artifact. The target is `127.0.0.1` on the runner, not `alc.mckenzian.com`.
4. **Deploy to Fly**: one `production` environment approval, then `flyctl deploy` (group `deploy-lloves-lms-fly`, never cancelled). Shawn clicks once. That job reads `FLY_API_TOKEN`, refuses a stale SHA, refuses a live class again, and deploys. A red suite or a red smoke skips it.

**What this means for Shawn:**
- **One click.** The production environment gate is on Deploy to Fly. Approving it starts that job.
- **A deploy in progress is never cancelled.** If a newer run reaches Deploy to Fly while this one is waiting for review or still deploying, it waits as *pending*. Reject an older review that is still waiting, then approve the newest.
- **Stale SHAs are still refused.** After the click, deploy fails when the run's SHA is no longer `origin/production`.
- **Re-running Deploy to Fly asks for review again.** The job names the production environment, so GitHub applies that gate on a re-run, then the SHA guard runs before `flyctl`.
- **Only re-run the newest run.** An older re-run can take the Fly slot and then fail its SHA guard.
- **The deployment record is this job.** It succeeds only after `flyctl` finishes. Check `/health` for the live machine.

## Live presence Postgres (heartbeat / Artifact polls)

Student `/api/student/state` and `/api/student/heartbeat` write attendee presence on every poll. That write used to take a lock on `/data/lloves.sqlite` and returned `database is locked` (HTML “server overloaded”) once a class was in the mid-20s with an Artifact open.

Those writes use **Postgres** when either secret is a postgres URL:

| Secret | When |
|--------|------|
| `LIVE_DATABASE_URL` | Preferred. Only the live poll store reads it. |
| `DATABASE_URL` | Used when it starts with `postgres://` or `postgresql://`. This is what `fly mpg attach` sets. |

Sqlite on `lloves_data` stays the catalogue (users, rosters, packs, prompts, grades). `/health` reports `live_presence`: `postgres`, `postgres-down`, or `sqlite`.

**alc:** `fly.toml` does not set either secret. Until one is on the machine, the running image keeps the sqlite hot path (WAL + autocommit).

**Attach live Postgres** (manual `workflow_dispatch` only — `.github/workflows/attach-live-postgres.yml`). Merging this repo does not run that job; **push to `main` does not run Deploy** (only `production` does). From Actions → **Attach live Postgres** → Run workflow, choose branch **`main`** when a rolling restart is acceptable. The job waits for Shawn's approval on the `production` environment. The job creates `lloves-live` (Basic, `yyz`) when missing, `fly mpg attach` sets `DATABASE_URL`, then a restart-only secret deploy if `/health` is still not `postgres`. Basic is paid. If the token cannot authorize the charge, the job prints this and stops:

```bash
fly mpg create --name lloves-live --org <org> --region yyz --plan basic --pg-major-version 16 --volume-size 10
fly mpg attach <cluster-id> --app lloves-lms
curl -s https://alc.mckenzian.com/health
# "live_presence": "postgres"
```

Startup copies **active** sqlite sessions into Postgres once. Heartbeats after that do not `UPDATE live_session_attendees`. Details: `lms/LIVE_PRESENCE.md`.

## Large module-pack uploads

IT assignment streams the cartridge instead of extracting every media file.
The app still rejects an upload over the configured ceiling so a 1 GB machine
is not asked to spool an unbounded body. Set `LLOVES_IMSCC_MAX_BYTES` to a
byte count, or to `none` to disable the cap. The default is 1 GiB.
Fly Proxy streams request bodies and does **not** advertise a hard body-size limit
that requires a paid upgrade to raise. Config already set (no machine upsell):

| Layer | Setting | Notes |
|-------|---------|--------|
| Flask / Werkzeug | `MAX_CONTENT_LENGTH` / `IMSCC_MAX_BYTES` | **1 GiB** default in `lms/modules.py`. `LLOVES_IMSCC_MAX_BYTES=none` disables it. Over-size uploads return a clear "too large" error. |
| gunicorn | **3 workers, 8 threads, `--timeout 120`**, keepalive 0, `worker_connections` 32 per worker, **backlog 64** | Same line in `lms/Dockerfile` and `fly.toml` `[processes]`. A silent worker is killed after 120s. Poll slices stop at 8s. Boot `/state` sheds for 8s. Keepalive is 0 so a pooled client cannot reuse a socket gunicorn is about to close. |
| Fly `http_service.http_options.idle_timeout` | **600s** | Free config; quiet periods while the body is received / unpack runs |
| Fly Proxy body size | streaming | No documented hard cap; >10 MB skips replay buffering (latency quirk only, not a reject) |
| Fly volume `lloves_data` | currently **15 GB** | **Real hard limit** for `.imscc` + unpacked tree. Extending volume **costs money** — only if disk-full errors appear |

**Zero-cost vs paid:** Raising Flask/gunicorn/idle_timeout is free. Extending the
volume or buying a larger VM is **not** free — do not extend unless `/data` is full.
Stay on **one** shared-cpu-1x / 1 GB machine. Do not add a second Fly machine.
Inside that machine the image command is 3 gunicorn workers × 8 threads and
timeout 120, with keepalive 0, `worker_connections` 32 per worker, and
listen backlog 64. Live `/state` sends `Connection: close`. Fly proxy
`idle_timeout` stays 600 for a quiet upload body. The gunicorn worker
timeout is 120.

## When `/health` wedges under live polls

On 2026-09-28 the live machine command was already
`gunicorn … --workers 4 --threads 8 --timeout 120`. A plain
`fly machines restart` wedged `/health` again (curl exit 28, about 90s).
Re-applying that same command with `fly machines update` (fresh launch)
restored `/health` 200.

Restart binds `:8080` before workers finish `create_app()`. Poll clients
re-attach into that listen queue and the workers then spend their threads
on `/state`. A fresh launch or an image deploy cuts traffic over after
the process is serving.

Recovery under live poll load:

- Image deploy (a push to `production` runs tests and the load smoke, then Shawn approves Deploy to Fly once and that job runs `flyctl deploy`), or `fly machines update` on the one machine.
- Do not use `fly machines restart` while student and staff polls are attached.

The image also refuses connections past backlog 64 (gunicorn's default
queue is 2048) and, for 8 seconds after each worker loads, answers
`/state` with retry JSON. `/health` is served during that window. That
does not make a soft restart the recovery path. The listen socket is
still open while `create_app()` runs.

**Cloudflare:** keep the `alc` CNAME **DNS only** (grey cloud). Orange-cloud proxying
often rejects or truncates very large request bodies.

If something still returns HTTP 413, it is not an LLOVES size cap — check Cloudflare
proxy mode, idle timeout on a stalled upload, or volume free space.

## Deploy swap: proxy waits for `/health` (MCK-188)

`[[http_service.checks]]` is a Fly **service** check: `GET /health` on the
machine's private port 8080. The proxy does not send public traffic to that
machine until the check returns 200. v219 routed as soon as the VM was up,
and gunicorn was not listening yet (`instance refused connection`).

This does not add a machine, a larger VM, or a top-level `[checks]` block
(those do not steer the proxy). It is not `http_service.machine_checks`
(those run an extra ephemeral machine and can stop a deploy). `[[vm]]` stays
one shared-cpu-1x / 1 GB machine, `min_machines_running` stays 1, and
`lloves_data` still mounts on that one machine. `grace_period` is 10s, `timeout` is 5s, and
`interval` is 5s (see `serve_capacity.FLY_HEALTH_CHECK_*`). There is no TCP
check: the listen socket opens before workers finish `create_app()`.

On SIGTERM, an open LiveNewsWire stream ends on the next tail poll instead
of holding its thread for the full 25 s. The quiet-class hold stays 25 s.
That is what kept the v219 drain at 21 s; a shorter drain releases the
volume sooner. The new machine still gets no traffic until `/health` is 200.

## Sentry

Org `mckenzian`. Projects: `lloves-lms` (Flask) and `lloves-live` (browser). DSNs stay in the environment. The repo has no DSN strings.

| Variable | Role |
|----------|------|
| `SENTRY_DSN` | Flask / gunicorn. Leave unset and the process boots with no Sentry client. |
| `SENTRY_DSN_LIVE` | Public browser key for Run Live Class and the student portal. The server injects it as a meta tag. Leave unset and those pages do not load the browser SDK. |
| `GH_SHA` | Release tag. `.github/workflows/deploy.yml` passes the commit as Docker `--build-arg GH_SHA`. |
| `FLASK_ENV` | Environment tag. Fly sets `production`. Unset local runs tag `development`. |
| `SENTRY_ENVIRONMENT` | Optional override. Use it for a tip smoke so you do not have to set `FLASK_ENV=production` (that flag refuses `LOCAL_DEV_LOGIN`). |
| `SENTRY_RELEASE` | Optional override when `GH_SHA` is empty. |
| `SENTRY_LIVE_TRACES_SAMPLE_RATE` | MCK-522. Rate from 0 to 1 for live-class transactions (student `/state`, submit, live question images, teacher publish and other live writes) and for the browser `live.client.*` timing spans. Unset or blank keeps 0.05. Needs a worker restart to change. Set it for one class, then unset it. |

Fly secrets, after Shawn's GO (this tip does not deploy):

```bash
fly secrets set SENTRY_DSN='…' SENTRY_DSN_LIVE='…' --app lloves-lms
```

Paste each DSN at the prompt. The next approved deploy from `production` ships the SDK (tests and the load smoke run, then Shawn approves Deploy to Fly once and that job runs `flyctl deploy`). Events appear once those secrets exist on the machine.

### Tip smoke on :8787

```bash
read -r SENTRY_DSN
read -r SENTRY_DSN_LIVE
export SENTRY_DSN SENTRY_DSN_LIVE
export SENTRY_ENVIRONMENT=tip
export GH_SHA="$(git rev-parse HEAD)"
export LOCAL_DEV_LOGIN=1
python3 lms/app.py
```

Flask event, same environment, second shell:

```bash
python3 -c "
import sys
sys.path.insert(0, 'lms')
from sentry_wire import init_flask_sentry
import sentry_sdk
assert init_flask_sentry(), 'SENTRY_DSN missing'
try:
    raise RuntimeError('lloves-lms tip smoke MCK-8')
except RuntimeError:
    sentry_sdk.capture_exception()
sentry_sdk.flush(timeout=10)
print('flask event flushed')
"
```

Browser: sign in with the offline picker, open Run Live Class or the student home, then in the console:

```js
throw new Error('lloves-live tip smoke MCK-8')
```

Confirm `lloves-lms` and `lloves-live` show those messages, environment `tip`, and release equal to `GH_SHA` when it is set.

Busy, 503, reconnect, and heartbeat failures stay on the soft strip. They are not fatal Sentry events. A script exception while the page is up still reports, including when the message mentions 500, unavailable, or busy. Traces sample at 5% (`SENTRY_LIVE_TRACES_SAMPLE_RATE` changes the live-class share). `/health` and `/api/student/heartbeat` are not sampled. Student `/api/student/state` and staff `/api/live-sessions/<id>/state` sample at the live rate. Request bodies and local variables are not sent.

### Server ingest check (MCK-527)

The privacy scrub once rewrote `timestamp`, `trace_id`, `span_id` and `event_id`, so Relay rejected server transactions (`invalid_transaction`) and the SDK counted the HTTP 400 on a mangled envelope id as `network_error`. After any change to `sentry_wire.py` scrubbing, or on the first deploy that touches it, confirm the wire is clean in Sentry: project `lloves-lms`, dataset spans, `find_dropped_events` outcome `invalid` should be 0 and `network_error` near 0, and a search for `transaction:student_state` returns rows (set `SENTRY_LIVE_TRACES_SAMPLE_RATE=0.25` for one class, or hit `/api/student/state` a few dozen times as a joined test seat). `lms/test_sentry_ingest_mck527.py` pins the envelope shape and, when `sentry-relay` is installed (`pip install sentry-relay`), runs Relay's own normalizer.

### Live-class timing (MCK-522)

Measurement only. It answers "where does the time go between a teacher publish and the question on a phone". No caching, prefetch, or payload change rides with it. The only additions to a payload are `server_ms` (server clock, on every student `/state` reply), `published_ms` on the publish postcard and on each active item, and `tally_at_ms` on a thin results patch. All are bare numbers.

Server spans (project `lloves-lms`, transactions below, spans named `live.*`):

| Transaction | Spans | Attributes on the transaction |
|-------------|-------|-------------------------------|
| `student_state` | `live.state.auth`, `live.state.unchanged_check`, `live.state.tally_stamp`, `live.state.tally_patch`, `live.state.stamp`, `live.state.build` (with `.base`, `.card`, `.media_teacher`, `.shared`, `.shared_merge`, `.boards`, `.engagement`), `live.state.serialize` | `state.kind` (`full`, `unchanged`, `patch`), `state.bytes`, `state.active_items` |
| `api_publish_live_item` | `live.publish.write`, `live.publish.card`, `live.publish.emit`, `live.publish.respond` | `publish.write_ms`, `publish.card_ms`, `publish.has_card` |
| `api_student_live_prompt_response` | `live.submit.facing`, `live.submit.write`, `live.submit.tally`, `live.submit.emit` | `submit.path`, `submit.replay` |
| `serve_live_question_image` | `live.image.access`, `live.image.send` | `image.status`, `image.bytes`, `image.slide_page` |
| `api_live_session_teacher_state` | none new (already traced) | |

Browser spans (project `lloves-live`, segment names `live.client.*`, op `live.client`):

| Span | Attributes |
|------|------------|
| `live.client.publish_to_paint` | `text_ms`, `ready_ms` (absent on timeout), `via`, `images`, `images_loaded`, `timed_out`, `live.qid`, `kind`, `skew_ms`, `skew_rtt_ms`, `skew_known` |
| `live.client.close_to_paint` | `live.qid`, `via`, `paint_ms` |
| `live.client.minimize_to_paint` | `live.qid`, `via`, `paint_ms` |
| `live.client.tally_update` | `update_ms`, `resolution_s` |
| `live.client.submit_to_paint` | `rtt_ms`, `paint_ms`, `action`, `submit_status` |
| `live.client.portal_probe` | `probe.sdk`, `probe.dsn`, `probe.sample`, `probe.sample_known`, optional `skip_*` publish-skip counts |

Clock skew: each `/state` reply gives the phone one offset sample (`server_ms` minus the midpoint of send and receive). The smallest-round-trip sample wins and maps the server publish stamp onto the phone's clock. `skew_rtt_ms` is the error bar on that sample.

After deploy (MCK-571): in Sentry project `lloves-live`, **Stats → Outcomes** should show near-zero `discarded` / `invalid` for browser transactions, and Explore → Spans on `live.client.publish_to_paint` should show non-empty `text_ms`, `ready_ms`, and `live.qid`. `live.client.portal_probe` confirms `probe.sdk` / `probe.dsn` when phones send no other live spans.

Privacy: spans hold whole milliseconds, counts, fixed labels, and the lifecycle item id. No student name, join code, PIN, catch-up code, answer, or question text.

Run a measured class: `fly secrets set SENTRY_LIVE_TRACES_SAMPLE_RATE=0.25 --app lloves-lms` before class (this restarts the machine, so not mid-class), then `fly secrets unset SENTRY_LIVE_TRACES_SAMPLE_RATE --app lloves-lms` after. Volume, 30 students, 75 minutes, 20 published questions every student answers, every phone on the news stream (20 s fallback poll, heartbeats excluded): about 9,200 live requests, so about 460 server transactions at 0.05 and about 2,300 at 0.25 (about 2,000 of them `/state`), plus up to about 450 browser `live.client.*` spans at 0.25. Each phone that loses its stream polls every 4 s instead, which adds about 1,100 requests per phone.

### Logs (MCK-135)

`enable_logs` is on. Python WARNING and above are Sentry Logs. INFO is not, so the per-poll `live /state` line never leaves the machine. MCK-183 teacher action lines and throttled student step-rejection warnings still send. `before_send` and `before_send_log` scrub before send: join codes, catch-up codes, PINs, student names, and email addresses. A scrub failure drops the event.

Expected volume, one teacher: **about 1,000 lines in a healthy month; under 15,000 in a noisy week** (the step-rejection cap is 120 lines a minute for one 75-minute period). Confirm the org log quota in Sentry → Settings → Subscription before relying on this. The vendored browser SDK is 11.1.0 and has no `enableLogs`; WARNING and above are the server logs. Browser errors still use `SENTRY_DSN_LIVE`.

Artifact busy / 503 paths keep a local traceback and emit at most one WARNING a minute (`live busy shed action=… count=…`). They are not one Sentry issue per student.

### New-issue alert

Config, not a Fly secret: [`lms/ops/sentry_new_issue_alert.json`](ops/sentry_new_issue_alert.json).

In Sentry, for **both** `lloves-lms` and `lloves-live`:

1. Alerts → Create Alert → Issues.
2. When: **A new issue is created** (`FirstSeenEventCondition`).
3. Then: notify the Slack channel Shawn reads. The Slack integration has to be installed on the org first. The JSON file leaves `workspace` and `channel` as `CONFIGURE_IN_SENTRY` on purpose.
4. Save. A deliberate `capture_exception` on tip (the smoke above) should post once when the issue is first seen.

No `SENTRY_AUTH_TOKEN` is required on the Fly app. An API token is only needed if someone applies that JSON with the Sentry API instead of the form.
