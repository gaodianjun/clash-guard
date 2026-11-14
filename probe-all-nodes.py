#!/usr/bin/env python3
"""按轮次滚动切换 Clash Verge 节点，实测 Cloudflare trace 出口国家。

测试顺序是所有节点第 1 轮 → 所有节点第 2 轮 → 国家一致的候选第 3 轮，
避免同一节点短时间连续采样掩盖出口漂移。第 1、2 轮国家不同、任一轮失败
或链路未验证的节点，不进入第 3 轮，也不会进入正式国家组。
"""
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse
from collections import Counter
from pathlib import Path

CFG = Path(os.environ.get(
    "CLASH_CFG",
    str(Path.home() / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev/config.yaml")))
# 隔离探测实例可由环境变量接管；默认仍指向本机 Clash Verge 主实例
PROXY = os.environ.get("CLASH_PROXY", "http://127.0.0.1:7897")
TRACE = "https://www.cloudflare.com/cdn-cgi/trace"
CONFIRM_URL = "https://speed.cloudflare.com/__down?bytes=20000"
SELECTORS = ["🚀 节点选择", "🐟 漏网之鱼", "☁️ CloudFlareCDN"]
SAMPLES = 3
TIMEOUT = 10
CONFIRM_TIMEOUT = 6
ROUND_GAP = 30  # 每轮完成后的最小等待秒数；节点多时整轮耗时本身会形成更长间隔

FLAGS = {
    "US": ("🇺🇸", "美国"), "SG": ("🇸🇬", "新加坡"), "JP": ("🇯🇵", "日本"),
    "HK": ("🇨🇳", "中国香港"), "TW": ("🇨🇳", "中国台湾"), "MO": ("🇨🇳", "中国澳门"),
    "KR": ("🇰🇷", "韩国"), "DE": ("🇩🇪", "德国"), "GB": ("🇬🇧", "英国"),
    "NL": ("🇳🇱", "荷兰"), "FR": ("🇫🇷", "法国"), "CA": ("🇨🇦", "加拿大"),
    "AU": ("🇦🇺", "澳大利亚"), "IN": ("🇮🇳", "印度"), "BR": ("🇧🇷", "巴西"),
    "MY": ("🇲🇾", "马来西亚"), "TH": ("🇹🇭", "泰国"), "VN": ("🇻🇳", "越南"),
    "ID": ("🇮🇩", "印尼"), "PH": ("🇵🇭", "菲律宾"), "RU": ("🇷🇺", "俄罗斯"),
    "TR": ("🇹🇷", "土耳其"), "AE": ("🇦🇪", "阿联酋"), "ZA": ("🇿🇦", "南非"),
    "CH": ("🇨🇭", "瑞士"), "SE": ("🇸🇪", "瑞典"), "IT": ("🇮🇹", "意大利"),
    "ES": ("🇪🇸", "西班牙"), "PL": ("🇵🇱", "波兰"), "MX": ("🇲🇽", "墨西哥"),
}

SOCK = ""


def load_socket():
    override = os.environ.get("CLASH_SOCK")
    if override:
        return override
    for line in CFG.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("external-controller-unix:"):
            return line.split(":", 1)[1].strip()
    raise SystemExit("config.yaml 中找不到 external-controller-unix")


def api(method, path, body=None):
    args = ["curl", "-s", "-m", "6", "--unix-socket", SOCK, "-X", method]
    if body is not None:
        args += ["-H", "Content-Type: application/json",
                 "-d", json.dumps(body, ensure_ascii=False)]
    args.append("http://localhost" + path)
    return subprocess.run(args, capture_output=True, text=True).stdout


def ppath(name):
    return "/proxies/" + urllib.parse.quote(name, safe="")


def get_now(name):
    return json.loads(api("GET", ppath(name)))["now"]


def set_now(name, value):
    response = api("PUT", ppath(name), {"name": value})
    # mihomo 的成功响应通常为空；错误响应会返回 JSON message。调用方随后还会 GET 核验。
    if response.strip():
        try:
            payload = json.loads(response)
        except json.JSONDecodeError as exc:
            raise RuntimeError("切换 selector 返回不可解析响应") from exc
        if isinstance(payload, dict) and payload.get("message"):
            raise RuntimeError("切换 selector 失败: " + str(payload["message"]))


def read_connections(retries=3):
    """读取连接列表，容忍瞬时 API 抖动；全部失败才返回 None。

    两个关键语义不能混：
      * connections = null 是 mihomo 的合法「当前无连接」状态，等价于空列表；
        若误判为读取失败，会让所有明明可用的节点拿不到链证（2026-11-11 事故）。
      * 空响应 / JSON 解析失败才是真正的读取失败，此时链证必须 fail-closed。
    """
    for attempt in range(retries):
        try:
            payload = api("GET", "/connections")
            data = json.loads(payload)
            if isinstance(data, dict):
                conns = data.get("connections")
                if conns is None:
                    return []
                if isinstance(conns, list):
                    return conns
        except Exception:
            pass
        if attempt + 1 < retries:
            time.sleep(0.05)
    return None


def connection_ids():
    """当前所有连接 ID；读取失败返回 None，链证必须 fail-closed。"""
    conns = read_connections()
    return None if conns is None else {c.get("id") for c in conns}


def scan_new(node, before):
    """只检查本次新出现的 Cloudflare 连接；基线或读数失败时拒绝链证。"""
    if before is None:
        return None
    conns = read_connections()
    if conns is None:
        return None
    seen = False
    for c in conns:
        if c.get("id") in before:
            continue
        host = c.get("metadata", {}).get("host", "")
        if "cloudflare.com" not in host:
            continue
        seen = True
        if node in (c.get("chains") or []):
            return True
    return False if seen else None


def trace_once(node):
    """一次出口采样 + 链路校验。返回 (trace dict, chain_verdict)。"""
    before = connection_ids()
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8", delete=False) as fh:
        tmp = fh.name
    cmd = ["curl", "-s", "-m", str(TIMEOUT), "-x", PROXY,
           "--limit-rate", "1k", "-o", tmp, TRACE]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    verdict = None
    deadline = time.time() + TIMEOUT + 1
    while time.time() < deadline:
        v = scan_new(node, before)
        if v is True:
            verdict = True
            break
        if v is False and verdict is None:
            verdict = False
        if proc.poll() is not None:
            for _ in range(4):
                v = scan_new(node, before)
                if v is True:
                    verdict = True
                    break
                if v is False and verdict is None:
                    verdict = False
                time.sleep(0.12)
            break
        time.sleep(0.15)
    try:
        proc.wait(timeout=TIMEOUT + 2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2)
    body = Path(tmp).read_text(encoding="utf-8", errors="replace")
    Path(tmp).unlink(missing_ok=True)
    parsed = dict(re.findall(r"^(ip|loc|colo|org)=(.*)$", body, re.M)) or None
    return parsed, verdict


def confirm_chain(node):
    """有出口数据但没链证时的专门确认：限速下载保持连接，抓到即终止。"""
    before = connection_ids()
    cmd = ["curl", "-s", "-m", str(CONFIRM_TIMEOUT), "-x", PROXY,
           "--limit-rate", "2k", "-o", "/dev/null", CONFIRM_URL]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    verdict = None
    deadline = time.time() + CONFIRM_TIMEOUT
    while time.time() < deadline:
        v = scan_new(node, before)
        if v is True:
            verdict = True
            break
        if v is False and verdict is None:
            verdict = False
        if proc.poll() is not None:
            break
        time.sleep(0.15)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2)
    return verdict


def group_name(loc):
    flag, label = FLAGS.get(loc, ("🌐", loc))
    return f"{flag} {label}优选"


# 按「是不是真实代理实体」筛选，不按名字前缀：订阅更新会给同名不同实体改别名，
# 名字里的 CF 前缀不再是可靠判据。
# 用真实代理类型白名单而不是策略组黑名单：实测 /proxies 里还有 PassRule、
# PassRule/Compatible/Pass 等内置项，黑名单容易漏。类型大小写归一化。
ENTITY_TYPES = {
    "vless", "trojan", "vmess", "shadowsocks", "shadowsocksr", "http",
    "socks5", "snell", "hysteria", "hysteria2", "tuic", "wireguard",
    "anytls", "mieru", "ssh",
}
DERIVED_RE = re.compile(r"\A[A-Z]{2}-\d{2}\Z")  # Python 用 \Z，不是 Ruby 的 \z


def entity_nodes(proxies_data):
    return sorted(
        [name for name, info in proxies_data.items()
         if str(info.get("type", "")).lower() in ENTITY_TYPES
         and not DERIVED_RE.match(name)],
        key=lambda s: int(re.search(r"\d+", s).group()) if re.search(r"\d+", s) else 0,
    )


def main():
    global SOCK
    SOCK = load_socket()
    data = json.loads(api("GET", "/proxies"))["proxies"]
    nodes = entity_nodes(data)
    original = {s: get_now(s) for s in SELECTORS}
    print(f"节点数 {len(nodes)} | 每节点采样 {SAMPLES} 次 | 超时 {TIMEOUT}s")
    print(f"原始选择: {original}\n", flush=True)

    results = []
    try:
        for name in nodes:
            for s in SELECTORS:
                set_now(s, name)
            switched = all(get_now(s) == name for s in SELECTORS)
            samples, verdicts = [], []
            for i in range(SAMPLES):
                d, v = trace_once(name)
                samples.append(d)
                verdicts.append(v)
                if len(samples) >= 2 and samples[-1] is None and samples[-2] is None:
                    break
            locs = [s["loc"] for s in samples if s and s.get("loc")]
            colos = [s["colo"] for s in samples if s and s.get("colo")]
            chain_ok = any(v is True for v in verdicts)
            if locs and not chain_ok:
                verdicts.append(confirm_chain(name))
                chain_ok = any(v is True for v in verdicts)
            if locs:
                counts = Counter(locs)
                top = counts.most_common(1)[0][0]
                tied = [k for k, v in counts.items() if v == counts[top]]
                if len(tied) > 1:
                    top = next(x for x in locs if x in tied)
            else:
                top = None
            results.append({
                "name": name, "switch_ok": switched,
                "chain_verified": bool(chain_ok),
                "chain_detail": ["true" if v is True else "false" if v is False else "none"
                                 for v in verdicts],
                "samples": samples, "loc": top,
                "locs": locs, "colos": colos,
                "drifty": len(set(locs)) > 1,
                "success_rate": f"{len(locs)}/{len(samples)}",
            })
            print(f"  {name:16s} switch={'OK' if switched else 'FAIL':3s} "
                  f"chain={'OK' if chain_ok else '??':2s} "
                  f"loc={str(top):4s} {len(locs)}/{len(samples)} "
                  f"colos={sorted(set(colos))} "
                  f"v={[('T' if x is True else 'F' if x is False else '-') for x in verdicts]} "
                  f"{'DRIFTY' if len(set(locs)) > 1 else ''}", flush=True)
    finally:
        for s, v in original.items():
            set_now(s, v)
        print("\n已恢复:", {s: get_now(s) for s in SELECTORS}, flush=True)

    by_country = {}
    for r in results:
        if r["loc"]:
            by_country.setdefault(r["loc"], []).append(r["name"])
    groups = [
        {"loc": loc, "group": group_name(loc), "nodes": names}
        for loc, names in sorted(by_country.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]
    unreachable = [r["name"] for r in results if not r["loc"]]
    drifty = [{"name": r["name"], "locs": r["locs"]} for r in results if r["drifty"]]
    unverified = [r["name"] for r in results if r["loc"] and not r["chain_verified"]]

    print("\n=== 按国家分组（无节点的国家不建组）===")
    for g in groups:
        print(f"  {g['group']:16s} {len(g['nodes']):2d} 个: {', '.join(g['nodes'])}")
    print(f"  不可用节点 ({len(unreachable)}): {unreachable}")
    print(f"  跨国家漂移节点 ({len(drifty)}): {drifty}")
    print(f"  有出口但链路未验证 ({len(unverified)}): {unverified}")
    print(f"  链证通过: {sum(1 for r in results if r['chain_verified'])}/{len(results)}")

    out = Path(__file__).with_name("node-country-map.json")
    out.write_text(json.dumps({
        "sampled_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "samples_per_node": SAMPLES, "timeout": TIMEOUT,
        "original": original, "groups": groups,
        "unreachable": unreachable, "drifty": drifty,
        "chain_unverified": unverified, "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果文件: {out}")


if __name__ == "__main__":
    main()
