"""Background work: find new NDRs, send reminders, finish saved writes. Plan step 8.

Two loops, because reading every NDR page can take minutes and must not delay
reminders. Run the server with one worker, or each worker would run its own.
"""
import logging
import os
import threading
from datetime import timedelta

log = logging.getLogger("ndr.jobs")


def start_jobs(agent):
    """Start both loops. Returns an event; set it to stop them."""
    limit = int(os.getenv("PILOT_LIMIT") or 0)
    remind = timedelta(minutes=float(os.getenv("REMINDER_MINUTES") or 120))
    hand_over = timedelta(minutes=float(os.getenv("HANDOVER_MINUTES") or 120))

    def follow_up():
        agent.follow_up(remind, hand_over)
        agent.retry_pending()

    stop = threading.Event()
    for work, seconds in ((lambda: poll_ndrs(agent, limit), 300), (follow_up, 30)):
        threading.Thread(target=_loop, args=(work, seconds, stop), daemon=True).start()
    return stop


def _loop(work, seconds, stop):
    while not stop.is_set():
        try:
            work()
        except Exception:  # one bad round must not end the loop
            log.exception("background job failed, trying again later")
        stop.wait(seconds)


def poll_ndrs(agent, limit=0):
    """Start a chat for every open NDR we have not seen. We poll because the
    TMS webhook sometimes drops events. limit caps the pilot; 0 means no cap."""
    known = agent.db.known_ndr_ids()
    if limit and len(known) >= limit:
        return
    for ndr in agent.tms.iter_ndrs():
        if ndr["ndr_id"] in known:
            continue
        agent.start(ndr)
        known.add(ndr["ndr_id"])
        if limit and len(known) >= limit:
            return
