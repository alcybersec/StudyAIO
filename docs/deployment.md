# StudyAIO — Deployment Guide

## Quick Start (Self-Hosted)

The fastest path to a production deployment on your own server.

### Prerequisites

- Linux server (Ubuntu 22.04+ recommended)
- Docker Engine 24+ and Docker Compose v2
- For multi-user access: a domain and your own TLS reverse proxy in front of
  `127.0.0.1:3001` (the stack does not terminate TLS itself)

### One-Command Setup

```bash
git clone https://github.com/alcybersec/StudyAIO.git
cd StudyAIO
bash scripts/setup-selfhosted.sh
```

The interactive script will:
1. Check prerequisites
2. Prompt for domain, email, and passwords
3. Generate `.env` with secure defaults
4. Build and start all services
5. Run database migrations
6. Optionally seed data

Your instance will be available at `http://127.0.0.1:3001` on the server.

### Network exposure (M35-W1-03)

`docker-compose.selfhosted.yml` publishes **only the UI**, and only on
`${BIND_HOST:-127.0.0.1}:${UI_PORT:-3001}`. The API publishes no host port; the
UI proxies `/api` to it over the compose network. Single-user mode has no login,
so every caller is the admin; before this change the stack published the UI and
API on every interface, so anyone on the network had admin access (RL-01).

**Upgrading:** after `up -d`, `http://<host>:3001` from another machine and
direct `http://<host>:8000` (including `/health` and `/metrics`) stop answering.
Check health with `docker compose ... ps` instead.

**LAN access, on purpose:** set `BIND_HOST=0.0.0.0` (or one LAN IP) in `.env`
and run `up -d` again, behind your own firewall. With `SINGLE_USER_MODE=true` a
non-loopback `BIND_HOST` also needs `I_UNDERSTAND_NO_AUTH=true`, or the API
refuses to start. `UI_PORT` changes the port.

### Manual Setup

If you prefer manual configuration:

```bash
# 1. Copy and edit environment
cp .env.example .env
# Edit .env with your values (domain, passwords, JWT secret)

# 2. Create data directories
mkdir -p data/uploads data/extractions data/summaries backups

# 3. Build and start
docker compose -f docker-compose.yml -f docker-compose.selfhosted.yml build
docker compose -f docker-compose.yml -f docker-compose.selfhosted.yml up -d

# 4. Run migrations
docker compose exec api alembic upgrade head

# 5. Verify: api and ui report "healthy" (the api has no host port here)
docker compose -f docker-compose.yml -f docker-compose.selfhosted.yml ps
```

---

## AWS Cloud Deployment

### Option A: Terraform (ECS Fargate)

Full managed infrastructure: VPC, ECS Fargate, RDS PostgreSQL, ElastiCache Redis, S3, ALB with TLS.

```bash
cd infra/cloud/aws

# 1. Configure
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars

# 2. Initialize and plan
terraform init
terraform plan

# 3. Apply
terraform apply

# 4. Run migrations (one-time)
# SSH into a bastion or use ECS exec:
aws ecs execute-command --cluster studyaio-prod-cluster \
  --task <task-id> --container api \
  --interactive --command "alembic upgrade head"
```

**Resources created:**
- VPC with public/private subnets across 2 AZs
- NAT Gateway for private subnet egress
- RDS PostgreSQL 16 (encrypted, 7-day backups)
- ElastiCache Redis 7.1
- S3 bucket (versioned, encrypted, private)
- ECS Fargate cluster with API + Worker services
- ALB with HTTP→HTTPS redirect
- CloudWatch log group (30-day retention)
- IAM roles with least-privilege S3 access

### Option B: Single-VM Cloud Compose

For smaller deployments using managed RDS/ElastiCache but running containers on a single VM.

```bash
# 1. Set up your VM (EC2, DigitalOcean, etc.)
# 2. Install Docker
# 3. Copy the cloud compose file
scp infra/cloud/docker-compose.cloud.yml your-server:~/studyaio/docker-compose.yml

# 4. Create .env with external service URLs
cat > .env <<EOF
DOMAIN=studyaio.example.com
ACME_EMAIL=admin@example.com
DATABASE_URL=postgresql+asyncpg://user:pass@your-rds-endpoint:5432/studyaio
DATABASE_URL_SYNC=postgresql://user:pass@your-rds-endpoint:5432/studyaio
REDIS_URL=redis://your-elasticache-endpoint:6379/0
STORAGE_BACKEND=s3
S3_BUCKET=your-bucket
S3_REGION=us-east-1
JWT_SECRET_KEY=$(openssl rand -hex 32)
SELF_HOSTED=false
EOF

# 5. Start
docker compose up -d
```

---

## CI/CD Pipeline

GitLab CI (`.gitlab-ci.yml`) runs five stages — `lint`, `test`, `e2e`, `build`,
`deploy` — on every branch push. Only the last two are deployment-relevant:

1. **Build** — on `main` or a `v*` tag:
   - Builds the API and UI images on the `shell` runner (the only one with a real
     Docker socket)
   - Pushes to the **GitHub** Container Registry (GHCR), not the GitLab registry.
     `docker-compose.prod.yml` pins `ghcr.io/${GHCR_OWNER}/studyaio-{api,ui}` and
     the deploy host logs in to GHCR to pull, so moving CI forges deliberately did
     not move the registry.
   - Tags: the 7-character commit SHA and `latest`

2. **Deploy** (`deploy-selfhosted`) — after build, E2E, `dependency-audit`, `summary-eval` and `secret-scan` all pass (scheduled pipelines never deploy):
   - Sends **only the commit SHA** over SSH. The deploy key on the server is
     command-restricted to `/opt/studyaio/deploy.sh`, which reads it from
     `SSH_ORIGINAL_COMMAND` — CI cannot run an arbitrary command on the host.
   - `deploy.sh` checks free disk, pins the host `.env` to that tag, pulls, starts
     db/redis, runs `alembic upgrade head` in a one-off container from the new api
     image, and only then recreates api/the three Celery workers/beat/ui (one `up -d`, so a
     release that adds a worker service starts it together with the rest). It then
     pings each Celery node by name and fails the deploy if one does not answer.
     A failed migration aborts the deploy with the old containers still running.

   **Migrations must stay additive and backwards-compatible for one release**
   (new nullable/defaulted columns, new tables; no drops, renames or type
   changes in the same release as the code that stops using them). The old
   containers keep serving against the new schema while the migration applies and
   until `up -d` recreates them. A destructive change must be split across two
   releases (stop using, then drop). Origin: R-028, the !34 deploy.

### Updating `deploy.sh`

The canonical copy is **`infra/deploy/deploy.sh`** in this repo. The live file is
`/opt/studyaio/deploy.sh` on the host and is deliberately **untracked** there, so
a deploy's `git checkout --force` cannot rewrite the script that is currently
executing — bash reads a script incrementally, so replacing it mid-run would
execute the tail of the new file against the state of the old one.

That means changes are applied by hand. From a workstation with host access:

