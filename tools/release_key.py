"""仅维护者的发布脚本使用。私钥保存在仓库外，由当前 Windows 账户保护。"""
import base64
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from services import updates
from services.credentials import _dpapi
from services.storage import save_json


def private_path():
    return Path(os.environ["LOCALAPPDATA"]) / "DoroPublisher" / "ed25519.dpapi"


def _public(key):
    return base64.b64encode(key.public_key().public_bytes_raw()).decode("ascii")


def read_key():
    path = private_path()
    if not path.is_file():
        raise ValueError("本机尚无签名私钥，请在原发布账户下操作，首次配置可使用 init-key。")
    key = Ed25519PrivateKey.from_private_bytes(_dpapi(path.read_bytes(), decrypt=True))
    if updates.load_config()["public_key"] != _public(key):
        raise ValueError("发布账户与程序内置公钥不匹配。")
    return key


def initialize():
    path = private_path()
    config = updates.load_config()
    if config["public_key"] and not path.exists():
        raise ValueError("项目已有公钥，不能用新密钥替换。请使用原发布账户。")
    if not path.exists():
        key = Ed25519PrivateKey.generate()
        encrypted = _dpapi(key.private_bytes_raw(), decrypt=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(encrypted)
    if not config["public_key"]:
        key = Ed25519PrivateKey.from_private_bytes(_dpapi(path.read_bytes(), decrypt=True))
        config["public_key"] = _public(key)
        save_json(updates.SOURCES, config)
    read_key()


def sign_package(installer, version, notes, important):
    key = read_key()
    with installer.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    release = updates.Release(version, notes, important, installer.stat().st_size, digest)
    signed = replace(release, signature=base64.b64encode(key.sign(release.signing_bytes())).decode())
    document = json.dumps(signed.document(), ensure_ascii=False, indent=2).encode("utf-8")
    updates.parse_release(document, _public(key))
    installer.with_name(updates.MANIFEST).write_bytes(document)
    return signed
