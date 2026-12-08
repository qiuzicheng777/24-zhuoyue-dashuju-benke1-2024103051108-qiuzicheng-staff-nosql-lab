"""MySQL 权威库连接工具（PyMySQL，DictCursor）。"""
from contextlib import contextmanager

import pymysql

from . import config


def connect():
    """打开一个新连接（autocommit=False，由调用方控制事务）。"""
    return pymysql.connect(
        host=config.MYSQL["host"], port=config.MYSQL["port"],
        user=config.MYSQL["user"], password=config.MYSQL["password"], unix_socket=config.MYSQL["unix_socket"],
        database=config.MYSQL["database"], charset=config.MYSQL["charset"],
        autocommit=False, cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5, read_timeout=10, write_timeout=10,
        init_command="SET time_zone = '+00:00'",
    )


@contextmanager
def transaction():
    """事务上下文：正常则提交，异常则回滚。"""
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
