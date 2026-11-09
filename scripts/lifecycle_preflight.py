"""Read-only Debian/systemd/graphics evidence. Does not install or certify playback."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from player.player_release import SystemServices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("lifecycle-preflight.json"))
    args = parser.parse_args()
    report = {"platform": platform.platform(), "checks": [], "installation": "NOT TESTED",
              "update": "NOT TESTED", "rollback": "NOT TESTED", "firefox_visual": "NOT TESTED"}
    def check(name, status, detail):
        report["checks"].append({"name": name, "status": status, "detail": detail})
    if sys.platform != "linux":
        check("Linux/systemd", "NOT TESTED", "Execute no terminal gráfico do Debian, como usuário do Player")
    elif os.geteuid() == 0:
        check("graphical_user", "FAIL", "Execute sem sudo na sessão gráfica do Player")
    else:
        service = SystemServices("", os.getuid(), "")
        def command(scope, *values, check=True):
            return subprocess.run(["systemctl", *(["--user"] if scope == "user" else []), *values],
                                  capture_output=True, text=True, check=check, timeout=15,
                                  env=dict(os.environ, LC_ALL="C", LANG="C"))
        service.command = command
        for scope in ("system", "user"):
            name = "digital-signage-absence-probe-" + uuid.uuid4().hex + ".service"
            try:
                state = service.unit_state(scope, name)
                raw = command(scope, "is-enabled", name, check=False)
                check(scope + "_missing_unit", "PASS" if state == ("not-found", "inactive") else "FAIL",
                      {"structured": state, "is_enabled_exit": raw.returncode,
                       "is_enabled_stdout": raw.stdout.strip(), "is_enabled_stderr": raw.stderr.strip()})
            except Exception as exc:
                check(scope + "_missing_unit", "FAIL", str(exc))
        try:
            from player.wait_graphical import ready
            check("graphical_connection", "PASS" if ready(os.environ.copy()) else "FAIL",
                  "Conexão gráfica; não confirma reprodução no Firefox")
        except Exception as exc:
            check("graphical_connection", "FAIL", type(exc).__name__)
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(str(args.output))
    return 0 if all(c["status"] == "PASS" for c in report["checks"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
