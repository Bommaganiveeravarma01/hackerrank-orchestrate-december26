"""Exercise planner availability, worker protocol and fallbacks without a model."""
import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from intent import prompt_for
from model import Interpreter


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.job = prompt_for({"question": "Which placements are eligible?"}, {"allocation"})
        self.messages = io.StringIO()
        warning_stream = redirect_stderr(self.messages)
        warning_stream.__enter__()
        self.addCleanup(warning_stream.__exit__, None, None, None)

    def test_auto_non_apple_host_skips_compilation(self):
        with patch("model.platform.system", return_value="Linux"), patch("model.subprocess.run") as run:
            with Interpreter() as model:
                result = model.interpret(self.job)
            run.assert_not_called()
        self.assertIn("lexical", self.messages.getvalue())
        self.assertEqual(result["engine"], "lexical")
        self.assertTrue(result["fallback_reason"])
        self.assertEqual(result["usage"]["calls"], 0)
        self.assertIsNone(result["usage"]["provider"])

    def test_explicit_apple_requires_available_host(self):
        with patch("model.apple_unavailable", return_value="No compiler"):
            with self.assertRaisesRegex(RuntimeError, "No compiler"):
                with Interpreter("apple"):
                    self.fail("Apple planner should not start")

    def test_lexical_does_not_probe_platform(self):
        with patch("model.apple_unavailable") as probe, Interpreter("lexical") as model:
            self.assertIsNone(model.interpret(self.job)["fallback_reason"])
            probe.assert_not_called()

    def test_auto_compile_timeout_is_not_a_model_call(self):
        with patch("model.apple_unavailable", return_value=None), patch(
                "model.subprocess.run", side_effect=subprocess.TimeoutExpired("swiftc", 120)):
            with Interpreter() as model:
                self.assertIsNone(model.tmp)
                result = model.interpret(self.job)
        self.assertIn("startup failed", result["fallback_reason"])
        self.assertEqual(result["usage"]["calls"], 0)

    def _worker(self, code):
        popen = subprocess.Popen
        for mock in (patch("model.apple_unavailable", return_value=None),
                     patch("model.subprocess.run"),
                     patch("model.subprocess.Popen", side_effect=lambda _cmd, **opts:
                           popen([sys.executable, "-u", "-c", code], **opts))):
            mock.start()
            self.addCleanup(mock.stop)

    @unittest.skipUnless(os.name == "posix", "Apple worker uses POSIX pipes")
    def test_invalid_startup_handshake_disables_worker(self):
        self._worker("print('not JSON')")
        with Interpreter() as model:
            result = model.interpret(self.job)
            self.assertEqual(result["usage"]["calls"], 0)
            self.assertIsNone(model.worker)
            self.assertIn("startup failed", result["fallback_reason"])

    @unittest.skipUnless(os.name == "posix", "Apple worker uses POSIX pipes")
    def test_incomplete_reply_times_out_and_stops_subsequent_model_calls(self):
        self._worker("""import time
print('{"ready":true}')
input()
print('{', end='')
time.sleep(10)
""")
        with Interpreter() as model:
            model.timeout = 0.1
            first = model.interpret(self.job)
            self.assertIn("timed out", first["fallback_reason"])
            self.assertEqual(first["usage"]["calls"], 1)
            self.assertIsNone(first["usage"]["input_tokens"])
            self.assertIsNone(model.worker)
            second = model.interpret(self.job)
            self.assertEqual(second["usage"]["calls"], 0)
            self.assertEqual(second["fallback_reason"], first["fallback_reason"])

    @unittest.skipUnless(os.name == "posix", "Apple worker uses POSIX pipes")
    def test_refusal_does_not_disable_worker_for_other_cases(self):
        self._worker("""import json
print('{"ready":true}')
input()
print('{"error":"declined"}')
job = json.loads(input())
item = dict(focus=job["quotes"][0], analysis=job["tools"][0], check="Check?")
print(json.dumps(dict(interpretation=item, input_tokens=32, output_tokens=13)))
""")
        with Interpreter() as model:
            first = model.interpret(self.job)
            second = model.interpret(self.job)
        self.assertEqual(first["engine"], "lexical")
        self.assertEqual(first["fallback_reason"], "declined")
        self.assertEqual(second["engine"], "apple")
        self.assertIsNone(second["fallback_reason"])
        self.assertEqual(second["usage"]["output_tokens"], 13)


if __name__ == "__main__":
    unittest.main()
