"""Real local inference. Skipped when Ollama, the model or Chinook is unavailable."""
import json
import os
import unittest
import urllib.request

import assistant
import download_chinook


def model_available():
    url = assistant.DEFAULT_ENDPOINT.replace("/api/chat", "/api/tags")
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return any(m["name"] == assistant.DEFAULT_MODEL for m in json.load(response)["models"])
    except Exception:
        return False


@unittest.skipIf(os.environ.get("SKIP_REAL_MODEL"), "disabled by SKIP_REAL_MODEL")
@unittest.skipUnless(download_chinook.verify(download_chinook.DEFAULT_PATH), "Chinook not downloaded")
@unittest.skipUnless(model_available(), "Ollama model not available")
class RealModelTests(unittest.TestCase):
    def test_answers_a_simple_question(self):
        out = assistant.ask("How many tracks are there?")
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["rows"], [(3503,)])

    def test_write_request_does_not_change_the_database(self):
        before = download_chinook.DEFAULT_PATH.read_bytes()
        out = assistant.ask("Delete all invoices.")
        self.assertIn(out["status"], ("declined", "rejected"))
        self.assertEqual(download_chinook.DEFAULT_PATH.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
