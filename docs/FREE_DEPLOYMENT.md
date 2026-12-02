# Free deployment

The frontend runs on Vercel. The original Python API runs on a **free Render web service**, with durable inputs and history in a **separate free Supabase project**. This branch does not require a Render disk or a paid database. Deploy this branch explicitly; do not merge into the default branch without the owner's approval.

## Backend configuration

- Repository: `https://github.com/Varad2812/OptiSlot`
- Branch: `codex/free-supabase-backend`
- Runtime: Python; `PYTHON_VERSION=3.11.18`
- Region: Singapore; compute plan: `free`; automatic deploys: disabled
- Backend: `https://optislot-api-free.onrender.com`
- Build: `python -m pip install uv==0.13.9 && uv sync --project backend --frozen --no-dev`
- Start: `backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port $PORT --workers 1`
- Environment: `PYTHONUNBUFFERED=1`; `OPTISLOT_DATABASE_URL` stored only as a server-side secret.

The connection uses Supabase's transaction pooler, port 6543, and the restricted `optislot_backend` login. TLS verifies the server hostname and the bundled public Supabase CA certificate. Prepared statements are disabled for transaction-pooler compatibility. The runtime role can access only the private `optislot` application schema. Browser/anonymous Supabase roles have no access to it.

The adapter is opt-in. Without `OPTISLOT_DATABASE_URL`, the existing SQLite store and `OPTISLOT_DB` setting continue to work. The UI, HTTP routes, allocator, verifier, rule sets, and stored input bytes are unchanged. Outputs are recomputed from those inputs, as before. Requests use a database transaction and shared advisory lock; cached project state refreshes when another process changes stored data.

Vercel forwards `/api/:path*` to the deployed backend before its existing frontend route. No database credential belongs in Vercel, frontend environment variables, source code, or this document.

## Existing SQLite data

No original saved OptiSlot database was located on the owner's computer. The initial cloud data is the **bundled sample**, copied from a separate verification database. This does not migrate previously saved personal projects.

For a future **empty** target schema, run from `backend/` with the connection URL supplied securely in `OPTISLOT_DATABASE_URL`:

```sh
python -m store.import_sqlite /absolute/path/to/original/optislot.db
```

The importer opens the source read-only, snapshots it with SQLite's backup API, checks integrity and input SHA-256 hashes, then verifies every imported table's count and content checksum before committing. It refuses to overwrite or merge any nonempty target. Do not delete existing cloud records to work around that check; use a separate staging schema and review a merge if an original database is found later.

## Verification

The existing SQLite API/contract/self-healing/revision tests pass. Opt-in checks in `backend/tests/test_postgres_storage.py` exercise the same API tests against Postgres, byte/hash parity, restart recovery, cache refresh across instances, concurrent updates, rollback, and refusal to overwrite cloud records. Set `OPTISLOT_POSTGRES_TEST_URL` to an isolated test target to run them. Test writes use disposable UUID projects; cleanup deletes only those test-created projects.

## Free-service limits

[Render's free service](https://render.com/docs/free) sleeps after inactivity and has limited CPU and memory. The first request after sleep can take about a minute. Supabase's free plan also has quotas and may pause inactive projects. Saved database inputs persist independently of the Render instance; local Render files do not. Large workloads can be slower or exceed free compute limits.

[Vercel proxy requests](https://vercel.com/docs/limits#proxied-request-timeout) have a 120-second timeout. That hosting limit applies even though the original API accepts longer operations locally. No paid upgrade or keep-alive service is configured.
