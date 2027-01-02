package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/dop251/goja"
	"github.com/gofrs/flock"
	"gopkg.in/yaml.v3"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"time"
)

type M = map[string]any

const smart = "🚦 智能出口"
const fallback = "🌐 全局兜底"

var selectors = []string{"🚀 节点选择", "🐟 漏网之鱼", "☁️ CloudFlareCDN"}
var join = filepath.Join
var errDeferred = errors.New("维护延后；订阅、运行配置或内核状态发生变化")

func ck(e error) {
	if e != nil {
		panic(e)
	}
}
func fail(msg string)            { panic(errors.New(msg)) }
func must[T any](v T, e error) T { ck(e); return v }
func safe(fn func()) (e error) {
	defer func() {
		if v := recover(); v != nil {
			if x, ok := v.(error); ok {
				e = x
			} else {
				e = fmt.Errorf("%v", v)
			}
		}
	}()
	fn()
	return
}
func txt(v any) string {
	if v == nil {
		return ""
	}
	return fmt.Sprint(v)
}
func num(v any) int     { n, _ := strconv.Atoi(txt(v)); return n }
func epoch(v any) int64 { f, _ := strconv.ParseFloat(txt(v), 64); return int64(f) }
func arr(v any) []any {
	switch a := v.(type) {
	case []any:
		return a
	case []M:
		r := make([]any, len(a))
		for i := range a {
			r[i] = a[i]
		}
		return r
	case []string:
		r := make([]any, len(a))
		for i := range a {
			r[i] = a[i]
		}
		return r
	}
	return nil
}
func objs(v any) []M {
	r := []M{}
	for _, a := range arr(v) {
		m, ok := a.(M)
		if !ok {
			fail("配置中存在无效对象")
		}
		r = append(r, m)
	}
	return r
}
func strs(v any) []string {
	var r []string
	for _, x := range arr(v) {
		r = append(r, txt(x))
	}
	return r
}
func has(a []string, k string) bool {
	for _, s := range a {
		if s == k {
			return true
		}
	}
	return false
}
func obj(v any) M { m, _ := v.(M); return m }
func keys[V any](m map[string]V) []string {
	r := make([]string, 0, len(m))
	for k := range m {
		r = append(r, k)
	}
	sort.Strings(r)
	return r
}
func exists(p string) bool { _, e := os.Stat(p); return e == nil }
func read(p string) []byte { return must(os.ReadFile(p)) }
func jsonb(v any) []byte {
	var b bytes.Buffer
	e := json.NewEncoder(&b)
	e.SetEscapeHTML(false)
	ck(e.Encode(v))
	return bytes.TrimSuffix(b.Bytes(), []byte("\n"))
}
func decode(b []byte) M {
	var m M
	ck(json.Unmarshal(b, &m))
	if m == nil {
		fail("JSON 不是对象")
	}
	return m
}
func state(p string) M {
	if !exists(p) {
		return M{}
	}
	return decode(read(p))
}
func yamlDecode(b []byte, dest any) error { return yaml.Unmarshal(b, dest) }
func yamlMap(p string) M {
	var m M
	ck(yaml.Unmarshal(read(p), &m))
	if m == nil {
		fail("YAML 配置为空")
	}
	return m
}
func atomic(p string, b []byte, mode os.FileMode) {
	d := filepath.Dir(p)
	ck(os.MkdirAll(d, 0700))
	f := must(os.CreateTemp(d, ".guard-tmp-*"))
	defer os.Remove(f.Name())
	defer f.Close()
	ck(f.Chmod(mode))
	_, e := f.Write(b)
	ck(e)
	ck(f.Sync())
	ck(f.Close())
	ck(os.Rename(f.Name(), p))
}
func sum(b []byte) string { h := sha256.Sum256(b); return hex.EncodeToString(h[:]) }
func opt(k, d string) string {
	if s := os.Getenv(k); s != "" {
		return s
	}
	return d
}

var home = must(os.UserHomeDir())
var work = opt("CLASH_GUARD_WORK", join(home, ".local/share/clash-guard"))
var st = opt("CLASH_GUARD_STATE", join(home, ".local/share/clash-guard-state"))
var binDir = filepath.Dir(must(os.Executable()))
var verge = func() string {
	base := join(home, "Library/Application Support")
	if runtime.GOOS == "windows" {
		base = os.Getenv("APPDATA")
	}
	return opt("CLASH_VERGE_DIR", join(base, "io.github.clash-verge-rev.clash-verge-rev"))
}()

