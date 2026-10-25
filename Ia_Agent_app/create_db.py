"""Script to create the QueryGuard application database."""
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT
import os
from dotenv import load_dotenv

load_dotenv()

pg_host = os.getenv("DB_HOST", "localhost")
pg_port = int(os.getenv("DB_PORT", "5432"))
pg_user = os.getenv("DB_USER", "postgres")
pg_pass = os.getenv("DB_PASSWORD", "")
db_name = os.getenv("DB_NAME", "queryguard")

try:
    conn = psycopg2.connect(
        host=pg_host, port=pg_port,
        database="postgres",
        user=pg_user, password=pg_pass,
        connect_timeout=5
    )
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (db_name,))
    if not cur.fetchone():
        cur.execute(f'CREATE DATABASE "{db_name}"')
        print(f"[OK] Base de donnees '{db_name}' creee avec succes.")
    else:
        print(f"[OK] Base de donnees '{db_name}' existe deja.")
    cur.close()
    conn.close()
except Exception as e:
    print(f"[ERR] {e}")
    raise
