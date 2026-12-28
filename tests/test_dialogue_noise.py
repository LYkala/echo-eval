"""Noise must be repeatable across SNR sweeps, retries, preview and capture."""
from array import array
import csv
import hashlib
import math
from types import SimpleNamespace
import wave
from zipfile import ZipFile

import pytest

from echo_eval.cases import dialogue_noise as noise
from echo_eval.cases.dialogue_cases import load_dialogue_cases
from echo_eval.cases.noise_preview import preview
from echo_eval.judge.dialogue_evidence import asr_score
from echo_eval.judge.dialogue_quality import publish
from echo_eval.runner.dialogue_voice import load_batch
from echo_eval.runner.noise_mix import mix, read_pcm


def write_wav(path, data, rate=16000):
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(array("h", data).tobytes())


def plan(**options):
    return dict(dict(kind="opposite", language="zh", numbers=[], snrDb=10), **options)


@pytest.mark.parametrize("bad", [
    dict(snrDb=True), dict(snrDb=float("nan")), dict(snrDb=41), dict(numbers=[1,1]),
    dict(numbers=[True]), dict(language="../../other"), dict(kind="vacuum-cleaner"),
    dict(numbers=[11]), dict(kind="../bad"), dict(language=None), dict(kind=[]),
])
def test_invalid_noise_rejected(bad):
    with pytest.raises(ValueError):
        noise.parse_plan(plan(**bad))


def test_catalog_and_allocation(tmp_path):
    assert len(noise.catalog()["assets"]) == 62
    assert len(noise.catalog()["genderByAudio"]) == 247
    first = next(iter(noise.catalog()["genderByAudio"].items()))
    assert noise.gender({"audio_sha256":first[0]}) == first[1]
    csv_file = tmp_path / "data.csv"
    csv_file.write_text("id,turn,expected_text,reference_voice,speaker_id,gender\n" +
                        "a,1,x,甲-男,,\nb,1,x,,female,\na,2,x,,,M\n" +
                        "".join(f"b,{i},x,,,男\n" for i in range(2,6)), encoding="utf8")
    cases = load_dialogue_cases(csv_file)
    auto = noise.allocate(cases, plan())
    assert auto[2] == auto[8] == "female-speech"
    assert auto[3] == "male-speech"
    assert auto[4] == "female-speech-02"
    manual = noise.allocate(cases, plan(kind="same", numbers=[7,3], language="en"))
    assert manual[2] == "en-male-speech-03" and manual[3] == "en-female-speech-03"
    assert manual[4] == "en-male-speech-07"
    assert manual == noise.allocate(cases, plan(kind="same", numbers=[3,7], language="en",snrDb=0))
    cases[0].rounds[0].metadata = {}
    with pytest.raises(ValueError, match="性别"):
        noise.allocate(cases, plan())
    assert set(noise.allocate(cases, plan(kind="kitchen-sink", language="")).values()) == {"kitchen-sink"}


