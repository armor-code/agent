# ENG-151792 - Design: Retry the web agent target call on DNS errors

## Problem

One failed DNS lookup on the target call ends the task. `process_task` sets `statusCode` 500. The server turns it into "Agent timed out". The whole scan pull stops. About 0.5 to 2 percent of calls fail on the Illumina host (ENG-150738).

## Change

File: `web-agent/app/worker.py`. Functions: `_is_dns_error` (new, true only for `NameResolutionError`), `_request_with_dns_retry` (new), `process_task` (one call replaced). Import: `import urllib3`.

Current code in `process_task`:

```python
response: requests.Response = requests.request(method, url, headers=headers, data=encoded_input_data, stream=True,
                                               timeout=(config_dict.get('connect_timeout', 15), timeout), verify=config_dict.get('verify_cert'),
                                               proxies=config_dict['inward_proxy'])
```

Proposed code:

```python
response: requests.Response = _request_with_dns_retry(taskId, expiryTime, method, url, headers=headers, data=encoded_input_data, stream=True,
                                                          timeout=(config_dict.get('connect_timeout', 15), timeout), verify=config_dict.get('verify_cert'),
                                                          proxies=config_dict['inward_proxy'])
```

New helpers: see the diff of this PR. `_DNS_RETRY_DELAYS_SECONDS = (2,) * 5`: 5 retries, a fixed wait of 2 s before each retry (decision D1, per Sir, 2026-12-22). The total sleep time is at most 10 s. There is no exponential backoff. Per Sir, 2026-12-22: only DNS failures are retried.

## Facts checked in the agent image

Image `armorcode/armorcode-web-agent:latest`, id `sha256:44a13c399222d034663112856a4b9048f09a014b28a9738524921521854869da`. Python 3.12.15, requests 2.34.2, urllib3 2.8.0, gevent 26.9.0.

| Error | Exception from `requests` | Retried |
|---|---|---|
| DNS failure (`EAI_NONAME`, `EAI_AGAIN`, `EAI_FAIL`, `EAI_NODATA`) | `ConnectionError`, `MaxRetryError.reason` is `NameResolutionError` | Yes |
| Port refused | `ConnectionError`, reason is `NewConnectionError` | No |
| Connect timeout | `ConnectTimeout` | No |
| Read timeout | `ReadTimeout` | No |
| Connection reset after connect | `ConnectionError`, first arg is `ProtocolError` | No |
| TLS error | `SSLError`, reason is `SSLError` | No |
| Proxy connect error | `ProxyError`, reason is `ProxyError` | No |

Source: `/tmp/evidence/ENG-151792/probe2.py` and `/tmp/evidence/ENG-151792/probe3.py` (Basis Evidence). All four `gaierror` codes arrive as `NameResolutionError`. `NameResolutionError` is a subclass of `NewConnectionError`, so the check uses the narrow class.

Refused, unreachable and connect timeout are out of scope on purpose. The Illumina failures are DNS: 12 of the 14 network errors in the Dec 8 log. The other 2 were "Host is unreachable" during an agent restart window.

A retry is safe for POST. A DNS failure happens before the TCP connection exists, so no byte of the request reaches the target. `data` is bytes, so it can be sent again.

## Before and after

| | Before | After |
|---|---|---|
| 1 failed lookup | `statusCode` 500 at once | 200 after 2 s |
| 5 failed lookups | `statusCode` 500 at once | 200 after 10 s |
| 6 failed lookups | `statusCode` 500 at once | 500 after 10 s, same output text |
| Connection refused | 500 | 500, no retry |
| Connect timeout | 500 | 500, no retry |
| Read timeout | 500 | 500, no retry |
| Target returns 503 | 503 passed on | 503 passed on |

## Risks

| Risk | Effect | Control |
|---|---|---|
| Retry sleeps while the task is near expiry | Task result arrives late | Guard: no retry when `seconds_left <= delay + 1`. With delay 2, a retry needs `seconds_left` above 3. |
| Read timeout is not reduced after a retry (decision D6) | The task ends later than before by 10 s of sleeps plus the time of the failed lookups. The lookup time is not measured. | Known limit, written in the code. The case is small. Sir decides whether to pass the remaining time as the read timeout. |
| The target gets a duplicate request | Duplicate side effect on POST | Not possible: a DNS failure happens before the connection exists |
| Refused and unreachable hosts are not retried | A short network fault of that type still gives a 500 | Out of scope on purpose, per Sir |
| `exc.args[0].reason` shape changes in a future urllib3 | Retry stops working, old behaviour returns | Unit tests use real exceptions and fail on a shape change |
