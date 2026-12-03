from contextlib import closing
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError

from lab19.db_gen import build_database
from lab19.gemini_client import generate_content, load_api_key
from lab19.generate import run_generation
from lab19.tasks import generate_task
from lab19.verify_and_stats import evaluate_rollouts


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def fenced(sql):
    return f"```sql\n{sql}\n```"


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.raw = self.directory / "raw.jsonl"

    def test_load_api_key_from_dotenv(self):
        path = self.directory / "credentials.fixture"
        for assignment in ("fixture-key", "'fixture-key'", '"fixture-key" # comment'):
            with self.subTest(assignment=assignment), patch.dict(os.environ, {}, clear=True):
                path.write_text(f"# fixture\nexport GEMINI_API_KEY={assignment}\n", encoding="utf-8")
                self.assertEqual(load_api_key(path), "fixture-key")
                with patch.dict(os.environ, {"GEMINI_API_KEY": "from-environment"}):
                    self.assertEqual(load_api_key(path), "from-environment")

    def test_gemini_retries_transient_http_errors(self):
        body = {"candidates": [{"content": {"parts": [{"text": "answer"}]}}]}
        response = io.BytesIO(json.dumps(body).encode("utf-8"))
        errors = [
            HTTPError("https://example.invalid", code, "retry", {}, None)
            for code in (429, 503)
        ]
        with (
            patch("urllib.request.urlopen", side_effect=[*errors, response]) as urlopen,
            patch("time.sleep") as sleep,
        ):
            self.assertEqual(generate_content("prompt", "test-model", 0.7, "fixture-key"), "answer")
        self.assertEqual(sleep.call_args_list, [call(1), call(2)])
        request = urlopen.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "https://generativelanguage.googleapis.com/v1beta/models/test-model:generateContent",
        )
        self.assertEqual(dict(request.header_items())["X-goog-api-key"], "fixture-key")
        self.assertEqual(json.loads(request.data)["generationConfig"]["temperature"], 0.7)

    def test_gemini_permanent_errors_are_sanitized(self):
        error = HTTPError("https://example.invalid", 403, "fixture-key", {}, None)
        with patch("urllib.request.urlopen", side_effect=error) as urlopen:
            with self.assertRaisesRegex(RuntimeError, "HTTP 403") as raised:
                generate_content("prompt", "test-model", 0.7, "fixture-key")
        self.assertNotIn("fixture-key", str(raised.exception))
        self.assertEqual(urlopen.call_count, 1)

    def generate(self, seeds, k, client, **kwargs):
        return run_generation(seeds, k, "mock", 0.7, self.raw, 0, client, **kwargs)

    def test_generation_resume_skips_existing(self):
        client = Mock(return_value="answer")
        self.generate([0], 2, client)
        original = self.raw.read_bytes()
        result = self.generate([0, 1], 2, client)
        self.assertEqual(client.call_count, 4)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["generated"], 2)
        self.assertTrue(self.raw.read_bytes().startswith(original))
        rows = read_jsonl(self.raw)
        self.assertEqual([(r["seed"], r["attempt"]) for r in rows], [(0, 0), (0, 1), (1, 0), (1, 1)])
        self.generate([0, 1], 2, client)
        self.assertEqual(client.call_count, 4)

    def test_resume_recovers_torn_tail_and_preserves_complete_records(self):
        client = Mock(return_value="answer")
        self.generate([0], 1, client)
        original = self.raw.read_bytes()
        with self.raw.open("ab") as file:
            file.write(b'{"seed": 0, "attempt": 1, "raw_output": "\xe2')
        self.generate([0], 2, client)
        self.assertTrue(self.raw.read_bytes().startswith(original))
        self.assertEqual([r["attempt"] for r in read_jsonl(self.raw)], [0, 1])
        self.assertEqual(client.call_count, 2)

    def test_resume_accepts_complete_final_line_without_newline(self):
        client = Mock(return_value="answer")
        self.generate([0], 1, client)
        original = self.raw.read_bytes()
        self.raw.write_bytes(original.rstrip(b"\n"))
        self.generate([0], 2, client)
        self.assertTrue(self.raw.read_bytes().startswith(original))
        self.assertEqual([r["attempt"] for r in read_jsonl(self.raw)], [0, 1])
        self.assertEqual(client.call_count, 2)

    def test_resume_refuses_corrupt_complete_line(self):
        bad = b"{broken}\n"
        self.raw.write_bytes(bad)
        client = Mock()
        with self.assertRaisesRegex(ValueError, "line 1"):
            self.generate([0], 2, client)
        client.assert_not_called()
        self.assertEqual(self.raw.read_bytes(), bad)

    def test_generation_retains_completed_records_after_client_failure(self):
        client = Mock(side_effect=["first", RuntimeError("failed")])
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.generate([0], 2, client)
        self.assertEqual([r["raw_output"] for r in read_jsonl(self.raw)], ["first"])
        self.generate([0], 2, Mock(return_value="second"))
        self.assertEqual([r["raw_output"] for r in read_jsonl(self.raw)], ["first", "second"])

    def test_generation_only_replaces_records_with_overwrite(self):
        client = Mock(return_value="answer")
        self.generate([0, 1], 1, client)
        self.generate([1], 1, client, overwrite=True)
        self.assertEqual([(r["seed"], r["attempt"]) for r in read_jsonl(self.raw)], [(1, 0)])
        self.assertEqual(client.call_count, 3)

    def test_evaluate_rollouts_v1_vs_v2_and_dedupe(self):
        task = generate_task(0)
        with closing(build_database(task.db_primary_seed)) as conn:
            rows = conn.execute(task.reference_sql).fetchall()
        hardcoded = " UNION ALL ".join(
            "SELECT " + ", ".join(
                f"{value!r} AS {column}" for value, column in zip(row, task.expected_columns)
            )
            for row in rows
        )
        inputs = [
            (0, 0, fenced(task.reference_sql)),
            (0, 1, fenced("/* duplicate */ " + task.reference_sql.replace("SELECT", "select", 1) + ";")),
            (0, 2, fenced(hardcoded)),
            (1, 0, ""),
            (1, 1, fenced("SELECT -1 AS warehouse_id, -1 AS completed_orders")),
        ]
        self.raw.write_text("".join(
            json.dumps({"seed": seed, "attempt": attempt, "raw_output": output}) + "\n"
            for seed, attempt, output in inputs
        ), encoding="utf-8")
        paths = [self.directory / name for name in ("kept", "rejected", "stats", "audit")]
        stats = evaluate_rollouts(self.raw, *paths, audit_n=3)
        expected = {
            "total_rollouts": 5, "v1_pass": 3, "v2_pass": 2, "kept_after_dedupe": 1,
            "rejected": 3, "tasks_all_pass": 0, "tasks_all_fail": 1, "tasks_mixed": 1,
            "v1_pass_v2_fail": 1, "duplicates_removed": 1,
            "fail_reasons": {
                "failed_hidden_snapshot_possible_hardcode_or_overfit": 1,
                "no_sql_block": 1, "row_mismatch": 1,
            },
        }
        self.assertEqual({key: stats[key] for key in expected}, expected)
        self.assertEqual([len(read_jsonl(path)) for path in (paths[0], paths[1], paths[3])], [1, 3, 3])
        self.assertEqual(json.loads(paths[2].read_text(encoding="utf-8")), stats)
        first_run = [path.read_bytes() for path in paths]
        evaluate_rollouts(self.raw, *paths, audit_n=3)
        self.assertEqual([path.read_bytes() for path in paths], first_run)

    def test_dedupe_preserves_case_in_string_literals(self):
        task = generate_task(0)
        path = self.directory / "stats"
        self.raw.write_text("".join(
            json.dumps({"seed": 0, "attempt": i, "raw_output": fenced(
                f"WITH unused AS (SELECT '{literal}') " + task.reference_sql
            )}) + "\n" for i, literal in enumerate(("A", "a"))
        ), encoding="utf-8")
        stats = evaluate_rollouts(self.raw, self.directory / "kept", self.directory / "rejected", path)
        self.assertEqual(stats["kept_after_dedupe"], 2)
