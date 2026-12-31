"""
MCP (Model Context Protocol) Server for the Retail Ontology & Semantic Layer.

Exposes dedicated MCP tools backed by `semantic_layer/retail_ontology.yaml`
and `tinitiate-ai-data-api` (`http://localhost:8080/api/semantic*`):
  - `ontology_get_schema()`
  - `semantic_list_metrics_and_dimensions()`
  - `semantic_run_query(metric, dimension, limit)`
  - `semantic_ask_question(question, limit)`

Usage:
  - stdio (default, for MCP clients / AI IDEs / MCP Inspector):
      python semantic_layer/mcp_server.py
  - HTTP transport (optional):
      python semantic_layer/mcp_server.py --transport streamable-http
"""

import argparse
import json
import os
from pathlib import Path
from typing import Optional

import requests
import yaml
from dotenv import load_dotenv
try:
    from mcp.server.mcpserver import MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer

load_dotenv()

DATA_API_BASE_URL = os.environ.get("DATA_API_BASE_URL", "http://localhost:8080").rstrip("/")
YAML_PATH = Path(__file__).resolve().parent / "retail_ontology.yaml"

mcp = MCPServer("tinitiate-retail-ontology-semantic-mcp")


def _load_yaml() -> dict:
    try:
        resp = requests.get(f"{DATA_API_BASE_URL}/api/semantic", timeout=5)
        if resp.ok:
            return resp.json()
    except Exception:
        pass
    return yaml.safe_load(YAML_PATH.read_text(encoding="utf-8"))


@mcp.tool()
def ontology_get_schema() -> str:
    """Return the Retail Ontology: entities, relationships, and business rules."""
    spec = _load_yaml()
    return json.dumps(spec.get("ontology", {}), indent=2)


@mcp.tool()
def semantic_list_metrics_and_dimensions() -> str:
    """List all governed metrics and sliceable dimensions in the Semantic Layer."""
    spec = _load_yaml()
    sem = spec.get("semantic_layer", {})
    summary = {
        "metrics": {
            k: {"label": v.get("label"), "description": v.get("description"), "grain": v.get("grain")}
            for k, v in sem.get("metrics", {}).items()
        },
        "dimensions": {
            k: {"label": v.get("label"), "joins": v.get("joins", [])}
            for k, v in sem.get("dimensions", {}).items()
        },
    }
    return json.dumps(summary, indent=2)


@mcp.tool()
def semantic_run_query(metric: str, dimension: Optional[str] = None, limit: int = 10) -> str:
    """Run a governed Semantic Layer query (metric + optional dimension) against PostgreSQL."""
    resp = requests.post(
        f"{DATA_API_BASE_URL}/api/semantic/query",
        json={"metric": metric, "dimension": dimension, "limit": limit},
        timeout=15,
    )
    if not resp.ok:
        return json.dumps({"error": resp.text, "status_code": resp.status_code}, indent=2)
    return json.dumps(resp.json(), indent=2)


@mcp.tool()
def semantic_ask_question(question: str, limit: int = 10) -> str:
    """Ask a plain-English business question using the Retail Ontology & Semantic Layer."""
    resp = requests.post(
        f"{DATA_API_BASE_URL}/api/semantic/ask",
        json={"question": question, "limit": limit},
        timeout=15,
    )
    if not resp.ok:
        return json.dumps({"error": resp.text, "status_code": resp.status_code}, indent=2)
    return json.dumps(resp.json(), indent=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="MCP Server for Retail Ontology & Semantic Layer")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    args = parser.parse_args()
    mcp.run(transport=args.transport)
