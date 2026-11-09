"""Wait for an actual graphical connection before systemd starts the Player."""
import os
from pathlib import Path
import subprocess
import time


def ready(environment):
    display = environment.get("DISPLAY")
    if display:
        try:
            return subprocess.run(["xdpyinfo", "-display", display], env=environment,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    wayland = environment.get("WAYLAND_DISPLAY")
    return bool(wayland and (Path(environment.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / wayland).is_socket())


def main():
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        environment = os.environ.copy()
        try:
            manager = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True,
                                     text=True, check=True, timeout=5).stdout
            for line in manager.splitlines():
                key, _, value = line.partition("=")
                if key in {"DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR"}:
                    environment[key] = value
        except (OSError, subprocess.SubprocessError):
            pass
        if ready(environment):
            return 0
        time.sleep(2)
    print("GUI_UNAVAILABLE: sessão gráfica inacessível; confira login e DISPLAY/XAUTHORITY no manager de usuário", file=__import__("sys").stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
