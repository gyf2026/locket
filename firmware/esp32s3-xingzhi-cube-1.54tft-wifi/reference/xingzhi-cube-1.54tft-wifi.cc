#include "wifi_board.h"
#include "codecs/no_audio_codec.h"
#include "display/lcd_display.h"
#include "display/lvgl_display/lvgl_theme.h"
#include "system_reset.h"
#include "application.h"
#include "button.h"
#include "config.h"
#include "power_save_timer.h"
#include "led/single_led.h"
#include "assets/lang_config.h"
#include "power_manager.h"
#include "locket_recorder.h"
#include "locket_display_font.h"

#include <esp_log.h>
#include <esp_lcd_panel_vendor.h>
#include <wifi_station.h>
#include <ssid_manager.h>

#include <driver/rtc_io.h>
#include <esp_sleep.h>
#include <cstdio>

#define TAG "XINGZHI_CUBE_1_54TFT_WIFI"

namespace {
constexpr uint32_t kWhite = 0xFFFFFF;
constexpr uint32_t kSecondary = 0xA9B2BE;
constexpr uint32_t kGreen = 0x74E3B1;
constexpr uint32_t kRed = 0xFF7878;

class RecorderDisplay : public SpiLcdDisplay {
public:
    using SpiLcdDisplay::SpiLcdDisplay;

    void ShowRecorderStatus(const LocketRecorder::Status& status) {
        DisplayLockGuard lock(this);
        if (!screen_) {
            CreateRecorderScreen();
        }

        using LocketRecorder::Mode;
        using LocketRecorder::VoiceSample;
        const char* mode = "等待人声";
        uint32_t indicator_color = kGreen;
        switch (status.mode) {
            case Mode::Listening: break;
            case Mode::Recording: mode = "聆听中"; indicator_color = kRed; break;
            case Mode::Quiet: mode = "省电守听"; indicator_color = kSecondary; break;
            case Mode::Muted: mode = "麦克风已静音"; indicator_color = kSecondary; break;
            case Mode::CardError: mode = "SD 卡异常"; indicator_color = kRed; break;
            case Mode::Recovering: mode = "SD scan"; indicator_color = kSecondary; break;
        }
        lv_label_set_text(mode_, mode);
        lv_obj_set_style_bg_color(indicator_, lv_color_hex(indicator_color), 0);

        if (status.battery < 0) {
            lv_label_set_text(battery_, "--%");
        } else {
            lv_label_set_text_fmt(battery_, "%d%%", status.battery);
        }
        const bool low_battery = status.battery >= 0 && status.battery <= 20;
        const auto battery_color = status.charging ? kGreen : (low_battery ? kRed : kWhite);
        lv_obj_set_style_text_color(battery_, lv_color_hex(battery_color), 0);
        lv_label_set_text(power_, status.charging ? "充电中" : "");
        if (status.backend_connected) {
            lv_label_set_text(connection_, "已正常连接后端");
        } else {
            lv_label_set_text(connection_, "后端未连接");
        }
        if (status.mode == Mode::CardError) {
            lv_label_set_text(queue_, "SD retry");
        } else if (status.cached_seconds || !status.backend_connected) {
            lv_label_set_text_fmt(queue_, "已缓存 %02u:%02u",
                                  status.cached_seconds / 60, status.cached_seconds % 60);
        } else {
            lv_label_set_text(queue_, "");
        }
        const char* hint = status.mode == Mode::Muted ? "BOOT 恢复录音" : "BOOT 静音";
        if (status.mode == Mode::CardError) hint = "REC paused";
        if (status.mode == Mode::Recovering) hint = "Loading cache";
        if (status.mode != Mode::Muted && status.mode != Mode::CardError) {
            switch (status.voice_sample) {
                case VoiceSample::Idle: break;
                case VoiceSample::Starting:
                case VoiceSample::Recording: hint = "Voice REC: keep +"; break;
                case VoiceSample::Queued: hint = "Voice queued"; break;
                case VoiceSample::Uploading: hint = "Voice uploading"; break;
                case VoiceSample::Saved: hint = "Voice saved"; break;
                case VoiceSample::TooShort: hint = "Voice too short"; break;
                case VoiceSample::Rejected: hint = "Voice rejected"; break;
                case VoiceSample::Uncertain: hint = "Voice: check web"; break;
                case VoiceSample::Error: hint = "Voice SD error"; break;
            }
        }
        lv_label_set_text(hint_, hint);
        lv_label_set_text_fmt(brightness_, "+ / - 调亮度  %d%%", status.brightness);
        if (last_battery_ != status.battery || last_charging_ != status.charging) {
            ESP_LOGI(TAG, "Recorder display battery=%d charging=%d", status.battery, status.charging);
            last_battery_ = status.battery;
            last_charging_ = status.charging;
        }
        if (last_backend_connected_ != status.backend_connected) {
            ESP_LOGI(TAG, "Recorder backend=%s", status.backend_connected ? "connected" : "offline");
            last_backend_connected_ = status.backend_connected;
        }
    }

private:
    lv_obj_t* screen_ = nullptr;
    lv_obj_t* battery_ = nullptr;
    lv_obj_t* power_ = nullptr;
    lv_obj_t* indicator_ = nullptr;
    lv_obj_t* mode_ = nullptr;
    lv_obj_t* connection_ = nullptr;
    lv_obj_t* queue_ = nullptr;
    lv_obj_t* hint_ = nullptr;
    lv_obj_t* brightness_ = nullptr;
    int last_battery_ = -2;
    bool last_charging_ = false;
    bool last_backend_connected_ = false;

