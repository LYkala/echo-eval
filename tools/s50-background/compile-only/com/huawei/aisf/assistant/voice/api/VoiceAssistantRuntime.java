package com.huawei.aisf.assistant.voice.api;

import com.huawei.aisf.gateway.api.LoginApi;
import com.huawei.aisf.gateway.api.WireTraffic;
import com.huawei.aisf.text.api.SessionApi;

public interface VoiceAssistantRuntime {
    LoginApi login();
    SessionApi sessions();
    WireTraffic wireTraffic();
}
