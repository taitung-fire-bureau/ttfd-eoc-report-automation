# Postgres Runtime Diagnostics

Updated: 2026-04-14

## Purpose

Use this guide when Postgres checkpointer mode does not start cleanly.

It complements:

- `docs/technical/postgres_enablement_checklist.md`

This file is specifically for troubleshooting.

## Most Common Failure Modes

### 1. Missing DSN

Symptom:

- `postgres checkpointer requested but LANGGRAPH_POSTGRES_DSN/DATABASE_URL is empty`

Meaning:

- Postgres mode was requested
- but no connection string was provided

Fix:

- set `LANGGRAPH_POSTGRES_DSN`
- or set `DATABASE_URL`

### 2. psycopg/libpq import failure

Symptom:

- `postgres checkpointer requested but postgres saver is unavailable`
- or underlying import text containing:
  - `no pq wrapper available`
  - `libpq library not found`

Meaning:

- Python package import succeeded only partway
- but the runtime host still cannot load a usable psycopg backend

Example error output:

```text
no pq wrapper available.
Attempts made:
- couldn't import psycopg 'c' implementation
- couldn't import psycopg 'binary' implementation
- couldn't import psycopg 'python' implementation: libpq library not found
```

Typical fixes:

- install `psycopg_binary`
- or make sure system `libpq` is installed and on the host path
- or use a runtime image that already bundles PostgreSQL client libraries

### 3. Postgres connection/auth failure

Symptom:

- connection refused
- authentication failed
- DNS/host not found
- SSL mode mismatch

Meaning:

- the saver can import
- but the target database is not reachable or not accepting the connection

Fix:

- verify DSN host/port
- verify credentials
- verify network rules
- verify SSL/TLS requirements

### 4. Saver setup failure

Symptom:

- startup fails during `setup()`

Meaning:

- the runtime connected to Postgres
- but cannot create or migrate checkpoint tables

Fix:

- confirm DB user permissions
- confirm migrations/setup ownership
- if needed, run initialization before runtime traffic

## Recommended Diagnostic Order

Check in this order:

1. Is `LANGGRAPH_CHECKPOINTER=postgres` actually set?
2. Is `LANGGRAPH_POSTGRES_DSN` or `DATABASE_URL` present?
3. Can `langgraph.checkpoint.postgres` be imported?
4. Does psycopg still report `no pq wrapper available`?
5. Can the host reach the Postgres instance?
6. Can `setup()` succeed?

## Useful Local Checks

### Check DSN presence

```powershell
Get-ChildItem Env:LANGGRAPH_POSTGRES_DSN
Get-ChildItem Env:DATABASE_URL
```

### Check psycopg/Postgres saver import

```powershell
@'
import importlib

for module in [
    "psycopg",
    "langgraph.checkpoint.postgres",
]:
    try:
        importlib.import_module(module)
        print(f"{module}: OK")
    except Exception as exc:
        print(f"{module}: FAIL -> {exc}")
'@ | .\.venv\Scripts\python.exe -
```

### Run Postgres smoke test

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_workflow_resume_postgres.py -q
```

Expected behavior:

- environment ready: smoke test runs
- environment not ready: smoke test skips cleanly

## Interpretation Guide

### If smoke test skips

This usually means:

- no DSN is set
- or Postgres saver import is still unavailable

This is an environment-prep issue, not a workflow logic failure.

### If smoke test fails

This usually means:

- runtime logic reached Postgres mode
- but checkpoint persistence or resume behavior still has a real problem

This should be treated as a higher-priority runtime issue.

## Project Policy

For Postgres mode:

- fail fast
- do not silently downgrade to memory
- treat environment failures as deployment blockers

## Related Files

- `backend/graph/checkpointer.py`
- `tests/unit/test_checkpointer.py`
- `tests/integration/test_workflow_resume_postgres.py`
- `docs/technical/postgres_enablement_checklist.md`

## Summary

When Postgres mode fails, first determine whether it is a configuration issue, a `psycopg/libpq` issue, or a real runtime logic issue. This guide exists to keep those three failure classes separate.
