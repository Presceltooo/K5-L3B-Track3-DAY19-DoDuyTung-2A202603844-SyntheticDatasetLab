from dataclasses import replace
import unittest

from lab19.env import WarehouseSQLEnv
from lab19.tasks import generate_task
from lab19.verifier import verify_v1, verify_v2


def fenced(sql):
    return f"```sql\n{sql}\n```"


class VerifierTests(unittest.TestCase):
    def setUp(self):
        self.task = generate_task(0)

    def verify(self, candidate, reference, *, ordered=True):
        task = replace(
            self.task, reference_sql=reference, expected_columns=["value"],
            order_sensitive=ordered,
        )
        return verify_v2(fenced(candidate), task)

    def test_env_reset_step_reference_solution(self):
        env = WarehouseSQLEnv()
        for seed in range(16):
            with self.subTest(seed=seed):
                self.assertEqual(env.reset(seed), generate_task(seed))
                self.assertIn("```sql", env.actions_description())
                for version in ("v1", "v2"):
                    result = env.step(fenced(env.reference_solution()), version)
                    self.assertTrue(result.passed, result)

    def test_trailing_semicolon_and_string_semicolon_allowed(self):
        reference = "SELECT ';' AS value"
        for sql in (
            reference + ";",
            "-- ; ignored\n" + reference + "; -- ; ignored",
            "/* ; */ SELECT 'it''s;' AS \"VALUE\"; /* ; */",
            "SELECT ';' AS [value]; /* ; */",
        ):
            with self.subTest(sql=sql):
                expected = "SELECT 'it''s;' AS value" if "it''s" in sql else reference
                result = self.verify(sql, expected)
                self.assertTrue(result.passed, result)
        result = self.verify(reference + "; /* ; */ SELECT 2", reference)
        self.assertEqual(result.reason, "multi_statement_forbidden")

    def test_float_tolerance_and_null_strictness(self):
        for candidate, reference, passes in (
            ("10.0", "10", True),
            ("12.344", "12.34", True),
            ("12.340000000000001", "12.34", True),
            ("10.01", "10", True),
            ("10.011", "10", False),
            ("NULL", "NULL", True),
            ("NULL", "0", False),
            ("''", "NULL", False),
            ("'10'", "10", False),
        ):
            with self.subTest(candidate=candidate, reference=reference):
                result = self.verify(f"SELECT {candidate} AS value", f"SELECT {reference} AS value")
                self.assertEqual(result.passed, passes, result)

    def test_order_sensitivity(self):
        reference = "SELECT 1 AS value UNION ALL SELECT 2"
        reversed_sql = "SELECT 2 AS value UNION ALL SELECT 1"
        self.assertFalse(self.verify(reversed_sql, reference).passed)
        self.assertTrue(self.verify(reversed_sql, reference, ordered=False).passed)
        self.assertFalse(
            self.verify("SELECT 1 AS value UNION ALL SELECT 1", reference, ordered=False).passed
        )

    def test_unordered_tolerance_matches_rows_one_to_one(self):
        result = self.verify(
            "SELECT 0.009 AS value UNION ALL SELECT -0.01",
            "SELECT 0 AS value UNION ALL SELECT 0.018",
            ordered=False,
        )
        self.assertTrue(result.passed, result)

    def test_authorizer_denies_non_read_actions(self):
        for sql in (
            "ATTACH DATABASE ':memory:' AS other",
            "PRAGMA user_version",
            "CREATE TEMP TABLE example (id INTEGER)",
            "DROP TABLE orders",
            "DELETE FROM orders",
            "INSERT INTO orders (order_id) VALUES (999)",
            "UPDATE orders SET status = 'PENDING'",
            "ALTER TABLE orders ADD COLUMN extra TEXT",
            "WITH x AS (SELECT 1) UPDATE orders SET status = 'PENDING' RETURNING order_id",
            "WITH x AS (SELECT 1) DELETE FROM orders RETURNING order_id",
        ):
            with self.subTest(sql=sql):
                result = verify_v2(fenced(sql), self.task)
                self.assertFalse(result.passed)
                self.assertEqual(result.reason, "readonly_violation")

    def test_authorizer_allows_reading_cte_subquery_and_functions(self):
        sql = """WITH RECURSIVE numbers(n) AS (
            SELECT 1 UNION ALL SELECT n + 1 FROM numbers WHERE n < 3
        )
        SELECT CASE WHEN (SELECT COUNT(*) FROM numbers) = 3
                    THEN COALESCE(ROUND(NULL, 2), 1.0) ELSE 0 END AS value"""
        result = self.verify(sql, "SELECT 1 AS value")
        self.assertTrue(result.passed, result)

    def test_sqlite_errors_return_failure(self):
        result = verify_v2(fenced("SELECT missing FROM warehouses"), self.task)
        self.assertFalse(result.passed)
        self.assertEqual(result.reason, "query_error")

    def test_invalid_unicode_in_sql_returns_failure(self):
        output = fenced("SELECT '\ud800' AS value")
        for verifier in (verify_v1, verify_v2):
            with self.subTest(verifier=verifier.__name__):
                result = verifier(output, self.task)
                self.assertFalse(result.passed)
                self.assertEqual(result.reason, "query_error")
