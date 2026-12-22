# ENG-151792 - Tasks

## Steps

1. Cut branch `ENG-151792` from `origin/main`.
2. Add `import urllib3` to `web-agent/app/worker.py`.
3. Add `_CONNECT_RETRY_DELAYS_SECONDS = (2,) * 5`, `_is_connect_error` and `_request_with_connect_retry` before `process_task`.
4. Replace the `requests.request` call in `process_task` with `_request_with_connect_retry`.
5. Add `web-agent/tests/test_connect_retry.py` (L1).
6. Add `web-agent/tests/integration/` (L2): `mock_target.py`, `flaky_dns.py`, `run_case.py`, `run_all.sh`.
7. Commit and push. Raise the PR.
8. Run the tests. Save the output in `/tmp/evidence/ENG-151792/test-evidence.md`.
9. Read the PR checks and the AI review comments. Fix real defects.

## Commands

L1 (from the repository root):

```sh
python3 -m venv /tmp/evidence/ENG-151792/venv
/tmp/evidence/ENG-151792/venv/bin/pip install requests "urllib3>=2.8" gevent pytest
/tmp/evidence/ENG-151792/venv/bin/python -m pytest web-agent/tests/test_connect_retry.py -v
```

L2 (Docker, local image `armorcode/armorcode-web-agent:latest`):

```sh
export DOCKER_CONFIG=/tmp/evidence/ENG-151792/dockercfg
cd web-agent
sh tests/integration/run_all.sh                 # T3 to T12 with app/worker.py (T0 needs the original file, see below)
git show origin/main:web-agent/app/worker.py > /tmp/evidence/ENG-151792/worker_main.py
WORKER_FILE=/tmp/evidence/ENG-151792/worker_main.py sh tests/integration/run_all.sh T0   # T0 must show the bug
```

Mutation check (T13): replace the `_request_with_connect_retry` call in `process_task` with `requests.request`. Run T3. T3 must fail. Second mutation: make `_is_connect_error` return False. The L1 tests T1, T3, T4, T5 and T8b must fail. Restore the file. `git diff` must be clean.

## Notes

- T10 and T11 (connection reuse, cookie block) belong to C2. They are not in this PR.
- `web-agent/plans/ENG-151792/test-plan.md` stays untracked.
