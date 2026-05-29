"""Load Bobapedia atomic facts (data/facts.jsonl) into Neo4j.

Two layers:

  BASE (lossless, fully traceable — every number keeps doc+page+quote):
    (:Company)-[:REPORTS]->(:Fact)-[:FROM]->(:Source)
    (:Fact)-[:IN_CATEGORY]->(:Category)

  MODEL OVERLAY (the value-chain model the analysis uses):
    (:Company)-[:CONSUMES   {pct,value,period,confidence,...}]->(:CostFactor)   # Cost DNA
    (:Company)-[:HAS_FACTOR {value,period,confidence,...}]->(:Factor)           # Operating Levers
    (:Company)-[:SENSITIVE_TO {value,period,confidence,...}]->(:Factor)         # Sensitivity Triggers

Every overlay edge carries source_doc/page/confidence, so the model stays auditable.
Run after Neo4j is up and .env is filled:  python src/load_graph.py
"""

import os
import re
import json
import hashlib

from dotenv import load_dotenv
from neo4j import GraphDatabase

FACTS_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "facts.jsonl")

# category -> which model bucket the fact belongs to
MODEL_GROUP = {
    "成本结构": "CostDNA", "供应链": "CostDNA", "成本": "CostDNA",
    "门店": "Lever", "加盟经济": "Lever", "产能": "Lever", "地理": "Lever", "运营": "Lever",
    "风险敏感度": "Sensitivity", "存货": "Sensitivity",
}

# Cost DNA: field pattern -> CostFactor name (None = use regex group 1)
COST_RULES = [
    (re.compile(r"^raw_material_cost_pct"), "原材料(按性质)"),
    (re.compile(r"^transportation_cost_pct"), "运输(按性质)"),
    (re.compile(r"^employee.*pct"), "员工薪酬(按性质)"),
    (re.compile(r"^depreciation.*pct"), "折旧摊销(按性质)"),
    (re.compile(r"^原材料成本占比_(.+)$"), None),
]

CONSTRAINTS = [
    "CREATE CONSTRAINT company_name IF NOT EXISTS FOR (c:Company) REQUIRE c.name IS UNIQUE",
    "CREATE CONSTRAINT fact_id IF NOT EXISTS FOR (f:Fact) REQUIRE f.fact_id IS UNIQUE",
    "CREATE CONSTRAINT source_doc IF NOT EXISTS FOR (s:Source) REQUIRE s.doc IS UNIQUE",
    "CREATE CONSTRAINT category_name IF NOT EXISTS FOR (c:Category) REQUIRE c.name IS UNIQUE",
    "CREATE CONSTRAINT costfactor_name IF NOT EXISTS FOR (c:CostFactor) REQUIRE c.name IS UNIQUE",
    "CREATE CONSTRAINT factor_name IF NOT EXISTS FOR (c:Factor) REQUIRE c.name IS UNIQUE",
]

BASE_CYPHER = """
UNWIND $rows AS r
MERGE (co:Company {name: r.brand})
MERGE (s:Source {doc: r.source_doc})
MERGE (cat:Category {name: r.category})
MERGE (f:Fact {fact_id: r.fact_id})
  SET f.field = r.field, f.value = r.value, f.unit = r.unit, f.period = r.period,
      f.confidence = r.confidence, f.verify_status = r.verify_status,
      f.page = r.page, f.quote = r.quote, f.category = r.category,
      f.model_group = r.model_group
MERGE (co)-[:REPORTS]->(f)
MERGE (f)-[:FROM]->(s)
MERGE (f)-[:IN_CATEGORY]->(cat)
"""

CONSUMES_CYPHER = """
UNWIND $rows AS r
MERGE (co:Company {name: r.brand})
MERGE (cf:CostFactor {name: r.factor})
MERGE (co)-[c:CONSUMES {fact_id: r.fact_id}]->(cf)
  SET c.value = r.value, c.pct = r.pct, c.period = r.period,
      c.confidence = r.confidence, c.source_doc = r.source_doc, c.page = r.page
"""

FACTOR_CYPHER = """
UNWIND $rows AS r
MERGE (co:Company {name: r.brand})
MERGE (fa:Factor {name: r.factor})
MERGE (co)-[e:%s {fact_id: r.fact_id}]->(fa)
  SET e.value = r.value, e.period = r.period, e.unit = r.unit,
      e.confidence = r.confidence, e.source_doc = r.source_doc, e.page = r.page
"""


def first_number(value):
    """Pull the first numeric token out of a value string (None if absent)."""
    m = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
    return float(m.group()) if m else None


def cost_factor_for(field):
    for rx, name in COST_RULES:
        m = rx.match(field)
        if m:
            return name if name else m.group(1)
    return None


def load_facts():
    facts = []
    with open(FACTS_PATH, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            x = json.loads(line)
            key = f"{x.get('brand')}|{x.get('field')}|{x.get('value')}|{x.get('source_doc')}|{x.get('page')}"
            x["fact_id"] = hashlib.md5(key.encode("utf-8")).hexdigest()[:16]
            x["model_group"] = MODEL_GROUP.get(x.get("category", ""), "Other")
            facts.append(x)
    return facts


def get_driver():
    load_dotenv()
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    pw = os.getenv("NEO4J_PASSWORD")
    if not pw:
        raise RuntimeError("NEO4J_PASSWORD not set — copy .env.example to .env and fill it in.")
    return GraphDatabase.driver(uri, auth=(user, pw))


def main():
    facts = load_facts()
    driver = get_driver()
    with driver.session() as s:
        for c in CONSTRAINTS:
            s.run(c)

        # BASE layer (batched)
        for i in range(0, len(facts), 500):
            s.run(BASE_CYPHER, rows=facts[i:i + 500])

        # OVERLAY: Cost DNA (CONSUMES)
        consumes = []
        for x in facts:
            cf = cost_factor_for(x.get("field", ""))
            if cf:
                consumes.append({**x, "factor": cf, "pct": first_number(x.get("value"))})
        if consumes:
            s.run(CONSUMES_CYPHER, rows=consumes)

        # OVERLAY: Operating Levers (HAS_FACTOR) and Sensitivity (SENSITIVE_TO)
        levers = [dict(x, factor=x["field"]) for x in facts if x["model_group"] == "Lever"]
        sens = [dict(x, factor=x["field"]) for x in facts if x["model_group"] == "Sensitivity"]
        if levers:
            s.run(FACTOR_CYPHER % "HAS_FACTOR", rows=levers)
        if sens:
            s.run(FACTOR_CYPHER % "SENSITIVE_TO", rows=sens)

        counts = s.run(
            "MATCH (f:Fact) WITH count(f) AS facts "
            "MATCH (co:Company) WITH facts, count(co) AS companies "
            "OPTIONAL MATCH ()-[c:CONSUMES]->() WITH facts, companies, count(c) AS consumes "
            "OPTIONAL MATCH ()-[h:HAS_FACTOR]->() WITH facts, companies, consumes, count(h) AS levers "
            "OPTIONAL MATCH ()-[se:SENSITIVE_TO]->() "
            "RETURN facts, companies, consumes, levers, count(se) AS sensitive"
        ).single()
        print(f"Loaded: {counts['facts']} facts, {counts['companies']} companies | "
              f"overlay edges — CONSUMES {counts['consumes']}, HAS_FACTOR {counts['levers']}, "
              f"SENSITIVE_TO {counts['sensitive']}")
    driver.close()


if __name__ == "__main__":
    main()
