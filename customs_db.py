#!/usr/bin/env python3
"""
清关资料看板 — 数据库模块
======================
独立的 SQLite 数据库，主表存放货易达全量订单。
"""
import json, os, sqlite3
from datetime import datetime
from typing import Optional, List, Dict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get('CC_DATA_DIR', os.path.join(BASE_DIR, 'data'))
DB_PATH = os.path.join(DATA_DIR, 'customs_clearance.db')

# ─── Schema ────────────────────────────────────────────────────────────────

SCHEMA_SQL = """
-- 货易达全量订单（不限单号类型）
CREATE TABLE IF NOT EXISTS heute_orders (
    sn                  TEXT PRIMARY KEY,       -- 订单号
    global_waybill      TEXT DEFAULT '',        -- 国际运单号
    domestic_no         TEXT DEFAULT '',        -- 国内快递单号(tempLineSN)
    consignee_name      TEXT DEFAULT '',        -- 收件人姓名
    consignee_id_number TEXT DEFAULT '',        -- 收件人身份证号 ★ 清关关键
    state               INTEGER DEFAULT 0,      -- 状态码
    state_name          TEXT DEFAULT '',        -- 中文状态
    weight              REAL DEFAULT 0,         -- 重量(克)
    line_name           TEXT DEFAULT '',        -- 线路名称
    sender_name         TEXT DEFAULT '',        -- 寄件人
    member_user_name    TEXT DEFAULT '',        -- 会员用户名
    member_id           INTEGER DEFAULT 0,      -- 会员ID
    platform_sn         TEXT DEFAULT '',        -- 平台单号
    creation_time       TEXT DEFAULT '',        -- 创建时间
    pay_time            TEXT DEFAULT '',        -- 付款时间
    put_storage_time    TEXT DEFAULT '',        -- 入库时间
    out_storage_time    TEXT DEFAULT '',        -- 出库时间
    batch_no            TEXT DEFAULT '',        -- 批次号
    warehouse_batch     TEXT DEFAULT '',        -- 仓库批次名称
    cer_upload_status   INTEGER DEFAULT 0,      -- 清关文件上传状态(0/1) ★
    domestic_type       TEXT DEFAULT '',        -- 国内快递类型(SF/JDV/JD/其他)
    month               TEXT DEFAULT '',        -- YYYY-MM (从creation_time提取)
    synced_at           TEXT DEFAULT ''         -- 同步时间
);
CREATE INDEX IF NOT EXISTS idx_ho_month ON heute_orders(month);
CREATE INDEX IF NOT EXISTS idx_ho_state ON heute_orders(state);
CREATE INDEX IF NOT EXISTS idx_ho_sender ON heute_orders(sender_name);
CREATE INDEX IF NOT EXISTS idx_ho_cer ON heute_orders(cer_upload_status);
CREATE INDEX IF NOT EXISTS idx_ho_consignee ON heute_orders(consignee_name);
CREATE INDEX IF NOT EXISTS idx_ho_domestic ON heute_orders(domestic_no);
CREATE INDEX IF NOT EXISTS idx_ho_platform ON heute_orders(platform_sn);

-- 同步日志
CREATE TABLE IF NOT EXISTS sync_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at      TEXT NOT NULL,
    start_time  TEXT DEFAULT '',
    end_time    TEXT DEFAULT '',
    total_count INTEGER DEFAULT 0,
    inserted    INTEGER DEFAULT 0,
    updated     INTEGER DEFAULT 0,
    status      TEXT DEFAULT 'running'   -- running/done/error
);

-- 清关单号/批次追踪（后续扩展用）
CREATE TABLE IF NOT EXISTS clearance_tracking (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sn              TEXT NOT NULL,              -- 关联订单号
    clearance_no    TEXT DEFAULT '',            -- 清关单号/报关单号
    clearance_date  TEXT DEFAULT '',            -- 清关日期
    clearance_type  TEXT DEFAULT '',            -- 清关类型（个人物品/商业报关）
    status          TEXT DEFAULT 'pending',      -- pending/cleared/held/released
    remark          TEXT DEFAULT '',
    updated_at      TEXT DEFAULT '',
    FOREIGN KEY (sn) REFERENCES heute_orders(sn)
);
CREATE INDEX IF NOT EXISTS idx_ct_sn ON clearance_tracking(sn);

-- 身份证认证结果（ccs.ustarvs.com 离线批量缓存）
CREATE TABLE IF NOT EXISTS idcard_verification (
    id_card_number  TEXT PRIMARY KEY,
    id_card_name    TEXT DEFAULT '',
    is_verified     INTEGER DEFAULT 0,   -- 0=未认证 1=已认证
    front_url       TEXT DEFAULT '',     -- 正面照URL
    reverse_url     TEXT DEFAULT '',     -- 反面照URL
    source          TEXT DEFAULT 'batch', -- batch/realtime/import
    verified_at     TEXT DEFAULT ''
);
"""

