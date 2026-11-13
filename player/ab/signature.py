"""Package authentication interface for the A/B updater.

Existing contract (verified at b8f8566, not invented here):

* the server requires an RSA detached signature uploaded with each release
  (``app.py`` ``REL_SIGNATURE``) and serves it as ``<package>.zip.sig``
  (at most 16 KiB);
* the device verifies it with
  ``openssl dgst -sha256 -verify <public.pem> -signature <sig> <package.zip>``
  (``player/player_release.py`` ``verify_release_signature``), i.e. an
  RSA/SHA-256 signature over the exact ZIP bytes;
* the public key is local to the device, root-owned and never supplied by
  the server.

Still pending (integration delivery): where the key is installed on the new
layout and how it is bootstrapped (TOFU vs. administrative provisioning).
There is deliberately no default key path and no "accept" implementation.
The engine itself only seals trees that the caller has already
authenticated through this interface.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Protocol

MAX_SIGNATURE_BYTES = 16384


class AuthenticationError(Exception):
    pass


class PackageAuthenticator(Protocol):
    def verify(self, package: Path, signature: Path) -> None:
        """Return normally only if the signature over ``package`` is valid."""


class UnconfiguredAuthenticator:
    """Default: refuses everything until a trust key is provisioned."""

    def verify(self, package: Path, signature: Path) -> None:
        raise AuthenticationError("release trust key not provisioned")


class OpenSSLRsaSha256Authenticator:
    """Adapter for the existing contract (openssl dgst -sha256 -verify)."""

    def __init__(self, public_key: Path, *, openssl: str | None = None, require_root_owned: bool | None = None):
        self.public_key = Path(public_key)
        self.openssl = openssl or shutil.which("openssl")
        geteuid = getattr(os, "geteuid", None)
        self.require_root_owned = (geteuid is not None and geteuid() == 0) if require_root_owned is None else require_root_owned

    def _check_key(self) -> None:
        for path in (self.public_key, self.public_key.parent):
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                raise AuthenticationError("trust key path must not be a symlink")
            if self.require_root_owned and (info.st_uid != 0 or info.st_mode & 0o022):
                raise AuthenticationError("trust key must be root-owned and not writable by others")

    def verify(self, package: Path, signature: Path) -> None:
        if not self.openssl:
            raise AuthenticationError("openssl not available")
        self._check_key()
        size = os.lstat(signature).st_size
        if not 1 <= size <= MAX_SIGNATURE_BYTES:
            raise AuthenticationError("invalid signature size")
        completed = subprocess.run(
            [self.openssl, "dgst", "-sha256", "-verify", str(self.public_key),
             "-signature", str(signature), str(package)],
            capture_output=True, timeout=30, check=False)
        if completed.returncode != 0:
            raise AuthenticationError("signature verification failed")
