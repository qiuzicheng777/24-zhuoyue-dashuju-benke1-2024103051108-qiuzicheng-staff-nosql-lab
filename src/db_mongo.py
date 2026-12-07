"""MongoDB 派生库连接工具（PyMongo，单例 client）。"""
from pymongo import MongoClient

from . import config

_client = None
_db = None


def get_client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(config.MONGODB_URI, serverSelectionTimeoutMS=3000)
    return _client


def get_db():
    global _db
    if _db is None:
        _db = get_client()[config.MONGODB_DATABASE]
    return _db


# 集合访问快捷函数
def employees():
    return get_db()["employees"]


def dept_stats():
    return get_db()["dept_stats"]


def operation_logs():
    return get_db()["operation_logs"]


def emp_no_counter():
    return get_db()["emp_no_counter"]
