"""Tests use a fake TMS and a fake clock, so nothing touches the real sandbox."""
import json
import threading
import time

import httpx
import pytest

from app.tms import (MAX_ATTEMPTS, RateLimiter, TMSClient, TMSRejected,
                     TMSUnavailable, limiter_for, new_idempotency_key)


class FakeTime:
    def __init__(self):
        self.now = 1000.0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeTMS:
    """Saves bookings like the TMS: it removes duplicates only by key."""

    def __init__(self, failures=()):
        self.failures = list(failures)  # one per request, None means success
        self.requests = []
        self.bookings = {}

    def __call__(self, request):
        self.requests.append(request)
        failure = self.failures.pop(0) if self.failures else None
        if isinstance(failure, httpx.Response):
            return failure
        if request.method == "POST":
            self.bookings[request.headers["Idempotency-Key"]] = json.loads(request.content)
        if failure == "lost":  # saved, but the answer never arrives
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json={"ok": True})


def make_client(handler, limit=1000):
    fake = FakeTime()
    limiter = RateLimiter(limit=limit, clock=fake.clock, sleep=fake.sleep)
    client = TMSClient("test-key", base_url="https://tms.test", limiter=limiter,
                       transport=httpx.MockTransport(handler), sleep=fake.sleep)
    return client, fake


def book(client, key):
    return client.reattempt("AWB1", "2026-12-26", "morning", "", key=key)


# ---- retry and idempotency ----

def test_retries_after_500():
    tms = FakeTMS([httpx.Response(500), httpx.Response(503)])
    client, fake = make_client(tms)
    assert client.get_shipment("AWB1") == {"ok": True}
    assert len(tms.requests) == 3
    assert fake.now > 1000  # it waited between attempts


def test_lost_response_books_only_once():
    tms = FakeTMS(["lost", "lost"])
    client, _ = make_client(tms)
    book(client, new_idempotency_key())
    assert len(tms.requests) == 3
    assert len(tms.bookings) == 1


def test_same_key_can_be_retried_after_giving_up():
    tms = FakeTMS(["lost"] * MAX_ATTEMPTS)
    client, _ = make_client(tms)
    key = new_idempotency_key()
    with pytest.raises(TMSUnavailable):
        book(client, key)
    book(client, key)
    assert len(tms.bookings) == 1


def test_4xx_is_not_retried_and_hides_the_body():
    tms = FakeTMS([httpx.Response(422, text="bad address: 12 Civil Lines")])
    client, _ = make_client(tms)
    with pytest.raises(TMSRejected) as error:
        book(client, "k1")
    assert len(tms.requests) == 1
    assert error.value.status_code == 422
    assert "Civil Lines" not in str(error.value)


def test_write_without_key_is_refused():
    tms = FakeTMS()
    client, _ = make_client(tms)
    with pytest.raises(ValueError):
        book(client, "")
    assert tms.requests == []


def test_writes_match_the_tms_docs():
    tms = FakeTMS()
    client, _ = make_client(tms)
    book(client, "1")
    client.update_address("AWB1", "Flat 1", "Temple", "Pune", "411021", key="2")
    client.switch_to_prepaid("AWB1", key="3")
    client.mark_rto("AWB1", "refused", key="4")
    client.opt_out("AWB1", key="5")
    sent = [(r.url.path, json.loads(r.content)) for r in tms.requests]
    base = "/v1/shipments/AWB1/"
    assert sent == [
        (base + "reattempt", {"date": "2026-12-26", "slot": "morning", "note": ""}),
        (base + "address", {"line1": "Flat 1", "landmark": "Temple",
                            "city": "Pune", "pincode": "411021"}),
        (base + "payment-mode", {"mode": "prepaid"}),
        (base + "rto", {"reason": "refused"}),
        (base + "opt-out", {}),
    ]
    assert all(r.headers["Authorization"] == "Bearer test-key" for r in tms.requests)


# ---- rate limit ----

def test_never_more_than_30_requests_in_a_minute():
    fake = FakeTime()
    limiter = RateLimiter(clock=fake.clock, sleep=fake.sleep)
    times = []
    for _ in range(95):
        limiter.acquire()
        times.append(fake.now)
    for i in range(len(times) - 30):
        assert times[i + 30] - times[i] > 60


def test_polling_leaves_room_for_customers():
    fake = FakeTime()
    limiter = RateLimiter(clock=fake.clock, sleep=fake.sleep)
    for _ in range(20):
        limiter.acquire(reserve=10)
    for _ in range(10):
        limiter.acquire()
    assert fake.now == 1000  # nobody waited
    limiter.acquire(reserve=10)
    assert fake.now > 1060  # the next poll did


def test_429_waits_for_retry_after():
    tms = FakeTMS([httpx.Response(429, headers={"Retry-After": "17"})])
    client, fake = make_client(tms)
    client.get_shipment("AWB1")
    assert len(tms.requests) == 2
    assert 1017 <= fake.now < 1018


def test_limit_holds_across_threads():
    limiter = RateLimiter(limit=5, window=0.2)

    def work():
        for _ in range(5):
            limiter.acquire()

    threads = [threading.Thread(target=work) for _ in range(4)]
    start = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # 20 requests, 5 per window: the last group starts after 3 windows
    assert time.monotonic() - start >= 0.6


def test_clients_with_the_same_key_share_a_limiter():
    assert limiter_for("a") is limiter_for("a")
    assert limiter_for("a") is not limiter_for("b")


# ---- pagination ----

def test_reads_all_pages_and_skips_repeats():
    pages = {1: (["n1", "n2"], 2), 2: (["n2", "n3"], 3), 3: (["n4"], None)}

    def handler(request):
        ids, next_page = pages[int(request.url.params["page"])]
        assert request.url.params["per_page"] == "50"
        return httpx.Response(200, json={"data": [{"ndr_id": i} for i in ids],
                                         "next_page": next_page})

    client, _ = make_client(handler)
    assert [n["ndr_id"] for n in client.iter_ndrs()] == ["n1", "n2", "n3", "n4"]


def test_one_failed_page_does_not_lose_rows():
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 2:
            return httpx.Response(500)
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"data": [{"ndr_id": page}],
                                         "next_page": 2 if page == 1 else None})

    client, _ = make_client(handler)
    assert [n["ndr_id"] for n in client.iter_ndrs()] == [1, 2]