```bash
# Stage and syntax-check first, so a broken script never occupies the live name.
ssh "$DEPLOY_USER@$DEPLOY_HOST" \
  'cat > /opt/studyaio/.deploy.sh.new \
   && chmod 755 /opt/studyaio/.deploy.sh.new \
   && bash -n /opt/studyaio/.deploy.sh.new' < infra/deploy/deploy.sh

ssh "$DEPLOY_USER@$DEPLOY_HOST" 'cd /opt/studyaio \
  && cp -a deploy.sh "deploy.sh.bak-$(date -u +%Y%m%dT%H%M%SZ)" \
  && mv -f .deploy.sh.new deploy.sh'
```

**`mv`, not `install` or `cp` onto the live name.** The rename swaps a directory
entry, so a deploy already executing keeps reading the inode it opened and
finishes against the script it started with. Writing over the file in place hands
that running bash the *new* bytes at its current byte offset — the exact
mid-execution rewrite that keeping this file untracked is meant to prevent.

With the rename it is safe to apply at any time, including while a deploy is in
flight; the next deploy picks up the new script. Keep the repo copy and the host
copy in step — a divergence is invisible until a deploy behaves unexpectedly.

### Disk

The deploy refuses to start unless the Docker root has **8 GB free**, because the
api image carries torch, LibreOffice and the baked embedding model, and a pull
needs the compressed layer and its extracted form on disk at once. Below that it
exits 66 with the reclaim commands, rather than dying part-way through
extraction with a containerd error naming a blob digest — which is what a full
disk actually looks like, and it reads like a registry fault.

Post-deploy cleanup keeps the app images (`studyaio-api`, `studyaio-ui`) of the
running release and the previous one (`KEEP_RELEASES`, default 2) and removes
older app tags regardless of age; each api image is several GB, so an age-based
window filled the disk. Images used by any container and non-app images are never
touched; dangling layers are pruned afterwards. Older releases stay re-pullable
from GHCR. Raise `KEEP_RELEASES` in the deploy environment for more local
rollback targets.
   - Holds `resource_group: studyaio-prod`, so two deploys never interleave, and
     is `interruptible: false` so a newer push cannot cancel one midway.
   - Re-checks the ref as a **shell assertion**, not only via `rules:`. A
     `rules:` mismatch *skips* the job, and a skipped job reports the pipeline
     green — which would read as a deploy that succeeded but never ran.

There is **no automated ECS deployment.** The AWS Terraform in `infra/cloud/aws/`
is applied out of band; an ECS rollout is a manual `terraform apply` plus a
service update against a tag CI has already published. (Earlier revisions of this
document and of `PROGRESS.md` M29.4 described an ECS deploy job. It never
existed — the retired `deploy.yml` had only `build-api`, `build-ui` and
`deploy-selfhosted`.)

### Required CI/CD Variables

Set in GitLab → Settings → CI/CD → Variables. Mask every credential; none of
these belong in the repository.

| Variable | Protected | Environment scope | Description |
|----------|-----------|-------------------|-------------|
| `GHCR_OWNER` | yes | `*` | GHCR namespace — also the `docker login` username. Not a secret, so it stays unscoped |
| `GHCR_TOKEN` | yes | `registry` | GitHub PAT with `write:packages`, for pushing images. Only the build jobs (`environment: registry`) receive it |
| `DEPLOY_SSH_KEY` | yes | `production` | File-type variable: private key whose public half is command-restricted to `deploy.sh` on the host |
| `DEPLOY_HOST` | yes | `production` | Deployment target host |
| `DEPLOY_USER` | yes | `production` | SSH user on that host |
| `VITE_SENTRY_DSN` | yes | `registry` | Frontend Sentry DSN. Vite inlines `VITE_*` at **build** time, so this is consumed by `build-ui`, not at runtime. Unset builds a UI with monitoring off. |

A variable scoped to an environment is delivered only to jobs that declare that
environment. After changing scopes, run the manual `credential-scope-probe` job
on main: every name must print `unset`.

> Runners are registered `run_untagged:false`, so every job must carry tags. The
> default tag set targets the Docker-executor runner; the image builds override to
> `[shell]`. A job
> that loses its tags sits pending forever rather than failing.

---

## Storage Configuration

StudyAIO supports two storage backends:

### Local Filesystem (default)

```env
STORAGE_BACKEND=local
DATA_DIR=/app/data
```

Files stored under `data/uploads/`, `data/extractions/`, `data/summaries/`.

#### One-time: re-key existing summary files (issue #92)

Summary files used to be keyed on the course *code*
(`summaries/<CODE>/<CODE>_Week<N>.md`). Course codes are unique only per user,
so on an instance with more than one account two users taking the same course
shared one file — the second pipeline run overwrote the first user's summary.
Keys are `summaries/<course_id>/Week<N>.md` now.

Alembic revision `6b2e9a4c71df` re-keys the `summaries.file_path` column when
you run `alembic upgrade head`. The files themselves are moved by a separate
one-time command, which has to run where the storage is (the API container, or
anywhere with the same `DATA_DIR` / S3 settings):

```bash
# Report what would change
docker compose exec api python scripts/backfill_summary_files.py --dry-run

# Do it
docker compose exec api python scripts/backfill_summary_files.py
```

It writes each new file from the `summaries.content_md` column rather than
moving the old file — where two users collided, the old file holds only one of
them's text — then deletes the old-shape files. It is idempotent, safe to run
before or after the migration, and touches nothing outside `summaries/`. Pass
`--keep-legacy` to leave the old files in place; nothing serves them either way.

> **The `docker compose exec` form above does not work**, for the same reason
> given under the #107 step: repo-root `scripts/` is not in the image and not
> mounted by any compose file. Run it from a host checkout with the app's
> environment (`DATABASE_URL`, `DATA_DIR` / S3 settings), or give it an `app.cli`
> subcommand as `backfill-courseops-keys` has. Tracked separately; left as-is here
> rather than quietly changed, since nobody has needed it yet on an instance with
> colliding course codes.

#### One-time: give existing course documents per-user blobs (issue #107)

Course document keys used to be `courseops/<sha256[:16]>_<name>` —
content-addressed, with **no owner in the key**. Two users who uploaded the same
course handbook wrote to one blob. Nothing was corrupted (the same key means the
same bytes), but account deletion could not remove it: deleting one user's copy
would pull the file out from under another user's live `course_documents` row, so
`courseops/` was skipped entirely and closing an account left its course
documents on disk indefinitely. Keys are
`courseops/<user_id>/<sha256[:16]>_<name>` now, and the purge sweeps that prefix
like every other namespace.

Alembic revision `4f1c7a2e9b63` re-keys the `course_documents.file_path` column
when you run `alembic upgrade head`. The blobs are copied by a separate one-time
command, which has to run where the storage is — so it ships **in the image**, as
an `app.cli` subcommand:

```bash
# Report what would change
docker compose exec api python -m app.cli backfill-courseops-keys --dry-run

# Do it
docker compose exec api python -m app.cli backfill-courseops-keys
```

