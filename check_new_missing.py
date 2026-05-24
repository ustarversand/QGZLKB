#!/usr/bin/env python3
"""检测新增缺资料人员，仅在有变化时输出通知"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from customs_db import get_truly_missing

MISSING_CACHE = "/opt/data/workspace/customs-clearance-dashboard/data/.last_missing"

# 当前缺资料人数（按身份证去重）
current = get_truly_missing(days=60, limit=5000)
current_ids = set(o.get("consignee_id_number", "") for o in current if o.get("consignee_id_number"))

# 读取上次缓存
last_ids = set()
if os.path.exists(MISSING_CACHE):
    with open(MISSING_CACHE) as f:
        last_ids = set(line.strip() for line in f if line.strip())

# 写入当前
os.makedirs(os.path.dirname(MISSING_CACHE), exist_ok=True)
with open(MISSING_CACHE, "w") as f:
    for id_no in sorted(current_ids):
        f.write(id_no + "\n")

# 对比
new_ids = current_ids - last_ids
if last_ids:  # 首次运行不通知
    if new_ids:
        names = []
        for o in current:
            if o.get("consignee_id_number") in new_ids:
                name = o.get("consignee_name", "?")
                id_no = o.get("consignee_id_number", "")
                dn = o.get("domestic_no", "")[:16]
                if {"name": name, "id_no": id_no} not in [{"name": n, "id_no": i} for n, i in names]:
                    names.append((name, id_no, dn))
        print(f"⚠️ 新增缺资料人员 {len(names)} 人！")
        for name, id_no, dn in names[:15]:
            print(f"  {name} {id_no[-4:]} | {dn}")
        if len(names) > 15:
            print(f"  ... 还有 {len(names) - 15} 人")
        print(f"\n查看: http://192.168.178.26:8895/")
