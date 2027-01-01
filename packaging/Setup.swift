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
        if phase >= 2 { NSWorkspace.shared.open(folder); return }
        guard phase == 0 else { return }
        let panel = NSOpenPanel(); panel.canChooseDirectories = true; panel.canChooseFiles = false; panel.allowsMultipleSelection = false; panel.canCreateDirectories = true
        panel.directoryURL = folder; panel.prompt = "使用此文件夹"
        panel.beginSheetModal(for: window) { result in
            if result == .OK, let url = panel.url { self.folder = url; self.location.stringValue = url.path; self.location.toolTip = url.path }
        }
    }
    @objc func other() { if phase >= 2 { NSWorkspace.shared.open(logURL) } else { NSApp.terminate(nil) } }
    @objc func next() {
        if phase >= 2 { NSApp.terminate(nil); return }; guard phase == 0 else {return}; phase = 1
        title.stringValue = "正在安装…"; body.stringValue = "正在检查所需软件、试运行节点分组规则，并开启自动更新。首次安装可能需要下载软件，请保持窗口打开。"
        bar.isHidden = false; bar.startAnimation(nil); secondary.isEnabled = false; action.isEnabled = false; action.title = "安装中"
        choose.isEnabled = false
        do { let (p,log) = try installProcess(backup: folder); process = p
            p.terminationHandler = { [weak self] proc in log.closeFile(); DispatchQueue.main.async { self?.finish(proc.terminationStatus == 0) } }; try p.run()
        } catch { finish(false) }
    }
    func finish(_ ok:Bool) { phase = ok ? 2 : 3; process = nil; bar.stopAnimation(nil); bar.isHidden = true
        title.stringValue = ok ? "安装完成" : "安装未完成"
        body.stringValue = ok ? "后台守护已注册。订阅内容变化后会自动维护；每天 12:30 检查是否到期。现在可以关闭向导并推出磁盘映像。" : "请查看安装日志中的最后一条提示。如果系统要求批准，请在「系统设置 → 通用 → 登录项与扩展」中允许后台项，然后重新打开向导。"
        choose.title = "打开备份位置"; choose.isEnabled = FileManager.default.fileExists(atPath: folder.path)
        secondary.title = "查看日志"; secondary.isEnabled = true; action.title = "关闭"; action.isEnabled = true
    }
    func windowShouldClose(_ sender:NSWindow) -> Bool { return phase != 1 }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender:NSApplication) -> Bool { true }
    func applicationShouldTerminate(_ sender:NSApplication) -> NSApplication.TerminateReply { phase == 1 ? .terminateCancel : .terminateNow }
}
if CommandLine.arguments.dropFirst().first == "--install" {
    do { let (p,log) = try installProcess(); try p.run(); p.waitUntilExit(); log.closeFile(); print(logURL.path); exit(p.terminationStatus) } catch { print(error); exit(1) }
}
let app = NSApplication.shared
let wizard = Wizard(); app.delegate = wizard; app.setActivationPolicy(.regular); app.run()
