"""Audit of the Player package signature (RSA/SHA-256 detached, ab-1).

Complements test_ab_updater.test_refused_updates (wrong key, missing
signature, bad SHA, redirects, traversal) with the cases a compromised or
faulty server could produce: a package altered after signing whose SHA-256
the server re-records, a signature made for another package, an empty or
oversized signature, and an unusable trust key or OpenSSL. In every case the
active release stays the same and nothing reaches /opt/ds-player/releases.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from player.ab import engine as ab
from player.ab import signature as absig
import ab_support as sup
from test_ab_updater import A, B, Lab

pytestmark = pytest.mark.skipif(not sup.openssl(), reason="openssl unavailable")


@pytest.fixture
def lab(tmp_path):
    lab = Lab(tmp_path)
    yield lab
    lab.server.close()


def assert_refused(lab, cid, code):
    result = lab.updater.tick()
    assert (result.outcome, result.active) == (ab.Outcome.STABLE, A)
    status, message = lab.server.acks_for(cid)[-1][1], lab.server.acks_for(cid)[-1][3]
    assert status == "failed" and code in message, message
    assert sorted(p.name for p in lab.layout.releases.iterdir() if not p.name.startswith(".")) == [A]
    work = lab.layout.state_dir / "work"
    assert not work.exists() or not list(work.iterdir())


def test_package_altered_after_signing_is_refused_even_with_matching_sha(lab):
    package, _ = sup.build(lab.tmp / "orig", B)
    signature = lab.keys.sign(package)
    data = bytearray(package.read_bytes())
    data[len(data) // 2] ^= 0x01                     # one bit changed after signing
    tampered = lab.tmp / "tampered" / package.name
    tampered.parent.mkdir()
    tampered.write_bytes(bytes(data))
    # The server records the SHA-256 of the altered bytes: only RSA can catch it.
    args = lab.server.publish(tampered, signature, cid=40, version=B)
    assert args["sha256"] == hashlib.sha256(bytes(data)).hexdigest()
    assert_refused(lab, 40, "PKG_SIGNATURE")


def test_valid_signature_of_another_package_is_refused(lab):
    signed, _ = sup.build(lab.tmp / "signed", B)
    other, _ = sup.build(lab.tmp / "other", B, extra={"extra.txt": b"different content\n"})
    assert signed.read_bytes() != other.read_bytes()
    lab.server.publish(other, lab.keys.sign(signed), cid=41, version=B)
    assert_refused(lab, 41, "PKG_SIGNATURE")


def test_empty_signature_is_refused(lab):
    package, _ = sup.build(lab.tmp / "empty", B)
    empty = lab.tmp / "empty.sig"
    empty.write_bytes(b"")
    lab.server.publish(package, empty, cid=42, version=B)
    assert_refused(lab, 42, "NET_INCOMPLETE")           # refused at download, before openssl
    keys = sup.Keys(lab.tmp / "k2")                      # and by the authenticator itself
    auth = absig.OpenSSLRsaSha256Authenticator(keys.public, openssl=keys.tool, require_root_owned=False)
    with pytest.raises(absig.AuthenticationError, match="invalid signature size"):
        auth.verify(package, empty)


def test_oversized_signature_is_refused_before_verification(lab):
    package, _ = sup.build(lab.tmp / "big", B)
    big = lab.tmp / "big.sig"
    big.write_bytes(b"\x00" * (absig.MAX_SIGNATURE_BYTES + 1))
    lab.server.publish(package, big, cid=43, version=B)
    assert_refused(lab, 43, "NET_LIMIT")


def test_valid_release_after_refusals_still_installs(lab):
    package, _ = sup.build(lab.tmp / "bad", B)
    data = bytearray(package.read_bytes())
    data[-30] ^= 0x01
    tampered = lab.tmp / "bad2" / package.name
    tampered.parent.mkdir()
    tampered.write_bytes(bytes(data))
    lab.server.publish(tampered, lab.keys.sign(package), cid=44, version=B)
    assert_refused(lab, 44, "PKG_SIGNATURE")
    # A signature failure does not blacklist the version: the genuine package is accepted.
    lab.release(B, 45)
    lab.updater.tick()
    assert lab.server.acks_for(45)[-1][1] != "failed", lab.server.acks_for(45)[-1]
    assert (lab.layout.releases / B).is_dir()


def test_authenticator_refuses_without_openssl(tmp_path, monkeypatch):
    keys = sup.Keys(tmp_path / "keys")
    package, _ = sup.build(tmp_path / "p", B)
    monkeypatch.setattr(absig.shutil, "which", lambda name: None)
    auth = absig.OpenSSLRsaSha256Authenticator(keys.public, require_root_owned=False)
    with pytest.raises(absig.AuthenticationError, match="openssl not available"):
        auth.verify(package, keys.sign(package))


def test_authenticator_refuses_symlinked_trust_key(tmp_path):
    keys = sup.Keys(tmp_path / "keys")
    package, _ = sup.build(tmp_path / "p", B)
    link = tmp_path / "trust" / "release-public.pem"
    link.parent.mkdir()
    try:
        os.symlink(keys.public, link)
    except (OSError, NotImplementedError):
        pytest.skip("host cannot create symlinks; covered on Linux")
    auth = absig.OpenSSLRsaSha256Authenticator(link, openssl=keys.tool, require_root_owned=False)
    with pytest.raises(absig.AuthenticationError, match="symlink"):
        auth.verify(package, keys.sign(package))


def test_authenticator_accepts_only_the_exact_signed_bytes(tmp_path):
    keys = sup.Keys(tmp_path / "keys")
    package, _ = sup.build(tmp_path / "p", B)
    signature = keys.sign(package)
    auth = absig.OpenSSLRsaSha256Authenticator(keys.public, openssl=keys.tool, require_root_owned=False)
    auth.verify(package, signature)                  # genuine pair
    copy = tmp_path / "copy.zip"
    copy.write_bytes(package.read_bytes() + b"\0")  # one appended byte
    with pytest.raises(absig.AuthenticationError, match="verification failed"):
        auth.verify(copy, signature)
    other = sup.Keys(tmp_path / "other")
    with pytest.raises(absig.AuthenticationError, match="verification failed"):
        absig.OpenSSLRsaSha256Authenticator(other.public, openssl=other.tool,
                                            require_root_owned=False).verify(package, signature)


def test_unprovisioned_key_refuses_everything(tmp_path):
    package, _ = sup.build(tmp_path / "p", B)
    with pytest.raises(absig.AuthenticationError, match="not provisioned"):
        absig.UnconfiguredAuthenticator().verify(package, Path(str(package) + ".sig"))
