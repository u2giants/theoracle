"""Concurrent Muse calls must share the first completed spending check."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from brain import ai_cost


class MuseSpendingTest(TestCase):
    def test_first_read_is_shared(self) -> None:
        reading, release, started = Event(), Event(), Event()

        def fetchone() -> tuple[float]:
            reading.set()
            if not release.wait(5):
                raise TimeoutError
            return (36.0,)

        def second_call() -> float:
            started.set()
            return ai_cost.muse_openrouter_today()

        with patch.object(ai_cost, "_spent", None), patch.object(ai_cost, "get_pool") as pool:
            conn = pool.return_value.connection.return_value.__enter__.return_value
            conn.execute.return_value.fetchone.side_effect = fetchone
            with ThreadPoolExecutor(max_workers=2) as workers:
                first = workers.submit(ai_cost.muse_openrouter_today)
                try:
                    self.assertTrue(reading.wait(2))
                    second = workers.submit(second_call)
                    self.assertTrue(started.wait(2))
                    with self.assertRaises(TimeoutError):
                        second.result(timeout=0.1)
                finally:
                    release.set()
                self.assertEqual(first.result(), 36.0)
                self.assertEqual(second.result(), 36.0)
            conn.execute.assert_called_once()
