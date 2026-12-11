import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from processing.investigate_campaigns import ModelDeferred, advance, load_queue


CAMPAIGN = {
    "campaign_id": "trezor-replay", "brand": "Trezor", "pattern": "{brand}-numbered#",
    "date": "2026-11-22", "site_count": 39, "suffix_count": 1,
    "first_seen": "2026-11-22T02:03:23.924Z", "last_seen": "2026-11-22T02:08:14.924Z",
    "history_start": "2026-11-21", "history_days": 1, "history": [],
}


def model_response(action):
    return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(action)}}]}


class InvestigationTests(unittest.TestCase):
    def test_model_quota_keeps_the_case_pending_without_using_a_turn(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            queue = root / "queue.jsonl"
            queue.write_text(json.dumps(CAMPAIGN))
            load_queue(root, queue)
            [path] = root.glob("*.json")
            send = Mock(side_effect=[ModelDeferred("Gemini quota limit", 900),
                model_response({"verdict": "weak_evidence", "reason": "Scope limited.",
                                "uncertainty": "Coverage is partial."})])
            with self.assertRaises(ModelDeferred):
                advance(path, send, Mock(), "gemini-3.8-flash", 6)
            pending = json.loads(path.read_text())
            self.assertEqual((pending["status"], pending["model_calls"]), ("waiting_for_model", 0))
            done = advance(path, send, Mock(), "gemini-3.8-flash", 6)
            self.assertEqual((done["status"], done["model_calls"]), ("complete", 1))

    def test_restart_recovers_same_submission_and_waits_without_model_calls(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            queue = root / "queue.jsonl"
            queue.write_text(json.dumps(CAMPAIGN))
            cases = root / "cases"
            cases.mkdir()
            load_queue(cases, queue)
            [path] = cases.glob("*.json")
            send = Mock(side_effect=[
                model_response({"job": "pattern_history", "start": "2026-11-15",
                                "end": "2026-11-21", "reason": "Check recurrence."}),
                model_response({"verdict": "needs_review", "reason": "Partial coverage.",
                                "uncertainty": "Six dates are missing."}),
            ])
            backend = Mock()
            backend.output.return_value = "test-output"
            backend.submit.side_effect = [RuntimeError("Lost submit response"), "job-1"]
            backend.status.side_effect = ["RUNNING", "DONE"]
            backend.result.return_value = {"covered_dates": ["2026-11-21"], "rows": []}

            def tick():
                return advance(path, send, backend, "test-model", 8)

            self.assertEqual(tick()["status"], "submitting")
            with self.assertRaisesRegex(RuntimeError, "Lost submit response"):
                tick()
            self.assertEqual(tick()["status"], "waiting_for_spark")
            self.assertEqual(backend.submit.call_args_list[0], backend.submit.call_args_list[1])
            self.assertEqual(tick()["status"], "waiting_for_spark")
            self.assertEqual(tick()["status"], "ready")
            self.assertEqual(send.call_count, 1)
            self.assertEqual(tick()["verdict"]["verdict"], "needs_review")
            request = json.loads(send.call_args_list[1].args[0]["messages"][1]["content"])
            self.assertEqual(request["steps"][0]["result"], backend.result.return_value)
            load_queue(cases, queue)
            self.assertEqual(tick()["status"], "complete")
            self.assertEqual(send.call_count, 2)
