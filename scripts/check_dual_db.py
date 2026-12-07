"""Local environment acceptance only; no business schema, server route, or data."""
import json
import sys
from pathlib import Path
from uuid import uuid4

from flask import Flask, jsonify
from pymongo import MongoClient
from pymysql import connect

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "staff_env_acceptance"
LOOPBACK = "127.0.0.1"
PAYLOAD = "验收🧪"


def require(condition, label):
    if not condition:
        raise RuntimeError(f"FAIL {label}")
    print(f"PASS {label}", flush=True)


def main():
    require(sys.version_info[:2] == (3, 12) and Path(sys.prefix) == ROOT / ".venv", "project Python 3.12 venv")
    credentials = json.loads((ROOT / "local-data/mysql-lab.json").read_text())
    require(credentials["database"] == SCHEMA and credentials["user"] == "staff_env_probe", "dedicated local MySQL account and schema")
    cfg = dict(host=LOOPBACK, port=3306, user=credentials["user"], password=credentials["password"],
               database=SCHEMA, charset="utf8mb4", connect_timeout=5, read_timeout=5, write_timeout=5)
    run = uuid4().hex
    table = f"probe_{run}"
    mongo_db = f"lab_env_{run}"
    with connect(**cfg) as sql, sql.cursor() as cur:
        cur.execute("SELECT VERSION(), @@bind_address, @@character_set_server, @@default_storage_engine")
        version, address, charset, engine = cur.fetchone()
        print(f"MySQL {version}; bind={address}; engine={engine}; charset={charset}", flush=True)
        require(version.startswith("8.0.") and address == LOOPBACK, "MySQL 8.0 TCP loopback")
        require(engine.lower() == "innodb" and charset == "utf8mb4", "MySQL default InnoDB and utf8mb4")
        cur.execute(f"CREATE TABLE `{table}` (id INT PRIMARY KEY, label VARCHAR(32) NOT NULL) ENGINE=InnoDB DEFAULT CHARACTER SET=utf8mb4")
        try:
            cur.execute("SELECT ENGINE, TABLE_COLLATION FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (SCHEMA, table))
            meta = cur.fetchone()
            require(meta is not None and meta[0] == "InnoDB" and meta[1].startswith("utf8mb4_"), "test table metadata InnoDB/utf8mb4")
            sql.commit()
            sql.begin()
            cur.execute(f"INSERT INTO `{table}` VALUES (%s,%s)", (1, PAYLOAD))
            sql.commit()
            sql.begin()
            cur.execute(f"INSERT INTO `{table}` VALUES (%s,%s)", (2, "rollback"))
            sql.rollback()
            with connect(**cfg) as other, other.cursor() as verify:
                verify.execute(f"SELECT id,label FROM `{table}` ORDER BY id")
                require(verify.fetchall() == ((1, PAYLOAD),), "commit visible independently; rollback absent; Chinese and emoji round-trip")
            with MongoClient(f"mongodb://{LOOPBACK}:27017/?directConnection=true",
                             serverSelectionTimeoutMS=3000, socketTimeoutMS=5000) as mongo:
                mongo.admin.command("ping")
                db = mongo[mongo_db]
                require(not db.list_collection_names(), "fresh MongoDB namespace")
                probe = db.create_collection("probe", check_exists=False)
                try:
                    app = Flask(__name__)

                    @app.get("/env-dual-db")
                    def smoke():
                        with connect(**cfg) as reader, reader.cursor() as query:
                            query.execute(f"SELECT id,label FROM `{table}` WHERE id=%s", (1,))
                            src_id, label = query.fetchone()
                        inserted = probe.insert_one({"_id": src_id, "label": label})
                        result = probe.find_one({"_id": inserted.inserted_id})
                        return jsonify(mysql_verified=True, mongo_label=result["label"])

                    with app.test_client() as web:
                        response = web.get("/env-dual-db")
                        require(response.status_code == 200 and response.get_json() ==
                                {"mysql_verified": True, "mongo_label": PAYLOAD}, "Flask HTTP 200: PyMySQL read -> PyMongo write/read")
                finally:
                    mongo.drop_database(mongo_db)
                    require(not db.list_collection_names(), "MongoDB isolated namespace cleaned")
        finally:
            cur.execute(f"DROP TABLE `{table}`")
            cur.execute("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (SCHEMA, table))
            require(cur.fetchone()[0] == 0, "MySQL isolated test table cleaned")


if __name__ == "__main__":
    main()
