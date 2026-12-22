package com.huawei.aisf.voiceassistant.runtime;

import com.huawei.aisf.assistant.voice.api.VoiceAssistantRuntime;
import com.huawei.aisf.voiceassistant.diagnostics.observation.ObservationSession;
import java.util.concurrent.CompletionStage;

public final class VoiceRuntimeHost {
    public VoiceAssistantRuntime runtime;

    public ObservationSession acquireLive(ObservationSession session) {
        throw new UnsupportedOperationException("Compile-only declaration");
    }

    public CompletionStage<Void> connectForWake() {
        throw new UnsupportedOperationException("Compile-only declaration");
    }
}
