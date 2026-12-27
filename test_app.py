"""Headless UI tests (Streamlit AppTest). Offline mode needs neither Ollama nor a download."""
import json
import unittest
from pathlib import Path
from unittest import mock

try:
    from streamlit.testing.v1 import AppTest
except ImportError:  # pragma: no cover
    AppTest = None

import assistant
import download_chinook

APP = str(Path(__file__).parent / "app.py")


@unittest.skipIf(AppTest is None, "streamlit not installed")
class OfflineAppTests(unittest.TestCase):
    def setUp(self):
        self.app = AppTest.from_file(APP, default_timeout=30).run()
        self.app.sidebar.radio[0].set_value("Offline templates (synthetic demo)").run()

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def test_template_question_shows_sql_and_rows(self):
        self.click("Ask")
        self.assertIn("SUM(i.Total)", self.app.code[0].value)
        self.assertEqual(self.app.dataframe[0].value["Country"].tolist(), ["Canada", "USA"])

    def test_guard_tab_rejects_a_write(self):
        self.click("Run through guard")
        self.assertIn("rejected: Only SELECT", self.app.error[0].value)

    def test_unsupported_question_is_an_error_not_a_crash(self):
        self.app.text_input(key="q-revenue by country").input("what is love").run()
        self.click("Ask")
        self.assertIn("invalid_input", self.app.error[0].value)


@unittest.skipIf(AppTest is None, "streamlit not installed")
@unittest.skipUnless(download_chinook.verify(download_chinook.DEFAULT_PATH), "Chinook not downloaded")
class ModelModeAppTests(unittest.TestCase):
    def test_model_flow_with_fake_model(self):
        content = json.dumps({"answerable": True, "sql": "SELECT COUNT(*) AS n FROM Artist",
                              "explanation": "Counts artists."})
        fake = mock.Mock(return_value={"message": {"content": content}})
        with mock.patch.object(assistant, "ollama_chat", fake), mock.patch.object(assistant, "log_event"):
            app = AppTest.from_file(APP, default_timeout=30).run()
            next(b for b in app.button if b.label == "Ask").click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.dataframe[0].value["n"].tolist(), [275])
        self.assertEqual(app.text[0].value, "Counts artists.")


if __name__ == "__main__":
    unittest.main()
