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


class MainScheduleDrainTest(unittest.TestCase):
    def test_drain_enabled_during_a_step_blocks_the_next_step(self):
        stop = threading.Event()
        draining = threading.Event()
        first_step_started = threading.Event()
        release_first_step = threading.Event()

        def first_step():
            first_step_started.set()
            release_first_step.wait(5.0)

        with (
            patch.object(worker, "is_draining", side_effect=draining.is_set),
            patch.object(worker, "maybe_queue_interview_tick", side_effect=first_step),
            patch.object(worker, "maybe_queue_directory_sync", side_effect=stop.set) as next_step,
        ):
            thread = threading.Thread(target=worker._run_main_schedules, args=(stop,), daemon=True)
            thread.start()
            try:
                self.assertTrue(first_step_started.wait(2.0))
                draining.set()
            finally:
                release_first_step.set()
                thread.join(timeout=5.0)

            self.assertFalse(thread.is_alive())
            next_step.assert_not_called()


class BusyMainLaneSchedulingTest(unittest.TestCase):
    def test_scheduled_syncs_queue_while_main_lane_is_busy(self):
        """#768: a busy main lane (held job or priority stream) still queues due syncs."""
        stop = threading.Event()
        licensing_queued = threading.Event()
        order_history_queued = threading.Event()
        schedulers = {
            name: (lambda *_a, **_k: None)
            for name in dir(worker)
            if name.startswith("maybe_queue_")
        }
        schedulers["maybe_queue_designflow_licensing_sync"] = (
            lambda: licensing_queued.set() or True
        )
        schedulers["maybe_queue_order_history_sync"] = (
            lambda: order_history_queued.set() or True
        )

        def claim(lane, *, respect_drain, kinds, prefer_priority, exclude_kinds=()):
            # Always return a priority job so the main lane is never idle.
            return {"id": 1, "kind": "project"}

        with (
            patch.multiple(worker, **schedulers),
            patch.object(worker, "close_stale_threads"),
            patch.object(worker.conversation_mod, "sweep_conversations"),
            patch.object(worker, "SCHEDULE_CHECK_SECONDS", 0.02),
            patch.object(worker, "ORPHAN_GRACE_SECONDS", 3600.0),
            patch.object(worker, "is_draining", return_value=False),
            patch.object(worker, "boot_time", return_value=0),
            patch.object(worker, "claim_next_job", side_effect=claim),
            patch.object(worker, "run_handler", side_effect=lambda _job: stop.wait(5.0)),
            patch.object(worker, "record_result"),
        ):
            thread = threading.Thread(target=worker.run_worker, args=(stop,), daemon=True)
            thread.start()
            try:
                self.assertTrue(
                    licensing_queued.wait(2.0),
                    "designflow_licensing_sync check ran while main lane held a job",
                )
                self.assertTrue(
                    order_history_queued.wait(2.0),
                    "order_history_sync check ran while main lane held a job",
                )
            finally:
                stop.set()
                thread.join(timeout=5.0)

    def test_reader_worker_does_not_run_main_scheduler(self):
        """#768: reader workers (kinds set) never run main-lane schedule checks."""
        stop = threading.Event()
        called = threading.Event()

        with (
            patch.object(worker, "maybe_queue_designflow_licensing_sync", side_effect=lambda: called.set()),
            patch.object(worker, "SCHEDULE_CHECK_SECONDS", 0.01),
            patch.object(worker, "POLL_SECONDS", 0.01),
            patch.object(worker, "is_draining", return_value=False),
            patch.object(worker, "claim_next_job", return_value=None),
        ):
            thread = threading.Thread(
                target=worker.run_worker,
                args=(stop,),
                kwargs={"kinds": worker.READER_KINDS},
                daemon=True,
            )
            thread.start()
            try:
                self.assertFalse(called.wait(0.08))
            finally:
                stop.set()
                thread.join(timeout=5.0)
