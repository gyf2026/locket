#include "locket_recorder.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cinttypes>
#include <charconv>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <dirent.h>
#include <map>
#include <mutex>
#include <optional>
#include <string>
#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>
#include <vector>

#include "audio/audio_codec.h"
#include "backlight.h"
#include "board.h"
#include "cJSON.h"
#include "display/display.h"
#include "driver/gpio.h"
#include "driver/sdspi_host.h"
#include "driver/spi_common.h"
#include "esp_crt_bundle.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_pm.h"
#include "esp_random.h"
#include "esp_system.h"
#include "soc/esp32s3/rtc.h"
#include "esp_vadn_models.h"
#include "model_path.h"
#include "esp_wifi.h"
#include "esp_vfs_fat.h"
#include "ota.h"
#include "settings.h"
#include "system_info.h"
#include "wifi_station.h"

extern const uint8_t locket_vadnet_bin[] asm("_binary_locket_vadnet_bin_start");

namespace {
using LocketRecorder::VoiceSample;
constexpr char kTag[] = "LocketRecorder";
constexpr char kMount[] = "/sdcard";
constexpr char kDirectory[] = "/sdcard/LOCKREC";
constexpr int kRate = 16000;
constexpr int kFrameSamples = 480;
constexpr size_t kTargetClipBytes = kRate * sizeof(int16_t) * 10;
// Match the Locket recording endpoint's maximum request duration.
constexpr size_t kMaxClipBytes = kRate * sizeof(int16_t) * 15;
constexpr int32_t kDefaultCacheMinutes = 180;
constexpr int32_t kMaxCacheMinutes = 360;
constexpr int64_t kCachePollMs = 30000;
constexpr int64_t kClockMinimum = 1577836800000LL;
constexpr uint32_t kMagic = 0x4c4b5231;
constexpr int kSyncFrames = 33;
constexpr int kFrameMs = 30;
constexpr int kPreRollFrames = 15;
constexpr int kClipBoundaryQuietMs = 300;
constexpr int kMinimumSpeechRms = 600;
constexpr int kMaxSpeechCrossings = (kFrameSamples - 1) * 22 / 100;
constexpr int kSpeechTriggerFrames = 8;
constexpr int kMinSpeechMs = 192;
constexpr int kMinNoiseMs = 96;
constexpr int kSleepAfterMs = 180000;
constexpr uint32_t kScreenTimeoutMs = 10000;
constexpr size_t kFrameBytes = kFrameSamples * sizeof(int16_t);
constexpr size_t kAudioBytesPerSecond = kRate * sizeof(int16_t);
constexpr size_t kMinVoiceBytes = 3 * kAudioBytesPerSecond;
constexpr size_t kMaxVoiceBytes = 120 * kAudioBytesPerSecond;
constexpr char kVoiceTemp[] = "/sdcard/LOCKREC/VOICE.TMP";
constexpr char kVoiceReady[] = "/sdcard/LOCKREC/VOICE.PCM";
constexpr char kVoiceSending[] = "/sdcard/LOCKREC/VOICE.SND";

enum class PcmWrite { Incomplete, Complete, PossiblyComplete };

PcmWrite WritePcm(esp_http_client_handle_t http, FILE* file, size_t bytes) {
    char buffer[2048];
    while (bytes) {
        const size_t count = std::min(bytes, sizeof(buffer));
        if (fread(buffer, 1, count, file) != count) return PcmWrite::Incomplete;
        size_t sent = 0;
        while (sent < count) {
            const int written = esp_http_client_write(http, buffer + sent, count - sent);
            if (written <= 0) return bytes == count ? PcmWrite::PossiblyComplete : PcmWrite::Incomplete;
            sent += written;
        }
        bytes -= count;
    }
    return PcmWrite::Complete;
}

struct RecordHeader {
    uint32_t magic;
    uint32_t sequence;
    uint64_t boot;
    int64_t recorded_ms;
    int64_t monotonic_ms;
};

struct SpeechFrame {
    std::array<int16_t, kFrameSamples> pcm;
    int64_t monotonic_ms;
};

struct Clip {
    uint32_t sequence;
    size_t size;
    uint64_t boot;

    size_t AudioBytes() const { return (size - sizeof(RecordHeader)) & ~size_t{1}; }
};

// The RTC counter continues through software resets and deep sleep. Keep the
// recording ID sequence in the same retention domain so retries stay unique.
struct RecordingSession {
    uint64_t id;
    uint64_t inverse_id;
    uint32_t next;
    uint32_t inverse_next;
};
RTC_NOINIT_ATTR RecordingSession retained_session;

int64_t MonotonicMs() {
    return esp_rtc_get_time_us() / 1000;
}

std::string DecimalTimestamp(int64_t timestamp) {
    char buffer[24];
    auto converted = std::to_chars(buffer, buffer + sizeof(buffer), timestamp);
    return std::string(buffer, converted.ptr);
}

std::string Path(uint32_t sequence, const char* extension) {
    char name[48];
    snprintf(name, sizeof(name), "%s/R%07" PRIX32 ".%s", kDirectory, sequence, extension);
    return name;
}

bool ParseName(const char* name, uint32_t& sequence) {
    if (strlen(name) != 12 || name[0] != 'R' || name[8] != '.' ||
        strspn(name + 1, "0123456789ABCDEFabcdef") != 7) {
        return false;
    }
    char hex[8]{};
    memcpy(hex, name + 1, 7);
    char* end = nullptr;
    sequence = strtoul(hex, &end, 16);
    return end == hex + 7 && sequence > 0;
}

class Recorder {
public:
    bool Start(AudioCodec* codec, std::function<void(const LocketRecorder::Status&)> show_status);
    void ToggleMute();
    bool WakeForButton();
    void AdjustBrightness(int delta);
    void BeginVoiceSample();
    void EndVoiceSample();
    bool active() const { return active_; }
    bool recovering() const { return recovering_; }

private:
    bool Mount();
    void CardFailure(const char* operation) {
        const int error = errno;
        if (!card_error_.exchange(true))
            ESP_LOGE(kTag, "SD failure: %s errno=%d", operation, error);
    }
    void RetryStorage();
    sdmmc_card_t* card_ = nullptr;
    std::atomic<bool> parked_{false};
    std::atomic<bool> remounting_{false};
    bool LoadDestination();
    void Recover();
    void Capture();
    void Upload();
    void PublishStatus();
    void Trim();
    bool Send(FILE* file, size_t bytes, const RecordHeader& header, int64_t recorded_ms);
    VoiceSample UploadVoiceSample();
    void FinishVoiceSample(FILE*& file, size_t bytes, bool cancel);
    void Finish(FILE*& file, uint32_t sequence, size_t bytes);
    void RefreshClock();
    void SetClock(int64_t utc, int64_t tick);
    bool RefreshCacheLimit();
    void Append(FILE*& file, uint32_t& sequence, size_t& bytes, int& frames_since_sync,
                const int16_t* data, int64_t frame_start);
    void SetQuietMode(bool quiet);
    int64_t RecordedMs(int64_t sample_ms);

