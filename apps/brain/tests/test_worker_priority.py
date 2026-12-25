"""Exercise the worker loop with a producer that replenishes priority work."""

import threading
import unittest
from unittest.mock import patch

from brain import worker
from brain.__main__ import _reader_kinds
from brain.chain import GRAPH_STEPS


class WorkerPriorityTest(unittest.TestCase):
    def test_function_assignment_gets_a_turn_without_starving_older_work(self):
        stop = threading.Event()
        pending = ["decisions", "function_assign"]
        handled = []
        drain_checks = []

        def claim(lane, *, respect_drain, kinds, prefer_priority, exclude_kinds=()):
            drain_checks.append(respect_drain)
            eligible = [k for k in pending if kinds is None or k in kinds]
            if not eligible:
                return None
            kind = (
                "function_assign"
                if prefer_priority and "function_assign" in eligible
                else eligible[0]
            )
            pending.remove(kind)
            return {"id": len(handled), "kind": kind}

        def handle(job):
            handled.append(job["kind"])
            if job["kind"] == "function_assign":
                pending.append("function_assign")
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
        self.assertEqual(handled, ["function_assign", "decisions", "function_assign"])


class DirectorySyncPriorityTest(unittest.TestCase):
    def test_directory_sync_is_a_priority_kind(self):
        """#768: role lifting must not wait a day behind the read backlog."""
        self.assertIn("directory_sync", worker.PRIORITY_KINDS)
        self.assertIn("party_sync", worker.PRIORITY_KINDS)


class CommunitiesPriorityTest(unittest.TestCase):
    def test_communities_is_a_priority_kind(self):
        """#1165: the report build must not wait days behind the read backlog."""
        self.assertIn("communities", worker.PRIORITY_KINDS)


class RecommendPriorityTest(unittest.TestCase):
    def test_recommend_is_a_priority_kind(self):
        """#1297: recommendation refreshes must not starve behind decisions."""
        self.assertIn("recommend", worker.PRIORITY_KINDS)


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

    def test_schedule_steps_stop_when_drain_is_enabled_mid_pass(self):
        """#1281: enabling drain while a step runs prevents subsequent steps."""
        draining = False
        second_called = False

        def first_step() -> None:
            nonlocal draining
            draining = True

        def second_step() -> None:
            nonlocal second_called
            second_called = True

        with (
            patch.object(worker, "is_draining", side_effect=lambda: draining),
            patch.object(worker, "maybe_queue_interview_tick", side_effect=first_step),
            patch.object(worker, "maybe_queue_directory_sync", side_effect=second_step),
        ):
            worker._run_main_schedules(threading.Event())

        self.assertFalse(second_called)


class ScheduledWorkerTest(unittest.TestCase):
    def test_scheduled_kinds_have_their_own_worker(self):
        """#768: the directory sync waited 90 minutes behind a decisions job."""
        self.assertIn("directory_sync", worker.SCHEDULED_KINDS)
        self.assertIn("party_sync", worker.SCHEDULED_KINDS)
        self.assertNotIn("resolve", worker.SCHEDULED_KINDS)
        self.assertNotIn("decisions", worker.SCHEDULED_KINDS)
        self.assertNotIn("communities", worker.SCHEDULED_KINDS)


class WorkerCoverageTest(unittest.TestCase):
    """#1921: the split between workers never leaves a kind with no claimer."""

    def _claimable(self, readers: int, relations: int) -> set[str]:
        every = set(worker.HANDLERS)
        claimed = every - set(worker.main_worker_excludes(readers, relations))
        for n in range(readers):
            claimed |= set(_reader_kinds(n))
        if relations:
            claimed |= set(worker.RELATIONS_KINDS)
        claimed |= set(worker.LINKER_KINDS + worker.WHOLE_MAP_KINDS)
        claimed |= set(worker.scheduled_worker_kinds(readers))
        return claimed

    def test_every_kind_has_a_claimer_at_every_worker_count(self):
        for readers in range(17):
            for relations in range(17):
                with self.subTest(readers=readers, relations=relations):
                    self.assertEqual(
                        set(), set(worker.HANDLERS) - self._claimable(readers, relations)
                    )

    def test_intake_ingest_leaves_the_scheduled_worker_free(self):
        self.assertNotIn("intake_ingest", worker.scheduled_worker_kinds(1))
        self.assertIn("ensure_chain", worker.scheduled_worker_kinds(1))
        self.assertIn("meeting_sweep", worker.scheduled_worker_kinds(1))
        self.assertIn("intake_ingest", worker.scheduled_worker_kinds(0))

    def test_main_worker_leaves_reading_to_enough_readers(self):
        # With 2 readers the only classifier takes new reads first.
        for readers in (0, 1, 2):
            self.assertNotIn("classify_extract", worker.main_worker_excludes(readers, 4))
        excluded = worker.main_worker_excludes(16, 4)
        self.assertTrue(set(worker.READER_KINDS) <= set(excluded))
        self.assertNotIn("decisions", excluded)


