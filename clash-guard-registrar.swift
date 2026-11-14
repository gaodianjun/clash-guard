import Foundation
import ServiceManagement

// 用 macOS 官方 SMAppService 注册/注销系统级 LaunchAgent。
// 普通 launchctl bootstrap 在本机返回 "Bootstrap failed: 5"（系统限制），
// 而 SMAppService 是「别的应用都能注册后台项」的正规通道。
// 编译产物放在 app 包的 Contents/MacOS/registrar，Bundle.main 才是 app 包。

let plistName = "com.clashguard.agent.plist"
let service = SMAppService.agent(plistName: plistName)
let command = CommandLine.arguments.dropFirst().first ?? "status"

func statusText(_ s: SMAppService.Status) -> String {
    switch s {
    case .notRegistered:   return "notRegistered(0)"
    case .enabled:         return "enabled(1)"
    case .requiresApproval: return "requiresApproval(2)"
    case .notFound:        return "notFound(3)"
    @unknown default:      return "unknown(\(s.rawValue))"
    }
}

switch command {
case "register":
    do {
        try service.register()
        print("REGISTER OK -> \(statusText(service.status))")
    } catch {
        print("REGISTER ERR: \(error)")
        exit(1)
    }
case "unregister":
    do {
        try service.unregister()
        print("UNREGISTER OK -> \(statusText(service.status))")
    } catch {
        print("UNREGISTER ERR: \(error)")
        exit(1)
    }
default:
    print("STATUS: \(statusText(service.status))")
}
