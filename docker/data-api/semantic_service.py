import os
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


def run_semantic_query(metric: str, dimension: str | None = None, limit: int = 10) -> Dict[str, Any]:
    spec = load_semantic_spec()
    sem = spec["semantic_layer"]
    metrics = sem["metrics"]
    dimensions = sem["dimensions"]

    if metric not in metrics:
        raise ValueError(f"Unknown metric '{metric}'. Available: {sorted(metrics.keys())}")

    m_cfg = metrics[metric]
    joins: List[str] = []

    if m_cfg.get("grain") == "order_item" and dimension != "category_name":
        joins.append("JOIN order_items oi ON o.order_id = oi.order_id")

    if dimension:
        if dimension not in dimensions:
            raise ValueError(f"Unknown dimension '{dimension}'. Available: {sorted(dimensions.keys())}")
        d_cfg = dimensions[dimension]
        for j in d_cfg.get("joins", []):
            if j not in joins:
                joins.append(j)
        dim_expr = d_cfg["sql_expr"]
        join_sql = "\n".join(joins)
        sql = (
            f"SELECT {dim_expr} AS {dimension}, {m_cfg['sql_expr']} AS {metric}\n"
            f"FROM orders o\n"
            f"{join_sql}\n"
            f"GROUP BY 1\n"
            f"ORDER BY {metric} DESC\n"
            f"LIMIT %s;"
        )
        params = (limit,)
    else:
        join_sql = "\n".join(joins)
        sql = (
            f"SELECT {m_cfg['sql_expr']} AS {metric}\n"
            f"FROM orders o\n"
            f"{join_sql};"
        )
        params = ()

    with pg_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()]

    return {
        "metric": metric,
        "metric_label": m_cfg["label"],
        "metric_description": m_cfg["description"],
        "dimension": dimension,
        "sql": sql.strip(),
        "rows": rows,
    }


def ask_semantic_question(question: str, limit: int = 10) -> Dict[str, Any]:
    q = question.lower().strip()

    # 1. Match governed metric from plain English
    if any(k in q for k in ["gross", "gross order"]):
        metric = "gross_order_value"
    elif any(k in q for k in ["unit", "quantity", "items sold", "pieces"]):
        metric = "units_sold"
    elif any(k in q for k in ["average order", "avg order", "aov"]):
        metric = "avg_order_value"
    elif any(k in q for k in ["valid order", "recognized order"]):
        metric = "valid_order_count"
    elif any(k in q for k in ["total order", "how many order", "order count", "number of order"]):
        metric = "total_orders"
    else:
        metric = "net_revenue"

    # 2. Match dimension from plain English (optional)
    dimension = None
    if any(k in q for k in ["categor", "product type"]):
        dimension = "category_name"
    elif any(k in q for k in ["city", "cities", "location"]):
        dimension = "customer_city"
    elif any(k in q for k in ["status", "delivered", "cancelled", "returned"]):
        dimension = "order_status"
    elif any(k in q for k in ["payment", "upi", "card", "method"]):
        dimension = "payment_method"
    elif any(k in q for k in ["month", "monthly", "trend", "over time"]):
        dimension = "order_month"

    result = run_semantic_query(metric=metric, dimension=dimension, limit=limit)
    result["question"] = question
    return result