    AudioCodec* codec_ = nullptr;
    std::string upload_url_;
    std::string token_;
    std::string device_id_;
    uint64_t boot_ = 0;
    std::atomic<bool> active_{false};
    std::atomic<bool> muted_{false};
    std::atomic<bool> voice_key_held_{false};
    std::atomic<VoiceSample> voice_sample_{VoiceSample::Idle};
    std::atomic<bool> backend_reachable_{false};
    std::atomic<bool> card_error_{false};
    uint32_t touch_ms_ = 0;
    int brightness_ = 40;
    bool screen_off_ = false;
    std::atomic<bool> recovering_{false};
    std::mutex screen_mutex_;
    std::atomic<bool> speech_{false};
    std::atomic<bool> quiet_{false};
    std::atomic<bool> clock_ready_{false};
    uint32_t next_sequence_ = 1;
    uint32_t sending_sequence_ = 0;
    std::mutex clips_mutex_;
    std::mutex clock_mutex_;
    int64_t clock_offset_ = 0;
    std::deque<Clip> clips_;
    std::deque<Clip> local_only_;
    std::map<uint64_t, int64_t> recovered_offsets_;
    std::function<void(const LocketRecorder::Status&)> show_status_;
    std::optional<LocketRecorder::Status> last_status_;
    int32_t cache_minutes_ = kDefaultCacheMinutes;
    size_t cached_bytes_ = 0;
    std::atomic<size_t> local_only_bytes_{0};
    std::atomic<size_t> buffered_audio_bytes_{0};
};

Recorder recorder;

bool Recorder::Mount() {
    constexpr spi_host_device_t spi_host = SPI2_HOST;
    sdmmc_host_t host = SDSPI_HOST_DEFAULT();
    host.slot = spi_host;
    host.max_freq_khz = 4000;
    spi_bus_config_t bus{};
    bus.mosi_io_num = GPIO_NUM_2;
    bus.miso_io_num = GPIO_NUM_1;
    bus.sclk_io_num = GPIO_NUM_3;
    bus.quadwp_io_num = -1;
    bus.quadhd_io_num = -1;
    bus.max_transfer_sz = 4096;
    esp_err_t err = spi_bus_initialize(spi_host, &bus, SPI_DMA_CH_AUTO);
    if (err != ESP_OK) {
        ESP_LOGW(kTag, "SPI init: %s", esp_err_to_name(err));
        return false;
    }
    sdspi_device_config_t device = SDSPI_DEVICE_CONFIG_DEFAULT();
    device.host_id = spi_host;
    device.gpio_cs = GPIO_NUM_46;
    esp_vfs_fat_sdmmc_mount_config_t mount{};
    mount.max_files = 6;
    mount.format_if_mount_failed = false;
    sdmmc_card_t* card = nullptr;
    err = esp_vfs_fat_sdspi_mount(kMount, &host, &device, &mount, &card);
    if (err != ESP_OK) {
        ESP_LOGW(kTag, "SD mount: %s", esp_err_to_name(err));
        spi_bus_free(spi_host);
        return false;
    }
    if (mkdir(kDirectory, 0700) != 0 && errno != EEXIST) {
        esp_vfs_fat_sdcard_unmount(kMount, card);
        spi_bus_free(spi_host);
        return false;
    }
    card_ = card;
    // Exercise the same FAT operations as clip finalization, without touching recordings.
    constexpr char probe[] = "/sdcard/LOCKREC/SDTEST.TMP";
    constexpr char done[] = "/sdcard/LOCKREC/SDTEST.OK";
    unlink(done);
    FILE* file = fopen(probe, "wb");
    if (!file) return false;
    const uint32_t value = esp_random();
    bool ok = fwrite(&value, sizeof(value), 1, file) == 1 &&
              fflush(file) == 0 && fsync(fileno(file)) == 0;
    if (fclose(file) || !ok || rename(probe, done)) return false;
    file = fopen(done, "rb");
    if (!file) return false;
    uint32_t check = 0;
    ok = fread(&check, sizeof(check), 1, file) == 1 && check == value;
    if (fclose(file) || !ok || unlink(done)) return false;
    ESP_LOGI(kTag, "SD self-test passed: write/sync/rename/read/delete");
    return true;
}

// Called only between uploads, after the scanner and capture task release all files.
void Recorder::RetryStorage() {
    remounting_ = true;
    if (card_) {
        esp_vfs_fat_sdcard_unmount(kMount, card_);
        card_ = nullptr;
        spi_bus_free(SPI2_HOST);
    }
    clips_.clear();
    local_only_.clear();
    recovered_offsets_.clear();
    cached_bytes_ = 0;
    local_only_bytes_ = 0;
    buffered_audio_bytes_ = 0;
    if (Mount()) {
        card_error_ = false;
        voice_key_held_ = false;
        voice_sample_ = access(kVoiceReady, F_OK) == 0 ? VoiceSample::Queued :
            access(kVoiceSending, F_OK) == 0 ? VoiceSample::Uncertain : VoiceSample::Idle;
        Recover();
        ESP_LOGI(kTag, "SD rescan %s", card_error_ ? "failed" : "complete");
    } else {
        ESP_LOGW(kTag, "SD retry failed errno=%d", errno);
    }
    remounting_ = false;
    WakeForButton();
}

void Recorder::Recover() {
    DIR* dir = opendir(kDirectory);
    if (!dir) {
        CardFailure("open directory");
        ESP_LOGW(kTag, "Cannot open the recording cache: errno %d", errno);
        return;
    }
    for (;;) {
        errno = 0;
        const auto* entry = readdir(dir);
        if (!entry) {
            if (errno != 0) {
                CardFailure("read directory");
                ESP_LOGW(kTag, "Cannot read the recording cache: errno %d", errno);
            }
            break;
        }
        uint32_t sequence;
        if (!ParseName(entry->d_name, sequence)) {
            continue;
        }
        const char* suffix = entry->d_name + 9;
        const bool partial = strcmp(suffix, "TMP") == 0;
        if (!partial && strcmp(suffix, "PCM") != 0) {
            continue;
        }
        while (voice_key_held_ || voice_sample_ == VoiceSample::Recording ||
               voice_sample_ == VoiceSample::Uploading) {
            vTaskDelay(pdMS_TO_TICKS(30));
        }
        next_sequence_ = std::max(next_sequence_, sequence + 1);
        auto path = Path(sequence, suffix);
        FILE* file = fopen(path.c_str(), "rb");
        if (!file) { CardFailure("scan clip"); break; }
        struct stat info{};
        const bool size_known = fstat(fileno(file), &info) == 0;
        const bool has_audio = size_known && info.st_size >= static_cast<off_t>(sizeof(RecordHeader) + sizeof(int16_t));
        RecordHeader header{};
        const bool valid = has_audio && fread(&header, sizeof(header), 1, file) == 1 &&
            header.magic == kMagic && header.sequence == sequence && header.monotonic_ms >= 0;
        fclose(file);
        if (!has_audio) {
            if (partial && size_known) unlink(path.c_str());
            continue;
        }
        if (!valid) {
            ESP_LOGW(kTag, "Invalid cache header for clip %08" PRIx32, sequence);
            continue;
        }
        if (partial && rename(path.c_str(), Path(sequence, "PCM").c_str()) != 0) {
            ESP_LOGW(kTag, "Cannot recover clip %08" PRIx32, sequence);
            continue;
        }
        if (header.recorded_ms >= kClockMinimum) {
            recovered_offsets_[header.boot] = header.recorded_ms - header.monotonic_ms;
        }
        clips_.push_back({sequence, static_cast<size_t>(info.st_size), header.boot});
        cached_bytes_ += info.st_size;
        buffered_audio_bytes_ += clips_.back().AudioBytes();
        if (clips_.size() % 128 == 0) {
            ESP_LOGI(kTag, "SD cache scan: %u clips", unsigned(clips_.size()));
        }
    }
    closedir(dir);
    Settings clock("locket_rec", false);
    const auto saved = clock.GetString("anchor");
    const auto split = saved.find('/');
    if (split != std::string::npos) {
        uint64_t boot{};
        int64_t offset{};
        const char* data = saved.data();
        auto id = std::from_chars(data, data + split, boot, 16);
        auto utc = std::from_chars(data + split + 1, data + saved.size(), offset);
        if (id.ec == std::errc{} && id.ptr == data + split && utc.ec == std::errc{} &&
            utc.ptr == data + saved.size() && offset > 0) recovered_offsets_[boot] = offset;
    }
    if (auto anchor = recovered_offsets_.find(boot_); anchor != recovered_offsets_.end()) {
        std::lock_guard<std::mutex> guard(clock_mutex_);
        clock_offset_ = anchor->second;
        clock_ready_ = true;
    }
    // Keep an anchor in the newest remaining clip of each boot, which uploads last.
    std::sort(clips_.begin(), clips_.end(), [](const Clip& a, const Clip& b) {
        return a.sequence < b.sequence;
    });
    // Keep recordings with unknowable dates on SD under the existing retention
    // limit. They cannot be uploaded accurately or contribute to the send queue.
    std::erase_if(clips_, [&](const Clip& clip) {
        if (clip.boot == boot_ || recovered_offsets_.contains(clip.boot)) return false;
        local_only_.push_back(clip);
        local_only_bytes_ += clip.AudioBytes();
        buffered_audio_bytes_ -= clip.AudioBytes();
        return true;
    });
    ESP_LOGI(kTag, "Cache recovery: %u queued, %u held locally without UTC",
             unsigned(clips_.size()), unsigned(local_only_.size()));
    auto pending_offsets = recovered_offsets_;
    for (auto it = clips_.rbegin(); it != clips_.rend() && !pending_offsets.empty(); ++it) {
        auto anchor = pending_offsets.find(it->boot);
        if (anchor == pending_offsets.end()) continue;
        FILE* file = fopen(Path(it->sequence, "PCM").c_str(), "r+b");
        if (!file) continue;
        RecordHeader header{};
        if (fread(&header, sizeof(header), 1, file) == 1 && header.boot == it->boot &&
            header.sequence == it->sequence && header.magic == kMagic) {
            if (header.recorded_ms >= kClockMinimum) {
                pending_offsets.erase(anchor);
            } else {
                header.recorded_ms = anchor->second + header.monotonic_ms;
                if (fseek(file, 0, SEEK_SET) == 0 && fwrite(&header, sizeof(header), 1, file) == 1 &&
                    fflush(file) == 0 && fsync(fileno(file)) == 0) pending_offsets.erase(anchor);
            }
        }
        fclose(file);
    }
    Trim();
}

void Recorder::Trim() {
    const size_t limit = static_cast<size_t>(cache_minutes_) * 60 * kAudioBytesPerSecond;
    while (cached_bytes_ > limit && (!local_only_.empty() || !clips_.empty())) {
        // Let an upload finish using its open FAT file before reclaiming that entry.
        auto& queue = local_only_.empty() ? clips_ : local_only_;
        const Clip& oldest = queue.front();
        if (oldest.sequence == sending_sequence_) {
            return;
        }
        if (unlink(Path(oldest.sequence, "PCM").c_str()) != 0 && errno != ENOENT) {
            CardFailure("trim");
            return;
        }
        ESP_LOGW(kTag, "Offline limit reached; dropped recording %08" PRIx32, oldest.sequence);
        cached_bytes_ -= oldest.size;
        if (local_only_.empty()) buffered_audio_bytes_ -= oldest.AudioBytes();
        else local_only_bytes_ -= oldest.AudioBytes();
        queue.pop_front();
    }
}

bool Recorder::LoadDestination() {
    Settings websocket("websocket", false);
    auto url = websocket.GetString("url");
    auto token = websocket.GetString("token");
    constexpr char suffix[] = "/xiaozhi/v1/";
    if (!url.ends_with(suffix) || !token.starts_with("lk_")) {
        return false;
    }
    if (url.starts_with("wss://")) {
        url.replace(0, 6, "https://");
    } else if (url.starts_with("ws://")) {
        url.replace(0, 5, "http://");
    } else {
        return false;
    }
    url.replace(url.size() - (sizeof(suffix) - 1), sizeof(suffix) - 1, "/xiaozhi/recording/");
    upload_url_ = std::move(url);
    token_ = "Bearer " + token;
    return true;
}

bool Recorder::Start(AudioCodec* codec, std::function<void(const LocketRecorder::Status&)> show_status) {
    if (codec->input_channels() != 1 || codec->input_sample_rate() != kRate
        || !LoadDestination()) {
        return false;
    }
    ESP_LOGI(kTag, "Locket SD recovery v1");
    if (!Mount()) CardFailure("mount/self-test");
    device_id_ = SystemInfo::GetMacAddress();
    codec_ = codec;
    const auto reason = esp_reset_reason();
    const bool warm = reason == ESP_RST_SW || reason == ESP_RST_DEEPSLEEP;
    if (!warm || retained_session.inverse_id != ~retained_session.id ||
        retained_session.inverse_next != ~retained_session.next || retained_session.next == 0) {
        const uint64_t id = (static_cast<uint64_t>(esp_random()) << 32) | esp_random();
        retained_session = {id, ~id, 1, ~uint32_t{1}};
    }
    boot_ = retained_session.id;
    next_sequence_ = retained_session.next;
    Settings settings("locket_rec", false);
    muted_ = settings.GetInt("muted", 0) != 0;
    brightness_ = std::clamp<int32_t>(settings.GetInt("brightness", 40), 10, 100);
    show_status_ = std::move(show_status);
    touch_ms_ = MonotonicMs();
    const auto stored_minutes = settings.GetInt("cache_minutes", kDefaultCacheMinutes);
    if (stored_minutes >= 1 && stored_minutes <= kMaxCacheMinutes) {
        cache_minutes_ = stored_minutes;
    }
    ESP_LOGI(kTag, "Offline cache limit: %" PRId32 " min", cache_minutes_);
    Board::GetInstance().GetBacklight()->SetBrightness(brightness_);
    recovering_ = true;
    PublishStatus();
    if (!card_error_) unlink(kVoiceTemp);
    if (!card_error_ && access(kVoiceReady, F_OK) == 0) {
        voice_sample_ = VoiceSample::Queued;
    } else if (!card_error_ && access(kVoiceSending, F_OK) == 0) {
        voice_sample_ = VoiceSample::Uncertain;
    }
    codec_->Start();
    codec_->SetInputGain(-12.0f);
    codec_->EnableOutput(false);
    codec_->EnableInput(!muted_);
    active_ = true;
    BaseType_t result = xTaskCreate([](void* arg) { static_cast<Recorder*>(arg)->Capture(); },
                                   "locket_capture", 8192, this, 7, nullptr);
    if (result == pdPASS) {
        result = xTaskCreate([](void* arg) { static_cast<Recorder*>(arg)->Upload(); },
                             "locket_upload", 8192, this, 3, nullptr);
    }
    if (result == pdPASS) {
        result = xTaskCreate([](void* arg) {
            auto* recorder = static_cast<Recorder*>(arg);
            if (!recorder->card_error_) recorder->Recover();
            recorder->recovering_ = false;
            recorder->WakeForButton();
            vTaskDelete(nullptr);
        }, "locket_recover", 8192, this, 2, nullptr);
    }
    if (result != pdPASS) {
        active_ = false;
        ESP_LOGE(kTag, "Recorder task creation failed");
        Board::GetInstance().GetDisplay()->SetStatus("录音任务启动失败");
    } else {
        Ota().MarkCurrentVersionValid();
    }
    return true;
}

void Recorder::Finish(FILE*& file, uint32_t sequence, size_t bytes) {
    if (!file) {
        return;
    }
    int flush_result = fflush(file);
    int sync_result = fsync(fileno(file));
    int close_result = fclose(file);
    file = nullptr;
    if (flush_result != 0 || sync_result != 0 || close_result != 0) {
        CardFailure("close clip");
        return;
    }
    auto pending = Path(sequence, "TMP");
    if (!bytes) {
        unlink(pending.c_str());
        return;
    }
    std::lock_guard<std::mutex> lock(clips_mutex_);
    if (rename(pending.c_str(), Path(sequence, "PCM").c_str()) != 0) {
        CardFailure("rename clip");
        return;
    }
    clips_.push_back({sequence, bytes + sizeof(RecordHeader), boot_});
    cached_bytes_ += bytes + sizeof(RecordHeader);
    Trim();
}

int64_t Recorder::RecordedMs(int64_t sample_ms) {
    std::lock_guard<std::mutex> lock(clock_mutex_);
    return clock_offset_ ? clock_offset_ + sample_ms : 0;
}

void Recorder::Append(FILE*& file, uint32_t& sequence, size_t& bytes, int& frames_since_sync,
                      const int16_t* data, int64_t frame_start) {
    if (card_error_ || muted_) {
        return;
    }
    if (!file) {
        if (next_sequence_ > 0xfffffff) {
            CardFailure("sequence exhausted");
            return;
        }
        sequence = next_sequence_++;
        retained_session.next = next_sequence_;
        retained_session.inverse_next = ~next_sequence_;
        bytes = 0;
        frames_since_sync = 0;
        file = fopen(Path(sequence, "TMP").c_str(), "wb");
        RecordHeader header{kMagic, sequence, boot_, RecordedMs(frame_start), frame_start};
        if (!file || fwrite(&header, sizeof(header), 1, file) != 1) {
            CardFailure("open/header");
            return;
        }
        ESP_LOGI(kTag, "Capture started clip=%" PRIu32 " clock=%s", sequence, header.recorded_ms ? "UTC" : "pending");
    }
    size_t written = fwrite(data, 1, kFrameBytes, file);
    bytes += written;
    buffered_audio_bytes_ += written & ~size_t{1};
    if (written != kFrameBytes) {
        CardFailure("write audio");
        return;
    }
    if (++frames_since_sync == kSyncFrames) {
        frames_since_sync = 0;
        if (fflush(file) != 0 || fsync(fileno(file)) != 0) {
            CardFailure("sync audio");
            return;
        }
    }
    if (bytes >= kMaxClipBytes) {
        Finish(file, sequence, bytes);
    }
}

void Recorder::Capture() {
    auto* models = srmodel_load(locket_vadnet_bin);
    const auto* model_name = esp_srmodel_filter(models, ESP_VADN_PREFIX, nullptr);
    const auto* vadnet = model_name ? esp_vadn_handle_from_name(model_name) : nullptr;
    auto* model = vadnet ? vadnet->create(model_name, VAD_MODE_3, 1, kMinSpeechMs, kMinNoiseMs) : nullptr;
    int model_samples = model ? vadnet->get_samp_chunksize(model) : 0;
    if (model && (model_samples <= 0 || vadnet->get_samp_rate(model) != kRate ||
                  vadnet->get_channel_num(model) != 1)) {
        vadnet->destroy(model);
        model = nullptr;
        model_samples = 0;
    }
    auto vad = model ? nullptr : vad_create(VAD_MODE_3);
    if (!model && !vad) {
        ESP_LOGE(kTag, "Speech detector init failed");
        Board::GetInstance().GetDisplay()->SetStatus("VAD error");
        codec_->EnableInput(false);
        esp_srmodel_deinit(models);
        vTaskDelete(nullptr);
        return;
    }
    ESP_LOGI(kTag, "Speech detector=%s, chunk=%d samples", model ? model_name : "WebRTC", model_samples);
    std::vector<int16_t> model_input(model_samples);
    size_t model_fill = 0;
    bool model_voice = false;
    bool detector_paused = true;
    std::vector<int16_t> samples(kFrameSamples);
    // Keep the lead-in in RAM until the first confirmed speech frame.
    std::vector<SpeechFrame> lead(kPreRollFrames);
    size_t next_frame = 0;
    size_t lead_frames = 0;
    FILE* file = nullptr;
    FILE* voice_file = nullptr;
    size_t voice_bytes = 0;
    uint32_t sequence = 0;
    size_t bytes = 0;
    int frames_since_sync = 0;
    int speech_frames = 0;
    float highpass_first = 0;
    float highpass_second = 0;
    int64_t last_voice = MonotonicMs();
    int64_t status_at = 0;
    while (active_) {
        auto now = MonotonicMs();
        if (voice_sample_ == VoiceSample::Starting) {
            if (!voice_key_held_ || muted_ || card_error_) {
                voice_sample_ = VoiceSample::TooShort;
            } else {
                Finish(file, sequence, bytes);
                speech_ = false;
                lead_frames = 0;
                speech_frames = 0;
                detector_paused = true;
                voice_bytes = 0;
                voice_file = card_error_ ? nullptr : fopen(kVoiceTemp, "wb");
                if (!voice_file) CardFailure("open voice");
                voice_sample_ = voice_file ? VoiceSample::Recording : VoiceSample::Error;
                if (voice_file) {
                    SetQuietMode(false);
                    ESP_LOGI(kTag, "Voice sample capture started");
                }
            }
        }
        if (voice_file && (!voice_key_held_ || muted_ || card_error_ || voice_bytes >= kMaxVoiceBytes)) {
            FinishVoiceSample(voice_file, voice_bytes, muted_ || card_error_);
        }
        if (now - status_at >= 250) {
            SetQuietMode(!speech_ && !voice_file && now - last_voice >= kSleepAfterMs);
            PublishStatus();
            status_at = now;
        }
        if (card_error_ || remounting_ || muted_) {
            if (voice_file) FinishVoiceSample(voice_file, voice_bytes, true);
            Finish(file, sequence, bytes);
            codec_->EnableInput(false);
            speech_ = false;
            lead_frames = 0;
            speech_frames = 0;
            detector_paused = true;
            if (card_error_ || remounting_) {
                parked_ = true;
                while (card_error_ || remounting_) {
                    PublishStatus();
                    vTaskDelay(pdMS_TO_TICKS(250));
                }
                parked_ = false;
            }
            vTaskDelay(pdMS_TO_TICKS(60));
            continue;
        }
        codec_->EnableInput(true);
        if (!codec_->InputData(samples)) {
            vTaskDelay(pdMS_TO_TICKS(kFrameMs));
            continue;
        }
        if (muted_) {
            continue;
        }

        const int64_t frame_start = MonotonicMs() - kFrameMs;
        // Two high-pass stages reject the board's measured DC and sub-100 Hz handling noise.
        uint64_t energy = 0;
        int crossings = 0;
        int16_t previous = 0;
        for (auto& sample : samples) {
            highpass_first += 0.046f * (sample - highpass_first);
            const float stage = sample - highpass_first;
            highpass_second += 0.046f * (stage - highpass_second);
            sample = static_cast<int16_t>(std::clamp(3.0f * (stage - highpass_second), -32767.0f, 32767.0f));
            if (!model) {
                energy += static_cast<int32_t>(sample) * static_cast<int32_t>(sample);
                crossings += (sample < 0) != (previous < 0);
                previous = sample;
            }
        }
        if (voice_file) {
            if (voice_key_held_ && !muted_) {
                if (fwrite(samples.data(), 1, kFrameBytes, voice_file) == kFrameBytes) {
                    voice_bytes += kFrameBytes;
                } else {
                    CardFailure("write voice");
                    FinishVoiceSample(voice_file, voice_bytes, true);
                }
            }
            continue;
        }
        if (voice_key_held_ || voice_sample_ == VoiceSample::Starting || recovering_) {
            detector_paused = true;
            continue;
        }
        if (detector_paused) {
            model_fill = 0;
            model_voice = false;
            if (model) vadnet->clean(model);
            detector_paused = false;
        }

        bool voice;
        if (model) {
            auto sample = samples.begin();
            while (sample != samples.end()) {
                const auto count = std::min<size_t>(samples.end() - sample, model_input.size() - model_fill);
                std::copy_n(sample, count, model_input.begin() + model_fill);
                sample += count;
                model_fill += count;
                if (model_fill == model_input.size()) {
                    model_voice = vadnet->detect(model, model_input.data()) == VAD_SPEECH;
                    model_fill = 0;
                }
            }
            voice = model_voice;
        } else {
            crossings -= samples.front() < 0;
            constexpr auto minimum_energy = uint64_t{kMinimumSpeechRms} * kMinimumSpeechRms * kFrameSamples;
            const bool detected = vad_process(vad, samples.data(), kRate, kFrameMs) == VAD_SPEECH;
            const bool candidate = detected && energy >= minimum_energy && crossings <= kMaxSpeechCrossings;
            speech_frames = candidate ? std::min(speech_frames + 1, kSpeechTriggerFrames) : 0;
            voice = speech_frames == kSpeechTriggerFrames;
        }
        if (voice) last_voice = frame_start;
        if (!speech_) {
            auto& frame = lead[next_frame];
            std::copy(samples.begin(), samples.end(), frame.pcm.begin());
            frame.monotonic_ms = frame_start;
            next_frame = (next_frame + 1) % lead.size();
            lead_frames = std::min(lead.size(), lead_frames + 1);
            if (voice) {
                SetQuietMode(false);
                speech_ = true;
                auto oldest = (next_frame + lead.size() - lead_frames) % lead.size();
                for (size_t i = 0; i < lead_frames; ++i) {
                    const auto& sample = lead[(oldest + i) % lead.size()];
                    Append(file, sequence, bytes, frames_since_sync, sample.pcm.data(), sample.monotonic_ms);
                }
                lead_frames = 0;
            }
        } else {
            Append(file, sequence, bytes, frames_since_sync, samples.data(), frame_start);
            const auto silence_ms = frame_start - last_voice;
            if (silence_ms >= kSleepAfterMs) {
                Finish(file, sequence, bytes);
                speech_ = false;
                SetQuietMode(true);
            } else if (bytes >= kTargetClipBytes && silence_ms >= kClipBoundaryQuietMs) {
                // Finalize the upload chunk during a pause; capture continues on the next frame.
                Finish(file, sequence, bytes);
            }
        }
    }
    if (voice_file) FinishVoiceSample(voice_file, voice_bytes, true);
    Finish(file, sequence, bytes);
    codec_->EnableInput(false);
    if (model) vadnet->destroy(model);
    if (vad) vad_destroy(vad);
    esp_srmodel_deinit(models);
    vTaskDelete(nullptr);
}

void Recorder::BeginVoiceSample() {
    WakeForButton();
    if (muted_ || card_error_ || remounting_) return;
    auto current = voice_sample_.load();
    if (current == VoiceSample::Starting || current == VoiceSample::Recording ||
        current == VoiceSample::Queued || current == VoiceSample::Uploading) return;
    voice_key_held_ = true;
    voice_sample_ = VoiceSample::Starting;
}

void Recorder::EndVoiceSample() {
    if (voice_key_held_.exchange(false)) WakeForButton();
}

void Recorder::FinishVoiceSample(FILE*& file, size_t bytes, bool cancel) {
    const bool keep = !cancel && bytes >= kMinVoiceBytes;
    const bool synced = !keep || (fflush(file) == 0 && fsync(fileno(file)) == 0);
    const bool closed = fclose(file) == 0;
    file = nullptr;
    if (keep && synced && closed && rename(kVoiceTemp, kVoiceReady) == 0) {
        ESP_LOGI(kTag, "Voice sample queued (%u bytes)", unsigned(bytes));
        voice_sample_ = VoiceSample::Queued;
    } else {
        if (keep) CardFailure("finish voice");
        unlink(kVoiceTemp);
        voice_sample_ = cancel || keep ? VoiceSample::Error : VoiceSample::TooShort;
    }
}

void Recorder::SetQuietMode(bool quiet) {
    if (quiet_.exchange(quiet) == quiet) {
        return;
    }
#if CONFIG_PM_ENABLE
    esp_pm_config_t power{};
    power.max_freq_mhz = quiet ? 80 : 240;
    power.min_freq_mhz = quiet ? 40 : 80;
    // Keep the audio path clocked so a voice can wake recording without Wi-Fi.
    power.light_sleep_enable = false;
    esp_err_t err = esp_pm_configure(&power);
    if (err != ESP_OK) {
        ESP_LOGW(kTag, "CPU power settings: %s", esp_err_to_name(err));
    }
#endif
    esp_wifi_set_ps(quiet ? WIFI_PS_MAX_MODEM : WIFI_PS_MIN_MODEM);
    ESP_LOGI(kTag, "Voice standby %s", quiet ? "low-power" : "active");
}

void Recorder::PublishStatus() {
    using LocketRecorder::Mode;
    auto& board = Board::GetInstance();
    Mode mode = Mode::Listening;
    if (remounting_) {
        mode = Mode::Recovering;
    } else if (card_error_) {
        mode = Mode::CardError;
    } else if (muted_) {
        mode = Mode::Muted;
    } else if (recovering_) {
        mode = Mode::Recovering;
    } else if (speech_) {
        mode = Mode::Recording;
    } else if (quiet_) {
        mode = Mode::Quiet;
    }
    int battery = -1;
    bool charging = false;
    bool discharging = true;
    board.GetBatteryLevel(battery, charging, discharging);
    int brightness;
    {
        std::lock_guard<std::mutex> lock(screen_mutex_);
        const auto now = static_cast<uint32_t>(MonotonicMs());
        if (!discharging) {
            touch_ms_ = now;
            if (screen_off_) {
                screen_off_ = false;
                board.GetBacklight()->SetBrightness(brightness_);
            }
        } else if (!screen_off_ && !recovering_ && voice_sample_ != VoiceSample::Recording &&
                   now - touch_ms_ >= kScreenTimeoutMs) {
            screen_off_ = true;
            board.GetBacklight()->SetBrightness(0);
        }
        if (screen_off_ && last_status_) {
            return;
        }
        brightness = brightness_;
    }
    const auto local_only_bytes = local_only_bytes_.load();
    const bool connected = WifiStation::GetInstance().IsConnected() && backend_reachable_;
    const unsigned cached_seconds = static_cast<unsigned>(
        (buffered_audio_bytes_.load() + local_only_bytes + kAudioBytesPerSecond - 1) / kAudioBytesPerSecond);
    const LocketRecorder::Status status{
        mode, battery, charging, connected, cached_seconds, brightness, voice_sample_,
    };
    if (last_status_ != status) {
        if (!last_status_ || last_status_->mode != mode) {
            ESP_LOGI(kTag, "Screen mode=%d", static_cast<int>(mode));
        }
        show_status_(status);
        last_status_ = status;
    }
}

bool Recorder::WakeForButton() {
    if (!active_) {
        return false;
    }
    std::lock_guard<std::mutex> lock(screen_mutex_);
    touch_ms_ = static_cast<uint32_t>(MonotonicMs());
    if (!screen_off_) {
        return false;
    }
    screen_off_ = false;
    Board::GetInstance().GetBacklight()->SetBrightness(brightness_);
    return true;
}

void Recorder::AdjustBrightness(int delta) {
    std::lock_guard<std::mutex> lock(screen_mutex_);
    const int adjusted = std::clamp(brightness_ + delta, 10, 100);
    if (adjusted == brightness_) {
        return;
    }
    brightness_ = adjusted;
    Board::GetInstance().GetBacklight()->SetBrightness(brightness_);
    Settings settings("locket_rec", true);
    settings.SetInt("brightness", brightness_);
}

void Recorder::ToggleMute() {
    muted_ = !muted_;
    Settings settings("locket_rec", true);
    settings.SetInt("muted", muted_ ? 1 : 0);
}

void Recorder::SetClock(int64_t utc, int64_t tick) {
    std::lock_guard<std::mutex> lock(clock_mutex_);
    clock_offset_ = utc - tick;
    char boot_hex[17]{};
    const auto end_id = std::to_chars(boot_hex, boot_hex + 16, boot_, 16);
    {
        Settings settings("locket_rec", true);
        settings.SetString("anchor", std::string(boot_hex, end_id.ptr) + "/" + DecimalTimestamp(clock_offset_));
    }
    clock_ready_ = true;
    ESP_LOGI(kTag, "Recording clock synchronized");
}

void Recorder::RefreshClock() {
    std::string url = upload_url_ + "time/";
    esp_http_client_config_t config{};
    config.url = url.c_str();
    config.timeout_ms = 10000;
    config.crt_bundle_attach = esp_crt_bundle_attach;
    config.disable_auto_redirect = true;
    auto http = esp_http_client_init(&config);
    if (!http) {
        return;
    }
    const int64_t start = MonotonicMs();
    if (esp_http_client_open(http, 0) == ESP_OK && esp_http_client_fetch_headers(http) >= 0 &&
        esp_http_client_get_status_code(http) == 200) {
        char body[24]{};
        int length = esp_http_client_read_response(http, body, sizeof(body) - 1);
        int64_t stop = MonotonicMs();
        int64_t at{};
        auto parsed = std::from_chars(body, body + std::max(0, length), at);
        if (length > 0 && parsed.ec == std::errc{} && parsed.ptr == body + length &&
            esp_http_client_is_complete_data_received(http) && at >= kClockMinimum && stop - start < 5000) {
            SetClock(at, (start + stop) / 2);
        }
    }
    if (!clock_ready_) {
        ESP_LOGW(kTag, "Recording clock sync pending, HTTP status=%d", esp_http_client_get_status_code(http));
    }
    esp_http_client_cleanup(http);
}

bool Recorder::RefreshCacheLimit() {
    const auto url = upload_url_ + "settings/";
    esp_http_client_config_t config{};
    config.url = url.c_str();
    config.timeout_ms = 10000;
    config.crt_bundle_attach = esp_crt_bundle_attach;
    config.disable_auto_redirect = true;
    auto http = esp_http_client_init(&config);
    if (!http) {
        return false;
    }
    esp_http_client_set_header(http, "Authorization", token_.c_str());
    esp_http_client_set_header(http, "Device-Id", device_id_.c_str());
    int32_t minutes = 0;
    bool valid = false;
    if (esp_http_client_open(http, 0) == ESP_OK && esp_http_client_fetch_headers(http) >= 0 &&
        esp_http_client_get_status_code(http) == 200) {
        char body[8];
        const int length = esp_http_client_read_response(http, body, sizeof(body));
        if (length > 0 && esp_http_client_is_complete_data_received(http)) {
            const auto parsed = std::from_chars(body, body + length, minutes);
            valid = parsed.ec == std::errc{} && parsed.ptr == body + length &&
                    minutes >= 1 && minutes <= kMaxCacheMinutes;
        }
    }
    ESP_LOGI(kTag, "Settings HTTP=%d valid=%d", esp_http_client_get_status_code(http), int(valid));
    const bool disconnected = esp_http_client_get_status_code(http) == 0;
    esp_http_client_cleanup(http);
    if (disconnected) Ota::PrepareFunnelDns(url);
    if (!valid || minutes == cache_minutes_) {
        return valid;
    }

    {
        Settings settings("locket_rec", true);
        settings.SetInt("cache_minutes", minutes);
    }
    std::lock_guard<std::mutex> lock(clips_mutex_);
    cache_minutes_ = minutes;
    ESP_LOGI(kTag, "Offline cache limit updated: %" PRId32 " min", cache_minutes_);
    if (!card_error_) Trim();
    return true;
}

bool Recorder::Send(FILE* file, size_t bytes, const RecordHeader& header, int64_t recorded_ms) {
    esp_http_client_config_t config{};
    config.url = upload_url_.c_str();
    config.method = HTTP_METHOD_POST;
    config.crt_bundle_attach = esp_crt_bundle_attach;
    config.timeout_ms = 25000;
    config.disable_auto_redirect = true;
    auto http = esp_http_client_init(&config);
    if (!http) {
        return false;
    }
    // The ROM's small printf implementation cannot format 64-bit arguments.
    char id[25];
    snprintf(id, sizeof(id), "%08" PRIx32 "%08" PRIx32 "%08" PRIx32,
             static_cast<uint32_t>(header.boot >> 32), static_cast<uint32_t>(header.boot), header.sequence);
    auto timestamp = DecimalTimestamp(recorded_ms);
    esp_http_client_set_header(http, "Authorization", token_.c_str());
    esp_http_client_set_header(http, "Device-Id", device_id_.c_str());
    esp_http_client_set_header(http, "Recording-Id", id);
    esp_http_client_set_header(http, "Recorded-At-Ms", timestamp.c_str());
    esp_http_client_set_header(http, "Content-Type", "application/octet-stream");

    bool ok = fseek(file, sizeof(RecordHeader), SEEK_SET) == 0 &&
              esp_http_client_open(http, bytes) == ESP_OK && WritePcm(http, file, bytes) == PcmWrite::Complete;
    if (ok) {
        int status = esp_http_client_fetch_headers(http) >= 0 ? esp_http_client_get_status_code(http) : 0;
        ok = status == 204;
        if (!ok) {
            ESP_LOGW(kTag, "Upload deferred, HTTP status=%d", status);
        }
    }
    esp_http_client_cleanup(http);
    return ok;
}

VoiceSample Recorder::UploadVoiceSample() {
    // An interrupted send may already have reached the server. Only retry incomplete bodies.
    if (unlink(kVoiceSending) != 0 && errno != ENOENT) return VoiceSample::Error;
    if (rename(kVoiceReady, kVoiceSending) != 0) return VoiceSample::Error;
    struct stat info{};
    if (stat(kVoiceSending, &info) != 0) return VoiceSample::Error;
    const size_t bytes = info.st_size;
    if (bytes < kMinVoiceBytes || bytes > kMaxVoiceBytes || bytes % sizeof(int16_t)) {
        unlink(kVoiceSending);
        return VoiceSample::Rejected;
    }
    FILE* file = fopen(kVoiceSending, "rb");
    if (!file) return VoiceSample::Error;
    const auto url = upload_url_ + "voice-sample";
    esp_http_client_config_t config{};
    config.url = url.c_str();
    config.method = HTTP_METHOD_POST;
    config.crt_bundle_attach = esp_crt_bundle_attach;
    config.timeout_ms = 30000;
    config.disable_auto_redirect = true;
    auto http = esp_http_client_init(&config);
    auto result = VoiceSample::Queued;
    if (http) {
        esp_http_client_set_header(http, "Authorization", token_.c_str());
        esp_http_client_set_header(http, "Device-Id", device_id_.c_str());
        esp_http_client_set_header(http, "Content-Type", "application/octet-stream");
        if (esp_http_client_open(http, bytes) == ESP_OK) {
            auto sent = WritePcm(http, file, bytes);
            if (sent == PcmWrite::Complete) {
                const int status = esp_http_client_fetch_headers(http) >= 0 ?
                    esp_http_client_get_status_code(http) : 0;
                ESP_LOGI(kTag, "Voice sample upload HTTP status=%d", status);
                result = VoiceSample::Uncertain;
                if (status == 200) {
                    char body[512]{};
                    if (esp_http_client_read_response(http, body, sizeof(body) - 1) > 0) {
                        auto json = cJSON_Parse(body);
                        auto pending = cJSON_GetObjectItemCaseSensitive(json, "pending_id");
                        if (cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(json, "ok")) &&
                            cJSON_IsNumber(pending) && pending->valueint > 0) {
                            ESP_LOGI(kTag, "Voice sample accepted pending_id=%d", pending->valueint);
                            result = VoiceSample::Saved;
                        }
                        cJSON_Delete(json);
                    }
                } else if (status >= 400 && status < 500 && status != 408) {
                    result = VoiceSample::Rejected;
                }
            } else if (sent == PcmWrite::PossiblyComplete) {
                result = VoiceSample::Uncertain;
            }
        }
        esp_http_client_cleanup(http);
    }
    fclose(file);
    if (result == VoiceSample::Queued && rename(kVoiceSending, kVoiceReady) != 0) {
        return VoiceSample::Uncertain;
    }
    if (result == VoiceSample::Saved || result == VoiceSample::Rejected) unlink(kVoiceSending);
    return result;
}

