import os
import socket
import time

import gevent
import psycopg2  # type: ignore[import]
import pytest
from psycopg2 import errors, extensions

from util.gevent_psycopg import register_gevent_wait_callback

requires_postgres = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URI", "").startswith("postgresql"),
    reason="Requires PostgreSQL",
)


@pytest.fixture
def restore_wait_callback():
    previous = extensions.get_wait_callback()
    extensions.set_wait_callback(None)
    yield
    extensions.set_wait_callback(previous)


def _postgres_uri():
    return os.environ["TEST_DATABASE_URI"].replace("postgresql+psycopg2://", "postgresql://")


def _lock_holder_and_waiter(lock_id):
    uri = _postgres_uri()
    holder = psycopg2.connect(uri)
    waiter = psycopg2.connect(uri)
    holder.autocommit = waiter.autocommit = True

    def hold():
        with holder.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (lock_id,))
            # Stands in for the Redis I/O a lock-holding request yields on.
            gevent.sleep(0.5)
            cur.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))

    def wait():
        with waiter.cursor() as cur:
            cur.execute("SET statement_timeout = '5s'")
            cur.execute("SELECT pg_advisory_lock(%s)", (lock_id,))
            cur.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))

    try:
        holder_greenlet = gevent.spawn(hold)
        waiter_greenlet = gevent.spawn(wait)
        gevent.joinall([holder_greenlet, waiter_greenlet], timeout=30)
        return holder_greenlet, waiter_greenlet
    finally:
        holder.close()
        waiter.close()


@requires_postgres
def test_lock_waiter_yields_to_holder(restore_wait_callback):
    register_gevent_wait_callback()

    holder_greenlet, waiter_greenlet = _lock_holder_and_waiter(724_201)

    assert holder_greenlet.successful()
    assert waiter_greenlet.successful()


@requires_postgres
def test_lock_waiter_stalls_holder_without_callback(restore_wait_callback):
    holder_greenlet, waiter_greenlet = _lock_holder_and_waiter(724_202)

    assert holder_greenlet.successful()
    assert isinstance(waiter_greenlet.exception, errors.QueryCanceled)


@requires_postgres
def test_query_outlasts_connect_timeout(restore_wait_callback):
    register_gevent_wait_callback()
    conn = psycopg2.connect(_postgres_uri(), connect_timeout=1)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_sleep(1.5)")
    finally:
        conn.close()


def test_connect_honors_connect_timeout(restore_wait_callback):
    register_gevent_wait_callback()
    with socket.socket() as listener:
        # Accepts the TCP handshake but never answers the startup packet.
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        dsn = "host=127.0.0.1 port=%d dbname=x user=x connect_timeout=1" % (
            listener.getsockname()[1]
        )

        start = time.monotonic()
        with gevent.Timeout(10), pytest.raises(psycopg2.OperationalError):
            psycopg2.connect(dsn)

    assert time.monotonic() - start < 5
