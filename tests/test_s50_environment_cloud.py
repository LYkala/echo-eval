"""Exercise the original launcher and the opt-in parent lifecycle without a live S50."""
import json
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import pytest

from echo_eval import cloud_agent
from echo_eval.runner import dialogue_text, dialogue_diagnostics
from echo_eval.s50_local import cloud, environment, releases
from echo_eval.s50_local.catalog import Stop, TARGETS, identify, catalog
from echo_eval.s50_local.device import State
from test_s50_local import Sim


@pytest.fixture
def setup(tmp_path,monkeypatch):
    device = Sim()
    device.log_levels = ["INFO"]
    def log_shell(adb, command, timeout):
        assert adb is device
        if command.startswith("getprop"):
            return device.log_levels[-1]
        device.log_levels.append(command.split()[-1])
    monkeypatch.setattr(cloud_agent,"AdbClient",lambda *_:device)
    monkeypatch.setattr(dialogue_text,"shell_bytes",log_shell)
    device.permissions = lambda: (True,True)
    device.guard = lambda: None
    monkeypatch.setattr(cloud,"STATE",tmp_path/"state")
    monkeypatch.setattr(cloud,"ensure_builtin",lambda *_:None)
    monkeypatch.setattr(cloud,"select",lambda _: device)
    monkeypatch.setattr(environment,"assets",lambda _,site:site)
    folder = tmp_path/"data"
    folder.mkdir()
    csv = folder/"dataset.csv"
    csv.write_text("language\nen\n")
    monkeypatch.setattr(cloud_agent,"dataset_dir",lambda *_:folder)
    args = dict(id="job_safe", attempt=1, claimId="fake", extension=".zip",backend="mock",
                taskType="dialogue-voice",params=dict(dialogue_adb_wake=True,dialogue_environment="builtin"))
    return device,csv,args


def start(tmp_path, job, stack, post):
    client=SimpleNamespace(post=post,download=lambda *_:pytest.fail("unexpected"))
    return cloud_agent.start_worker(client,job,tmp_path,cloud_agent.REPO_ROOT/"configs/device.yaml.example",
                                    tmp_path/"active.json",resources=stack)


@pytest.mark.parametrize("code",["zh","en","ar",None])
def test_keep_scored_worker_and_restore(setup,monkeypatch,tmp_path,code):
    device,csv,job = setup
    original=device.state()
    if not code:
        del job["params"]["dialogue_environment"]
        monkeypatch.setattr(cloud,"select",lambda _:pytest.fail("ordinary task touched environment"))
    else:
        csv.write_text("language\n"+code+"\n")
    def launch(args,**options):
        assert device.log_levels == ["INFO", "DEBUG"]
        assert options["env"][dialogue_diagnostics.TIMING_SETUP_ENV] == "enabled"
        assert "echo_eval.runner.cloud_voice" in args and "--no-quality" not in args
        assert args[-2:]==["--wake-mode","adb"]
        assert device.state()== (State(*TARGETS[code]) if code else original)
        return "launched"
    monkeypatch.setattr(cloud_agent.subprocess,"Popen",launch)
    with ExitStack() as stack:
        assert start(tmp_path,job,stack,lambda *a,**kw:dict(command=None))=="launched"
        assert cloud.pending()==bool(code)
    assert not cloud.pending() and device.state()==original
    assert device.log_levels == ["INFO", "DEBUG", "INFO"]
    if not code:
        assert device.history==[]


@pytest.mark.parametrize("problem",["mixed","unknown","not-adb","voiceprint","background","stop","lost","spawn","worker"])
def test_failed_or_cancelled_job(setup,monkeypatch,tmp_path,problem):
    device,csv,job = setup
    if problem=="mixed":
        csv.write_text("language\nzh\nar\n")
    if problem=="unknown":
        job["params"]["dialogue_environment"]="../"
    if problem=="not-adb":
        job["params"]["dialogue_adb_wake"]=False
    if problem=="voiceprint":
        job["params"]["dialogue_voiceprint"]=True
    if problem=="background":
        job["background"]={"lanes":[]}
    original=device.state()
    def post(*a,**kw):
        changed=bool(device.history)
        if changed and problem=="lost":
            raise TimeoutError()
        return dict(command="stop" if changed and problem=="stop" else None)
    def launch(*a,**kw):
        if problem=="spawn":
            raise OSError("spawn")
        assert problem=="worker"
    monkeypatch.setattr(cloud_agent.subprocess,"Popen",launch)
    with pytest.raises((Stop,InterruptedError,OSError,RuntimeError)):
        with ExitStack() as stack:
            if problem=="background":
                with cloud.prepare(job,csv,None,None,None,print):
                    pytest.fail("unexpected")
            else:
                start(tmp_path,job,stack,post)
                assert problem=="worker"
                raise RuntimeError("interrupt")
    assert device.state()==original and not cloud.pending()
    assert device.log_levels == (["INFO", "DEBUG", "INFO"] if problem in ("spawn", "worker") else ["INFO"])


