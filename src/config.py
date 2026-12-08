"""Configuration. Isolated fixtures never fall back to local business credentials."""
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL_DATA = ROOT / "local-data"
ISOLATED = os.getenv("STAFF_DB_MODE") == "isolated"
MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://127.0.0.1:27017/?directConnection=true")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "staff_lab")


def _load_mysql():
    local = LOCAL_DATA / "staff-app.json"
    data = json.loads(local.read_text()) if local.exists() and not ISOLATED and not os.getenv("MYSQL_USER") else {}
    return dict(host=os.getenv("MYSQL_HOST", data.get("host", "127.0.0.1")),
                port=int(os.getenv("MYSQL_PORT", data.get("port", 3306))),
                user=os.getenv("MYSQL_USER", data.get("user", "staff_app")),
                password=os.getenv("MYSQL_PASSWORD", data.get("password", "")),
                database=os.getenv("MYSQL_DATABASE", data.get("database", "staff_lab")),
                unix_socket=os.getenv("MYSQL_UNIX_SOCKET") if ISOLATED else None,
                charset="utf8mb4")


MYSQL = _load_mysql()
OUTBOX_POLL_INTERVAL = float(os.getenv("OUTBOX_POLL_INTERVAL", "0.1"))
OUTBOX_BATCH_SIZE = int(os.getenv("OUTBOX_BATCH_SIZE", "50"))
OUTBOX_MAX_RETRY = int(os.getenv("OUTBOX_MAX_RETRY", "5"))
OUTBOX_RETRY_BACKOFF = int(os.getenv("OUTBOX_RETRY_BACKOFF", "2"))
EMP_NO_PREFIX = os.getenv("EMP_NO_PREFIX", "E")
OP_LOG_TTL_SECONDS = 30 * 24 * 3600
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def require_isolated():
    """Mutating fixtures require a freshly provisioned, paired isolated namespace."""
    from . import db_mysql, db_mongo
    name = os.getenv("STAFF_FIXTURE")
    token = os.getenv("STAFF_FIXTURE_TOKEN")
    socket = MYSQL.get("unix_socket") or ""
    if not (ISOLATED and name and re.fullmatch(r"stafftest_[0-9a-f]{16}", name)
            and token and re.fullmatch(r"[0-9a-f]{32}", token)
            and MYSQL["database"] == MONGODB_DATABASE == name
            and re.fullmatch(r"/private/tmp/stafftest\.[A-Za-z0-9_]+/mysql\.sock", socket)
            and re.fullmatch(r"mongodb://127\.0\.0\.1:[0-9]+/\?directConnection=true", MONGODB_URI)
            and ":27017/" not in MONGODB_URI):
        raise RuntimeError("Only a provisioned isolated fixture is allowed; staff_lab is not a test target")
    with db_mysql.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT token FROM fixture_guard WHERE id=1")
        row = cur.fetchone()
    marker = db_mongo.get_db()["fixture_guard"].find_one({"_id": 1})
    if not row or row["token"] != token or not marker or marker["token"] != token:
        raise RuntimeError("Isolated fixture markers do not match")