class DecisionsHelpersTest(unittest.TestCase):
    def test_only_the_set_number_of_relations_workers_help(self):
        """#520: relations workers stay relations workers; 0 switches helping off."""
        for helpers in (0, 2, 4):
            with self.subTest(helpers=helpers):
                kinds = [worker.relations_worker_kinds(n, helpers) for n in range(6)]
                self.assertEqual(helpers, sum("decisions" in k for k in kinds))
                self.assertTrue(all("relations" in k for k in kinds))


class DecisionsReserveTest(unittest.TestCase):
    def test_bulk_embedding_jobs_stay_queued_below_backlog_reserve(self):
        kinds = ("communities", "recommend", "evaluate")
        stop = threading.Event()
        with (
            patch.object(worker, "is_draining", return_value=False),
            patch.object(worker, "jobs_should_wait", return_value=False),
            patch("brain.llm.openrouter_key_left", return_value=14.99),
            patch.object(worker, "claim_next_job", side_effect=lambda *a, **kw: stop.set()) as claim,
        ):
            worker.run_worker(stop, kinds=kinds)
        self.assertTrue(set(kinds) <= set(claim.call_args.kwargs["exclude_kinds"]))

    def test_waiting_decisions_are_not_claimed_and_all_else_is(self):
        """#520: the job stays queued untouched; the other kinds go on."""
        for kinds in (None, worker.DECISIONS_HELPER_KINDS, worker.READER_KINDS):
            for waits in (True, False):
                stop = threading.Event()
                skipped = []

                def claim(lane, *, respect_drain, kinds, prefer_priority, exclude_kinds=(),
                          stop=stop, skipped=skipped):
                    skipped.append(exclude_kinds)
                    stop.set()

                with (
                    self.subTest(kinds=kinds, waits=waits),
                    patch.object(worker, "is_draining", return_value=False),
                    patch.object(worker, "jobs_should_wait", return_value=False),
                    patch.object(worker, "boot_time", return_value=0),
                    patch.object(worker, "claim_next_job", side_effect=claim),
                    patch.object(worker, "kinds_waiting_for_money",
                                 return_value=(("decisions",) if waits else (), None)),
                ):
                    worker.run_worker(stop, kinds=kinds)
                    self.assertTrue(skipped)
                    for names in skipped:
                        self.assertEqual(waits, "decisions" in names)
                        self.assertNotIn("relations", names if kinds else ())


class ClassifyNeverStarvesTest(unittest.TestCase):
    def test_something_takes_classify_extract_before_new_reads(self):
        """#1921: an endless read backlog must not starve classification."""
        for readers in range(17):
            firsts = {_reader_kinds(n)[0] for n in range(readers)}
            main = "classify_extract" not in worker.main_worker_excludes(readers, 4)
            with self.subTest(readers=readers):
                self.assertTrue(main or "classify_extract" in firsts)


class RebuildWorkerTest(unittest.TestCase):
    def test_rebuilds_are_not_decisions(self):
        """#768: whole-map rebuilds must not starve decisions on one worker."""
        self.assertIn("function_assign", worker.WHOLE_MAP_KINDS)
        self.assertNotIn("decisions", worker.WHOLE_MAP_KINDS)

    def test_every_step_after_linking_has_the_rebuild_worker(self):
        """#520: a process pass waited behind 20,000 older decisions."""
        for kind, _before in GRAPH_STEPS:
            with self.subTest(kind=kind):
                self.assertIn(kind, worker.WHOLE_MAP_KINDS)
                self.assertIn(kind, worker.PRIORITY_KINDS)
                self.assertNotIn(kind, worker.scheduled_worker_kinds(5))
                self.assertIn(kind, worker.main_worker_excludes(5, 1))