func logf(s string, a ...any) {
	ck(os.MkdirAll(st, 0700))
	p := join(st, "guard.log")
	if info, e := os.Stat(p); e == nil && info.Size() > 575000 {
		b := read(p)
		atomic(p, b[len(b)-280000:], 0600)
	}
	f := must(os.OpenFile(p, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600))
	defer f.Close()
	fmt.Fprintf(f, "[%s] %s\n", time.Now().Format("2006-01-02 15:04:05"), fmt.Sprintf(s, a...))
}
func lock(p string) func() {
	ck(os.MkdirAll(filepath.Dir(p), 0700))
	l := flock.New(p)
	if !must(l.TryLock()) {
		panic(errDeferred)
	}
	return func() { ck(l.Unlock()) }
}

type profile struct{ sub, js, remote string }

func active() profile {
	if !exists(join(verge, "profiles.yaml")) {
		fail("请先在 Clash Verge Rev 下载并选中订阅")
	}
	m := yamlMap(join(verge, "profiles.yaml"))
	items := objs(m["items"])
	for _, it := range items {
		if it["uid"] != m["current"] || it["type"] != "remote" {
			continue
		}
		sid := obj(it["option"])["script"]
		for _, sc := range items {
			if sid == nil || sc["uid"] != sid || sc["type"] != "script" {
				continue
			}
			path := func(v any, ext string) string {
				s := txt(v)
				if s != filepath.Base(s) || strings.ContainsAny(s, "/\\:") || !strings.HasSuffix(s, ext) {
					fail("订阅文件名无效")
				}
				return join(verge, "profiles", s)
			}
			return profile{path(it["file"], ".yaml"), path(sc["file"], ".js"), txt(it["url"])}
		}
		fail("当前订阅缺少 Script 扩展")
	}
	fail("请先在 Clash Verge 启用一个远程订阅")
	return profile{}
}

type controller struct {
	client       *http.Client
	base, secret string
}

