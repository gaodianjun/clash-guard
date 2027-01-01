import AppKit
import Foundation

let fm = FileManager.default
let app = NSApplication.shared
app.setActivationPolicy(.regular)
func dialog(_ title:String,_ detail:String,_ buttons:[String],_ warning:Bool=false)->Int {
    let a=NSAlert(); a.messageText=title; a.informativeText=detail; a.alertStyle=warning ? .warning : .informational
    for b in buttons { a.addButton(withTitle:b) };app.activate(ignoringOtherApps:true); return a.runModal().rawValue-1000
}
let choice=dialog("卸载 Clash Guard 守护", "移除本用户的订阅监听、定时任务和守护程序。不卸载 Clash Verge Rev，不删除订阅或既有备份。保留节点池的话，下次安装可以继续使用。",["卸载并保留节点池","取消","卸载并删除节点池"])
if choice != 0 && choice != 2 {exit(0)}
if choice==2 && dialog("确定删除当前历史节点池？", "将删除守护保存的历史候选、地区快照和淘汰记录，不能自动撤销。原始订阅和备份中的历史副本不会被删除。",["取消","确认卸载并删除"],true) != 1 {exit(0)}
let p=Process();p.executableURL=Bundle.main.url(forResource:"guard-core",withExtension:nil);p.arguments=["uninstall",choice==2 ? "delete-pool":"keep-pool"]
let pipe=Pipe();p.standardOutput=pipe;p.standardError=pipe
func run() throws {
    try p.run();let data=pipe.fileHandleForReading.readDataToEndOfFile();p.waitUntilExit(); let text=String(decoding:data,as:UTF8.self)
    if p.terminationStatus != 0 { _=dialog("卸载未完成",String(text.suffix(1600)),["关闭"],true); exit(1) }
    var note="";let url=Bundle.main.bundleURL.standardizedFileURL;let installed=fm.homeDirectoryForCurrentUser.appendingPathComponent("Applications/卸载 Clash Guard.app").standardizedFileURL
    if url.path==installed.path { do {try fm.trashItem(at:url,resultingItemURL:nil)} catch {note="\n卸载入口未能移入废纸篓，可手动移除。"} }
    _=dialog("守护已卸载",text+(choice==2 ? "当前历史池已删除。":"历史池已保留。")+note,["关闭"])
}
do {try run()} catch { _=dialog("无法启动卸载程序",error.localizedDescription,["关闭"],true); exit(1) }
