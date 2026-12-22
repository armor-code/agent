# ENG-151792 - HLD: Retry the web agent target call on DNS errors

Sir, this file is the review file. Part 1 only ("C1"). No code change outside `web-agent/app/worker.py`.

## 1. Scope

In scope:
- Retry the target call in `process_task` when the host name lookup fails (DNS). No byte reaches the target in this case.
- The check is the urllib3 class `NameResolutionError`. Every `socket.gaierror` code (`EAI_NONAME`, `EAI_AGAIN`, `EAI_FAIL`, `EAI_NODATA`) arrives as this class (Evidence: `/tmp/evidence/ENG-151792/probe3.out`).
- Retry 5 times. Wait a fixed 2 s before each retry. The total sleep time is at most 10 s. (Decision D1, per Sir, 2026-12-22.)
- No exponential backoff. A 2, 4, 8, 16, 32 backoff would wait 62 s, which is too long.
- Stop the retry when the task expiry is near.
- Add a test setup: unit tests (L1) and image tests (L2).

Out of scope on purpose (per Sir, 2026-12-22: "we need to handle only dns failures"):
- Connection refused or unreachable (`NewConnectionError` that is not `NameResolutionError`).
- Connect timeout (`ConnectTimeout`).
- Read timeout, aborted connection, `ChunkedEncodingError`, `SSLError`, `ProxyError` and any HTTP status.
- Why: the Illumina failures are DNS. In the Dec 8 agent log, 12 of the 14 network errors are `NameResolutionError`. The other 2 are "Host is unreachable" at 20:12, during an agent restart window. Basis: Evidence, `/tmp/evidence/ENG-150738/root-cause-evidence.md`, row D4.

Out of scope:
- The shared `requests.Session` and the cookie block ("C2"). A later PR owns it (decision D2(b)).
- The server retry in java-utils `http-teleport-cache`.
- The DNS setup of the customer.
- End-to-end test against QA (L3, decision D3).
- Any new CLI flag or config key.

Tickets: ENG-150738 (customer Illumina), ENG-151791 (analysis), ENG-151792 (this work).

## 2. HLD

```text
Agent main loop
  process()                       ⚪ unchanged
    process_task(task)            🟡 changed: calls the new helper
      _request_with_dns_retry     🟡 new
        requests.request          ⚪ unchanged (one call per attempt)
        _is_dns_error             🟡 new
        gevent.sleep              ⚪ existing library
      except RequestException     ⚪ unchanged: statusCode 500, "Agent Side Error: Network error: ..."
```

Only `worker.py` changes. The server sees no difference, except fewer "Agent timed out" results.

## 3. Code flow

Entry point: `worker.process()` calls `worker.process_task(task)` for each task.

1. `process_task` reads `url`, `method`, `expiryTsMs` and builds `encoded_input_data`.
2. `process_task` calls `_request_with_dns_retry(taskId, expiryTime, method, url, headers=..., data=..., stream=True, timeout=..., verify=..., proxies=...)`.
3. `_request_with_dns_retry` calls `requests.request` (attempt 1).
4. On success it returns the response. `process_task` continues as before.
5. On `RequestException` it calls `_is_dns_error(exc)` and reads the time left to expiry.
6. If it can retry, it logs a warning, calls `gevent.sleep(delay)` and goes to step 3.
7. If it cannot retry, it re-raises the same exception.
8. `process_task` catches `requests.exceptions.RequestException`. It sets `statusCode` 500 and `output` "Agent Side Error: Network error: ...". This is the old behaviour.

## 4. Decision tree

| Key | Meaning |
|---|---|
| 🔷 | Decision |
| 🟢 | Leaf with a result (response returned) |
| 🔴 | Leaf with a failure (exception raised, `statusCode` 500) |
| 🟡 | New or changed |
| ⚪ | Unchanged |

```text
🔷 🟡 requests.request returns?
├─ yes (any HTTP status, also 503)  → 🟢 return the response, no retry
└─ no: RequestException `exc`
   🔷 🟡 is this the last attempt (delay is None)?
   ├─ yes → 🔴 re-raise exc → ⚪ process_task sets statusCode 500
   └─ no
      🔷 🟡 _is_dns_error(exc)?
      ├─ no (refused or unreachable, ConnectTimeout, ReadTimeout, aborted connection,
      │      ChunkedEncodingError, SSLError, ProxyError)
      │      → 🔴 re-raise exc → ⚪ statusCode 500, no retry
      └─ yes (NameResolutionError: the host name lookup failed)
         🔷 🟡 seconds_left <= delay + 1 ?   (expiry guard: with delay 2, a retry needs seconds_left > 3)
         ├─ yes → 🔴 re-raise exc → ⚪ statusCode 500, no sleep
         └─ no  → 🟡 log warning, gevent.sleep(delay), next attempt
                  (attempts 1 to 5 fail → wait 2 s each; attempt 6 fails → last attempt, delay is None)
```

