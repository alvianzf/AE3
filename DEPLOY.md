# Clinic — deployment

**Live at https://functionalhealthcollab.com**, origin `179.198.198.186`,
**not** behind Cloudflare — DNS (`ns3`/`ns4.gkg.net`) points straight at the
origin, and NGINX terminates TLS directly with a real Let's Encrypt cert
(certbot, auto-renewing). The previous domain, `telehealth.devshorepartners.id`
(Cloudflare-proxied), was retired 2026-09-11 — see "How TLS ended up
arranged" below for why that one needed the Cloudflare-specific setup this
domain doesn't.

## Automatic deploy (current)

**Pushing to `main` deploys automatically** via
[`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) — GitHub
Actions builds the SvelteKit frontend, `rsync`s `app/` and the build output
to the server, reinstalls Python deps, and gracefully reloads
`clinic.service` (see "Zero-downtime reload" below), gated
behind a `check` job (Python syntax check + `npm run check`) that must pass
first. Auth is a dedicated ed25519 deploy key (repo secret
`DEPLOY_SSH_KEY`, restricted to no-pty/no-forwarding), not a password.
Everything below this section describes what that workflow automates —
kept for manual/emergency use and for understanding what's actually
happening on the server, not the normal path anymore.

## TLS today (functionalhealthcollab.com)

No Cloudflare in front of this domain — DNS points straight at the origin,
so the HTTP-01 challenge certbot uses reaches it directly with none of the
grey-cloud/DNS-01 workarounds the old domain needed (see "How TLS ended up
arranged" below, kept for history/if this domain ever moves behind a proxy).

- `certbot --nginx -d functionalhealthcollab.com -d www.functionalhealthcollab.com`
  — real Let's Encrypt cert at `/etc/letsencrypt/live/functionalhealthcollab.com/`,
  auto-renewing (certbot's own systemd timer, nothing this app manages).
- NGINX's `sites-available/clinic` has an explicit `default_server` catch-all
  on both 80 and 443 (`server_name _; return 444;`) — without it, any Host
  header that reaches this origin falls through to the first server block
  and gets served the app under any hostname, which is exactly how the
  retired `telehealth.devshorepartners.id` kept working after being pulled
  from `server_name` until this catch-all was added.
- `www` and apex both resolve and are both in the cert's SAN + nginx's
  `server_name` — certbot's `--redirect` flag also added the plain-HTTP →
  HTTPS 301 blocks.

## How TLS ended up arranged (historical — telehealth.devshorepartners.id, retired)

The plan was Cloudflare-Flexible (edge TLS, plain HTTP to the origin), but the
zone's SSL/TLS mode is **Full**, so Cloudflare connects to the origin on **443**,
not 80. With nothing listening there the site returned **Cloudflare 521 — web
server is down**, and the nginx access log confirmed it: not a single request from
a Cloudflare IP ever arrived on port 80.

Fixed by giving the origin its own TLS listener:

- NGINX serves **both** 80 and 443, so Flexible and Full both work.
- 443 uses a **self-signed** certificate at `/etc/nginx/origin-tls/` (10-year).
  Cloudflare's *Full* mode accepts it — it encrypts the hop without verifying the
  chain. **Full (strict)** would reject it.
- Net effect: browser↔Cloudflare and Cloudflare↔origin are both encrypted, which
  is better than the Flexible plan, and `COOKIE_SECURE=true` is now set.

To move to Full (strict), replace that certificate with a Cloudflare Origin CA
cert (Dashboard → SSL/TLS → Origin Server) or a real one, keeping the same paths:

```
/etc/nginx/origin-tls/origin.crt
/etc/nginx/origin-tls/origin.key
sudo nginx -t && sudo systemctl reload nginx
```

`certbot --nginx -d telehealth.devshorepartners.id` is the other route, but the
HTTP-01 challenge has to reach the origin through the proxy — grey-cloud the
record for the duration, or use DNS-01 with a Cloudflare API token.

## Cloudflare and API clients

Cloudflare's browser-integrity check answers **error 1010** to requests with an
unrecognised user agent, which is why `verify.py` sets an explicit `User-Agent`.
Anything else scripted against this host needs to do the same.

## Access

**v2 replaces the shared passphrase with real accounts** — see
`app/auth.py` and [`specs/v2/10-security.md`](specs/v2/10-security.md). Three
roles (admin, practitioner, client), each with their own login at
`/static/public/login.html`. `app/gate.py`'s passphrase (`DevshorePartners2026`)
no longer gates anything once v2 is deployed.

- `/api/health` is still deliberately left open so a monitor can check the
  service without a session. Every other route requires the matching
  `require_*` dependency.
- The **first admin account** only exists if `ADMIN_BOOTSTRAP_EMAIL` /
  `ADMIN_BOOTSTRAP_PASSWORD` were set in `.env` *before* the app's first boot
  after this deploy — see "Updating to v2" below. There is no other way to
  create the first admin.

## What runs where

| Piece | Detail |
|---|---|
| App | `/opt/clinic`, venv at `/opt/clinic/.venv`, systemd unit `clinic` |
| App server | gunicorn (1 `uvicorn.workers.UvicornWorker`) on `127.0.0.1:8000`, `MemoryMax=2G`, forwards background jobs to `CLINIC_WORKER_URL` — see "Zero-downtime reload" below |
| Worker | `clinic-worker.service` (`uvicorn app.worker:app` on `127.0.0.1:8001`, `MemoryMax=3G`) — runs `ingestion_queue` & `link_crawler` isolated from live web traffic |
| Go Crawler | `clinic-crawler.service` (`/opt/clinic/bin/clinic-crawler` on `127.0.0.1:8002`, `MemoryMax=256M`) — streams reference PDFs & HTML→TXT to disk |
| Rust ONNX | `clinic-onnx.service` (`/opt/clinic/bin/clinic-onnx` on `127.0.0.1:8003`, `MemoryMax=512M`) — serves `/rerank` & `/embed` without PyTorch in Python workers |
| NGINX | `/etc/nginx/sites-available/clinic` (80 + 443, plus a `default_server` catch-all — see "TLS today" above), shared body in `snippets/clinic-proxy.conf` |
| Origin TLS | real Let's Encrypt cert (certbot), `/etc/letsencrypt/live/functionalhealthcollab.com/` — the old self-signed one at `/etc/nginx/origin-tls/` is no longer referenced by any server block, left on disk unused |
| Real client IP | `/etc/nginx/conf.d/cloudflare-realip.conf` still exists but is now vestigial — nothing is Cloudflare-proxied anymore, so it never matches |
| Neo4j | localhost only, heap 512m / pagecache 256m (`/etc/neo4j/neo4j.conf`) — **needs the APOC plugin** (specs/v5): `POST /api/consolidate`'s entity-merge tool (`app/graph/store.py`'s `merge_entities()`) calls `apoc.merge.relationship`, which doesn't exist on stock Neo4j. Install via `apt-get install neo4j-plugin-apoc` (or drop `apoc.jar` into Neo4j's `plugins/` dir per the version in use) and add `dbms.security.procedures.unrestricted=apoc.*` to `neo4j.conf`, then restart. Without it, ingestion/retrieval/the admin Library work fine — only the "Consolidate" dedup action fails, loudly (`Unknown function 'apoc.merge.relationship'`), not silently |
| Postgres | localhost only, role `postgres`, database `clinic` — core store (`public` schema) + one schema per Pro practitioner's vault (`vault_<id>`). Replaces the old per-file SQLite stores (specs/v6) |
| Original files | `/opt/clinic/data/originals/` — one file per source, named by source id |
| Secrets | `/opt/clinic/.env`, mode 600 — Anthropic key, Neo4j password, session secret |

All three services are `enabled`, so they come back after a reboot. Verified: the
app waits for Neo4j's bolt port on cold boot instead of crash-looping, and is
healthy roughly 95 seconds after `reboot` (most of that is the JVM starting).

### Four NGINX settings this app depends on

Easy to lose in a rewrite and each breaks a core feature silently:

- `client_max_body_size 25m` — the 1 MB default rejects real PDF sources.
  Uploads up to 200 MB are supported without raising this: `app/uploads.py`
  + `web/src/lib/chunkedUpload.ts` split a large file into 4 MiB chunks, so
  no single request needs a body anywhere near 25m.
- `proxy_read_timeout 300s` — a consult runs the Answer Engine through several
  traversal hops, then the Reasoner, then optionally the Checker; the 60
  second default cuts it off mid-answer.
- `proxy_buffering off` — **without this, `/api/me/consult`'s SSE stream is
  silently broken**, not just slow. NGINX's default (`on`) buffers the
  *entire* upstream response before forwarding anything downstream, so no
  event reaches the client until the whole multi-hop consult finishes —
  and since that can legitimately take 100+ seconds, Cloudflare's own edge
  timeout fires first (`524`) with the practitioner seeing nothing at all,
  not even a slow answer. Found live 2026-09-11: the backend was correctly
  streaming per-hop progress the whole time; NGINX just never passed any
  of it through. Every other route here is a normal request/response, so
  turning buffering off doesn't cost anything elsewhere.
- `client_body_timeout` (nginx default: 60s) — chunk size (4 MiB) was picked
  to stay well under this even on a slow connection; if `CHUNK_BYTES` in
  `chunkedUpload.ts` is ever raised, raise this alongside it or a chunk
  upload from a slow connection will time out server-side.

### Systemd `MemoryMax` & Swap

With the split architecture, `clinic.service`'s `MemoryMax` is **2G**
(1 async web worker, no PyTorch), `clinic-worker.service` is **3G**
(ingestion, OCR, Chromium), `clinic-crawler.service` is **256M**, and
`clinic-onnx.service` is **512M**, backed by a **4 GiB `/swapfile`** on SSD
as a safety buffer. (Previously, a single monolith `clinic.service` required
**6G** to survive concurrent PDF/PyTorch spikes.)
4G, 2026-11-03 — see "Second raise" below), not the original 500M.
**Without headroom here, the app can OOM-kill itself outright**, not
just fail one request — found live, 2026-09-14, repeatedly, against
production, via the cause below; found live again, 2026-11-03, via a
second, unrelated cause.

**Second raise, 2026-11-03**: a real ingest of a large PDF (425 pages,
513 passages — "The Hormone Cure") OOM-killed the whole service at 4G.
Root cause is `EMBEDDER_FORCE_LOCAL` (`app/clients/local_embedder.py`,
the emergency CPU-local embedder fallback from a Nebius billing outage
the same day — see "Emergency fallback" section below) being left on:
a resident `sentence-transformers` model in the same process, on top of
a large ingest's own Reader/embed/8-way-concurrent-graph-extraction
memory footprint, pushed past 4G. **This is a standing risk as long as
`EMBEDDER_FORCE_LOCAL=true`** (i.e., as long as Nebius billing stays
unresolved) — 6G was picked from `free -h`'s real headroom at the time
(7.7G total, ~5.8G available), not derived from a worst-case ingest
size; a larger document than this one could still OOM at 6G. The
durable fix is restoring Nebius billing and turning `EMBEDDER_FORCE_LOCAL`
back off, not an ever-higher ceiling.

Added 2026-12-02, same shape of cost but not conditional: a cross-encoder
model (`app/retrieval/fusion.py`, retrieval's pre-filter — see
`specs/retrieval-and-consult.md`) is a second resident model, same ~22M-
param size class as `local_embedder.py`'s, but it loads on first real
retrieval call regardless of `EMBEDDER_FORCE_LOCAL` and stays resident
from then on. Small relative to the 6G headroom here, not a repeat of
this incident — noted so a future memory investigation knows it's there.

**Not tracked in this repo or the
deploy workflow** — `/etc/systemd/system/clinic.service` is server-side
config, edited directly and not synced by CI; a fresh server needs this
set manually (`systemctl edit` or edit the unit file directly, then
`daemon-reload` + `restart`).

Original 2026-09-14 cause, below — two distinct issues, both fixed in
code, but the memory ceiling itself stayed raised for them too:
1. HHEM's first-ever model download (via HuggingFace's `xet` chunked
   transfer) prefetches multi-hundred-MB blocks into memory before
   writing to disk — a one-time cold-start cost. Not a problem once the
   model is cached on disk (`/opt/clinic/.cache/huggingface/`, ~420 MB),
   but the *very first* consult with checking enabled on a brand new
   deploy target will pay it.
2. `checker.check()` used to batch *every* (evidence, answer-sentence)
   pair into one `model.predict()` call, with no cap on individual text
   length or total batch size — a real consult's ~10 evidence chunks (at
   `config.py`'s `chunk_size=1200` chars) times a longer answer's
   sentence count routinely built 100+ pairs per call, each potentially
   600-700+ tokens against HHEM's real 512-token limit, and the model's
   `trust_remote_code=True` forward pass doesn't truncate gracefully —
   it costs multiple GB instead of erroring. Fixed in code (per-text
   truncation + fixed-size sub-batching, both in `checker.py`), verified
   live at 1.3-1.6 GB peak even under a deliberately larger-than-real
   stress test — but the fix means "stays comfortably under 4G," not
   "would be fine at 500M," so the raised ceiling is still load-bearing,
   not a temporary workaround to revert.

### Zero-downtime reload (gunicorn)

Every deploy used to run `systemctl restart clinic` — a hard restart:
the listening socket closes, NGINX gets connection-refused for however
long the old process takes to exit, and any in-flight request (a slow
Reader/consult call included) is killed outright, not just delayed.
Real incident, not hypothetical: a user's ingest attempt landed a 502
mid-deploy, twice, the same day (2026-09-18) — the second time, the old
uvicorn process took over 90 seconds to shut down (systemd's
`stop-sigterm` timed out and SIGKILLed it), a window where every
request against the app failed.

Fixed by switching the app server from bare `uvicorn` to
**gunicorn running one `uvicorn.workers.UvicornWorker`**
(`/etc/systemd/system/clinic.service`):

```
ExecStart=/opt/clinic/.venv/bin/gunicorn app.main:app --worker-class uvicorn.workers.UvicornWorker --workers 1 --bind 127.0.0.1:8000 --forwarded-allow-ips=127.0.0.1 --timeout 1800 --graceful-timeout 1800
ExecReload=/bin/kill -s HUP $MAINPID
```

`SIGHUP` to gunicorn's master makes it boot a *new* worker on the
**same already-open listening socket** before gracefully draining and
killing the old one — NGINX's single upstream connection never sees a
refusal, because something is always listening on `127.0.0.1:8000`
throughout. The deploy workflow sends this signal via a plain `kill -HUP
$(systemctl show -p MainPID --value clinic)`, not `systemctl reload` /
`reload-or-restart` — those failed with "Interactive authentication
required" specifically from GitHub Actions' SSH context (reproducible
every time, even though the identical command succeeds manually over
SSH as the same root user, and plain `systemctl restart` has always
worked fine for this same deploy key — some polkit rule evidently
differs between the `ReloadOrRestartUnit`/`RestartUnit` D-Bus methods).
Sending the signal directly needs no D-Bus/polkit involvement at all.

`--graceful-timeout 1800` (30 minutes) gives the old worker real room to
finish in-flight work before a reload force-kills it — raised from an
initial 180s once staged-document ingestion became a backgrounded job
(see `specs/` for that change): a large document's Reader/embed/graph-
extraction/write chain now runs in a `BackgroundTasks` thread *after*
the HTTP response has already gone out, so it's invisible to the normal
in-flight-request draining a short graceful-timeout was originally sized
for — a deploy landing mid-ingest used to have a real chance of killing
that thread outright with no bound. `--timeout 1800` (gunicorn's
worker-silent-timeout) is raised to match for the same reason, though
it's largely moot for an async `UvicornWorker` (its event loop keeps
heartbeating independently of how long any single request takes). A
worker killed mid-job despite this margin still can't get worse than a
stuck job row — `app/main.py`'s boot sequence marks any `ingestion_jobs`
row still `'running'` at startup as a clear, retryable error, so nothing
is ever silently lost, only (rarely) interrupted and reported as such.

Steady-state resource usage is unchanged from bare uvicorn — one worker
process, not a worker pool — a reload briefly runs two processes only
for the few seconds of the old-to-new handoff.

**Verified live** (2026-09-18): 400 concurrent requests against
`/api/health` while triggering a real `SIGHUP` mid-stream — 400/400
returned 200, master PID unchanged, worker PID cleanly replaced.

### The scraper's headless-browser fallback (Playwright)

`app/scraper.py`'s URL-ingest path falls back to a real headless
Chromium (via Playwright) when a plain HTTP fetch gets bot-blocked
(Cloudflare-style challenges return 401/403/429 to a plain client but
pass a real browser executing JS) or when a page returns 200 with no
visible text (a JS-only SPA — plain HTTP never executes anything).
`pip install -r requirements.txt` (already part of every deploy)
installs the `playwright` Python package, but **not** the actual
browser binary — that's a separate, one-time step, deliberately left
out of the automated deploy workflow so it doesn't add apt/download
overhead to every single push:

```bash
sudo -u clinic -H /opt/clinic/.venv/bin/playwright install chromium
playwright install-deps chromium   # as root — installs system libs (fonts, libnss3, etc.)
```

Chromium only (not Firefox/WebKit too) to keep this to ~300MB, not
Playwright's full ~1GB three-browser default. Re-run this manually
whenever the pinned `playwright` version in `requirements.txt`
changes — the browser binary is version-tied to the Python package,
and a mismatch fails at request time, not at deploy time.

## Postgres (specs/v6 — replaces the old per-file SQLite stores)

**One-time setup on the server**, alongside the existing Neo4j install:

```bash
sudo apt-get install -y postgresql
sudo -u postgres psql -c "ALTER ROLE postgres WITH PASSWORD '<a real generated password>';"
sudo -u postgres createdb -O postgres clinic
```

Add to `/opt/clinic/.env` (alongside the existing Neo4j/Nebius vars):

```
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
POSTGRES_USER=postgres
POSTGRES_PASSWORD=<the password set above>
POSTGRES_DATABASE=clinic
```

`app/core_store.py`'s `ensure_schema()` and each practitioner's
`app/vault.py`'s `ensure_schema()` create their own tables/schemas on
boot — no separate `CREATE TABLE` step needed beyond the database itself
existing.

**Migrating existing data** (only relevant the first time this cutover
ships to a server that already has `data/core.db` / `data/vaults/*.db`
from before this change):

```bash
cd /opt/clinic
.venv/bin/python scripts/migrate_sqlite_to_postgres.py --dry-run   # see counts first
.venv/bin/python scripts/migrate_sqlite_to_postgres.py             # then actually copy
```

Idempotent (every insert is `ON CONFLICT DO NOTHING`) — safe to re-run if
it's interrupted partway. The old SQLite files are left in place, not
deleted, after a successful migration; remove them manually once the new
data's been spot-checked.

**Isolation note, worth stating plainly since it's a real security
property**: the old design kept each practitioner's clinical data in a
physically separate SQLite file specifically so one practitioner's data
could never leak into a query scoped to another (specs/v1/07-security.md,
"the leak that was found"). This migration preserves that guarantee via
a separate Postgres **schema** per practitioner rather than a separate
**file** — a query against `vault_connection(practitioner_id)` has its
`search_path` set to exactly that practitioner's schema and nothing
enforces cross-schema queries at the app layer, but this is a *weaker*
boundary than separate files/processes: a bug that runs raw SQL with an
attacker-controlled schema-qualifier, or a Postgres-level privilege
misconfiguration, could cross the boundary in a way a wrong file path
couldn't. Worth a real security review before this handles actual patient
data in production, not assumed equivalent to the old guarantee by default.

## Memory

1.9 GB total, and Neo4j's JVM is the bulk of it. Steady state leaves roughly
500–700 MB available. It works, but there is no headroom for a second JVM or a
large concurrent load — if the box starts swapping, the first thing to check is
Neo4j's heap.

## Updating (v1, still applies to the library pipeline)

**Historical record of the v1→v2 cutover — the connection details below
(`ubuntu@43.156.136.92`) are stale, same as this doc's old origin IP
above. Pushing to `main` deploys automatically now; use these manually
only if that pipeline is down, and connect with the current host/user
(`root@179.198.198.186`, or better, the `DEPLOY_SSH_KEY` deploy key) —
not what's written here.**

```bash
# from the project root
scp app/*.py ubuntu@43.156.136.92:/opt/clinic/app/
scp static/* ubuntu@43.156.136.92:/opt/clinic/static/
ssh ubuntu@43.156.136.92 'sudo systemctl restart clinic'
```

`verify.py`'s grounding/citation/grade-threshold checks are unaffected by v2 —
the library pipeline (`app/knowledge.py`, `app/llm.py`'s Reader/Indexer/
Librarian/Specialist/Checker) is unchanged. What v1's `verify.py` can no
longer do post-v2 is drive it through `/api/patients` and `/api/consult` — those
routes are retired; `verify_v2.py` exercises the same guarantees through
`/api/me/consult` instead (see its "carried forward" section), alongside the
nine v2-specific checks.

## Updating to v2

This is a **breaking cutover**, not an incremental update: the shared
passphrase stops working, `/api/patients` and `/api/consult` are gone, and
v1's SPA "practitioner" tab (patient/consult) at `/` will 404 once deployed
— the admin/library tab still works, now behind real login.

```bash
# 1. One-time, BEFORE the first restart — add to /opt/clinic/.env:
#    ADMIN_BOOTSTRAP_EMAIL=<your admin email>
#    ADMIN_BOOTSTRAP_PASSWORD=<a real password — remove this line after first login>
#    VAULT_ENCRYPTION_KEY=<python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())">
#    PUBLIC_BASE_URL=https://telehealth.devshorepartners.id
#    (Stripe / wearable OAuth vars only if turning those on now — see
#    specs/v2/11-operations.md's config table)

# 2. From the project root:
scp requirements.txt ubuntu@43.156.136.92:/opt/clinic/requirements.txt
ssh ubuntu@43.156.136.92 'sudo -u clinic /opt/clinic/.venv/bin/pip install -r /opt/clinic/requirements.txt'
scp app/*.py ubuntu@43.156.136.92:/opt/clinic/app/
scp -r static/public static/practitioner static/client static/shared.js \
    ubuntu@43.156.136.92:/opt/clinic/static/
ssh ubuntu@43.156.136.92 'sudo systemctl restart clinic'

# 3. Verify
CLINIC_URL=https://telehealth.devshorepartners.id \
ADMIN_BOOTSTRAP_EMAIL=<same as above> ADMIN_BOOTSTRAP_PASSWORD=<same as above> \
ANTHROPIC_API_KEY=<a real key> .venv/bin/python verify_v2.py
```

`/opt/clinic/data/patients.db` (v1's patient data) is orphaned by this
cutover — nothing in v2 reads it, and nothing deletes it either; it's left in
place.

## Logs

```bash
sudo journalctl -u clinic -f          # app
sudo tail -f /var/log/nginx/clinic.error.log
sudo journalctl -u neo4j -n 50
```

## Not production-ready

Deliberately, for a PoC demo: no user accounts, no TLS on the origin, no
backups, no rate limiting, and no separation between the demo's patient data and
anything real. Do not put actual patient information into it.
