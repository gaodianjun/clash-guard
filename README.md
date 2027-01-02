# Clash Guard

为已有 Clash Verge Rev 补上按实测出口分组、按地区补位及按需后台维护。不是代理客户端，不提供节点或订阅。

[下载 Windows x64 安装包](https://github.com/gaodianjun/clash-guard/releases/download/v2.1.3/ClashGuard-Windows.exe) · [下载 macOS 通用安装包](https://github.com/gaodianjun/clash-guard/releases/download/v2.1.3/ClashGuard-macOS.dmg) · [SHA-256 校验清单](https://github.com/gaodianjun/clash-guard/releases/download/v2.1.3/SHA256SUMS.txt)

当前安装包版本：**Windows x64 2.1.3，macOS 2.1.0**。发行模板不带订阅、节点或历史池；这些数据在安装后的本地维护过程中产生。安装包与本次源码一同保存在 `installers/`。原生包不下载、不打包 Python、Ruby 或 Node.js，用户无需安装 Go 或 Swift；更新订阅和实测出口仍要联网。旧实现可在 Git 历史中查阅。macOS 已完成真实订阅维护验证，Windows x64 尚待真机端到端验收。

## 安装和备份

1. 在 Clash Verge Rev 下载并选中远程订阅，给这份订阅绑定空白的「脚本（Script）」扩展。不用自己写规则。若已绑定自定义脚本，请另选空白脚本；安装器不应覆盖它。
2. **macOS**：打开 DMG，双击「双击安装 Clash Guard」，在向导中点「开始安装」。镜像含 Intel 和 Apple Silicon 两种架构。系统要求批准时，在「系统设置 → 通用 → 登录项与扩展」允许后台项。
3. **Windows x64**：保持 Clash Verge Rev 运行并打开 EXE。安装器优先从客户端配置中识别本机命名管道，兼容已配置的回环 TCP；不要求另设端口、开放防火墙或手填密钥。只有确认后台任务已注册、监听任务已启动且卸载入口已创建，才显示安装成功。仅为当前用户注册计划任务，不需要 WinGet。
4. 向导默认把旧分组规则与即将替换的文件备份到 `~/.local/share/clash-guard-state/install-backup-*`，也可以选择其他私有文件夹。每次安装单独备份，不覆盖旧备份；这不是整份订阅备份。
5. 使用同一版本的 SHA256SUMS.txt 核对下载。未作 Apple Developer ID 公证或 Windows Authenticode 签名；不要关闭系统安全保护来安装。

## 卸载守护（2.1.0 起）

- macOS：在访达选择「前往 → 个人」，打开「应用程序」里的 **卸载 Clash Guard.app**。Windows：在开始菜单搜索 **卸载 Clash Guard**，也可从「控制面板 → 程序和功能」（`appwiz.cpl`）或「设置 → 应用 → 已安装的应用」选择 **Clash Guard 订阅守护** 并卸载。仅需当前用户权限。
- 默认保留历史节点池，重装可以继续使用；若确认删除，将移除当前历史节点池、地区快照和淘汰记录。不会删除 Clash Verge Rev、订阅、用户自选备份或备份里的历史副本；已写入客户端的运行配置在重新加载后更新。不是全盘隐私擦除。
- 正在维护时卸载会停止并提示重试，不会强杀主代理内核。卸载仅清理该用户标准安装目录中的已知文件。未修改过的托管脚本恢复为原脚本（从无原件的旧版本升级时恢复为空白透传脚本）；用户另行修改过的脚本保留。卸载完成后请在 Clash Verge Rev 重新加载配置。

## 何时工作

- 登录、订阅内容变化、每天本地时间 12:30 按需检查；内核不在线则跳过。Mac 用 launchd，Windows 用计划任务和阻塞式文件变化监听，空闲时不轮询测速。
- 合并连续订阅写入。周期性全量复测与增量成功时间分别记录，距上次完整维护成功满 7 天才周期重测；失败时保留触发，不把未验证的订阅登记为已维护。
- 先测新订阅；每个历史实测地区单独补位。已有 5 个低于 **200 ms** 的合格节点就不补，少几个补几个，完全没有也尝试补至 5 个。合格需要两轮一致的真实出口和对应通道的连接证据。三路并行，失败或漂移不入优选组；常规更新每地区最多试 20 个历史候选，未测不记失败。统一延迟计量下，若该地区仍不满 5 个，仅按延迟从低到高选用本轮两轮验证通过的 200–300 ms 节点补差额，超过 300 ms 或延迟无效一律不补。
- 5 是停止补测的门槛，不是每组上限。新订阅已达标的实体全部保留，已验证名单不按订阅总数或旧 30/50 上限截断。默认美国优选，无有效美国组则默认全局；有效手选优先。
- 候选先经内核校验，运行配置、分组快照和历史池作为一次维护提交，重载或出口复核失败即尝试回滚。大范围失联、断网、组下限、当前选择受保护。

## 本机命令

macOS：`~/.local/share/clash-guard/clash-guard-ctl.sh 状态`。Windows：`powershell -NoProfile -File "$HOME\.local\share\clash-guard\clash-guard-ctl.ps1" 状态`。

动作支持 `状态`、`日志`、`自检`、`单次`、`维护`、`历史池`、`移除历史 <指纹>`、`解除排除 <指纹>`、`清理`、`演练`、`停用`、`启用`。自检是只读的；维护会测试节点并可能热重载。停用不删除订阅与历史池。

运行文件在 `~/.local/share/clash-guard/`，日志和守护状态在 `~/.local/share/clash-guard-state/`。支持 `CLASH_VERGE_DIR` 覆盖数据目录，在 `clash-guard-required-config.json` 中设置 `mihomo_path` 可指定内核。切换到不同订阅文件后重新安装，以更新监听目标。

## 构建和验证（仅维护者）

共享核心在 `native/`；Go 编译器、打包用 Python、macOS Xcode Command Line Tools、Windows NSIS 都只用于构建。核心用内嵌 YAML 解析与 JavaScript 引擎，不读取系统语言包或全局模块。

```sh
go -C native mod verify
go -C native test ./...
python3 -B packaging/build.py macos --out dist/native-complete
python3 -B packaging/build.py windows --out dist/native-complete
```

可用 `GUARD_TEST_KERNEL` 指向现有 mihomo 来运行本机隔离的三通道测试。构建使用 go.mod/go.sum，第三方组件许可随包收录在 licenses。构建缓存齐备时可设置 `GOPROXY=off` 完全离线构建。不发布本机订阅、节点、密钥、日志或备份。Windows 交叉构建不能代替 Windows 真机端到端验收。

项目采用 [MIT 许可](LICENSE)。
