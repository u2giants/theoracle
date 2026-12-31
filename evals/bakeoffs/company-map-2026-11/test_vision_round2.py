import json
import unittest
from pathlib import Path


class VisionReferenceTest(unittest.TestCase):
    def test_nasa_chart_keeps_astronaut_role(self):
        report = Path(__file__).with_name("2026-11-04-stage-1-vision-round2.json")
        tasks = json.loads(report.read_text(encoding="utf-8"))["references"]["gantt"]["nodes"]
        self.assertIn("General ATM Design Verification and Astronaut Participation", tasks)
