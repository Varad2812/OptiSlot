# Hosting the existing app with SQLite

The frontend remains on Vercel. The existing FastAPI backend runs as one Render
service with one Uvicorn worker. A persistent disk is mounted at
`/var/data/optislot`, and the existing `OPTISLOT_DB` setting points to
`/var/data/optislot/optislot.db`. The SQLite storage implementation, allocator,
verifier, API contract, and frontend are unchanged.

`render.yaml` describes the backend service. It uses the deployment branch and
disables automatic deployments. Creating the paid service and disk requires the
owner's cost approval. Confirm the current price in Render before creating them.

## Existing saved data

Do not replace an existing database on the persistent disk. If an original local
OptiSlot database is available, make a consistent copy with SQLite's backup API
(which includes committed changes in its WAL), run `PRAGMA quick_check`, and
compare table counts and stored input SHA-256 values before transferring it.
Keep the original local database intact. Import the verified copy before the
backend first starts; do not overwrite a database created by a running service.

The source repository excludes `projects/optislot.db`. A newly created disk
therefore starts with the app's bundled demo unless a verified existing database
has been transferred first. No existing local records have been copied merely
by deploying this repository.

## Connecting the frontend

Once the backend is healthy at its actual Render URL, add a top-level rewrite
before the frontend catch-all in `vercel.json`: route `/api/:path*` to the
backend's `/api/:path*`. Use the URL returned by Render, not a guessed hostname.
This keeps the frontend's existing same-origin API requests unchanged.

Verify `/api/health`, the demo project, allocation, verification, and workbook
downloads through the Vercel URL. Restart the backend and verify that input
bytes, their stored hashes, project state, and recomputed output hashes survive.
Switch the live frontend only after those checks pass. Do not update or merge
the default Git branch without the owner's explicit confirmation.
