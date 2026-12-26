"""Background work: find new NDRs, send reminders, finish saved writes. Plan step 8.

Two loops, because reading every NDR page can take minutes and must not delay
reminders. Run the server with one worker, or each worker would run its own.
"""
import logging
import os
import threading
import time
from datetime import timedelta

log = logging.getLogger("ndr.jobs")

BUSY_SECONDS = 600  # look for reminders every 30 seconds while chats are active
REST_SECONDS = 1800  # and every half hour when nothing has been saved lately


def start_jobs(agent):
    """Start both loops. Returns an event; set it to stop them."""
    limit = int(os.getenv("PILOT_LIMIT") or 0)
    remind = timedelta(minutes=float(os.getenv("REMINDER_MINUTES") or 120))
    hand_over = timedelta(minutes=float(os.getenv("HANDOVER_MINUTES") or 120))

    last_run = None

    def follow_up():
        nonlocal last_run
        now = time.monotonic()
        if last_run is not None and not follow_up_is_due(now, last_run, agent.db.last_saved):
            return
        last_run = now
        agent.follow_up(remind, hand_over)
        agent.retry_pending()

    full = False

    def poll():
        nonlocal full
        full = full or poll_ndrs(agent, limit)

    stop = threading.Event()
    for work, seconds in ((poll, 300), (follow_up, 30)):
        threading.Thread(target=_loop, args=(work, seconds, stop), daemon=True).start()
    return stop


def follow_up_is_due(now, last_run, last_saved):
    return now - last_saved < BUSY_SECONDS or now - last_run >= REST_SECONDS


def _loop(work, seconds, stop):
    while not stop.is_set():
        try:
            work()
        except Exception:  # one bad round must not end the loop
            log.exception("background job failed, trying again later")
        stop.wait(seconds)


def poll_ndrs(agent, limit=0):
    """Start a chat for every open NDR we have not seen. We poll because the
    TMS webhook sometimes drops events. limit caps the pilot; 0 means no cap.
    Returns True once the cap is reached, so there is nothing left to poll for."""
    known = agent.db.known_ndr_ids()
    if limit and len(known) >= limit:
        return True
    for ndr in agent.tms.iter_ndrs():
        if ndr["ndr_id"] in known:
            continue
        agent.start(ndr)
        known.add(ndr["ndr_id"])
        if limit and len(known) >= limit:
            return True
    return False
