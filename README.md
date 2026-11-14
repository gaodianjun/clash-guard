# Clash Guard

一套给 **Clash Verge Rev（macOS）** 用的订阅守护与节点池自动维护工具集。

它解决的是「订阅每次更新都会换一批节点 IP，自建策略组、地区分组和展示名随之失效」的问题：把节点探测、地区归类、策略组重建、死节点清理、配置热重载串成一条带备份和回滚的事务链路，由 macOS launchd 按需唤起，没有常驻进程。

## 包含什么

| 文件 | 作用 |
| --- | --- |
| `clash-guard-worker.py` | 一次性 worker：订阅变化 / 周期重测 / 失败重试三种触发，Clash 内核不在线时立即退出 |
| `safe-clash-country-update.py` | 事务主体：备份 → 隔离实例滚动探测 → 校验 → 提交或回滚；不覆盖手动选中的节点 |
| `refresh-country-groups.py` | 按实测出口国家重建分组，并把结果注入策略组增强脚本的 AUTO 区块 |
| `apply-clash-optimization.rb` | 离线把订阅配置转成带自建组、直连规则和 DNS 策略的运行配置 |
| `node-identity.py` | 节点身份归一化、历史池生命周期、JS 结构与语法的 fail-closed 校验 |
| `prune-dead-nodes.py` | 连续多轮 error 的节点软删除，含断网保护、组下限保护、事务式热重载 |
| `probe-all-nodes.py` / `probe-nodes-rolling.py` | 全量 / 滚动探测节点出口 |
| `clash-guard-ctl.sh` | 命令行入口：状态、日志、单次、维护、清理、演练、启停 |
| `clash-guard-registrar.swift` | 用 SMAppService 注册/注销后台项 |
| `templates/profile-enhancement.template.js` | Clash Verge 的 Script profile 模板（逻辑保留，注入数据留空） |

## 快速开始

环境要求：macOS、Python 3、Ruby、Node.js、Clash Verge Rev（`verge-mihomo` 内核）。

```bash
git clone <仓库地址> clash-guard
cd clash-guard
./configure.sh                      # 从本机 profiles.yaml 读取当前订阅 profile 并写入占位符
cp config.example.json clash-guard-required-config.json
```

`configure.sh` 只做两件事：把源码里的 `YOUR_PROFILE_UID` 换成 `profiles.yaml` 里 `current:` 指向的真实 UID，把 plist 模板里的 `__HOME__` 换成本机主目录。**它不会联网，也不会动 Clash Verge 的任何现有配置。**

然后把文件部署到工作目录，并在 Clash Verge 里完成一次性配置：

```bash
mkdir -p "$HOME/.local/share/clash-guard"
cp ./*.py ./*.rb ./*.sh clash-guard-required-config.json "$HOME/.local/share/clash-guard/"
cp templates/profile-enhancement.template.js \
   "$HOME/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev/profiles/profile-enhancement.js"
```

1. 在 Clash Verge 的 Profiles 页，给订阅绑定这个 `profile-enhancement.js` 作为 Script 扩展。
2. 按 `templates/com.clashguard.agent.plist.example` 安装 LaunchAgent，或用 `clash-guard-registrar.swift` 注册后台项。
3. 用 `./clash-guard-ctl.sh 状态` 确认内核在线，再跑 `./clash-guard-ctl.sh 维护` 触发一次完整事务。

## 配置

`clash-guard-required-config.json` 是运行时唯一参数源（**不要提交到 Git**）：

- `max_total_proxies`：实体节点硬顶，默认 50，允许 10–300。
- `health_url`、`group_interval`、`group_tolerance`：健康检查与自动组参数。
- `default_group`、`regions`、`extra_available`：地区专线配置；示例值全部是占位域名，请按自己的订阅替换。

`regions` 为空时不会派生地区专线节点，工具会退回到订阅原生节点 + 静态国家组模式。

## 安全与隐私

这个仓库**只含工具源码和空模板**，不含任何运行时数据。提交前请确认以下内容没有进入版本库：

- 订阅地址、订阅 token、订阅管理后台地址
- 节点 IP、UUID、密码、WS path、SNI / Host 等节点定义
- `country-groups.json`、`node-pool.json`、`node-country-map.json`、`pruned-nodes.json`
- `clash-verge.yaml`、`profiles.yaml`、任何 `.yaml` 运行配置
- 日志、备份、状态文件、`*.mmdb` / `*.dat` 地理库
- 本机绝对路径和用户名

`.gitignore` 已经按白名单思路排除了上述类别；`profile-enhancement.template.js` 里四个 `AUTO` 区块的数据被清空，只保留逻辑。源码里出现的 IP 仅为公共 DNS（`223.5.5.5` / `119.29.29.29`）和本地回环 `127.0.0.1`。

推送前建议再跑一次自查：

```bash
git ls-files | grep -E '\.(yaml|yml|log|mmdb|dat|enc)$|node-pool|country-groups|pruned-nodes' && echo "发现运行时数据，请移除"
grep -rInE 'token=|sub\?|pages\.dev' . --exclude-dir=.git || echo "clean"
```

## 工作流程

```
订阅更新 / 定时兜底
  → worker 唤起（内核不在线则立即退出）
  → 事务：备份 → 隔离实例滚动探测 → 生成候选 → verge-mihomo -t 校验
  → 写回运行配置 → PUT /configs 热重载 → 出口采样
  → 成功则保留，失败则回滚备份
  → prune 每 10 分钟软删除持续 error 的节点
```

关键设计约束：断网时完全不动作；连续多轮 error 才删节点；删除前做组下限与当前选中节点保护；`store-selected` 负责在配置重建后回填用户手动选择。

### 调度频率

`templates/com.clashguard.agent.plist.example` 的 `StartInterval` 默认 **1800 秒（30 分钟）**。不建议设成 10 分钟：worker 虽然是一次性唤起、无常驻进程，但每一轮 `run_once()` 都会跑一次死节点健康检查，太密会平白增加探测流量和日志扰动。

- 事件驱动（`WatchPaths` 订阅文件变化）和 `./clash-guard-ctl.sh 维护` 的显式唤起不受此间隔影响，订阅更新仍然即时触发。
- `StartCalendarInterval` 的每日 12:30 只是「是否该做周期性完整重测」的判断点，不是每天必然重测。
- `prune-dead-nodes.py` 的 `CONSECUTIVE = 3`（连续 3 轮 error 才删）是按这个间隔计算的：30 分钟一轮约等于 90 分钟收敛。调大间隔时一并考虑这个比例。

## License

MIT
