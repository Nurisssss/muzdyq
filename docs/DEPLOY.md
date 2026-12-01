# Deploying Muzdyq: Vercel (PWA) + Render (API) + Supabase (data)

Production layout:

```
Browser ── HTTPS ──▶ Vercel (static PWA, /api/* proxied)
                          │
                          └──▶ Render web service (FastAPI, Docker)
                                   ├── Supabase Postgres + PostGIS
                                   └── Supabase Storage (S3-compatible)
```

The frontend keeps calling same-origin `/api/...`; Vercel rewrites those
requests to Render. No CORS, API keys or frontend code changes are required,
and the PWA/service worker behave exactly as in the Compose setup.

Supabase replaces both the database and the media disk, so the Render service
is stateless and can run on the free plan. Local development and
`docker compose up` are unchanged: without `STORAGE_BACKEND=s3` the app still
uses SQLite/Postgres and a local media directory.

### Configuration files

| File | What it configures |
| --- | --- |
| [`render.yaml`](../render.yaml) | Render Blueprint: Docker service, health check, environment variables |
| [`frontend/vercel.json`](../frontend/vercel.json) | Vercel build, `/api/*` rewrites, SPA fallback, caching and security headers |
| [`deploy/production.env.example`](../deploy/production.env.example) | Copy-paste values for Render, GitHub Actions and Vercel |
| [`scripts/render_bootstrap.py`](../scripts/render_bootstrap.py) | Creates the Render service from `render.yaml` through the API |
| [`.github/workflows/keepalive.yml`](../.github/workflows/keepalive.yml) | Supabase inactivity ping |
| [`.github/workflows/backup.yml`](../.github/workflows/backup.yml) | Daily `pg_dump` artifact |

Only the API needs secrets; the browser bundle contains none.

If you want Supabase **only for Postgres**, set `STORAGE_BACKEND=local`, keep
`MEDIA_ROOT=/var/data/media` and attach a Render disk (paid plan). Supabase
Storage is the free alternative described below.

---

## 1. Supabase project

1. Create a project at <https://supabase.com/dashboard>. Pick the region
   closest to the Render service: every query crosses that link. This
   deployment uses `ap-southeast-2` (Sydney) with Render in `singapore`;
   `eu-central-1` pairs with `frankfurt`.
2. Save the database password.
3. **Enable PostGIS**: Database → Extensions → search `postgis` → enable.
   (The first migration also runs `CREATE EXTENSION IF NOT EXISTS postgis`;
   enabling it in the dashboard avoids permission surprises.)
4. **Create a private storage bucket**, e.g. `muzdyq-media`.
   Keep it private: originals are served only through the API, after EXIF
   stripping, face blurring and moderation.
5. **Generate S3 credentials**: Storage → S3 Configuration → Access keys →
   create. Copy the endpoint (`https://<ref>.storage.supabase.co/storage/v1/s3`),
   the project region and the key pair.
6. **Copy the database URL**: Connect → **Session pooler** (port `5432`).
   It looks like:

   ```text
   postgresql://postgres.<project-ref>:<password>@<pooler-host>:5432/postgres?sslmode=require
   ```

   `<pooler-host>` is shown in the dashboard (for example
   `aws-0-ap-southeast-2.pooler.supabase.com`; some projects use `aws-1-…`).
   Always copy the exact host from Connect — do not guess it.

   Use the session pooler (IPv4), not the transaction pooler on `6543`:
   Alembic and psycopg 3 use prepared statements, which transaction pooling
   does not support. The direct `db.<ref>.supabase.co` host is IPv6-only and
   may not be reachable from Render.

No tables need to be created by hand — `entrypoint.sh` runs
`alembic upgrade head` and seeds the catalogue on first boot.

---

## 2. Backend on Render

### 2a. Render API script (no dashboard clicking)

[`scripts/render_bootstrap.py`](../scripts/render_bootstrap.py) reads
[`render.yaml`](../render.yaml), takes the secrets from a local env file, and
creates the service through the Render API. The only thing you do in the
browser is create an API key.

1. Render → **Account Settings → API Keys → Create API Key**. Copy it once.
2. Fill the template outside version control:

   ```bash
   cp deploy/production.env.example .env.render   # .env.render is gitignored
   $EDITOR .env.render                            # API key + Supabase values
   python3 scripts/render_bootstrap.py --dry-run  # masked request, no API calls
   ```

3. Create the service, follow the build, rewrite `frontend/vercel.json` and
   store the GitHub Actions variable/secret:

   ```bash
   python3 scripts/render_bootstrap.py --wait --patch-vercel --github --health
   ```

   `--github` needs an authenticated `gh` CLI (`gh auth login`); without it the
   script prints the two values to set by hand.

