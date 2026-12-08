"""Locate the end of an attributed S50 reply in the actual microphone recording."""
import io
import json
import wave

from echo_eval.judge.voice_first_sound import align_question, quantile, read_levels, speech_bounds


def mos_input(subtitle, bounds):
    data = {"subtitle": subtitle}
    if bounds.get("interrupted"):
        data["评判范围"] = "设备中途停止播放。只评录音中实际播出的片段与对应字幕，未播出的后续文字不计入读音或完整性扣分。"
    return data


def acoustic_reply_clip(directory, meta):
    if meta.get("match_status") != "matched" or not meta.get("tts_first_output"):
        raise ValueError("缺少本轮已归属的正文播报")
    outputs = (meta.get("attribution") or {}).get("outputs") or []
    if not outputs or any(o.get("source_turn") != meta.get("turn") for o in outputs):
        raise ValueError("正文输出归属不清或跨录音窗口")
    idx = meta.get("question_event_index")
    events = json.loads((directory/"timeline.json").read_text(encoding="utf-8-sig"))
    if type(idx) is not int or not 0 <= idx < len(events):
        raise ValueError("缺少本轮播报观察窗口")
    def token(e):
        return (e.get("session_id"), e.get("record_seq"), e.get("output_epoch"))
    linked = {token(o) for o in outputs}
    observed = {token(e) for e in events[idx:] if e.get("event") == "TTS_FIRST_OUTPUT" and not e.get("suppressed")}
    if not observed or observed != linked or any(k[0] is None or k[1] is None for k in linked):
        raise ValueError("录音窗口含未核实归属的播报事件")

    media = directory/"steps" if (directory/"steps/microphone.wav").is_file() else directory
    path = media/"microphone.wav"
    levels, _ = read_levels(path)
    metrics = meta.get("voice_metrics") or {}
    bounds = meta.get("mic_start_device_bounds_ms")
    if not (isinstance(bounds,list) and len(bounds)==2 and all(type(n) in (int,float) for n in bounds)
            and 0 <= bounds[1]-bounds[0] <= 1000 and all(type(o.get("output_ms")) in (int,float) for o in outputs)):
        raise ValueError("缺少设备输出到录音的时间映射")
    # Allow alignment uncertainty on the first output. A late final packet is a
    # lower bound on the end of this reply, even when it spans several segments.
    earliest = min(o["output_ms"] for o in outputs)-bounds[1]
    latest = max(o["output_ms"] for o in outputs)-bounds[1]
    tail = metrics.get("question_tail_ms")
    if not isinstance(tail,(int,float)):
        ref, _ = read_levels(media/"question.wav")
        first,last = speech_bounds(ref)
        lag,_ = align_question(ref, levels, first,last)
        tail = lag + last*10
    noise = max(18.,quantile(levels,.15)*4)
    lo = max(0, int(tail//10), int((earliest-250)//10))
    groups = []
    for i in range(lo,len(levels)):
        if levels[i] < noise:
            continue
        if not groups or i-groups[-1][-1] > 8:
            groups.append([])
        groups[-1].append(i)
    phrases = [g for g in groups if len(g)>=12]
    if not phrases:
        raise ValueError("已归属播报窗口内没有持续的回复声音")
    start = phrases[0][0]
    known = metrics.get("reply_onset_ms")
    if start*10 > earliest+5500 and not (isinstance(known,(int,float)) and abs(start*10-known)<=300):
        raise ValueError("回复起音与设备首播事件不匹配")
    if start<8 or max(levels[start-8:start]) >= noise:
        raise ValueError("回复起音与此前声音无法分离")

    # Include short final syllables after the last sustained phrase. Reject a second
    # distant short sound rather than silently appending unrelated audio.
    last = phrases[-1][-1]
    for g in groups:
        if g[0] <= last or len(g)<3:
            continue
        if g[0]-last > 100:
            raise ValueError("回复后另有无法归属的短声音")
        last=g[-1]
    end_ms = (last+1)*10
    if end_ms < latest-100:
        raise ValueError("末段声音早于本轮最后一次播报输出")
    quiet_ms = (len(levels)-groups[-1][-1]-1)*10
    idle = (meta.get("followup_device_state") or {}).get("playback")=="IDLE"
    if quiet_ms < (450 if idle else 1000):
        raise ValueError("录音在回复持续或尾部静音不足时结束")
    start_ms = start*10
    buf = io.BytesIO()
    with wave.open(str(path),"rb") as src, wave.open(buf,"wb") as dst:
        if src.getnchannels()!=1 or src.getsampwidth()!=2:
            raise ValueError("需要单声道 PCM16 录音")
        rate=src.getframerate()
        src.setpos(start_ms*rate//1000)
        dst.setparams((1,2,rate,0,"NONE",""))
        dst.writeframes(src.readframes(end_ms*rate//1000-start_ms*rate//1000))
    return buf.getvalue(),dict(start_ms=start_ms,end_ms=end_ms,tail_quiet_ms=quiet_ms,
            source="microphone.wav",end_basis="同轮输出归属＋录音声学尾界",tail_rule="acoustic_v1",
            interrupted=meta.get("recording_end_reason")=="interrupted_reply_ready")
