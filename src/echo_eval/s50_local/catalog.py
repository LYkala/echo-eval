"""Pinned workstation fixtures. Only the two audited, reversible pairs can be installed."""
from __future__ import annotations

import hashlib
from contextvars import ContextVar
import json
import re
from pathlib import Path

from echo_eval.device.logs import PACKAGE

release_pair = ContextVar("approved_s50_release", default=None)


def site_of(pair):
    return pair.partition("@")[0]


BASE = Path(__file__).resolve().parent
DEX = BASE / "locale.dex"
TEST = PACKAGE + ".test"
TARGETS = {"zh": ("CN-B", "zh-CN"), "en": ("EG", "en-US"), "ar": ("EG", "ar-EG")}
ROLES = ("app", "test")
TAG = r"[A-Za-z]{2,8}(?:-[a-zA-Z0-9]{1,8})*"


class Stop(RuntimeError):
    """The operator must resolve a precondition or inspect a pending operation."""


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_locale(tags):
    require(isinstance(tags, str) and len(tags) <= 512 and
            re.fullmatch(TAG + r"(?:," + TAG + ")*", tags), "无法可靠识别系统语言列表")
    return tags


def catalog():
    file = BASE / "pairs.json"
    require(hashlib.sha256(file.read_text(encoding="utf-8").encode()).hexdigest() == "9e25aa088b835416413b43adc7d928050f2d57be05611bb528314d927cbb613c",
            "安装包清单已改变，请重新解压")
    require(sha(DEX) == "749d6771e82e23ec28785f1455f38df5cb780dec30223e651aceb1fe0ef3f667",
            "系统语言工具校验失败，请重新解压")
    pairs = json.loads(file.read_bytes())
    extra = release_pair.get()
    if extra:
        pairs[extra[0]] = extra[1]
    return pairs


def identify(digests):
    pairs = catalog()
    for name, pair in pairs.items():
        if [pair[role]["sha256"] for role in ROLES] == list(digests):
            return name
    raise Stop("主包和测试包来源不同或未知，请核对设备安装来源")


def component(site):
    return TEST + "/" + catalog()[site_of(site)]["test"]["instr"][0][0]


def compatible(source, target):
    pairs = catalog()
    require(all(item in pairs and site_of(item) in ("CN-B","EG") for item in (source,target)),
            "CN-A 或未核验的安装包不能与本次埃及包互换，请使用同签名的配套版本")
    for role in ROLES:
        old, new = pairs[source][role], pairs[target][role]
        require(old["pkg"] == new["pkg"] and old["certs"] == new["certs"]
                and old["versionCode"] == new["versionCode"], "签名或回装版本不兼容")


def assets(folder, site):
    compatible(site, site)
    files = []
    for role in ROLES:
        info = catalog()[site][role]
        file = Path(folder) / info["name"]
        require(file.is_file() and not file.is_symlink() and file.stat().st_size == info["size"]
                and sha(file) == info["sha256"], "缺少原文件或摘要不匹配 " + file.name)
        files.append(file)
    return files
