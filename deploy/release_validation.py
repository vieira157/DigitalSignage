"""Validate server-side release bytes without executing anything from the archive."""
import os
from pathlib import Path
import tempfile

from player.player_release import digest, unpack, verify_release_signature, version_key
from player.ab import package as abpkg


def unpack_any(package, destination, checksum, version):
    """Structural validation for both package formats.

    * RC catalog packages (player_files.json) keep the existing rules
      (player_release.unpack), unchanged.
    * A/B packages (manifest ``package_format: ab-1``) use the same extraction
      rules as the device updater: no sudoers/units/installer inside, regular
      files only, inventory and SHA-256 per file.
    """
    try:
        manifest = abpkg.read_manifest(Path(package))
    except abpkg.PackageError:
        manifest = None
    if abpkg.is_ab_manifest(manifest):
        if len(str(checksum)) != 64 or digest(package) != str(checksum).lower():
            raise ValueError("Package SHA-256 mismatch")
        try:
            return abpkg.safe_extract(Path(package), Path(destination), version), None
        except abpkg.PackageError as exc:
            raise ValueError(f"REL_STRUCTURE: {exc}") from exc
    return unpack(package, destination, checksum, version)


def validate(package, signature, version, channel, environment, server_version, workdir):
    if channel not in {"lab", "pilot", "production", "stable"}:
        raise ValueError("REL_CHANNEL: canal desconhecido")
    if (environment == "lab") != (channel == "lab"):
        raise ValueError("REL_CHANNEL: chave/ambiente LAB não autoriza canal de produção e vice-versa")
    key = Path(os.environ.get("DS_RELEASE_TRUST_KEY", "/etc/digital-signage-trust/player-release-public.pem"))
    if not key.is_absolute() or not key.is_file():
        raise ValueError("REL_TRUST: configure uma chave pública local confiável no servidor")
    if not Path(signature).is_file() or not 1 <= Path(signature).stat().st_size <= 16384:
        raise ValueError("REL_SIGNATURE: assinatura obrigatória ausente ou inválida")
    try:
        verify_release_signature(Path(package), Path(signature), key)
    except Exception as exc:
        raise ValueError("REL_SIGNATURE: RSA inválida ou chave indisponível; par ZIP/SIG recusado") from exc
    sha = digest(package)
    with tempfile.TemporaryDirectory(dir=workdir) as directory:
        metadata, _ = unpack_any(package, Path(directory)/"payload", sha, version)
    if version_key(server_version) < version_key(metadata["min_server_version"]):
        raise ValueError("REL_SERVER_VERSION: servidor incompatível")
    if channel in {"production", "stable"} and (metadata["channel"] != "stable" or metadata["status"] != "stable" or "-" in version):
        raise ValueError("REL_CHANNEL: produção exige manifesto estável e versão final")
    return {"sha256": sha, "key_sha256": digest(key), "signature_sha256": digest(signature), "manifest": metadata}
