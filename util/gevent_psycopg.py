import time

import psycopg2  # type: ignore[import]
from gevent.socket import wait_read, wait_write
from psycopg2 import extensions


def _connect_deadline(conn):
    # libpq ignores connect_timeout when psycopg2 drives the connect through
    # this callback, so enforce it here.
    if conn.status != extensions.STATUS_SETUP:
        return None
    connect_timeout = int(conn.info.dsn_parameters.get("connect_timeout") or 0)
    return time.monotonic() + connect_timeout if connect_timeout > 0 else None


def _gevent_wait_callback(conn, timeout=None):
    deadline = _connect_deadline(conn)
    expired = psycopg2.OperationalError("timeout expired")
    while True:
        state = conn.poll()
        if state == extensions.POLL_OK:
            break
        if deadline is not None:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise expired
        if state == extensions.POLL_READ:
            wait_read(conn.fileno(), timeout=timeout, timeout_exc=expired)
        elif state == extensions.POLL_WRITE:
            wait_write(conn.fileno(), timeout=timeout, timeout_exc=expired)
        else:
            raise psycopg2.OperationalError("Bad result from poll: %r" % state)


def register_gevent_wait_callback():
    """
    Makes psycopg2 wait on the gevent hub instead of blocking inside libpq, so a
    query waiting on a lock does not stall the greenlet that holds it.

    See https://www.psycopg.org/docs/advanced.html#support-for-coroutine-libraries
    """
    extensions.set_wait_callback(_gevent_wait_callback)