> Use the CLI, not `scripts/backfill_courseops_files.py`, inside a container. The
> repo-root `scripts/` directory is in neither the image (the API build context is
> `services/app/`) nor any compose mount, in dev or in prod — so a
> `docker compose exec api python scripts/…` invocation cannot find the file. The
> script remains useful from a host checkout that has the app's environment; both
> it and the CLI call the same `courseops_service` function.

It **copies** each legacy blob to every referencing user's prefix rather than
moving it — several accounts may point at one blob and each needs its own — then
deletes the legacy blob once nothing references it. Copying is safe here for the
same reason the bug was harmless: content addressing means every referrer wants
those identical bytes. It is idempotent, safe to run before or after the
migration, and touches nothing outside `courseops/`. Pass `--keep-legacy` to
leave the old blobs in place.

**Until this runs, the gap it closes stays open.** A row still on the legacy key
points at a blob under no user's prefix, so the deletion purge cannot reach it
and deliberately does not try — guessing would risk another account's document.
Run it on any instance that accepted a course document before this release.

### S3-Compatible

```env
STORAGE_BACKEND=s3
S3_BUCKET=my-studyaio-bucket
S3_REGION=us-east-1
S3_ACCESS_KEY_ID=AKIA...      # Optional if using IAM roles
S3_SECRET_ACCESS_KEY=...      # Optional if using IAM roles
S3_ENDPOINT_URL=              # For MinIO/LocalStack
S3_PREFIX=                    # Optional key prefix
CDN_BASE_URL=https://cdn.example.com  # Optional CDN
```

Works with AWS S3, MinIO, DigitalOcean Spaces, and any S3-compatible service.

---

## Backup & Restore

### Create Backup

```bash
# Self-hosted
make backup

# Or directly
bash scripts/backup.sh
```

Creates `backups/studyaio_YYYYMMDD_HHMMSS_db.sql.gz` and `..._data.tar.gz`.

### Automated Backups to S3

```bash
S3_BACKUP_BUCKET=my-backup-bucket bash scripts/backup.sh
```

A configured `S3_BACKUP_BUCKET` with no `aws` CLI fails the run (exit 1) instead
of skipping the upload. Dumps are written owner-only (`umask 077`); give the
deploy user read access with a default ACL on `backups/`
(`setfacl -d -m u:<deploy-user>:rX backups`).

### Automated Daily Backups

Enable automated backups via Celery beat by setting these environment variables:

```bash
BACKUP_ENABLED=true
BACKUP_SCHEDULE_HOUR=2   # Hour (UTC) for daily backup, default 2 AM
BACKUP_RETENTION=7       # Number of backups to keep
```

The backup task runs daily and includes dump integrity verification.
`scripts/preflight-check.sh` fails a production deployment (`SELF_HOSTED=false`)
when `BACKUP_ENABLED` is not `true`.

### Off-host backup (M35-W1-07)

The nightly dump and `data/` live on the deploy host's own disk, so losing that
disk loses the backups too. A daily systemd timer, `studyaio-offsite-backup`
(`infra/host/`), runs `scripts/offsite-backup.sh` on the deploy host and copies
`backups/` and `data/` with restic to a repository on **another machine**. Data
is encrypted client-side and deduplicated, so `data/` goes up incrementally.

- **Append-only repository (required).** Run the repository server append-only,
  e.g. restic's rest-server with `--append-only --private-repos` behind TLS and
  htpasswd. A compromised deploy host can add snapshots but cannot delete or
  rewrite old ones. The deploy host never runs `forget` or `prune`; retention
  runs on the repository host only, against its local data directory:
  `restic -r <repo> forget --keep-daily 14 --keep-weekly 8 --keep-monthly 6 --prune`.
- **Configuration** lives in `/etc/studyaio/offsite.conf` (root-owned, group
  `studyaio-backup`, mode 0640), never in the repo. It sets `RESTIC_REPOSITORY`
  and `RESTIC_PASSWORD_FILE` (optionally `RESTIC_CACERT`).
  `STUDYAIO_OFFSITE_CONF` overrides the path for tests.
- **Freshness.** The script exits 2 and uploads nothing when no
  `studyaio_*_db.sql.gz` is newer than 26 hours, so a stale source never makes
  the off-site copy look fresh. Every run ends with `restic check`; on success
  it writes `studyaio_offsite_backup_last_success_timestamp_seconds` to the
  node_exporter textfile directory. A failed run leaves the unit `failed`.
- **Unit.** Runs as the dedicated user `studyaio-backup` with only
  `CAP_DAC_READ_SEARCH` and a strict sandbox. The timer fires daily at 03:30
  UTC with a randomized delay and `Persistent=true`.
- **Escrow.** The restic password (`/etc/studyaio/restic.pass`) is the only key
  to the off-site copy. Keep it in the secret manager plus one offline copy on
  neither the deploy host nor the repository host. Lose it and every snapshot is
  unreadable.

### Retention Policy

Default: keep last 7 backups. Override with `BACKUP_RETENTION=14`.

### Restore

Use the restore script for a guided restore process:

```bash
# List available backups and restore interactively
make restore ts=20260310_020000

# Or directly
bash scripts/restore.sh 20260310_020000

# List available backups without restoring
bash scripts/restore.sh
```

The restore script will:
1. Verify dump integrity
2. Stop application services
3. Restore the database (with schema recreation)
4. Restore the data directory (if archive exists)
5. Run migrations
6. Restart all services

**Manual restore** (if the script is not available):

```bash
# Database
gunzip -c backups/studyaio_20260306_db.sql.gz | \
  docker compose exec -T db psql -U studyaio studyaio

# Data directory
tar xzf backups/studyaio_20260306_data.tar.gz
```

### Pre-flight Configuration Check

Before deploying, validate your `.env` file:

```bash
make preflight          # self-host / dev
make preflight-prod     # homelab prod overlay (slim image: skips the Claude login check)
# Or: bash scripts/preflight-check.sh  (reads COMPOSE_FILE from the env or .env to tell the stacks apart)
```

This checks for common misconfigurations: default JWT secrets, insecure cookie settings, exposed OpenAPI docs, and more.

---

## Monitoring

### Prometheus Metrics

Enable with:

```env
PROMETHEUS_ENABLED=true
```

Metrics endpoint: `GET /metrics` (Prometheus text format).

Includes standard FastAPI metrics: request count, latency histograms, in-progress requests.

### Error Monitoring (Sentry)

Off unless a DSN is set — no DSN means the SDK is never initialized, in the API,
the worker, or the browser.

```env
SENTRY_DSN=            # the DSN from your Sentry project settings
SENTRY_ENVIRONMENT=production
SENTRY_TRACES_SAMPLE_RATE=0.1   # 0 disables performance tracing
SENTRY_RELEASE=                  # optional, e.g. the git SHA
```

The frontend DSN is compiled in at **build** time, not read at runtime:

```bash
docker build --build-arg VITE_SENTRY_DSN=https://... services/ui
```

