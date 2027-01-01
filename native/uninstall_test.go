package main

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

func uninstallFixture(t *testing.T) (string, string) {
	t.Helper()
	oldH, oldW, oldS, oldV := home, work, st, verge
	t.Cleanup(func() { home, work, st, verge = oldH, oldW, oldS, oldV })
	home = must(filepath.EvalSymlinks(t.TempDir()))
	work = join(home, ".local/share/clash-guard")
	st = join(home, ".local/share/clash-guard-state")
	verge = join(home, "client")
	p := join(verge, "profiles/demo.js")
	tpl := string(read("../templates/profile-enhancement.template.js"))
	atomic(p, []byte(tpl), 0600)
	atomic(join(work, receiptName), installReceipt(p, passthrough, tpl), 0600)
	atomic(join(work, winBinary()), []byte("test core"), 0700)
	for _, f := range []string{poolFile(), join(work, "country-groups.json"), join(st, "pruned-nodes.json"), join(st, "dead-node-watch.json"), join(st, "install-backup-test/old"), join(verge, "profiles/demo.yaml"), join(work, "unrelated.txt")} {
		atomic(f, []byte("unchanged"), 0600)
	}
	return p, tpl
}
func TestUninstallModes(t *testing.T) {
	for _, purge := range []bool{false, true} {
		t.Run(map[bool]string{false: "keep", true: "purge"}[purge], func(t *testing.T) {
			p, tpl := uninstallFixture(t)
			atomic(p, []byte(replace(tpl, "POOL PROXIES", assignment("POOL_PROXIES", []M{{"name": "fixture"}}))), 0600)
			stopped := false
			uninstallFiles(purge, func() { stopped = true })
			if !stopped || exists(join(work, winBinary())) || exists(join(work, receiptName)) || string(read(p)) != passthrough {
				t.Fatal("uninstall incomplete")
			}
			for _, f := range []string{poolFile(), join(work, "country-groups.json"), join(st, "pruned-nodes.json"), join(st, "dead-node-watch.json")} {
				if exists(f) == purge {
					t.Fatal(f)
				}
			}
			for _, f := range []string{join(work, "unrelated.txt"), join(st, "install-backup-test/old"), join(verge, "profiles/demo.yaml")} {
				if string(read(f)) != "unchanged" {
					t.Fatal("unrelated data changed")
				}
			}
		})
	}
}
func TestInstallBusyBeforeBackup(t *testing.T) {
	for _, which := range []string{"worker", "transaction"} {
		t.Run(which, func(t *testing.T) {
			p, tmpl := uninstallFixture(t)
			backup := join(home, "new-backups")
			t.Setenv("CLASH_GUARD_BACKUP_DIR", backup)
			f := join(st, "worker.lock")
			if which == "transaction" {
				f = join(work, ".safe-country-update.lock")
			}
			defer lock(f)()
			e := safe(func() { run([]string{"install", join(home, "missing-media")}) })
			if !errors.Is(e, errDeferred) || exists(backup) || string(read(p)) != tmpl {
				t.Fatal("busy install not stopped at preflight", e)
			}
		})
	}
}
func TestUninstallBusyOrRegistrationFailure(t *testing.T) {
	p, tpl := uninstallFixture(t)
	release := lock(join(st, "worker.lock"))
	e := safe(func() { uninstallFiles(true, func() { t.Fatal("stopped while busy") }) })
	release()
	if !errors.Is(e, errDeferred) {
		t.Fatal(e)
	}
	if safe(func() { uninstallFiles(true, func() { fail("registration failure") }) }) == nil || !exists(poolFile()) || !exists(join(work, winBinary())) || string(read(p)) != tpl {
		t.Fatal("partial deletion")
	}
}
func TestUninstallCustomAndLinks(t *testing.T) {
	p, tpl := uninstallFixture(t)
	atomic(p, []byte(tpl+"\n// user edit"), 0600)
	if e := os.Symlink(p, join(work, "clash-guard-runtime.json")); e == nil {
		if safe(func() { uninstallFiles(true, func() { t.Fatal("link not blocked") }) }) == nil {
			t.Fatal("expected error")
		}
		ck(os.Remove(join(work, "clash-guard-runtime.json")))
	}
	uninstallFiles(false, func() {})
	if string(read(p)) != tpl+"\n// user edit" {
		t.Fatal("custom script overwritten")
	}
}