    lv_obj_t* Label(lv_align_t alignment, int x, int y, uint32_t color = kWhite) {
        auto label = lv_label_create(screen_);
        lv_obj_set_style_text_color(label, lv_color_hex(color), 0);
        lv_obj_align(label, alignment, x, y);
        return label;
    }

    lv_obj_t* Bar(int x, int y, int width, int height, uint32_t color) {
        auto bar = lv_obj_create(screen_);
        lv_obj_remove_style_all(bar);
        lv_obj_set_pos(bar, x, y);
        lv_obj_set_size(bar, width, height);
        lv_obj_set_style_bg_color(bar, lv_color_hex(color), 0);
        lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, 0);
        return bar;
    }

    void CreateRecorderScreen() {
        screen_ = lv_obj_create(nullptr);
        lv_obj_remove_flag(screen_, LV_OBJ_FLAG_SCROLLABLE);
        lv_obj_set_style_bg_color(screen_, lv_color_black(), 0);
        lv_obj_set_style_bg_opa(screen_, LV_OPA_COVER, 0);
        lv_obj_set_style_text_font(screen_, &kRecorderFont, 0);

        lv_label_set_text(Label(LV_ALIGN_TOP_LEFT, 16, 13), "Locket");
        battery_ = Label(LV_ALIGN_TOP_RIGHT, -16, 13);
        power_ = Label(LV_ALIGN_TOP_RIGHT, -16, 36, kGreen);
        Bar(16, 61, 208, 1, 0x30363E);
        indicator_ = Bar(17, 85, 9, 9, kGreen);
        lv_obj_set_style_radius(indicator_, LV_RADIUS_CIRCLE, 0);
        mode_ = Label(LV_ALIGN_TOP_LEFT, 36, 77);
        connection_ = Label(LV_ALIGN_TOP_LEFT, 16, 111, kSecondary);
        queue_ = Label(LV_ALIGN_TOP_LEFT, 16, 140);
        Bar(16, 172, 208, 1, 0x30363E);
        hint_ = Label(LV_ALIGN_TOP_LEFT, 16, 180, kSecondary);
        brightness_ = Label(LV_ALIGN_TOP_LEFT, 16, 207, kSecondary);
        lv_screen_load(screen_);
        ESP_LOGI(TAG, "Recorder display initialized (%dx%d, dark)", width_, height_);
    }
};
} // namespace

class XINGZHI_CUBE_1_54TFT_WIFI : public WifiBoard {
private:
    Button boot_button_;
    Button volume_up_button_;
    Button volume_down_button_;
    RecorderDisplay* display_;
    PowerSaveTimer* power_save_timer_;
    PowerManager* power_manager_;
    esp_lcd_panel_io_handle_t panel_io_ = nullptr;
    esp_lcd_panel_handle_t panel_ = nullptr;

    void InitializePowerManager() {
        power_manager_ = new PowerManager(GPIO_NUM_38);
        power_manager_->OnChargingStatusChanged([this](bool is_charging) {
            if (!LocketRecorder::IsActive()) {
                power_save_timer_->SetEnabled(!is_charging);
            }
        });
    }

