#!/usr/bin/env python3
"""
清关资料看板 — 订单同步工具
========================
从货易达管理后台拉取全量订单，存入SQLite数据库。

支持多账号（--profile）和增量同步。

用法:
  # 首次全量同步（近一年）
  python3 sync_orders.py sync

  # 指定账号
  python3 sync_orders.py sync --profile mscj

  # 指定时间范围
  python3 sync_orders.py sync --start 2025-06-01 --end 2026-05-23

  # 增量同步（自动从数据库最新时间开始）
  python3 sync_orders.py sync --incremental

  # 查看统计
  python3 sync_orders.py stats

  # 查看最近同步记录
  python3 sync_orders.py sync-log
"""
from secrets import secret
import json, os, sys, argparse, time
from datetime import datetime, timezone, timedelta

# 确保能找到同级模块
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from heute_api_client import HeuteOrderClient
from customs_db import init_db, upsert_orders, get_order_stats, get_latest_sync, \
    start_sync_log, finish_sync_log, get_latest_order_time

# ─── 多账号配置 ──────────────────────────────────────────────────────────────

PROFILES = {
    "caiwu": {
        "username": "Caiwu",
        "password": secret("HEUTE_PASSWORD_CAIWU"),
        "label": "财务(admin)",
    },
    "ustar": {
        "username": "USTAR",
        "password": secret("HEUTE_PASSWORD_USTAR"),
        "label": "USTAR主账号",
    },
    "mscj": {
        "username": "MSCJ",
        "password": secret("HEUTE_PASSWORD_MSCJ"),
        "label": "MSCJ账号",
    },
}

DEFAULT_PROFILE = "caiwu"
DEFAULT_DAYS = 365  # 默认拉取近一年


