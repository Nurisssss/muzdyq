# Deploying Muzdyq: Vercel (PWA) + Render (API)

This guide deploys the split production setup:

```
Browser ── HTTPS ──▶ Vercel (static PWA, /api/* rewritten as a proxy)
                          │
                          └──▶ Render web service (FastAPI, Docker)
                                   ├── Render Postgres (PostGIS)
                                   └── Render persistent disk (/var/data)
```

The frontend keeps calling same-origin `/api/...`, so no CORS, API keys or
frontend code changes are required. Vercel rewrites `/api/*` to Render; the
PWA, service worker and offline cache keep working exactly as in the Compose
setup.

Everything below is optional infrastructure: the project still runs with
`docker compose up` on a single host.

---

## 1. Backend on Render

### 1a. Blueprint (fastest)

[`render.yaml`](../render.yaml) creates the database, the Docker web service
and the media disk in one go.

1. Replace the two `https://your-app.vercel.app` placeholders in
   [`render.yaml`](../render.yaml) — or leave them and fix the values in the
   dashboard after deploying the frontend.
2. Push the repository to GitHub/GitLab.
3. Render dashboard → **New → Blueprint** → select the repository → **Apply**.
4. Wait for the first deploy. The container entrypoint runs
   `alembic upgrade head`, seeds 7 points / 8 viewpoints / 35 demo photos, then
   starts Uvicorn on `$PORT`.
5. Copy the service URL, e.g. `https://muzdyq-api.onrender.com`.

### 1b. Manual setup

Create **PostgreSQL** first (Render supports PostGIS on PostgreSQL 13+; the
migration runs `CREATE EXTENSION IF NOT EXISTS postgis`):

- Name: `muzdyq-db`, database `muzdyq`, user `muzdyq`, same region as the API.
- Use a paid plan for anything beyond a short-lived demo; free databases expire.

Then **New → Web Service → Docker**:

| Setting | Value |
| --- | --- |
| Repository | this repo |
| Dockerfile path | `./backend/Dockerfile` |
| Docker build context | `./backend` |
| Health check path | `/api/health` |
| Instance type | Starter or larger (required for a disk) |
| Disk | name `muzdyq-media`, mount `/var/data`, 1 GB |

The service does **not** need a custom start command: `backend/Dockerfile` uses
`entrypoint.sh`, which honours Render's `PORT`, applies migrations and seeds
idempotently.

### Environment variables

| Variable | Value | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | `production` | |
| `DATABASE_URL` | Render's connection string | `postgres://` / `postgresql://` is normalised to the bundled psycopg 3 driver automatically |
| `MEDIA_ROOT` | `/var/data/media` | Must be inside the mounted disk |
| `AUTO_CREATE_SCHEMA` | `false` | Alembic owns the schema |
| `SEED_ON_STARTUP` | `true` | Safe: upserts, demo images only when missing |
| `SEED_DEMO` | `true` for a demo, `false` for real data | Synthetic photos are labelled |
| `ADMIN_TOKEN` | long random string | **Required** for `/api/admin/*`; never ship the default |
| `IP_HASH_SALT` | long random string | Rate-limit hashing salt; rotate if leaked |
| `TRUST_PROXY_HEADERS` | `true` | Render terminates TLS; use `X-Forwarded-For` for limits |
| `PUBLIC_BASE_URL` | `https://your-app.vercel.app` | Absolute photo/export links (frontend proxy) |
| `CORS_ORIGINS` | `https://your-app.vercel.app` | Not strictly needed with rewrites, but harmless |
| `UPLOAD_LIMIT_PER_HOUR` | `40` | |
| `UPLOAD_LIMIT_PER_MINUTE` | `6` | |
| `STORAGE_BACKEND` | `local` | `s3` also works, see below |

Generate secrets locally:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

If you want object storage instead of a disk, set `STORAGE_BACKEND=s3` plus the
`S3_*` variables, add `boto3` to `backend/requirements.txt` and redeploy. The
S3 adapter works with AWS S3, Cloudflare R2, Backblaze B2 and MinIO.

### 1c. Verify the API

```bash
curl -s https://muzdyq-api.onrender.com/api/health
# {"status":"ok", ..., "counts":{"points":7,"viewpoints":8,"photos":35,...}}
```

