# Postgres Enablement Checklist

Updated: 2026-05-23

## Purpose

Use this checklist before enabling:

```env
LANGGRAPH_CHECKPOINTER=postgres
```

The goal is to avoid a false-positive deployment where:

- the code path exists
- but the runtime host still cannot import or use the Postgres saver correctly

## Readiness Checklist

### 1. Python dependency layer

Confirm these packages are installed in the active environment:

- `langgraph-checkpoint-postgres`
- `psycopg`
- `psycopg-pool`

These packages are listed in `requirements.txt`.

### 2. libpq availability

`psycopg` cannot be imported when no `libpq` wrapper is available on the host.

Before enabling Postgres mode, confirm one of these is true:

- `psycopg_c` is available
- `psycopg_binary` is available
- system `libpq` is installed and discoverable

If not, Postgres checkpointer creation will fail fast.

### 3. DSN availability

Confirm one of these environment variables is set:

- `LANGGRAPH_POSTGRES_DSN`
- `DATABASE_URL`

Preferred:

- `LANGGRAPH_POSTGRES_DSN`

Expected format:

```env
LANGGRAPH_POSTGRES_DSN=postgresql://db.example.invalid:5432/dbname
```

### 4. Database provisioning

Confirm the target Postgres instance is ready for checkpoint persistence:

- database exists
- network path is reachable
- credentials are valid
- TLS/SSL mode is decided if required by the environment

### 5. Migration/setup ownership

The Postgres saver requires `setup()` to run successfully.

Confirm:

- the app/runtime is allowed to create required checkpoint tables
- or an initialization step is defined before production traffic hits the runtime

### 6. Fallback policy

Current project rule:

- `memory/sqlite` may be acceptable for local development
- `postgres` must fail fast if unavailable
- production should not silently fall back to `MemorySaver`

Before rollout, confirm operators accept that behavior.

### 7. Runtime metadata policy

Current state:

- graph checkpoint persistence can move to Postgres first
- runtime/session metadata still lives in JSON files

Before deployment, confirm whether this is acceptable for v1:

- yes: proceed with checkpoint-only Postgres rollout
- no: plan metadata-store migration first

## Smoke Validation Steps

Run these after environment setup:

1. start a runtime in Postgres mode
2. confirm checkpoint setup does not fail
3. verify `start -> interrupt -> resume approved`
4. verify `pending`
5. verify repeated resume on `completed` is blocked
6. verify repeated resume on `error` is blocked

Suggested smoke command:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\integration\test_workflow_resume_postgres.py -q
```

## Failure Signals To Watch

If rollout is not ready, the most likely failures are:

- missing DSN
- `psycopg/libpq` import error
- Postgres connection/authentication error
- saver `setup()` failure

These should be treated as deployment blockers, not downgraded to memory mode.

## Related Files

- `docs/technical/postgres_runtime_diagnostics.md`
- `backend/graph/checkpointer.py`
- `tests/unit/test_checkpointer.py`

## Summary

Do not enable Postgres mode just because the factory path exists. Enable it only after DSN, `libpq`, database access, and saver setup behavior are all confirmed in the target environment.