In CI this comes from the `VITE_SENTRY_DSN` CI/CD variable, consumed by the
`build-ui` job in `.gitlab-ci.yml`; leaving it unset builds a UI with monitoring
disabled.

**What is scrubbed.** `send_default_pii=False`, plus a `before_send` hook that
filters `Authorization`/`Cookie`/`x-api-key` headers, drops cookies entirely, and
replaces `?token=` in URLs. Password-reset and email-verification links are bearer
credentials for the account — they must never reach a third-party service.

### Metrics

Metric names carry the `studyaio_` prefix. Two endpoints, neither public:

| Target | Endpoint | Notes |
|---|---|---|
| api | `http://127.0.0.1:8000/metrics` | `PROMETHEUS_ENABLED=true`. Prod overlay only: the self-host overlay publishes no api port, so scrape it over the compose network |
| worker (pipeline) | `http://127.0.0.1:9101/metrics` | `WORKER_METRICS_PORT=9101` inside each container; published on the host loopback only; multiprocess aggregation via the `/tmp/prometheus` tmpfs |
| worker-ondemand | `http://127.0.0.1:9102/metrics` | same, host port 9102 |
| worker-maintenance | `http://127.0.0.1:9103/metrics` | same, host port 9103 |

Configure your reverse proxy to forward only `/api/*` and `/health/*` (the UI's nginx already
answers `/metrics` with 404), so neither endpoint is reachable from the internet. On the prod overlay the api port is still published on the host
(`8000:8000`, needed for `/health/*`), so keep it off untrusted networks; the
self-host overlay does not publish it. Beat serves no metrics.
`docker-compose.prod.yml` turns this on; `docker-compose.selfhosted.yml` leaves it off unless
`PROMETHEUS_ENABLED=true` is set in `.env`.

Scrape both from a host-local scraper running on the same machine. A plain Prometheus
`scrape_configs` example (adapt to whatever agent you use, and forward to your own storage):

```yaml
scrape_configs:
  - job_name: studyaio-api
    static_configs:
      - targets: ["127.0.0.1:8000"]
  - job_name: studyaio-worker
    static_configs:
      - targets: ["127.0.0.1:9101", "127.0.0.1:9102", "127.0.0.1:9103"]
```

Suggested alert rules (confirm exact metric names against `/metrics`):

```yaml
- alert: StudyAIOBackupStale
  expr: time() - studyaio_backup_last_success > 26 * 3600
  for: 10m
- alert: StudyAIOStuckArtifactsFailed
  expr: increase(studyaio_stuck_artifacts_failed_total[1h]) > 0
- alert: StudyAIOStageFailures
  expr: sum by (stage) (rate(studyaio_stage_failures_total[15m])) > 0
  for: 15m
```

### Health Check

```bash
curl https://your-domain.com/health
# {"status": "ok"}
```

### Celery workers and queues

Tasks are routed to three queues (`TASK_ROUTES` in `services/app/app/worker.py`), each
consumed by its own worker service, so a slow beat job or an on-demand generation cannot
occupy the slots a user's upload is waiting for (TECH-09, GL#51):

| Service | Node name | Queues | Concurrency (dev / prod) | Carries |
|---|---|---|---|---|
| `worker` | `pipeline@<host>` | `pipeline`, `celery` | 2 / 4 | upload chain (ingest to assets), course documents; AI credentials |
| `worker-ondemand` | `ondemand@<host>` | `ai_ondemand` | 2 / 2 | targeted generation, concept extraction; AI credentials |
| `worker-maintenance` | `maintenance@<host>` | `maintenance` | 1 / 1 | reminders, calendar sync, backups, stuck-job recovery, re-embedding; `data/` plus the backup script and `backups/` mounts; runs as the image user `studyaio`, no Claude login (it still gets `.env`) |

**Maintenance pool user.** `worker-maintenance` runs as the image's unprivileged
`studyaio` user (uid/gid 999), not root: the root in `x-worker-common` exists for the
Claude credential mounts, which this pool does not have. "No Claude login" is the whole
of the difference in credentials. Every pool, this one included, still receives `.env`:
the instance AI keys and `SETTINGS_ENCRYPTION_KEY`. Splitting `env_file` per pool would
shrink that and is a possible future hardening; it is not done, because the pools share
one settings object and each would need its own audited variable list.

Because the bind mounts take the host's ownership, uid 999 must be able to write
`./backups` and read all of `./data` (the api already runs as 999 and writes `./data`,
so a working deployment satisfies the second). A `./backups` that Docker auto-created
(root-owned) or that the deploy user made makes `run_backup` fail with
`Permission denied` on the `.partial` dump, which is a loud failure (the
`BACKUP_RUNS` outcome is `failure`), not a silent one. One-time host fix, then no
restart needed:

```bash
sudo chown 999:999 backups    # existing root-owned dumps stay; retention can still delete them
```

If something else on the host also writes to `backups/` as another user (a manual
`make backup`), use a shared group with mode 2775 instead.

`celery` is the legacy queue every task used before the split. Nothing routes there any
more; the pipeline worker still drains it so messages enqueued before the rollout are
not stranded. Beat is unchanged: routing is applied when a task is published. Every
node has its own healthcheck (`inspect ping -d <node>@$HOSTNAME`; a ping without `-d`
is answered by any worker and would hide a dead one). The pools add idle memory (one
Python process each), so on a small host watch `docker stats` after the first deploy.

**Single-worker fallback.** On a very small host, or to roll back, run one worker that
consumes every queue instead of the three services:

```bash
celery -A app.worker:celery_app worker --loglevel=info --concurrency=4 \
  -Q pipeline,ai_ondemand,maintenance,celery
```

(`SINGLE_WORKER_QUEUES` in `worker.py` is that list.) Do not run it alongside the three
services; it would just compete with them. A worker started with no `-Q` consumes all four
queues as well.

**Queue depth.** Each queue is a Redis list named after the queue; its length is the
backlog (unacked in-flight tasks are not counted):

```bash
for q in pipeline ai_ondemand maintenance celery; do
  echo "$q: $(docker compose exec -T redis redis-cli llen $q)"
done
```

A steadily growing `pipeline` with a healthy `worker` means the pool is saturated; a
non-zero `celery` that never drains means no worker is consuming it.

---

## Claude service login

> **Self-host and dev only.** The homelab prod overlay (`docker-compose.prod.yml`)
> runs the slim image (`studyaio-api-slim`), which has **no Claude Code CLI** and
> mounts **no Claude login**. Nothing in this section applies there: do not run
> `setup-claude-login.sh` and do not create the login directory. Prod users pick an
> API backend (`anthropic_api`, `openai`, `ollama`; also `zai`), set per user in
> Settings or as the instance default via `AGENT_BACKEND`. `make preflight-prod`
> skips the login-dir check for that stack.

