import io
import json
from pathlib import Path
import random
import shutil
import subprocess
import wave
from urllib.error import HTTPError

import pytest

from echo_eval import cloud_model_relay as relay, file_access
from echo_eval.judge import dialogue_quality as q
from echo_eval.judge import dialogue_mos_gateway as gateway
from echo_eval.judge import dialogue_session_mos as session


MODEL = dict(api_format="dashscope", model_id="qwen3.5-omni-plus",
             api_key="test", base_url="https://example.invalid/")


def sample(pcm):
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", ""))
        stream.writeframes(pcm)
    return out.getvalue()


@pytest.mark.parametrize("status,total", [(408,3),(429,3),(500,3),(502,3),(503,3),(504,3),
                                           (400,1),(401,1),(403,1),(413,1),(422,1)])
def test_only_transient_audio_errors_retried(status, total, monkeypatch):
    calls, delays = [], []
    def fail(request, **kwargs):
        calls.append(request)
        raise HTTPError(request.full_url, status, "secret body", {}, io.BytesIO(b"private details"))
    monkeypatch.setattr(gateway,"urlopen",fail)
    monkeypatch.setattr(q.time,"sleep",delays.append)
    r=q.evaluate("mos",MODEL,{}, {}, b"RIFF")
    assert len(calls)==r["attempts"]==total
    assert r["reason"]==f"评分网关 HTTP {status}"
    assert delays==[1,2][:total-1]


def test_session_retries_then_caches_the_entire_sequence(monkeypatch):
    calls=[]
    def submit(model,prompt,parts):
        calls.append(parts)
        if len(calls)<3:
            raise q.JudgeClientError("connection") from TimeoutError()
        return '{"voiceOutput":4,"responseContent":3.5,"overall":4.5,"reason":"ok"}'
    monkeypatch.setattr(q,"submit_audio",submit)
    monkeypatch.setattr(q.time,"sleep",lambda s:None)
    audio=(b"fLaC1", b"fLaC2")
    saved=q.evaluate("e2e_mos",MODEL,{}, {},audio)
    assert saved["score"]==4 and saved["attempts"]==3
    assert q.evaluate("e2e_mos",MODEL,{},saved,audio)==saved and calls==[audio]*3
    assert q.evaluate("e2e_mos",MODEL,{},saved,audio[::-1])["attempts"]==1
    assert calls[-1]==audio[::-1]


def test_invalid_mos_does_not_trigger_network_retries(monkeypatch):
    monkeypatch.setattr(q,"submit_audio",lambda *args:'{"score":10,"reason":"bad"}')
    result=q.evaluate("mos",MODEL,{}, {},b"RIFF")
    assert result["status"]=="error" and result["attempts"]==1


@pytest.mark.parametrize("failure,status", [(TimeoutError(),504),(ConnectionResetError(),502),
                                             (HTTPError(MODEL["base_url"],401,"secret",{},io.BytesIO()),401)])
def test_relay_preserves_safe_error_type(monkeypatch,capsys,failure,status):
    def fail(*args,**kwargs):
        raise failure
    monkeypatch.setattr(gateway,"urlopen",fail)
    monkeypatch.setattr(relay,"load_vl_eval_config",lambda **kwargs:MODEL)
    request = {"profile":"audio_mos","messages":[{"content":[gateway.audio_item(b"RIFF"),{"text":"input"}]}]}
    monkeypatch.setattr(relay.sys,"stdin",io.StringIO(json.dumps(request)))
    relay.main()
    assert json.loads(capsys.readouterr().out)=={"audioError":status}