4. Commit and push the `vercel.json` change so Vercel redeploys against the new
   Render host.

The script also fails fast on the mistakes that otherwise only show up as a red
deploy: a `6543` transaction-pooler URL, the IPv6-only `db.<ref>.supabase.co`
host, an unescaped password, or a leftover `<placeholder>`.

The script reuses existing `ADMIN_TOKEN` / `IP_HASH_SALT` values when the
service already exists, so re-running it to change a variable does not
invalidate admin sessions. It prints the service URL and dashboard link.

### 2b. Blueprint

[`render.yaml`](../render.yaml) creates the Docker web service and wires the
Supabase variables. It no longer creates a Render database or disk.

1. Push the repository to GitHub/GitLab.
2. Render → **New → Blueprint** → select the repository → **Apply**.
3. Fill the `sync: false` variables (`DATABASE_URL`, `S3_ENDPOINT_URL`,
   `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`) with the Supabase
   values from step 1.
4. Wait for the deploy. The entrypoint migrates the database, seeds 7 points /
   8 viewpoints / 35 labelled demo photos (uploaded to the bucket) and starts
   Uvicorn on `$PORT`.
5. Copy the service URL, e.g. `https://muzdyq-api.onrender.com`.

### 2c. Manual setup

**New → Web Service → Docker**:

| Setting | Value |
| --- | --- |
| Repository | this repo |
| Dockerfile path | `./backend/Dockerfile` |
| Docker build context | `./backend` |
| Health check path | `/api/health` |
| Instance type | `free` for a demo, `starter` for always-on |
| Disk | **none** — media lives in Supabase |

The service needs no custom start command: `backend/Dockerfile` uses
`entrypoint.sh`, which honours Render's `PORT`, applies migrations and seeds
idempotently.

### Environment variables

| Variable | Value | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | `production` | |
| `DATABASE_URL` | Supabase session-pooler URL | `postgres://` / `postgresql://` is normalised to psycopg 3 automatically |
| `STORAGE_BACKEND` | `s3` | Switches from local disk to Supabase Storage |
| `S3_BUCKET` | `muzdyq-media` | Must already exist |
| `S3_ENDPOINT_URL` | `https://<ref>.storage.supabase.co/storage/v1/s3` | From S3 Configuration |
| `S3_REGION` | project region | e.g. `ap-southeast-2` |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | generated pair | Treat as secrets |
| `S3_PREFIX` | `muzdyq/` | Optional key prefix inside the bucket |
| `S3_FORCE_PATH_STYLE` | `true` | Required by Supabase |
| `MEDIA_ROOT` | `/tmp/muzdyq-media` | Scratch only; not durable |
| `AUTO_CREATE_SCHEMA` | `false` | Alembic owns the schema |
| `SEED_ON_STARTUP` | `true` | Idempotent upserts |
| `SEED_DEMO` | `true` for a demo, `false` for real data | Synthetic photos are labelled |
| `ADMIN_TOKEN` | long random string | **Required** for `/api/admin/*` |
| `IP_HASH_SALT` | long random string | Rate-limit hashing salt |
| `TRUST_PROXY_HEADERS` | `true` | Render terminates TLS |
| `PUBLIC_BASE_URL` | `https://muzdyq.vercel.app` | Absolute photo/export links; change for a custom domain |
| `CORS_ORIGINS` | `https://muzdyq.vercel.app` | Not needed with rewrites, but harmless |
| `UPLOAD_LIMIT_PER_HOUR` / `UPLOAD_LIMIT_PER_MINUTE` | `40` / `6` | Per hashed IP/device |

Generate secrets locally:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### 2d. Verify the API

```bash
curl -s https://muzdyq-api.onrender.com/api/health
# {"status":"ok", ..., "storage":"ok",
#  "counts":{"points":7,"viewpoints":8,"photos":35,...}}
```

`storage: ok` means the health probe wrote, read and deleted an object in the
Supabase bucket. Open `/docs` for Swagger UI.

---

## 3. Frontend on Vercel

1. Vercel → **Add New → Project** → import the same repository.
2. Set **Root Directory** to `frontend` (Vercel then reads
   [`frontend/vercel.json`](../frontend/vercel.json)).
3. Framework preset: **Vite**; build `npm run build`, output `dist`, Node 22.
4. Point the four rewrites in `vercel.json` at the Render hostname. Either run
   `python3 scripts/render_bootstrap.py --patch-vercel` (after the service
   exists) or edit `REPLACE-WITH-YOUR-SERVICE.onrender.com` by hand, then
   commit and push. You can also configure the rewrites in
   **Project → Settings → Rewrites** and delete them from `vercel.json`.