# ─── DB 连接 ────────────────────────────────────────────────────────────────

def get_conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA optimize")  # SQLite 自动优化
    return conn

def init_db():
    """初始化数据库（建表），幂等"""
    conn = get_conn()
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    conn.close()

def dict_fetch(rows) -> List[dict]:
    return [dict(r) for r in rows]

# ─── 状态名称映射 ──────────────────────────────────────────────────────────

STATE_NAMES = {0:"已作废",1:"待支付",2:"待入库",3:"国际运输",4:"国内配送",5:"签收",-6:"已撤销"}

def _infer_domestic_type(domestic_no: str) -> str:
    """从国内单号推断快递类型"""
    if not domestic_no:
        return ""
    upper = domestic_no.upper()
    if upper.startswith("JDV") or upper.startswith("JD"):
        return "京东"
    if upper.startswith("SF"):
        return "顺丰"
    return "其他"

# ─── heute_orders CRUD ──────────────────────────────────────────────────

def upsert_orders(orders: List[dict]) -> tuple:
    """批量插入/更新货易达订单，返回 (inserted, updated)"""
    conn = get_conn()
    now = datetime.now().isoformat()
    inserted = 0
    updated = 0

    for o in orders:
        sn = o.get("sn", "")
        if not sn:
            continue

        domestic = o.get("tempLineSN", "") or ""
        created = (o.get("creationTime", "") or "")[:10]
        month = created[:7] if created else ""
        state = o.get("state", 0)
        weight = o.get("weightInStore", 0) or 0

        # 尝试更新，不存在则插入
        cur = conn.execute("SELECT sn FROM heute_orders WHERE sn=?", (sn,))
        exists = cur.fetchone() is not None

        conn.execute("""
            INSERT OR REPLACE INTO heute_orders
            (sn, global_waybill, domestic_no, consignee_name, consignee_id_number,
             state, state_name, weight, line_name, sender_name,
             member_user_name, member_id, platform_sn,
             creation_time, pay_time, put_storage_time, out_storage_time,
             batch_no, warehouse_batch, cer_upload_status,
             domestic_type, month, synced_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            sn,
            o.get("globalWayBillSN", "") or "",
            domestic,
            o.get("consigneeName", "") or "",
            o.get("consigneeIDNumber", "") or "",
            state,
            STATE_NAMES.get(state, f"状态{state}"),
            weight,
            o.get("lineSettingName", "") or "",
            o.get("senderName", "") or "",
            o.get("memberUserName", "") or "",
            o.get("memberId", 0) or 0,
            o.get("platformSN", "") or "",
            o.get("creationTime", "") or "",
            o.get("payTime", "") or "",
            o.get("putStorageTime", "") or ("" if o.get("putStorageTime") is None else ""),
            o.get("outStorageTime", "") or ("" if o.get("outStorageTime") is None else ""),
            o.get("batchNo", "") or "",
            o.get("warehouseBatchName", "") or "",
            o.get("sfgj_cer_upload_status", 0) or 0,
            _infer_domestic_type(domestic),
            month,
            now,
        ))

        if exists:
            updated += 1
        else:
            inserted += 1

    conn.commit()
    conn.close()
    return (inserted, updated)


# ─── 查询 ─────────────────────────────────────────────────────────────────

def get_orders(month: str = None, sender: str = None,
               state: int = None, cer_status: int = None,
               limit: int = 200, offset: int = 0,
               domestic_type: str = None,
               search: str = None) -> List[dict]:
    """多条件查询订单，支持搜索+分页

    新增:
    - search: 模糊搜索 收件人姓名/身份证号/国内单号/国际单号/订单号/平台单号
    - 返回时同时返回 total 总数
    """
    conn = get_conn()
    conditions = []
    params = []

    if month and month != "all":
        conditions.append("month=?")
        params.append(month)
    if sender:
        conditions.append("sender_name=?")
        params.append(sender)
    if state is not None:
        conditions.append("state=?")
        params.append(state)
    if cer_status is not None:
        conditions.append("cer_upload_status=?")
        params.append(cer_status)
    if domestic_type:
        conditions.append("domestic_type=?")
        params.append(domestic_type)
    if search:
        keyword = f"%{search.strip()}%"
        conditions.append("""(
            consignee_name LIKE ? OR consignee_id_number LIKE ?
            OR domestic_no LIKE ? OR global_waybill LIKE ?
            OR sn LIKE ? OR platform_sn LIKE ?
        )""")
        params.extend([keyword] * 6)

    where = " AND ".join(conditions) if conditions else "1=1"

    # 先查总数
    total = conn.execute(
        f"SELECT COUNT(*) FROM heute_orders WHERE {where}", params
    ).fetchone()[0]

    # 再查数据
    sql = f"SELECT * FROM heute_orders WHERE {where} ORDER BY creation_time DESC LIMIT ? OFFSET ?"
    rows = conn.execute(sql, params + [limit, offset]).fetchall()
    conn.close()
    return {"items": dict_fetch(rows), "total": total}


def get_order_stats(month: str = None, sender: str = None) -> dict:
    """看板统计概览 — 优化版（合并COUNT查询减少DB往返）"""
    conn = get_conn()
    conditions = []
    params = []

    if month and month != "all":
        conditions.append("month=?")
        params.append(month)
    if sender:
        conditions.append("sender_name=?")
        params.append(sender)
    where = " AND ".join(conditions) if conditions else "1=1"

    # 一次聚合查询搞定 总数/有身份证/有清关文件
    agg = conn.execute(f"""
        SELECT
            COUNT(*) as total,
            SUM(CASE WHEN consignee_id_number != '' THEN 1 ELSE 0 END) as has_id,
            SUM(CASE WHEN cer_upload_status = 1 THEN 1 ELSE 0 END) as has_cer
        FROM heute_orders WHERE {where}
    """, params).fetchone()
    total = agg["total"]
    has_id = agg["has_id"] or 0
    has_cer = agg["has_cer"] or 0

    # GROUP BY 查询（各分布规律，无法合并到上面）
    state_rows = conn.execute(f"""
        SELECT state, state_name, COUNT(*) as cnt
        FROM heute_orders WHERE {where}
        GROUP BY state ORDER BY state
    """, params).fetchall()

    line_rows = conn.execute(f"""
        SELECT line_name, COUNT(*) as cnt
        FROM heute_orders WHERE {where}
        GROUP BY line_name ORDER BY cnt DESC
    """, params).fetchall()

    sender_rows = conn.execute(f"""
        SELECT sender_name, COUNT(*) as cnt
        FROM heute_orders WHERE {where}
        GROUP BY sender_name ORDER BY cnt DESC
    """, params).fetchall()

    type_rows = conn.execute(f"""
        SELECT domestic_type, COUNT(*) as cnt
        FROM heute_orders WHERE {where}
        GROUP BY domestic_type ORDER BY cnt DESC
    """, params).fetchall()

    cer_rows = conn.execute(f"""
        SELECT cer_upload_status, COUNT(*) as cnt
        FROM heute_orders WHERE {where}
        GROUP BY cer_upload_status ORDER BY cer_upload_status
    """, params).fetchall()

    month_rows = conn.execute(f"""
        SELECT month, COUNT(*) as cnt
        FROM heute_orders WHERE {where}
        GROUP BY month ORDER BY month DESC
    """, params).fetchall()

    # 身份证认证统计
    v_stats = get_verification_stats(month=month, sender=sender)

    conn.close()

    return {
        "total": total,
        "state_distribution": {r["state_name"]: r["cnt"] for r in state_rows},
        "line_distribution": {r["line_name"]: r["cnt"] for r in line_rows},
        "sender_distribution": {r["sender_name"]: r["cnt"] for r in sender_rows},
        "domestic_type_distribution": {r["domestic_type"]: r["cnt"] for r in type_rows},
        "cer_upload_distribution": {r["cer_upload_status"]: r["cnt"] for r in cer_rows},
        "month_distribution": {r["month"]: r["cnt"] for r in month_rows},
        "has_id_number": has_id,
        "has_cer_upload": has_cer,
        "no_id_number": total - has_id,
        # 身份证认证统计
        "verified_count": v_stats["verified_count"],
        "unverified_count": v_stats["unverified_count"],
        "verification_rate": v_stats["verification_rate"],
    }


def get_months() -> List[str]:
    """获取有数据的月份列表"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT DISTINCT month FROM heute_orders WHERE month != '' ORDER BY month DESC"
    ).fetchall()
    conn.close()
    return [r[0] for r in rows]