Open `https://muzdyq-api.onrender.com/docs` for Swagger UI.

---

## 2. Frontend on Vercel

1. Vercel → **Add New → Project** → import the same repository.
2. Set **Root Directory** to `frontend`. Vercel then reads
   [`frontend/vercel.json`](../frontend/vercel.json).
3. Framework preset: **Vite**. Build `npm run build`, output `dist`,
   Node 22 (Vercel's default is fine).
4. Replace `REPLACE-WITH-YOUR-SERVICE.onrender.com` in `vercel.json` (four
   rewrites) with your Render hostname, commit and push.
   Alternatively configure the same four rewrites in
   **Project → Settings → Rewrites** and delete them from `vercel.json`.
5. Deploy.

`vercel.json` also provides:

- SPA fallback so `/p/:slug/:viewpointId` and other client routes work on
  refresh;
- security headers (nosniff, DENY framing, no-referrer, camera-only
  permissions, HSTS);
- `sw.js` and `manifest.webmanifest` revalidated on every visit, hashed
  `/assets/*` cached immutably.

With **Root Directory = `frontend`**, the backend is not part of the Vercel
build, so the 7-point seed and OpenCV are never shipped to the edge.

---

## 3. Close the loop

1. Open the Vercel URL. The map should load the 7 seeded points and 35 demo
   photos served through `/api/*`.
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

4. Check offline behaviour: load the app once, switch DevTools to offline,
   reload — the shell and the last point catalogue are served by the service
   worker.
5. Check exports:
   `https://your-app.vercel.app/api/export/photos.geojson` and the ZIP.
6. Admin endpoints must reject anonymous calls:

```bash
curl -i https://your-app.vercel.app/api/admin/stats
# 401 without X-Admin-Token
```

---

## 4. Operational notes and gotchas

- **Port binding.** Render injects `PORT`. `entrypoint.sh` and the Docker
  healthcheck both read it; Compose leaves it unset and keeps port 8000.
- **Managed database URLs.** `postgres://` and `postgresql://` are rewritten to
  `postgresql+psycopg://` in `app/config.py`, so Render's connection string
  works without edits.
- **PostGIS.** The first migration enables the extension. If your database
  user cannot create extensions, enable PostGIS once via the Render psql
  console (`CREATE EXTENSION postgis;`) and redeploy.
- **Media persistence.** Without a disk, photos survive while the instance runs
  and disappear on deploy/restart. Use the disk (paid) or S3-compatible storage
  for anything real.
- **Free-tier cold starts.** Render free web services spin down; the first
  request can take ~30–60 s and may time out the PWA's first load. The upload
  queue retries, but use a paid instance for a public launch.
- **Upload size through the proxy.** Vercel forwards request bodies, but
  serverless body limits (~4.5 MB) are a good ceiling to keep in mind. The
  client already compresses to ~1600 px / JPEG 0.75 (typically well under
  1 MB). If you raise `MAX_UPLOAD_BYTES`, call the Render URL directly instead
  of the proxy and set `CORS_ORIGINS` accordingly.
- **Rate limiting is in-process.** Keep a single Render instance, or move the
  limiter to Redis before scaling horizontally.
- **Seeding on every boot.** `SEED_ON_STARTUP=true` is idempotent: points are
  upserted, demo images only generated when missing. Set `SEED_DEMO=false`
  before publishing real observations.
- **Security checklist.** Rotate `ADMIN_TOKEN` and `IP_HASH_SALT`, keep HTTPS,
  leave `TRUST_PROXY_HEADERS=true` only behind a trusted proxy, and do not
  expose `/api/admin/*` to contributors.
- **Rollback.** Render keeps previous deploys (dashboard → Rollback); Vercel
  supports instant rollback to a previous deployment. Database migrations are
  forward-only in practice — take a backup before schema changes.
- **Custom domains.** Add them in both dashboards, then update
  `PUBLIC_BASE_URL` and `CORS_ORIGINS`.

---

## 5. Cost sketch

- Render Postgres basic + Starter web service + 1 GB disk: roughly the price of
  one small VPS, billed monthly.
- Vercel Hobby is enough for a demo; Pro for a public service with custom
  domains and higher limits.
- A single `docker compose` host remains the cheapest option and needs no
  third-party accounts.
