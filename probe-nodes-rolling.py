#!/usr/bin/env python3
"""Clash 节点滚动出口探测。

第一轮探测全部节点，第二轮只复核第一轮通过的节点。
两轮都确认连接经过目标节点且出口国家一致，才会归入该国家。
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import re
import subprocess
import time
from urllib.parse import urlencode
from pathlib import Path

import clash_guard_compat as compat

W = Path(__file__).resolve().parent
BASE_PATH = W / "probe-all-nodes.py"
SPEC = importlib.util.spec_from_file_location("probe_base", BASE_PATH)
base = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(base)

IDENTITY_PATH = W / "node-identity.py"
IDENTITY_SPEC = importlib.util.spec_from_file_location("node_identity", IDENTITY_PATH)
identity = importlib.util.module_from_spec(IDENTITY_SPEC)
IDENTITY_SPEC.loader.exec_module(identity)

ROUNDS = 2
ROUND_GAP = 8
OUT = W / "node-country-map.json"

# 实体节点筛选统一由 probe-all-nodes.py::entity_nodes 提供：
# 按真实代理 type 白名单判断，不按名字前缀（订阅更新会给同名不同实体改别名）。


def sample_node(name):
    for selector in base.SELECTORS:
        base.set_now(selector, name)
    switched = all(base.get_now(selector) == name for selector in base.SELECTORS)
    sample, verdict = base.trace_once(name)
    if sample and verdict is not True:
        confirmed = base.confirm_chain(name)
        if confirmed is True:
            verdict = True
    return switched, sample, verdict


def delay_ms(name):
    query = urlencode({"url": "https://www.gstatic.com/generate_204",
                       "timeout": 5000, "expected": 204})
    try:
        reading = json.loads(base.api("GET", base.ppath(name) + "/delay?" + query))
        delay = reading.get("delay")
        return delay if type(delay) is int and delay > 0 else None
    except (ValueError, AttributeError):
        return None


def main():
    compat.setup_console()
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    data = json.loads(base.api("GET", "/proxies"))["proxies"]
    nodes = base.entity_nodes(data)
    # 探测资格必须绑定到完整链路实体，而不只是易复用的节点名。mihomo API
    # 不返回 server/port 等连接参数，因此从当前隔离实例配置读取完整定义。
    cfg = Path(base.CFG)
    proxy_defs = {p.get("name"): p for p in identity.yaml_proxies(cfg)
                  if isinstance(p, dict) and p.get("name")}
    missing_defs = sorted(set(nodes) - set(proxy_defs))
    if missing_defs:
        raise SystemExit("探测配置缺少实体定义: " + ", ".join(missing_defs))
    node_fps = {name: identity.fingerprint(proxy_defs[name]) for name in nodes}
    if not nodes:
        raise SystemExit("没有找到可探测的实体节点")

    original = {selector: base.get_now(selector) for selector in base.SELECTORS}
    state = {
        name: {"name": name, "switch_ok": True, "samples": [], "verdicts": [],
               "rejected_reason": None}
        for name in nodes
    }
    active = list(nodes)
    print(f"节点数 {len(nodes)} | 滚动探测 {ROUNDS} 轮 | 轮间额外等待 {ROUND_GAP}s")
    print(f"原始选择: {original}\n", flush=True)

    try:
        for round_no in range(1, ROUNDS + 1):
            print(f"=== 第 {round_no} 轮，候选 {len(active)} 个 ===", flush=True)
            next_active = []
            for name in active:
                rec = state[name]
                switched, sample, verdict = sample_node(name)
                rec["switch_ok"] = rec["switch_ok"] and switched
                rec["samples"].append(sample)
                rec["verdicts"].append(verdict)
                loc = sample.get("loc") if sample else None
                locs = [s.get("loc") for s in rec["samples"] if s and s.get("loc")]

                if not switched:
                    rec["rejected_reason"] = "switch_failed"
                elif not loc:
                    rec["rejected_reason"] = f"round_{round_no}_unreachable"
                elif verdict is not True:
                    rec["rejected_reason"] = f"round_{round_no}_chain_unverified"
                elif round_no >= 2 and len(set(locs)) > 1:
                    rec["rejected_reason"] = "country_changed_after_round_2"

                keep = rec["rejected_reason"] is None
                if keep and round_no < ROUNDS:
                    next_active.append(name)
                print(f"  {name:16s} loc={str(loc):4s} history={locs} "
                      f"{'KEEP' if keep else 'DROP:'+rec['rejected_reason']}", flush=True)

            if round_no < ROUNDS:
                active = next_active
                print(f"第 {round_no} 轮结束；下一轮 {len(active)} 个，等待 {ROUND_GAP}s\n",
                      flush=True)
                if active:
                    time.sleep(ROUND_GAP)
    finally:
        # 隔离实例异常退出时，恢复 selector 本身也会失败；不能用二次异常
        # 掩盖原始失败原因，更不能让守护误判事务状态。
        restored = {}
        for selector, value in original.items():
            try:
                base.set_now(selector, value)
                restored[selector] = base.get_now(selector)
            except Exception as exc:
                restored[selector] = "恢复失败(%s)" % exc
        print("\n已恢复:", restored, flush=True)

    results = []
    for name in nodes:
        rec = state[name]
        samples = rec["samples"]
        locs = [s.get("loc") for s in samples if s and s.get("loc")]
        colos = [s.get("colo") for s in samples if s and s.get("colo")]
        qualified = (
            rec["rejected_reason"] is None
            and len(samples) == ROUNDS
            and len(locs) == ROUNDS
            and len(set(locs)) == 1
            and rec["switch_ok"]
            and all(v is True for v in rec["verdicts"])
        )
        results.append({
            "name": name,
            "fingerprint": node_fps[name],
            "switch_ok": rec["switch_ok"],
            "chain_verified": all(v is True for v in rec["verdicts"]) and bool(rec["verdicts"]),
            "chain_detail": ["true" if v is True else "false" if v is False else "none"
                             for v in rec["verdicts"]],
            "samples": samples,
            "loc": locs[0] if qualified else None,
            "locs": locs,
            "colos": colos,
            "drifty": len(set(locs)) > 1,
            "qualified": qualified,
            "rejected_reason": rec["rejected_reason"],
            "success_rate": f"{len(locs)}/{ROUNDS}",
        })

    qualified = [result for result in results if result["qualified"]]
    with ThreadPoolExecutor(max_workers=8) as executor:
        for result, delay in zip(qualified, executor.map(delay_ms, (r["name"] for r in qualified))):
            result["delay_ms"] = delay

    selection = {}
    if args.plan:
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        current, fills = identity.select_verified(plan, results)
        selection = {"subscription_fingerprints": plan["subscription_fingerprints"],
                     "selected_fingerprints": current + fills}
        print(f"正式配置目标 {plan['target']} 个 | 本批通过并保留 {len(current)} 个"
              f" | 历史补位 {len(fills)} 个 | 剩余缺口 {plan['target']-len(current)-len(fills)} 个")
        selected = set(current + fills)
        qualified = [r for r in qualified if r["fingerprint"] in selected]

    by_country = {}
    for result in qualified:
        by_country.setdefault(result["loc"], []).append(result["name"])
    groups = [
        {"loc": loc, "group": base.group_name(loc), "nodes": names}
        for loc, names in sorted(by_country.items(), key=lambda item: (-len(item[1]), item[0]))
    ]
    unreachable = [r["name"] for r in results if not r["locs"]]
    drifty = [{"name": r["name"], "locs": r["locs"]} for r in results if r["drifty"]]
    rejected = [{"name": r["name"], "reason": r["rejected_reason"], "locs": r["locs"]}
                for r in results if not r["qualified"]]

    OUT.write_text(json.dumps({
        "sampled_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sampling_mode": "rolling_rounds",
        "samples_per_node": ROUNDS,
        "round_gap_seconds": ROUND_GAP,
        "timeout": base.TIMEOUT,
        "original": original,
        "groups": groups,
        "unreachable": unreachable,
        "drifty": drifty,
        "rejected": rejected,
        "results": results,
        **selection,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 严格合格国家组 ===")
    for group in groups:
        print(f"  {group['group']}: {', '.join(group['nodes'])}")
    print(f"不可用 {len(unreachable)} | 漂移 {len(drifty)} | 未通过 {len(rejected)}")
    print(f"结果文件: {OUT}")


if __name__ == "__main__":
    main()