def get_senders() -> List[str]:
    """获取所有寄件人列表"""
    conn = get_conn()
    rows = conn.execute(
        "SELECT DISTINCT sender_name FROM heute_orders ORDER BY sender_name"
    ).fetchall()
    conn.close()
    return [r[0] for r in rows if r[0]]


def get_sender_breakdown(month: str = None) -> List[dict]:
    """获取所有寄件人的详细统计（含会员账号、认证率）"""
    conn = get_conn()
    conditions = []
    params = []
    if month and month != "all":
        conditions.append("h.month=?")
        params.append(month)
    where = " AND ".join(conditions) if conditions else "1=1"

    rows = conn.execute(f"""
        SELECT
            h.sender_name,
            GROUP_CONCAT(DISTINCT h.member_user_name) as member_accounts,
            COUNT(*) as total,
            SUM(CASE WHEN v.is_verified = 1 THEN 1 ELSE 0 END) as verified_count,
            SUM(CASE WHEN v.is_verified IS NULL OR v.is_verified = 0 THEN 1 ELSE 0 END) as unverified_count,
            COUNT(DISTINCT h.consignee_id_number) as unique_ids
        FROM heute_orders h
        LEFT JOIN idcard_verification v ON h.consignee_id_number = v.id_card_number
        WHERE {where}
        GROUP BY h.sender_name
        ORDER BY total DESC
    """, params).fetchall()

    conn.close()
    result = []
    for r in rows:
        total = r["total"]
        verified = r["verified_count"] or 0
        result.append({
            "sender": r["sender_name"],
            "member_accounts": r["member_accounts"] or "",
            "total": total,
            "verified": verified,
            "unverified": r["unverified_count"] or 0,
            "unique_ids": r["unique_ids"] or 0,
            "verification_rate": round(verified / total * 100, 1) if total > 0 else 0,
        })
    return result


