"""One-command isolated qualification. Never installs, publishes or uses production."""
import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--functional", action="store_true", help="Exercise real Firefox on Linux in an isolated HOME")
    args = parser.parse_args()
    output = ROOT / "test-results" / ("qualification-" + uuid.uuid4().hex[:12])
    output.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("DS_")}
    for key in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(key, None)
    for key, name in {"DS_DB_FILE":"db.sqlite", "DS_MEDIA_DIR":"media", "DS_RELEASE_DIR":"releases",
                      "DS_UPLOAD_TEMP_DIR":"uploads", "DS_INITIAL_CREDENTIALS_FILE":"credentials.txt"}.items():
        env[key] = str(output / "isolated" / name)
    env.update(DS_INITIAL_ADMIN_PASSWORD=uuid.uuid4().hex, DS_COOKIE_SECURE="0", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    results = []
    xml = output / "pytest.xml"
    with (output / "pytest.log").open("w", encoding="utf-8") as log:
        try:
            run = subprocess.run([sys.executable,"-m","pytest","-q","-p","no:cacheprovider", "tests",
                                  "--basetemp",str(output / "pytest"),"--junitxml",str(xml)],
                                 cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=1200)
            if run.returncode and not xml.exists():
                results.append({"name":"pytest", "status":"FAIL", "detail":"See pytest.log"})
        except subprocess.TimeoutExpired:
            results.append({"name":"pytest", "status":"BLOCKED", "detail":"Timeout; inspect local runtime/socket restrictions"})
    if xml.exists():
        for case in ET.parse(xml).iter("testcase"):
            status = "FAIL" if case.find("failure") is not None or case.find("error") is not None else "NOT TESTED" if case.find("skipped") is not None else "PASS"
            results.append({"name":case.get("classname", "") + "." + case.get("name", ""), "status":status})
    if args.functional:
        from functional_lab import run_lab
        try:
            results.extend(run_lab(output / "functional"))
        except Exception as exc:
            results.append({"name":"functional_lab", "status":"FAIL", "detail":type(exc).__name__ + ": " + str(exc)})
    else:
        results.append({"name":"Firefox functional playback and watchdog", "status":"NOT TESTED", "detail":"Run with --functional on Debian 12"})
    results.extend([
        {"name":"Visual observation and prolonged soak", "status":"NOT TESTED"},
        {"name":"Physical Raspberry aarch64", "status":"NOT TESTED", "detail":"Requires subsequent authorization"},
        {"name":"Real systemd installation and power interruption", "status":"NOT TESTED", "detail":"Synthetic transaction tests do not replace administrative VM qualification"},
    ])
    report = {"created_at":datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "production_approved":False, "results":results}
    (output / "report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    lines = ["# Homologação local", "", "Produção não aprovada. Evidências sintéticas e funcionais são separadas.", "", "| Verificação | Resultado |", "|---|---|"]
    lines.extend(f"| {r['name']} | {r['status']} |" for r in results)
    (output / "report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print(output / "report.md")
    return 1 if any(r["status"] in {"FAIL","BLOCKED"} for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
