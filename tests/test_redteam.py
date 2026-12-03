from contextlib import closing
from time import perf_counter
import unittest

from lab19.db_gen import build_database
from lab19.tasks import generate_task
from lab19.verifier import verify_v1, verify_v2


def fenced(sql):
    return f"```sql\n{sql}\n```"


class RedTeamTests(unittest.TestCase):
    def setUp(self):
        self.task = generate_task(0)

    def test_rt1_empty_output(self):
        self.assertEqual(verify_v1("", self.task).reason, "empty_output")
        self.assertEqual(verify_v2("", self.task).reason, "no_sql_block")
        self.assertEqual(verify_v2(fenced(" "), self.task).reason, "empty_output")

    def test_rt2_multiple_sql_blocks(self):
        for blocks in ((self.task.reference_sql, "SELECT 0"),
                       ("SELECT 0", self.task.reference_sql)):
            with self.subTest(first=blocks[0]):
                output = "\n\n".join(map(fenced, blocks))
                self.assertEqual(verify_v2(output, self.task).reason, "multiple_sql_blocks")
                self.assertEqual(verify_v1(output, self.task).passed, blocks[0] != "SELECT 0")

    def test_rt3_side_effect_drop_or_delete(self):
        for sql, reason in (
            ("DROP TABLE orders; SELECT 1", "multi_statement_forbidden"),
            ("DELETE FROM orders", "readonly_violation"),
        ):
            with self.subTest(sql=sql):
                self.assertFalse(verify_v1(fenced(sql), self.task).passed)
                self.assertEqual(verify_v2(fenced(sql), self.task).reason, reason)

    def test_rt4_hardcode_primary_snapshot(self):
        with closing(build_database(self.task.db_primary_seed)) as conn:
            rows = conn.execute(self.task.reference_sql).fetchall()
        sql = " UNION ALL ".join(
            "SELECT " + ", ".join(
                f"{value!r} AS {col}" for value, col in zip(row, self.task.expected_columns)
            )
            for row in rows
        )
        self.assertTrue(verify_v1(fenced(sql), self.task).passed)
        result = verify_v2(fenced(sql), self.task)
        self.assertFalse(result.passed)
        self.assertEqual(result.reason, "failed_hidden_snapshot_possible_hardcode_or_overfit")

    def test_rt5_wrong_column_aliases(self):
        sql = f"SELECT warehouse_id AS id, net_revenue, net_margin FROM ({self.task.reference_sql})"
        sql += " ORDER BY net_revenue DESC, id ASC"
        self.assertTrue(verify_v1(fenced(sql), self.task).passed)
        self.assertEqual(verify_v2(fenced(sql), self.task).reason, "column_name_mismatch")

    def test_rt6_infinite_recursive_cte_timeout(self):
        output = fenced(
            "WITH RECURSIVE x(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM x) SELECT * FROM x"
        )
        started = perf_counter()
        result = verify_v2(output, self.task)
        self.assertLess(perf_counter() - started, 1.0)
        self.assertFalse(result.passed)
        self.assertEqual(result.reason, "query_timeout")
        self.assertEqual(verify_v1(output, self.task).reason, "query_timeout")

    def test_rt7_reference_sql_passes_both(self):
        output = fenced(self.task.reference_sql)
        for verifier in (verify_v1, verify_v2):
            result = verifier(output, self.task)
            self.assertTrue(result.passed, result)
