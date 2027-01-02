package main

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

// A receipt records managed script names and the digest of their static code,
// never a subscription URL or a copy of the pool. Only plain script basenames
// under the current profiles directory may be restored.
const receiptName = "guard-install-receipt.json"
const passthrough = "function main(config) { return config; }\n"

func skeleton(s string) string { return sum([]byte(auto.ReplaceAllString(s, "/* managed */"))) }
func installReceipt(scriptPath, orig, installed string) []byte {
	m := state(join(work, receiptName))
	scripts := obj(m["scripts"])
	if scripts == nil {
		scripts = M{}
	}
	name := filepath.Base(scriptPath)
	restore := passthrough
	if old := obj(scripts[name]); old != nil && txt(old["static"]) == skeleton(orig) {
		restore = txt(old["restore"])
	} else if len(blocks(orig)) == 0 && strings.TrimSpace(orig) != "" {
		restore = orig
	}
	scripts[name] = M{"static": skeleton(installed), "restore": restore}
	return jsonb(M{"version": 1, "scripts": scripts})
}

// Reject symbolic links/junctions anywhere below the user's home, missing
// files are fine for an interrupted uninstall. Never recursively remove roots.
func scoped(root, path string) {
	rel, e := filepath.Rel(root, path)
	if e != nil || rel == "." || rel == ".." || strings.HasPrefix(rel, ".."+string(os.PathSeparator)) || filepath.IsAbs(rel) {
		fail("卸载路径不在允许范围内")
	}
	cur := root
	for _, part := range strings.Split(rel, string(os.PathSeparator)) {
		cur = join(cur, part)
		i, e := os.Lstat(cur)
		if os.IsNotExist(e) {
			return
		}
		ck(e)
		if i.Mode()&os.ModeSymlink != 0 || (!i.Mode().IsRegular() && !i.IsDir()) {
			fail("遇到链接或特殊文件，卸载已停止：" + filepath.Base(cur))
		}
		resolved, e := filepath.EvalSymlinks(cur)
		ck(e)
		base := must(filepath.EvalSymlinks(root))
		r := must(filepath.Rel(root, cur))
		if !os.SameFile(must(os.Stat(join(base, r))), must(os.Stat(resolved))) || !strings.EqualFold(filepath.Clean(resolved), filepath.Clean(join(base, r))) {
			fail("拒绝重定向的卸载路径")
		}
	}
}
func plainTarget(root, path string) {
	scoped(root, path)
	i, e := os.Lstat(path)
	if os.IsNotExist(e) {
		return
	}
	ck(e)
	if !i.Mode().IsRegular() {
		fail("目标不是普通文件：" + filepath.Base(path))
	}
}
func removeOne(path string) {
	if e := os.Remove(path); e != nil && !os.IsNotExist(e) {
		panic(e)
	}
}
func uninstallFiles(purge bool, stop func()) {
	if filepath.Clean(work) != join(home, ".local/share/clash-guard") || filepath.Clean(st) != join(home, ".local/share/clash-guard-state") {
		fail("非标准工作目录，拒绝自动删除")
	}
	scoped(home, work)
	scoped(home, st)
	wl := join(st, "worker.lock")
	tl := join(work, ".safe-country-update.lock")
	plainTarget(home, wl)
	plainTarget(home, tl)
	// Acquire both before touching OS registration, other processes or files.
	defer lock(wl)()
	defer lock(tl)()
	files := []string{join(work, ".subscription-trigger-state.json"), join(st, "force-maintain"), join(st, "worker-state.json"), join(st, "status.json"), join(work, "clash-guard-runtime.json"), join(work, "clash-guard-required-config.json"), join(work, winBinary())}
	if runtime.GOOS == "windows" {
		files = append(files, join(work, "clash-guard-watch-win.ps1"), join(work, "clash-guard-ctl.ps1"))
	} else {
		files = append(files, join(work, "guard-worker"), join(work, "clash-guard-ctl.sh"), join(home, ".local/share/background-launchers/Clash守护定时"))
	}
	if purge {
		files = append(files, poolFile(), join(work, "country-groups.json"), join(st, "pruned-nodes.json"), join(st, "dead-node-watch.json"))
	}
	receipt := join(work, receiptName)
	plainTarget(home, receipt)
	m := state(receipt)
	if m["version"] == nil {
		fail("缺少安装清单，请用此版本重新安装后再卸载")
	}
	scripts := obj(m["scripts"])
	if len(scripts) == 0 {
		fail("安装清单无效，已停止")
	}
	type reset struct{ path, old, next string }
	var edits []reset
	for name, v := range scripts {
		if filepath.Base(name) != name || strings.ContainsAny(name, "/\\:") || !strings.HasSuffix(name, ".js") {
			fail("安装清单脚本名无效")
		}
		p := join(verge, "profiles", name)
		plainTarget(home, p)
		if !exists(p) {
			continue
		}
		value := string(read(p))
		record := obj(v)
		orig := txt(record["restore"])
		if value == orig {
			continue
		}
		if skeleton(value) != txt(record["static"]) {
			fmt.Println("已保留用户修改过的分组脚本：" + name)
			continue
		}
		edits = append(edits, reset{p, value, orig})
	}
	for _, p := range files {
		plainTarget(home, p)
	}
	stop()
	for _, v := range edits {
		if string(read(v.path)) != v.old {
			fail("脚本在卸载期间发生变化，已保留")
		}
		atomic(v.path, []byte(v.next), 0600)
	}
	for _, p := range files {
		removeOne(p)
	}
	removeOne(receipt)
	fmt.Println("Clash Guard 后台已注销。原始订阅、日志和既有备份未删除。请在 Clash Verge Rev 重新加载配置以应用脚本变化。")
}
func stopMacGuard() {
	app := join(home, "Applications/Clash守护定时.app")
	reg := join(app, "Contents/MacOS/registrar")
	plainTarget(home, reg)
	job := fmt.Sprintf("gui/%d/com.clashguard.agent", os.Getuid())
	absent := func() bool {
		b, e := exec.Command("/bin/launchctl", "print", job).CombinedOutput()
		if e == nil {
			return false
		}
		if strings.Contains(string(b), "Could not find service") {
			return true
		}
		fail("无法核实系统后台项状态")
		return false
	}
	if exists(reg) {
		id := must(exec.Command("/usr/bin/plutil", "-extract", "CFBundleIdentifier", "raw", "-o", "-", join(app, "Contents/Info.plist")).Output())
		if strings.TrimSpace(string(id)) != "com.clashguard.agent" {
			fail("注册应用标识不匹配")
		}
		status := string(must(exec.Command(reg, "status").Output()))
		if !strings.Contains(status, "notRegistered(0)") && !strings.Contains(status, "notFound(3)") {
			cmd(reg, "unregister")
		}
	}
	for i := 0; i < 25; i++ {
		if absent() {
			break
		}
		time.Sleep(200 * time.Millisecond)
	}
	if !absent() {
		fail("后台项尚未退出，未清理程序文件")
	}
	if exists(app) {
		if !exists(reg) {
			fail("注册应用不完整，未移除")
		} // Move the identified bundle to the user's Trash, not its parent.
		cmd("/usr/bin/osascript", "-l", "JavaScript", "-e", `ObjC.import('Foundation'); function run(a){var u=$.NSURL.fileURLWithPath(a[0]); if (!$.NSFileManager.defaultManager.trashItemAtURLResultingItemURLError(u,null,null)) throw Error('无法移至废纸篓')}`, app)
	}
}

