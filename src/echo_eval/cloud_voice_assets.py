"""Materialize one verified dataset and publish sealed voice evidence."""
import hashlib
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from echo_eval.cases.cloud_voice_dataset import prepare

TURN_FILE = re.compile(r"(?:turn-\d+/)?(?:voice\.json|timeline\.json|steps/microphone\.wav)$")
REPORTS = ("summary.json", "turn_results.csv", "batch_results.csv", "quality/turns.csv",
           "quality/turns.html", "quality/ASR待复核.csv", "quality/summary.json")


def dataset_dir(client, job, folder):
    cache = folder.parent.parent / "voice-datasets"
    cache.mkdir(exist_ok=True)
    digest = job.get("datasetSha256", "")
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("语音数据集缺少 SHA-256")
    target = cache / digest
    if target.is_dir():
        return target
    with TemporaryDirectory(dir=cache) as tmp:
        tmp = Path(tmp)
        package = tmp / "source.zip"
        client.download(job, "dataset", package)
        h = hashlib.sha256()
        with package.open("rb") as source:
            for block in iter(lambda: source.read(1024*1024), b""):
                h.update(block)
        if h.hexdigest() != digest:
            raise ValueError("语音数据集校验失败")
        data = tmp / "data"
        data.mkdir()
        prepare(package, data)
        data.rename(target)
    return target


def upload_reports(client, job, folder, *, live_versions=None):
    for batch in (folder / "captures").glob("voice-*"):
        for name in REPORTS:
            file = batch / name
            if not file.is_file():
                continue
            if live_versions is None:
                client.upload(job, "_batch", "batch/" + name, file)
            elif name.startswith("quality/"):
                stat = file.stat()
                version = (stat.st_mtime_ns, stat.st_size)
                if live_versions.get(name) == version:
                    continue
                # Release the published file before the network transfer so the
                # Windows scoring process can atomically replace it.
                with TemporaryDirectory() as tmp:
                    snapshot = Path(tmp) / file.name
                    snapshot.write_bytes(file.read_bytes())
                    client.upload(job, "_batch", "batch/" + name, snapshot)
                live_versions[name] = version
