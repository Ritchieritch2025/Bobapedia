"""Verify connectivity to a local Neo4j instance for Bobapedia."""

import os
import sys

from dotenv import load_dotenv
from neo4j import GraphDatabase
from neo4j.exceptions import AuthError, ServiceUnavailable


def get_driver():
    load_dotenv()
    uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    user = os.getenv("NEO4J_USER", "neo4j")
    password = os.getenv("NEO4J_PASSWORD")
    if not password:
        raise RuntimeError(
            "NEO4J_PASSWORD is not set. Copy .env.example to .env and fill it in."
        )
    return GraphDatabase.driver(uri, auth=(user, password))


def verify_connection():
    driver = get_driver()
    try:
        driver.verify_connectivity()
        with driver.session() as session:
            result = session.run(
                "RETURN 'Bobapedia connected to Neo4j' AS message"
            )
            print(result.single()["message"])
    finally:
        driver.close()


if __name__ == "__main__":
    try:
        verify_connection()
    except (ServiceUnavailable, AuthError, RuntimeError) as exc:
        print(f"Connection failed: {exc}", file=sys.stderr)
        sys.exit(1)