    void InitializePowerSaveTimer() {
        rtc_gpio_init(GPIO_NUM_21);
        rtc_gpio_set_direction(GPIO_NUM_21, RTC_GPIO_MODE_OUTPUT_ONLY);
        rtc_gpio_set_level(GPIO_NUM_21, 1);

        power_save_timer_ = new PowerSaveTimer(-1, 60, 300);
        power_save_timer_->OnEnterSleepMode([this]() {
            GetDisplay()->SetPowerSaveMode(true);
            GetBacklight()->SetBrightness(1);
        });
        power_save_timer_->OnExitSleepMode([this]() {
            GetDisplay()->SetPowerSaveMode(false);
            GetBacklight()->RestoreBrightness();
        });
        power_save_timer_->OnShutdownRequest([this]() {
            ESP_LOGI(TAG, "Shutting down");
            rtc_gpio_set_level(GPIO_NUM_21, 0);
            // 启用保持功能，确保睡眠期间电平不变
            rtc_gpio_hold_en(GPIO_NUM_21);
            esp_lcd_panel_disp_on_off(panel_, false); //关闭显示
            esp_deep_sleep_start();
        });
        power_save_timer_->SetEnabled(power_manager_->IsDischarging());
    }

    void InitializeSpi() {
        spi_bus_config_t buscfg = {};
        buscfg.mosi_io_num = DISPLAY_SDA;
        buscfg.miso_io_num = GPIO_NUM_NC;
        buscfg.sclk_io_num = DISPLAY_SCL;
        buscfg.quadwp_io_num = GPIO_NUM_NC;
        buscfg.quadhd_io_num = GPIO_NUM_NC;
        buscfg.max_transfer_sz = DISPLAY_WIDTH * DISPLAY_HEIGHT * sizeof(uint16_t);
        ESP_ERROR_CHECK(spi_bus_initialize(SPI3_HOST, &buscfg, SPI_DMA_CH_AUTO));
    }

    void InitializeButtons() {
        boot_button_.OnClick([this]() {
            if (LocketRecorder::IsRecovering() && !LocketRecorder::IsActive()) return;
            if (LocketRecorder::IsActive()) {
                if (!LocketRecorder::WakeForButton()) {
                    LocketRecorder::ToggleMute();
                }
                return;
            }
            power_save_timer_->WakeUp();
            auto& app = Application::GetInstance();
            if (app.GetDeviceState() == kDeviceStateStarting && !WifiStation::GetInstance().IsConnected()) {
                ResetWifiConfiguration();
            }
            app.ToggleChatState();
        });

        boot_button_.OnLongPress([this]() {
            if (!LocketRecorder::IsRecovering() && LocketRecorder::IsActive() && !LocketRecorder::WakeForButton()) {
                ResetWifiConfiguration();
            }
        });

        volume_up_button_.OnClick([this]() {
            if (LocketRecorder::IsRecovering() && !LocketRecorder::IsActive()) return;
            if (LocketRecorder::WakeForButton()) {
                return;
            }
            if (LocketRecorder::IsActive()) {
                LocketRecorder::AdjustBrightness(10);
                return;
            }
            power_save_timer_->WakeUp();
            auto codec = GetAudioCodec();
            auto volume = codec->output_volume() + 10;
            if (volume > 100) {
                volume = 100;
            }
            codec->SetOutputVolume(volume);
            GetDisplay()->ShowNotification(Lang::Strings::VOLUME + std::to_string(volume));
        });

        volume_up_button_.OnLongPress([this]() {
            if (LocketRecorder::IsRecovering() && !LocketRecorder::IsActive()) return;
            if (LocketRecorder::IsActive()) {
                LocketRecorder::BeginVoiceSample();
                return;
            }
            power_save_timer_->WakeUp();
            GetAudioCodec()->SetOutputVolume(100);
            GetDisplay()->ShowNotification(Lang::Strings::MAX_VOLUME);
        });

        volume_up_button_.OnPressUp([]() {
            LocketRecorder::EndVoiceSample();
        });

        volume_down_button_.OnClick([this]() {
            if (LocketRecorder::IsRecovering() && !LocketRecorder::IsActive()) return;
            if (LocketRecorder::WakeForButton()) {
                return;
            }
            if (LocketRecorder::IsActive()) {
                LocketRecorder::AdjustBrightness(-10);
                return;
            }
            power_save_timer_->WakeUp();
            auto codec = GetAudioCodec();
            auto volume = codec->output_volume() - 10;
            if (volume < 0) {
                volume = 0;
            }
            codec->SetOutputVolume(volume);
            GetDisplay()->ShowNotification(Lang::Strings::VOLUME + std::to_string(volume));
        });

        volume_down_button_.OnLongPress([this]() {
            if (LocketRecorder::IsRecovering() && !LocketRecorder::IsActive()) return;
            if (LocketRecorder::WakeForButton() || LocketRecorder::IsActive()) {
                return;
            }
            power_save_timer_->WakeUp();
            GetAudioCodec()->SetOutputVolume(0);
            GetDisplay()->ShowNotification(Lang::Strings::MUTED);
        });
    }

