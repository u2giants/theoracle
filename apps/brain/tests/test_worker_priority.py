"""Exercise the worker loop with a producer that replenishes priority work."""

import threading
import unittest
from unittest.mock import patch

from brain import worker


class WorkerPriorityTest(unittest.TestCase):
    def test_overrunning_priority_job_gives_oldest_source_a_turn(self):
        stop = threading.Event()
        pending = ["read_source", "process_mining"]
        handled = []
        drain_checks = []

        def claim(lane, *, respect_drain, kinds, prefer_priority):
            drain_checks.append(respect_drain)
            index = pending.index("process_mining") if prefer_priority and "process_mining" in pending else 0
            return {"id": len(handled), "kind": pending.pop(index)}

        def handle(job):
            handled.append(job["kind"])
            if job["kind"] == "process_mining":
                pending.append("process_mining")
            if len(handled) == 3:
                stop.set()

        with (
            patch.object(worker, "is_draining", return_value=False),
            patch.object(worker, "boot_time", return_value=0),
            patch.object(worker.time, "monotonic", return_value=0),
            patch.object(worker, "claim_next_job", side_effect=claim),
            patch.object(worker, "run_handler", side_effect=handle),
            patch.object(worker, "record_result"),
        ):
            worker.run_worker(stop)

        self.assertEqual(drain_checks, [True, True, True])
        self.assertEqual(handled, ["process_mining", "read_source", "process_mining"])
