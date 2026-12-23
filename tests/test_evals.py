"""The offline evidence eval (``evals/research_evidence``) runs in the suite: it replays scripted reviews through the
gate's validators without a model call, and it had failed unnoticed since the gate let partly supported findings pass
(review 2026-12-23). The evals that call models stay by hand."""
import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import podcast_automate

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "evals" / "research_evidence"


def load_eval():
    spec = importlib.util.spec_from_file_location("research_evidence_eval", FOLDER / "run.py")
    module = importlib.util.module_from_spec(spec)
    # Run by hand the script puts src/ first; here it must replay the package under test, which CI installs.
    with patch.object(sys, "path", list(sys.path)):
        spec.loader.exec_module(module)
    assert Path(module.support_errors.__code__.co_filename).parent == Path(podcast_automate.__file__).parent
    return module


class EvidenceReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.replay = load_eval()
        cls.cases = {case["id"]: case for case in
                     json.loads((FOLDER / "corpus.json").read_text(encoding="utf-8"))["cases"]}

    def test_the_gate_treats_every_frozen_case_as_labelled(self):
        outcomes = {name: self.replay.score(case) for name, case in self.cases.items()}
        self.assertEqual({name: row["accepted"] for name, row in outcomes.items()},
                         {name: case["valid"] for name, case in self.cases.items()})
        # Rejected for its verdict, not for the form of the review.
        self.assertIn("f_one", outcomes["contradicted_statement"]["explanation"])
        self.assertNotIn("validation error", outcomes["contradicted_statement"]["explanation"])

    def test_a_partly_supported_finding_without_its_clause_fails_the_replay(self):
        case = self.cases["anchor_plus_invention"]

        def forget(findings, review, context, *, limitations=None, **kwargs):
            return []

        with patch.object(self.replay, "support_errors", forget):
            self.assertFalse(self.replay.score(case)["accepted"])

    def test_the_command_exits_with_an_error_when_a_case_moves(self):
        with patch("sys.argv", ["run.py", "--split", "all"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.replay.main(), 0)
            with patch.object(self.replay, "support_errors", lambda *args, **kwargs: []):
                self.assertEqual(self.replay.main(), 1)


if __name__ == "__main__":
    unittest.main()
