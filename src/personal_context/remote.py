"""Run the metadata collector over a registered SSH alias without remote setup."""

import json
from pathlib import Path
import subprocess


LAUNCHERS = {
    "posix": "python3 -",
    "windows-py": "set PYTHONIOENCODING=utf-8&& py -3 -",
    "windows-python": "set PYTHONIOENCODING=utf-8&& python -",
}


def ssh_args(host, timeout):
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={min(timeout, 8)}",
            "-o", "ConnectionAttempts=1", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
            "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
            "-o", "PermitLocalCommand=no", host["target"]]


def run(host, script, timeout):
    if not host["target"]:
        raise ValueError("设备未登记 SSH 别名")
    if not 1 <= timeout <= 120:
        raise ValueError("SSH 超时须在 1–120 秒")
    try:
        result = subprocess.run(ssh_args(host, timeout) + [LAUNCHERS[host["launcher"]]],
                                input=script.encode(), capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise ValueError("SSH 或远端采集超时") from None
    if result.returncode == 255:
        raise ValueError("SSH 连接失败，检查设备在线状态和已登记的主机指纹")
    if result.returncode:
        raise ValueError("远端 Python 或采集执行失败")
    marker = b"PCTX_RESULT:"
    lines = [line for line in result.stdout.splitlines() if line.startswith(marker)]
    if len(lines) != 1 or len(lines[0]) > 64 * 1024 * 1024:
        raise ValueError("远端采集响应缺失或超出上限")
    return json.loads(lines[0][len(marker):])


def probe(host, timeout):
    return run(host, """import json, platform, sys
print('PCTX_RESULT:' + json.dumps({'os': platform.system().lower(), 'python': list(sys.version_info[:3])}))
""", timeout)


def remote_collect(host, kind, path, limit, depth, timeout):
    collector = Path(__file__).with_name("collect.py").read_text(encoding="utf-8")
    # The literal is encoded as ASCII Python data. The SSH command itself is fixed.
    script = collector + """
def remote_entry(args):
    kind, raw, limit, depth = args
    given = Path(raw)
    if os.path.normcase(str(given)) != os.path.normcase(str(given.resolve(strict=True))):
        raise ValueError("Explicit collection root resolves through a link")
    print("PCTX_RESULT:" + json.dumps(collect(kind, raw, limit, depth), ensure_ascii=True))
remote_entry(""" + ascii((kind, path, limit, depth)) + ")\n"
    return run(host, script, timeout)
