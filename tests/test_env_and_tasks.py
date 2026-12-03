from contextlib import closing
import sqlite3
import unittest

from lab19.db_gen import SCHEMA_SQL, build_database, get_sample_rows
from lab19.tasks import generate_task


class DatabaseAndTasksTests(unittest.TestCase):
    def test_db_determinism(self):
        def snapshot(seed):
            with closing(build_database(seed)) as conn:
                tables = get_sample_rows(conn, limit=1000)
                self.assertEqual(
                    set(tables), {"warehouses", "products", "orders", "order_items"}
                )
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                return tables

        first, repeated, other = snapshot(7), snapshot(7), snapshot(8)
        self.assertEqual(first, repeated)
        for table in first:
            self.assertNotEqual(first[table], other[table], table)

    def test_all_8_templates_covered_and_valid(self):
        templates = set()
        for seed in range(50):
            with self.subTest(seed=seed):
                task = generate_task(seed)
                templates.add(task.template_id)
                self.assertEqual(task.db_hidden_seed - task.db_primary_seed, 10_000)
                results = []
                for db_seed in (task.db_primary_seed, task.db_hidden_seed):
                    with closing(build_database(db_seed)) as conn:
                        cursor = conn.execute(task.reference_sql)
                        self.assertEqual(
                            [col[0] for col in cursor.description], task.expected_columns
                        )
                        rows = cursor.fetchall()
                    self.assertTrue(rows)
                    results.append(rows)
                self.assertNotEqual(*results)
        self.assertEqual(len(templates), 8)

    def test_task_determinism(self):
        self.assertEqual(generate_task(7), generate_task(7))

    def test_analytics_on_controlled_snapshot(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(SCHEMA_SQL + """
                INSERT INTO warehouses (warehouse_id, region) VALUES (1, 'North');
                INSERT INTO products (product_id, category, unit_price) VALUES
                    (1, 'A', 100), (2, 'A', 100), (3, 'B', 100), (4, 'B', 100),
                    (5, 'A', 100), (6, 'C', 100);
                INSERT INTO orders VALUES
                    (1, 1, 'Gold', 'COMPLETED', '2026-01-02', NULL),
                    (2, 1, 'Gold', 'COMPLETED', '2026-01-03', 25),
                    (3, 1, 'Gold', 'COMPLETED', '2026-03-01', 0),
                    (4, 1, 'Gold', 'RETURNED', '2026-03-02', 20);
                INSERT INTO order_items VALUES
                    (1, 1, 1, 3, 20), (2, 1, 2, 2, 20), (3, 1, 3, 1, 20),
                    (4, 2, 3, 4, 20), (5, 3, 1, 1, 20), (6, 3, 4, 1, 20),
                    (7, 4, 5, 2, 20);
            """)
            expected_by_seed = {
                0: [(1, 1100.0, 860.0)],
                1: [(1, 1)],
                2: [(1, 400.0, 36.36), (3, 400.0, 72.73), (2, 200.0, 90.91)],
                3: [("A", "B", 2, 800.0)],
                4: [(1, "2026-03", 200.0, 900.0, -77.78, 550.0)],
                5: [("A", 2, 200.0, 200.0), ("B", 4, 100.0, 300.0)],
                6: [("North", "Gold", 3, 2, 66.67, 860.0)],
                7: [(1, 1100.0, 860.0, 64.0, 796.0, 5.82)],
            }
            for seed, expected in expected_by_seed.items():
                with self.subTest(seed=seed):
                    sql = generate_task(seed).reference_sql
                    self.assertEqual(conn.execute(sql).fetchall(), expected)

            conn.execute("UPDATE orders SET discount_pct = 20 WHERE order_id = 2")
            self.assertEqual(conn.execute(generate_task(0).reference_sql).fetchall(), [])

            conn.execute("UPDATE orders SET discount_pct = 25 WHERE order_id = 2")
            conn.execute("UPDATE products SET unit_price = 75 WHERE product_id = 2")
            conn.execute("UPDATE products SET unit_price = 87.5 WHERE product_id = 3")
            rows = conn.execute(generate_task(2).reference_sql).fetchall()
            self.assertEqual(rows, [(1, 400.0, 40.0), (3, 350.0, 75.0)])