The `claude_code` backend needs a Claude login in the worker. It comes from a
**dedicated directory**, not the operator's personal `~/.claude`, and is a
**long-lived token** (`claude setup-token`, R-026) so nothing needs refreshing.
The directory holds `oauth-token` (one line, mode 0600); the worker reads it via
`CLAUDE_HOST_OAUTH_TOKEN_FILE=/run/claude-host/oauth-token` and the adapter
hands it only to the CLI subprocess. A `.credentials.json` there is only the
documented fallback (an expiring login that is never refreshed).

**Operator steps on the deploy host (deploy user, not root, in `/opt/studyaio`):**

```bash
# 1. Create the dir BEFORE the first `compose up` (see warning below)
bash scripts/setup-claude-login.sh              # /opt/studyaio/claude-login, 0700; prompts for the token
# 2. In a second terminal, as the same user, mint the token (dedicated, revocable account/plan)
claude setup-token                              # prints a token once; copy it
# 3. Paste it at the script's hidden "Token:" prompt (not echoed, written 0600;
#    never put it in .env, a shell variable on the command line, or history)
# 4. Deploy via GitLab CI only: merge to main and let `deploy-selfhosted` roll the
#    stack. Do not hand-run `docker compose up` on the host (a manual `up` caused
#    prod drift); CI pins IMAGE_TAG and uses the same compose files every time.
# 5. Verify after that deploy: preflight, then the worker's view of the dir (read-only exec)
bash scripts/preflight-check.sh                 # self-host/dev: dir exists, not world-readable, oauth-token is 0600
docker compose -f docker-compose.yml -f docker-compose.selfhosted.yml exec worker ls /run/claude-host
```

To use another path, set `STUDYAIO_CLAUDE_LOGIN_DIR` in the deploy `.env` and
pass it to the script. The script copies no existing credentials and refuses a
path that resolves to your `~/.claude`; preflight checks the same.

**Run setup first.** If the directory (or the placeholder `settings.json` /
`.credentials.json`) is missing when you run `compose up`, Docker creates
root-owned *directories* at those paths in place of the single-file mounts,
and the worker then cannot start cleanly. If that happened, stop the stack,
`sudo rm -r` the bogus entries, and re-run the setup script.

**Rotate:** `bash scripts/setup-claude-login.sh --rotate`, paste a fresh token
from `claude setup-token`. No recreate is needed: the adapter re-reads
`oauth-token` on every call and `/run/claude-host` is a directory mount, so the
new token takes effect on the next CLI call.

**Revoke:** delete `<dir>/oauth-token` (and reset `.credentials.json` to `{}`, do
not delete it: a missing file makes Docker create a directory there) and revoke
the token in the Claude account that issued it. Again no recreate: the deleted
token is gone on the next CLI call.

**`settings.json` must stay `{}`.** Hooks, MCP servers or permissions in it give
the worker's CLI tools or commands. Preflight errors if it is anything else, and
`setup-claude-login.sh` warns (without overwriting) when it finds such a file.

**Emergency only: recreate just the worker outside CI.** Rotation and revocation
do not need it (see above); use it only when the worker itself must be recreated
outside CI. **First step:** run `grep '^IMAGE_TAG=' .env` in `/opt/studyaio` and
confirm it is the CI-pinned sha; a secret-manager sync service can regenerate `.env`
(e.g. after a reboot) and drop the pin. **Stop if it is not the pinned sha.**
Then, with the `.env` that the last CI deploy pinned (so `IMAGE_TAG`
and `GHCR_OWNER` are left exactly as they are; do not edit or regenerate it):

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  up -d --no-build --no-deps worker
```

(Name `worker-ondemand` too if it needs recreating; both hold the AI credential mounts.)

It must use both files CI uses (base plus prod overlay), run the GHCR images at
the unchanged `IMAGE_TAG`, never `--build`, and touch only `worker`. If a
secret-manager sync service writes `.env`, never restart it here: it regenerates
`.env` and drops the `IMAGE_TAG` pin. Note the use in the deploy log; the next CI deploy reasserts
the canonical state.

**What the worker can see:** only that directory, mounted read-only at
`/run/claude-host`, plus `settings.json` and `.credentials.json` over the same
files in the image's `/root/.claude` (kept as placeholders so the single-file
mounts have a source). The image's `~/.claude` is not overlaid as a directory.
The api and beat containers get nothing. The operator's personal `~/.claude` is
never mounted.

**Claude CLI isolation (GL#12, R-030):** see "AI pool user" below. The adapter
still drops `claude -p` to uid/gid 10001 (`claudecli`, `services/app/Dockerfile`,
`CLAUDE_CLI_UID`/`CLAUDE_CLI_GID`) when it runs as root with CAP_SETUID/CAP_CHOWN,
but no shipped compose file configures that any more. The host directory's mode is
what counts for `./data`, because compose bind-mounts it over the image's copy.

**Read-only on purpose:** a writable mount would let a compromised worker plant
hooks or settings into a Claude config that a host-side `claude` may later load.
The adapter never writes back to this directory.

### AI pool user

The AI worker pools (`worker`, `worker-ondemand`, `worker-maintenance`) and `api`/`beat`
run as `studyaio`, uid/gid **999** (pinned in `services/app/Dockerfile`), not root
(SEC-006, option F). Parsing untrusted PDF/DOCX/PPTX therefore no longer happens as
root. Each AI pool has a private `HOME` (`/tmp/claude-home`, a uid-999 `0700` tmpfs).

**Consequence for the Claude CLI.** A non-root worker cannot give `claude -p` a
separate uid. So on a multi-user instance the adapter **refuses the `claude_code`
backend** (the job fails closed) unless one of these is true:

- `SINGLE_USER_MODE=true` (one tenant, nothing to protect from the CLI); or
- `CLAUDE_CLI_SHARED_UID_ACCEPTED=true` in `.env`. **Accepted risk:** the CLI then
  runs at the worker's uid, so a compromised CLI can read `data/` (every user's
  files) and the worker's environment (database password, `JWT_SECRET_KEY`, instance
  AI keys, `SETTINGS_ENCRYPTION_KEY`, which together decrypt every user's stored AI
  credentials). It is never defaulted on by compose or `.env.example`.

The other backends (`anthropic_api`, `openai`, `zai`, `ollama`) are unaffected. This
applies to users who choose `claude_code` in Settings too, not only the instance
default. `scripts/preflight-check.sh` warns when `AGENT_BACKEND=claude_code` on a
multi-user stack without the opt-in. The planned fix is option B, a Claude CLI
sidecar with its own uid, after which the opt-in goes away.

**Slim image without the CLI.** `services/app/Dockerfile` takes a build arg,
`INSTALL_CLAUDE_CLI` (default `true`). With `--build-arg INSTALL_CLAUDE_CLI=false` it
skips nodejs, npm and the Claude Code CLI, about 1 GB smaller (4.59 GB to 3.54 GB
measured), and the `claude --version` build gate. CI publishes both: `studyaio-api`
keeps the CLI and is what `docker-compose.selfhosted.yml` pulls, and
`studyaio-api-slim` is what `docker-compose.prod.yml` pulls. Only use the slim image
when the AI pools run non-root and the `claude_code` backend is unused; a root pool
with `CLAUDE_CLI_UID` needs the default image.

**One-time host actions for the first non-root deploy.** Ownership only; nothing is
deleted. On the host, as root (or via sudo):

```bash
chown -R 999:999 /opt/studyaio/claude-login   # or your STUDYAIO_CLAUDE_LOGIN_DIR
chown -R 999:999 /opt/studyaio/data           # the ./data bind mount
```

Keep `data/` without "other" access (`chmod o-rwx data`) and the login dir `0700`.
Then deploy as usual (CI `deploy-selfhosted`), and verify:

```bash
docker compose exec worker id -u              # expect 999
docker compose exec worker-ondemand id -u     # expect 999
```

Finally run one AI job through each pool and confirm it completes: upload a small
lecture (the `pipeline` queue, `worker`) and request a flashcard or quiz generation
(the `ai_ondemand` queue, `worker-ondemand`). If either fails with a permission
error under `data/`, the `chown` above was missed.

---

## SETTINGS_ENCRYPTION_KEY

Per-user AI credentials (`user_settings.settings_json`) are stored encrypted at
rest as `enc:v1:<token>` (Fernet: AES-128-CBC plus an HMAC-SHA256 tag; see
`app/core/secret_box.py`). The key lives only in the environment.

**Required** for the API and worker. Without it both refuse to start, unless
`SINGLE_USER_MODE=true` (which then stores plaintext and logs a warning at
startup). `preflight-check.sh` reports a missing or malformed key as an error,
and `infra/deploy/deploy.sh` aborts the deploy (exit 68) before the dump,
migration or any restart if the new image needs a key and the environment has
none, rather than letting the api crash-loop.

**Generate** (44 characters, url-safe base64 of 32 random bytes):

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

`scripts/setup-selfhosted.sh` generates one into `.env` for you.

**Store it in your secret manager** (prod) as `SETTINGS_ENCRYPTION_KEY`, in the
same environment and path as the other studyaio secrets. If `.env` on the host is
regenerated from a secret manager, a key set only in the host's `.env` is lost at
the next regeneration. Compose passes the variable through to `api` and `worker`
with no default (`docker-compose*.yml`).

**Never lose it.** Every stored credential is unreadable without it, and there
is no recovery: users would have to re-enter their provider keys. Back it up
somewhere independent of the host and of Postgres backups (a backup of the
database is useless if the key sits only beside it).

**Rotation.** The value may be a comma-separated list. The first key encrypts,
every key decrypts:

1. Generate a new key and set `SETTINGS_ENCRYPTION_KEY=<new>,<old>` in the secret manager.
2. Deploy (or recreate the api and worker) so both load the list.
3. Re-key the stored values: `python -m app.cli encrypt-user-secrets` (dry run),
   then `python -m app.cli encrypt-user-secrets --apply`.
4. Once the dry run reports nothing left to re-key, drop `<old>` and deploy again.

**After the first deploy of SEC-06**, existing plaintext credentials are still
plaintext until migrated. From `/opt/studyaio`, with the same two compose files
CI uses:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec api \
  python -m app.cli encrypt-user-secrets            # dry run: counts only
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec api \
  python -m app.cli encrypt-user-secrets --apply    # writes
```

