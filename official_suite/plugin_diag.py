"""Diagnostic only: prints the order in which the page's writer writes commands, reads their replies and resolves them."""
import sys
import time

from invisible_puppeteer import _inorder


def say(*parts):
    sys.stdout.write("DIAG %.6f %s\n" % (time.monotonic(), " ".join(str(p) for p in parts)))
    sys.stdout.flush()


_send = _inorder.Writer.send
_count = [0]


def send(self, frame_id, where, ready, write):
    _count[0] += 1
    number = _count[0]
    say("call", number, frame_id)

    def written(on_done):
        def replied(pending):
            say("reply", number, frame_id)
            on_done(pending)

        say("write", number, frame_id)
        write(replied)

    future = _send(self, frame_id, where, ready, written)
    future.add_done_callback(lambda _: say("resolved", number, frame_id))
    return future


_inorder.Writer.send = send