5. Deploy.

`vercel.json` provides the SPA fallback, security headers, revalidated
`sw.js`/`manifest.webmanifest`, and immutable caching for hashed `/assets/*`.

---

## 4. Close the loop

1. Open the Vercel URL. The map should show 7 points and 35 demo photos served
   through `/api/*` (bytes come from Supabase Storage via the API).
2. Set `PUBLIC_BASE_URL` and `CORS_ORIGINS` on Render to the final Vercel
   domain (including a custom domain), then redeploy the API.
3. Smoke-test an anonymous upload through the Vercel origin:

```bash
curl -X POST https://your-app.vercel.app/api/points/tuyuksu-glacier/photos \
  -F "file=@photo.jpg" \
  -F "viewpoint_id=tuyuksu-glacier-v1" \
  -F "taken_at=2026-07-01T09:00:00Z" \
  -F "client_uuid=$(uuidgen)"
```

4. Confirm the new object exists under `muzdyq/photos/<yyyy-mm>/` in the
   Supabase bucket.
5. Check exports:
   `https://your-app.vercel.app/api/export/photos.geojson` and the ZIP.
6. Admin endpoints must reject anonymous calls:

```bash
curl -i https://your-app.vercel.app/api/admin/stats
# 401 without X-Admin-Token
```

7. Offline check: load once, switch DevTools to offline, reload — the shell and
   the last point catalogue come from the service worker.

---

## 5. Keep-alive and backups

Two scheduled GitHub Actions are included:

| Workflow | Schedule | What it does |
| --- | --- | --- |
| [`.github/workflows/keepalive.yml`](../.github/workflows/keepalive.yml) | every 2 days | calls `/api/health`, which exercises Postgres and Storage so a Free Supabase project does not pause |
| [`.github/workflows/backup.yml`](../.github/workflows/backup.yml) | daily | `pg_dump` into a 14-day Actions artifact |

Setup (repository → Settings → Secrets and variables → Actions):

- **Variable** `MUZDYQ_API_URL` = `https://muzdyq-api.onrender.com`
- **Secret** `SUPABASE_DB_URL` = the same session-pooler URL used by Render

Both workflows can be started manually from the Actions tab. GitHub disables
scheduled workflows after 60 days without repository activity; re-enable them
if that happens.

**Restore a dump** into an empty database:

```bash
SUPABASE_DB_URL='postgresql://…:5432/postgres?sslmode=require'
docker run --rm -v "$PWD:/backup" -e SUPABASE_DB_URL postgres:17 \
  sh -c 'pg_restore --clean --if-exists --no-owner --dbname "$SUPABASE_DB_URL" /backup/muzdyq.dump'
```

The dump contains metadata and references to storage keys, not image bytes.
Mirror the bucket separately if you need media backups (for example with
`rclone` or `aws s3 sync` against the Supabase S3 endpoint).

## 6. Existing Supabase project checklist

Use this when the project already exists and you only need to bring it up to
date. All commands run from `backend/`.

1. **PostGIS** — Supabase SQL editor:

   ```sql
   create extension if not exists postgis;
   select postgis_version();
   ```

2. **Schema** — apply the migrations from your machine (or Render Shell):

   ```bash
   export DATABASE_URL='postgresql://postgres.<ref>:<password>@<pooler-host>:5432/postgres?sslmode=require'
   ./venv/bin/alembic upgrade head
   ./venv/bin/alembic current
   ```

   If the tables already exist but there is no `alembic_version` (for example
   the schema was created with `AUTO_CREATE_SCHEMA=true`), run
   `./venv/bin/alembic stamp head` once instead of `upgrade head`.

3. **Storage** — create the private bucket and S3 keys in the dashboard, then
   verify the adapter round-trips an object:

   ```bash
   export STORAGE_BACKEND=s3 \
          S3_BUCKET=muzdyq-media \
          S3_ENDPOINT_URL='https://<ref>.storage.supabase.co/storage/v1/s3' \
          S3_REGION='<region>' \
          S3_ACCESS_KEY_ID='…' \
          S3_SECRET_ACCESS_KEY='…'
   ./venv/bin/python - <<'PY'
   from app.config import Settings
   from app.services.storage import build_storage

   storage = build_storage(Settings())
   storage.save("check/probe.txt", b"ok")
   assert storage.read("check/probe.txt") == b"ok"
   storage.delete("check/probe.txt")
   print("storage ok")
   PY
   ```

