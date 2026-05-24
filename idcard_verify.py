#!/usr/bin/env python3
"""
清关资料看板 — 身份证认证验证模块
=============================
对接 ccs.ustarvs.com 认证系统，查询/导入身份证正反面认证状态。

两种模式：
  1. 离线批量：批量查询所有唯一身份证号 → 缓存到 DB
  2. 实时查询：单条调用 ccs API → 实时返回

支持从本地 idcard_cache.db 导入已有认证记录。
"""
import json, os, sys, time, hashlib, hmac, base64, urllib.request, urllib.parse
from datetime import datetime
from typing import Optional, List, Dict, Callable
from concurrent.futures import ThreadPoolExecutor, as_completed

# 确保能找到同级模块
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from customs_db import get_conn, upsert_verification, get_verification_stats

# ─── CCS API 配置 ────────────────────────────────────────────────────────────

CCS_API = {
    "info_url": "http://ccs.ustarvs.com/api/certificate/info",
    "upload_url": "http://ccs.ustarvs.com/api/certificate/update",
    "app_key": os.getenv("IDCARD_APP_KEY", "base64:Wfxt/ngwZJ9KcAfpiZgPk3XH2f+f0ocyPFuDJRe3mgM="),
}


# ─── 签名 ────────────────────────────────────────────────────────────────────

def _generate_sign(params: dict) -> str:
    """HMAC-SHA1签名（与PHP服务端一致）"""
    sign_key = CCS_API["app_key"].encode("utf-8")
    sorted_params = sorted(params.items(), key=lambda x: x[0])
    parts = []
    for key, value in sorted_params:
        if value is None or value == "" or key == "sign":
            continue
        parts.append(f"{key.strip()}={str(value).strip()}&")
    param_string = "".join(parts).rstrip("&")
    sha1_hash = hmac.new(sign_key, param_string.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(sha1_hash).decode("utf-8")


# ─── CCS API 查询 ────────────────────────────────────────────────────────────

def check_ccs(name: str, id_number: str) -> dict:
    """查询身份证是否在 ccs 认证系统

    返回:
        {"exists": True, "name": "朱曼君", "id_number": "4405...",
         "front_url": "http://...", "reverse_url": "http://..."}
        或 {"exists": False}
    """
    try:
        data = {"id_card_name": name, "id_card_number": id_number}
        sign = _generate_sign(data)
        data["sign"] = sign
        encoded = urllib.parse.urlencode(data).encode("utf-8")
        req = urllib.request.Request(CCS_API["info_url"], data=encoded)
        with urllib.request.urlopen(req, timeout=15) as resp:
            result = json.loads(resp.read().decode("utf-8"))
        if result.get("code") == 0 and result.get("data"):
            d = result["data"]
            front = d.get("id_card_front", {}) or {}
            reverse = d.get("id_card_reverse", {}) or {}
            return {
                "exists": True,
                "name": d.get("id_card_name", name),
                "id_number": d.get("id_card_number", id_number),
                "front_url": (front.get("original") or {}).get("url", ""),
                "reverse_url": (reverse.get("original") or {}).get("url", ""),
            }
        return {"exists": False}
    except Exception as e:
        return {"exists": False, "error": str(e)}


# ─── 从本地缓存导入 ──────────────────────────────────────────────────────────

LOCAL_CACHE_PATHS = [
    "/opt/data/workspace/zhiyouguanjia/身份证上传/idcard_cache.db",
    "/opt/data/workspace/ustar-deploy/app/ustar_jst/idcard_cache.db",
]


def import_from_local_cache() -> dict:
    """从已有的 idcard_cache.db 导入认证记录"""
    total = 0
    imported = 0
    for cache_path in LOCAL_CACHE_PATHS:
        if not os.path.exists(cache_path):
            continue
        try:
            import sqlite3
            conn = sqlite3.connect(cache_path)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id_card_number, id_card_name, is_authenticated FROM idcard_cache"
            ).fetchall()
            conn.close()
            records = []
            for r in rows:
                if r["is_authenticated"]:
                    records.append({
                        "id_card_number": r["id_card_number"],
                        "id_card_name": r["id_card_name"],
                        "is_verified": True,
                        "source": "import",
                    })
            if records:
                n = upsert_verification(records)
                imported += n
                total += len(records)
        except Exception as e:
            print(f"   ⚠️ 导入失败 {cache_path}: {e}")
    return {"total": total, "imported": imported}


# ─── 批量验证（并行） ──────────────────────────────────────────────────────

