# -*- coding: utf-8 -*-
"""网关配额契约测试（纯函数 + fake conn，不起真实 DB）。
运行：cd wxut-agent-gateway && python3 tests/test_quota_contract.py
"""
import importlib
import pathlib
import sys
import types
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1] / "prod-baseline"

# 以包形式加载生产基线（相对 import 需要包上下文）；外部依赖缺失时打 stub（仅测纯函数/fake conn）
pkg = types.ModuleType("gwbase")
pkg.__path__ = [str(BASE)]
sys.modules["gwbase"] = pkg
for name in ("pymysql", "httpx"):
    try:
        importlib.import_module(name)
    except ImportError:
        sys.modules[name] = types.ModuleType(name)

dbconfig = importlib.import_module("gwbase.dbconfig")
llm = importlib.import_module("gwbase.llm")


class FakeCursor:
    def __init__(self, row):
        self.row = row
        self.sql = None
        self.args = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, args=None):
        self.sql = sql
        self.args = args

    def fetchone(self):
        return self.row


class FakeConn:
    def __init__(self, row=None):
        self.cur = FakeCursor(row)
        self.closed = False
        self.committed = False

    def cursor(self):
        return self.cur

    def close(self):
        self.closed = True

    def commit(self):
        self.committed = True


class ParseQuotaTest(unittest.TestCase):
    def test_missing_means_disabled(self):
        cfg = dbconfig.parse_quota_config(None)
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["daily"]["user"], 50000)
        self.assertEqual(cfg["daily"]["admin"], -1)
        self.assertEqual(cfg["default"], 50000)

    def test_partial_merge_keeps_defaults(self):
        cfg = dbconfig.parse_quota_config('{"enabled":true,"daily":{"user":10}}')
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["daily"]["user"], 10)
        self.assertEqual(cfg["daily"]["leader"], 200000)

    def test_broken_json_disabled(self):
        self.assertFalse(dbconfig.parse_quota_config("not-json")["enabled"])

    def test_limit_for_role_and_default(self):
        cfg = dbconfig.parse_quota_config('{"enabled":true,"daily":{"user":10},"default":77}')
        self.assertEqual(dbconfig.quota_limit_for(cfg, "user"), 10)
        self.assertEqual(dbconfig.quota_limit_for(cfg, "nobody"), 77)
        self.assertEqual(dbconfig.quota_limit_for(cfg, None), 77)


class UsageSqlTest(unittest.TestCase):
    def setUp(self):
        self._orig = dbconfig._mysql_conn
        dbconfig._quota_cached = None
        dbconfig._quota_cached_at = 0.0

    def tearDown(self):
        dbconfig._mysql_conn = self._orig
        dbconfig._quota_cached = None
        dbconfig._quota_cached_at = 0.0

    def test_today_usage_curdate(self):
        conn = FakeConn(row=(123,))
        dbconfig._mysql_conn = lambda: conn
        self.assertEqual(dbconfig.today_usage(11), 123)
        self.assertIn("CURDATE()", conn.cur.sql)
        self.assertEqual(conn.cur.args, (11,))
        self.assertTrue(conn.closed)

    def test_today_usage_no_row_zero(self):
        dbconfig._mysql_conn = lambda: FakeConn(row=None)
        self.assertEqual(dbconfig.today_usage(11), 0)

    def test_record_usage_atomic_upsert(self):
        conn = FakeConn()
        dbconfig._mysql_conn = lambda: conn
        dbconfig.record_usage(11, 10, 20)
        self.assertIn("ON DUPLICATE KEY UPDATE", conn.cur.sql)
        self.assertIn("CURDATE()", conn.cur.sql)
        self.assertIn("requests=requests+1", conn.cur.sql)
        self.assertEqual(conn.cur.args, (11, 10, 20, 30))
        self.assertTrue(conn.committed)
        self.assertTrue(conn.closed)

    def test_load_quota_cached_within_ttl(self):
        calls = []

        def factory():
            calls.append(1)
            return FakeConn(row=('{"enabled":true,"daily":{"user":10}}',))

        dbconfig._mysql_conn = factory
        c1 = dbconfig.load_quota_config()
        c2 = dbconfig.load_quota_config()
        self.assertTrue(c1["enabled"])
        self.assertIs(c1, c2)
        self.assertEqual(len(calls), 1)

    def test_load_quota_db_down_fail_open(self):
        def boom():
            raise RuntimeError("db down")

        dbconfig._mysql_conn = boom
        cfg = dbconfig.load_quota_config()
        self.assertFalse(cfg["enabled"])


class EstTokensTest(unittest.TestCase):
    def test_chars_times_1_point_2(self):
        self.assertEqual(llm.est_tokens("abc"), 4)
        self.assertEqual(llm.est_tokens(None), 0)
        self.assertEqual(llm.est_tokens(""), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
