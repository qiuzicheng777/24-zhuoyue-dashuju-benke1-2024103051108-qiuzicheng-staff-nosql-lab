"""Apply MySQL schema/seed and MongoDB indexes using in-process credentials.

Credentials are read from local-data/ (git-ignored) and never appear on the
command line or in shell environment variables. Safe to re-run (idempotent).
"""
import json
import subprocess
import sys
from pathlib import Path

import pymysql

ROOT = Path(__file__).resolve().parents[1]
CREDS = json.loads((ROOT / "local-data" / "staff-app.json").read_text())
MONGO = "mongodb://127.0.0.1:27017/staff_lab"


def run_mysql_file(path: Path) -> None:
    sql = path.read_text()
    # 先去掉每行的 -- 行注释（本项目脚本无字符串内 --），再按 ; 切分
    cleaned = []
    for line in sql.splitlines():
        idx = line.find("--")
        cleaned.append(line if idx < 0 else line[:idx])
    stmts = [s.strip() for s in "\n".join(cleaned).split(";") if s.strip()]
    conn = pymysql.connect(
        host=CREDS["host"], port=CREDS["port"], user=CREDS["user"],
        password=CREDS["password"], database=CREDS["database"],
        charset="utf8mb4", autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            for stmt in stmts:
                cur.execute(stmt)
        print(f"OK applied {path.name} ({len(stmts)} statements)")
    finally:
        conn.close()


def main() -> None:
    run_mysql_file(ROOT / "sql" / "01_schema_mysql.sql")
    run_mysql_file(ROOT / "sql" / "03_seed_departments.sql")
    # 验证
    conn = pymysql.connect(
        host=CREDS["host"], port=CREDS["port"], user=CREDS["user"],
        password=CREDS["password"], database=CREDS["database"], charset="utf8mb4",
    )
    with conn.cursor() as cur:
        cur.execute("SHOW TABLES")
        print("tables:", [r[0] for r in cur.fetchall()])
        cur.execute("SELECT dept_id, name FROM departments ORDER BY dept_id")
        print("departments:", cur.fetchall())
    conn.close()
    # Mongo 索引（本地无鉴权）
    res = subprocess.run(
        ["/opt/homebrew/bin/mongosh", "--quiet", MONGO, str(ROOT / "sql" / "02_indexes_mongo.js")],
        capture_output=True, text=True, timeout=30,
    )
    print(res.stdout)
    if res.returncode != 0:
        print(res.stderr, file=sys.stderr)
        sys.exit(res.returncode)
    print("DONE")


if __name__ == "__main__":
    main()
