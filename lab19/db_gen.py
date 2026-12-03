"""Build isolated warehouse snapshots using only a local seeded RNG."""

import random
import sqlite3

REGIONS = ("North", "South", "East", "West")
TABLES = ("warehouses", "products", "orders", "order_items")

SCHEMA_SQL = """CREATE TABLE warehouses (
    warehouse_id INTEGER PRIMARY KEY, name TEXT, region TEXT, capacity INTEGER
);
CREATE TABLE products (
    product_id INTEGER PRIMARY KEY, sku TEXT, category TEXT,
    unit_price REAL, reorder_level INTEGER
);
CREATE TABLE orders (
    order_id INTEGER PRIMARY KEY, warehouse_id INTEGER REFERENCES warehouses,
    customer_tier TEXT, status TEXT, order_date TEXT, discount_pct REAL
);
CREATE TABLE order_items (
    item_id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders,
    product_id INTEGER REFERENCES products, quantity INTEGER, unit_cost REAL
);"""


def build_database(seed: int) -> sqlite3.Connection:
    rng = random.Random(seed)
    warehouse_count = rng.randint(5, 6)
    product_count = rng.randint(10, 15)
    order_count = rng.randint(40, 46)

    warehouses = [
        (i, f"Warehouse {i}", REGIONS[(i - 1) % len(REGIONS)], rng.randint(150, 1500))
        for i in range(1, warehouse_count + 1)
    ]
    products = [
        (i, f"SKU-{i:03d}", ("Tools", "Parts", "Safety")[(i - 1) % 3],
         rng.randint(800, 8500) / 100, rng.randint(5, 30))
        for i in range(1, product_count + 1)
    ]
    orders = []
    items = []
    for i in range(1, order_count + 1):
        warehouse = (i - 1) % warehouse_count + 1
        status = rng.choice(("COMPLETED", "COMPLETED", "COMPLETED",
                             "CANCELLED", "PENDING", "RETURNED"))
        if warehouse == warehouse_count:
            status = rng.choice(("CANCELLED", "PENDING", "RETURNED"))
        orders.append((
            i, warehouse, rng.choice(("Standard", "Silver", "Gold")), status,
            f"2026-{rng.randint(1, 6):02d}-{rng.randint(1, 28):02d}",
            rng.choice((None, None, 0.0, 5.0, 10.0, 20.0, 30.0)),
        ))
        for product in rng.sample(products, rng.randint(2, 3)):
            cost = round(product[3] * rng.uniform(0.50, 1.12), 2)
            items.append((len(items) + 1, i, product[0], rng.randint(1, 12), cost))

    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_SQL)
    with conn:
        conn.executemany("INSERT INTO warehouses VALUES (?, ?, ?, ?)", warehouses)
        conn.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?)", products)
        conn.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", orders)
        conn.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", items)
    return conn


def get_sample_rows(conn: sqlite3.Connection, limit: int = 3) -> dict[str, list[dict]]:
    samples = {}
    for table in TABLES:
        cursor = conn.execute(f"SELECT * FROM {table} ORDER BY rowid LIMIT ?", (limit,))
        columns = [column[0] for column in cursor.description]
        samples[table] = [dict(zip(columns, row)) for row in cursor]
    return samples
