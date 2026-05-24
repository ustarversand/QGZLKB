#!/usr/bin/env python3
"""
清关看板 — 身份证图片下载服务
=================================
从 image.ccs.ustarvs.com 直接下载已合并好的身份证图片，
按江门/泉州格式重命名打包为 ZIP。

合并图 URL：
  http://image.ccs.ustarvs.com/storage/app/public/uploads/merge/{身份证号}.hc.jpeg?{timestamp}

支持进度回调。
"""
import io, os, zipfile, urllib.request
from typing import Optional, Dict, List, Callable
from concurrent.futures import ThreadPoolExecutor, as_completed

# ─── 配置 ────────────────────────────────────────────────────────────────────

MERGE_IMAGE_BASE = "http://image.ccs.ustarvs.com/storage/app/public/uploads/merge"
MERGE_TIMESTAMP = "1779535799"


def _build_merge_url(id_number: str) -> str:
    return f"{MERGE_IMAGE_BASE}/{id_number}.hc.jpeg?{MERGE_TIMESTAMP}"


def download_image(id_number: str) -> Optional[bytes]:
    url = _build_merge_url(id_number)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Hermes-Customs/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read()
    except Exception:
        return None


def batch_fetch_images(orders: List[dict], max_workers: int = 20,
                       progress_cb: Callable = None) -> Dict[str, bytes]:
    """并发下载合并身份证图片，支持进度回调

    progress_cb(current, total, id_no, status)
      status: 'downloading' | 'ok' | 'fail'
    """
    unique_ids = set()
    for o in orders:
        id_no = o.get("consignee_id_number", "").strip().upper()
        if id_no:
            unique_ids.add(id_no)

    if not unique_ids:
        return {}

    id_list = list(unique_ids)
    total = len(id_list)
    result = {}
    completed = 0

    if progress_cb:
        progress_cb(0, total, "", "start")

    with ThreadPoolExecutor(max_workers=min(max_workers, total)) as pool:
        fut_map = {
            pool.submit(download_image, id_no): id_no
            for id_no in id_list
        }
        for fut in as_completed(fut_map):
            id_no = fut_map[fut]
            try:
                data = fut.result()
                if data:
                    result[id_no] = data
                    if progress_cb:
                        progress_cb(completed + 1, total, id_no, "ok")
                else:
                    if progress_cb:
                        progress_cb(completed + 1, total, id_no, "fail")
            except Exception:
                if progress_cb:
                    progress_cb(completed + 1, total, id_no, "fail")
            completed += 1

    if progress_cb:
        progress_cb(total, total, "", "done")
    return result


def build_export_zip(orders: list, max_workers: int = 20,
                     progress_cb: Callable = None) -> dict:
    """江门格式：ZIP 文件名 = 身份证号.jpeg"""
    return _build_zip(orders, max_workers, progress_cb, format_name="jiangmen")


def build_quanzhou_zip(orders: list, max_workers: int = 20,
                       progress_cb: Callable = None) -> dict:
    """泉州格式：ZIP 文件名 = 快递单号.s.jpeg"""
    return _build_zip(orders, max_workers, progress_cb, format_name="quanzhou")


def _build_zip(orders: list, max_workers: int, progress_cb, format_name: str) -> dict:
    """通用 ZIP 构建"""

    def _wrap_progress(cur, total, id_no, status):
        """把图片下载进度映射为订单写入进度"""
        if status == "start" and progress_cb:
            progress_cb(0, 0, 0, "preparing")
        elif progress_cb:
            # 估算总步骤：下载 + 打包
            progress_cb(cur, total, id_no, f"download:{status}")

    image_map = batch_fetch_images(orders, max_workers=max_workers,
                                   progress_cb=_wrap_progress)

    if progress_cb:
        progress_cb(0, 0, 0, "zipping")

    zip_buf = io.BytesIO()
    errors = []
    success = 0
    missed_ids = set()
    total_orders = len(orders)

    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, o in enumerate(orders):
            id_number = o.get("consignee_id_number", "").strip().upper()
            name = o.get("consignee_name", "").strip()
            sn = o.get("sn", "").strip()

            if not id_number or not name:
                if progress_cb:
                    progress_cb(idx + 1, total_orders, "", "skip")
                continue

            if format_name == "quanzhou" and not sn:
                if progress_cb:
                    progress_cb(idx + 1, total_orders, "", "skip")
                continue

            img_data = image_map.get(id_number)
            if not img_data:
                if id_number not in missed_ids:
                    errors.append(f"{sn}: 无图片 ({name})")
                    missed_ids.add(id_number)
                if progress_cb:
                    progress_cb(idx + 1, total_orders, id_number, "zip:fail")
                continue

            if format_name == "jiangmen":
                zf.writestr(f"{id_number}.jpeg", img_data)
            else:
                # 泉州格式：国内快递单号.s.jpeg
                domestic_no = o.get("domestic_no", "").strip()
                if not domestic_no:
                    if id_number not in missed_ids:
                        errors.append(f"{sn}: 缺国内单号")
                        missed_ids.add(id_number)
                    if progress_cb:
                        progress_cb(idx + 1, total_orders, id_number, "zip:fail")
                    continue
                zf.writestr(f"{domestic_no}.s.jpeg", img_data)

            success += 1

            if progress_cb:
                progress_cb(idx + 1, total_orders, id_number, "zip:ok")

    if progress_cb:
        progress_cb(total_orders, total_orders, "", "complete")

    return {
        "zip_bytes": zip_buf.getvalue(),
        "count": success,
        "errors": errors,
        "not_fetched": len(missed_ids),
    }
