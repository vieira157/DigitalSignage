from __future__ import annotations

import argparse
import json
import os
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path.home() / "DigitalSignagePlayer"
PACKAGES_DIR = BASE_DIR / "packages"
MAINTENANCE = Path("/usr/local/lib/digital-signage-player/player_release.py")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Release redirects are not allowed")


def build_url(server_base: str, url: str) -> str:
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return server_base.rstrip("/") + "/" + url.lstrip("/")


def request_json(server_base: str, tv_id: str, token: str, command_id: str, payload: dict) -> None:
    if not command_id:
        return
    url = f"{server_base.rstrip('/')}/api/player/{urllib.parse.quote(tv_id)}/commands/{command_id}/ack"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "DigitalSignageUpdater/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=15) as resp:
            resp.read()
    except Exception as exc:
        print(f"[UPDATER] ack falhou: {type(exc).__name__}")


def ack(args, status: str, progress: int, message: str, result: dict | None = None) -> None:
    message = message.replace(args.device_token, "[redacted]") if args.device_token else message
    request_json(args.server_base, args.tv_id, args.device_token, args.command_id, {
        "status": status,
        "progress": progress,
        "message": message,
        "result": result or {},
    })


def download(args, destination: Path) -> None:
    url = build_url(args.server_base, args.url)
    expected = urllib.parse.urlsplit(args.server_base)
    actual = urllib.parse.urlsplit(url)
    if (actual.scheme, actual.netloc) != (expected.scheme, expected.netloc):
        raise ValueError("Release URL must belong to the configured server")
    headers = {"User-Agent": "DigitalSignageUpdater/1.0"}
    if args.device_token:
        headers["Authorization"] = f"Bearer {args.device_token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise ValueError("Release redirects are not allowed")
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(req, timeout=120) as resp, destination.open("wb") as fh:
        total = 0
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > 64 * 1024 * 1024:
                raise ValueError("Player package exceeds download limit")
            fh.write(chunk)


def main() -> int:
    parser = argparse.ArgumentParser(description="Digital Signage Player Updater")
    parser.add_argument("--server-base", required=True)
    parser.add_argument("--tv-id", required=True)
    parser.add_argument("--command-id", default="")
    parser.add_argument("--url", required=True)
    parser.add_argument("--signature-url", default="")
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--server-version", required=True)
    args = parser.parse_args()
    args.device_token = os.environ.get("DS_DEVICE_TOKEN", "")

    # The caller launches this process in its own transient systemd unit.
    # Restarting the player therefore cannot kill the transaction supervisor.
    from player_release import unpack
    import pwd
    import tempfile
    if not MAINTENANCE.is_file():
        ack(args, "failed", 100, "Maintenance engine absent; administrative migration required")
        return 1
    PACKAGES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="update-", dir=PACKAGES_DIR) as work:
            package = Path(work) / "release.zip"
            ack(args, "running", 20, "Baixando pacote")
            download(args, package)
            unpack(package, Path(work) / "validated", args.sha256, args.version)
            signature_args = []
            if args.signature_url:
                import copy
                signed = copy.copy(args)
                signed.url = args.signature_url
                signature = Path(work) / "release.sig"
                download(signed, signature)
                signature_args = ["--signature", str(signature)]
            ack(args, "running", 60, "Pacote validado; iniciando transação e verificação de saúde")
            result = subprocess.run([
                "sudo", "-n", str(MAINTENANCE), "deploy",
                "--package", str(package), "--sha256", args.sha256,
                "--version", args.version, "--user", pwd.getpwuid(os.getuid()).pw_name,
                "--server-version", args.server_version,
                *signature_args,
            ], capture_output=True, text=True, timeout=600)
            if result.returncode:
                raise RuntimeError((result.stderr or result.stdout)[-3000:])
            ack(args, "done", 100, "Arquivos, serviços e saúde da versão validados", {"version": args.version})
            return 0
    except Exception as exc:
        # A killed/timed-out supervisor is not evidence that rollback completed.
        ack(args, "failed", 100, str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
