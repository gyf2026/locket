#pragma once

#include <functional>

class AudioCodec;

namespace LocketRecorder {
enum class Mode { Listening, Recording, Quiet, Muted, CardError, Recovering };
enum class VoiceSample { Idle, Starting, Recording, Queued, Uploading, Saved, TooShort, Rejected, Uncertain, Error };

struct Status {
    Mode mode;
    int battery;
    bool charging;
    bool backend_connected;
    unsigned cached_seconds;
    int brightness;
    VoiceSample voice_sample;

    bool operator==(const Status&) const = default;
};

bool Start(AudioCodec* codec, std::function<void(const Status&)> show_status);
bool IsActive();
bool IsRecovering();
bool WakeForButton();
void ToggleMute();
void AdjustBrightness(int delta);
void BeginVoiceSample();
void EndVoiceSample();
}
