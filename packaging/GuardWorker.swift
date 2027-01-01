import Foundation
import CryptoKit
import Darwin

// One launchd invocation; never poll while idle. The existing transaction owns its own
// lock, deadlines, probe-process cleanup and rollback. Only it commits a verified hash.
typealias Dict = [String: Any]
let env = ProcessInfo.processInfo.environment
let fm = FileManager.default
let home = URL(fileURLWithPath: env["HOME"] ?? NSHomeDirectory())
func dir(_ key: String, _ fallback: URL) -> URL { env[key].map { URL(fileURLWithPath:$0) } ?? fallback }
let work = dir("CLASH_GUARD_WORK", home.appendingPathComponent(".local/share/clash-guard"))
let state = dir("CLASH_GUARD_STATE", home.appendingPathComponent(".local/share/clash-guard-state"))
let verge = dir("CLASH_VERGE_DIR", home.appendingPathComponent("Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"))
let trigger = work.appendingPathComponent(".subscription-trigger-state.json"), worker = state.appendingPathComponent("worker-state.json"), status = state.appendingPathComponent("status.json"), force = state.appendingPathComponent("force-maintain")
func exists(_ u: URL) -> Bool { fm.fileExists(atPath:u.path) }
func read(_ u: URL) -> Dict { guard let d = try? Data(contentsOf:u), let j = try? JSONSerialization.jsonObject(with:d) as? Dict else {return [:]}; return j }
func write(_ u: URL, _ d: Dict) throws { try JSONSerialization.data(withJSONObject:d, options:[.sortedKeys]).write(to:u,options:.atomic) }
func now() -> Double { Date().timeIntervalSince1970 }
func stamp() -> String { let f=DateFormatter(); f.locale=Locale(identifier:"en_US_POSIX"); f.dateFormat="yyyy-MM-dd HH:mm:ss";return f.string(from:Date()) }
func seconds(_ d:Dict, _ key:String)->Double { (d[key] as? NSNumber)?.doubleValue ?? 0 }
func digest(_ u:URL) throws -> String { SHA256.hash(data:try Data(contentsOf:u)).map{String(format:"%02x",$0)}.joined() }
func trimLogs() throws {
    for (name,cap) in [("guard.log",580000),("guard.out.log",210000),("guard.err.log",210000)] {
        let u=state.appendingPathComponent(name); guard exists(u) else {continue}; let f=try FileHandle(forUpdating:u); defer {try? f.close()}; let end=try f.seekToEnd(); if end <= cap {continue}; try f.seek(toOffset:end-UInt64(cap/2)); let tail=try f.readToEnd() ?? Data();try f.truncate(atOffset:0);try f.seek(toOffset:0);try f.write(contentsOf:tail)
    }
}
func log(_ msg:String) throws { let u=state.appendingPathComponent("guard.log");if !exists(u){fm.createFile(atPath:u.path,contents:nil)};let f=try FileHandle(forWritingTo:u);defer{try? f.close()};try f.seekToEnd();try f.write(contentsOf:Data("[\(stamp())] \(msg)\n".utf8));try trimLogs() }
func alive()->Bool {
    for n in ["config.yaml","clash-verge.yaml"] {
        guard let txt=try? String(contentsOf:verge.appendingPathComponent(n),encoding:.utf8) else {continue};var cfg=[String:String]()
        for l in txt.split(separator:"\n") where l.first?.isWhitespace == false {
            let a=l.split(separator:":",maxSplits:1,omittingEmptySubsequences:false);if a.count==2 {cfg[String(a[0])]=String(a[1]).trimmingCharacters(in:.whitespacesAndNewlines).trimmingCharacters(in:CharacterSet(charactersIn:"\"'"))}
        }
        var args=["-q","--silent","--fail","--max-time","3","--max-filesize","16384","--noproxy","*"];let secret=cfg["secret"] ?? ""
        if let sock=cfg["external-controller-unix"], !sock.isEmpty {args += ["--unix-socket",sock,"http://localhost/version"]}
        else if let addr=cfg["external-controller"], !addr.isEmpty {guard let colon=addr.lastIndex(of:":"),let port=UInt16(addr[addr.index(after:colon)...]),port>0 else{return false};let host=String(addr[..<colon]);guard ["localhost","127.0.0.1","0.0.0.0","[::1]","[::]"].contains(host) else{return false};args += ["http://\(host.hasPrefix("[") ? "[::1]" : "127.0.0.1"):\(port)/version"]} else {continue}
        let p=Process(), output=Pipe(), input=Pipe();p.executableURL=URL(fileURLWithPath:"/usr/bin/curl");p.standardOutput=output;p.standardError=FileHandle.nullDevice;p.standardInput=input
        guard secret.utf8.count<4096 && !secret.contains("\r") && !secret.contains("\n") else{return false};if !secret.isEmpty {args += ["-H","@-"]};p.arguments=args
        do {try p.run();if !secret.isEmpty {try input.fileHandleForWriting.write(contentsOf:Data("Authorization: Bearer \(secret)\n".utf8))};try input.fileHandleForWriting.close();let d=output.fileHandleForReading.readDataToEndOfFile();p.waitUntilExit();return p.terminationStatus==0 && (((try? JSONSerialization.jsonObject(with:d)) as? Dict)?["version"] as? String)?.hasPrefix("v")==true} catch {return false}
    };return false
}
func run(_ remote:URL, _ core:String) throws -> Int32 {
    try fm.createDirectory(at:state,withIntermediateDirectories:true)
    let fd=open(state.appendingPathComponent("worker.lock").path,O_RDWR|O_CREAT|O_CLOEXEC,0o600);guard fd >= 0 else {throw POSIXError(.EACCES)};defer{close(fd)}
    if flock(fd,LOCK_EX|LOCK_NB) != 0 {if errno==EWOULDBLOCK{return 0};throw POSIXError(.EIO)}
    try trimLogs();var w=read(worker), st=read(status);let online=alive();st["clash_alive"]=online;st["guard_active"]=online;st["checked_at"]=stamp();st["agent_label"]="com.clashguard.agent";st["engine"]="swift";try write(status,st)
    let forced=exists(force);guard online else{return forced ? 1:0};guard exists(remote) else {return 0};var main=read(trigger);let hash=try digest(remote)
    // This narrow bridge does not decide whether or when to start maintenance.
    func execute(_ action:String)throws -> Int32 {let p=Process();p.executableURL=URL(fileURLWithPath:core);p.currentDirectoryURL=work;p.arguments=[action == "prune" ? "prune-auto" : action];p.environment=env.merging(["CLASH_GUARD_EXPECT_SUB":remote.path]){_,n in n};try p.run();p.waitUntilExit();return p.terminationStatus}
    if !forced && main["hash"] == nil {let recovered=exists(work.appendingPathComponent("country-groups.json")) && exists(work.appendingPathComponent("node-pool.json"));main["hash"]=recovered ? "state-recovered":hash;try write(trigger,main);if !recovered{return try execute("prune")}}
    let changed=main["hash"] as? String != hash
    let t=now();let clock=Calendar.current.dateComponents([.hour,.minute],from:Date());let minutes=(clock.hour ?? 0)*60+(clock.minute ?? 0)
    let lastFull=seconds(main,main["last_full_at"] == nil ? "last_success_at":"last_full_at")
    let due=minutes>=750 && t-lastFull>=604800 && t-seconds(w,"last_schedule_attempt_at")>1800
    if !forced && !changed && !due {return try execute("prune")}
    let increment=changed && !forced;var target=hash
    if increment {
        if w["last_failed_hash"] as? String==hash && t-seconds(w,"last_failed_at")<1800{return 0}
        let start=ProcessInfo.processInfo.systemUptime;var stable=start
        while true {Thread.sleep(forTimeInterval:5);let up=ProcessInfo.processInfo.systemUptime;let on=alive();if !on {stable=up} else {guard exists(remote) else{return 0};let h=try digest(remote);if h != target {target=h;stable=up}};if up-stable>=20{break};if up-start>=180{if !on{return 0};break}}
    }
    let action=increment ? "incremental":"full";try log(increment ? "检测到订阅更新，触发国家组安全维护（Swift）":"启动完整维护（Swift）")
    var rc:Int32=75
    for i in 0..<(increment ? 3:1) {if !alive(){break};if increment {let latest=try digest(remote);if latest != target {Thread.sleep(forTimeInterval:5);guard try digest(remote)==latest else {break};target=latest}};rc=try execute(action);if rc != 75 || !increment || i==2{break};Thread.sleep(forTimeInterval:20)}
    if forced && rc==0 {try fm.removeItem(at:force)}
    if !forced && !increment {w["last_schedule_attempt_at"]=now()}
    if increment {if rc != 0 && rc != 75 {w["last_failed_at"]=now();w["last_failed_hash"]=target} else {w.removeValue(forKey:"last_failed_at");w.removeValue(forKey:"last_failed_hash")}}
    let name=forced ? "手动立即维护":increment ? "订阅更新维护":"周期性完整重测";w["last_action"]=name;w["last_action_at"]=now();w["last_result"]=rc==0 ? "成功":rc==75 ? "延后(保留触发)":"失败(保留触发)";try write(worker,w);for k in ["last_action","last_action_at","last_result"]{st[k]=w[k]};st["last_success_at"]=read(trigger)["last_success_at"];try write(status,st);return rc
}
let a=Array(CommandLine.arguments.dropFirst());guard a.count==2 && a.allSatisfy({$0.hasPrefix("/")}) else {fputs("usage: guard-worker /subscription /guard-core\n",stderr);exit(2)}
do {exit(try run(URL(fileURLWithPath:a[0]),a[1]))} catch {fputs("后台检查失败：\(error.localizedDescription)\n",stderr);exit(1)}