    void InitializeSt7789Display() {
        ESP_LOGD(TAG, "Install panel IO");
        esp_lcd_panel_io_spi_config_t io_config = {};
        io_config.cs_gpio_num = DISPLAY_CS;
        io_config.dc_gpio_num = DISPLAY_DC;
        io_config.spi_mode = 3;
        io_config.pclk_hz = 80 * 1000 * 1000;
        io_config.trans_queue_depth = 10;
        io_config.lcd_cmd_bits = 8;
        io_config.lcd_param_bits = 8;
        ESP_ERROR_CHECK(esp_lcd_new_panel_io_spi(SPI3_HOST, &io_config, &panel_io_));

        ESP_LOGD(TAG, "Install LCD driver");
        esp_lcd_panel_dev_config_t panel_config = {};
        panel_config.reset_gpio_num = DISPLAY_RES;
        panel_config.rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB;
        panel_config.bits_per_pixel = 16;
        ESP_ERROR_CHECK(esp_lcd_new_panel_st7789(panel_io_, &panel_config, &panel_));
        ESP_ERROR_CHECK(esp_lcd_panel_reset(panel_));
        ESP_ERROR_CHECK(esp_lcd_panel_init(panel_));
        ESP_ERROR_CHECK(esp_lcd_panel_swap_xy(panel_, DISPLAY_SWAP_XY));
        ESP_ERROR_CHECK(esp_lcd_panel_mirror(panel_, DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y));
        ESP_ERROR_CHECK(esp_lcd_panel_invert_color(panel_, true));

        display_ = new RecorderDisplay(panel_io_, panel_, DISPLAY_WIDTH, DISPLAY_HEIGHT, DISPLAY_OFFSET_X, DISPLAY_OFFSET_Y,
            DISPLAY_MIRROR_X, DISPLAY_MIRROR_Y, DISPLAY_SWAP_XY);
        auto dark = LvglThemeManager::GetInstance().GetTheme("dark");
        if (display_->GetTheme() != dark) {
            display_->SetTheme(dark);
        }
    }

public:
    XINGZHI_CUBE_1_54TFT_WIFI() :
        boot_button_(BOOT_BUTTON_GPIO),
        volume_up_button_(VOLUME_UP_BUTTON_GPIO),
        volume_down_button_(VOLUME_DOWN_BUTTON_GPIO) {
        InitializePowerManager();
        InitializePowerSaveTimer();
        InitializeSpi();
        InitializeButtons();
        InitializeSt7789Display();
        GetBacklight()->RestoreBrightness();
    }

    bool StartRecorder() override {
        if (wifi_config_mode_ || SsidManager::GetInstance().GetSsidList().empty()
            || !LocketRecorder::Start(GetAudioCodec(), [this](const LocketRecorder::Status& status) {
                display_->ShowRecorderStatus(status);
            })) {
            return false;
        }
        power_save_timer_->SetEnabled(false);
        // Keep the station retrying in the background during an offline startup.
        WifiStation::GetInstance().Start();
        return true;
    }

    virtual AudioCodec* GetAudioCodec() override {
        static NoAudioCodecSimplex audio_codec(AUDIO_INPUT_SAMPLE_RATE, AUDIO_OUTPUT_SAMPLE_RATE,
            AUDIO_I2S_SPK_GPIO_BCLK, AUDIO_I2S_SPK_GPIO_LRCK, AUDIO_I2S_SPK_GPIO_DOUT, AUDIO_I2S_MIC_GPIO_SCK, AUDIO_I2S_MIC_GPIO_WS, AUDIO_I2S_MIC_GPIO_DIN);
        return &audio_codec;
    }

    virtual Display* GetDisplay() override {
        return display_;
    }

    virtual Backlight* GetBacklight() override {
        static PwmBacklight backlight(DISPLAY_BACKLIGHT_PIN, DISPLAY_BACKLIGHT_OUTPUT_INVERT);
        return &backlight;
    }

    virtual bool GetBatteryLevel(int& level, bool& charging, bool& discharging) override {
        charging = power_manager_->IsCharging();
        discharging = power_manager_->IsDischarging();
        level = power_manager_->GetBatteryLevel();
        return level >= 0;
    }

    virtual void SetPowerSaveMode(bool enabled) override {
        if (!enabled) {
            power_save_timer_->WakeUp();
        }
        WifiBoard::SetPowerSaveMode(enabled);
    }
};

DECLARE_BOARD(XINGZHI_CUBE_1_54TFT_WIFI);
