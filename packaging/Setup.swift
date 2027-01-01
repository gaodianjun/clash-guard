import AppKit
import Foundation

// GUI and command-line acceptance checks use exactly the same installation path.
let resources = Bundle.main.resourceURL!
let logURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/ClashGuard/setup.log")
let defaultBackup = URL(fileURLWithPath: ProcessInfo.processInfo.environment["CLASH_GUARD_STATE"] ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/share/clash-guard-state").path)
func installProcess(backup: URL? = nil) throws -> (Process, FileHandle) {
    let fm = FileManager.default
    try fm.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
    if !fm.fileExists(atPath: logURL.path) { _ = fm.createFile(atPath: logURL.path, contents: nil, attributes: [.posixPermissions: 0o600]) }
    let log = try FileHandle(forWritingTo: logURL)
    // Trim only when starting an installation; no log timer or background writer.
    if log.seekToEndOfFile() > 64 * 1024 {
        log.truncateFile(atOffset: 0)
    }
    log.write(Data("\n--- 安装 \(Date()) ---\n".utf8))
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/bash")
    p.arguments = [resources.appendingPathComponent("Install.command").path]
    if let folder = backup {
        var env = ProcessInfo.processInfo.environment
        env["CLASH_GUARD_BACKUP_DIR"] = folder.path
        p.environment = env
    }
    p.standardOutput = log; p.standardError = log
    return (p, log)
}

// Only present known, privacy-safe guidance from THIS attempt (never raw YAML, URLs or tokens).
func diagnostic(_ text: String, _ code: Int32) -> String {
    let lines = text.components(separatedBy: .newlines)
    let stage = lines.last { $0.hasPrefix("[步骤] ") }.map { String($0.dropFirst(5)) } ?? "启动安装程序"
    if code == 75 && text.contains("守护正在维护节点") { return "后台维护尚未结束，本次安装未开始，没有替换文件。\n\n如果刚才已经安装成功，请直接关闭本窗口，不需要再装。若是要升级，请等维护完成后再重试。无需更改订阅或后台权限。" }
    let rules: [(String, String)] = [
        ("requiresApproval(2)", "macOS 正在等待批准。请到「系统设置 → 通用 → 登录项（与扩展）」允许「Clash守护定时」，然后点「重试安装」。"),
        ("请先在 Clash Verge Rev 下载并选中订阅", "还没找到本机的订阅设置。打开 Clash Verge Rev，导入并选中一份远程订阅，等节点列表出现后再重试。"),
        ("启用一个远程订阅", "请在 Clash Verge Rev 的「订阅」页选中一份远程订阅，再重试。"),
        ("缺少 Script 扩展", "当前订阅没有绑定分组脚本。打开这份订阅的扩展设置，选择一个空白的「脚本（Script）」并保存，再重试。"),
        ("绑定了自定义脚本", "当前订阅已绑定你自己的脚本，安装器没有覆盖它。请保留原脚本，为这份订阅另选一个空白脚本后再重试。"),
        ("订阅文件尚未下载", "当前订阅还没有可用的节点文件。请在 Clash Verge Rev 更新这份订阅，等节点列表出现后再重试。"),
        ("无法在所选文件夹完成备份", "备份没有完成，原有文件未替换。请检查剩余空间，或点「更改文件夹」选一个可写位置后重试。"),
        ("守护正在维护节点", "后台正在维护节点。请等本轮完成后再点「重试安装」，不需要停用后台项。"),
        ("包内文件缺失或损坏", "安装包校验没有通过。请重新获取完整的离线 DMG，再打开安装。"),
        ("包内软件无法在这台 Mac 上运行", "包内软件未通过本机自检。请查看日志，核对 macOS 版本与芯片类型。"),
        ("No space left on device", "磁盘空间不足。请腾出空间后重试。"),
        ("需要 macOS 13", "此版本需要 macOS 13 或更高版本。")
    ]
    for line in lines.reversed() {
        if let match = rules.first(where: { line.contains($0.0) }) { return "失败步骤：\(stage)\n\n\(match.1)" }
    }
    return "失败步骤：\(stage)（退出码 \(code)）\n\n暂时无法确定原因。点「查看日志」，找到本次安装的第一处报错。反馈时请隐去订阅链接、密钥和个人路径。"
}
func attemptLog(from offset: UInt64) -> String {
    guard let f = try? FileHandle(forReadingFrom: logURL) else { return "" }
    defer { f.closeFile() }; let end = f.seekToEndOfFile()
    f.seek(toFileOffset: max(min(offset, end), end > 65536 ? end - 65536 : 0))
    return String(decoding: f.readDataToEndOfFile(), as: UTF8.self)
}

final class Wizard: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 560, height: 552), styleMask: [.titled, .closable], backing: .buffered, defer: false)
    let title = NSTextField(labelWithString: "安装 Clash Guard")
    let body = NSTextField(wrappingLabelWithString: "")
    let action = NSButton(); let secondary = NSButton(); let bar = NSProgressIndicator()
    var folder = defaultBackup
    let location = NSTextField(labelWithString: "")
    let choose = NSButton()
    var phase = 0
    var process: Process?
    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "Clash Guard 安装向导"; window.delegate = self; window.isReleasedWhenClosed = false
        let v = window.contentView!
        let step = NSTextField(labelWithString: "CLASH GUARD   /   订阅守护"); step.font = .boldSystemFont(ofSize: 12); step.textColor = .secondaryLabelColor
        step.frame = NSRect(x:32,y:392,width:490,height:20); v.addSubview(step)
        title.font = .boldSystemFont(ofSize: 26); title.frame = NSRect(x:32,y:341,width:490,height:40); v.addSubview(title)
        body.font = .systemFont(ofSize: 15); body.frame = NSRect(x:32,y:94,width:495,height:232); v.addSubview(body)
        body.stringValue = "首次使用：在 Clash Verge Rev 下载并选中订阅，在这份订阅的扩展设置中选一个空白的「脚本（Script）」。不用写代码。以前装过？直接点「开始安装」。\n\nClash Guard 会按实际出口为节点分组。更新分组规则前会自动留一份原件，方便恢复；不会清空你的节点。\n\n安装后，后台项「Clash守护定时」会在登录、订阅变化和每天 12:30 检查，完成后退出。订阅变了就重新分组；平时距上次成功满 7 天才全面测速。测速会用流量。可在系统设置的「登录项与扩展」中停用。"
        for item in [step, title, body] { item.frame.origin.y += 104 }
        let hint = NSTextField(wrappingLabelWithString: "安装备份位置：每次安装单独保存一份旧规则和将被替换的程序文件。建议选择只有自己能访问的文件夹。")
        hint.frame = NSRect(x:32,y:148,width:496,height:40); v.addSubview(hint)
        location.stringValue = folder.path; location.toolTip = folder.path; location.isSelectable = true; location.lineBreakMode = .byTruncatingMiddle
        location.frame = NSRect(x:32,y:107,width:355,height:26); v.addSubview(location)
        choose.title = "更改文件夹…"; choose.bezelStyle = .rounded; choose.frame = NSRect(x:390,y:102,width:140,height:34); choose.target = self; choose.action = #selector(selectFolder); v.addSubview(choose)
        bar.frame = NSRect(x:32,y:75,width:495,height:12); bar.isIndeterminate = true; bar.isHidden = true; v.addSubview(bar)
        for (button,x,w) in [(secondary,292,110),(action,403,130)] { button.frame = NSRect(x:CGFloat(x),y:25,width:CGFloat(w),height:34); button.bezelStyle = .rounded; button.target = self; v.addSubview(button) }
        secondary.title = "取消"; secondary.action = #selector(other); action.title = "开始安装"; action.action = #selector(next); action.keyEquivalent = "\r"
        window.center(); window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps:true)
    }
    @objc func selectFolder() {
        if phase == 2 { NSWorkspace.shared.open(folder); return }
        guard phase == 0 || phase == 3 else { return }
        let panel = NSOpenPanel(); panel.canChooseDirectories = true; panel.canChooseFiles = false; panel.allowsMultipleSelection = false; panel.canCreateDirectories = true
        panel.directoryURL = folder; panel.prompt = "使用此文件夹"
        panel.beginSheetModal(for: window) { result in
            if result == .OK, let url = panel.url { self.folder = url; self.location.stringValue = url.path; self.location.toolTip = url.path }
        }
    }
    @objc func other() { if phase >= 2 { NSWorkspace.shared.open(logURL) } else { NSApp.terminate(nil) } }
    @objc func next() {
        if phase == 2 { NSApp.terminate(nil); return }; guard phase == 0 || phase == 3 else {return}; phase = 1
        title.stringValue = "正在安装…"; body.stringValue = "正在从安装包准备所需软件，不会另外下载。随后会检查分组规则并启用后台守护，请保持窗口打开。"
        bar.isHidden = false; bar.startAnimation(nil); secondary.isEnabled = false; action.isEnabled = false; action.title = "安装中"
        choose.isEnabled = false
        do { let (p,log) = try installProcess(backup: folder); process = p
            let offset = log.offsetInFile
            p.terminationHandler = { [weak self] proc in
                log.closeFile(); let code = proc.terminationStatus
                let reason = code == 0 ? "" : diagnostic(attemptLog(from: offset), code)
                DispatchQueue.main.async { self?.finish(code == 0, reason) }
            }; try p.run()
        } catch { finish(false, "无法启动安装或打开安装日志：\(error.localizedDescription)") }
    }
    func finish(_ ok:Bool, _ reason:String) { phase = ok ? 2 : 3; process = nil; bar.stopAnimation(nil); bar.isHidden = true
        title.stringValue = ok ? "安装完成" : "安装未完成"
        body.stringValue = ok ? "后台守护已注册。「卸载 Clash Guard」已放在当前用户的「应用程序」中，可随时卸载守护并选择保留或删除节点池。现在可以关闭向导并推出磁盘映像。" : reason
        body.isSelectable = true
        choose.title = ok ? "打开备份位置" : "更改文件夹…"; choose.isEnabled = !ok || FileManager.default.fileExists(atPath: folder.path)
        secondary.title = "查看日志"; secondary.isEnabled = FileManager.default.fileExists(atPath: logURL.path); action.title = ok ? "关闭" : "重试安装"; action.isEnabled = true
    }
    func windowShouldClose(_ sender:NSWindow) -> Bool { return phase != 1 }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication) -> Bool { true }
    func applicationShouldTerminate(_ sender:NSApplication) -> NSApplication.TerminateReply { phase == 1 ? .terminateCancel : .terminateNow }
}
if CommandLine.arguments.dropFirst().first == "--diagnose-stdin" {
    print(diagnostic(String(decoding: FileHandle.standardInput.readDataToEndOfFile(), as: UTF8.self), 1)); exit(0)
}
if CommandLine.arguments.dropFirst().first == "--install" {
    do { let (p,log) = try installProcess(); try p.run(); p.waitUntilExit(); log.closeFile(); print(logURL.path); exit(p.terminationStatus) } catch { print(error); exit(1) }
}
let app = NSApplication.shared
let wizard = Wizard(); app.delegate = wizard; app.setActivationPolicy(.regular); app.run()
