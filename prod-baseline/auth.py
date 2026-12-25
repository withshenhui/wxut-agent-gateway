# -*- coding: utf-8 -*-
"""查询网关鉴权（2026-11-21 RBAC）。

校验 agent-plaza 同源 JWT（HS256 同密钥），并强制数据权限：
- 全校 model（query-quanxiao）：仅 chat.all（校领导/管理员）
- 学院 model（query-jixie 等）：仅本院教师（JWT 携带 cid）或 chat.all
- 兜底：不校验通过的一律 403

JWT 载荷约定（agent-plaza 签发侧扩展 claims）：
  sub=username, uid=user_id, role, cid=college_id(sys_college.id, 0/None=无), pem="chat.all"(可选)
兼容旧 token（无 cid/pem）→ 无学院无全校授权 → 拒绝学院与全校 model。
"""
import os

import jwt as pyjwt

JWT_SECRET = os.environ.get("PLAZA_JWT_SECRET", "wxut-agent-plaza-jwt-secret-key-must-be-at-least-256-bits-long-for-hs256")
JWT_ISSUER = "wxut-agent-plaza"

# 学院 model 前缀（query-jixie...）对应 sys_college 名称，与 agent 表 college_id 口径一致
COLLEGE_NAME_BY_MODEL = {
    "query-jixie": "机械工程学院",
    "query-kongzhi": "控制工程学院",
    "query-sheji": "设计艺术学院",
    "query-qiche": "汽车与交通工程学院",
    "query-jicheng": "集成电路学院",
    "query-guojiao": "国际教育学院",
    "query-caijing": "财经学院",
    "query-guanli": "管理学院",
    "query-wenlv": "文旅学院",
    "query-wulian": "物联网工程学院",
    "query-quanxiao": "__ALL__",
}

# sys_college.id -> 名称（网关侧静态副本；与 91 库 sys_college 同步）
COLLEGE_NAME_BY_ID = {
    1: "机械工程学院", 2: "控制工程学院", 3: "物联网工程学院", 4: "汽车与交通工程学院",
    5: "财经学院", 6: "管理学院", 7: "文旅学院", 8: "设计艺术学院", 9: "集成电路学院",
    10: "国际教育学院", 11: "开源创新创业学院", 12: "爱尔兰学院", 0: "__ALL__", 99: None,
}


def verify_token(request):
    """返回 (claims, None) 或 (None, err_response_dict)。"""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None, {"message": "缺少登录凭证，请先登录 AI中台", "type": "auth_error"}
    token = auth[7:]
    try:
        claims = pyjwt.decode(token, JWT_SECRET, algorithms=["HS256", "HS512"])
        return claims, None
    except pyjwt.ExpiredSignatureError:
        return None, {"message": "登录已过期，请重新登录", "type": "auth_error"}
    except pyjwt.InvalidTokenError:
        return None, {"message": "无效凭证", "type": "auth_error"}


def _backfill_claims(claims):
    """旧 token 无 cid/pem claims（2026-11-21 前签发）：查 91 库 sys_user 实时补全。
    24h 内旧 token 的用户因此无感过渡，不被迫重新登录。"""
    if "cid" in claims or "pem" in claims:
        return claims
    try:
        from . import dbconfig
        conn = dbconfig._mysql_conn()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT college_id, role FROM sys_user WHERE id = %s", (claims.get("sub"),)
            )
            row = cur.fetchone()
        conn.close()
        if row:
            college_id, role = row
            if college_id is not None:
                claims["cid"] = college_id
            claims["role"] = role or claims.get("role", "user")
            if role in ("admin", "leader"):
                claims["pem"] = "chat.all"
    except Exception:
        pass
    return claims


def check_model_allowed(claims, base_model):
    """数据权限：返回 None=放行，否则拒绝原因。"""
    if base_model not in COLLEGE_NAME_BY_MODEL:
        return None  # 未知 model 由上游 400
    role = claims.get("role", "user")
    cid = claims.get("cid")
    # 学院归属=「全校」(cid=0) → 数据范围全校：全校锡锡放行，学院锡锡仍拒（不属于任何学院）
    college_all = cid == 0
    if role in ("admin", "leader") or claims.get("pem") == "chat.all" or college_all:
        return None
    if base_model == "query-quanxiao":
        return "全校数据查询需数据范围为全校，如需开通请联系管理员"
    want = COLLEGE_NAME_BY_MODEL[base_model]
    if want == "__ALL__":
        return "全校数据查询面向校领导与管理员开放，如需开通请联系管理员"
    cid = claims.get("cid")
    user_college = COLLEGE_NAME_BY_ID.get(cid)
    if user_college is None:
        return "账号未关联学院，请联系管理员开通数据查询权限"
    if user_college != want:
        return f"该智能体面向{want}老师开放，如需使用请联系管理员"
    return None