const stopTasks = `$ErrorActionPreference='Stop';$svc=New-Object -ComObject Schedule.Service;$svc.Connect();$folder=$svc.GetFolder('\');$work=Join-Path $HOME '.local\share\clash-guard';$watch=Join-Path $work 'clash-guard-watch-win.ps1';$core=Join-Path $work 'guard-core.exe';$list=@($folder.GetTasks(1)|Where-Object {$_.Name -in 'ClashGuard','ClashGuardWatch'});foreach($t in $list){$a=$t.Definition.Actions.Item(1);if($t.Definition.Actions.Count -ne 1 -or [IO.Path]::GetFullPath($a.WorkingDirectory) -ne [IO.Path]::GetFullPath($work)){throw 'Task ownership mismatch'};if($t.Name -eq 'ClashGuard' -and ($a.Path -ne $core -or $a.Arguments -ne 'once')){throw 'Unknown maintenance action'};if($t.Name -eq 'ClashGuardWatch' -and ($a.Path -ne (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') -or !$a.Arguments.EndsWith(('"'+$watch+'"'),[StringComparison]::OrdinalIgnoreCase))){throw 'Unknown watcher action'}};foreach($t in $list){$t.Enabled=$false;if($t.GetInstances(0).Count){$t.Stop(0)};for($i=0;$i -lt 50 -and $t.GetInstances(0).Count;$i++){Start-Sleep -Milliseconds 100};if($t.GetInstances(0).Count){throw 'Task still running'};$folder.DeleteTask($t.Name,0)};if(@($folder.GetTasks(1)|Where-Object {$_.Name -in 'ClashGuard','ClashGuardWatch'}).Count){throw 'Task removal unconfirmed'}`

func uninstall(mode string) {
	if mode != "keep-pool" && mode != "delete-pool" {
		fail("必须选择保留或删除节点池")
	}
	e := safe(func() {
		uninstallFiles(mode == "delete-pool", func() {
			if runtime.GOOS == "darwin" {
				stopMacGuard()
			} else if runtime.GOOS == "windows" {
				cmd(join(os.Getenv("SystemRoot"), "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", stopTasks)
			} else {
				fail("不支持此系统")
			}
		})
	})
	if errors.Is(e, errDeferred) {
		panic(fmt.Errorf("守护正在维护，请等本轮结束后重试；未中断正在执行的维护：%w", errDeferred))
	}
	ck(e)
}
