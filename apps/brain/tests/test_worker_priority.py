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

        def claim(lane, *, respect_drain, kinds, prefer_priority, exclude_kinds=()):
            drain_checks.append(respect_drain)
            eligible = [k for k in pending if kinds is None or k in kinds]
            if not eligible:
                return None
            kind = (
                "process_mining"
                if prefer_priority and "process_mining" in eligible
                else eligible[0]
            )
            pending.remove(kind)
            return {"id": len(handled), "kind": kind}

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

        self.assertTrue(all(drain_checks))
        self.assertEqual(handled, ["process_mining", "read_source", "process_mining"])


class PriorityBeforeSchedulingTest(unittest.TestCase):
    def test_queued_resolve_runs_before_the_scheduling_pass(self):
        """#768: a slow scheduling pass must not hold back a queued linking run."""
        stop = threading.Event()
        events = []

        def claim(lane, *, respect_drain, kinds, prefer_priority, exclude_kinds=()):
            if kinds is not None and "resolve" in kinds and "resolve" not in events:
                return {"id": 1, "kind": "resolve"}
            return None

        def handle(job):
            events.append(job["kind"])
            stop.set()

        schedulers = {
            name: (lambda *_a, _n=name, **_k: events.append(_n))
            for name in dir(worker)
            if name.startswith("maybe_queue_")
        }
        with (
            patch.multiple(worker, **schedulers),
            patch.object(worker, "close_stale_threads"),
            patch.object(worker.conversation_mod, "sweep_conversations"),
            patch.object(worker, "is_draining", return_value=False),
            patch.object(worker, "boot_time", return_value=0),
            patch.object(worker.time, "monotonic", return_value=10_000),
            patch.object(worker, "requeue_orphans"),
            patch.object(worker, "claim_next_job", side_effect=claim),
            patch.object(worker, "run_handler", side_effect=handle),
            patch.object(worker, "record_result"),
        ):
            worker.run_worker(stop)

        self.assertEqual(events[0], "resolve")


class DirectorySyncPriorityTest(unittest.TestCase):
    def test_directory_sync_is_a_priority_kind(self):
        """#768: role lifting must not wait a day behind the read backlog."""
        self.assertIn("directory_sync", worker.PRIORITY_KINDS)


class CommunitiesPriorityTest(unittest.TestCase):
    def test_communities_is_a_priority_kind(self):
        """#1165: the report build must not wait days behind the read backlog."""
        self.assertIn("communities", worker.PRIORITY_KINDS)


class MainWorkerLeavesResolveTest(unittest.TestCase):
    def test_main_worker_never_claims_resolve(self):
        """#768: the linker owns resolve; the main worker must not wait on its lock."""
        stop = threading.Event()
        excluded = []

        def claim(lane, *, respect_drain, kinds, prefer_priority, exclude_kinds=()):
            excluded.append(exclude_kinds)
            stop.set()
            return None

        with (
            patch.object(worker, "is_draining", return_value=False),
            patch.object(worker, "boot_time", return_value=0),
            patch.object(worker.time, "monotonic", return_value=0),
            patch.object(worker, "claim_next_job", side_effect=claim),
        ):
            worker.run_worker(stop)

        self.assertTrue(excluded)
        self.assertTrue(all("resolve" in e for e in excluded))