@pytest.mark.parametrize("rate", [16000, 24000])
@pytest.mark.parametrize("snr", [-5, 0, 5, 10, 20])
def test_mix_uses_annotation_preserves_frames_and_snr(tmp_path, rate, snr):
    original = [0]*(rate//10) + [28000,-25000]*(rate//4) + [0]*(rate//5)
    write_wav(tmp_path/"source.wav", original, rate)
    raw = (tmp_path/"source.wav").read_bytes()
    info = mix(tmp_path/"source.wav",tmp_path/"out.wav",array("h",[500,-300,900]*17),
               {"speechOnsetMs":"100", "speechOffsetMs":"600"},snr)
    samples, hz = read_pcm(tmp_path/"out.wav")
    assert hz == rate and len(samples)==len(original) and max(map(abs,samples)) <= 32767
    assert (tmp_path/"source.wav").read_bytes()==raw and info["region"]=="annotated_speech"
    region = slice(rate//10,rate*6//10)
    signal = [x*info["mixGain"] for x in original[region]]
    measured = 10*math.log10(sum(x*x for x in signal) / sum((m-x)**2 for m,x in zip(samples[region],signal)))
    assert abs(measured-snr) < .01 and abs(info["measuredSnrDb"]-measured)<.001


def test_silence_and_bad_region_do_not_send_clean_audio(tmp_path):
    source = tmp_path/"source.wav"
    output = tmp_path/"out.wav"
    write_wav(source, [100]*800)
    with pytest.raises(ValueError,match="静音"):
        mix(source, output, array("h",[0]), {}, 0)
    with pytest.raises(ValueError,match="越界"):
        mix(source, output, array("h",[3]), {"speechOnsetMs":0,"speechOffsetMs":100}, 0)
    assert not output.exists()


def test_prefetch_preview_retry_and_report(tmp_path,monkeypatch):
    dataset = tmp_path/"dataset.csv"
    dataset.write_text("id,turn,expected_text,audio_path,gender\na,1,hello,q.wav,male\nb,1,hello,q.wav,male\n")
    audio = tmp_path/"audio"
    audio.mkdir()
    write_wav(audio/"q.wav", [400,-600]*8000)
    with ZipFile(tmp_path/"test.zip","w") as z:
        z.write(dataset,"cases.csv")
        z.write(audio/"q.wav","audio/q.wav")
    assets = {}
    for i, key in enumerate(["female-speech","female-speech-02"]):
        path = tmp_path / (key+".wav")
        write_wav(path,[100+i,-50,0]*300)
        assets[key] = dict(sha256=noise.file_hash(path), name=f"female {i+1}")
    monkeypatch.setattr(noise,"catalog",lambda:dict(assets=assets,genderByAudio={}))
    fetched = []
    def download(job,kind,path,name):
        assert kind=="dialogue-noise" and job["id"]=="1"
        fetched.append(name)
        path.write_bytes((tmp_path/(name+".wav")).read_bytes())
    client = SimpleNamespace(download=download)
    for _ in range(2):
        noise.fetch_assets(client,dict(id="1"),dataset,tmp_path,plan())
    assert fetched==["female-speech","female-speech-02"]
    mixed=tmp_path/"mixed"
    args = SimpleNamespace(excel=dataset,case_id="b",noise=plan(),noise_cache=tmp_path,audio_dir=audio,mixed_dir=mixed)
    row = load_batch(args)[0].rounds[0]
    info = row.noise_mix
    assert info["assetId"]=="female-speech-02" and info["region"]=="whole_recording"
    data = preview(tmp_path/"test.zip",plan(),"b",tmp_path)
    assert data==(args.audio_dir/row.metadata["audio_path"]).read_bytes()
    assert info["mixedSha256"]==hashlib.sha256(data).hexdigest()
    assert (audio/"q.wav").read_bytes()!=data
    clean = load_batch(SimpleNamespace(excel=dataset,case_id="b",audio_dir=audio))[0].rounds[0]
    assert clean.metadata["audio_path"]=="q.wav" and clean.noise_mix is None
    meta=dict(question_playback_completed=True,language="en",expected_text="hello",asr_text="hello")
    record=dict(case_id="b",turn=1,question="hello",asr=asr_score(meta,[]),timing={},played=True,
                text=dict(status="skipped"),mos=dict(status="skipped"),noise_mix=info)
    publish(tmp_path,[record],1,"completed")
    with (tmp_path/"turns.csv").open(encoding="utf-8-sig") as stream:
        r=next(csv.DictReader(stream))
        assert r["干扰素材编号"]=="female-speech-02" and r["混音SHA256"]==info["mixedSha256"]
    assert "问句混噪" in (tmp_path/"turns.html").read_text("utf8")
    path=tmp_path/(info["assetSha256"]+".wav")
    path.write_bytes(b"broken transfer")
    with pytest.raises(ValueError,match="校验失败"):
        load_batch(SimpleNamespace(excel=dataset,case_id="b",noise=plan(),noise_cache=tmp_path,
                                   audio_dir=audio,mixed_dir=mixed))
