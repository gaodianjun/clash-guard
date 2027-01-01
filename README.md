# Clash Guard

Clash Verge Rev 订阅守护，支持 **macOS** 与 **Windows**。按实测出口生成国家测速组，用本机历史节点补足订阅缺口；后台按需唤起，任务完成后退出。

## 下载安装包

[![下载 Windows 安装包](https://img.shields.io/badge/Windows-下载安装包-1769aa)](https://github.com/gaodianjun/clash-guard/releases/latest/download/ClashGuard-Windows.exe) [![下载 macOS 安装包](https://img.shields.io/badge/macOS-下载安装包-40464f)](https://github.com/gaodianjun/clash-guard/releases/latest/download/ClashGuard-macOS.dmg)

点击上方按钮获取最新安装包，或到 [Releases](https://github.com/gaodianjun/clash-guard/releases) 查看版本说明与 SHA-256 校验清单。Windows 安装包尚待真机端到端验收。它是已有 Clash Verge Rev 的增强工具，不附带客户端、订阅或节点，不需要把订阅交给项目维护者。

> **版本区别**：`v1.1.0` 是旧联网安装版；`v1.2.0` 起提供完整离线安装包，不必先装 Python，也不用打开后再下载运行环境。获取订阅、实测节点仍需联网，不属于下载软件依赖。

1. 首次使用：在 Clash Verge Rev 下载并选中订阅，在这份订阅的扩展设置中选一个空白的「脚本（Script）」。不用写代码。Clash Guard 用它来自动分组；更新已有规则前会留一份原件，方便恢复。如果该位置已有你自己写的规则，安装器会停下来，不会覆盖。重装时不用重复设置。
2. **Windows 10（1803+）/11，x64**：开启带密钥的本地控制器（如 `127.0.0.1:9097`，不是代理端口），保持 Clash 内核运行，然后双击 `ClashGuard-Windows.exe`。离线包自带 Python、Ruby 和 Node，不使用 WinGet，也不修改系统 PATH。
3. **macOS 13+（Intel / Apple Silicon）**：打开 `ClashGuard-macOS.dmg`，双击「双击安装 Clash Guard」，再点「开始安装」。同一离线包包含两种芯片所需的 Python、Node 和后台注册器，安装时只展开本机所需的一份，另使用系统 Ruby。无需安装开发工具。需要时在系统设置中批准后台项，再运行安装入口。
4. 安装完成后，运行下文的 **状态** 和 **自检**。重跑同一个包可修复或升级；停用守护用 **停用**，不会删除订阅、历史池或回滚备份。

测试包未做 Apple Developer ID 公证或 Windows Authenticode 签名。请先与同一 Release 的 `SHA256SUMS.txt` 核对，不要为安装关闭系统安全保护；组织策略禁止未签名软件时请等待签名版本。

**维护者构建**：`python3 -B packaging/build.py macos`（Mac，需 Xcode Command Line Tools）和 `python3 -B packaging/build.py windows`（需 NSIS 3）。维护者的构建机从上游下载锁定版本并验证 SHA-256，再把原版运行时（含第三方许可）随包分发。已有归档可加 `--runtime-cache <目录>` 完全离线构建；摘要或文件不符会中止，不会生成精简联网包。打包仅复制明确列出的公共文件。GitHub Actions 手动运行只生成构建产物；推送 `v*` 标签会在双平台构建成功后创建含校验清单的**草稿**。用干净用户验证安装、重装、后台触发及回滚后再正式发布；若更换仓库名，先更新上面两个下载地址。

## 安装备份放在哪里？

向导会显示当前用户的完整路径。Mac 默认 `~/.local/share/clash-guard-state/`；Windows 默认 `%USERPROFILE%\.local\share\clash-guard-state\`。点「更改文件夹」或「浏览」可为**本次安装**选择其他位置。每次会新建 `install-backup-*` 子文件夹，保存即将替换的旧程序和原有分组规则；实际子目录见安装输出。它不是整份订阅备份。请选择私有、可写的目录；无法完成备份就不会替换原文件。此选择不会移动旧备份、日志或日常维护快照。

## 平台支持

| 能力 | macOS | Windows |
| --- | --- | --- |
| 国家测速组 / 智能出口 / 历史节点池 | 支持 | 支持 |
| 订阅更新后事务式重测 | 支持（launchd `WatchPaths` 监听订阅文件） | 支持（Windows 文件变化通知，登录后补查一次） |
| 定时检查与 7 天周期重测 | 每日 12:30 日历唤起 | 每日 12:30 日历唤起，周期规则与 macOS 相同 |
| 控制器访问 | Unix socket（`external-controller-unix`） | 本地 TCP（`external-controller` + `secret`） |
| 隔离探测实例 | 独立 Unix socket | 独立本地端口 `17899` |
| 后台注册方式 | `install.py` + SMAppService / LaunchAgent | `install.py` + 任务计划程序任务 `ClashGuard` |

需要 **Python 3.10+、Ruby、Node.js**；macOS 首次构建后台项还需要 Xcode Command Line Tools。Windows 使用系统自带 `curl.exe`（Windows 10 1803+ 已内置）。

## macOS 安装与恢复

准备 macOS 13 或更新版本、Clash Verge Rev、Python 3、Ruby 和 Node.js。在 Clash Verge 下载当前远程订阅，并为该订阅绑定一个空的 Script 扩展。

在仓库目录运行：

```bash
/usr/bin/python3 -B install.py
```

安装程序会验证并部署增强脚本，签名及注册「Clash守护定时.app」，保留本机配置与节点池。误删守护、更新源码或切换订阅后，重跑同一个命令。如果 macOS 要求批准，在「系统设置 → 通用 → 登录项与扩展」中启用 Clash 守护定时，然后重跑安装。

## Windows 安装

### 准备环境（PowerShell）

1. 安装 Clash Verge Rev（默认安装到 `C:\Program Files\Clash Verge`，内核为 `verge-mihomo.exe`）。
2. 安装依赖（已安装可跳过；安装时勾选加入 PATH）：

```powershell
winget install Python.Python.3.12
winget install RubyInstallerTeam.Ruby.3.3
winget install OpenJS.NodeJS.LTS
```

3. 打开 Clash Verge Rev：下载当前远程订阅，并为该订阅绑定一个**空的 Script 扩展**（订阅 → 右键 → 扩展脚本，或新建一个只返回 `config` 的脚本）。确认内核正在运行（系统代理或 TUN 任一开启即可）。

### 运行安装

在仓库目录打开 PowerShell：

```powershell
python -B install.py
```

安装程序会：

- 校验并部署增强脚本到当前订阅绑定的 Script 扩展（保留本机配置与节点池）；
- 把脚本复制到 `~\.local\share\clash-guard\`，生成 `clash-guard-required-config.json`；
- 注册 **ClashGuard**（每天本地时间 12:30、按需维护）和 **ClashGuardWatch**（登录后等待订阅文件写入或替换通知）；重装覆盖旧轮询任务，不叠加；
- 立即触发一次守护，首次会用现有订阅补跑国家组。

重跑同一个命令即可升级脚本或修复守护；不需要管理员权限。若 Windows 弹窗询问是否允许运行任务，请允许。

### Windows 常用命令（PowerShell）

```powershell
$CTL = "$HOME\.local\share\clash-guard\clash-guard-ctl.ps1"
powershell -ExecutionPolicy Bypass -File $CTL 状态
powershell -ExecutionPolicy Bypass -File $CTL 自检
powershell -ExecutionPolicy Bypass -File $CTL 日志 30
powershell -ExecutionPolicy Bypass -File $CTL 维护
powershell -ExecutionPolicy Bypass -File $CTL 历史池
powershell -ExecutionPolicy Bypass -File $CTL 移除历史 '<列表中的指纹>'
powershell -ExecutionPolicy Bypass -File $CTL 解除排除 '<列表中的指纹>'
powershell -ExecutionPolicy Bypass -File $CTL 停用   # 停用计划任务
powershell -ExecutionPolicy Bypass -File $CTL 启用   # 重新启用
```

### Windows 注意事项与排障

- **更新触发**：Windows 登录期间有一个无窗口监听进程，空闲时阻塞等待系统文件通知，不定时读文件或测速。连续写入合并，内容没变不触发订阅重测。切换到不同订阅文件时，请重跑安装以更新监听目标；注销期间的变更在下次登录补查。
- **找不到内核**：若 Clash Verge 装在自定义目录，在 `~\.local\share\clash-guard\clash-guard-required-config.json` 中增加 `"mihomo_path": "D:\\Clash Verge\\verge-mihomo.exe"`，或设置环境变量 `CLASH_GUARD_MIHOMO`。
- **找不到数据目录**：默认读取 `%APPDATA%\io.github.clash-verge-rev.clash-verge-rev`；便携版或改过目录时设置环境变量 `CLASH_VERGE_DIR` 指向该目录（含 `config.yaml`、`profiles.yaml`）。
- **找不到 Ruby / Node**：`自检` 与维护需要它们。安装时加入用户 PATH，或改完 PATH 后重新登录；也可分别用环境变量 `RUBY`、`NODE` 指向可执行文件。
- **查看后台结果**：`状态` 会显示计划任务上次运行时间、结果码和最近日志；完整日志在 `~\.local\share\clash-guard-state\guard.log`。

## 守护何时运行

- 订阅文件变化后，等待内容稳定再开始维护。登录加载和手动维护也能唤起守护。
- **每天 12:30** 定时检查一次。距上次完整维护成功满 **7 天**才触发周期重测。失败任务在冷却结束后的下一次唤起重试。
- 内核离线时直接退出。常规检查顺便观察当前节点的健康状态。

每日检查时间在 macOS 由 [LaunchAgent 模板](templates/com.clashguard.agent.plist.example) 的 `StartCalendarInterval`、在 Windows 由 [任务模板](templates/clash-guard-task.xml.example) 的 `CalendarTrigger` 配合 [守护脚本](clash-guard-worker.py) 的 `DAILY_MINUTE` 控制。修改后重跑安装即可（Windows 下重新生成并覆盖计划任务）。

## 国家分组与历史池

守护在隔离内核中复测节点。两轮出口国家一致且链路验证通过的节点才可参与分组。选择「🇺🇸 美国优选」「🇬🇧 英国优选」等国家组后，Mihomo 根据延迟自动选择组内节点。「🚦 智能出口」首次默认选择「美国优选」；如果没有实测合格的美国节点，才默认使用「🌐 全局兜底」。也可以在智能出口中选任一实测可用的国家或地区优选组，例如「中国香港优选」或「中国台湾优选」；指定后只在该组内测速。更新后仍可用的选择会保留；原地区组消失则重新按默认规则选择。

- 新订阅节点通过复测且延迟 **≤200 ms** 时，按完整连接指纹自动入池。池中节点再次通过时刷新记录，即使本次延迟高于 200 ms，也可以补位。
- 正式配置先用本批可用节点，再从历史池实测去重补缺。例如本批 30 个节点中 16 个可用，最多补 14 个。已手动选中的可用节点优先，其余优先选择延迟低的节点。
- 历史节点连续 **3 次有效复测失败**后淘汰，成功一次即清零。本批通过率低于 25% 时暂停累计。手动移除会保留排除指纹，阻止该节点再次入池或补位。当前订阅直接提供的节点仍可使用。
- 运行配置经过内核校验才热重载。出口验证失败时回滚，客户端重建时使用最近一次提交的合格节点快照。

## 常用命令（macOS）

```bash
CTL="$HOME/.local/share/clash-guard/clash-guard-ctl.sh"
"$CTL" 状态
"$CTL" 自检
"$CTL" 日志 30
"$CTL" 维护
"$CTL" 历史池
"$CTL" 移除历史 '<列表中的指纹>'
"$CTL" 解除排除 '<列表中的指纹>'
```

移除历史记录后，运行配置会在下次维护时刷新。「自检」会实际运行增强脚本，验证它能生成节点和智能出口组。自检失败时先排查增强脚本。

## 本机数据与配置

安装脚本从 [配置示例](config.example.json) 生成本机配置。脚本、配置与节点池位于 `~/.local/share/clash-guard/`（Windows 为 `C:\Users\<用户名>\.local\share\clash-guard\`），日志、状态和安装备份位于 `~/.local/share/clash-guard-state/`。节点容量上限由 `max_total_proxies` 控制，默认 50。

订阅地址、连接参数、历史池、运行配置、日志和备份只存本机。提交前检查暂存区：

```bash
python3 audit-secrets.py --staged
```

当前维护记录见 [CHANGELOG.md](CHANGELOG.md)。项目采用 [MIT 许可](LICENSE)。
