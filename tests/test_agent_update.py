import importlib.util
from pathlib import Path
import zipfile
import pytest

spec = importlib.util.spec_from_file_location("updater",Path(__file__).parents[1]/"scripts/update_agent.py")
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)


@pytest.mark.parametrize("marker", ["artifacts/agent/active.json","artifacts/s50-local/state/pending.json"])
def test_pending_blocks_update(tmp_path,marker):
    path = tmp_path / marker
    path.parent.mkdir(parents=True)
    path.touch()
    with pytest.raises(ValueError), updater.idle(tmp_path):
        pytest.fail()


def test_migration_is_local_only(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / ".runtime").mkdir()
    cfg = a / ".runtime/desktop-settings.json"
    cfg.write_text('{"version":1,"encrypted_token":"mock"}')
    (a / ".runtime/session.log").touch()
    updater.migrate(a,b,True)
    assert (b/".runtime/desktop-settings.json").read_bytes() == cfg.read_bytes()
    assert not (b/".runtime/session.log").exists()
    with pytest.raises(ValueError):
        updater.migrate(a,b)


@pytest.mark.parametrize("file", ["a/../b","a/evil:stream","a/.runtime/token","a/..\\x","z/file"])
def test_archive_safety(tmp_path,file):
    target = tmp_path / "test.zip"
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr(file,"wrong")
    with pytest.raises(ValueError):
        updater.unpack(target,tmp_path,"a")


def test_reject_mismatched_download(monkeypatch):
    monkeypatch.setattr(updater,"get",lambda url,_: b"0"*64+b"  "+updater.ASSET.encode() if url.endswith(".txt") else b"bad")
    with pytest.raises(ValueError, match="校验失败"):
        updater.download("2026.12.24.1")