def batch_verify(month: str = None, sender: str = None,
                 workers: int = 5, progress_cb: Callable = None) -> dict:
    """批量验证所有未认证的身份证号

    1. 先从本地缓存导入
    2. 对剩余未认证的调用 ccs API（并行）
    """
    # 第一步：导入本地缓存
    print("📥 [1/3] 导入本地缓存...")
    cache_result = import_from_local_cache()
    print(f"   ✅ 本地缓存: {cache_result['imported']} 条导入")

    # 第二步：获取所有需验证的身份证号
    print(f"🔍 [2/3] 获取待验证身份证号...")
    conn = get_conn()
    conditions = ["consignee_id_number != ''"]
    params = []
    if month and month != "all":
        conditions.append("month=?")
        params.append(month)
    if sender:
        conditions.append("sender_name=?")
        params.append(sender)

    where = " AND ".join(conditions)
    # 获取所有唯一的身份征号+姓名
    rows = conn.execute(f"""
        SELECT consignee_id_number, consignee_name, COUNT(*) as cnt
        FROM heute_orders
        WHERE {where}
        GROUP BY consignee_id_number
        ORDER BY cnt DESC
    """, params).fetchall()
    conn.close()

    all_ids = [(r["consignee_id_number"], r["consignee_name"]) for r in rows]
    total = len(all_ids)
    print(f"   📊 共 {total} 个唯一身份证号")

    # 检查哪些已在DB中已认证
    conn = get_conn()
    already_verified = set()
    for row in conn.execute("SELECT id_card_number FROM idcard_verification WHERE is_verified=1").fetchall():
        already_verified.add(row["id_card_number"])
    conn.close()
    print(f"   📊 已认证: {len(already_verified)}, 需查询: {total - len(already_verified)}")

    # 只查未认证的
    to_check = [(id_no, name) for id_no, name in all_ids if id_no not in already_verified]
    if not to_check:
        print("   ✅ 全部已认证，无需查询")
        return {"total": total, "verified": len(already_verified), "new_verified": 0}

    # 第三步：并行查询 ccs API
    print(f"🚀 [3/3] 并行查询 ccs API ({workers}线程)...")
    t_start = time.time()
    new_records = []
    errors = 0

    def _check_one(args):
        id_no, name = args
        try:
            result = check_ccs(name, id_no)
            if result.get("exists"):
                return {
                    "id_card_number": id_no,
                    "id_card_name": name,
                    "is_verified": True,
                    "front_url": result.get("front_url", ""),
                    "reverse_url": result.get("reverse_url", ""),
                    "source": "batch",
                }
        except Exception as e:
            pass  # API调用异常，跳过不存
        return None  # 不存在或异常都不存

    batch_size = 500
    processed = 0
    for batch_start in range(0, len(to_check), batch_size):
        batch = to_check[batch_start:batch_start + batch_size]
        batch_results = []

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futs = {executor.submit(_check_one, item): item for item in batch}
            for f in as_completed(futs):
                try:
                    result = f.result()
                    if result:
                        batch_results.append(result)
                        if result.get("is_verified"):
                            new_records.append(result)
                except Exception as e:
                    errors += 1

        # 写入DB
        if batch_results:
            upsert_verification(batch_results)

        processed += len(batch)
        elapsed = time.time() - t_start
        rate = processed / elapsed if elapsed > 0 else 0
        if progress_cb:
            progress_cb(processed, len(to_check), len(new_records))

        print(f"   📊 {processed}/{len(to_check)} | "
              f"新认证 {len(new_records)} | "
              f"错误 {errors} | "
              f"{rate:.0f}条/秒")

        if batch_start + batch_size < len(to_check):
            time.sleep(0.5)  # 批次间缓冲

    elapsed = time.time() - t_start
    total_verified = len(already_verified) + len(new_records)
    return {
        "total": total,
        "already_verified": len(already_verified),
        "new_verified": len(new_records),
        "total_verified": total_verified,
        "unverified": total - total_verified,
        "errors": errors,
        "elapsed_seconds": round(elapsed, 1),
    }


# ─── 命令行入口 ──────────────────────────────────────────────────────────────

def cmd_import():
    """导入本地缓存"""
    result = import_from_local_cache()
    print(f"✅ 导入完成: {result['total']} 条本地缓存")
    stats = get_verification_stats()
    print(f"📊 当前认证统计: {stats['verified_count']}/{stats['unique_id_count']} "
          f"({stats['verification_rate']}%)")


def cmd_batch(month=None, sender=None, workers=5):
    """批量验证"""
    result = batch_verify(month=month, sender=sender, workers=workers)
    print(f"\n{'='*50}")
    print(f"✅ 批量验证完成!")
    print(f"   唯一身份证号: {result['total']}")
    print(f"   之前已认证: {result['already_verified']}")
    print(f"   新增认证: {result['new_verified']}")
    print(f"   总计已认证: {result['total_verified']}")
    print(f"   未认证: {result['unverified']}")
    print(f"   错误: {result['errors']}")
    print(f"   耗时: {result['elapsed_seconds']}秒")
    stats = get_verification_stats(month=month, sender=sender)
    print(f"   认证率: {stats['verification_rate']}%")
    print(f"{'='*50}")


def cmd_check(name, id_no):
    """实时单条查询"""
    result = check_ccs(name, id_no)
    print(f"\n🔍 实时查询 ccs 认证系统:")
    print(f"   姓名: {name}")
    print(f"   身份证: {id_no}")
    if result.get("exists"):
        print(f"   ✅ 已认证")
        print(f"   正面照: {result.get('front_url', '')[:80]}...")
        print(f"   反面照: {result.get('reverse_url', '')[:80]}...")
    else:
        print(f"   ❌ 未认证")
    if result.get("error"):
        print(f"   ⚠️ 错误: {result['error']}")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="身份证认证验证工具")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("import", help="从本地缓存导入认证记录")

    batch_p = sub.add_parser("batch", help="批量验证所有未认证身份证")
    batch_p.add_argument("--month", help="月份筛选")
    batch_p.add_argument("--sender", help="寄件人筛选")
    batch_p.add_argument("--workers", type=int, default=5, help="并行线程数")

    check_p = sub.add_parser("check", help="实时查询单条身份证")
    check_p.add_argument("--name", required=True, help="姓名")
    check_p.add_argument("--id", required=True, help="身份证号")

    args = parser.parse_args()
    if args.cmd == "import":
        cmd_import()
    elif args.cmd == "batch":
        cmd_batch(month=args.month, sender=args.sender, workers=args.workers)
    elif args.cmd == "check":
        cmd_check(args.name, args.id)
    else:
        parser.print_help()
