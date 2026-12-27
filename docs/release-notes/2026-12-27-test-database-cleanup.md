# Backend tests no longer leave databases behind on the local MongoDB

PR: #1297

## What changed
- Tests that build a throwaway database on a real MongoDB dropped it in teardown. A test that hit the 120s timeout, or a run that was killed, never reached teardown, so the database stayed. One developer machine had collected 839 of them (about 350,000 files), which slowed MongoDB and made more tests time out.
- Each throwaway database now has a small helper process that drops it when the test process ends, however it ends (`backend/v2/tests/contract/scratch_database.py`). The timeout settings are unchanged.

## Deploy notes
None. Tests only.

## Risk / rollback
- Existing leftovers are not removed. Drop local databases whose names start with `zz_` once.
- Rollback: revert the PR.
