"""Only accept an immutable pair bound to this job, signed by the site publisher."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .catalog import ROLES, Stop, assets, catalog, release_pair, require, sha

ROOT = Path(__file__).resolve().parents[3]
APKS = ROOT / "apks"
PUBLIC = Path(__file__).with_name("site-public.pem")
STATE = ROOT / "artifacts" / "s50-local" / "state"


def available():
    if os.name != "nt" or not PUBLIC.is_file():
        return False
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        key = serialization.load_pem_public_key(PUBLIC.read_bytes())
        return isinstance(key, Ed25519PublicKey) and all(k in catalog() for k in ("CN-B", "EG"))
    except Exception:
        return False


def ensure_builtin(download, log):
    """Fetch only pinned files, inside an active opt-in claim, before changing the device."""
    pairs = catalog()
    require(not APKS.is_symlink(), "安装包目录不能是符号链接")
    APKS.mkdir(exist_ok=True)
    for site in ("CN-B", "EG"):
        for role in ROLES:
            item = pairs[site][role]
            dest = APKS / item["name"]
            if dest.is_file() and not dest.is_symlink() and dest.stat().st_size == item["size"] and sha(dest) == item["sha256"]:
                continue
            require(not dest.is_symlink(), "安装包路径异常")
            log(f"正在从任务服务器获取已核验的 {site} / {role}")
            with tempfile.TemporaryDirectory(dir=APKS) as tmp:
                file = Path(tmp) / "pair.apk"
                download("builtin-" + item["sha256"], file)
                require(file.is_file() and not file.is_symlink() and file.stat().st_size == item["size"]
                        and sha(file) == item["sha256"], "内置安装包校验失败，未操作设备")
                file.replace(dest)


def validate(folder, release_id):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.exceptions import InvalidSignature

    file = folder / "manifest.json"
    require(file.stat().st_size <= 8192, "安装包清单过大")
    envelope = json.loads(file.read_bytes())
    data = envelope["data"].encode("utf-8")
    require(hashlib.sha256(data).hexdigest() == release_id, "任务版本和清单不一致")
    key = serialization.load_pem_public_key(PUBLIC.read_bytes())
    require(isinstance(key, Ed25519PublicKey), "无效的站点公钥")
    try:
        key.verify(base64.b64decode(envelope["signature"], validate=True), data)
    except InvalidSignature as exc:
        raise Stop("站点签名校验失败，未执行换包") from exc
    info = json.loads(data)
    site = info["site"]
    require(info.get("schema") == 1 and site in ("CN-B","EG"), "无效的站点清单")
    trusted = catalog()[site]
    pair = {}
    for role in ROLES:
        meta, original = info[role], trusted[role]
        require(meta["signer"] in original["certs"] and meta["version"] == (original["versionCode"] or "-")
                and 22 <= meta["size"] <= 67108864 and re.fullmatch("[0-9a-f]{64}",meta["sha256"]),
                "不允许自动安装此签名或版本")
        pair[role] = dict(original, sha256=meta["sha256"], size=meta["size"],
                          name=f"releases/{release_id}/{role}.apk")
    return site, pair


def verify_files(folder, pair):
    for role in ROLES:
        file = folder / (role+".apk")
        require(not file.is_symlink() and file.stat().st_size == pair[role]["size"]
                and sha(file) == pair[role]["sha256"], "安装包摘要不符")


@contextmanager
def version(release_id, site, download=None):
    if release_id == "builtin":
        yield site
        return
    require(isinstance(release_id,str) and re.fullmatch("[0-9a-f]{64}",release_id), "无效的发布版本")
    cache = APKS / "releases"
    cache.mkdir(exist_ok=True)
    folder = cache / release_id
    if not folder.exists():
        require(download is not None, "缺少之前验证的版本，请保留原 Agent 目录")
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            path = Path(tmp) / "download"
            path.mkdir()
            download("manifest",path / "manifest.json")
            declared, pair = validate(path,release_id)
            require(declared == site, "数据集语言和所选 APK 不符")
            for role in ROLES:
                download(role,path / (role+".apk"))
            verify_files(path,pair)
            path.rename(folder)
    declared, pair = validate(folder,release_id)
    require(declared == site, "数据集语言和所选 APK 不符")
    verify_files(folder,pair)
    # Identical reuploads should not cause a redundant install.
    if all(pair[k]["sha256"] == catalog()[site][k]["sha256"] for k in ROLES):
        yield site
        return
    name = site+"@"+release_id
    token = release_pair.set((name,pair))
    try:
        assets(APKS,name)
        yield name
    finally:
        release_pair.reset(token)
