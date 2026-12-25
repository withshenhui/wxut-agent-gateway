"""从 MySQL sys_config 读取运行配置（大模型 LLM 等），作为 .env 的定义。

配置项（config_key）：
- llm.base_url : OpenAI 兼容端点 base URL（网关会拼 /chat/completions）
- llm.api_key  : API Key
- llm.model    : 默认模型名

读取优先级：.env 环境变量 > MySQL sys_config（环境变量优先，便于本地覆盖）。
"""
import json
import os
import time

import pymysql


def _mysql_conn():
    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", 3306)),
        user=os.environ.get("MYSQL_USER", "root"),
        password=os.environ.get("MYSQL_PASSWORD", "root"),
        database=os.environ.get("MYSQL_DATABASE", "agent_plaza"),
        charset="utf8mb4",
        connect_timeout=5,
    )


def load_llm_config():
    """返回 {base_url, api_key, model}，合并 .env 与 MySQL。"""
    cfg = {
        "base_url": os.environ.get("LLM_BASE_URL", "").rstrip("/"),
        "api_key": os.environ.get("LLM_API_KEY", ""),
        "model": os.environ.get("LLM_MODEL", ""),
    }
    try:
        conn = _mysql_conn()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT config_key, config_value FROM sys_config WHERE config_key IN ('llm.base_url','llm.api_key','llm.model')"
            )
            for key, value in cur.fetchall():
                if not value:
                    continue
                if key == "llm.base_url":
                    cfg["base_url"] = cfg["base_url"] or value.rstrip("/")
                elif key == "llm.api_key":
                    cfg["api_key"] = cfg["api_key"] or value
                elif key == "llm.model":
                    cfg["model"] = cfg["model"] or value
        conn.close()
    except Exception as e:  # MySQL 不可达时回退 .env
        print(f"[dbconfig] MySQL 读取失败，回退 .env: {e}")
    return cfg


def save_llm_config(base_url, api_key, model):
    """把当前生效的 LLM 配置写回 MySQL sys_config（UPSERT 三键）。"""
    rows = [
        ("llm.base_url", (base_url or "").rstrip("/"), "大模型 API base_url"),
        ("llm.api_key", api_key or "", "大模型 API Key"),
        ("llm.model", model or "", "默认大模型"),
    ]
    conn = _mysql_conn()
    try:
        with conn.cursor() as cur:
            for key, value, desc in rows:
                cur.execute(
                    "INSERT INTO sys_config (config_key, config_value, description) VALUES (%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE config_value=VALUES(config_value), description=VALUES(description)",
                    (key, value, desc),
                )
        conn.commit()
    finally:
        conn.close()


# ---- 对话 token 每日配额（2026-12-25，与后端 QuotaService 同口径）----

QUOTA_DEFAULT = {
    "enabled": False,
    "daily": {"user": 50000, "college_admin": 100000, "leader": 200000, "admin": -1},
    "default": 50000,
}

_quota_cached = None
_quota_cached_at = 0.0


def parse_quota_config(raw):
    """解析 llm.quota JSON；缺失/损坏 → disabled + 默认值（纯函数，可测）。"""
    try:
        cfg = json.loads(raw) if raw else {}
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}
    out = {"enabled": bool(cfg.get("enabled", False)), "daily": dict(QUOTA_DEFAULT["daily"]),
           "default": QUOTA_DEFAULT["default"]}
    for k, v in (cfg.get("daily") or {}).items():
        try:
            out["daily"][k] = int(v)
        except (TypeError, ValueError):
            pass
    try:
        out["default"] = int(cfg.get("default", QUOTA_DEFAULT["default"]))
    except (TypeError, ValueError):
        pass
    return out


def load_quota_config():
    """读 sys_config llm.quota（TTL ≤60s，同 llm 配置范式）；任何异常 → disabled（fail-open）。"""
    global _quota_cached, _quota_cached_at
    if _quota_cached is not None and (time.time() - _quota_cached_at) <= 60:
        return _quota_cached
    raw = None
    conn = None
    try:
        conn = _mysql_conn()
        with conn.cursor() as cur:
            cur.execute("SELECT config_value FROM sys_config WHERE config_key='llm.quota'")
            row = cur.fetchone()
            raw = row[0] if row else None
    except Exception as e:
        print(f"[dbconfig] quota config read failed, fail-open: {e}")
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    _quota_cached = parse_quota_config(raw)
    _quota_cached_at = time.time()
    return _quota_cached


def quota_limit_for(cfg, role):
    """角色每日上限；无匹配取 default；-1 = 不限。"""
    return int(cfg["daily"].get(role or "", cfg["default"]))


def today_usage(user_id):
    """今日已用 total_tokens（MySQL CURDATE() 唯一时钟）；无行 0。"""
    conn = _mysql_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT total_tokens FROM llm_usage_daily WHERE user_id=%s AND stat_date=CURDATE()",
                (user_id,),
            )
            row = cur.fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def record_usage(user_id, prompt, completion):
    """原子累加记账（与后端同一张表同一 upsert；enabled=false 也记）。"""
    conn = _mysql_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO llm_usage_daily (user_id, stat_date, prompt_tokens, completion_tokens, total_tokens, requests) "
                "VALUES (%s, CURDATE(), %s, %s, %s, 1) "
                "ON DUPLICATE KEY UPDATE prompt_tokens=prompt_tokens+VALUES(prompt_tokens), "
                "completion_tokens=completion_tokens+VALUES(completion_tokens), "
                "total_tokens=total_tokens+VALUES(total_tokens), requests=requests+1",
                (user_id, prompt, completion, prompt + completion),
            )
        conn.commit()
    finally:
        conn.close()
