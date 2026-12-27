"""Browser binary discovery helpers for browser_backend."""

from __future__ import annotations

import glob
import importlib
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Dict, Optional

_CANDIDATES: Dict[str, list] = {
    "darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    ],
    "linux": [
        "google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
        "chrome", "microsoft-edge", "brave-browser", "google-chrome-beta",
        "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
        "/usr/bin/microsoft-edge", "/snap/bin/chromium",
    ],
    "windows": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
}



def _bb():
    import sys as _sys
    return _sys.modules.get("collectors.browser_backend")

def _which(cmd):
    bb = _bb()
    if bb is not None and hasattr(bb, "shutil"):
        return bb.shutil.which(cmd)
    return shutil.which(cmd)

def _exists(path):
    bb = _bb()
    if bb is not None and hasattr(bb, "os"):
        return bb.os.path.exists(path)
    return os.path.exists(path)

def _access(path, mode):
    bb = _bb()
    if bb is not None and hasattr(bb, "os"):
        return bb.os.access(path, mode)
    return os.access(path, mode)

def _isdir(path):
    bb = _bb()
    if bb is not None and hasattr(bb, "os"):
        return bb.os.path.isdir(path)
    return os.path.isdir(path)

def _platform_key() -> str:
    bb = _bb()
    if bb is not None and hasattr(bb, "_platform_key") and bb._platform_key is not _platform_key:
        return bb._platform_key()
    sysname = getattr(os, "uname", lambda: None)()
    if sysname is not None:
        s = sysname.sysname if hasattr(sysname, "sysname") else str(sysname)
    else:
        s = os.name
    s = str(s).lower()
    if s.startswith("darwin") or s == "macos":
        return "darwin"
    if "win" in s:
        return "windows"
    return "linux"


_PLAYWRIGHT_EXECUTABLE_PATTERNS: Dict[str, tuple[str, ...]] = {
    "darwin": (
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        "chromium_headless_shell-*/chrome-headless-shell-mac*/chrome-headless-shell",
    ),
    "linux": (
        "chromium-*/chrome-linux*/chrome",
        "chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell",
    ),
    "windows": (
        "chromium-*/chrome-win*/chrome.exe",
        "chromium_headless_shell-*/chrome-headless-shell-win*/chrome-headless-shell.exe",
    ),
}


def _playwright_browser_roots(platform: str) -> list[str]:
    """Return bounded cache roots without starting Playwright or installing tools."""
    configured = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if configured and configured != "0":
        return [os.path.abspath(os.path.expanduser(configured))]

    roots: list[str] = []
    if platform == "darwin":
        roots.append(os.path.expanduser("~/Library/Caches/ms-playwright"))
    elif platform == "windows":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            roots.append(os.path.join(local_app_data, "ms-playwright"))
    else:
        roots.append(os.path.expanduser("~/.cache/ms-playwright"))

    if configured == "0":
        try:
            spec = importlib.util.find_spec("playwright")
        except (ImportError, ValueError):
            spec = None
        if spec is not None and spec.origin:
            package_dir = os.path.dirname(os.path.abspath(spec.origin))
            roots.append(
                os.path.join(package_dir, "driver", "package", ".local-browsers")
            )
    return roots


def _find_playwright_browsers(platform: str) -> list[str]:
    """Find every already-provisioned Playwright Chromium executable."""
    found: list[str] = []
    patterns = _PLAYWRIGHT_EXECUTABLE_PATTERNS.get(platform, ())
    for root in _playwright_browser_roots(platform):
        for pattern in patterns:
            for candidate in sorted(
                glob.glob(os.path.join(root, pattern)), reverse=True
            ):
                if not os.path.isfile(candidate):
                    continue
                if platform != "windows" and not _access(candidate, os.X_OK):
                    continue
                if candidate not in found:
                    found.append(candidate)
    return found


def find_browsers(explicit: Optional[str] = None) -> list[str]:
    """Return usable browser candidates in stable preference order.

    An explicit constructor argument or environment override is authoritative.
    Automatic discovery returns every system candidate followed by every
    already-provisioned Playwright candidate so startup can fail over without
    installing software or touching a user's browser profile.
    """
    if explicit:
        return [explicit]
    env = os.environ.get("BROWSER_BIN") or os.environ.get("CHROME_BIN")
    if env:
        return [env]
    bb = _bb()
    candidates_map = bb._CANDIDATES if (bb is not None and hasattr(bb, "_CANDIDATES")) else _CANDIDATES
    find_pw = bb._find_playwright_browsers if (bb is not None and hasattr(bb, "_find_playwright_browsers") and bb._find_playwright_browsers is not _find_playwright_browsers) else _find_playwright_browsers
    platform = _platform_key()
    found: list[str] = []
    for candidate in candidates_map.get(platform, []):
        resolved = None
        if "/" in candidate or "\\" in candidate:
            if _exists(candidate):
                resolved = candidate
        else:
            resolved = _which(candidate)
        if resolved and resolved not in found:
            found.append(resolved)
    for candidate in find_pw(platform):
        if candidate not in found:
            found.append(candidate)
    return found


def find_browser(explicit: Optional[str] = None) -> Optional[str]:
    """探测可用的浏览器二进制路径。

    - 优先使用 explicit 显式路径；
    - 其次读取 BROWSER_BIN / CHROME_BIN 环境变量；
    - 再按当前平台候选列表（绝对路径用 os.path.exists，命令名用 shutil.which）探测；
    - 最后复用已安装的 Playwright Chromium 缓存，不启动 Playwright、不安装浏览器。
    全部失败返回 None（由调用方决定如何上报，不在此处静默兜底到本机特定路径）。
    """
    candidates = find_browsers(explicit)
    return candidates[0] if candidates else None


def _free_port() -> int:
    """向 OS 借一个当前空闲的 TCP 端口（存在极小竞态，部署场景可接受）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()
