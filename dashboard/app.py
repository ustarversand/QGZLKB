#!/usr/bin/env python3
"""
清关资料看板 — FastAPI 后端
=========================
提供 REST API + Vue 3 SPA。
"""
import csv, io, json, os, sys, time
from datetime import datetime
from typing import Optional
from concurrent.futures import ThreadPoolExecutor, as_completed
from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

# 项目根目录
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(BASE_DIR)
sys.path.insert(0, PROJECT_DIR)

from customs_db import (
    init_db, get_order_stats, get_orders, get_months, get_senders,
    get_latest_sync, get_verification, get_verification_stats, get_verified_orders,
    get_batch_stats, get_batch_orders, get_batch_list, get_sender_breakdown,
    get_truly_missing, get_missing_csv_data, get_order_count_for_period,
)

# ─── 初始化 ──────────────────────────────────────────────────────────────────
init_db()

app = FastAPI(title="清关资料看板", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# ─── 登录保护（可选，默认关闭） ────────────────────────────────────────────────

DASHBOARD_PASSWORD = os.environ.get("CC_DASHBOARD_PASSWORD", "")
# 公开路径（不需要认证）
PUBLIC_PATHS = {"/api/auth/login", "/api/auth/check", "/", "/api/docs", "/api/openapi.json"}


@app.post("/api/auth/login")
async def api_auth_login(request: Request):
    """验证密码，返回 token"""
    body = await request.json()
    pwd = body.get("password", "")
    if not DASHBOARD_PASSWORD:
        return {"token": "no-auth", "message": "免认证模式"}
    if pwd == DASHBOARD_PASSWORD:
        return {"token": DASHBOARD_PASSWORD, "message": "登录成功"}
    raise HTTPException(status_code=401, detail="密码错误")


@app.get("/api/auth/check")
def api_auth_check():
    """检查是否配置了密码"""
    return {"auth_required": bool(DASHBOARD_PASSWORD)}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    """API 鉴权中间件"""
    path = request.url.path

    # 公开路径放行
    if path in PUBLIC_PATHS or not path.startswith("/api/"):
        return await call_next(request)

    if not DASHBOARD_PASSWORD:
        # 未设密码，全部放行
        return await call_next(request)

    # 检查 Authorization header
    auth = request.headers.get("authorization", "")
    if auth.replace("Bearer ", "") == DASHBOARD_PASSWORD:
        return await call_next(request)

    # 检查 query param
    token = request.query_params.get("token", "")
    if token == DASHBOARD_PASSWORD:
        return await call_next(request)

    return JSONResponse(status_code=401, content={"detail": "未授权，请先登录"})


# ─── 统计 API ────────────────────────────────────────────────────────────────

DEFAULT_MISSING_DAYS = 60  # 缺资料查询默认天数

@app.get("/api/stats")
def api_stats(month: Optional[str] = Query(None),
              sender: Optional[str] = Query(None),
              missing_days: int = Query(DEFAULT_MISSING_DAYS, ge=1, le=365)):
    """看板统计概览"""
    if month == "all":
        month = None
    stats = get_order_stats(month=month, sender=sender)
    # 真正缺资料人数（可调天数）
    truly_missing = get_truly_missing(days=missing_days, limit=1000)
    seen_ids = set()
    for o in truly_missing:
        seen_ids.add(o.get("consignee_id_number", ""))
    stats["truly_missing_count"] = len(seen_ids)
    stats["missing_days"] = missing_days
    stats["months"] = get_months()
    stats["senders"] = get_senders()
    stats["latest_sync"] = get_latest_sync()
    return stats


# ─── 订单查询 API ──────────────────────────────────────────────────────────

@app.get("/api/orders")
def api_orders(
    month: Optional[str] = Query(None),
    sender: Optional[str] = Query(None),
    state: Optional[int] = Query(None),
    cer_status: Optional[int] = Query(None),
    domestic_type: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(50, le=500),
    offset: int = Query(0),
):
    """订单列表查询，支持搜索+分页（返回total）"""
    if month == "all":
        month = None
    result = get_orders(
        month=month, sender=sender, state=state,
        cer_status=cer_status, domestic_type=domestic_type,
        search=search, limit=limit, offset=offset,
    )
    return {"items": result["items"], "total": result["total"]}


# ─── 清关状态 API（预留扩展） ─────────────────────────────────────────────

@app.get("/api/clearance/summary")
def api_clearance_summary(month: Optional[str] = Query(None),
                           sender: Optional[str] = Query(None)):
    """清关资料概览"""
    if month == "all":
        month = None
    stats = get_order_stats(month=month, sender=sender)
    v_stats = get_verification_stats(month=month, sender=sender)
    return {
        "total": stats["total"],
        "has_cer_upload": stats["has_cer_upload"],
        "no_cer_upload": stats["total"] - stats["has_cer_upload"],
        "has_id_number": stats["has_id_number"],
        "no_id_number": stats["no_id_number"],
        "cer_rate": round(stats["has_cer_upload"] / stats["total"] * 100, 1) if stats["total"] > 0 else 0,
        "id_rate": round(stats["has_id_number"] / stats["total"] * 100, 1) if stats["total"] > 0 else 0,
        # 身份证认证
        "unique_id_count": v_stats["unique_id_count"],
        "verified_count": v_stats["verified_count"],
        "unverified_count": v_stats["unverified_count"],
        "verification_rate": v_stats["verification_rate"],
    }


# ─── 身份证认证 API（实时/离线） ──────────────────────────────────────────

@app.get("/api/idcard/verify")
def api_idcard_verify(name: str = Query(...), id_number: str = Query(...)):
    """实时查询单个身份证认证状态"""
    from idcard_verify import check_ccs
    # 先查本地缓存
    local = get_verification(id_number)
    if local and local.get("is_verified"):
        return {"cached": True, "verified": True,
                "id_card_name": local["id_card_name"],
                "front_url": local["front_url"],
                "reverse_url": local["reverse_url"]}
    # 实时查ccs
    result = check_ccs(name, id_number)
    return {"cached": False, "verified": result.get("exists", False),
            "front_url": result.get("front_url", ""),
            "reverse_url": result.get("reverse_url", "")}


@app.post("/api/idcard/mark-verified")
def api_idcard_mark_verified(name: str = Query(...), id_number: str = Query(...)):
    """物流看板上传成功后调用：查CCS确认 + 更新本地缓存"""
    from idcard_verify import check_ccs
    from customs_db import upsert_verification
    result = check_ccs(name, id_number)
    if result.get("exists"):
        upsert_verification([{
            "id_card_number": id_number.strip().upper(),
            "id_card_name": name,
            "is_verified": True,
            "front_url": result.get("front_url", ""),
            "reverse_url": result.get("reverse_url", ""),
            "source": "dashboard-upload",
        }])
        return {"ok": True, "verified": True, "msg": "已更新认证状态"}
    return {"ok": True, "verified": False, "msg": "CCS尚未确认，可稍后刷新"}

@app.post("/api/idcard/batch-verify")
def api_idcard_batch_verify(
    month: Optional[str] = Query(None),
    sender: Optional[str] = Query(None),
    workers: int = Query(10, le=20),
):
    """全量批量验证：从CCS同步所有未认证身份证到本地库"""
    from idcard_verify import batch_verify
    import time
    t0 = time.time()
    try:
        result = batch_verify(month=month, sender=sender, workers=workers)
        elapsed = round(time.time() - t0, 1)
        return {
            "success": True,
            "total": result["total"],
            "already_verified": result["already_verified"],
            "new_verified": result["new_verified"],
            "total_verified": result["total_verified"],
            "unverified": result["unverified"],
            "errors": result["errors"],
            "elapsed_seconds": elapsed,
            "message": f"验证完成: 新增 {result['new_verified']} 人认证, 剩余 {result['unverified']} 人未认证",
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/idcard/stats")
def api_idcard_stats(month: Optional[str] = Query(None),
                      sender: Optional[str] = Query(None)):
    """身份证认证统计"""
    if month == "all":
        month = None
    return get_verification_stats(month=month, sender=sender)


@app.get("/api/senders")
def api_senders(month: Optional[str] = Query(None)):
    """所有寄件人详细统计（含会员账号、认证率）"""
    if month == "all":
        month = None
    return {"senders": get_sender_breakdown(month=month)}


@app.get("/api/idcard/orders")
def api_idcard_orders(
    verified: bool = Query(True),
    month: Optional[str] = Query(None),
    sender: Optional[str] = Query(None),
    limit: int = Query(200, le=500),
):
    """查询已认证/未认证的订单"""
    if month == "all":
        month = None
    orders = get_verified_orders(month=month, sender=sender,
                                  verified=verified, limit=limit)
    return {"items": orders, "total": len(orders)}


@app.get("/api/missing/recent")
def api_missing_recent(days: int = Query(60, le=365), limit: int = Query(200, le=500)):
    """真正缺资料：有近期活跃订单但缺身份证认证的收件人

    days: 多少天内算近期（默认60天）
    自动过滤掉老订单/已撤销/已作废的收件人
    """
    orders = get_truly_missing(days=days, limit=limit)
    # 按身份证号去重统计
    seen_ids = set()
    deduped = []
    for o in orders:
        id_no = o.get("consignee_id_number", "")
        if id_no not in seen_ids:
            seen_ids.add(id_no)
            deduped.append(o)
    return {
        "items": deduped,
        "total_orders": len(orders),
        "total_people": len(deduped),
    }


# ─── 批次查询 API ────────────────────────────────────────────────────────

@app.get("/api/batch/")
def api_batch_list(limit: int = Query(50, le=200)):
    """批次列表"""
    return {"batches": get_batch_list(limit=limit)}


@app.get("/api/batch/{batch_no}")
def api_batch_detail(batch_no: str):
    """批次详情（含认证状态）"""
    stats = get_batch_stats(batch_no)
    if stats["total_orders"] == 0:
        return {"error": f"批次 {batch_no} 不存在"}, 404
    orders = get_batch_orders(batch_no)
    # 未认证订单放前面
    orders.sort(key=lambda o: (o.get("id_verified") or 0, o.get("creation_time", "") or ""))
    stats["orders"] = orders
    return stats


# ─── 清关资料导出 ────────────────────────────────────────────────────────

# ─── 导出进度追踪 ─────────────────────────────────────────────────────────

# 内存进度表: {batch_no: {current, total, msg, status}}
EXPORT_PROGRESS: dict = {}
EXPORT_LOCK = {}  # 防止重复导出


@app.get("/api/batch/{batch_no}/export/progress")
def api_batch_export_progress(batch_no: str):
    """轮询导出进度"""
    p = EXPORT_PROGRESS.get(batch_no)
    if not p:
        return {"status": "unknown", "current": 0, "total": 0}
    return p


def _update_progress(batch_no: str, current: int, total: int, msg: str, status: str = "running"):
    EXPORT_PROGRESS[batch_no] = {"current": current, "total": total, "msg": msg, "status": status}


@app.get("/api/batch/{batch_no}/export")
def api_batch_export(batch_no: str, format: str = Query("jiangmen")):
    """导出批次身份证图片ZIP（带真实进度）"""
    if format not in ("jiangmen", "quanzhou"):
        return JSONResponse({"error": "format 必须为 jiangmen 或 quanzhou"}, 400)

    if EXPORT_LOCK.get(batch_no):
        return JSONResponse({"error": f"批次 {batch_no} 正在导出中，请稍候"}, 409)
    EXPORT_LOCK[batch_no] = True

    try:
        from dashboard.img_service import build_export_zip, build_quanzhou_zip

        orders = get_batch_orders(batch_no)
        if not orders:
            return JSONResponse({"error": f"批次 {batch_no} 不存在或无订单"}, 404)

        valid = [o for o in orders if o.get("consignee_id_number") and o.get("id_verified")]
        if not valid:
            return JSONResponse({"error": "批次中无已认证身份证的订单"}, 400)

        builder = build_export_zip if format == "jiangmen" else build_quanzhou_zip

        def _progress_cb(cur, total, id_no, status):
            msg = f"下载图片 {cur}/{total}" if status.startswith("download") else \
                  f"打包中 {cur}/{total}" if status == "zip:ok" else \
                  f"下载中 {cur}/{total}" if cur > 0 else "准备中"
            _update_progress(batch_no, cur, total, msg)

        result = builder(valid, max_workers=20, progress_cb=_progress_cb)

        if result["count"] == 0:
            errs = result.get("errors", [])
            msg = errs[0] if errs else "所有图片下载失败"
            _update_progress(batch_no, 0, 0, msg, "error")
            return JSONResponse({"error": msg}, 500)

        filename = f"{batch_no}-{'jiangmen' if format == 'jiangmen' else 'quanzhou'}.zip"
        _update_progress(batch_no, result["count"], result["count"], "导出完成", "done")
        return StreamingResponse(
            iter([result["zip_bytes"]]),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    finally:
        EXPORT_LOCK.pop(batch_no, None)


@app.get("/api/batch/{batch_no}/refresh")
def api_batch_refresh(batch_no: str):
    """刷新批次认证状态（并行版）"""
    from idcard_verify import check_ccs
    from customs_db import upsert_verification

    orders = get_batch_orders(batch_no)
    if not orders:
        return {"error": f"批次 {batch_no} 不存在"}, 404

    # 找出本批次未认证的唯一身份证号
    seen = {}
    for o in orders:
        id_no = o.get("consignee_id_number", "").strip().upper()
        name = o.get("consignee_name", "").strip()
        verified = o.get("id_verified")
        if id_no and name and not verified:
            if id_no not in seen:
                seen[id_no] = {"name": name, "id_number": id_no}

    if not seen:
        return {"message": "本批次全部已认证，无需刷新", "checked": 0, "newly_verified": 0}

    # 并行查询 CCS（10线程）
    to_check = list(seen.items())
    results = []
    new_verified = 0
    t_start = time.time()

    with ThreadPoolExecutor(max_workers=10) as pool:
        fut_map = {
            pool.submit(check_ccs, info["name"], id_no): (id_no, info)
            for id_no, info in to_check
        }
        for fut in as_completed(fut_map):
            id_no, info = fut_map[fut]
            try:
                result = fut.result()
                if result.get("exists"):
                    upsert_verification([{
                        "id_card_number": id_no,
                        "id_card_name": info["name"],
                        "is_verified": True,
                        "front_url": result.get("front_url", ""),
                        "reverse_url": result.get("reverse_url", ""),
                        "source": "batch_refresh",
                    }])
                    new_verified += 1
                    results.append({"id_number": id_no, "name": info["name"], "status": "verified"})
                else:
                    err = result.get("error", "")
                    results.append({"id_number": id_no, "name": info["name"], "status": "unverified", "error": err})
            except Exception as e:
                results.append({"id_number": id_no, "name": info["name"], "status": "error", "error": str(e)})

    elapsed = round(time.time() - t_start, 1)
    return {
        "batch_no": batch_no,
        "checked": len(seen),
        "newly_verified": new_verified,
        "results": results,
        "elapsed_seconds": elapsed,
        "message": f"检查{len(seen)}人（{elapsed}秒），{new_verified}人新认证" if new_verified else f"暂无新认证（{elapsed}秒）",
    }


# ─── CSV 导出 ──────────────────────────────────────────────────────────

@app.get("/api/missing/export/csv")
def api_missing_export_csv(days: int = Query(60, le=365), limit: int = Query(2000, le=10000)):
    """导出缺资料人员CSV"""
    rows = get_missing_csv_data(days=days, limit=limit)
    if not rows:
        return JSONResponse({"error": "暂无缺资料人员"}, 400)

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=[
        "consignee_name", "consignee_id_number", "domestic_no",
        "domestic_type", "sender_name", "sn", "line_name", "creation_time",
    ])
    writer.writeheader()
    writer.writerows(rows)

    # BOM for Excel UTF-8 compat
    content = "\ufeff" + output.getvalue()
    return StreamingResponse(
        iter([content.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=missing-clearance-{datetime.now().strftime('%Y%m%d')}.csv",
        },
    )


@app.get("/api/orders/export/csv")
def api_orders_export_csv(
    month: Optional[str] = Query(None),
    sender: Optional[str] = Query(None),
    state: Optional[int] = Query(None),
    cer_status: Optional[int] = Query(None),
    domestic_type: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    sn_filter: Optional[str] = Query(None),
    limit: int = Query(5000, le=50000),
):
    """导出订单搜索结果CSV（支持sn_filter逗号分隔）"""
    if month == "all":
        month = None
    if sn_filter:
        # 按具体SN列表导出
        from customs_db import get_conn
        conn = get_conn()
        ids = [s.strip() for s in sn_filter.split(",") if s.strip()]
        placeholders = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT * FROM heute_orders WHERE sn IN ({placeholders}) ORDER BY creation_time DESC",
            ids
        ).fetchall()
        conn.close()
        from customs_db import dict_fetch
        rows = dict_fetch(rows)
    else:
        result = get_orders(
            month=month, sender=sender, state=state,
            cer_status=cer_status, domestic_type=domestic_type,
            search=search, limit=limit, offset=0,
        )
        rows = result["items"]
    if not rows:
        return JSONResponse({"error": "暂无匹配订单"}, 400)

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=[
        "sn", "creation_time", "consignee_name", "consignee_id_number",
        "domestic_no", "domestic_type", "line_name", "state_name",
        "sender_name", "global_waybill", "platform_sn", "batch_no",
        "cer_upload_status", "weight",
    ])
    writer.writeheader()
    for r in rows:
        writer.writerow({k: r.get(k, "") for k in writer.fieldnames})

    content = "\ufeff" + output.getvalue()
    return StreamingResponse(
        iter([content.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=orders-export-{datetime.now().strftime('%Y%m%d')}.csv",
        },
    )


@app.get("/api/batch/{batch_no}/export/csv")
def api_batch_export_csv(batch_no: str):
    """导出批次统计CSV"""
    from customs_db import get_batch_stats, get_batch_orders
    stats = get_batch_stats(batch_no)
    if stats["total_orders"] == 0:
        return JSONResponse({"error": f"批次 {batch_no} 不存在"}, 404)

    orders = get_batch_orders(batch_no)
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=[
        "sn", "consignee_name", "consignee_id_number", "domestic_no",
        "domestic_type", "line_name", "sender_name", "state_name",
        "id_verified", "cer_upload_status", "creation_time",
    ])
    writer.writeheader()
    for o in orders:
        row = {k: o.get(k, "") for k in writer.fieldnames}
        row["id_verified"] = "已认证" if o.get("id_verified") else "未认证"
        row["cer_upload_status"] = "已上传" if o.get("cer_upload_status") else "缺"
        writer.writerow(row)

    content = "\ufeff" + output.getvalue()
    return StreamingResponse(
        iter([content.encode("utf-8")]),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename={batch_no}-export-{datetime.now().strftime('%Y%m%d')}.csv",
        },
    )


# ─── 同步状态 ──────────────────────────────────────────────────────────────

@app.get("/api/sync-status")
def api_sync_status():
    """同步状态"""
    sync = get_latest_sync()
    if not sync:
        return {"status": "never", "message": "尚未同步"}, 200
    return sync


# ─── 前端页面 ───────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
def index():
    html_path = os.path.join(BASE_DIR, "templates", "index.html")
    if not os.path.exists(html_path):
        return HTMLResponse("<h1>模板不存在</h1>", status_code=404)
    with open(html_path, "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


# ─── 启动 ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("CC_DASHBOARD_PORT", "8895"))
    print(f"🚀 清关资料看板启动: http://0.0.0.0:{port}")
    uvicorn.run(app, host="0.0.0.0", port=port)
