"""学院注册表：网关 model 名 <-> 学院表后缀 映射。

所有学院共用同一套查询工具与表结构，仅表名中的学院后缀不同。
表名模式：学生基本信息_{suffix} / 学生成绩信息_{suffix} / 学生门禁数据_{suffix}
         / 学生请假_{suffix} / 学生消费数据_{suffix} / 学生处分数据_{suffix}
suffix 必须与远端 PostgreSQL 中真实表名一致。
"""

# model 名 -> (学院显示名, 表名学院后缀)
COLLEGES = {
    "query-jixie":   ("机械工程学院", "机械工程学院"),
    "query-kongzhi": ("控制工程学院", "控制工程学院"),
    "query-sheji":   ("设计艺术学院", "设计艺术学院"),
    "query-qiche":   ("汽车与交通工程学院", "汽车与交通工程学院"),
    "query-jicheng": ("集成电路学院", "集成电路学院"),
    "query-guojiao": ("国教院", "国教院"),
    "query-caijing": ("财经学院", "财经学院"),
    "query-guanli":  ("管理学院", "管理学院"),
    "query-wenlv":   ("文旅学院", "文旅学院"),
    "query-wulian":  ("物联网工程学院", "物联网工程学院"),
}


def get_college(model: str):
    """按 model 名解析学院；未知 model 返回 None。"""
    return COLLEGES.get(model)
