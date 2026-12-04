import hashlib
import hmac

from app.security import verify_signature


def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_valid():
    assert verify_signature("s", b"{}", sign("s", b"{}"))


def test_tampered_body():
    assert not verify_signature("s", b"{}x", sign("s", b"{}"))


def test_missing_header():
    assert not verify_signature("s", b"{}", None)
