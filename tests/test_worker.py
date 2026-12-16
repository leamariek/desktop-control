"""Exercise the accessibility transport against a synthetic JSON echo process."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
import sys
from threading import Event
import time
import unittest

from desktop_control.worker import Worker


ECHO = [
    sys.executable,
    "-IBu",
    "-c",
    """
import sys,time,json
for line in sys.stdin:
    value=json.loads(line)
    if value.get('stall'):
        time.sleep(30)
    print(line.strip(),flush=True)
""",
]


class WorkerChecks(unittest.TestCase):
    def setUp(self):
        self.worker = Worker()
        self.addCleanup(self.worker.close)

    def test_separate_responses_and_idle_shutdown(self):
        self.worker.idle = 0.4
        self.assertEqual(self.worker.call(ECHO, b'{"one":1}'), {"one": 1})
        child = self.worker.child
        self.assertEqual(self.worker.call(ECHO, b'{"two":2}'), {"two": 2})
        self.assertIs(child, self.worker.child)
        self.assertIsNotNone(child.wait(timeout=4))

    def test_cancel_before_dispatch(self):
        stop = Event()
        stop.set()
        with self.assertRaises(CancelledError):
            self.worker.call(ECHO, b"{}", stop)
        self.assertIsNone(self.worker.child)

    def test_cancel_blocked_read_and_queued_request(self):
        stop = Event()
        second = Event()
        self.worker.call(ECHO, b"{}")
        child = self.worker.child
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.worker.call, ECHO, b'{"stall":true}', stop)
            try:
                limit = time.monotonic() + 2
                while not self.worker.lock.locked() and time.monotonic() < limit:
                    time.sleep(0.005)
                self.assertTrue(self.worker.lock.locked())
                waiting = pool.submit(self.worker.call, ECHO, b'{"another":1}', second)
                time.sleep(0.05)
                second.set()
                with self.assertRaises(CancelledError):
                    waiting.result(timeout=1)
            finally:
                stop.set()
            with self.assertRaises(CancelledError):
                first.result(timeout=2)
        self.assertIsNotNone(child.poll())
        self.assertEqual(self.worker.call(ECHO, b'{"third":3}'), {"third": 3})

    def test_error_and_timeout_do_not_retry(self):
        with self.assertRaises(RuntimeError):
            self.worker.call(ECHO, b'{"error":true}')
        self.assertIsNone(self.worker.child)
        with self.assertRaises(TimeoutError):
            self.worker.call(ECHO, b'{"stall":true}', timeout=0.1)
        self.assertIsNone(self.worker.child)
