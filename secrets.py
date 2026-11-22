"""集中式密钥读取：环境变量 > .env 文件 > 空字符串

禁止在代码里硬编码凭据。加载顺序：
1. 进程环境变量（Docker env_file / K8s Secret 注入）
2. .env 文件（探测顺序：仓库根 .env → 当前目录 .env → ~/.openclaw/workspace/credentials/jst.env）
"""

from __future__ import annotations

import os
from pathlib import Path

_SEARCH_PATHS = (
    Path(__file__).resolve().parent / ".env",
    Path.cwd() / ".env",
    Path.home() / ".openclaw/workspace/credentials/jst.env",
)

_loaded = False


def load_env_file() -> Path | None:
    global _loaded
    if _loaded:
        return None
    _loaded = True
    for path in _SEARCH_PATHS:
        try:
            if not path.is_file():
                continue
            for raw in path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
            return path
        except OSError:
            continue
    return None


def secret(name: str, default: str = "") -> str:
    """读取密钥；缺失返回 default（默认空串）"""
    load_env_file()
    return os.environ.get(name, "") or default


def require(name: str) -> str:
    value = secret(name)
    if not value:
        raise RuntimeError(
            f"缺少环境变量 {name}：请在 .env（参考 .env.example）或系统环境中设置"
        )
    return value
