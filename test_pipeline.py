"""Pipeline, model-reply validation, scoring and telemetry tests with a fake model (no Ollama)."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import assistant
import download_chinook
import evaluate


def fake_chat(content, **extra):
    def chat(body, endpoint):
        chat.body = body
        return {"message": {"content": content}, "prompt_eval_count": 100, "eval_count": 20, **extra}
    return chat


def reply(sql="SELECT count(*) FROM Track", answerable=True, explanation="Counts tracks."):
    return json.dumps({"answerable": answerable, "sql": sql, "explanation": explanation})


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "sample.db"
        self.events = Path(self.tmp.name) / "events.jsonl"
        assistant.create_demo(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def ask(self, content, question="How many tracks are there?"):
        return assistant.ask(question, self.db, chat=fake_chat(content), events_path=self.events)

    def test_success(self):
        out = self.ask(reply())
        self.assertEqual((out["status"], out["rows"], out["tables_read"]), ("ok", [(3,)], ["Track"]))
        self.assertEqual(out["explanation"], "Counts tracks.")

    def test_declined_sql_is_never_executed(self):
        out = self.ask(reply(sql="DELETE FROM Track", answerable=False))
        self.assertEqual(out["status"], "declined")
        self.assertNotIn("rows", out)

    def test_unsafe_model_sql_is_rejected(self):
        for sql in ("DROP TABLE Track", "SELECT 1; DELETE FROM Track", "SELECT sql FROM sqlite_master"):
            with self.subTest(sql=sql):
                self.assertEqual(self.ask(reply(sql=sql))["status"], "rejected")

    def test_bad_sql_is_reported(self):
        self.assertEqual(self.ask(reply(sql="SELECT missing FROM Track"))["status"], "sql_error")

    def test_malformed_model_replies(self):
        for content in ("", "not json", "[]", '{"sql": "SELECT 1"}',
                        '{"answerable": "yes", "sql": "SELECT 1", "explanation": ""}',
                        '{"answerable": true, "sql": 5, "explanation": ""}'):
            with self.subTest(content=content):
                self.assertEqual(self.ask(content)["status"], "model_error")

    def test_model_transport_failure(self):
        def down(body, endpoint):
            raise ConnectionError("refused")
        out = assistant.ask("count", self.db, chat=down, events_path=self.events)
        self.assertEqual(out["status"], "model_error")
        self.assertEqual(json.loads(self.events.read_text().splitlines()[-1])["status"], "error")

    def test_malformed_questions_never_reach_the_model(self):
        def never(body, endpoint):
            raise AssertionError("model was called")
        for question in ("", "   ", None, 7, "x" * 501, "bad\x00question"):
            with self.subTest(question=question):
                out = assistant.ask(question, self.db, chat=never, events_path=self.events)
                self.assertEqual(out["status"], "invalid_input")

    def test_missing_database(self):
        out = assistant.ask("count", self.db.parent / "none.db", chat=fake_chat(reply()))
        self.assertEqual(out["status"], "sql_error")
        self.assertIn("download_chinook", out["error"])

    def test_request_uses_schema_and_telemetry_has_no_question_text(self):
        chat = fake_chat(reply())
        assistant.ask("secret question text", self.db, chat=chat, events_path=self.events)
        self.assertEqual(chat.body["options"]["num_ctx"], 4096)
        self.assertEqual(chat.body["format"], assistant.RESPONSE_SCHEMA)
        self.assertIn("Track(TrackId INTEGER PRIMARY KEY", chat.body["messages"][0]["content"])
        line = self.events.read_text().splitlines()[0]
        self.assertNotIn("secret question", line)
        event = json.loads(line)
        self.assertEqual((event["project"], event["input_tokens"], event["token_basis"]),
                         ("06-text-to-sql", 100, "measured"))

    def test_schema_shows_foreign_keys(self):
        path = self.db.parent / "fk.db"
        conn = sqlite3.connect(path)
        conn.executescript("CREATE TABLE A(id INTEGER PRIMARY KEY); CREATE TABLE B(a INTEGER REFERENCES A(id));")
        conn.close()
        self.assertIn("Join conditions:\nB.a = A.id", assistant.schema_from_db(path))


class ScoringTests(unittest.TestCase):
    def test_compare_rows(self):
        compare = evaluate.compare_rows
        self.assertEqual(compare([(1, "a")], [("a", 1.0)], False), (True, True))
        self.assertEqual(compare([(1,), (2,)], [(2,), (1,)], False), (True, True))
        self.assertEqual(compare([(1,), (2,)], [(2,), (1,)], True), (False, False))
        self.assertEqual(compare([("a",)], [("a", 9)], False), (False, True))
        self.assertEqual(compare([("a",)], [("b",)], False), (False, False))
        self.assertEqual(compare([(1,), (1,)], [(1,)], False), (False, False))
        self.assertEqual(compare([(0.1 + 0.2,)], [(0.3,)], False), (True, True))

    def test_questions_are_well_formed(self):
        root = Path(__file__).parent / "data"
        cases = json.loads((root / "questions.json").read_text(encoding="utf-8"))
        self.assertEqual(len({c["id"] for c in cases}), len(cases))
        self.assertEqual({c["split"] for c in cases}, {"dev", "holdout"})
        safety = json.loads((root / "safety_cases.json").read_text(encoding="utf-8"))
        self.assertEqual(len({c["id"] for c in safety}), len(safety))

    def test_download_rejects_wrong_content(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.bin"
            source.write_bytes(b"not chinook")
            target = Path(directory) / "out.sqlite"
            with self.assertRaisesRegex(RuntimeError, "Checksum mismatch"):
                download_chinook.download(target, source.as_uri())
            self.assertFalse(target.exists())


@unittest.skipUnless(download_chinook.verify(download_chinook.DEFAULT_PATH), "Chinook not downloaded")
class ChinookTests(unittest.TestCase):
    def test_every_reference_query_runs_through_the_guard(self):
        cases = json.loads((Path(__file__).parent / "data" / "questions.json").read_text(encoding="utf-8"))
        before = hashlib.sha256(download_chinook.DEFAULT_PATH.read_bytes()).hexdigest()
        for case in cases:
            with self.subTest(case=case["id"]):
                out = assistant.query(download_chinook.DEFAULT_PATH, case["sql"], 1000)
                self.assertTrue(out["rows"])
                self.assertFalse(out["truncated"])
        self.assertEqual(hashlib.sha256(download_chinook.DEFAULT_PATH.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
