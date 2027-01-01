"""Clash / mihomo 控制器 API 客户端（跨平台）。

macOS 通过 Unix socket（external-controller-unix）访问，Windows 通过本地 TCP
（external-controller，127.0.0.1:9097）访问；密钥从 config.yaml 的 secret 字段读取。
隔离探测实例通过环境变量 CLASH_API_TARGET（"unix:/path" 或 "tcp:host:port"）
与 CLASH_API_SECRET 接管，不依赖 curl。
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import urllib.parse
from pathlib import Path

import clash_guard_compat as compat


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=15):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def parse_config(text):
    """从 config.yaml 顶层字段解析 (unix_socket, tcp_controller, secret)。"""
    unix = tcp = secret = ""
    for raw in text.splitlines():
        if not raw or raw[0].isspace() or raw.lstrip().startswith("#"):
            continue
        key, sep, value = raw.partition(":")
        if not sep:
            continue
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key == "external-controller-unix":
            unix = value
        elif key == "external-controller":
            tcp = value
        elif key == "secret":
            secret = value
    return unix, tcp, secret


def _from_config():
    verge = compat.verge_dir()
    # 优先 config.yaml；极少数版本只把控制器写进运行配置，按顺序兜底。
    for name in ("config.yaml", "clash-verge.yaml"):
        cfg = verge / name
        try:
            text = cfg.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        unix, tcp, secret = parse_config(text)
        if unix and (not compat.IS_WINDOWS or Path(unix).exists()):
            return "unix", unix, secret
        if tcp:
            return "tcp", tcp, secret
        if unix:
            return "unix", unix, secret
    raise RuntimeError("config.yaml 缺少 external-controller / external-controller-unix")


def resolve_target():
    """返回 (kind, address, secret)；优先使用环境变量指定的探测实例。"""
    env_target = os.environ.get("CLASH_API_TARGET")
    if env_target:
        kind, _, addr = env_target.partition(":")
        return kind, addr, os.environ.get("CLASH_API_SECRET", "")
    return _from_config()


def request(method, path, body=None, timeout=15, target_spec=None, raise_for_status=True):
    """发送请求，返回 (status, text)。target_spec 可显式指定 (kind, addr, secret)。"""
    kind, addr, secret = target_spec or resolve_target()
    if kind == "unix":
        conn = UnixHTTPConnection(addr, timeout=timeout)
    elif kind == "tcp":
        host, sep, port = addr.rpartition(":")
        if not sep:
            raise RuntimeError("无效的控制器地址: " + addr)
        host = host.strip("[]") or "127.0.0.1"
        if host in ("0.0.0.0", "::"):
            host = "127.0.0.1"
        conn = http.client.HTTPConnection(host, int(port), timeout=timeout)
    else:
        raise RuntimeError("未知的控制器类型: " + str(kind))
    headers = {}
    if secret:
        headers["Authorization"] = "Bearer " + secret
    payload = None
    if body is not None:
        if isinstance(body, str):
            payload = body.encode("utf-8")
        else:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read().decode("utf-8", errors="replace")
        status = resp.status
    finally:
        conn.close()
    if raise_for_status and status >= 400:
        raise RuntimeError("控制器返回 HTTP %d: %s" % (status, data[:200]))
    return status, data


def text(method, path, body=None, timeout=15):
    return request(method, path, body, timeout)[1]


def json_data(method, path, body=None, timeout=15):
    data = text(method, path, body, timeout)
    return json.loads(data) if data.strip() else None


def version(timeout=3, target_spec=None):
    _, data = request("GET", "/version", timeout=timeout, target_spec=target_spec)
    return str(json.loads(data).get("version", ""))


def version_ok(timeout=3, target_spec=None):
    try:
        return version(timeout, target_spec).startswith("v")
    except Exception:
        return False


def reload_config(path, timeout=20):
    """热重载运行配置；HTTP 非 200/204 抛错。"""
    status, data = request("PUT", "/configs", {"path": str(path)}, timeout=timeout,
                           raise_for_status=False)
    if status not in (200, 204):
        raise RuntimeError("内核重载失败 HTTP %d: %s" % (status, data[:200]))
    return status


def get_proxies(timeout=15):
    payload = json_data("GET", "/proxies", timeout=timeout) or {}
    return payload.get("proxies", {})


def set_selector(name, value, timeout=15):
    quoted = urllib.parse.quote(name, safe="")
    request("PUT", "/proxies/" + quoted, {"name": value}, timeout=timeout)