4. **Seed** (optional) — points and demo scenes:

   ```bash
   ./venv/bin/python -m app.seed
   ```

   Seeding is idempotent; set `SEED_DEMO=false` for a real catalogue.

5. **Rotate** the database password and S3 keys in the dashboard after any
   leak, then update Render and the `SUPABASE_DB_URL` secret.

## 7. Operational notes and gotchas

- **Supabase free projects pause after 7 days of inactivity.** A paused project
  stops answering until restored from the dashboard. For a low-traffic public
  deployment either schedule a keep-alive ping (e.g. a daily `/api/health`
  request) or move to Pro. Neon is a drop-in alternative if you prefer
  auto-wake.
- **Free quotas:** ~500 MB database, 1 GB storage, 5 GB egress/month, 50 MB max
  upload. Processed photos are ~0.5–1 MB, so 1 GB is roughly 1000–2000 photos.
  Watch egress if the gallery is popular; thumbnails (480 px) are generated by
  the backend, not by Supabase transforms.
- **Private bucket is intentional.** Nothing is public until the API returns
  it; keep RLS/policies closed and do not expose the bucket through a public
  URL.
- **Session pooler, not transaction pooler.** Port `5432` for Alembic/psycopg;
  `6543` breaks prepared statements.
- **PostGIS must exist before the first deploy.** If the migration fails with
  "extension postgis is not available", enable it in Database → Extensions.
- **Stateless Render service.** No disk, so any instance can be replaced; do
  not write uploads to `/tmp` expecting persistence.
- **First boot is the slow one.** The entrypoint migrates the schema and
  generates/uploads 35 demo photos plus reference frames. On a free Render
  instance (shared CPU) this can take a few minutes before the port opens;
  later restarts only upsert the catalogue.
- **Health probe cost.** `/api/health` performs one put/get/delete against the
  bucket; Render checks it every 30 s. Well inside free operation limits.
- **Free Render instances sleep** after 15 minutes of inactivity and take
  ~30–60 s to wake. The upload queue retries, but use `starter` for a public
  launch.
- **Upload size through the proxy.** Vercel proxies request bodies, but keep
  uploads under ~4.5 MB. The client compresses to ~1600 px / JPEG 0.75
  (typically well under 1 MB). If you raise `MAX_UPLOAD_BYTES`, call the Render
  URL directly and set `CORS_ORIGINS` accordingly.
- **Rate limiting is in-process.** Keep one Render instance, or move the
  limiter to Redis before scaling horizontally.
- **Seeding on every boot** is idempotent: points are upserted, demo images are
  only generated when missing. Set `SEED_DEMO=false` before publishing real
  observations.
- **Backups.** Supabase free has no automatic backups. Schedule
  `pg_dump "$DATABASE_URL"` (or use the dashboard) before schema changes.
- **Security checklist.** Rotate `ADMIN_TOKEN` and `IP_HASH_SALT`, keep HTTPS,
  enable `TRUST_PROXY_HEADERS` only behind a trusted proxy, never expose
  `/api/admin/*` to contributors.
- **Rollback.** Render keeps previous deploys; Vercel rolls back instantly.
  Migrations are forward-only in practice — back up first.

---

## 8. Alternatives

- **Existing Render Postgres.** Delete the Supabase database step, set
  `DATABASE_URL` to the Render connection string (internal if the API is on
  Render, external + `?sslmode=require` otherwise), keep `STORAGE_BACKEND=s3`
  with Supabase Storage or R2, or use a Render disk with
  `STORAGE_BACKEND=local`.
- **Neon** instead of Supabase Postgres: same `DATABASE_URL` pattern, PostGIS
  supported, compute auto-wakes. Pair it with Cloudflare R2 (10 GB free, no
  egress fees) for storage.
- **Cloudflare R2 / Backblaze B2 / MinIO** instead of Supabase Storage: change
  `S3_ENDPOINT_URL`, `S3_REGION` and keys; keep `S3_FORCE_PATH_STYLE=true`.
- **Single host.** `docker compose up` on any VPS (or Oracle Always Free) with
  a TLS reverse proxy remains the cheapest always-on option and needs no
  third-party accounts.

---

## 9. Cost sketch

- Supabase Free: $0, pauses after a week of inactivity; Pro is $25/month.
- Render Free web service: $0, sleeps; Starter is ~$7/month.
- Vercel Hobby: $0 for a non-commercial open project.
- Supabase Storage/R2 overage: cents per GB at this scale.

For a real public service, budget roughly one small VPS per month in total, or
Supabase Pro + Render Starter if you prefer managed operations.
