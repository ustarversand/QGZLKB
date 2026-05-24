#!/usr/bin/env python3
"""
清关资料看板 — 货易达订单API客户端
===================================
独立实现，不依赖任何其他项目代码。

支持管理后台（Caiwu）账号拉取全量订单（不限定单号类型）。
"""
import json, os, time, ssl, urllib.request, urllib.error
from datetime import datetime
from typing import Optional, List, Dict, Callable

# ─── 常量 ────────────────────────────────────────────────────────────────────

BASE_URL = "https://www.heute-express.com"
API_PREFIX = "/Prod/api/app"

ENDPOINTS = {
    "login":            f"{API_PREFIX}/token/login",
    "admin_order_page": f"{API_PREFIX}/order/page",
}

STATE_NAMES = {
    0: "已作废", 1: "待支付", 2: "待入库",
    3: "国际运输", 4: "国内配送", 5: "签收", -6: "已撤销",
}


class HeuteAPIError(Exception):
    def __init__(self, message, status=None, response=None):
        super().__init__(message)
        self.status = status
        self.response = response


class HeuteAuthError(Exception):
    pass


def _make_headers(token: str) -> Dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
        "Referer": f"{BASE_URL}/members/order-list",
        "Origin": BASE_URL,
    }


class HeuteOrderClient:
    """货易达管理后台 API 客户端 — 拉取全部订单"""

    def __init__(self, token: str = None):
        self.token = token
        self._ctx = ssl.create_default_context()

    # ─── 登录 ──────────────────────────────────────────────────────────────

    @classmethod
    def login(cls, username: str, password: str) -> "HeuteOrderClient":
        url = f"{BASE_URL}{ENDPOINTS['login']}"
        body = json.dumps({"name": username, "password": password}).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Origin": BASE_URL,
            "Referer": f"{BASE_URL}/login",
        }
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        ctx = ssl.create_default_context()
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise HeuteAPIError(f"登录失败 (HTTP {e.code}): {body[:200]}", status=e.code, response=body)
        token = data.get("token")
        if not token:
            raise HeuteAuthError(f"登录返回中未找到 token: {json.dumps(data, ensure_ascii=False)[:200]}")
        return cls(token=token)

    # ─── HTTP ──────────────────────────────────────────────────────────────

    def _post(self, endpoint: str, data: dict) -> dict:
        if not self.token:
            raise HeuteAuthError("未登录，请先调用 login()")
        url = f"{BASE_URL}{endpoint}"
        body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=_make_headers(self.token), method="POST")
        try:
            with urllib.request.urlopen(req, context=self._ctx, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            raise HeuteAPIError(f"HTTP {e.code}: {body[:200]}", status=e.code, response=body)

    # ─── 管理后台订单列表 ─────────────────────────────────────────────

    def get_admin_order_page(self, page: int = 1, page_size: int = 200,
                             time_start: str = None, time_end: str = None) -> dict:
        """管理后台订单分页查询
        支持时间筛选: time_start/time_end (如 '2025-05-23')
        返回: {"totalCount": N, "items": [order, ...]}
        """
        payload = {"pageIndex": page, "pageSize": page_size}
        if time_start:
            payload["creationTimeStart"] = time_start
        if time_end:
            payload["creationTimeEnd"] = time_end
        return self._post(ENDPOINTS["admin_order_page"], payload)

    # ─── 全量拉取（不限定单号类型） ──────────────────────────────────

    def fetch_all_orders(self, start_time: str = None, end_time: str = None,
                         page_size: int = 200, progress_cb: Callable = None) -> List[dict]:
        """分页拉取全部订单（不限单号类型，不限寄件人）"""
        all_orders = []
        page = 1
        total = None
        errors = 0
        max_errors = 10

        while True:
            try:
                data = self.get_admin_order_page(page=page, page_size=page_size,
                                                  time_start=start_time, time_end=end_time)
                items = data.get("items", [])
                if total is None:
                    total = data.get("totalCount", 0)

                all_orders.extend(items)

                if progress_cb:
                    progress_cb(len(all_orders), total or 0, page)

                if len(items) < page_size:
                    break
                page += 1
                errors = 0
                time.sleep(0.3)  # 礼貌间隔

            except Exception as e:
                errors += 1
                if errors >= max_errors:
                    raise RuntimeError(f"连续 {errors} 次错误，停止拉取") from e
                time.sleep(2)

        return all_orders


# ─── 快捷函数 ────────────────────────────────────────────────────────────────

def sync_all_orders(username: str, password: str,
                    start: str, end: str,
                    progress_cb: Callable = None) -> List[dict]:
    """一键同步：登录→拉取全部订单→返回"""
    client = HeuteOrderClient.login(username, password)
    orders = client.fetch_all_orders(start, end, progress_cb=progress_cb)
    return orders


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 2:
        _, user, pwd = sys.argv[:3]
        start = sys.argv[3] if len(sys.argv) > 3 else "2025-05-23"
        end = sys.argv[4] if len(sys.argv) > 4 else "2026-05-23"
        print(f"同步 {user} 全部订单: {start} ~ {end}")
        orders = sync_all_orders(user, pwd, start, end)
        print(f"共 {len(orders)} 条订单")
    else:
        print("用法: python3 heute_api_client.py Caiwu 668899 [开始日期] [结束日期]")
