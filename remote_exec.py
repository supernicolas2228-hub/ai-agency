import sys
import paramiko


HOST = "138.124.90.218"
USER = "root"
PASSWORD = "OwiY9ONfwUgJa1tQ"


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python remote_exec.py \"command\"")
        return 1
    command = sys.argv[1]
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=USER, password=PASSWORD, timeout=30)
    try:
        stdin, stdout, stderr = client.exec_command(command, get_pty=True, timeout=1800)
        out = stdout.read().decode("utf-8", "ignore")
        err = stderr.read().decode("utf-8", "ignore")
        if out.strip():
            sys.stdout.buffer.write(out.encode("utf-8", "ignore"))
            sys.stdout.buffer.write(b"\n")
        if err.strip():
            sys.stdout.buffer.write(err.encode("utf-8", "ignore"))
            sys.stdout.buffer.write(b"\n")
        return stdout.channel.recv_exit_status()
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
