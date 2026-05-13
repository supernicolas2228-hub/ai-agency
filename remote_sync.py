from __future__ import annotations

import os
from pathlib import Path

import paramiko

HOST = "138.124.90.218"
USER = "root"
PASSWORD = "OwiY9ONfwUgJa1tQ"
LOCAL_ROOT = Path(__file__).resolve().parent
REMOTE_ROOT = "/ai-agency"

SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".pytest_cache"}
SKIP_FILES = {"remote_exec.py", "remote_sync.py"}


def _mkdir_p(sftp: paramiko.SFTPClient, path: str) -> None:
    parts = path.strip("/").split("/")
    current = ""
    for part in parts:
        current += "/" + part
        try:
            sftp.stat(current)
        except FileNotFoundError:
            sftp.mkdir(current)


def main() -> int:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=USER, password=PASSWORD, timeout=30)
    try:
        stdin, stdout, _ = client.exec_command("mkdir -p /ai-agency")
        stdout.channel.recv_exit_status()
        sftp = client.open_sftp()
        _mkdir_p(sftp, REMOTE_ROOT)
        for root, dirs, files in os.walk(LOCAL_ROOT):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            rel = Path(root).relative_to(LOCAL_ROOT)
            remote_dir = str(Path(REMOTE_ROOT) / rel).replace("\\", "/")
            _mkdir_p(sftp, remote_dir)
            for fname in files:
                if fname in SKIP_FILES:
                    continue
                src = str(Path(root) / fname)
                dst = str(Path(remote_dir) / fname).replace("\\", "/")
                sftp.put(src, dst)
        sftp.close()
        print("Sync completed to /ai-agency")
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
