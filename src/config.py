"""应用配置：只从本地忽略目录 / 环境变量读取，绝不把密钥写进仓库。"""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL_DATA = ROOT / "local-data"

# ---------- MySQL 权威库 ----------
def _load_mysql() -> dict:
    cred_file = LOCAL_DATA / "staff-app.json"
    if cred_file.exists():
        c = json.loads(cred_file.read_text())
        return {
            "host": c.get("host", "127.0.0.1"),
            "port": int(c.get("port", 3306)),
            "user": c["user"],
            "password": c["password"],
            "database": c.get("database", "staff_lab"),
            "charset": "utf8mb4",
        }
    return {
        "host": os.getenv("MYSQL_HOST", "127.0.0.1"),
        "port": int(os.getenv("MYSQL_PORT", "3306")),
        "user": os.getenv("MYSQL_USER", "staff_app"),
        "password": os.getenv("MYSQL_PASSWORD", ""),
        "database": os.getenv("MYSQL_DATABASE", "staff_lab"),
        "charset": "utf8mb4",
    }

MYSQL = _load_mysql()

# ---------- MongoDB 派生库 ----------
MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://127.0.0.1:27017/?directConnection=true")
MONGODB_DATABASE = os.getenv("MONGODB_DATABASE", "staff_lab")

# ---------- Outbox Worker ----------
OUTBOX_POLL_INTERVAL = float(os.getenv("OUTBOX_POLL_INTERVAL", "0.3"))   # 秒，空轮询间隔
OUTBOX_BATCH_SIZE = int(os.getenv("OUTBOX_BATCH_SIZE", "50"))            # 每批拉取事件数
OUTBOX_MAX_RETRY = int(os.getenv("OUTBOX_MAX_RETRY", "5"))               # 单事件最大重试次数
OUTBOX_RETRY_BACKOFF = float(os.getenv("OUTBOX_RETRY_BACKOFF", "2"))     # 退避基数（秒）

# ---------- 业务常量 ----------
EMP_NO_PREFIX = os.getenv("EMP_NO_PREFIX", "E")
OP_LOG_TTL_SECONDS = int(os.getenv("OP_LOG_TTL_SECONDS", str(30 * 24 * 3600)))
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
