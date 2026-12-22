"""Run one L2 case against worker.process_task (ENG-151792).

Usage: run_case.py <case>   (T0, T3 to T9, T12)
Needs worker.py at /usr/src/app (the agent image, with the file to test mounted over it).
Prints: statusCode, the first 200 characters of output, elapsed seconds, the target log and RESULT.
"""
import logging
import sys
import time

sys.path.insert(0, "/usr/src/app")
sys.path.insert(0, "/tests")
import worker  # noqa: E402  (monkey patches the standard library, so it is imported first)
import flaky_dns  # noqa: E402
import mock_target  # noqa: E402

BASE = "http://rapid7.test:8080"
# case: (fail_n, method, path, body, seconds to expiry, upload_to_ac, expected status, target requests, min s, max s)
CASES = {
    "T0": (1, "GET", "/ok", None, 300, True, 500, 0, 0.0, 1.0),    # original code: one failed lookup stops the task
    "T3": (1, "GET", "/ok", None, 300, True, 200, 1, 1.0, 2.0),
    "T4": (2, "GET", "/ok", None, 300, True, 200, 1, 4.0, 5.0),
    "T5": (3, "GET", "/ok", None, 300, True, 500, 0, 4.0, 5.0),
    "T6": (0, "GET", "/slow?s=5", None, 2, True, 500, 1, 2.0, 3.0),
    "T7": (0, "GET", "/err503", None, 300, True, 503, 1, 0.0, 1.0),
    "T8": (5, "GET", "/ok", None, 2, True, 500, 0, 0.0, 2.0),
    "T9": (1, "POST", "/echo", "x" * 1024, 300, True, 200, 1, 1.0, 2.0),
    "T12": (1, "GET", "/ok?size=600000", None, 300, False, 200, 2, 1.0, 2.0),
}


def main(case: str) -> int:
    fail_n, method, path, body, expiry_s, upload_to_ac, want_status, want_requests, min_s, max_s = CASES[case]
    worker.logger = logging.getLogger("agent")
    logging.basicConfig(level=logging.WARNING, format="agent-log %(levelname)s %(message)s")
    worker.config_dict = {"api_key": "x", "server_url": BASE, "verify_cert": False, "connect_timeout": 15,
                          "inward_proxy": None, "outgoing_proxy": None, "upload_to_ac": upload_to_ac}
    worker.rate_limiter = worker.RateLimiter(25, 15)
    if not upload_to_ac:  # D4(a): mock the upload-url call. The PUT goes to the mock target.
        worker.get_s3_upload_url = lambda task_id: (f"{BASE}/s3put", "signed-get-url")
    mock_target.start()
    flaky_dns.install(fail_n)

    task = {"taskId": f"{case}-task", "url": BASE + path, "method": method, "input": body, "requestHeaders": {},
            "expiryTsMs": round((time.time() + expiry_s) * 1000)}
    started = time.time()
    result = worker.process_task(task)
    elapsed = time.time() - started

    print(f"case={case} statusCode={result.get('statusCode')} elapsed_s={elapsed:.2f} lookups={flaky_dns.lookups}")
    print("output=" + str(result.get("output", ""))[:200].replace("\n", " "))
    print("s3Url=" + str(result.get("s3Url")))
    # Request 1 of the log is the target call. T12 has a second entry: the S3 PUT.
    for entry in mock_target.REQUEST_LOG:
        print("target-log port=%s method=%s path=%s body_len=%s cookie=%s" % entry)
    ok = (result.get("statusCode") == want_status and len(mock_target.REQUEST_LOG) == want_requests
          and min_s <= elapsed <= max_s)
    if case in ("T0", "T5", "T8"):
        ok = ok and "NameResolutionError" in str(result.get("output"))
    if case == "T9":
        ok = ok and mock_target.REQUEST_LOG[0][3] == 1024
    if case == "T12":
        ok = ok and result.get("s3Url") == "signed-get-url"
    print("RESULT: " + ("PASS" if ok else "FAIL") + f" (want status {want_status}, target requests {want_requests}, {min_s}-{max_s} s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