def get_latest_sync() -> Optional[dict]:
    """获取最近一次同步记录"""
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM sync_log ORDER BY id DESC LIMIT 1"
    ).fetchone()
    conn.close()
    return dict(row) if row else None


# ─── 身份证认证 ──────────────────────────────────────────────────────────

def upsert_verification(records: List[dict]):
    """批量插入/更新身份证认证结果"""
    conn = get_conn()
    now = datetime.now().isoformat()
    count = 0
    for r in records:
        id_no = r.get("id_card_number", "")
        if not id_no:
            continue
        conn.execute("""
            INSERT OR REPLACE INTO idcard_verification
            (id_card_number, id_card_name, is_verified,
             front_url, reverse_url, source, verified_at)
            VALUES (?,?,?,?,?,?,?)
        """, (
            id_no,
            r.get("id_card_name", ""),
            1 if r.get("is_verified") else 0,
            r.get("front_url", ""),
            r.get("reverse_url", ""),
            r.get("source", "batch"),
            now,
        ))
        count += 1
    conn.commit()
    conn.close()
    return count


def get_verification(id_card_number: str) -> Optional[dict]:
    """查询单个身份证认证状态"""
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM idcard_verification WHERE id_card_number=?",
        (id_card_number,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_verification_stats(month: str = None, sender: str = None) -> dict:
    """获取身份证认证统计"""
    conn = get_conn()
    # 关联查heute_orders中唯一身份证号的认证状态
    conditions = []
    params = []
    if month and month != "all":
        conditions.append("h.month=?")
        params.append(month)
    if sender:
        conditions.append("h.sender_name=?")
        params.append(sender)
    where = " AND ".join(conditions) if conditions else "1=1"

    # 唯一身份证号总数
    unique = conn.execute(f"""
        SELECT COUNT(DISTINCT h.consignee_id_number)
        FROM heute_orders h WHERE {where} AND h.consignee_id_number != ''
    """, params).fetchone()[0]

    # 已认证
    verified = conn.execute(f"""
        SELECT COUNT(DISTINCT h.consignee_id_number)
        FROM heute_orders h
        JOIN idcard_verification v ON h.consignee_id_number = v.id_card_number
        WHERE {where} AND h.consignee_id_number != '' AND v.is_verified = 1
    """, params).fetchone()[0]

    conn.close()
    return {
        "unique_id_count": unique,
        "verified_count": verified,
        "unverified_count": unique - verified,
        "verification_rate": round(verified / unique * 100, 1) if unique > 0 else 0,
    }


def get_verified_orders(month: str = None, sender: str = None,
                        verified: bool = True, limit: int = 200) -> List[dict]:
    """查询已认证/未认证的订单列表"""
    conn = get_conn()
    conditions = ["h.consignee_id_number != ''"]
    params = []
    if month and month != "all":
        conditions.append("h.month=?")
        params.append(month)
    if sender:
        conditions.append("h.sender_name=?")
        params.append(sender)

    join = "JOIN idcard_verification v ON h.consignee_id_number = v.id_card_number"
    conditions.append("v.is_verified = ?" if verified else "v.is_verified = 0")
    params.append(1 if verified else 0)

    where = " AND ".join(conditions)
    sql = f"""
        SELECT h.*, v.is_verified as id_verified,
               v.front_url, v.reverse_url
        FROM heute_orders h
        {join}
        WHERE {where}
        ORDER BY h.creation_time DESC LIMIT ?
    """
    params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return dict_fetch(rows)


# ─── 真正缺资料（有近期活跃订单的缺认证收件人） ──────────────────────

def get_truly_missing(days: int = 60, limit: int = 200) -> List[dict]:
    """查询有近期（60天内）活跃（非撤销/非作废）订单但缺身份证认证的收件人

    两步查询优化：
      1. 先查出有近期活跃订单的唯一身份证号
      2. 再查这些人的缺认证订单
    """
    conn = get_conn()

    # Step 1: 找出有近期活跃订单的身份证号
    recent_ids = conn.execute("""
        SELECT DISTINCT consignee_id_number
        FROM heute_orders
        WHERE consignee_id_number != ''
          AND consignee_id_number IS NOT NULL
          AND state NOT IN (-6, 0)
          AND creation_time >= date('now', ? || ' days')
    """, (f"-{days}",)).fetchall()

    if not recent_ids:
        conn.close()
        return []

    id_list = [r["consignee_id_number"] for r in recent_ids]
    placeholders = ",".join("?" * len(id_list))

    # Step 2: 查这些人的缺认证订单
    rows = conn.execute(f"""
        SELECT h.*, v.is_verified as id_verified,
               v.front_url, v.reverse_url
        FROM heute_orders h
        LEFT JOIN idcard_verification v ON h.consignee_id_number = v.id_card_number
        WHERE h.consignee_id_number IN ({placeholders})
          AND (v.is_verified IS NULL OR v.is_verified = 0)
        ORDER BY h.creation_time DESC
        LIMIT ?
    """, id_list + [limit]).fetchall()

    conn.close()
    return dict_fetch(rows)


# ─── 批次查询 ──────────────────────────────────────────────────────────

def get_batch_orders(batch_no: str) -> List[dict]:
    """查询某批次的所有订单"""
    conn = get_conn()
    rows = conn.execute("""
        SELECT h.*, v.is_verified as id_verified,
               v.front_url, v.reverse_url
        FROM heute_orders h
        LEFT JOIN idcard_verification v ON h.consignee_id_number = v.id_card_number
        WHERE h.batch_no = ?
        ORDER BY h.creation_time DESC
    """, (batch_no,)).fetchall()
    conn.close()
    return dict_fetch(rows)


def get_batch_stats(batch_no: str) -> dict:
    """获取批次身份证认证统计"""
    orders = get_batch_orders(batch_no)
    total = len(orders)
    verified = sum(1 for o in orders if o.get("id_verified"))
    unverified = total - verified

    # 按寄件人统计
    sender_stats = {}
    for o in orders:
        s = o.get("sender_name", "未知")
        if s not in sender_stats:
            sender_stats[s] = {"total": 0, "verified": 0, "unverified": 0}
        sender_stats[s]["total"] += 1
        if o.get("id_verified"):
            sender_stats[s]["verified"] += 1
        else:
            sender_stats[s]["unverified"] += 1

    for s in sender_stats:
        t = sender_stats[s]["total"]
        v = sender_stats[s]["verified"]
        sender_stats[s]["rate"] = round(v / t * 100, 1) if t > 0 else 0

    return {
        "batch_no": batch_no,
        "total_orders": total,
        "verified_count": verified,
        "unverified_count": unverified,
        "verification_rate": round(verified / total * 100, 1) if total > 0 else 0,
        "sender_stats": sender_stats,
    }


def get_batch_list(limit: int = 50) -> List[dict]:
    """获取所有批次列表（含统计）"""
    conn = get_conn()
    rows = conn.execute("""
        SELECT batch_no, COUNT(*) as total,
               MIN(month) as min_month, MAX(month) as max_month,
               MIN(creation_time) as first_order, MAX(creation_time) as last_order
        FROM heute_orders
        WHERE batch_no != ''
        GROUP BY batch_no
        ORDER BY MAX(creation_time) DESC
        LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return dict_fetch(rows)


# ─── 导出函数 ──────────────────────────────────────────────────────────

def get_missing_csv_data(days: int = 60, limit: int = 2000) -> List[dict]:
    """获取缺资料人员CSV导出数据（含收件人/身份证/国内单号/快递类型/订单号）"""
    missing = get_truly_missing(days=days, limit=limit)
    # 按身份证号去重，合并国内单号
    seen = {}
    for o in missing:
        id_no = o.get("consignee_id_number", "")
        if id_no not in seen:
            seen[id_no] = {
                "consignee_name": o.get("consignee_name", ""),
                "consignee_id_number": id_no,
                "domestic_no": o.get("domestic_no", ""),
                "domestic_type": o.get("domestic_type", ""),
                "sender_name": o.get("sender_name", ""),
                "sn": o.get("sn", ""),
                "line_name": o.get("line_name", ""),
                "creation_time": o.get("creation_time", ""),
            }
        else:
            # 合并国内单号
            dn = o.get("domestic_no", "")
            if dn and dn not in seen[id_no]["domestic_no"]:
                seen[id_no]["domestic_no"] += f", {dn}"
    return list(seen.values())


def get_latest_order_time() -> Optional[str]:
    """获取数据库中最新订单的创建时间（用于增量同步检测）"""
    conn = get_conn()
    row = conn.execute(
        "SELECT MAX(creation_time) as latest FROM heute_orders WHERE creation_time != ''"
    ).fetchone()
    conn.close()
    return row["latest"] if row and row["latest"] else None


def get_order_count_for_period(start_date: str, end_date: str, sender: str = None) -> int:
    """统计某段时间内的订单数（用于增量同步预估）"""
    conn = get_conn()
    params = [start_date, end_date]
    if sender:
        rows = conn.execute(
            "SELECT COUNT(*) as cnt FROM heute_orders WHERE creation_time >= ? AND creation_time <= ? AND sender_name=?",
            params + [sender]
        ).fetchone()
    else:
        rows = conn.execute(
            "SELECT COUNT(*) as cnt FROM heute_orders WHERE creation_time >= ? AND creation_time <= ?",
            params
        ).fetchone()
    conn.close()
    return rows["cnt"] if rows else 0


# ─── 同步日志 ───────────────────────────────────────────────────────────

def start_sync_log(start_date: str, end_date: str) -> int:
    conn = get_conn()
    now = datetime.now().isoformat()
    cur = conn.execute("""
        INSERT INTO sync_log (run_at, start_time, end_time, status)
        VALUES (?, ?, ?, 'running')
    """, (now, start_date, end_date))
    log_id = cur.lastrowid
    conn.commit()
    conn.close()
    return log_id


def finish_sync_log(log_id: int, total: int, inserted: int, updated: int, status: str = "done"):
    conn = get_conn()
    conn.execute("""
        UPDATE sync_log SET total_count=?, inserted=?, updated=?, status=?
        WHERE id=?
    """, (total, inserted, updated, status, log_id))
    conn.commit()
    conn.close()


# ─── 启动初始化 ──────────────────────────────────────────────────────────

init_db()

if __name__ == "__main__":
    print(f"✅ 数据库初始化完成: {DB_PATH}")
    tables = conn = get_conn()
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ).fetchall()
    conn.close()
    for r in rows:
        print(f"   📋 {r['name']}")