def cmd_sync(args):
    """同步订单"""
    profile_name = args.profile or DEFAULT_PROFILE
    profile = PROFILES.get(profile_name)
    if not profile:
        print(f"❌ 未知账号: {profile_name}，可选: {', '.join(PROFILES.keys())}")
        return

    incremental = args.incremental

    if incremental:
        # 增量模式：从数据库最新时间开始
        latest = get_latest_order_time()
        if latest:
            start = latest[:10]  # 只取日期部分
            end = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            print(f"📡 增量同步: {profile['label']} ({profile_name})")
            print(f"   自动从 {start} 同步到 {end}")
        else:
            print(f"📡 数据库为空，回退为全量同步近{DEFAULT_DAYS}天")
            start = None
            end = None
            incremental = False
    else:
        end = args.end or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if args.start:
            start = args.start
        else:
            start = (datetime.now(timezone.utc) - timedelta(days=DEFAULT_DAYS)).strftime("%Y-%m-%d")

    if not start and not end:
        start = (datetime.now(timezone.utc) - timedelta(days=DEFAULT_DAYS)).strftime("%Y-%m-%d")
        end = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    page_size = args.page_size or 200

    print(f"🔑 登录货易达 ({profile['label']})...")
    client = HeuteOrderClient.login(profile["username"], profile["password"])

    # 先查总页数
    print(f"📊 估算数据量: {start} ~ {end}")
    preview = client.get_admin_order_page(page=1, page_size=1,
                                           time_start=start, time_end=end)
    total_expected = preview.get("totalCount", 0)
    pages_expected = max(total_expected // page_size + 1, 1)
    print(f"   预计 {total_expected} 单, {pages_expected} 页")

    # 记录同步日志
    log_id = start_sync_log(start or "", end or "")

    # 开始拉取
    all_orders = []
    page = 1
    total = None
    errors = 0
    max_errors = 10
    batch_size = 5000  # 每5000条写入一次DB
    total_inserted = 0
    total_updated = 0
    t_start = time.time()

    print(f"\n🚀 开始同步 ({profile['label']})...")
    while True:
        try:
            data = client.get_admin_order_page(page=page, page_size=page_size,
                                                time_start=start, time_end=end)
            items = data.get("items", [])
            if total is None:
                total = data.get("totalCount", 0)

            all_orders.extend(items)
            errors = 0

            # 批量写入DB
            if len(all_orders) >= batch_size:
                ins, upd = upsert_orders(all_orders)
                total_inserted += ins
                total_updated += upd
                elapsed = time.time() - t_start
                rate = len(all_orders) / elapsed if elapsed > 0 else 0
                print(f"   ✅ 第{page}页 | 已拉取 {len(all_orders)} 单 "
                      f"(已入库 {total_inserted+total_updated}) | "
                      f"{rate:.0f}单/秒 | "
                      f"进度 {page}/{pages_expected}")
                all_orders = []  # 清空缓存

            if len(items) < page_size:
                break
            page += 1
            time.sleep(0.3)

        except Exception as e:
            errors += 1
            print(f"   ⚠️ 第{page}页错误({errors}/{max_errors}): {e}")
            if errors >= max_errors:
                print(f"   ❌ 连续{max_errors}次错误，终止")
                break
            time.sleep(2)

    # 写入剩余数据
    if all_orders:
        ins, upd = upsert_orders(all_orders)
        total_inserted += ins
        total_updated += upd

    elapsed = time.time() - t_start
    finish_sync_log(log_id, total_expected, total_inserted, total_updated,
                    "done" if errors < max_errors else "error")

    print(f"\n{'='*50}")
    print(f"✅ 同步完成! ({profile['label']})")
    print(f"   时间范围: {start} ~ {end}")
    print(f"   新增: {total_inserted}, 更新: {total_updated}")
    print(f"   耗时: {elapsed:.1f}秒")
    print(f"{'='*50}")


def cmd_stats(args):
    """查看统计"""
    month = getattr(args, 'month', None)
    stats = get_order_stats(month=month or None)
    print(f"\n📊 数据库统计:")
    print(f"{'='*50}")
    print(f"   总订单: {stats['total']}")
    print(f"   有身份证号: {stats['has_id_number']}")
    print(f"   缺身份证号: {stats['no_id_number']}")
    print(f"   已上传清关文件: {stats['has_cer_upload']}")

    print(f"\n   状态分布:")
    for name, cnt in stats['state_distribution'].items():
        print(f"     {name}: {cnt}")

    print(f"\n   寄件人分布:")
    for name, cnt in stats['sender_distribution'].items():
        print(f"     {name}: {cnt}")

    print(f"\n   快递类型分布:")
    for name, cnt in stats['domestic_type_distribution'].items():
        print(f"     {name}: {cnt}")

    print(f"\n   月度分布:")
    for month_name, cnt in stats['month_distribution'].items():
        print(f"     {month_name}: {cnt}")


def cmd_sync_log(args):
    """查看最近同步记录"""
    log = get_latest_sync()
    if not log:
        print("暂无同步记录")
        return
    print(f"\n📋 最近同步:")
    print(f"{'='*50}")
    for k, v in log.items():
        print(f"   {k}: {v}")


def main():
    parser = argparse.ArgumentParser(description="清关资料看板 — 订单同步工具")
    sub = parser.add_subparsers(dest="cmd", help="子命令")

    # sync
    sync_p = sub.add_parser("sync", help="同步订单")
    sync_p.add_argument("--profile", choices=list(PROFILES.keys()),
                        default=None, help="货易达账号 (默认: caiwu)")
    sync_p.add_argument("--start", help="开始日期 (YYYY-MM-DD), 默认近1年")
    sync_p.add_argument("--end", help="结束日期 (YYYY-MM-DD), 默认今天")
    sync_p.add_argument("--incremental", action="store_true",
                        help="增量同步: 自动从数据库最新时间开始")
    sync_p.add_argument("--page-size", type=int, default=200, help="每页条数")

    # stats
    sub.add_parser("stats", help="查看统计")

    # sync-log
    sub.add_parser("sync-log", help="查看最近同步记录")

    args = parser.parse_args()
    if args.cmd == "sync":
        cmd_sync(args)
    elif args.cmd == "stats":
        cmd_stats(args)
    elif args.cmd == "sync-log":
        cmd_sync_log(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    # 初始化DB
    init_db()
    main()