void Recorder::Upload() {
    auto& wifi = WifiStation::GetInstance();
    int64_t next_clock_attempt = 0;
    int64_t next_cache_poll = 0;
    int64_t next_ota_attempt = 0;
    int64_t next_voice_attempt = 0;
    uint32_t ota_retry_ms = 5000;
    uint32_t retry_ms = 1000;
    int64_t next_storage_retry = 0;
    bool refresh_destination = true;
    while (active_) {
        if (card_error_ && !recovering_ && parked_ && MonotonicMs() >= next_storage_retry) {
            RetryStorage();
            next_storage_retry = MonotonicMs() + 15000;
        }
        if (!wifi.IsConnected()) {
            refresh_destination = true;
            next_ota_attempt = 0;
            ota_retry_ms = 5000;
            next_cache_poll = 0;
            backend_reachable_ = false;
            vTaskDelay(pdMS_TO_TICKS(500));
            continue;
        }
        if (refresh_destination && MonotonicMs() >= next_ota_attempt) {
            Ota ota;
            const esp_err_t result = ota.CheckVersion();
            if (result == ESP_OK) {
                refresh_destination = false;
                LoadDestination();
                if (!recovering_ && !clock_ready_ && ota.HasServerTime() && ota.ServerUtcMs() >= kClockMinimum) {
                    SetClock(ota.ServerUtcMs(), MonotonicMs());
                }
            } else if (result >= 400 && result < 500 && result != 408 && result != 429) {
                refresh_destination = false;
                ESP_LOGW(kTag, "OTA address rejected (HTTP %d); check the device setup address", result);
            } else {
                next_ota_attempt = MonotonicMs() + ota_retry_ms;
                ESP_LOGW(kTag, "OTA connection retry in %u s", static_cast<unsigned>(ota_retry_ms / 1000));
                ota_retry_ms = std::min(ota_retry_ms * 2, uint32_t{60000});
            }
        }
        if (!card_error_ && voice_sample_ == VoiceSample::Queued && MonotonicMs() >= next_voice_attempt) {
            voice_sample_ = VoiceSample::Uploading;
            const auto result = UploadVoiceSample();
            next_voice_attempt = MonotonicMs() + 3000;
            voice_sample_ = result;
            if (result != VoiceSample::Queued) WakeForButton();
        }
        // The voice-sample endpoint and its spool do not use the ordinary clip index or wall clock.
        if (recovering_) {
            vTaskDelay(pdMS_TO_TICKS(250));
            continue;
        }
        if (!clock_ready_ && MonotonicMs() >= next_clock_attempt) {
            RefreshClock();
            next_clock_attempt = MonotonicMs() + 3000;
        }
        if (MonotonicMs() >= next_cache_poll) {
            backend_reachable_ = RefreshCacheLimit();
            next_cache_poll = MonotonicMs() + (backend_reachable_ ? kCachePollMs : 5000);
        }

        if (card_error_) {
            vTaskDelay(pdMS_TO_TICKS(500));
            continue;
        }
        RecordHeader header{};
        Clip clip{};
        FILE* file = nullptr;
        int64_t offset = 0;
        {
            std::lock_guard<std::mutex> lock(clips_mutex_);
            for (const auto& candidate : clips_) {
                if (candidate.boot == boot_ && clock_ready_) {
                    offset = RecordedMs(0);
                } else {
                    auto anchor = recovered_offsets_.find(candidate.boot);
                    if (anchor == recovered_offsets_.end()) {
                        continue;
                    }
                    offset = anchor->second;
                }
                FILE* current = fopen(Path(candidate.sequence, "PCM").c_str(), "r+b");
                if (!current) {
                    CardFailure("open queued clip");
                    break;
                }
                const bool valid = fread(&header, sizeof(header), 1, current) == 1 &&
                    header.magic == kMagic && header.sequence == candidate.sequence;
                if (valid) {
                    file = current;
                    clip = candidate;
                    sending_sequence_ = clip.sequence;
                    break;
                }
                fclose(current);
            }
        }
        if (!file) {
            vTaskDelay(pdMS_TO_TICKS(500));
            continue;
        }

        bool stamped = true;
        if (header.recorded_ms < kClockMinimum) {
            header.recorded_ms = offset + header.monotonic_ms;
            // Write back the resolved time before sending. Retries then use the exact same timestamp.
            stamped = header.recorded_ms >= kClockMinimum && fseek(file, 0, SEEK_SET) == 0 &&
                fwrite(&header, sizeof(header), 1, file) == 1 && fflush(file) == 0 && fsync(fileno(file)) == 0;
        }
        const size_t bytes = clip.AudioBytes();
        bool confirmed = stamped && bytes && Send(file, bytes, header, header.recorded_ms);
        fclose(file);

        {
            std::lock_guard<std::mutex> lock(clips_mutex_);
            sending_sequence_ = 0;
            if (confirmed) {
                if (unlink(Path(clip.sequence, "PCM").c_str()) == 0 || errno == ENOENT) {
                    cached_bytes_ -= clip.size;
                    buffered_audio_bytes_ -= bytes;
                    if (clips_.front().sequence == clip.sequence) {
                        clips_.pop_front();
                    } else {
                        auto sent = std::find_if(clips_.begin(), clips_.end(), [&](const Clip& item) {
                            return item.sequence == clip.sequence;
                        });
                        if (sent != clips_.end()) clips_.erase(sent);
                    }
                    ESP_LOGI(kTag, "Upload confirmed clip=%" PRIu32 " original_ms=%s", clip.sequence,
                             DecimalTimestamp(header.recorded_ms).c_str());
                } else {
                    CardFailure("delete uploaded clip");
                    confirmed = false;
                }
            }
            Trim();
        }
        if (confirmed) {
            backend_reachable_ = true;
            retry_ms = 1000;
        } else {
            if (!card_error_) next_cache_poll = 0;
            vTaskDelay(pdMS_TO_TICKS(retry_ms));
            retry_ms = std::min(retry_ms * 2, uint32_t{10000});
        }
    }
    vTaskDelete(nullptr);
}
} // namespace

namespace LocketRecorder {
bool Start(AudioCodec* codec, std::function<void(const Status&)> show_status) {
    return recorder.Start(codec, std::move(show_status));
}
bool IsActive() { return recorder.active(); }
bool IsRecovering() { return recorder.recovering(); }
bool WakeForButton() { return recorder.WakeForButton(); }
void ToggleMute() { recorder.ToggleMute(); }
void AdjustBrightness(int delta) { recorder.AdjustBrightness(delta); }
void BeginVoiceSample() { recorder.BeginVoiceSample(); }
void EndVoiceSample() { recorder.EndVoiceSample(); }
}
