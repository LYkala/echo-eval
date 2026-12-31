"""Package an audited Python runtime plus the public files at a Git commit."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import zipfile

RUNTIME = "ea1cdf94359382315f5055cdf2d838bf9a905c5166d7a595b20e09f56b18132e"
ASSET = "S50-Agent-Windows-x64.zip"
BACKGROUND_APKS = (
    "tools/s50-background/S50Background.apk",
    "tools/s50-background/S50Background-fixed-rate-signed.apk",
)
FILES = ["src", "scripts/agent_desktop_entry.py", "scripts/update_agent.py", "UPDATE-AGENT.cmd",
         "scripts/requirements-agent-win64.txt", "scripts/windows-agent", "docs/S50_CLOUD.md",
         "docs/CLOUD_DIALOGUE.md", "docs/DIALOGUE_AUDIO_BATCH.md", "docs/DIALOGUE_TRANSCRIPTION.md",
         "docs/DIALOGUE_ADAPTER.md", "docs/DIALOGUE_ENVIRONMENT.md",
         "configs/device.yaml.example", "configs/packages.yaml",
         "assets/audio/beep_1s.wav", "assets/wake.wav", *BACKGROUND_APKS,
         "tools/s50-background/manifest.json", "tools/s50-background/packets"]


def git(*args):
    return subprocess.check_output(["git", *args])


def build(version, runtime, out):
    if not re.fullmatch(r"\d{4}\.\d{2}\.\d{2}\.\d{1,4}", version):
        raise ValueError("invalid release version")
    name = "S50-Agent-" + version
    ref = git("rev-parse", "HEAD").decode().strip()
    files = {}
    digest = hashlib.sha256()
    for f in sorted(runtime.rglob("*"), key=lambda x:x.parts):
        if f.is_symlink():
            raise ValueError("runtime symlink")
        if f.is_file():
            rel = f.relative_to(runtime).as_posix()
            data = f.read_bytes()
            digest.update(rel.encode() + b"\0" + hashlib.sha256(data).digest())
            files["runtime/" + rel] = data
    if digest.hexdigest() != RUNTIME:
        raise ValueError("unrecognized Windows runtime")
    for path in git("ls-tree", "-rz", "--name-only", ref, "--", *FILES).decode().rstrip("\0").split("\0"):
        data = git("show", ref + ":" + path)
        if path.startswith("scripts/windows-agent/"):
            path = Path(path).name
            data = data.replace(b"@VERSION@", version.encode())
        if path.endswith(".cmd"):
            data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        if path.endswith(".apk") and path not in BACKGROUND_APKS:
            raise ValueError("private application")
        if path.endswith((".key", ".pfx", ".log", ".env")) or b"-----BEGIN PRIVATE KEY-----" in data:
            raise ValueError("private file")
        files[path] = data
    files["VERSION.txt"] = (name + "\nSource " + ref + "\nPython 3.13.18 x64\n").encode()
    files["SHA256SUMS.txt"] = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {path}\n" for path, data in sorted(files.items())
    ).encode()
    out.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out / ASSET, "x", zipfile.ZIP_DEFLATED) as z:
        for path, data in sorted(files.items()):
            f = zipfile.ZipInfo(name + "/" + path)
            f.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(f, data)
    checksum = hashlib.sha256((out / ASSET).read_bytes()).hexdigest()
    (out / "SHA256SUMS.txt").write_bytes(f"{checksum}  {ASSET}\n".encode())
    print(name, ref, len(files), checksum)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("version")
    parser.add_argument("runtime", type=Path)
    parser.add_argument("out", type=Path)
    opts = parser.parse_args()
    os.chdir(Path(__file__).resolve().parents[1])
    build(opts.version, opts.runtime.resolve(), opts.out.resolve())
