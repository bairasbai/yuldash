"""Read-only database assertions for the local PostgreSQL QA stand."""
import json
import os
import re
import sys

import psycopg2
from psycopg2.extras import RealDictCursor

QA_PORT = 59432


def postgres_database_name(url):
    match = re.fullmatch(
        rf"postgresql://postgres@127\.0\.0\.1:{QA_PORT}/(qa_w1_request_[a-z0-9_]+)", url
    )
    if not match:
        raise RuntimeError("Expected the registered loopback PostgreSQL QA database")
    return match.group(1)


def read_rows():
    url = os.environ["RSACC_PG_URL"]
    name = postgres_database_name(url)
    request = json.load(sys.stdin)
    sql = request["sql"]
    if not sql.startswith("SELECT ") or ";" in sql:
        raise RuntimeError("The test reader accepts a single SELECT")
    connection = psycopg2.connect(url, connect_timeout=2)
    try:
        connection.set_session(readonly=True)
        with connection.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute("SELECT current_database() AS name, host(inet_server_addr()) AS address, "
                           "inet_server_port() AS port")
            if cursor.fetchone() != {"name": name, "address": "127.0.0.1", "port": QA_PORT}:
                raise RuntimeError("PostgreSQL identity did not match the QA stand")
            cursor.execute(sql.replace("?", "%s"), request["params"])
            sys.stdout.write(json.dumps(cursor.fetchall(), default=str))
    finally:
        connection.close()


if __name__ == "__main__":
    read_rows()
