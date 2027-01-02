package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/xml"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"time"
	"unicode/utf16"
)

func winBinary() string {
	if runtime.GOOS == "windows" {
		return "guard-core.exe"
	}
	return "guard-core"
}
func escaped(s string) string {
	var b bytes.Buffer
	ck(xml.EscapeText(&b, []byte(s)))
	return b.String()
}
func cmd(name string, args ...string) {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	p := quietChild(exec.CommandContext(ctx, name, args...))
	p.Stdout = os.Stdout
	p.Stderr = os.Stderr
	ck(p.Run())
}
func winRegister(src string) {
	// whoami may emit OEM bytes, corrupting non-ASCII account names in task XML.
	user := strings.TrimSpace(string(must(quietChild(exec.Command(join(os.Getenv("SystemRoot"), "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", `[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false);[Console]::Write([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)`)).Output())))
	for _, item := range [][3]string{{"ClashGuard", "clash-guard-task.xml.example", join(work, winBinary())}, {"ClashGuardWatch", "clash-guard-watch.xml.example", join(work, "clash-guard-watch-win.ps1")}} {
		v := string(read(join(src, "templates", item[1])))
		v = strings.NewReplacer("__USER__", escaped(user), "__WORK__", escaped(work), "__WORKER__", escaped(item[2]), "__POWERSHELL__", escaped(join(os.Getenv("SystemRoot"), "System32/WindowsPowerShell/v1.0/powershell.exe")), "__PYTHON__", escaped(item[2])).Replace(v)
		if item[0] == "ClashGuard" {
			v = strings.Replace(v, `<Arguments>"`+escaped(item[2])+`" --once</Arguments>`, `<Arguments>once</Arguments>`, 1)
		}
		tmp := must(os.CreateTemp("", "clash-guard-task-*.xml"))
		defer os.Remove(tmp.Name())
		ck(binaryWrite(tmp, v))
		ck(tmp.Close())
		if item[0] == "ClashGuardWatch" {
			quietChild(exec.Command("schtasks", "/End", "/TN", item[0])).Run()
		}
		cmd("schtasks", "/Create", "/TN", item[0], "/XML", tmp.Name(), "/F")
	}
	cmd("schtasks", "/Run", "/TN", "ClashGuardWatch")
	// /Run acknowledges a request, not that the listener survived startup.
	cmd(join(os.Getenv("SystemRoot"), "System32/WindowsPowerShell/v1.0/powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", `$ErrorActionPreference='Stop';$w=Join-Path $HOME '.local\share\clash-guard';$s=New-Object -ComObject Schedule.Service;$s.Connect();$r=$s.GetFolder('\');$a=$r.GetTask('ClashGuard');$b=$r.GetTask('ClashGuardWatch');if(!$a.Enabled -or !$b.Enabled -or $a.Definition.Actions.Item(1).Path -ne (Join-Path $w 'guard-core.exe') -or $b.Definition.Actions.Item(1).WorkingDirectory -ne $w){throw 'Registration check failed'};for($i=0;$i -lt 30 -and $b.State -ne 4;$i++){Start-Sleep -Milliseconds 250};Start-Sleep -Seconds 2;if($b.State -ne 4){throw 'Subscription watcher did not remain running'}`)
}
func binaryWrite(f *os.File, s string) error {
	v := append([]uint16{0xfeff}, utf16.Encode([]rune(s))...)
	return binary.Write(f, binary.LittleEndian, v)
}
func prepare(orig, tmpl string) string {
	if strings.TrimSpace(orig) == "" {
		return tmpl
	}
	a, b := blocks(orig), blocks(tmpl)
	if len(a) == len(b) && len(a) > 0 {
		for k, v := range b {
			if a[k] == "" {
				fail("自定义脚本：缺少标准区块")
			}
			tmpl = strings.Replace(tmpl, v, a[k], 1)
		}
		return tmpl
	}
	clean := regexp.MustCompile(`(?s)/\*.*?\*/|(?m)^\s*//[^\n]*`).ReplaceAllString(orig, "")
	if regexp.MustCompile(`^\s*function\s+main\s*\(\s*config(?:\s*,\s*profileName)?\s*\)\s*\{\s*return\s+config\s*;?\s*\}\s*$`).MatchString(clean) {
		return tmpl
	}
	fail("当前订阅绑定了自定义脚本，拒绝覆盖")
	return ""
}
func install(src string) {
	func() {
		// Test both locks before reading mutable inputs or creating a backup. Release
		// before registering/kickstarting so the first worker can acquire them.
		defer lock(join(st, "worker.lock"))()
		defer lock(join(work, ".safe-country-update.lock"))()
		installLocked(src)
	}()
	registerInstalled(src)
}
func installLocked(src string) {
	a := active()
	sub := yamlMap(a.sub)
	if runtime.GOOS == "windows" {
		_ = mainCtrl()
	} // Discovery verifies /version before writing any install files.
	kernel()
	tmpl := string(read(join(src, "templates/profile-enhancement.template.js")))
	orig := ""
	if exists(a.js) {
		orig = string(read(a.js))
	}
	script := prepare(orig, tmpl)
	render(script, sub)
	backup := opt("CLASH_GUARD_BACKUP_DIR", st)
	if !filepath.IsAbs(backup) {
		fail("备份位置必须为绝对路径")
	}
	ck(os.MkdirAll(backup, 0700))
	backup = must(os.MkdirTemp(backup, "install-backup-"))
	fmt.Println("本次备份文件夹：" + backup)
	ck(os.MkdirAll(work, 0700))
	{
		ch := []change{{join(work, receiptName), installReceipt(a.js, orig, script), 0600}, {join(work, winBinary()), read(join(src, "bin", winBinary())), 0755}, {a.js, []byte(script), 0600}, {join(work, "clash-guard-runtime.json"), jsonb(M{"subscription": a.sub, "engine": "native"}), 0600}}
		files := []string{"clash-guard-ctl.sh"}
		if runtime.GOOS == "darwin" {
			ch = append(ch, change{join(work, "guard-worker"), read(join(src, "bin/guard-worker")), 0755})
		}
		if runtime.GOOS == "windows" {
			files = []string{"clash-guard-ctl.ps1", "clash-guard-watch-win.ps1"}
		}
		for _, f := range files {
			ch = append(ch, change{join(work, f), read(join(src, f)), 0755})
		}
		if !exists(join(work, "clash-guard-required-config.json")) {
			ch = append(ch, change{join(work, "clash-guard-required-config.json"), read(join(src, "config.example.json")), 0600})
		}
		if !exists(join(work, "country-groups.json")) {
			ch = append(ch, change{join(work, ".subscription-trigger-state.json"), jsonb(M{"hash": "needs-rebuild"}), 0600})
		}
		ck(commit(ch, backup, func() {}, func() {}))
	}
}
func registerInstalled(src string) {
	if runtime.GOOS == "windows" {
		winRegister(src)
	} else {
		cmd("/bin/bash", join(src, "build-registrar-app.sh"), txt(state(join(work, "clash-guard-runtime.json"))["subscription"]))
		cmd("/bin/launchctl", "kickstart", fmt.Sprintf("gui/%d/com.clashguard.agent", os.Getuid()))
	}
	fmt.Println("安装完成。")
}
func winOnce() {
	defer lock(join(st, "worker.lock"))()
	t := time.Now()
	p := active()
	c := mainCtrl()
	alive := c.alive()
	statusPath := join(st, "status.json")
	status := state(statusPath)
	status["clash_alive"] = alive
	status["guard_active"] = alive
	status["engine"] = "native"
	status["checked_at"] = t.Format(time.DateTime)
	atomic(statusPath, jsonb(status), 0600)
	if !alive {
		return
	}
	wp := join(st, "worker-state.json")
	w := state(wp)
	mp := join(work, ".subscription-trigger-state.json")
	m := state(mp)
	force := join(st, "force-maintain")
	forced := exists(force)
	h := sum(read(p.sub))
	if m["hash"] == nil && !forced {
		if exists(poolFile()) && exists(join(work, "country-groups.json")) {
			m["hash"] = "state-recovered"
		} else {
			m["hash"] = h
		}
		atomic(mp, jsonb(m), 0600)
	}
	inc := m["hash"] != h && !forced
	last := m["last_full_at"]
	if last == nil {
		last = m["last_success_at"]
	}
	due := t.Hour()*60+t.Minute() >= 750 && t.Unix()-epoch(last) >= 604800 && t.Unix()-epoch(w["last_schedule_attempt_at"]) > 1800
	if !inc && !forced && !due {
		prune(false, false)
		return
	}
	if inc {
		if w["last_failed_hash"] == h && t.Unix()-epoch(w["last_failed_at"]) < 1800 {
			return
		}
		start, stable := time.Now(), time.Now()
		for time.Since(stable) < 20*time.Second {
			time.Sleep(5 * time.Second)
			if !c.alive() {
				panic(errDeferred)
			}
			v := sum(read(p.sub))
			if v != h {
				h = v
				stable = time.Now()
			}
			if time.Since(start) >= 180*time.Second {
				panic(errDeferred)
			}
		}
	}
	var e error
	for i := 0; i < 3; i++ {
		e = safe(func() { maintenance(!inc) })
		if !inc || !errors.Is(e, errDeferred) || i == 2 {
			break
		}
		time.Sleep(20 * time.Second)
	}
	if !inc && !forced {
		w["last_schedule_attempt_at"] = time.Now().Unix()
	}
	if inc && e != nil && !errors.Is(e, errDeferred) {
		w["last_failed_at"] = time.Now().Unix()
		w["last_failed_hash"] = h
	} else if e == nil {
		delete(w, "last_failed_at")
		delete(w, "last_failed_hash")
	}
	if forced && e == nil {
		ck(os.Remove(force))
	}
	w["last_action_at"] = time.Now().Unix()
	w["last_result"] = "成功"
	if e != nil {
		w["last_result"] = "延后或失败"
	}
	atomic(wp, jsonb(w), 0600)
	ck(e)
}
func run(args []string) {
	if len(args) == 0 {
		fail("缺少操作")
	}
	switch args[0] {
	case "uninstall":
		if len(args) != 2 {
			fail("必须选择节点池的处理方式")
		}
		uninstall(args[1])
	case "install":
		if len(args) != 2 {
			fail("缺少安装源目录")
		}
		if e := safe(func() { install(args[1]) }); errors.Is(e, errDeferred) {
			panic(fmt.Errorf("守护正在维护节点，安装暂缓；没有替换文件，请稍后再试：%w", e))
		} else {
			ck(e)
		}
	case "subscription":
		fmt.Println(active().sub)
	case "selftest":
		c := M{"proxies": []M{{"type": "http", "name": "demo", "server": "localhost", "port": 1}}, "proxy-groups": []M{}, "rules": []string{"MATCH,DIRECT"}}
		if len(args) != 2 {
			fail("请提供模板路径")
		}
		render(string(read(args[1])), c)
		fmt.Println("OK")
	case "verify", "自检":
		a := active()
		out := render(string(read(a.js)), yamlMap(a.sub))
		fmt.Printf("自检通过：%d 节点 / %d 组 / %d 规则\n", len(objs(out["proxies"])), len(objs(out["proxy-groups"])), len(arr(out["rules"])))
	case "status", "状态":
		fmt.Println(string(jsonb(state(join(st, "status.json")))))
	case "pool", "历史池":
		for _, e := range sortedEntries(loadPool()) {
			fmt.Println(e["loc"], e["delay_ms"], e["name"], e["fingerprint"])
		}
	case "pool-remove", "移除历史", "pool-allow", "解除排除":
		if len(args) != 2 {
			fail("需要指纹")
		}
		poolEdit(args[1], args[0] == "pool-allow" || args[0] == "解除排除")
	case "once", "单次", "--once":
		winOnce()
	case "prune-auto":
		prune(false, false)
	case "prune", "清理", "dryrun", "演练":
		prune(true, args[0] == "dryrun" || args[0] == "演练")
	case "incremental", "full":
		maintenance(args[0] == "full")
	case "log", "日志":
		n := 30
		if len(args) > 1 {
			n = max(1, min(num(args[1]), 10000))
		}
		l := strings.Split(strings.TrimSpace(string(read(join(st, "guard.log")))), "\n")
		fmt.Println(strings.Join(l[max(0, len(l)-n):], "\n"))
	default:
		fail("未知操作: " + args[0])
	}
}
func main() {
	if e := safe(func() { run(os.Args[1:]) }); e != nil {
		fmt.Fprintln(os.Stderr, "操作未完成：", e)
		if errors.Is(e, errNoWindowsController) {
			os.Exit(81)
		}
		if errors.Is(e, errDeferred) {
			os.Exit(75)
		}
		os.Exit(1)
	}
}
