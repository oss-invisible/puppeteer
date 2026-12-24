"""Diagnosis only, never merged: every Juggler message of one test, with its time."""
import time

from invisible_core.juggler import connection

_start = time.monotonic()
_deliver = connection.Connection._deliver
_write = connection.Connection._write


def _line(way, text):
    print("WIRE %8.3f %s %s" % (time.monotonic() - _start, way, text[:700]), flush=True)


def deliver(self, raw):
    _line("in ", raw.decode("utf-8", "replace"))
    return _deliver(self, raw)


def write(self, msg):
    _line("out", repr(msg))
    return _write(self, msg)


connection.Connection._deliver = deliver
connection.Connection._write = write
