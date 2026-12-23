from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analysis_scripts.agimaze_single import print_results_md_v3 as report


class AgimazeRHAE70Test(unittest.TestCase):
    def test_x5_outcome_and_baseline(self) -> None:
        for steps, solved, expected in (
            (0, False, 0.0), (1, False, 0.0), (0, True, 1.0), (7, True, 1.0),
            (10, True, 0.49), (14, True, 0.25), (35, True, 0.04),
        ):
            with self.subTest(steps=steps, solved=solved):
                result = report.LabyrinthResult("maze", steps, 10, solved)
                self.assertAlmostEqual(report.rhae70(result), expected)

    def test_empty_report(self) -> None:
        output = report.render_markdown([])
        self.assertIn("x5 solved: 0/0", output)
        self.assertIn("average RHAE70: 0.00%", output)

    def test_report_excludes_training_and_averages_before_rounding(self) -> None:
        results = [
            {"name": name, "steps": steps, "max_steps": 10, "solved": solved}
            for name, steps, solved in (
                ("maze10", 0, False), ("maze2", 9, True), ("maze1", 8, True),
                ("TRAINING/maze", 5, True),
            )
        ]
        tokens = [
            {"environment_id": row["name"], "input_tokens": 0,
             "cached_input_tokens": 0, "output_tokens": 1_000_000}
            for row in results
        ]
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "results.json").write_text(json.dumps(results), encoding="utf-8")
            (run / "raw_cost_tokens.json").write_text(json.dumps(tokens), encoding="utf-8")
            with patch.object(report.subprocess, "run"), redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(report.main([directory]), 0)
        output = stdout.getvalue()
        self.assertNotIn("TRAINING", output)
        self.assertNotIn("penalized step ratio", output)
        table = [line.strip("|").split("|") for line in output.splitlines() if line.startswith("|")]
        self.assertEqual(table[0][-1].strip(), "RHAE70")
        self.assertEqual([(row[0].strip(), row[-1].strip()) for row in table[2:]], [
            ("maze1", "76.56%"), ("maze2", "60.49%"), ("maze10", "0.00%"),
        ])
        # Averaging the displayed percentages would give 45.68%.
        self.assertEqual(output.splitlines()[-5:], [
            "x5 solved: 2/3", "x2 solved: 2/3", "x1 solved: 2/3",
            "average RHAE70: 45.69%", "total cost tokens (M): 3.00",
        ])


if __name__ == "__main__":
    unittest.main()
