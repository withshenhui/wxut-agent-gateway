"""工具注册表：OpenAI function-calling 工具定义 + 对应执行函数。

7 个工具与 mcp-wxut-main 的 query_*.py 一一对应：
query_student / query_score / query_door_access / query_leave
query_consumption / query_punishment / query_statistics

定义（TOOLS_SCHEMA）供 OpenAI 协议向模型声明；执行（run_tool）在网关内
完成真正 SQL 查询；按 model 路由到的学院后缀参数化表名。
"""
import json

import psycopg2
import psycopg2.extras

from .db import connect, table


TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "query_student",
            "description": "查询本学院学生信息。支持按姓名（模糊匹配）或学号（精确匹配）查询。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "学生姓名，模糊匹配"},
                    "student_id": {"type": "string", "description": "学号，精确匹配"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_score",
            "description": "查询本学院学生成绩。支持按学号、姓名或课程名称查询。",
            "parameters": {
                "type": "object",
                "properties": {
                    "student_id": {"type": "string", "description": "学号"},
                    "name": {"type": "string", "description": "姓名，模糊匹配"},
                    "course_name": {"type": "string", "description": "课程名称，模糊匹配"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_door_access",
            "description": "查询本学院门禁记录及行为分析。不传 analysis_type 则返回基础查询结果。"
            "analysis_type 取值：no_return_night 夜不归宿监控、sleep_pattern 作息规律（需 student_id）、"
            "late_return_early_exit 晚归/早出统计、class_attendance 课堂出勤推断、abnormal_24h 24小时无记录异常、"
            "abnormal_frequent 频繁出入（单日>20次）、terminal_stats 按终端名称统计。",
            "parameters": {
                "type": "object",
                "properties": {
                    "analysis_type": {"type": "string"},
                    "student_id": {"type": "string"},
                    "name": {"type": "string"},
                    "start_date": {"type": "string", "description": "起始日期 YYYY-MM-DD"},
                    "end_date": {"type": "string", "description": "结束日期 YYYY-MM-DD"},
                    "class_name": {"type": "string"},
                    "terminal_name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_leave",
            "description": "查询本学院请假记录及分析。analysis_type 取值：currently_on_leave 当前正在请假、"
            "not_returned 未按时返校、by_type 按请假类型统计、by_destination 按目的地统计、"
            "by_transport 按交通方式统计、leave_rate_by_class 班级请假率、peak_analysis 请假高峰时段、"
            "overtime_warning 超时未返校预警、abnormal 异常请假。",
            "parameters": {
                "type": "object",
                "properties": {
                    "analysis_type": {"type": "string"},
                    "student_id": {"type": "string"},
                    "name": {"type": "string"},
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                    "class_name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_consumption",
            "description": "查询本学院学生消费数据及分析。analysis_type 取值：daily_summary 按日汇总（需 student_id）、"
            "weekly_summary 按周汇总（需 student_id）、monthly_summary 按月汇总（需 student_id）、"
            "location_distribution 消费地点分布、class_comparison 班级消费对比、grade_comparison 年级消费对比、"
            "average_structure 个人消费结构（需 student_id）、peak_hours 食堂消费高峰时段、meal_regularity 三餐规律"
            "（需 student_id）、abnormal 异常消费。",
            "parameters": {
                "type": "object",
                "properties": {
                    "analysis_type": {"type": "string"},
                    "student_id": {"type": "string"},
                    "name": {"type": "string"},
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                    "class_name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_punishment",
            "description": "查询本学院处分数据及分析。analysis_type 取值：punish_rate_by_class 班级处分率、"
            "high_risk_warning 高风险预警（多次处分）、by_type 按违纪类别统计。",
            "parameters": {
                "type": "object",
                "properties": {
                    "analysis_type": {"type": "string"},
                    "student_id": {"type": "string"},
                    "name": {"type": "string"},
                    "class_name": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_statistics",
            "description": "本学院统计与综合分析。stat_type 基础统计：student_total 学生总数、student_by_gender 按性别、"
            "student_by_grade 按年级、student_by_major 按专业、student_by_nation 按民族、student_by_political 按政治面貌；"
            "成绩统计：fail_rate_by_major 各专业不及格率（总成绩<60 视为不及格）、score_statistics 总体成绩统计"
            "（平均分/及格率/不及格率）；"
            "跨域综合分析（需 student_id+日期）：risk_analysis 学业与行为风险、student_profile 学生综合画像、"
            "smart_leave_review 智能假条审核、consumption_access_correlation 消费与门禁关联分析。",
            "parameters": {
                "type": "object",
                "properties": {
                    "stat_type": {"type": "string"},
                    "student_id": {"type": "string"},
                    "class_name": {"type": "string"},
                    "start_date": {"type": "string"},
                    "end_date": {"type": "string"},
                },
            },
        },
    },
]


def _rows(cur):
    return [dict(r) for r in cur.fetchall()]


def _row(cur):
    r = cur.fetchone()
    return dict(r) if r else None


def run_student(suffix, **kw):
    name, sid = kw.get("name", ""), kw.get("student_id", "")
    if not name and not sid:
        return {"success": False, "error": "请至少提供姓名或学号"}
    conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    sql = f"SELECT * FROM {table(suffix,'stu')} WHERE 1=1"; p = []
    if sid:
        sql += ' AND "学号" = %s'; p.append(sid)
    else:
        sql += ' AND "姓名" LIKE %s'; p.append(f"%{name}%")
    cur.execute(sql, p); rows = _rows(cur); conn.close()
    return {"success": True, "rows": rows, "count": len(rows)}


def run_score(suffix, **kw):
    sid, name, course = kw.get("student_id", ""), kw.get("name", ""), kw.get("course_name", "")
    if not sid and not name:
        return {"success": False, "error": "请至少提供学号或姓名"}
    conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    sql = f"SELECT * FROM {table(suffix,'score')} WHERE 1=1"; p = []
    if sid:
        sql += ' AND "学号" = %s'; p.append(sid)
    if name:
        sql += ' AND "姓名" LIKE %s'; p.append(f"%{name}%")
    if course:
        sql += ' AND "课程名称" LIKE %s'; p.append(f"%{course}%")
    sql += ' ORDER BY "学年学期", "课程名称"'
    cur.execute(sql, p); rows = _rows(cur); conn.close()
    return {"success": True, "rows": rows, "count": len(rows)}


def run_door_access(suffix, **kw):
    at = kw.get("analysis_type", "")
    sid, name = kw.get("student_id", ""), kw.get("name", "")
    start, end = kw.get("start_date", ""), kw.get("end_date", "")
    cls, term = kw.get("class_name", ""), kw.get("terminal_name", "")
    conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    sd, ed = start or "2026-01-01", (end + " 23:59:59") if end else "2099-12-31"
    T = table(suffix, 'door')
    if not at:
        sql = f"SELECT * FROM {T} WHERE 1=1"; p = []
        if sid: sql += ' AND "学号" = %s'; p.append(sid)
        if name: sql += ' AND "姓名" LIKE %s'; p.append(f"%{name}%")
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        if term: sql += ' AND "终端名称" LIKE %s'; p.append(f"%{term}%")
        if start: sql += ' AND "采集时间" >= %s'; p.append(sd)
        if end: sql += ' AND "采集时间" <= %s'; p.append(ed)
        sql += ' ORDER BY "采集时间" DESC LIMIT 200'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "rows": rows, "count": len(rows)}
    if at == "no_return_night":
        sql = f'''SELECT "学号","姓名","班级", DATE("采集时间"::timestamp) AS record_date,
            COUNT(*) FILTER (WHERE "进出标记"='进') AS in_count,
            COUNT(*) FILTER (WHERE "进出标记"='出') AS out_count,
            MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='进') AS last_in,
            MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='出') AS last_out
            FROM {T} WHERE "采集时间" >= %s AND "采集时间" <= %s'''
        p = [sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        if sid: sql += ' AND "学号" = %s'; p.append(sid)
        sql += ''' GROUP BY "学号","姓名","班级", DATE("采集时间"::timestamp)
            HAVING COUNT(*) FILTER (WHERE "进出标记"='进') = 0
              OR MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='进')
                 < MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='出')
            ORDER BY record_date DESC LIMIT 500'''
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "sleep_pattern":
        if not sid:
            conn.close(); return {"success": False, "error": "需提供 student_id"}
        sql = f'''SELECT DATE("采集时间"::timestamp) AS record_date,
            MIN("采集时间"::timestamp) FILTER (WHERE "进出标记"='出') AS first_out,
            MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='进') AS last_in,
            EXTRACT(HOUR FROM MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='进'))::int AS sleep_hour,
            EXTRACT(HOUR FROM MIN("采集时间"::timestamp) FILTER (WHERE "进出标记"='出'))::int AS wake_hour,
            COUNT(*) AS total FROM {T}
            WHERE "学号" = %s AND "采集时间" >= %s AND "采集时间" <= %s
            GROUP BY DATE("采集时间"::timestamp) ORDER BY record_date DESC LIMIT 60'''
        cur.execute(sql, [sid, sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "late_return_early_exit":
        sql = f'''SELECT "学号","姓名","班级", DATE("采集时间"::timestamp) AS record_date,
            MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='进') AS last_in,
            MIN("采集时间"::timestamp) FILTER (WHERE "进出标记"='出') AS first_out
            FROM {T} WHERE "采集时间" >= %s AND "采集时间" <= %s'''
        p = [sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ''' GROUP BY "学号","姓名","班级", DATE("采集时间"::timestamp)
            HAVING EXTRACT(HOUR FROM MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='进')) >= 23
              OR EXTRACT(HOUR FROM MIN("采集时间"::timestamp) FILTER (WHERE "进出标记"='出')) < 5
            ORDER BY record_date DESC LIMIT 500'''
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "class_attendance":
        sql = f'''SELECT "学号","姓名","班级", DATE("采集时间"::timestamp) AS record_date,
            COUNT(*) FILTER (WHERE "终端名称" LIKE %s AND "采集时间"::timestamp::time BETWEEN '08:00' AND '11:40') AS morning,
            COUNT(*) FILTER (WHERE "终端名称" LIKE %s AND "采集时间"::timestamp::time BETWEEN '13:30' AND '17:10') AS afternoon,
            COUNT(*) AS total FROM {T}
            WHERE "采集时间" >= %s AND "采集时间" <= %s'''
        p = ["%教学%", "%教学%", sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ''' GROUP BY "学号","姓名","班级", DATE("采集时间"::timestamp)
            ORDER BY record_date DESC, "学号" LIMIT 500'''
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "abnormal_24h":
        sql = f'''SELECT "学号","姓名","班级",
            MIN("采集时间"::timestamp) AS first_record,
            MAX("采集时间"::timestamp) AS last_record, COUNT(*) AS total,
            MAX("采集时间"::timestamp)-MIN("采集时间"::timestamp) AS span
            FROM {T} WHERE "采集时间" >= %s AND "采集时间" <= %s'''
        p = [sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ''' GROUP BY "学号","姓名","班级"
            HAVING COUNT(DISTINCT DATE("采集时间"::timestamp)) <= 1
            ORDER BY total LIMIT 200'''
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "abnormal_frequent":
        sql = f'''SELECT "学号","姓名","班级", DATE("采集时间"::timestamp) AS record_date, COUNT(*) AS daily_count
            FROM {T} WHERE "采集时间" >= %s AND "采集时间" <= %s'''
        p = [sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ''' GROUP BY "学号","姓名","班级", DATE("采集时间"::timestamp)
            HAVING COUNT(*) > 20 ORDER BY daily_count DESC LIMIT 200'''
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "terminal_stats":
        sql = f'''SELECT "终端名称", COUNT(*) AS total,
            COUNT(*) FILTER (WHERE "进出标记"='进') AS in_count,
            COUNT(*) FILTER (WHERE "进出标记"='出') AS out_count
            FROM {T} WHERE "采集时间" >= %s AND "采集时间" <= %s
            GROUP BY "终端名称" ORDER BY total DESC LIMIT 50'''
        cur.execute(sql, [sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    conn.close()
    return {"success": False, "error": f"Unknown analysis_type: {at}"}


def run_leave(suffix, **kw):
    at = kw.get("analysis_type", "")
    sid, name = kw.get("student_id", ""), kw.get("name", "")
    start, end = kw.get("start_date", ""), kw.get("end_date", "")
    cls = kw.get("class_name", "")
    conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    sd, ed = start or "2026-01-01", (end + " 23:59:59") if end else "2099-12-31"
    T = table(suffix, 'leave')
    if not at:
        sql = f"SELECT * FROM {T} WHERE 1=1"; p = []
        if sid: sql += ' AND "学号" = %s'; p.append(sid)
        if name: sql += ' AND "姓名" LIKE %s'; p.append(f"%{name}%")
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        if start: sql += ' AND "请假开始时间" >= %s'; p.append(sd)
        if end: sql += ' AND "请假开始时间" <= %s'; p.append(ed)
        sql += ' ORDER BY "请假开始时间" DESC LIMIT 200'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "rows": rows, "count": len(rows)}
    if at == "currently_on_leave":
        sql = f'''SELECT "学号","姓名","班级","外出事由","请假开始时间","请假结束时间","请假类型","是否已到校"
            FROM {T} WHERE "请假开始时间" <= NOW()::text AND "请假结束时间" >= NOW()::text
            AND ("是否已到校" IS NULL OR "是否已到校" != '是')'''
        p = []
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ' ORDER BY "请假开始时间" DESC LIMIT 500'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "not_returned":
        sql = f'''SELECT "学号","姓名","班级","外出事由","请假开始时间","请假结束时间","请假类型","是否已到校",
            (NOW()::date - "请假结束时间"::timestamp::date) AS overdue_days
            FROM {T} WHERE "请假结束时间"::timestamp < NOW()
            AND ("是否已到校" IS NULL OR "是否已到校" != '是')'''
        p = []
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ' ORDER BY overdue_days DESC NULLS LAST LIMIT 300'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "by_type":
        sql = f'SELECT "请假类型" AS leave_type, COUNT(*) AS count FROM {T} WHERE 1=1'; p = []
        if start: sql += ' AND "请假开始时间" >= %s'; p.append(sd)
        if end: sql += ' AND "请假开始时间" <= %s'; p.append(ed)
        sql += ' GROUP BY "请假类型" ORDER BY count DESC'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "by_destination":
        sql = f'SELECT "外出目的地" AS destination, COUNT(*) AS count FROM {T} WHERE 1=1'; p = []
        if start: sql += ' AND "请假开始时间" >= %s'; p.append(sd)
        if end: sql += ' AND "请假开始时间" <= %s'; p.append(ed)
        sql += ' GROUP BY "外出目的地" ORDER BY count DESC LIMIT 50'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "by_transport":
        sql = f'SELECT "外出交通方式" AS transport, COUNT(*) AS count FROM {T} WHERE 1=1'; p = []
        if start: sql += ' AND "请假开始时间" >= %s'; p.append(sd)
        if end: sql += ' AND "请假开始时间" <= %s'; p.append(ed)
        sql += ' GROUP BY "外出交通方式" ORDER BY count DESC'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "leave_rate_by_class":
        sql = f'''SELECT stu."班级",
            COUNT(DISTINCT stu."学号") AS student_count,
            COUNT(DISTINCT lv."学号") AS leave_count,
            ROUND(COUNT(DISTINCT lv."学号")::numeric/NULLIF(COUNT(DISTINCT stu."学号"),0)*100,2) AS leave_rate
            FROM {table(suffix,'stu')} stu
            LEFT JOIN (SELECT DISTINCT "学号" FROM {T}
              WHERE "请假开始时间" >= %s AND "请假开始时间" <= %s) lv ON stu."学号" = lv."学号"
            GROUP BY stu."班级" HAVING COUNT(DISTINCT lv."学号") > 0
            ORDER BY leave_rate DESC LIMIT 50'''
        cur.execute(sql, [sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "peak_analysis":
        sql = f'''SELECT EXTRACT(HOUR FROM "请假开始时间"::timestamp)::int AS hour,
            EXTRACT(ISODOW FROM "请假开始时间"::timestamp)::int AS weekday, COUNT(*) AS count
            FROM {T} WHERE "请假开始时间" >= %s AND "请假开始时间" <= %s
            GROUP BY hour, weekday ORDER BY count DESC LIMIT 50'''
        cur.execute(sql, [sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "overtime_warning":
        sql = f'''SELECT "学号","姓名","班级","外出事由","请假开始时间","请假结束时间","请假类型",
            (NOW()::date - "请假结束时间"::timestamp::date) AS overdue_days
            FROM {T} WHERE "请假结束时间"::timestamp < NOW()
            AND ("是否已到校" IS NULL OR "是否已到校" != '是')
            AND (NOW()::date - "请假结束时间"::timestamp::date) > 1'''
        p = []
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ' ORDER BY overdue_days DESC NULLS LAST LIMIT 200'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "abnormal":
        sql = f'''SELECT "学号","姓名","班级", COUNT(*) AS leave_count,
            SUM("请假时长（天）"::numeric) AS total_days,
            MAX("请假时长（天）"::numeric) AS max_days,
            AVG("请假时长（天）"::numeric)::numeric(10,1) AS avg_days
            FROM {T} WHERE "请假开始时间" >= %s AND "请假开始时间" <= %s'''
        p = [sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ''' GROUP BY "学号","姓名","班级"
            HAVING COUNT(*) >= 5 OR MAX("请假时长（天）"::numeric) >= 7
            ORDER BY leave_count DESC, total_days DESC LIMIT 100'''
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    conn.close()
    return {"success": False, "error": f"Unknown analysis_type: {at}"}


def run_consumption(suffix, **kw):
    at = kw.get("analysis_type", "")
    sid, name = kw.get("student_id", ""), kw.get("name", "")
    start, end = kw.get("start_date", ""), kw.get("end_date", "")
    cls = kw.get("class_name", "")
    conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    sd, ed = start or "2026-01-01", (end + " 23:59:59") if end else "2099-12-31"
    T = table(suffix, 'cons')
    if not at:
        sql = f"SELECT * FROM {T} WHERE 1=1"; p = []
        if sid: sql += ' AND "学号" = %s'; p.append(sid)
        if name: sql += ' AND "姓名" LIKE %s'; p.append(f"%{name}%")
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        if start: sql += ' AND "消费时间" >= %s'; p.append(sd)
        if end: sql += ' AND "消费时间" <= %s'; p.append(ed)
        sql += ' ORDER BY "消费时间" DESC LIMIT 200'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "rows": rows, "count": len(rows)}
    if at in ("daily_summary", "weekly_summary", "monthly_summary"):
        if not sid:
            conn.close(); return {"success": False, "error": f"{at} 需提供 student_id"}
        trunc = {"daily_summary": "day", "weekly_summary": "week", "monthly_summary": "month"}[at]
        fmt = {"daily_summary": "YYYY-MM-DD", "weekly_summary": "YYYY-IW", "monthly_summary": "YYYY-MM"}[at]
        lim = {"daily_summary": 90, "weekly_summary": 52, "monthly_summary": 12}[at]
        sql = f'''SELECT "学号","姓名","班级", DATE_TRUNC(%s,"消费时间"::timestamp)::date AS period,
            TO_CHAR("消费时间"::timestamp, %s) AS period_label, COUNT(*) AS tx_count,
            SUM("消费金额") AS total_amount, AVG("消费金额")::numeric(10,2) AS avg_amount
            FROM {T} WHERE "学号" = %s AND "消费时间" >= %s AND "消费时间" <= %s
            GROUP BY "学号","姓名","班级", period ORDER BY period DESC LIMIT %s'''
        cur.execute(sql, [trunc, fmt, sid, sd, ed, lim]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "location_distribution":
        sql = f'''SELECT "消费地点" AS location, COUNT(*) AS tx_count, SUM("消费金额") AS total_amount,
            AVG("消费金额")::numeric(10,2) AS avg_amount FROM {T} WHERE "消费时间" >= %s AND "消费时间" <= %s'''
        p = [sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ' GROUP BY "消费地点" ORDER BY total_amount DESC LIMIT 50'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "class_comparison":
        sql = f'''SELECT "班级", COUNT(DISTINCT "学号") AS student_count, COUNT(*) AS tx_count,
            SUM("消费金额") AS total_amount,
            ROUND(SUM("消费金额")/COUNT(DISTINCT "学号"),2) AS per_student_avg,
            AVG("消费金额")::numeric(10,2) AS per_tx_avg
            FROM {T} WHERE "消费时间" >= %s AND "消费时间" <= %s
            GROUP BY "班级" ORDER BY per_student_avg DESC LIMIT 50'''
        cur.execute(sql, [sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "grade_comparison":
        sql = f'''SELECT "年级", COUNT(DISTINCT "学号") AS student_count, COUNT(*) AS tx_count,
            SUM("消费金额") AS total_amount,
            ROUND(SUM("消费金额")/COUNT(DISTINCT "学号"),2) AS per_student_avg,
            AVG("消费金额")::numeric(10,2) AS per_tx_avg
            FROM {T} WHERE "消费时间" >= %s AND "消费时间" <= %s
            GROUP BY "年级" ORDER BY "年级"'''
        cur.execute(sql, [sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "average_structure":
        if not sid:
            conn.close(); return {"success": False, "error": "需提供 student_id"}
        sql = f'''SELECT "消费地点", COUNT(*) AS tx_count, SUM("消费金额") AS total_amount,
            AVG("消费金额")::numeric(10,2) AS avg_amount FROM {T}
            WHERE "学号" = %s AND "消费时间" >= %s AND "消费时间" <= %s
            GROUP BY "消费地点" ORDER BY total_amount DESC'''
        cur.execute(sql, [sid, sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "peak_hours":
        sql = f'''SELECT EXTRACT(HOUR FROM "消费时间"::timestamp)::int AS hour,
            COUNT(*) AS tx_count, SUM("消费金额") AS total_amount FROM {T}
            WHERE "消费时间" >= %s AND "消费时间" <= %s
            AND ("消费地点" LIKE '%食堂%' OR "消费地点" LIKE '%餐厅%') GROUP BY hour ORDER BY hour'''
        cur.execute(sql, [sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "meal_regularity":
        if not sid:
            conn.close(); return {"success": False, "error": "需提供 student_id"}
        sql = f'''SELECT DATE("消费时间"::timestamp) AS consume_date,
            COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 6 AND 8
              AND ("消费地点" LIKE '%食堂%' OR "消费地点" LIKE '%餐厅%')) AS breakfast,
            COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 11 AND 12
              AND ("消费地点" LIKE '%食堂%' OR "消费地点" LIKE '%餐厅%')) AS lunch,
            COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 17 AND 18
              AND ("消费地点" LIKE '%食堂%' OR "消费地点" LIKE '%餐厅%')) AS dinner,
            COUNT(*) AS total_meals, SUM("消费金额") AS total_amount FROM {T}
            WHERE "学号" = %s AND "消费时间" >= %s AND "消费时间" <= %s
            GROUP BY DATE("消费时间"::timestamp) ORDER BY consume_date DESC LIMIT 60'''
        cur.execute(sql, [sid, sd, ed]); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "abnormal":
        sql = f'''SELECT "学号","姓名","班级","消费时间","消费金额","消费地点",
            CASE WHEN EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 0 AND 4
                 THEN '凌晨消费' ELSE '大额消费' END AS flag
            FROM {T} WHERE "消费时间" >= %s AND "消费时间" <= %s
            AND (EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 0 AND 4 OR "消费金额" > 50)'''
        p = [sd, ed]
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ' ORDER BY "消费金额" DESC LIMIT 200'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    conn.close()
    return {"success": False, "error": f"Unknown analysis_type: {at}"}


def run_punishment(suffix, **kw):
    at = kw.get("analysis_type", "")
    sid, name, cls = kw.get("student_id", ""), kw.get("name", ""), kw.get("class_name", "")
    conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    T = table(suffix, 'pun')
    if not at:
        sql = f"SELECT * FROM {T} WHERE 1=1"; p = []
        if sid: sql += ' AND "学号" = %s'; p.append(sid)
        if name: sql += ' AND "姓名" LIKE %s'; p.append(f"%{name}%")
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "rows": rows, "count": len(rows)}
    if at == "punish_rate_by_class":
        sql = f'''SELECT stu."班级",
            COUNT(DISTINCT stu."学号") AS student_count,
            COUNT(DISTINCT pn."学号") AS punish_count,
            ROUND(COUNT(DISTINCT pn."学号")::numeric/NULLIF(COUNT(DISTINCT stu."学号"),0)*100,2) AS punish_rate
            FROM {table(suffix,'stu')} stu
            LEFT JOIN (SELECT DISTINCT "学号" FROM {T}) pn ON stu."学号" = pn."学号"
            GROUP BY stu."班级" HAVING COUNT(DISTINCT pn."学号") > 0
            ORDER BY punish_rate DESC LIMIT 50'''
        cur.execute(sql); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "high_risk_warning":
        sql = f'''SELECT "学号","姓名","班级", COUNT(*) AS punish_count,
            STRING_AGG("违纪类别", ', ') AS violation_types,
            STRING_AGG("处分名称", ', ') AS punish_names, MAX("处分日期") AS latest_date
            FROM {T} GROUP BY "学号","姓名","班级"
            HAVING COUNT(*) >= 2 ORDER BY punish_count DESC LIMIT 100'''
        cur.execute(sql); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    if at == "by_type":
        sql = f'''SELECT "违纪类别" AS violation_type, COUNT(*) AS count,
            COUNT(DISTINCT "学号") AS student_count FROM {T} GROUP BY "违纪类别" ORDER BY count DESC'''
        cur.execute(sql); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": at, "rows": rows, "count": len(rows)}
    conn.close()
    return {"success": False, "error": f"Unknown analysis_type: {at}"}


def run_statistics(suffix, **kw):
    st = kw.get("stat_type", "")
    sid, cls = kw.get("student_id", ""), kw.get("class_name", "")
    start, end = kw.get("start_date", ""), kw.get("end_date", "")
    base = {
        "student_total": ("COUNT(*) AS total", None),
        "student_by_gender": ('"性别" AS gender, COUNT(*) AS count', '"性别"'),
        "student_by_grade": ('"年级" AS grade, COUNT(*) AS count', '"年级"'),
        "student_by_major": ('"专业名称" AS major, COUNT(*) AS count', '"专业名称"'),
        "student_by_nation": ('"民族" AS nation, COUNT(*) AS count', '"民族"'),
        "student_by_political": ('"政治面貌" AS political, COUNT(*) AS count', '"政治面貌"'),
    }
    if st in base:
        conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        sel, grp = base[st]
        sql = f"SELECT {sel} FROM {table(suffix,'stu')} WHERE 1=1"; p = []
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        if grp: sql += f" GROUP BY {grp}"
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "rows": rows, "count": len(rows)}
    # 成绩相关统计（不及格 = 总成绩 < 60）
    S = table(suffix, 'score')
    if st == "fail_rate_by_major":
        conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        sql = f'''SELECT "专业" AS major, COUNT(*) AS total, COUNT(*) FILTER (WHERE COALESCE("总成绩",0) < 60) AS fail,
            ROUND(COUNT(*) FILTER (WHERE COALESCE("总成绩",0) < 60)::numeric/NULLIF(COUNT(*),0)*100,2) AS fail_rate,
            ROUND(AVG(COALESCE("总成绩",0))::numeric,2) AS avg_score
            FROM {S} WHERE 1=1''' 
        p = []
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        sql += ' GROUP BY "专业" ORDER BY fail_rate DESC LIMIT 100'
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": st, "rows": rows, "count": len(rows)}
    if st == "score_statistics":
        conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        sql = f'''SELECT COUNT(*) AS total,
            AVG(COALESCE("总成绩",0))::numeric(10,2) AS avg_score,
            COUNT(*) FILTER (WHERE COALESCE("总成绩",0) < 60) AS fail,
            ROUND(COUNT(*) FILTER (WHERE COALESCE("总成绩",0) < 60)::numeric/NULLIF(COUNT(*),0)*100,2) AS fail_rate,
            ROUND((COUNT(*) - COUNT(*) FILTER (WHERE COALESCE("总成绩",0) < 60))::numeric/NULLIF(COUNT(*),0)*100,2) AS pass_rate,
            MAX("总成绩") AS max_score, MIN("总成绩") AS min_score FROM {S} WHERE 1=1'''
        p = []
        if cls: sql += ' AND "班级" = %s'; p.append(cls)
        cur.execute(sql, p); rows = _rows(cur); conn.close()
        return {"success": True, "analysis": st, "rows": rows, "count": len(rows)}
    if not sid:
        return {"success": False, "error": f"{st} 需提供 student_id"}
    conn = connect(); cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    sd, ed = start or "2026-01-01", (end + " 23:59:59") if end else "2099-12-31"
    if st == "risk_analysis":
        res = {"student_id": sid}
        cur.execute(f'''SELECT COUNT(*) FILTER (WHERE "消费金额">50) AS big_spend,
            COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 0 AND 4) AS late_night,
            COUNT(*) AS total_tx, SUM("消费金额") AS total_amount,
            AVG("消费金额")::numeric(10,2) AS avg_amount FROM {table(suffix,'cons')}
            WHERE "学号"=%s AND "消费时间">=%s AND "消费时间"<=%s''', [sid, sd, ed])
        res["consumption"] = _row(cur)
        cur.execute(f'''SELECT COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "采集时间"::timestamp) BETWEEN 0 AND 5) AS late_night,
            COUNT(DISTINCT DATE("采集时间"::timestamp)) AS active_days, COUNT(*) AS total FROM {table(suffix,'door')}
            WHERE "学号"=%s AND "采集时间">=%s AND "采集时间"<=%s''', [sid, sd, ed])
        res["door"] = _row(cur)
        cur.execute(f'''SELECT COUNT(*) AS punish_count, STRING_AGG("处分名称",', ') AS punishments
            FROM {table(suffix,'pun')} WHERE "学号"=%s''', [sid])
        res["punishment"] = _row(cur)
        cur.execute(f'''SELECT COUNT(*) AS leave_count, SUM("请假时长（天）"::numeric) AS total_days,
            COUNT(*) FILTER (WHERE "是否已到校"!='是' OR "是否已到校" IS NULL) AS not_returned
            FROM {table(suffix,'leave')} WHERE "学号"=%s AND "请假开始时间">=%s AND "请假开始时间"<=%s''', [sid, sd, ed])
        res["leave"] = _row(cur)
        conn.close()
        return {"success": True, "analysis": st, "data": res}
    if st == "student_profile":
        res = {"student_id": sid}
        cur.execute(f'''SELECT AVG(EXTRACT(HOUR FROM li))::numeric(10,1) AS avg_sleep,
            AVG(EXTRACT(HOUR FROM fo))::numeric(10,1) AS avg_wake, COUNT(*) AS days
            FROM (SELECT DATE("采集时间"::timestamp) AS d,
              MAX("采集时间"::timestamp) FILTER (WHERE "进出标记"='进') AS li,
              MIN("采集时间"::timestamp) FILTER (WHERE "进出标记"='出') AS fo
              FROM {table(suffix,'door')} WHERE "学号"=%s AND "采集时间">=%s AND "采集时间"<=%s GROUP BY d) sub''', [sid, sd, ed])
        res["sleep"] = _row(cur)
        cur.execute(f'''SELECT AVG("消费金额")::numeric(10,2) AS avg_amount, SUM("消费金额") AS total,
            COUNT(*) AS total_tx, COUNT(DISTINCT DATE("消费时间"::timestamp)) AS consume_days
            FROM {table(suffix,'cons')} WHERE "学号"=%s AND "消费时间">=%s AND "消费时间"<=%s''', [sid, sd, ed])
        res["consumption"] = _row(cur)
        cur.execute(f'''SELECT COUNT(*) AS leave_count, SUM("请假时长（天）"::numeric) AS total_days,
            MAX("请假时长（天）"::numeric) AS max_days FROM {table(suffix,'leave')} WHERE "学号"=%s''', [sid])
        res["leave"] = _row(cur)
        cur.execute(f'''SELECT COUNT(*) AS punish_count, STRING_AGG("违纪类别",', ') AS types
            FROM {table(suffix,'pun')} WHERE "学号"=%s''', [sid])
        res["punishment"] = _row(cur)
        conn.close()
        return {"success": True, "analysis": st, "data": res}
    if st == "smart_leave_review":
        res = {"student_id": sid}
        cur.execute(f'''SELECT COUNT(*) AS total_leaves,
            AVG("请假时长（天）"::numeric)::numeric(10,1) AS avg_days,
            MAX("请假时长（天）"::numeric) AS max_days,
            COUNT(*) FILTER (WHERE "是否已到校"!='是' OR "是否已到校" IS NULL) AS not_returned
            FROM {table(suffix,'leave')} WHERE "学号"=%s''', [sid])
        res["leave_history"] = _row(cur)
        cur.execute(f'''SELECT "外出事由","外出目的地","请假开始时间","请假结束时间",
            "请假时长（天）","请假类型","是否已到校" FROM {table(suffix,'leave')}
            WHERE "学号"=%s ORDER BY "请假开始时间" DESC LIMIT 5''', [sid])
        res["recent_leaves"] = _rows(cur)
        cur.execute(f'''SELECT MAX("采集时间") AS last_access,
            MAX("采集时间"::timestamp)::date AS last_access_date FROM {table(suffix,'door')} WHERE "学号"=%s''', [sid])
        res["door_check"] = _row(cur)
        cur.execute(f'''SELECT MAX("消费时间") AS last_consume,
            MAX("消费时间"::timestamp)::date AS last_consume_date, SUM("消费金额") AS recent_amount
            FROM {table(suffix,'cons')} WHERE "学号"=%s AND "消费时间">=%s''', [sid, sd])
        res["consumption_check"] = _row(cur)
        conn.close()
        return {"success": True, "analysis": st, "data": res}
    if st == "consumption_access_correlation":
        res = {"student_id": sid}
        cur.execute(f'''SELECT DATE("消费时间"::timestamp) AS d,
            COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 6 AND 8
              AND ("消费地点" LIKE '%食堂%' OR "消费地点" LIKE '%餐厅%')) AS breakfast,
            COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 11 AND 12
              AND ("消费地点" LIKE '%食堂%' OR "消费地点" LIKE '%餐厅%')) AS lunch,
            COUNT(*) FILTER (WHERE EXTRACT(HOUR FROM "消费时间"::timestamp) BETWEEN 17 AND 18
              AND ("消费地点" LIKE '%食堂%' OR "消费地点" LIKE '%餐厅%')) AS dinner
            FROM {table(suffix,'cons')} WHERE "学号"=%s AND "消费时间">=%s AND "消费时间"<=%s
            GROUP BY d ORDER BY d DESC LIMIT 30''', [sid, sd, ed])
        res["meal_pattern"] = _rows(cur)
        cur.execute(f'''SELECT COUNT(*) AS days_no_access
            FROM (SELECT DATE("消费时间"::timestamp) AS d FROM {table(suffix,'cons')}
              WHERE "学号"=%s AND "消费时间">=%s AND "消费时间"<=%s GROUP BY d) cd
            WHERE NOT EXISTS (SELECT 1 FROM {table(suffix,'door')} d2
              WHERE d2."学号"=%s AND DATE(d2."采集时间"::timestamp)=cd.d)''', [sid, sd, ed, sid])
        res["days_no_access"] = _row(cur)
        conn.close()
        return {"success": True, "analysis": st, "data": res}
    conn.close()
    return {"success": False, "error": f"Unknown stat_type: {st}"}


# 工具名 -> 执行函数
RUNNERS = {
    "query_student": run_student,
    "query_score": run_score,
    "query_door_access": run_door_access,
    "query_leave": run_leave,
    "query_consumption": run_consumption,
    "query_punishment": run_punishment,
    "query_statistics": run_statistics,
}


def run_tool(name: str, suffix: str, arguments: dict):
    """执行单个工具调用。arguments 为已解析的函数参数 dict。"""
    runner = RUNNERS.get(name)
    if not runner:
        return {"success": False, "error": f"Unknown tool: {name}"}
    try:
        return runner(suffix, **arguments)
    except Exception as e:
        return {"success": False, "error": f"{type(e).__name__}: {e}"}
