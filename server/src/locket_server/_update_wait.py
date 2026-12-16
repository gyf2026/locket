"""Minimal POSIX parent after a successful update. Run with -I -S to release the old runtime."""
import os
import signal
import sys


def wait_for_service(pid: int) -> int:
    def forward(signum, frame):
        try:
            os.kill(pid, signum)
        except ProcessLookupError:
            pass

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, forward)
    _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(wait_for_service(int(sys.argv[1])))
