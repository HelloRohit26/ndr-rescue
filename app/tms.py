"""TMS client: retries, rate limit, pagination, idempotent writes. Plan step 3.

Every call to Dellivery's TMS goes through TMSClient._request, so the rules
for retries and rate limits live in one place.
"""
import os
import random
import threading
import time
import uuid
from collections import deque
from urllib.parse import quote

import httpx

DEFAULT_BASE_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
MAX_ATTEMPTS = 6
POLL_RESERVE = 10  # requests per minute that polling leaves free for customers


class TMSError(Exception):
    """Base class for every TMS problem."""


class TMSRejected(TMSError):
    """The TMS said no (4xx). Sending the same request again will not help."""

    def __init__(self, status_code, body):
        # The body may repeat a customer's address, so keep it out of the
        # message, which can end up in logs.
        super().__init__(f"TMS rejected the request with status {status_code}")
        self.status_code = status_code
        self.body = body


class TMSUnavailable(TMSError):
    """All attempts failed. A write may still have been saved by the TMS, so
    try it again later with the SAME idempotency key."""


def new_idempotency_key():
    """Make one key per confirmed change. Save it before calling the TMS and
    reuse it for every retry of that change."""
    return str(uuid.uuid4())


class RateLimiter:
    """Allows at most `limit` requests in any `window` seconds. Thread-safe."""

    # The TMS allows 30 per 60 seconds. The extra second covers network delay.
    def __init__(self, limit=30, window=61.0, clock=time.monotonic, sleep=time.sleep):
        self.limit = limit
        self.window = window
        self.clock = clock
        self.sleep = sleep
        self.sent = deque()  # times of recent requests, oldest first
        self.paused_until = 0.0
        self.lock = threading.Lock()

    def acquire(self, reserve=0):
        """Wait until a request may be sent, leaving `reserve` slots unused."""
        allowed = self.limit - reserve
        while True:
            with self.lock:
                now = self.clock()
                while self.sent and self.sent[0] <= now - self.window:
                    self.sent.popleft()
                wait = self.paused_until - now
                if len(self.sent) >= allowed:
                    wait = max(wait, self.sent[-allowed] + self.window - now)
                if wait <= 0:
                    self.sent.append(now)
                    return
            # Sleep outside the lock so other threads are not blocked.
            self.sleep(max(wait, 0.001))

    def pause(self, seconds):
        """Stop all requests for a while, after the TMS answers 429."""
        with self.lock:
            self.paused_until = max(self.paused_until, self.clock() + seconds)


_limiters = {}
_limiters_lock = threading.Lock()


def limiter_for(api_key):
    """The TMS limit is per key, so all clients with one key share a limiter.
    This works inside one server process, so run the app with one worker."""
    with _limiters_lock:
        return _limiters.setdefault(api_key, RateLimiter())


class TMSClient:
    def __init__(self, api_key, base_url=None, limiter=None, transport=None, sleep=time.sleep):
        self.limiter = limiter or limiter_for(api_key)
        self.sleep = sleep
        self.http = httpx.Client(
            base_url=base_url or os.getenv("TMS_BASE_URL") or DEFAULT_BASE_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=10.0,
            transport=transport,  # tests pass a fake TMS here
        )

    def close(self):
        self.http.close()

    # ---- the one place that talks to the TMS ----

    def _request(self, method, path, *, params=None, body=None, key=None, reserve=0):
        headers = {"Idempotency-Key": key} if key else {}
        problem = ""
        for attempt in range(MAX_ATTEMPTS):
            self.limiter.acquire(reserve)
            wait = min(0.5 * 2**attempt, 8) * random.uniform(0.5, 1)
            try:
                response = self.http.request(
                    method, path, params=params, json=body, headers=headers
                )
            except httpx.TransportError as error:
                # Timeout or lost response. A write may already be saved, but
                # the same key makes it safe to send again.
                problem = type(error).__name__
            else:
                status = response.status_code
                if response.is_success:
                    if not response.content:
                        return {}
                    try:
                        return response.json()
                    except ValueError:
                        problem = "unreadable response"
                elif status == 429:
                    problem = "status 429"
                    self.limiter.pause(_retry_after(response))
                    wait = 0  # the limiter does the waiting
                elif status >= 500:
                    problem = f"status {status}"
                else:
                    raise TMSRejected(status, response.text)
            if wait and attempt < MAX_ATTEMPTS - 1:
                self.sleep(wait)
        raise TMSUnavailable(f"{method} failed {MAX_ATTEMPTS} times, last: {problem}")

    # ---- reads ----

    def iter_ndrs(self, status="open", first_page=1, reserve=POLL_RESERVE):
        """Yield every NDR, page by page. Used for polling."""
        page, seen = first_page, set()
        while page is not None:
            data = self._request(
                "GET", "/v1/ndr",
                params={"status": status, "page": page, "per_page": 50},
                reserve=reserve,
            )
            for ndr in data["data"]:
                # Rows can move between pages while we read, so skip repeats.
                if ndr["ndr_id"] not in seen:
                    seen.add(ndr["ndr_id"])
                    yield ndr
            next_page = data["next_page"]
            if next_page is not None and int(next_page) <= page:
                raise TMSError("TMS pagination did not move forward")
            page = None if next_page is None else int(next_page)

    def get_ndrs_for_awb(self, awb):
        return self._request("GET", "/v1/ndr", params={"awb": awb})["data"]

    def get_shipment(self, awb):
        return self._request("GET", _shipment(awb))

    def get_pincode(self, pincode):
        """A bad pincode is not an error: check "serviceable" in the answer."""
        return self._request("GET", f"/v1/pincodes/{quote(pincode, safe='')}")

    # ---- writes: every one needs an idempotency key ----

    def _write(self, awb, action, body, key):
        if not key:
            raise ValueError("A TMS write needs an idempotency key")
        return self._request("POST", f"{_shipment(awb)}/{action}", body=body, key=key)

    def reattempt(self, awb, date, slot, note, *, key):
        """date is YYYY-MM-DD; slot is morning, afternoon or evening."""
        return self._write(awb, "reattempt", {"date": date, "slot": slot, "note": note}, key)

    def update_address(self, awb, line1, landmark, city, pincode, *, key):
        body = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        return self._write(awb, "address", body, key)

    def switch_to_prepaid(self, awb, *, key):
        return self._write(awb, "payment-mode", {"mode": "prepaid"}, key)

    def mark_rto(self, awb, reason, *, key):
        return self._write(awb, "rto", {"reason": reason}, key)

    def opt_out(self, awb, *, key):
        return self._write(awb, "opt-out", {}, key)


def _shipment(awb):
    return f"/v1/shipments/{quote(awb, safe='')}"


def _retry_after(response):
    try:
        return max(float(response.headers["Retry-After"]), 1.0)
    except (KeyError, ValueError):
        return 60.0  # header missing or not a number: wait a full window
