"""PostgreSQL 数据访问：连接池与查询。

工具→SQL 桥接：每个工具解析参数后，在本学院对应的表上执行
参数化查询（%s 占位符，杜绝 SQL 注入），与 mcp-wxut-main 的 query_*.py 语义一致。
使用线程安全连接池复用连接，避免每个查询都重建 PG 连接的开销。
"""
import os

import psycopg2
import psycopg2.extras
from psycopg2.pool import ThreadedConnectionPool

_pool = None
POOL_MIN = int(os.environ.get("PG_POOL_MIN", 1))
POOL_MAX = int(os.environ.get("PG_POOL_MAX", 8))


def pg_config():
    return {
        "host": os.environ.get("PG_HOST", "210.28.144.245"),
        "port": int(os.environ.get("PG_PORT", 5432)),
        "user": os.environ.get("PG_USER", "postgres"),
        "password": os.environ.get("PG_PASSWORD", ""),
        "dbname": os.environ.get("PG_DATABASE", "postgres"),
    }


def _get_pool():
    global _pool
    if _pool is None:
        _pool = ThreadedConnectionPool(POOL_MIN, POOL_MAX, **pg_config())
    return _pool


class _PooledConn:
    """psycopg2 连接的轻量代理：持有池连接，close() 时归还而非真正关闭。

    使 tools.py 中 conn = connect(); ...; conn.close() 的既有写法无需改动，
    也能复用连接池，避免每次查询重建 PG 连接。
    """

    __slots__ = ("_raw",)

    def __init__(self, raw):
        self._raw = raw

    def __getattr__(self, item):
        return getattr(self._raw, item)

    def close(self):
        raw, self._raw = self._raw, None
        if raw is not None:
            try:
                _get_pool().putconn(raw)
            except Exception:
                try:
                    raw.close()
                except Exception:
                    pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def connect():
    """从连接池取出一个连接；返回代理对象，close() 会把连接归还给池。"""
    return _PooledConn(_get_pool().getconn())


def table(suffix: str, kind: str) -> str:
    """返回带引号的表名，kind 取 stu/score/door/leave/cons/pun 之一。"""
    names = {
        "stu": "学生基本信息",
        "score": "学生成绩信息",
        "door": "学生门禁数据",
        "leave": "学生请假",
        "cons": "学生消费数据",
        "pun": "学生处分数据",
    }
    return f'"{names[kind]}_{suffix}"'

