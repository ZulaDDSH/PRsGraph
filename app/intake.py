"""Bounded reading of request bodies on the two routes that answer without a dashboard sign-in (/review/hook and /review/mcp)."""
import threading
import time

DEADLINE = 20
STALL = 3
SLOT_WAIT = 4
CHUNK = 65536
HOOK_SLOTS = threading.BoundedSemaphore(16)
DRAIN_SLOTS = threading.BoundedSemaphore(8)


class Slow(Exception):
    """The body did not arrive in time."""


def chunks(rfile, length):
    end = time.monotonic() + DEADLINE
    while length > 0:
        if time.monotonic() > end:
            raise Slow
        try:
            chunk = rfile.read1(min(length, CHUNK))
        except TimeoutError:
            raise Slow from None
        if not chunk:
            return
        length -= len(chunk)
        yield chunk


def read(rfile, length):
    return b"".join(chunks(rfile, length))


def discard(rfile, length, slots=None):
    if slots and not slots.acquire(blocking=False):
        return
    try:
        for _ in chunks(rfile, length):
            pass
    except (Slow, OSError):
        pass
    finally:
        if slots:
            slots.release()
