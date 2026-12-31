"""The host of the host-kill check (scripts/mcp_stdio_check.py, M3-1 check (e)).

It starts the build named by its arguments with three pipes, reports ``started`` on its own stdout
and holds the pipes until it is killed, as Claude Desktop holds a server. The driver then kills
this host and checks that the build's tree ends. Run as ``python exe_host.py <build argv...>``.
"""

from __future__ import annotations

import subprocess
import sys
import time


def main() -> None:
    child = subprocess.Popen(
        sys.argv[1:],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    print("started", flush=True)
    time.sleep(3600)  # held until the driver kills this process; the pipes close with it
    child.kill()


if __name__ == "__main__":
    main()
