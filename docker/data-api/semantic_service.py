import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import yaml
from psycopg2.extras import RealDictCursor

from ingest_service import pg_conn

SEMANTIC_YAML_PATH = Path(
    os.environ.get("SEMANTIC_YAML_PATH", "/semantic_layer/retail_ontology.yaml")
)


def load_semantic_spec() -> Dict[str, Any]:
    if not SEMANTIC_YAML_PATH.exists():
        raise FileNotFoundError(f"Semantic layer YAML not found at {SEMANTIC_YAML_PATH}")
    return yaml.safe_load(SEMANTIC_YAML_PATH.read_text(encoding="utf-8"))


def _is_safe_readonly_sql(sql: str) -> bool:
    cleaned = sql.strip().rstrip(";").strip()
    upper = cleaned.upper()
    if not upper.startswith(("SELECT", "WITH")):
        return False
    forbidden = ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE", "CREATE", "GRANT", "REVOKE")
    return not any(re.search(rf"\b{kw}\b", upper) for kw in forbidden)


def _get_live_schema_summary() -> str:
    with pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_name, column_name, data_type
                FROM information_schema.columns
                WHERE table_schema = 'public'
                ORDER BY table_name, ordinal_position;
                """
            )
            tables: Dict[str, List[str]] = {}
            for tbl, col, dtype in cur.fetchall():
                tables.setdefault(tbl, []).append(f"{col} ({dtype})")
    return "\n".join(f"- {t}: {', '.join(cols)}" for t, cols in tables.items())


def _call_llm_for_sql(question: str, schema_text: str, ontology_text: str, limit: int) -> str | None:
    system_prompt = (
        "You are a PostgreSQL expert. Using the schema and retail ontology below, write ONLY a single "
        f"read-only PostgreSQL SELECT query (no markdown fences, no commentary) with LIMIT {limit}.\n\n"
        f"Schema:\n{schema_text}\n\nOntology & Business Rules:\n{ontology_text}"
    )

    openai_key = os.environ.get("OPENAI_API_KEY")
    if openai_key:
        try:
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps({
                    "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                    "temperature": 0,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": question},
                    ],
                }).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {openai_key}",
                },
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"].strip()
        except Exception:
            pass

    gemini_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if gemini_key:
        try:
            model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            req = urllib.request.Request(
                url,
                data=json.dumps({
                    "contents": [{"parts": [{"text": f"{system_prompt}\n\nQuestion: {question}"}]}]
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception:
            pass

    return None


def run_semantic_query(metric: str, dimension: str | None = None, limit: int = 10) -> Dict[str, Any]:
    spec = load_semantic_spec()
    sem = spec["semantic_layer"]
    metrics = sem["metrics"]
    dimensions = sem["dimensions"]

    if metric not in metrics:
        raise ValueError(f"Unknown metric '{metric}'. Available: {sorted(metrics.keys())}")

    m_cfg = metrics[metric]
    joins: List[str] = []

    if m_cfg.get("grain") == "inventory":
        base_from = "FROM inventory inv"
        if dimension == "product_name":
            joins.append("JOIN products p ON inv.product_id = p.product_id")
        elif dimension == "category_name":
            joins.append("JOIN products p ON inv.product_id = p.product_id")
            joins.append("JOIN categories cat ON p.category_id = cat.category_id")
        elif dimension and dimension != "warehouse_location":
            raise ValueError(f"Metric '{metric}' cannot be sliced by '{dimension}'. Try warehouse_location, product_name, or category_name.")
    else:
        base_from = "FROM orders o"
        if m_cfg.get("grain") == "order_item" and dimension not in ("category_name", "product_name"):
            joins.append("JOIN order_items oi ON o.order_id = oi.order_id")
        if dimension == "warehouse_location":
            raise ValueError(f"Metric '{metric}' cannot be sliced by 'warehouse_location'. Try stock_on_hand.")

    if dimension:
        if dimension not in dimensions:
            raise ValueError(f"Unknown dimension '{dimension}'. Available: {sorted(dimensions.keys())}")
        d_cfg = dimensions[dimension]
        if m_cfg.get("grain") != "inventory":
            for j in d_cfg.get("joins", []):
                if j not in joins:
                    joins.append(j)
        dim_expr = d_cfg["sql_expr"]
        join_sql = "\n".join(joins)
        sql = (
            f"SELECT {dim_expr} AS {dimension}, {m_cfg['sql_expr']} AS {metric}\n"
            f"{base_from}\n"
            f"{join_sql}\n"
            f"GROUP BY 1\n"
            f"ORDER BY {metric} DESC\n"
            f"LIMIT {int(limit)};"
        )
    else:
        join_sql = "\n".join(joins)
        sql = (
            f"SELECT {m_cfg['sql_expr']} AS {metric}\n"
            f"{base_from}\n"
            f"{join_sql};"
        )

    with pg_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql)
            rows = [dict(r) for r in cur.fetchall()]

    return {
        "metric": metric,
        "metric_label": m_cfg["label"],
        "metric_description": m_cfg["description"],
        "dimension": dimension,
        "sql": sql.strip(),
        "rows": rows,
    }


def _adhoc_postgres_sql(question: str, limit: int) -> tuple[str, str, str]:
    q = question.lower()
    n = int(limit)

    if any(k in q for k in ["batch", "etl", "loaded_at"]):
        return (
            "ETL Batch Control History",
            "Loaded data batches tracked in etl_batch_control.",
            f"SELECT batch_name, batch_type, row_counts, loaded_at FROM etl_batch_control ORDER BY loaded_at DESC LIMIT {n};",
        )

    if any(k in q for k in ["inventory", "warehouse", "stock"]):
        if "low" in q or "least" in q or "lowest" in q:
            return (
                "Lowest Stock Products",
                "Products with lowest inventory quantity on hand.",
                f"SELECT p.product_name, inv.warehouse_location, inv.quantity_on_hand FROM inventory inv JOIN products p ON inv.product_id = p.product_id ORDER BY inv.quantity_on_hand ASC LIMIT {n};",
            )
        return (
            "Warehouse Inventory Summary",
            "Stocked product counts and total units on hand by warehouse.",
            f"SELECT warehouse_location, COUNT(*) AS stocked_skus, SUM(quantity_on_hand) AS total_units FROM inventory GROUP BY warehouse_location ORDER BY total_units DESC LIMIT {n};",
        )

    if any(k in q for k in ["payment", "upi", "refund", "failed", "credit_card", "debit_card", "cod", "netbanking"]):
        for st in ("failed", "refunded", "pending", "completed"):
            if st in q:
                return (
                    f"{st.title()} Payments",
                    f"Payments with status = '{st}'.",
                    f"SELECT payment_id, order_id, payment_method, amount, payment_date, status FROM payments WHERE status = '{st}' ORDER BY payment_date DESC LIMIT {n};",
                )
        return (
            "Payments Breakdown",
            "Payment counts and totals by method and status.",
            f"SELECT payment_method, status, COUNT(*) AS payment_count, ROUND(SUM(amount), 2) AS total_amount FROM payments GROUP BY payment_method, status ORDER BY total_amount DESC LIMIT {n};",
        )

    if any(k in q for k in ["expensive", "highest price", "costliest", "cheapest", "lowest price", "price"]):
        order_dir = "ASC" if any(k in q for k in ["cheap", "lowest price"]) else "DESC"
        return (
            "Products by Price",
            f"Active products ordered by price ({order_dir}).",
            f"SELECT p.product_id, p.sku, p.product_name, c.category_name, p.price FROM products p JOIN categories c ON p.category_id = c.category_id WHERE NOT p.is_deleted ORDER BY p.price {order_dir} LIMIT {n};",
        )

    if any(k in q for k in ["cancelled", "returned", "delivered", "shipped", "processing", "pending"]) and "order" in q:
        for st in ("cancelled", "returned", "delivered", "shipped", "processing", "pending"):
            if st in q:
                return (
                    f"{st.title()} Orders",
                    f"Recent orders with status = '{st}'.",
                    f"SELECT o.order_id, c.first_name || ' ' || c.last_name AS customer_name, o.order_date, o.status, o.total_amount FROM orders o JOIN customers c ON o.customer_id = c.customer_id WHERE o.status = '{st}' ORDER BY o.order_date DESC LIMIT {n};",
                )

    if any(k in q for k in ["categor"]):
        return (
            "Categories Overview",
            "Product categories with active product count and average price.",
            f"SELECT c.category_id, c.category_name, COUNT(p.product_id) AS product_count, ROUND(COALESCE(AVG(p.price), 0), 2) AS avg_price FROM categories c LEFT JOIN products p ON c.category_id = p.category_id AND NOT p.is_deleted GROUP BY c.category_id, c.category_name ORDER BY product_count DESC LIMIT {n};",
        )

    if any(k in q for k in ["customer", "buyer"]):
        return (
            "Customers Overview",
            "Active customers with order count and total spend.",
            f"SELECT c.customer_id, c.first_name || ' ' || c.last_name AS customer_name, c.email, c.city, COUNT(o.order_id) AS order_count, ROUND(COALESCE(SUM(o.total_amount), 0), 2) AS total_spent FROM customers c LEFT JOIN orders o ON c.customer_id = o.customer_id WHERE NOT c.is_deleted GROUP BY c.customer_id, c.first_name, c.last_name, c.email, c.city ORDER BY total_spent DESC LIMIT {n};",
        )

    if any(k in q for k in ["product", "sku"]):
        return (
            "Products Catalog",
            "Active products with category and unit price.",
            f"SELECT p.product_id, p.sku, p.product_name, c.category_name, p.price FROM products p JOIN categories c ON p.category_id = c.category_id WHERE NOT p.is_deleted ORDER BY p.product_id DESC LIMIT {n};",
        )

    if any(k in q for k in ["order"]):
        return (
            "Recent Orders",
            "Most recent orders with customer and status.",
            f"SELECT o.order_id, c.first_name || ' ' || c.last_name AS customer_name, o.order_date, o.status, o.total_amount FROM orders o JOIN customers c ON o.customer_id = c.customer_id ORDER BY o.order_date DESC LIMIT {n};",
        )

    return (
        "PostgreSQL Database Overview",
        "Row counts across all retail tables in ai_setup.",
        "SELECT 'categories' AS table_name, COUNT(*) AS row_count FROM categories "
        "UNION ALL SELECT 'products', COUNT(*) FROM products "
        "UNION ALL SELECT 'customers', COUNT(*) FROM customers "
        "UNION ALL SELECT 'orders', COUNT(*) FROM orders "
        "UNION ALL SELECT 'order_items', COUNT(*) FROM order_items "
        "UNION ALL SELECT 'payments', COUNT(*) FROM payments "
        "UNION ALL SELECT 'inventory', COUNT(*) FROM inventory "
        "UNION ALL SELECT 'etl_batch_control', COUNT(*) FROM etl_batch_control;",
    )


def ask_semantic_question(question: str, limit: int = 10) -> Dict[str, Any]:
    q = question.lower().strip()

    # 1. Extract "top N" / "first N" / "limit N"
    m_limit = re.search(r"\b(?:top|first|limit)\s+(\d+)\b", q)
    if m_limit:
        limit = max(1, min(100, int(m_limit.group(1))))

    # 2. Check if question is an explicit Semantic Layer metric/dimension query
    metric = None
    if any(k in q for k in ["gross", "gross order"]):
        metric = "gross_order_value"
    elif any(k in q for k in ["unit", "quantity", "items sold", "pieces"]):
        metric = "units_sold"
    elif any(k in q for k in ["stock", "inventory", "on hand"]) and any(k in q for k in ["warehouse", "categor", "product", "total"]):
        metric = "stock_on_hand"
    elif any(k in q for k in ["average order", "avg order", "aov"]):
        metric = "avg_order_value"
    elif any(k in q for k in ["valid order", "recognized order"]):
        metric = "valid_order_count"
    elif any(k in q for k in ["total order", "how many order", "order count", "number of order"]):
        metric = "total_orders"
    elif any(k in q for k in ["revenue", "sale", "sales", "turnover"]):
        metric = "net_revenue"

    dimension = None
    if any(k in q for k in ["warehouse"]):
        dimension = "warehouse_location"
    elif any(k in q for k in ["categor", "product type"]):
        dimension = "category_name"
    elif any(k in q for k in ["product", "sku"]):
        dimension = "product_name"
    elif any(k in q for k in ["city", "cities", "location"]):
        dimension = "customer_city"
    elif any(k in q for k in ["customer", "buyer"]):
        dimension = "customer_name"
    elif any(k in q for k in ["status", "delivered", "cancelled", "returned"]):
        dimension = "order_status"
    elif any(k in q for k in ["payment", "upi", "card", "method"]):
        dimension = "payment_method"
    elif any(k in q for k in ["month", "monthly", "trend", "over time"]):
        dimension = "order_month"

    # Use Semantic Layer when a clear metric (and compatible dimension) matched,
    # and it's not an ad-hoc filter like "failed payments" or "most expensive"
    is_adhoc_filter = any(k in q for k in ["failed", "refunded", "expensive", "cheap", "batch", "etl", "list ", "show all", "overview", "tables"])
    if metric and not is_adhoc_filter:
        try:
            result = run_semantic_query(metric=metric, dimension=dimension, limit=limit)
            result["question"] = question
            return result
        except ValueError:
            pass

    # 3. Optional LLM Text-to-SQL when an API key is configured
    spec = load_semantic_spec()
    schema_text = _get_live_schema_summary()
    llm_sql = _call_llm_for_sql(question, schema_text, yaml.safe_dump(spec), limit)
    if llm_sql:
        cleaned = re.sub(r"^```(?:sql)?\s*|\s*```$", "", llm_sql.strip(), flags=re.IGNORECASE).strip()
        if _is_safe_readonly_sql(cleaned):
            try:
                with pg_conn() as conn:
                    with conn.cursor(cursor_factory=RealDictCursor) as cur:
                        cur.execute(cleaned)
                        rows = [dict(r) for r in cur.fetchall()]
                return {
                    "question": question,
                    "metric": "llm_postgres_sql",
                    "metric_label": "PostgreSQL AI Query (Schema + Ontology)",
                    "metric_description": "Generated read-only SQL using live PostgreSQL schema and Ontology rules.",
                    "dimension": None,
                    "sql": cleaned,
                    "rows": rows,
                }
            except Exception:
                pass

    # 4. Schema-aware Ad-Hoc PostgreSQL Fallback (no LLM required)
    label, desc, sql = _adhoc_postgres_sql(question, limit)
    with pg_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql)
            rows = [dict(r) for r in cur.fetchall()]

    return {
        "question": question,
        "metric": "postgres_adhoc_sql",
        "metric_label": label,
        "metric_description": desc,
        "dimension": None,
        "sql": sql,
        "rows": rows,
    }
