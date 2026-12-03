"""Seeded task templates and their reference queries."""

from contextlib import closing
from dataclasses import dataclass
from itertools import count
import json
import random

from .db_gen import REGIONS, SCHEMA_SQL, build_database, get_sample_rows

ACTION_FORMAT = "Return exactly one fenced ```sql code block with one SELECT or WITH query."
NET = "i.quantity * p.unit_price * (1 - COALESCE(o.discount_pct, 0) / 100.0)"
COST = "i.quantity * i.unit_cost"
ITEM_JOINS = """FROM orders AS o
JOIN order_items AS i ON i.order_id = o.order_id
JOIN products AS p ON p.product_id = i.product_id"""
REVENUE_RULE = (
    "For these snapshots, all fields used in the calculation are populated except "
    "orders.discount_pct. Treat a NULL discount as 0. For each order_items row, "
    "item net revenue is order_items.quantity * products.unit_price * "
    "(1 - COALESCE(orders.discount_pct, 0) / 100.0). Item cost is "
    "order_items.quantity * order_items.unit_cost. Join items to orders by order_id "
    "and to products by product_id. Order region comes from warehouses.region via "
    "orders.warehouse_id. Use unrounded values for calculations, filters and ranks. "
    "Apply SQLite ROUND(value, 2) only to the specified final outputs. Keep counts "
    "and other integer results exact. Compare and sort text using SQLite BINARY collation."
)


@dataclass(frozen=True)
class TaskSpec:
    seed: int
    template_id: str
    question: str
    expected_columns: list[str]
    order_sensitive: bool
    reference_sql: str
    prompt: str
    db_primary_seed: int
    db_hidden_seed: int


