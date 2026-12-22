# ENG-151792 - Design: Retry the web agent target call on connect errors

## Problem

One failed DNS lookup on the target call ends the task. `process_task` sets `statusCode` 500. The server turns it into "Agent timed out". The whole scan pull stops. About 0.5 to 2 percent of calls fail on the Illumina host (ENG-150738).

## Change

File: `web-agent/app/worker.py`. Functions: `_is_connect_error` (new), `_request_with_connect_retry` (new), `process_task` (one call replaced). Import: `import urllib3`.

Current code in `process_task`:

```python
response: requests.Response = requests.request(method, url, headers=headers, data=encoded_input_data, stream=True,
                                               timeout=(config_dict.get('connect_timeout', 15), timeout), verify=config_dict.get('verify_cert'),
                                               proxies=config_dict['inward_proxy'])
```

Proposed code:

```python
response: requests.Response = _request_with_connect_retry(taskId, expiryTime, method, url, headers=headers, data=encoded_input_data, stream=True,
                                                          timeout=(config_dict.get('connect_timeout', 15), timeout), verify=config_dict.get('verify_cert'),
                                                          proxies=config_dict['inward_proxy'])
```

New helpers: see the diff of this PR. `_CONNECT_RETRY_DELAYS_SECONDS = (1, 3)`.

## Facts checked in the agent image

Image `armorcode/armorcode-web-agent:latest`, id `sha256:44a13c399222d034663112856a4b9048f09a014b28a9738524921521854869da`. Python 3.12.15, requests 2.34.2, urllib3 2.8.0, gevent 26.9.0.

| Error | Exception from `requests` | Retried |
|---|---|---|
| DNS failure | `ConnectionError`, `MaxRetryError.reason` is `NameResolutionError` | Yes |
| Port refused | `ConnectionError`, reason is `NewConnectionError` | Yes |
| Connect timeout | `ConnectTimeout` | Yes |
| Read timeout | `ReadTimeout` | No |
| Connection reset after connect | `ConnectionError`, first arg is `ProtocolError` | No |
| TLS error | `SSLError`, reason is `SSLError` | No |
| Proxy connect error | `ProxyError`, reason is `ProxyError` | No |

A retry is safe for POST. All retried errors happen before the TCP connection exists, so no byte of the request reaches the target. `data` is bytes, so it can be sent again.

## Before and after

| | Before | After |
|---|---|---|
| 1 failed lookup | `statusCode` 500 at once | 200 after 1 s |
| 3 failed lookups | `statusCode` 500 at once | 500 after 4 s, same output text |
| Read timeout | 500 | 500, no retry |
| Target returns 503 | 503 passed on | 503 passed on |

## Risks

| Risk | Effect | Control |
|---|---|---|
| Retry sleeps while the task is near expiry | Task result arrives late | Guard: no retry when `seconds_left <= delay + 1` |
| Read timeout is not reduced after a retry | Task can run up to 4 s past expiry | Known limit, written in the code (decision D6) |
| The target gets a duplicate request | Duplicate side effect on POST | Not possible: the error happens before the connection exists |
| Longer task time on a dead target | Each task waits up to 4 s more | Only on connect errors. The wait is at most 4 s for each task |
| `exc.args[0].reason` shape changes in a future urllib3 | Retry stops working, old behaviour returns | Unit tests T1 and T2 use real exceptions and fail on a shape change |