`_is_dns_error` tree:

```text
🔷 🟡 reason = exc.args[0].reason (None if no args)
├─ reason is urllib3 NameResolutionError → 🟢 True
└─ anything else (plain NewConnectionError, ConnectTimeout, ReadTimeout, ...) → 🔴 False
```

## 5. Pseudo code

```diff
+ constant DNS_RETRY_DELAYS = (2, 2, 2, 2, 2)      # 5 retries, fixed 2 s

+ function is_dns_error(exc):
+     reason = exc.args[0].reason if exc has args else none
+     return reason is NameResolutionError         # narrow class, not NewConnectionError

+ function request_with_dns_retry(task_id, expiry_ms, method, url, **kwargs):
+     for delay in (2, 2, 2, 2, 2, none):               # 6 attempts in total
+         try:
+             return requests.request(method, url, **kwargs)
+         catch RequestException exc:
+             seconds_left = expiry_ms / 1000 - now
+             if delay is none or not is_dns_error(exc) or seconds_left <= delay + 1:
+                 raise exc
+             log warning
+             sleep(delay)

  function process_task(task):
      ...
-     response = requests.request(method, url, ...)
+     response = request_with_dns_retry(task_id, expiry_ms, method, url, ...)
      ...                                  # unchanged
```

## 6. Worked examples

All rows are predictions. Nothing ran when this file was written. The real runs go to `/tmp/evidence/ENG-151792/test-evidence.md`.

| Case | Input | Expected result | Basis | Status |
|---|---|---|---|---|
| Original problem | 1 failed DNS lookup, old code | `statusCode` 500, "Agent timed out" on the server | Evidence: `/tmp/evidence/ENG-150738/root-cause-evidence.md` | Not run |
| T0 | 1 failed lookup, old code from `origin/main` | `statusCode` 500 with `NameResolutionError`, 0 target requests | Constructed input | Not run |
| T3 | 1 failed lookup, new code | 200 after about 2 s, target gets 1 request | Constructed input | Not run |
| T4 | 2 failed lookups | 200 after about 4 s | Constructed input | Not run |
| T5 | 5 failed lookups | 200 after about 10 s (the 5th retry succeeds) | Constructed input | Not run |
| T5b | 6 failed lookups | 500 with `NameResolutionError` after about 10 s | Constructed input | Not run |
| T6 | Read timeout | 500, no retry, 1 target request | Constructed input | Not run |
| T7 | Target returns 503 | 503 passed on, no retry | Constructed input | Not run |
| T8 | Failing lookups, expiry in 3 s | 500 at once, no sleep (`seconds_left` 3 is not above 3) | Constructed input | Not run |
| T8b | Failing lookups, expiry in 7 s | 2 retries, then 500 after about 4 s (`seconds_left` is about 3 at the third failure) | Constructed input | Not run |
| T9 | 1 failed lookup, POST with 1 KB body | 200 after about 2 s, target gets the body once | Constructed input | Not run |
| T12 | 1 failed lookup, 600 KB response | 200 and the S3 path (mocked upload URL) | Constructed input | Not run |
| T14 | Connection refused (closed local port) | 500 at once, no retry, no sleep | Constructed input | Not run |
| L1 | `ConnectTimeout` and plain `NewConnectionError` | `_is_dns_error` is false, 1 attempt, no sleep | Constructed input | Not run |

## 7. Open decisions

| Id | Question | Options | Recommendation |
|---|---|---|---|
| D6 | The read timeout is not reduced after a retry. The task can end later than the old code. How much? | (a) Keep it. State the limit in the code and in the PR. (b) Pass the remaining time to each attempt as the read timeout. | Sir decides. The case is now small, so (a) is enough. (b) adds a few lines. |

Numbers for D6. Basis: Code (reasoning from `_request_with_dns_retry`). Status: Not run.
- The added time is 5 sleeps of 2 s (10 s) plus the time of the failed lookups.
- The time of a failed lookup is not measured. A musl lookup that times out can take several seconds for each attempt.
- The expiry guard is the upper limit: an attempt starts only when more than 1 s is left.

Decisions D1 to D5 are in `test-plan.md` and are closed: D1 is "5 retries, fixed 2 s, DNS errors only, per Sir, 2026-12-22". D2(b), D4(a) and D5(a) are unchanged. D3 is out of scope for now.