@pytest.mark.skipif(not shutil.which("ffmpeg"),reason="requires ffmpeg")
def test_whole_session_preserved_through_model_relay(monkeypatch):
    monkeypatch.setattr(session,"INLINE_BYTES",100000)
    pcm=b"".join(bytes([b,0]) for b in random.Random(13).randbytes(210000))
    pieces,kind=session.transport_audio(sample(pcm),MODEL)
    assert kind=="lossless_parts" and 1<len(pieces)<=16
    assert all(len(p)<=session.INLINE_BYTES for p in pieces)
    restored=b"".join(subprocess.check_output(
        ["ffmpeg","-loglevel","error","-i","pipe:0","-f","s16le","pipe:1"],input=p) for p in pieces)
    assert restored==pcm
    class Response(io.BytesIO):
        headers={"Content-Type":"application/json"}
    calls=[]
    def receive(request,**kwargs):
        messages=json.loads(request.data)["input"]["messages"]
        calls.append(messages)
        return Response(b'{"output":{"choices":[{"message":{"content":[{"text":"ok"}]}}]}}')
    monkeypatch.setattr(gateway,"urlopen",receive)
    assert gateway.submit_audio(MODEL,"prompt",pieces)=="ok"
    assert relay.relay_audio(MODEL,calls[0])=="ok"
    assert len(calls)==2 and calls[0]==calls[1] and len(calls[0][0]["content"])==len(pieces)+1
    with pytest.raises(ValueError):
        session.transport_audio(sample(pcm),dict(MODEL,model_id="unknown-model"))


@pytest.mark.parametrize("uri",["https://example.invalid/private", "data:audio/wav;base64,***"])
def test_relay_rejects_external_urls_and_malformed_audio(uri):
    with pytest.raises(ValueError):
        relay.relay_audio(MODEL,[dict(content=[{"audio":uri},{"text":"prompt"}])])


def capture(batch,number,played=True):
    d=batch/str(number)
    d.mkdir(parents=True)
    (d/"steps").mkdir()
    (d/"steps"/"microphone.wav").write_bytes(sample(b"\x00\x20"*16000))
    q.write_atomic(d/"voice.json",dict(case_id=str(number),turn=1,expected_text="测试",
                                        question_playback_completed=played))
    return dict(case_id=str(number),run_dir=str(d))


def test_sessions_only_missing_metrics_idempotent_with_file_locks(tmp_path,monkeypatch):
    batch=tmp_path/"batch"
    cases=[capture(batch,n,n!=3) for n in (1,2,3)]
    q.write_atomic(batch/"summary.json",dict(results=cases))
    original=batch/"quality"/"1"
    original.mkdir(parents=True)
    q.write_atomic(original/"session.json",dict(case_id="1",rounds=1,status="scored",score=4.5))
    untouched=(original/"session.json").read_bytes()
    called=[]
    def model(*args):
        called.append(1)
        return '{"voiceOutput":3,"responseContent":3,"overall":3,"reason":"ok"}'
    monkeypatch.setattr(q,"submit_audio",model)
    locked={"session.wav","session.json","metrics.json"}
    replace=Path.replace
    def flaky(src,target):
        if target.name in locked:
            locked.remove(target.name)
            error=PermissionError("transient")
            error.winerror=5
            raise error
        return replace(src,target)
    monkeypatch.setattr(Path,"replace",flaky)
    monkeypatch.setattr(file_access.time,"sleep",lambda s:None)
    out=batch/"session-recovery"
    q.write_atomic(tmp_path/"metrics.json",{})
    for _ in range(2):
        summary=q.recover_batch_sessions(batch,out,MODEL)
        assert summary["e2e_mos_status"]=={"scored":2,"skipped":1}
        assert summary["e2e_mos_mean"]==3.75
    assert not locked and called==[1]
    assert (original/"session.json").read_bytes()==untouched
    assert not (batch/"quality"/"2").exists()
    with pytest.raises(ValueError):
        q.recover_batch_sessions(batch,batch/"quality",MODEL)
    with pytest.raises(ValueError):
        q.recover_session(batch/"3",out/"2",MODEL)
    with pytest.raises(ValueError):
        q.recover_batch_sessions(batch,batch/"1",MODEL)
    with pytest.raises(ValueError):
        q.recover_batch_sessions(batch, out.parent/"quality"/"recovery",MODEL)