def _template(seed: int) -> tuple[str, str, str, str]:
    rng = random.Random(seed)
    match seed % 8:
        case 0:
            minimum_discount = rng.choice((5, 8, 10))
            return (
                "warehouse_order_and_item_metrics",
                "warehouse_id net_revenue net_margin",
                "Use only COMPLETED orders. For each warehouse_id, average "
                "COALESCE(orders.discount_pct, 0) over all its COMPLETED orders, counting "
                "each order once even if it has multiple items or no items. Separately "
                "compute distinct_products as the number of distinct product_id values "
                "in the items of those orders. Keep warehouses with distinct_products "
                f"at least 4 and an unrounded average discount_pct at least {minimum_discount} "
                "percentage points. Return net_revenue as the sum of item net revenue "
                "and net_margin as the sum of (item net revenue minus item cost) over "
                "those items. Round net_revenue and net_margin to 2 decimals. ORDER BY "
                "the rounded net_revenue DESC, then warehouse_id ASC.",
                f"""SELECT o.warehouse_id,
       ROUND(SUM({NET}), 2) AS net_revenue,
       ROUND(SUM({NET} - {COST}), 2) AS net_margin
{ITEM_JOINS}
JOIN (
    SELECT warehouse_id
    FROM orders
    WHERE status = 'COMPLETED'
    GROUP BY warehouse_id
    HAVING AVG(COALESCE(discount_pct, 0)) >= {minimum_discount}
) AS eligible ON eligible.warehouse_id = o.warehouse_id
WHERE o.status = 'COMPLETED'
GROUP BY o.warehouse_id
HAVING COUNT(DISTINCT i.product_id) >= 4
ORDER BY net_revenue DESC, o.warehouse_id ASC""",
            )
        case 1:
            return (
                "warehouse_orders_with_below_average_products",
                "warehouse_id completed_orders",
                "For every product in products, define units_sold as the sum of "
                "order_items.quantity from COMPLETED orders only. Use 0 for a product "
                "with no such items. For each category, compute category_avg as the "
                "arithmetic mean of units_sold over all its products, including zeros "
                "and before any product is filtered out. Select products with "
                "units_sold strictly less than category_avg. For each warehouse_id, "
                "completed_orders is the number of distinct COMPLETED order_id values "
                "containing at least one item from the selected products. Omit "
                "warehouses with zero such orders. Keep the mean unrounded and "
                "return the count as an integer. ORDER BY completed_orders ASC, "
                "then warehouse_id ASC.",
                """WITH completed_sales AS (
    SELECT i.product_id, SUM(i.quantity) AS units_sold
    FROM orders AS o
    JOIN order_items AS i ON i.order_id = o.order_id
    WHERE o.status = 'COMPLETED'
    GROUP BY i.product_id
), compared AS (
    SELECT p.product_id, COALESCE(s.units_sold, 0) AS units_sold,
           AVG(COALESCE(s.units_sold, 0)) OVER (PARTITION BY p.category) AS avg_units
    FROM products AS p
    LEFT JOIN completed_sales AS s ON s.product_id = p.product_id
), below_average AS (
    SELECT product_id FROM compared WHERE units_sold < avg_units
)
SELECT o.warehouse_id, COUNT(DISTINCT o.order_id) AS completed_orders
FROM orders AS o
JOIN order_items AS i ON i.order_id = o.order_id
JOIN below_average AS b ON b.product_id = i.product_id
WHERE o.status = 'COMPLETED'
GROUP BY o.warehouse_id
ORDER BY completed_orders ASC, o.warehouse_id ASC""",
            )
        case 2:
            region = rng.choice(REGIONS)
            threshold = rng.choice((75, 80, 85))
            return (
                "regional_product_pareto",
                "product_id net_revenue cumulative_share_pct",
                f"Use items from COMPLETED orders in the '{region}' region only. "
                "For each product with at least one such item, compute net_revenue "
                "as the sum of its item net revenue. The denominator is the sum of "
                "net_revenue across all those products before applying the cutoff. "
                "If that total is zero, return no rows. Order the products by "
                "unrounded net_revenue DESC, then product_id ASC. For each product, "
                "compute the prior share as 100.0 times the sum of unrounded "
                "net_revenue of all strictly preceding products divided by the "
                "denominator, using a sum of 0 before the first row. Keep the row "
                f"exactly when its prior share is strictly less than {threshold}. "
                "This includes the row that first meets or exceeds the threshold. "
                "cumulative_share_pct uses the same formula with the current "
                "product's revenue included in the numerator. Round net_revenue and "
                "cumulative_share_pct to 2 decimals. ORDER BY unrounded net_revenue "
                "DESC, then product_id ASC.",
                f"""WITH sales AS (
    SELECT i.product_id, SUM({NET}) AS revenue
    {ITEM_JOINS}
    JOIN warehouses AS w ON w.warehouse_id = o.warehouse_id
    WHERE o.status = 'COMPLETED' AND w.region = '{region}'
    GROUP BY i.product_id
), shares AS (
    SELECT product_id, revenue, SUM(revenue) OVER () AS total_revenue,
           SUM(revenue) OVER (
               ORDER BY revenue DESC, product_id ASC
               ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
           ) AS prior_revenue
    FROM sales
)
SELECT product_id, ROUND(revenue, 2) AS net_revenue,
       ROUND(100.0 * (COALESCE(prior_revenue, 0) + revenue) / total_revenue, 2)
           AS cumulative_share_pct
FROM shares
WHERE total_revenue <> 0
  AND 100.0 * COALESCE(prior_revenue, 0) / total_revenue < {threshold}
ORDER BY revenue DESC, product_id ASC""",
            )
        case 3:
            return (
                "completed_order_category_pairs",
                "category_a category_b shared_orders net_revenue",
                "Use only COMPLETED orders. Return one row for each pair of distinct "
                "product categories that co-occur in at least one such order, with "
                "category_a < category_b. For each pair, shared_orders is the count "
                "of distinct order_id values containing at least one item from each "
                "of the two categories. For these orders sum the item net revenue "
                "of all items in either of the two categories as net_revenue. Count "
                "each eligible item once per pair, even when an order contains "
                "multiple items in each category. An item can contribute to multiple "
                "different pairs. Round net_revenue to 2 decimals and keep "
                "shared_orders as an integer. ORDER BY shared_orders DESC, then "
                "category_a ASC, then category_b ASC.",
                f"""WITH order_categories AS (
    SELECT o.order_id, p.category, SUM({NET}) AS category_revenue
    {ITEM_JOINS}
    WHERE o.status = 'COMPLETED'
    GROUP BY o.order_id, p.category
)
SELECT a.category AS category_a, b.category AS category_b, COUNT(*) AS shared_orders,
       ROUND(SUM(a.category_revenue + b.category_revenue), 2) AS net_revenue
FROM order_categories AS a
JOIN order_categories AS b ON a.order_id = b.order_id AND a.category < b.category
GROUP BY a.category, b.category
ORDER BY shared_orders DESC, category_a ASC, category_b ASC""",
            )
        case 4:
            return (
                "warehouse_monthly_growth",
                "warehouse_id month net_revenue previous_net_revenue mom_growth_pct rolling_2m_avg_rev",
                "For each warehouse_id, use only COMPLETED orders. Group by "
                "month = substr(orders.order_date, 1, 7). A month appears in the "
                "series if it has at least one COMPLETED order. Its net_revenue is "
                "the sum of item net revenue from those orders, or 0 if they have "
                "no items. Within each warehouse, in month ASC order, "
                "previous_net_revenue is the revenue of the immediately preceding "
                "month in that warehouse's series, even when calendar months are "
                "missing. mom_growth_pct = 100.0 * (net_revenue - previous_net_revenue) "
                "/ previous_net_revenue, with NULL when previous_net_revenue is 0. "
                "rolling_2m_avg_rev is the average of revenue over ROWS BETWEEN 1 "
                "PRECEDING AND CURRENT ROW in the same warehouse and month order. "
                "Compute both windows before omitting the first month of each "
                "warehouse, where previous_net_revenue is NULL. Round all four "
                "numeric metrics to 2 decimals. ORDER BY warehouse_id ASC, then month ASC.",
                f"""WITH monthly AS (
    SELECT o.warehouse_id, substr(o.order_date, 1, 7) AS month,
           COALESCE(SUM({NET}), 0) AS revenue
    FROM orders AS o
    LEFT JOIN order_items AS i ON i.order_id = o.order_id
    LEFT JOIN products AS p ON p.product_id = i.product_id
    WHERE o.status = 'COMPLETED'
    GROUP BY o.warehouse_id, substr(o.order_date, 1, 7)
), history AS (
    SELECT warehouse_id, month, revenue,
           LAG(revenue) OVER (PARTITION BY warehouse_id ORDER BY month ASC) AS previous,
           AVG(revenue) OVER (
               PARTITION BY warehouse_id ORDER BY month ASC
               ROWS BETWEEN 1 PRECEDING AND CURRENT ROW
           ) AS rolling_average
    FROM monthly
)
SELECT warehouse_id, month, ROUND(revenue, 2) AS net_revenue,
       ROUND(previous, 2) AS previous_net_revenue,
       ROUND(100.0 * (revenue - previous) / NULLIF(previous, 0), 2) AS mom_growth_pct,
       ROUND(rolling_average, 2) AS rolling_2m_avg_rev
FROM history
WHERE previous IS NOT NULL
ORDER BY warehouse_id ASC, month ASC""",
            )
        case 5:
            return (
                "category_second_revenue_rank",
                "category product_id net_revenue gap_to_first",
                "For each product with at least one item on a COMPLETED order, compute "
                "net_revenue as the sum of net revenue from those items only. Within "
                "each category, compute DENSE_RANK by unrounded net_revenue DESC only. "
                "Products with equal unrounded revenues share a rank. Include every "
                "product with rank exactly 2 and omit categories with fewer than two "
                "distinct revenues. For each returned product, gap_to_first is the "
                "maximum unrounded product net_revenue in the same category minus "
                "this product's unrounded net_revenue. Round net_revenue and "
                "gap_to_first to 2 decimals. ORDER BY category ASC, then product_id ASC.",
                f"""WITH sales AS (
    SELECT p.category, p.product_id, SUM({NET}) AS revenue
    {ITEM_JOINS}
    WHERE o.status = 'COMPLETED'
    GROUP BY p.category, p.product_id
), ranked AS (
    SELECT category, product_id, revenue,
           DENSE_RANK() OVER (PARTITION BY category ORDER BY revenue DESC) AS revenue_rank,
           MAX(revenue) OVER (PARTITION BY category) AS top_revenue
    FROM sales
)
SELECT category, product_id, ROUND(revenue, 2) AS net_revenue,
       ROUND(top_revenue - revenue, 2) AS gap_to_first
FROM ranked
WHERE revenue_rank = 2
ORDER BY category ASC, product_id ASC""",
            )
        case 6:
            return (
                "regional_tier_multi_category_rate",
                "region customer_tier completed_orders multi_category_orders multi_category_pct net_margin",
                "Use only COMPLETED orders. Return one row per (region, customer_tier) "
                "with at least one such order. Count each order_id once in "
                "completed_orders, including orders without items. Count it once in "
                "multi_category_orders if its items span at least 2 distinct product "
                "categories. An order without items has 0 categories. "
                "multi_category_pct = 100.0 * multi_category_orders / completed_orders. "
                "net_margin is the sum of (item net revenue minus item cost) over all "
                "items on the group's COMPLETED orders, including orders with fewer "
                "than 2 categories. Use 0 for an empty margin sum. Round "
                "multi_category_pct and net_margin to 2 decimals. ORDER BY the "
                "rounded multi_category_pct DESC, then region ASC, then customer_tier ASC.",
                f"""WITH per_order AS (
    SELECT o.order_id, w.region, o.customer_tier,
           COUNT(DISTINCT p.category) AS distinct_categories,
           COALESCE(SUM({NET} - {COST}), 0) AS margin
    FROM orders AS o
    JOIN warehouses AS w ON w.warehouse_id = o.warehouse_id
    LEFT JOIN order_items AS i ON i.order_id = o.order_id
    LEFT JOIN products AS p ON p.product_id = i.product_id
    WHERE o.status = 'COMPLETED'
    GROUP BY o.order_id, w.region, o.customer_tier
)
SELECT region, customer_tier, COUNT(*) AS completed_orders,
       SUM(CASE WHEN distinct_categories >= 2 THEN 1 ELSE 0 END) AS multi_category_orders,
       ROUND(100.0 * SUM(CASE WHEN distinct_categories >= 2 THEN 1 ELSE 0 END)
             / COUNT(*), 2) AS multi_category_pct,
       ROUND(SUM(margin), 2) AS net_margin
FROM per_order
GROUP BY region, customer_tier
ORDER BY multi_category_pct DESC, region ASC, customer_tier ASC""",
            )
        case 7:
            return (
                "warehouse_profit_after_returns",
                "warehouse_id completed_net_revenue completed_net_margin return_loss effective_profit return_loss_pct",
                "Keep warehouses with at least one COMPLETED order and at least one "
                "RETURNED order. Order presence counts even for orders without items. "
                "completed_net_revenue is the sum of item net revenue on COMPLETED "
                "orders. completed_net_margin is the sum of (item net revenue minus "
                "item cost) on COMPLETED orders. return_loss is the sum of "
                "(item cost + 0.15 * item net revenue) on RETURNED orders, using "
                "each returned order's own discount. Use 0 for any empty item sum. "
                "effective_profit = completed_net_margin - return_loss. "
                "return_loss_pct = 100.0 * return_loss / completed_net_revenue, "
                "with NULL when completed_net_revenue is 0. Round all five "
                "numeric metrics to 2 decimals after computing effective_profit "
                "and return_loss_pct. ORDER BY the rounded effective_profit DESC, "
                "then warehouse_id ASC.",
                f"""WITH totals AS (
    SELECT o.warehouse_id,
           COALESCE(SUM({NET}) FILTER (WHERE o.status = 'COMPLETED'), 0) AS revenue,
           COALESCE(SUM({NET} - {COST})
                    FILTER (WHERE o.status = 'COMPLETED'), 0) AS margin,
           COALESCE(SUM({COST} + 0.15 * ({NET}))
                    FILTER (WHERE o.status = 'RETURNED'), 0) AS loss
    FROM orders AS o
    LEFT JOIN order_items AS i ON i.order_id = o.order_id
    LEFT JOIN products AS p ON p.product_id = i.product_id
    WHERE o.status IN ('COMPLETED', 'RETURNED')
    GROUP BY o.warehouse_id
    HAVING COUNT(*) FILTER (WHERE o.status = 'COMPLETED') > 0
       AND COUNT(*) FILTER (WHERE o.status = 'RETURNED') > 0
)
SELECT warehouse_id, ROUND(revenue, 2) AS completed_net_revenue,
       ROUND(margin, 2) AS completed_net_margin, ROUND(loss, 2) AS return_loss,
       ROUND(margin - loss, 2) AS effective_profit,
       ROUND(100.0 * loss / NULLIF(revenue, 0), 2) AS return_loss_pct
FROM totals
ORDER BY effective_profit DESC, warehouse_id ASC""",
            )


def generate_task(seed: int) -> TaskSpec:
    template_id, column_names, question, sql = _template(seed)
    columns = column_names.split()
    for primary_seed in count(seed):
        hidden_seed = primary_seed + 10_000
        with closing(build_database(primary_seed)) as primary, closing(
            build_database(hidden_seed)
        ) as hidden:
            primary_rows = primary.execute(sql).fetchall()
            hidden_rows = hidden.execute(sql).fetchall()
            if primary_rows and hidden_rows and primary_rows != hidden_rows:
                samples = get_sample_rows(primary)
                break

    prompt = (
        f"Write a SQLite query for this warehouse database.\n\n"
        f"Schema:\n{SCHEMA_SQL}\n\n"
        f"Example rows (there are more rows in each table):\n{json.dumps(samples, indent=2)}\n\n"
        f"{REVENUE_RULE}\n{question}\n"
        f"Return these exact column names in order: {', '.join(columns)}.\n{ACTION_FORMAT}"
    )
    return TaskSpec(
        seed, template_id, question, columns, True, sql, prompt, primary_seed, hidden_seed
    )
