package com.huawei.aisf.voiceassistant.application;

import android.app.Application;
import com.huawei.aisf.voiceassistant.runtime.VoiceRuntimeHost;

public final class ObservationApplication extends Application {
    public VoiceRuntimeHost voice() {
        throw new UnsupportedOperationException("Compile-only declaration");
    }
}
