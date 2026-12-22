# ENG-151792 - HLD: Retry the web agent target call on connect errors

Sir, this file is the review file. Part 1 only ("C1"). No code change outside `web-agent/app/worker.py`.

## 1. Scope

In scope:
- Retry the target call in `process_task` when it fails before any byte reaches the target.
- Retry 2 times. Wait 1 s before retry 1 and 3 s before retry 2.
- Stop the retry when the task expiry is near.
- Add a test setup: unit tests (L1) and image tests (L2).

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
      _request_with_connect_retry 🟡 new
        requests.request          ⚪ unchanged (one call per attempt)
        _is_connect_error         🟡 new
        gevent.sleep              ⚪ existing library
      except RequestException     ⚪ unchanged: statusCode 500, "Agent Side Error: Network error: ..."
```

Only `worker.py` changes. The server sees no difference, except fewer "Agent timed out" results.

## 3. Code flow

Entry point: `worker.process()` calls `worker.process_task(task)` for each task.

1. `process_task` reads `url`, `method`, `expiryTsMs` and builds `encoded_input_data`.
2. `process_task` calls `_request_with_connect_retry(taskId, expiryTime, method, url, headers=..., data=..., stream=True, timeout=..., verify=..., proxies=...)`.
3. `_request_with_connect_retry` calls `requests.request` (attempt 1).
4. On success it returns the response. `process_task` continues as before.
5. On `RequestException` it calls `_is_connect_error(exc)` and reads the time left to expiry.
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
      🔷 🟡 _is_connect_error(exc)?
      ├─ no (ReadTimeout, aborted connection, ChunkedEncodingError, SSLError, ProxyError)
      │      → 🔴 re-raise exc → ⚪ statusCode 500, no retry
      └─ yes (DNS, refused or unreachable, connect timeout)
         🔷 🟡 seconds_left <= delay + 1 ?   (expiry guard)
         ├─ yes → 🔴 re-raise exc → ⚪ statusCode 500, no sleep
         └─ no  → 🟡 log warning, gevent.sleep(delay), next attempt
                  (attempt 1 fails → delay 1 s, attempt 2 fails → delay 3 s, attempt 3 fails → last attempt)
```

`_is_connect_error` tree:

```text
🔷 🟡 exc is requests.exceptions.ConnectTimeout?
├─ yes → 🟢 True
└─ no
   🔷 🟡 reason = exc.args[0].reason (None if no args)
   ├─ reason is urllib3 NewConnectionError (includes NameResolutionError) → 🟢 True
   └─ anything else                                                       → 🔴 False
```

## 5. Pseudo code

```diff
+ constant CONNECT_RETRY_DELAYS = (1, 3)

+ function is_connect_error(exc):
+     if exc is ConnectTimeout: return true
+     reason = exc.args[0].reason if exc has args else none
+     return reason is NewConnectionError          # NameResolutionError is a subclass

+ function request_with_connect_retry(task_id, expiry_ms, method, url, **kwargs):
+     for delay in (1, 3, none):
+         try:
+             return requests.request(method, url, **kwargs)
+         catch RequestException exc:
+             seconds_left = expiry_ms / 1000 - now
+             if delay is none or not is_connect_error(exc) or seconds_left <= delay + 1:
+                 raise exc
+             log warning
+             sleep(delay)

  function process_task(task):
      ...
-     response = requests.request(method, url, ...)
+     response = request_with_connect_retry(task_id, expiry_ms, method, url, ...)
      ...                                  # unchanged
```

## 6. Worked examples

All rows are predictions. Nothing ran when this file was written. The real runs go to `/tmp/evidence/ENG-151792/test-evidence.md`.

| Case | Input | Expected result | Basis | Status |
|---|---|---|---|---|
| Original problem | 1 failed DNS lookup, old code | `statusCode` 500, "Agent timed out" on the server | Evidence: `/tmp/evidence/ENG-150738/root-cause-evidence.md` | Not run |
| T3 | 1 failed lookup, new code | 200 after about 1 s, target gets 1 request | Constructed input | Not run |
| T4 | 2 failed lookups | 200 after about 4 s | Constructed input | Not run |
| T5 | 3 failed lookups | 500 with `NameResolutionError` after about 4 s | Constructed input | Not run |
| T6 | Read timeout | 500, no retry, 1 target request | Constructed input | Not run |
| T7 | Target returns 503 | 503 passed on, no retry | Constructed input | Not run |
| T8 | 5 failed lookups, expiry in 2 s | 500 at once, no sleep | Constructed input | Not run |
| T9 | 1 failed lookup, POST with 1 KB body | 200, target gets the body once | Constructed input | Not run |
| T12 | 1 failed lookup, 600 KB response | 200 and the S3 path (mocked upload URL) | Constructed input | Not run |

## 7. Open decisions

| Id | Question | Options | Recommendation |
|---|---|---|---|
| D6 | The read timeout is not reduced after a retry. A task can run up to 4 s past its expiry. | (a) Keep it, write it as a known limit in the code. (b) Subtract the elapsed time from the read timeout. | (a). The extra time is at most 4 s. (b) adds code for a small gain. |

Decisions D1 to D5 are in `test-plan.md` and are closed: D1(a), D2(b), D4(a), D5(a). D3 is out of scope for now.