def test_crash_recovery_pinned_to_device(setup):
    device,csv,job=setup
    original=device.state()
    with pytest.raises(Stop,match="恢复未完成"):
        with cloud.prepare(job,csv,None,None,lambda:dict(command=None),print):
            device.busy=True
    assert cloud.pending() and device.pair=="EG"
    device.busy=False
    device.identity="another"
    with pytest.raises(Stop,match="属于另一台"):
        cloud.recover(None, print)
    device.identity=Sim.identity
    cloud.recover(None,print)
    assert device.state()==original and not cloud.pending()


def test_signed_release(tmp_path,monkeypatch):
    import base64,hashlib
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    key=Ed25519PrivateKey.generate()
    pub=tmp_path/"publisher.pem"
    pub.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setattr(releases,"APKS",tmp_path)
    monkeypatch.setattr(releases,"PUBLIC",pub)
    files={"app":b"test main"*10,"test":b"test runner"*10}
    fingerprint=catalog()["EG"]["app"]["certs"][0]
    info={"schema":1,"site":"EG"}
    for k,v in files.items():
        info[k]=dict(size=len(v),sha256=hashlib.sha256(v).hexdigest(),signer=fingerprint,version="84" if k=="app" else "-")
    def sign():
        data=json.dumps(info).encode()
        files["manifest"]=json.dumps(dict(data=data.decode(),signature=base64.b64encode(key.sign(data)).decode())).encode()
        return hashlib.sha256(data).hexdigest()
    def download(name,path):
        path.write_bytes(files[name])
    rid=sign()
    with releases.version(rid,"EG",download) as chosen:
        assert chosen=="EG@"+rid
        assert identify([info[role]["sha256"] for role in files if role!="manifest"])==chosen
    assert chosen not in catalog()
    with pytest.raises(Stop):
        with releases.version(rid,"CN-B",download):
            pytest.fail()
    (tmp_path/"releases"/rid/"app.apk").write_bytes(b"corrupt")
    with pytest.raises(Stop,match="摘要"):
        with releases.version(rid,"EG",download):
            pytest.fail()
    info["app"]["version"]="85"
    with pytest.raises(Stop,match="签名或版本"):
        with releases.version(sign(),"EG",download):
            pytest.fail()


def test_fetch_pinned_pairs_once_and_reject_corrupt_bytes(tmp_path, monkeypatch):
    import hashlib
    mock = catalog()
    data = {}
    for site in ("CN-B", "EG"):
        for role, item in mock[site].items():
            body = (site + "/" + role).encode()
            item.update(sha256=hashlib.sha256(body).hexdigest(), size=len(body))
            data["builtin-" + item["sha256"]] = body
    monkeypatch.setattr(releases, "catalog", lambda: mock)
    monkeypatch.setattr(releases, "APKS", tmp_path)
    called = []
    def fetch(name, path):
        called.append(name)
        path.write_bytes(data[name])
    for _ in range(2):
        releases.ensure_builtin(fetch, print)
    assert len(called) == len(data) == 4
    assert set(called) == set(data)
    bad = tmp_path / mock["EG"]["app"]["name"]
    bad.write_bytes(b"bad")
    with pytest.raises(Stop, match="校验失败"):
        releases.ensure_builtin(lambda name, path: path.write_bytes(b"bad"), print)
    assert bad.read_bytes() == b"bad"
    releases.ensure_builtin(fetch, print)
    assert len(called) == 5 and bad.read_bytes() == b"EG/app"


def test_no_device_action_on_failed_preload(setup, monkeypatch):
    device, csv, job = setup
    def fail(*_):
        raise OSError("missing")
    monkeypatch.setattr(cloud, "ensure_builtin", fail)
    with pytest.raises(Stop, match="未更改设备"):
        with cloud.prepare(job, csv, None, None, None, print):
            pytest.fail()
    assert not device.history and not cloud.pending()