Run the dry run first and read its counts (plaintext to encrypt, values to
re-key, unreadable values); `--apply` is the only form that writes. The command
never prints a credential.

**Old plaintext lingers.** Encrypting rewrites the rows, but the previous
plaintext remains in Postgres dead tuples until autovacuum or `VACUUM` reclaims
it, and in every database dump and backup taken before the migration (the
pre-deploy dumps in `backups/`, beat backups) until those expire. If that
exposure matters, rotate the provider keys themselves (ask users to re-enter
theirs; rotate any instance-level `*_API_KEY`) after the migration, and let the
old dumps age out.

---

## Telegram webhook secret

The Telegram webhook only accepts calls that carry the shared secret Telegram
echoes in its `X-Telegram-Bot-Api-Secret-Token` header. In multi-user mode,
with `TELEGRAM_WEBHOOK_SECRET` unset, every call is rejected (fail closed).

1. Generate a secret (32-256 characters of `A-Za-z0-9_-`; a shorter or
   otherwise malformed value makes the app refuse to start):
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
2. Put it in the server's secret store as `TELEGRAM_WEBHOOK_SECRET`.
3. Deploy so the api container sees it.
4. Re-register the webhook, which sends the secret to Telegram. This needs
   `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_URL` and `TELEGRAM_WEBHOOK_SECRET`:
   `docker compose exec api python -m app.cli register-telegram-webhook`

Until the webhook is re-registered, Telegram updates are rejected. Rotate by
repeating the steps with a new value.

To let users link their Telegram account, also set `TELEGRAM_BOT_USERNAME` (the
bot handle without the `@`). The link endpoint builds the `t.me` deep link from
it and returns 400 until it is set.

---

## Environment Variable Reference