func ctrl(kind, addr, secret string) controller {
	tr := &http.Transport{MaxIdleConnsPerHost: 8}
	base := "http://localhost"
	if kind == "pipe" {
		tr.DialContext = func(ctx context.Context, _, _ string) (net.Conn, error) { return dialLocalPipe(ctx, addr) }
	} else if kind == "unix" {
		tr.DialContext = func(ctx context.Context, _, _ string) (net.Conn, error) {
			return (&net.Dialer{}).DialContext(ctx, "unix", addr)
		}
	} else {
		host, port, e := net.SplitHostPort(addr)
		ck(e)
		if host == "0.0.0.0" || host == "::" {
			host = "127.0.0.1"
		}
		if host != "localhost" && (net.ParseIP(host) == nil || !net.ParseIP(host).IsLoopback()) {
			fail("控制器必须只绑定本机")
		}
		base = "http://" + net.JoinHostPort(host, port)
	}
	return controller{&http.Client{Transport: tr, Timeout: 18 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, base, secret}
}

var errNoWindowsController = errors.New("未能连接正在运行的 Clash Verge Rev；请启动客户端并启用内核后重试，无需另外开启网络端口")

func mainCtrl() controller {
	if runtime.GOOS == "windows" {
		return windowsController()
	}
	for _, n := range []string{"config.yaml", "clash-verge.yaml"} {
		p := join(verge, n)
		if !exists(p) {
			continue
		}
		m := yamlMap(p)
		if a := txt(m["external-controller-unix"]); runtime.GOOS != "windows" && a != "" {
			return ctrl("unix", a, txt(m["secret"]))
		}
		if a := txt(m["external-controller"]); a != "" {
			return ctrl("tcp", a, txt(m["secret"]))
		}
	}
	fail("找不到本机 Clash 控制器")
	return controller{}
}
func (c controller) api(method, path string, body any) (M, error) {
	var r io.Reader
	if body != nil {
		r = bytes.NewReader(jsonb(body))
	}
	req, e := http.NewRequest(method, c.base+path, r)
	if e != nil {
		return nil, e
	}
	if c.secret != "" {
		req.Header.Set("Authorization", "Bearer "+c.secret)
	}
	req.Header.Set("Content-Type", "application/json")
	resp, e := c.client.Do(req)
	if e != nil {
		return nil, e
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("本地控制器 HTTP %d", resp.StatusCode)
	}
	b, e := io.ReadAll(io.LimitReader(resp.Body, 32<<20))
	if e != nil || len(bytes.TrimSpace(b)) == 0 {
		return nil, e
	}
	var m M
	e = json.Unmarshal(b, &m)
	return m, e
}
func (c controller) alive() bool {
	m, e := c.api("GET", "/version", nil)
	return e == nil && strings.HasPrefix(txt(m["version"]), "v")
}
func (c controller) proxies() M { return obj(must(c.api("GET", "/proxies", nil))["proxies"]) }
func (c controller) set(g, n string) {
	_, e := c.api("PUT", "/proxies/"+url.PathEscape(g), M{"name": n})
	ck(e)
}
func (c controller) reload(p string) { _, e := c.api("PUT", "/configs", M{"path": p}); ck(e) }
func kernel() string {
	a := []string{os.Getenv("CLASH_GUARD_MIHOMO"), txt(state(join(work, "clash-guard-required-config.json"))["mihomo_path"])}
	if runtime.GOOS == "darwin" {
		for _, app := range []string{"Clash Verge", "Clash Verge Rev"} {
			a = append(a, "/Applications/"+app+".app/Contents/MacOS/verge-mihomo")
		}
	} else {
		for _, base := range []string{os.Getenv("ProgramFiles"), join(os.Getenv("LOCALAPPDATA"), "Programs"), os.Getenv("LOCALAPPDATA")} {
			for _, dir := range []string{"Clash Verge", "Clash Verge Rev", "clash-verge-rev"} {
				a = append(a, join(base, dir, "verge-mihomo.exe"), join(base, dir, "verge-mihomo-alpha.exe"))
			}
		}
	}
	for _, p := range a {
		if filepath.IsAbs(p) && exists(p) {
			return p
		}
	}
	fail("找不到 Clash Verge Rev 的 mihomo 内核；请在配置中指定 mihomo_path")
	return ""
}
func checkKernel(k, p, d string) {
	ctx, stop := context.WithTimeout(context.Background(), 90*time.Second)
	defer stop()
	cmd := quietChild(exec.CommandContext(ctx, k, "-t", "-f", p, "-d", d))
	if e := cmd.Run(); e != nil {
		fail("内核配置校验失败，拒绝提交")
	}
}

var auto = regexp.MustCompile(`(?s)/\* BEGIN AUTO ([A-Z ]+) \*/.*?/\* END AUTO ([A-Z ]+) \*/`)

func blocks(text string) map[string]string {
	m := map[string]string{}
	for _, v := range auto.FindAllStringSubmatch(text, -1) {
		if v[1] != v[2] || m[v[1]] != "" {
			fail("自动分组标记损坏或重复")
		}
		m[v[1]] = v[0]
	}
	return m
}
func replace(text, key, body string) string {
	b := blocks(text)[key]
	if b == "" {
		fail("缺少自动分组标记: " + key)
	}
	return strings.Replace(text, b, "/* BEGIN AUTO "+key+" */\n"+body+"\n/* END AUTO "+key+" */", 1)
}
func render(script string, cfg M) M {
	vm := goja.New()
	timer := time.AfterFunc(15*time.Second, func() { vm.Interrupt("脚本执行超时") })
	defer timer.Stop()
	_, e := vm.RunString(`var console={log:function(){},warn:function(){},error:function(){}};` + "\n" + script)
	ck(e)
	for _, name := range []string{"MAX_TOTAL_PROXIES", "COUNTRY_GROUPS", "NODE_LABELS", "DEFAULT_GROUP", "SMART_GROUP"} {
		if v := vm.Get(name); v == nil || goja.IsUndefined(v) {
			fail("分组变量缺失: " + name)
		}
	}
	ck(vm.Set("__guardInput", string(jsonb(cfg))))
	v := must(vm.RunString(`JSON.stringify(main(JSON.parse(__guardInput), 'Clash Guard'))`))
	out := decode([]byte(v.String()))
	if len(objs(out["proxies"])) == 0 {
		fail("自检后无节点")
	}
	for _, g := range objs(out["proxy-groups"]) {
		if g["name"] == smart {
			return out
		}
	}
	fail("自检缺少智能出口")
	return nil
}
func normalized(v any) any {
	switch a := v.(type) {
	case M:
		m := M{}
		for k, x := range a {
			if k != "name" {
				m[k] = normalized(x)
			}
		}
		return m
	case []any:
		r := []any{}
		for _, x := range a {
			r = append(r, normalized(x))
		}
		return r
	case string:
		return strings.TrimSpace(a)
	}
	return v
}
func fp(p M) string {
	m := M{}
	for _, k := range strings.Fields("type server port uuid password username cipher flow auth network servername sni client-fingerprint alpn tls skip-cert-verify ws-opts grpc-opts h2-opts http-opts reality-opts plugin plugin-opts obfs obfs-password headers host path udp tfo ip-version protocol-param private-key public-key pre-shared-key reserved mtu ip") {
		if v, ok := p[k]; ok {
			m[k] = normalized(v)
		}
	}
	if v, ok := m["server"]; ok {
		m["server"] = strings.ToLower(txt(v))
	}
	if v, ok := m["port"]; ok {
		if n, e := strconv.Atoi(txt(v)); e == nil {
			m["port"] = n
		}
	}
	return sum(jsonb(m))
}
