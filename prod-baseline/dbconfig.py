"""从 MySQL sys_config 读取运行配置（大模型 LLM 等），作为 .env 的定义。

配置项（config_key）：
- llm.base_url : OpenAI 兼容端点 base URL（网关会拼 /chat/completions）
- llm.api_key  : API Key
- llm.model    : 默认模型名

读取优先级：.env 环境变量 > MySQL sys_config（环境变量优先，便于本地覆盖）。
"""
import os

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