| Variable | Default | Description |
|----------|---------|-------------|
| `DATABASE_URL` | `postgresql+asyncpg://...` | Async Postgres connection |
| `DATABASE_URL_SYNC` | `postgresql://...` | Sync Postgres connection |
| `REDIS_URL` | `redis://redis:6379/0` | Redis connection |
| `DATA_DIR` | `/app/data` | Base data directory |
| `APP_BASE_URL` | `http://localhost:3001` | Public frontend origin. **Set this in production** — password reset links are built from it, so a wrong value emails users a link they cannot open. |
| `STORAGE_BACKEND` | `local` | `local` or `s3` |
| `S3_BUCKET` | | S3 bucket name |
| `S3_REGION` | `us-east-1` | AWS region |
| `S3_ENDPOINT_URL` | | Custom S3 endpoint |
| `LOG_LEVEL` | `INFO` | Logging level |
| `SELF_HOSTED` | `false` | Billing, quota and URL policy only; does not affect auth |
| `SINGLE_USER_MODE` | `false` | Opt-in no-login mode (one default admin). Requires `BIND_HOST` loopback or `I_UNDERSTAND_NO_AUTH=true` |
| `JWT_SECRET_KEY` | (insecure default) | **Change in production** |
| `SETTINGS_ENCRYPTION_KEY` | | **Required** unless `SINGLE_USER_MODE=true`. Fernet key (or comma-separated list for rotation) that encrypts per-user AI credentials at rest. See [SETTINGS_ENCRYPTION_KEY](#settings_encryption_key). |
| `TELEGRAM_WEBHOOK_SECRET` | | 32-256 chars of `A-Za-z0-9_-`; the app refuses to start on any other value. Required in multi-user mode, else the webhook rejects every call. See [Telegram webhook secret](#telegram-webhook-secret). |
| `TELEGRAM_BOT_USERNAME` | | Bot handle without `@`. Required for Telegram linking: the link endpoint returns 400 until set. |
| `CORS_ORIGINS` | `http://localhost:3001` | Comma-separated origins |
| `MAX_UPLOAD_SIZE_MB` | `100` | Max upload file size (compressed bytes on the wire) |
| `MAX_ARCHIVE_DECOMPRESSED_MB` | `500` | Most a DOCX/PPTX archive may expand to in the worker. Checked before parsing; over it, that artifact fails |
| `MAX_ARCHIVE_ENTRIES` | `10000` | Most members a DOCX/PPTX archive may hold, for the many-tiny-entries shape of the same attack |
| `AGENT_BACKEND` | `claude_code` | The instance's own AI backend, used by everyone on "StudyAIO provided": `claude_code`, `anthropic_api`, `openai`, `zai`, `ollama`. Never exposed through the API; a user who picks their own provider never inherits it. |
| `ZAI_API_KEY` | | Z.ai (GLM) API key, when `AGENT_BACKEND=zai` |
| `ZAI_MODEL` | `glm-5.3` | GLM model id, e.g. `glm-5.3`, `glm-5.3-flash`, `glm-4.6` |
| `ZAI_BASE_URL` | `https://api.z.ai/api/paas/v4/` | Override only for a regional or self-hosted endpoint |
| `PROMETHEUS_ENABLED` | `false` | Enable `/metrics` |
| `REGISTRATION_MODE` | `open` | `open`, `invite` (a valid code is required), or `closed`. Enforced server-side on `POST /api/auth/register`. |
| `SENTRY_DSN` | | Error monitoring for API + worker. Empty disables it entirely. |
| `SENTRY_ENVIRONMENT` | `development` | Environment tag on Sentry events |
| `SENTRY_TRACES_SAMPLE_RATE` | `0.0` | Performance trace sampling; `0` disables |
| `SENTRY_RELEASE` | | Release tag, e.g. the git SHA |
| `VITE_SENTRY_DSN` | | Frontend DSN — a **build arg**, not runtime |
| `FREE_MAX_COURSES` | `1` | Courses per free account; 0 = unlimited |
| `FREE_MAX_UPLOADS_PER_MONTH` | `5` | Uploads per free account per month |
| `FREE_MAX_AI_CALLS_PER_DAY` | `100` | AI calls per free account per day (~4 per upload) |
| `PRO_MAX_COURSES` / `PRO_MAX_UPLOADS_PER_MONTH` / `PRO_MAX_AI_CALLS_PER_DAY` | `0` | Pro equivalents; 0 = unlimited |
| `GLOBAL_MAX_AI_CALLS_PER_DAY` | `0` | Instance-wide daily AI call ceiling; 0 disables |
| `GLOBAL_MAX_AI_TOKENS_PER_DAY` | `0` | Instance-wide daily token ceiling; 0 disables |

---

## Transactional Email

Password reset is the one flow that cannot work without email. `POST /api/auth/forgot-password`
mints a one-hour, single-use token and emails a link to `APP_BASE_URL/reset-password?token=…`.

Both of these must be set for it to work in a multi-user deployment:

- `APP_BASE_URL` — the origin the user's browser can reach.
- `SMTP_HOST` and `SMTP_FROM_EMAIL` (plus `SMTP_USERNAME` / `SMTP_PASSWORD` if the
  server needs auth). Without them `send_email` short-circuits and nothing is sent.

The endpoint always returns 202, whether or not the address belongs to an account
and whether or not the mail server accepted the message — that is deliberate, so it
cannot be used to enumerate users. Check the logs to see what actually happened:

- `email_sent` — delivered to the SMTP server.
- `password_reset_email_undeliverable` — SMTP is unconfigured or refused it. In
  SaaS mode (`SELF_HOSTED=false`) the link is deliberately **not** logged; it is a
  bearer credential for the account.
- `password_reset_link_not_emailed` — self-hosted only. The link is included in
  this log line so a single-user operator with no mail server can still get in.

---

## Running a Closed Beta

Before inviting anyone, run `make preflight` — it now fails on the two
configurations that break a beta silently.

**0. Create an admin account.** Every step below needs one, and a fresh
instance has none you can log in to: the self-hosted default admin is created
with no password and an undeliverable `admin@studyaio.local` address, and the
admin API requires a real session. Bootstrap one while still in self-hosted
mode:

```bash
make ensure-admin email=you@example.com
```

On a deployed host there is no checkout and no Makefile — only the compose
files are copied there — so use the underlying command directly:

```bash
docker compose exec -T api python -m app.cli ensure-admin --email you@example.com
```

The command prints a single-use set-password link valid for 24 hours. It
targets the existing default admin row when there is one, so everything that
account already owns keeps its owner. It also prints the base URL the link was
built from: if `APP_BASE_URL` is still an internal hostname or `localhost`, the
token is not origin-bound, so substitute an origin your browser can reach and
keep the `?token=` intact.

Follow the link, set a password, and confirm you can log in **before** changing
`SINGLE_USER_MODE` — after the flip the default identity no longer exists and there
is no other way in.

Re-running the command is safe, but it voids any link an earlier run printed.
If you run it twice, use only the newest link — an older one fails with
"Reset token already used", which is supersession, not a compromise.

The link is a bearer credential for an admin account. Do not paste it into a
shared channel.

**1. Multi-user mode.** Leave `SINGLE_USER_MODE` unset (`false`). With it `true`, the API
falls back to a single shared admin identity and there are no real accounts.

**2. Working outbound email.** Set `SMTP_HOST` and `SMTP_FROM_EMAIL`. With them
empty, `send_email()` returns `False` without sending, so password resets and
verification emails quietly do nothing — a tester who forgets their password has
no way back into their account. Preflight treats this as an error in SaaS mode.

**3. Gate registration.**

```env
REGISTRATION_MODE=invite
```

Then mint a code per tester (Admin → Invite codes, or the API):

```bash
curl -X POST https://your-domain.com/api/admin/invites \
  -H 'Content-Type: application/json' \
  --cookie 'access_token=<admin token>' \
  -d '{"max_uses": 1, "expires_in_days": 30, "note": "Sam"}'
# {"code": "BETA-7F3KQ2MN", ...}
```

Codes are single-use by default and revocable (`DELETE /api/admin/invites/{id}`).
`users.invite_code_id` records which code each account used, so a code that leaks
can be traced to the accounts it created.

Alternatively, create the account yourself in **Admin → Users → Add user**. That
returns a single-use set-password link which is emailed when SMTP is configured
and always shown on screen so you can relay it directly — useful before SMTP is
working. The same panel can reset a tester's password, resend their verification
email, change their tier, or delete them outright.

If you mistype a tester's address, an admin can correct it with
`PATCH /api/admin/users/{id}` (`{"email": "..."}`), which also revokes any
outstanding setup or verification link addressed to the old inbox. The admin UI
cannot send this field yet, so use `curl` or `/docs`.

**4. Raise the free-tier limits.** The defaults are shaped for a paywall, not a
beta: 1 course and 5 uploads/month. Keep testers on the **free** tier and raise
the limits by environment instead of promoting them to `pro`, which
short-circuits every per-user check and leaves only the global ceiling:

```env
FREE_MAX_COURSES=10
FREE_MAX_UPLOADS_PER_MONTH=60
FREE_MAX_AI_CALLS_PER_DAY=200
```

`0` means unlimited for any of these. `PRO_MAX_*` exist too, if you would rather
raise the pro tier than the free one.

The three do not need to balance: at roughly four pipeline calls per upload, 200
calls/day would allow ~50 uploads in a day, so the monthly upload cap is what
actually bounds pipeline usage. The daily call limit is there to bound chat and
Q&A, which no upload cap touches.

**4b. Bound the bill.** Per-user limits do not cap what the *instance* spends:
five testers on 100 calls/day is 500 calls/day. Set a ceiling:

```env
GLOBAL_MAX_AI_CALLS_PER_DAY=300
```

Once reached, new uploads and chat return `429` with `Retry-After`; pipelines
already running finish, so no artifact is left half-processed. The counter resets
at 00:00 UTC. Unlike the per-tier limits this applies to pro accounts and in
self-hosted mode too — it is a cost guard, not a plan feature. Today's spend and
the ceiling are shown on **Admin → metrics**.

Pipeline AI calls are metered from this release on. Token counts are recorded for
OpenAI, Z.ai and Anthropic; the Claude Code CLI reports no usage, so its calls are
counted with zero tokens.

**5. Decide who pays for AI.** `AGENT_BACKEND=claude_code` shells out to the CLI
using the credentials mounted into the worker, so every tester's usage bills to
that personal account — fine for a single-user box, wrong for a beta serving
other people. For a closed beta prefer a metered key:

```env
AGENT_BACKEND=zai
ZAI_MODEL=glm-5.3-flash
ZAI_API_KEY=...
```

`anthropic_api` is the higher-quality, higher-cost alternative. Preflight now
fails if the backend you select has no credential, rather than letting every
pipeline run break with a symptom far from the cause.

Cap spend at the provider account level as well as in the app — the in-app
ceiling can be defeated by a bug, and two independent limits are the point.

Prompts were tuned against Claude. Before inviting anyone, run one real lecture
end to end on your chosen model and read the summary against the eight sections
`prompts/summarize.txt` requires — the golden test derives its section list from
that prompt but asserts against a fixture, so a model swap can change the output
structure with the suite green.

Testers *can* supply their own credentials in Settings → AI Providers, which
moves the cost to them, but it is a rough first-run experience.

**6. Turn on Sentry.** See *Error Monitoring* above. Without it, "it broke" reports
arrive with no timestamp and no stack.

### Deleting a tester's data

`DELETE /api/auth/account` (Settings → Data & Privacy) hard-deletes the account,
every row it owns across all 40 tables, and its files in storage. There is no
grace period and no recovery. `GET /api/auth/account/export` returns the same
data as JSON, minus credentials — worth suggesting before anyone deletes.

---

## Running Behind a Reverse Proxy

If anything sits in front of the app — Caddy, nginx, Cloudflare, a load balancer
— you must tell the app which proxy it may believe. Skipping this does not fail
loudly; it fails silently and expensively.

### Why it matters

Uvicorn honours `X-Forwarded-For` only when the **immediate peer** appears in
`--forwarded-allow-ips` (env: `FORWARDED_ALLOW_IPS`), which defaults to
`127.0.0.1`. A proxy on any other host therefore has its forwarding headers
discarded, and `request.client.host` stays **the proxy's address for every
request**.

The rate limiter keys on that address. So instead of 5 login attempts per minute
per client, you get 5 per minute *in total, for the entire internet*. Roughly ten
requests a minute — indistinguishable from ordinary traffic — locks every user
out of login, registration and password reset at once. Password reset is the
worst of the three: a locked-out user cannot self-recover.

The access log is equally affected: every entry records the proxy, so no failed
login can be attributed to anyone.

The app logs a `proxy_headers_untrusted` warning at startup when it is in SaaS
mode with this unset. It cannot do more than warn — the correct value depends on
your topology.

### Setting it up

```bash
FORWARDED_ALLOW_IPS=10.0.0.5   # the address of the proxy that talks to the app
```

Two rules, both load-bearing:

**1. Only trust a proxy that is itself unreachable except through your edge.**
Trusting a proxy anyone can connect to lets callers forge their own address —
evading rate limits and poisoning your audit log. That is strictly worse than
leaving the header untrusted.

**2. Exactly one hop may set the header; the rest must pass it through.**
Proxies *append* to `X-Forwarded-For` by default. With a chain, the app resolves
the address to an inner proxy rather than the client. Have the outermost proxy
overwrite the header and every inner hop pass it through unchanged.

Caddy, for a two-hop chain behind Cloudflare:

```
# edge proxy — overwrite from Cloudflare's own view of the client
header_up X-Forwarded-For {http.request.header.CF-Connecting-IP}

# inner proxy — pass through, do not append this hop
header_up X-Forwarded-For {http.request.header.X-Forwarded-For}
```

`CF-Connecting-IP` is trustworthy **only** if your origin refuses non-Cloudflare
traffic. A Cloudflare-proxied site whose origin accepts connections from anywhere
has no protection at all: the origin address is published by certificate
transparency logs, historical DNS, and any other service on the same host.
Restrict it first:

```
@not_cloudflare not remote_ip <cloudflare ips-v4 + ips-v6>
abort @not_cloudflare
```

Cloudflare's ranges change, so refresh them on a timer, and make the refresher
refuse an implausibly short list — a truncated download would narrow the
allow-list and take the site down.

### Verifying it

Config review is not enough here; check the behaviour.

**Is the real client address reaching the app?** Send a request with a
distinctive path and read the log entry back:

```bash
curl https://your-domain/api/whatever-probe-12345
docker compose logs api | grep whatever-probe-12345
```

`client_ip` must be the address you sent from, not a proxy.

**Is the rate limit actually per-client?** Exhaust it from **one** source, then
immediately try from a second that has sent nothing. The second source must
still succeed.

Send more than `limit x worker_count` requests when exhausting. The default
in-memory limiter storage is **per worker**, so with `--workers 2` a short probe
can land on the other worker and produce a convincing false pass — two sources
looking independent when they are not.

---

## Troubleshooting

### Services won't start

```bash
docker compose logs api    # Check API logs
docker compose logs worker worker-ondemand worker-maintenance # Check worker logs
docker compose exec db pg_isready -U studyaio  # Check DB
docker compose exec redis redis-cli ping       # Check Redis
```

### Database migration errors

```bash
# Reset and re-run
docker compose exec api alembic downgrade base
docker compose exec api alembic upgrade head
```

### TLS certificate issues

- Ensure ports 80 and 443 are open
- Verify DNS A record points to your server
- Check Traefik logs: `docker compose logs traefik`

### S3 connection errors

- Verify bucket exists and region is correct
- Check IAM permissions (GetObject, PutObject, DeleteObject, ListBucket)
- For MinIO: set `S3_ENDPOINT_URL=http://minio:9000`
