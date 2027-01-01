# 当前维护记录

## 原生版 2.0.0

- macOS 和 Windows 共用 Go 维护核心；macOS 使用 Swift 调度，Windows 使用系统文件通知和计划任务。安装端不依赖语言开发环境。
- 三路隔离验证、统一延迟计量；各地区优先低于 200 ms，缺额才使用最高 300 ms 的双轮合格候选。重载后验证出口并保留有效手选。
- 源码、两端安装包及校验清单一同入库。删除旧运行脚本和中间迁移工具，保留自动化回归用例。

## 历史版本

- `Changed`（v1.2.0）：图形安装包内置运行依赖，无需在用户机器上调用 WinGet 或从网络下载 Python、Ruby、Node。macOS 继续使用系统 Ruby；更新订阅与实测节点仍会使用网络。

- `Added`：支持 Windows。新增跨平台适配层 `clash_guard_compat.py`（Clash Verge 数据目录、mihomo/Ruby/Node/curl 定位、文件锁、进程树终止）与 `clash_guard_api.py`（Unix socket / 本地 TCP 双栈控制器客户端）。
- `Added`：`install.py` 支持 Windows：部署本机守护并注册任务计划程序任务 `ClashGuard`（订阅文件变化通知和每日 12:30；独立任务 `ClashGuardWatch` 在登录后启动监听）。新增 `clash-guard-ctl.ps1` 控制脚本与任务模板 `templates/clash-guard-task.xml.example`。
- `Changed`：守护、事务更新、国家组刷新、历史池、死节点清理、滚动探测与自检脚本去除 macOS 硬编码路径与工具调用；隔离探测实例在 Windows 走本地端口 `17899`，探测控制器改由 Python 直连，不再依赖 `curl --unix-socket`。
- `Added`：提供 `install.py`，自动定位订阅与增强脚本，备份并部署本机守护，签名和注册 macOS 后台项。
- `Changed`：每日 12:30 是唯一的定时检查。订阅变化、登录加载和手动维护仍可触发。距上一次成功满 7 天时执行周期重测。
- `Changed`：根据实测出口生成国家测速组，智能出口默认优先美国。保留仍可用的手动选择和最近一次验证通过的节点快照。
- `Added`：本机历史池自动收录延迟 200 ms 以内的合格节点，按缺口复测去重补位，连续三次有效失败后淘汰。支持手动排除与解除排除。
- `Removed`：移除旧版安装入口 `configure.sh`。安装与恢复统一使用 `install.py`。
- 验证：运行时增强脚本自检通过。本机完整维护已验证历史补位、国家分组和 HTTP 204 热重载。本机 LaunchAgent 已确认每日 12:30 日历唤起及订阅监听生效。
