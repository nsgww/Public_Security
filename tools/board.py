"""K3 开发板运维小工具：SSH 执行命令 / SFTP 上传下载。

用法:
    python tools/board.py exec "uname -a"
    python tools/board.py exec-file remote_cmds.sh
    python tools/board.py push  <本地路径> <远程路径>     # 文件或目录(递归)
    python tools/board.py pull  <远程路径> <本地路径>
    python tools/board.py smoke                            # 在板上跑全部冒烟测试

连接参数可用环境变量覆盖: K3_HOST / K3_USER / K3_PASS / K3_ROOT
"""
from __future__ import annotations

import os
import sys
import warnings

warnings.filterwarnings("ignore")

import paramiko  # noqa: E402

HOST = os.environ.get("K3_HOST", "192.168.1.179")
USER = os.environ.get("K3_USER", "bianbu")
PASS = os.environ.get("K3_PASS")
ROOT = os.environ.get("K3_ROOT", "/opt/Public_Security")

# deploy 动作默认同步的目录/文件(相对本地仓库根)
DEPLOY_PATHS = ["src", "config", "scripts", "tests", "docs", "tools",
                "F01_Public_Security", "F02_Public_Security",
                "F03_Public_Security", "F04_Public_Security", "deploy",
                "README.md"]


def connect() -> paramiko.SSHClient:
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    options = {"username": USER, "timeout": 10}
    if PASS:
        options["password"] = PASS
    c.connect(HOST, **options)
    return c


def run(client: paramiko.SSHClient, cmd: str, timeout: int = 120) -> int:
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode(errors="replace")
    err = stderr.read().decode(errors="replace")
    code = stdout.channel.recv_exit_status()
    if out.strip():
        print(out.rstrip())
    if err.strip():
        print(err.rstrip(), file=sys.stderr)
    return code


def _sftp_mkdirs(sftp: paramiko.SFTPClient, remote_dir: str) -> None:
    parts = remote_dir.strip("/").split("/")
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)


def _push(sftp: paramiko.SFTPClient, local: str, remote: str) -> int:
    n = 0
    if os.path.isfile(local):
        _sftp_mkdirs(sftp, os.path.dirname(remote).replace("\\", "/"))
        sftp.put(local, remote)
        return 1
    for dirpath, dirnames, filenames in os.walk(local):
        dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".git", ".pytest_cache")]
        rel = os.path.relpath(dirpath, local).replace("\\", "/")
        rdir = remote if rel == "." else f"{remote}/{rel}"
        _sftp_mkdirs(sftp, rdir)
        for f in filenames:
            if f.endswith((".pyc", ".pyo")):
                continue
            sftp.put(os.path.join(dirpath, f), f"{rdir}/{f}")
            n += 1
    return n


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    action = sys.argv[1]

    if action == "exec":
        cmd = sys.argv[2]
        with connect() as c:
            return run(c, cmd, timeout=int(os.environ.get("K3_TIMEOUT", "120")))

    if action == "exec-file":
        with open(sys.argv[2], encoding="utf-8") as f:
            cmd = f.read().lstrip("\ufeff").replace("\r\n", "\n")
        with connect() as c:
            return run(c, cmd, timeout=int(os.environ.get("K3_TIMEOUT", "300")))

    if action == "push":
        local, remote = sys.argv[2], sys.argv[3]
        with connect() as c:
            sftp = c.open_sftp()
            n = _push(sftp, local, remote)
            sftp.close()
        print(f"pushed {n} file(s) -> {remote}")
        return 0

    if action == "deploy":
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with connect() as c:
            sftp = c.open_sftp()
            total = 0
            for p in DEPLOY_PATHS:
                lp = os.path.join(repo, p)
                if os.path.exists(lp):
                    total += _push(sftp, lp, f"{ROOT}/{p}")
            sftp.close()
        print(f"deployed {total} file(s) -> {ROOT}")
        return 0

    if action == "pull":
        remote, local = sys.argv[2], sys.argv[3]
        with connect() as c:
            sftp = c.open_sftp()
            sftp.get(remote, local)
            sftp.close()
        print(f"pulled {remote} -> {local}")
        return 0

    if action == "smoke":
        with connect() as c:
            return run(c, f"cd {ROOT} && python3 scripts/run_smoke.py", timeout=600)

    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
