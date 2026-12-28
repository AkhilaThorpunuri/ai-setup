# How the Ontology & Semantic Layer Work (Beginner-Friendly Top-Down Flow)

This single top-down diagram shows every step from when you type a question in your browser (`http://localhost:8080/data-control`) to when the answer appears on your screen.

```mermaid
%%{init: {'themeVariables': {'fontSize': '22px'}, 'flowchart': {'nodeSpacing': 32, 'rankSpacing': 48, 'padding': 20, 'useMaxWidth': false}}}%%
flowchart TB
    S1["1. You type a plain-English question\nExample: What is net revenue by category?\n(in your Browser at /data-control)"]
    S2["2. Web Page sends your question to the server\ndata-control.html sends POST /api/semantic/ask"]
    S3["3. Nginx routes the request to the backend\nnginx.conf forwards /api/... to data-api:8000"]
    S4["4. Backend API receives and checks the question\napp.py (FastAPI) receives the request"]
    S5["5. Question Matcher figures out what you want\nsemantic_service.py picks Metric = net_revenue\nand Dimension = category_name"]
    S6["6. Rulebook is loaded from disk\nretail_ontology.yaml is opened"]
    S7["7. ONTOLOGY LAYER checks the meaning & rules\nKnows Orders connect to Items -> Products -> Categories\nand excludes cancelled & returned orders"]
    S8["8. SEMANTIC LAYER picks the exact formula\nGets the governed SQL formula for net_revenue\nand the required table JOINs for category_name"]
    S9["9. SQL Query Builder writes the safe SQL\nCombines SELECT + JOINs + FILTER + GROUP BY"]
    S10["10. Database Connector sends SQL to PostgreSQL\ningest_service.py connects to tinitiate-ai-postgres (:5432)"]
    S11["11. PostgreSQL runs the query on real data\nReads ai_setup tables and calculates the totals"]
    S12["12. Backend packs the answer as JSON\nSends back: Matched Metric + SQL used + Result Rows"]
    S13["13. Web Page displays the final answer\nShows the SQL box and the Category Revenue Table"]

    S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7 --> S8 --> S9 --> S10 --> S11 --> S12 --> S13
```
