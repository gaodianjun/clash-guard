"""解析 Clash Verge 当前订阅及其绑定的增强脚本。"""

import json
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import clash_guard_compat as compat

VERGE_DIR = compat.verge_dir()
PROFILES_FILE = VERGE_DIR / "profiles.yaml"
PROFILES_DIR = VERGE_DIR / "profiles"

READ_PROFILE = """
document = YAML.load_file(ARGV[0])
items = document.fetch('items')
remote = items.find { |item| item['uid'] == document['current'] && item['type'] == 'remote' }
abort '请先在 Clash Verge 启用一个远程订阅' unless remote
script_uid = remote.fetch('option', {})['script']
script = items.find { |item| item['uid'] == script_uid && item['type'] == 'script' }
abort '当前订阅缺少 Script 扩展，请在 Clash Verge 的订阅扩展设置中启用一个脚本' unless script
puts JSON.generate([remote['file'], script['file'], remote['url']])
"""


@lru_cache(maxsize=1)
def active_profile():
    if not PROFILES_FILE.is_file():
        raise RuntimeError("找不到 Clash Verge 的 profiles.yaml，请先导入订阅")
    result = subprocess.run(
        compat.ruby_cmd("-ryaml", "-rjson", "-e", READ_PROFILE, str(PROFILES_FILE)),
        text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=30,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "读取 Clash Verge 订阅失败")
    subscription, enhancement, url = json.loads(result.stdout)
    for name, suffix in ((subscription, ".yaml"), (enhancement, ".js")):
        if not isinstance(name, str) or Path(name).name != name or not name.endswith(suffix):
            raise RuntimeError("订阅或增强脚本的文件名无效")
    return PROFILES_DIR / subscription, PROFILES_DIR / enhancement, url


if __name__ == "__main__":
    compat.setup_console()
    try:
        subscription, enhancement, _ = active_profile()
        print(subscription if sys.argv[1:] == ["--subscription"] else enhancement)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
