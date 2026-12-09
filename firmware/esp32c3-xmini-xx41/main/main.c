#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "driver/gpio.h"
#include "driver/i2c_master.h"
#include "driver/i2s_std.h"
#include "driver/usb_serial_jtag.h"
#include "es8311_codec.h"
#include "esp_codec_dev.h"
#include "esp_codec_dev_defaults.h"
#include "esp_crt_bundle.h"
#include "esp_event.h"
#include "esp_http_client.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_panel_ops.h"
#include "esp_lcd_panel_vendor.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/task.h"
#include "nvs_flash.h"

#define TAG "LocketXX41"
#define BOOT_KEY GPIO_NUM_9
#define SAMPLE_RATE 16000
#define FRAME_SAMPLES 320
#define MAX_SECONDS 5
#define MIN_SAMPLES (SAMPLE_RATE * 3)
#define NETWORK_READY BIT0

typedef struct {
    char ssid[33];
    char password[65];
    char endpoint[256];
    char token[129];
} network_config_t;

static esp_codec_dev_handle_t microphone;
static esp_lcd_panel_handle_t display;
static EventGroupHandle_t network_events;
static network_config_t network;
static bool wifi_initialized;

static void screen(unsigned rows)
{
    if (!display) return;
    static uint8_t pixels[128 * 64 / 8];
    memset(pixels, 0, sizeof(pixels));
    for (unsigned row = 0; row < rows; ++row) {
        memset(pixels + (2 * row + 1) * 128 + 16, 0xff, 96);
    }
    esp_lcd_panel_draw_bitmap(display, 0, 0, 128, 64, pixels);
}

static esp_err_t initialize_audio(void)
{
    i2c_master_bus_handle_t bus;
    i2c_master_bus_config_t i2c = {
        .i2c_port = I2C_NUM_0, .sda_io_num = GPIO_NUM_3, .scl_io_num = GPIO_NUM_4,
        .clk_source = I2C_CLK_SRC_DEFAULT, .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,
    };
    ESP_ERROR_CHECK(i2c_new_master_bus(&i2c, &bus));
    if (i2c_master_probe(bus, 0x18, 200) != ESP_OK) return ESP_ERR_NOT_FOUND;
    ESP_LOGI(TAG, "ES8311 acknowledged on I2C 0x18");

    if (i2c_master_probe(bus, 0x3c, 200) == ESP_OK) {
        esp_lcd_panel_io_handle_t io;
        esp_lcd_panel_io_i2c_config_t options = {
            .dev_addr = 0x3c, .control_phase_bytes = 1, .dc_bit_offset = 6,
            .lcd_cmd_bits = 8, .lcd_param_bits = 8, .scl_speed_hz = 400000,
        };
        esp_lcd_panel_ssd1306_config_t oled = {.height = 64};
        esp_lcd_panel_dev_config_t panel = {
            .reset_gpio_num = -1, .bits_per_pixel = 1, .vendor_config = &oled,
        };
        if (esp_lcd_new_panel_io_i2c(bus, &options, &io) == ESP_OK &&
            esp_lcd_new_panel_ssd1306(io, &panel, &display) == ESP_OK &&
            esp_lcd_panel_init(display) == ESP_OK &&
            esp_lcd_panel_disp_on_off(display, true) == ESP_OK) {
            esp_lcd_panel_mirror(display, true, true);
            ESP_LOGI(TAG, "SSD1306 initialized at 0x3c");
        } else {
            display = NULL;
            ESP_LOGW(TAG, "SSD1306 initialization failed");
        }
    }

    i2s_chan_handle_t rx, tx;
    i2s_chan_config_t channels = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    channels.dma_desc_num = 4;
    channels.dma_frame_num = FRAME_SAMPLES;
    channels.auto_clear_after_cb = true;
    ESP_ERROR_CHECK(i2s_new_channel(&channels, &tx, &rx));
    i2s_std_config_t i2s = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(SAMPLE_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {.mclk = 10, .bclk = 8, .ws = 6, .dout = 5, .din = 7},
    };
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(tx, &i2s));
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(rx, &i2s));

    audio_codec_i2s_cfg_t data = {.port = I2S_NUM_0, .rx_handle = rx, .tx_handle = tx};
    audio_codec_i2c_cfg_t control = {.port = I2C_NUM_0, .addr = ES8311_CODEC_DEFAULT_ADDR, .bus_handle = bus};
    es8311_codec_cfg_t codec = {
        .ctrl_if = audio_codec_new_i2c_ctrl(&control), .gpio_if = audio_codec_new_gpio(),
        .codec_mode = ESP_CODEC_DEV_WORK_MODE_BOTH, .pa_pin = GPIO_NUM_NC, .use_mclk = true,
    };
    if (!codec.ctrl_if || !codec.gpio_if) return ESP_ERR_NO_MEM;
    esp_codec_dev_cfg_t device = {
        .dev_type = ESP_CODEC_DEV_TYPE_IN_OUT,
        .codec_if = es8311_codec_new(&codec), .data_if = audio_codec_new_i2s_data(&data),
    };
    if (!device.codec_if || !device.data_if) return ESP_ERR_NO_MEM;
    microphone = esp_codec_dev_new(&device);
    return microphone ? ESP_OK : ESP_ERR_NO_MEM;
}

static bool open_microphone(void)
{
    esp_codec_dev_sample_info_t format = {.bits_per_sample = 16, .channel = 1, .sample_rate = SAMPLE_RATE};
    if (esp_codec_dev_open(microphone, &format) != ESP_CODEC_DEV_OK) return false;
    if (esp_codec_dev_set_in_gain(microphone, 30.0f) == ESP_CODEC_DEV_OK) return true;
    esp_codec_dev_close(microphone);
    return false;
}

static void report_pcm(const int16_t *samples, size_t count)
{
    int magnitude = 0;
    int peak = 0;
    for (size_t i = 0; i < count; ++i) {
        int level = abs(samples[i]);
        if (level > peak) peak = level;
        magnitude += level / 16;
    }
    ESP_LOGI(TAG, "PCM samples=%u duration_ms=%u mean_abs=%d peak=%d",
             (unsigned)count, (unsigned)(count / 16), (int)(magnitude / (int)count) * 16, peak);
}

static void network_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(network_events, NETWORK_READY);
    }
}

static esp_err_t start_network(void)
{
    esp_err_t err;
    if (!wifi_initialized) {
        if ((err = nvs_flash_init()) != ESP_OK) return err;
        if ((err = esp_netif_init()) != ESP_OK) return err;
        if ((err = esp_event_loop_create_default()) != ESP_OK) return err;
        network_events = xEventGroupCreate();
        if (!network_events || !esp_netif_create_default_wifi_sta()) return ESP_ERR_NO_MEM;
        if ((err = esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, network_event, NULL)) != ESP_OK) return err;
        wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
        if ((err = esp_wifi_init(&init)) != ESP_OK) return err;
        wifi_initialized = true;
    }
    xEventGroupClearBits(network_events, NETWORK_READY);
    wifi_config_t station = {0};
    memcpy(station.sta.ssid, network.ssid, strlen(network.ssid));
    memcpy(station.sta.password, network.password, strlen(network.password));
    if ((err = esp_wifi_set_storage(WIFI_STORAGE_RAM)) != ESP_OK) return err;
    if ((err = esp_wifi_set_mode(WIFI_MODE_STA)) != ESP_OK) return err;
    if ((err = esp_wifi_set_config(WIFI_IF_STA, &station)) != ESP_OK) return err;
    if ((err = esp_wifi_start()) != ESP_OK) return err;
    if ((err = esp_wifi_connect()) != ESP_OK) return err;
    EventBits_t ready = xEventGroupWaitBits(network_events, NETWORK_READY, pdFALSE, pdTRUE, pdMS_TO_TICKS(18000));
    return (ready & NETWORK_READY) ? ESP_OK : ESP_ERR_TIMEOUT;
}

static esp_err_t send_pcm(esp_http_client_handle_t request, int16_t *const blocks[], size_t count)
{
    esp_err_t err = esp_http_client_open(request, count * sizeof(int16_t));
    if (err != ESP_OK) return err;
    for (size_t block = 0; count; ++block) {
        const size_t samples = count < SAMPLE_RATE ? count : SAMPLE_RATE;
        const char *data = (const char *)blocks[block];
        size_t remaining = samples * sizeof(int16_t);
        while (remaining) {
            int sent = esp_http_client_write(request, data, remaining);
            if (sent <= 0) return ESP_FAIL;
            data += sent;
            remaining -= sent;
        }
        count -= samples;
    }
    return esp_http_client_fetch_headers(request) >= 0 ? ESP_OK : ESP_FAIL;
}

static void upload_voice_sample(int16_t *const blocks[], size_t count)
{
    if (!network.endpoint[0]) {
        ESP_LOGI(TAG, "Local capture verified; no Locket destination configured");
        return;
    }
    esp_err_t err = start_network();
    if (err == ESP_OK) {
        esp_http_client_config_t config = {
            .url = network.endpoint, .method = HTTP_METHOD_POST, .timeout_ms = 18000,
            .crt_bundle_attach = esp_crt_bundle_attach, .disable_auto_redirect = true,
        };
        esp_http_client_handle_t request = esp_http_client_init(&config);
        if (request) {
            uint8_t mac[6];
            char device_id[18], authorization[sizeof(network.token) + 8];
            esp_read_mac(mac, ESP_MAC_WIFI_STA);
            snprintf(device_id, sizeof(device_id), "%02x:%02x:%02x:%02x:%02x:%02x",
                     mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
            snprintf(authorization, sizeof(authorization), "Bearer %s", network.token);
            esp_http_client_set_header(request, "Authorization", authorization);
            esp_http_client_set_header(request, "Device-Id", device_id);
            esp_http_client_set_header(request, "Content-Type", "application/octet-stream");
            err = send_pcm(request, blocks, count);
            if (err == ESP_OK) ESP_LOGI(TAG, "Voice sample HTTP status=%d", esp_http_client_get_status_code(request));
            esp_http_client_cleanup(request);
        } else {
            err = ESP_ERR_NO_MEM;
        }
    }
    if (err != ESP_OK) ESP_LOGW(TAG, "Voice sample transfer: %s", esp_err_to_name(err));
    if (wifi_initialized) esp_wifi_stop();
}

static void capture(bool from_button)
{
    const size_t limit = from_button ? SAMPLE_RATE * MAX_SECONDS : SAMPLE_RATE;
    int16_t *blocks[MAX_SECONDS] = {0};
    size_t count = 0;
    if (open_microphone()) {
        screen(3);
        ESP_LOGI(TAG, "Capture started");
        while (count < limit && (!from_button || gpio_get_level(BOOT_KEY) == 0)) {
            const size_t block = count / SAMPLE_RATE;
            const size_t offset = count % SAMPLE_RATE;
            if (!blocks[block]) {
                blocks[block] = malloc(SAMPLE_RATE * sizeof(int16_t));
                if (!blocks[block]) {
                    ESP_LOGE(TAG, "Not enough free memory for another second");
                    break;
                }
            }
            if (esp_codec_dev_read(microphone, blocks[block] + offset,
                                   FRAME_SAMPLES * sizeof(int16_t)) != ESP_CODEC_DEV_OK) break;
            count += FRAME_SAMPLES;
        }
        esp_codec_dev_close(microphone);
    }
    for (size_t first = 0; first < count; first += SAMPLE_RATE) {
        const size_t samples = count - first < SAMPLE_RATE ? count - first : SAMPLE_RATE;
        report_pcm(blocks[first / SAMPLE_RATE], samples);
    }
    ESP_LOGI(TAG, "Capture complete: %u ms at 16 kHz", (unsigned)(count / 16));
    if (from_button && count >= MIN_SAMPLES) upload_voice_sample(blocks, count);
    else if (from_button) ESP_LOGW(TAG, "Hold BOOT at least 3 seconds to capture a sample");
    for (size_t block = 0; block < MAX_SECONDS; ++block) free(blocks[block]);
    screen(1);
}

static void configure(char *line)
{
    if (strcmp(line, "CHECK") == 0) {
        capture(false);
        return;
    }
    network_config_t candidate = {0};
    char *fields[] = {candidate.ssid, candidate.password, candidate.endpoint, candidate.token};
    const size_t limits[] = {sizeof(candidate.ssid), sizeof(candidate.password), sizeof(candidate.endpoint), sizeof(candidate.token)};
    if (strncmp(line, "CONFIG\t", 7) != 0) return;
    char *field = line + 7;
    for (int i = 0; i < 4; ++i) {
        char *tab = strchr(field, '\t');
        if ((tab != NULL) != (i < 3)) return;
        if (tab) *tab = 0;
        if (strlen(field) >= limits[i]) return;
        strcpy(fields[i], field);
        if (tab) field = tab + 1;
    }
    const char suffix[] = "/xiaozhi/recording/voice-sample";
    const size_t len = strlen(candidate.endpoint);
    if (!candidate.ssid[0] || strncmp(candidate.token, "lk_", 3) != 0 ||
        (strncmp(candidate.endpoint, "http://", 7) != 0 && strncmp(candidate.endpoint, "https://", 8) != 0) ||
        len < sizeof(suffix) - 1 || strcmp(candidate.endpoint + len - (sizeof(suffix) - 1), suffix) != 0) {
        ESP_LOGW(TAG, "Invalid Locket network configuration");
        return;
    }
    network = candidate;
    ESP_LOGI(TAG, "Locket destination configured in RAM");
}

void app_main(void)
{
    const esp_partition_t *running = esp_ota_get_running_partition();
    ESP_LOGI(TAG, "XX4.1 test firmware, running from %s", running->label);
    esp_err_t audio = initialize_audio();
    if (audio != ESP_OK) {
        ESP_LOGE(TAG, "Audio initialization failed: %s", esp_err_to_name(audio));
        return;
    }
    gpio_config_t key = {.pin_bit_mask = 1ULL << BOOT_KEY, .mode = GPIO_MODE_INPUT, .pull_up_en = GPIO_PULLUP_ENABLE};
    ESP_ERROR_CHECK(gpio_config(&key));
    usb_serial_jtag_driver_config_t serial = {.tx_buffer_size = 512, .rx_buffer_size = 1024};
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&serial));

    int16_t probe[FRAME_SAMPLES];
    if (!open_microphone()) {
        ESP_LOGE(TAG, "Microphone open failed");
        return;
    }
    const int read = esp_codec_dev_read(microphone, probe, sizeof(probe));
    esp_codec_dev_close(microphone);
    if (read != ESP_CODEC_DEV_OK) {
        ESP_LOGE(TAG, "Microphone read failed: %d", read);
        return;
    }
    report_pcm(probe, FRAME_SAMPLES);
    ESP_ERROR_CHECK(esp_ota_mark_app_valid_cancel_rollback());
    screen(1);
    ESP_LOGI(TAG, "READY: hold BOOT for 3 to 5 seconds, or send CHECK over USB");

    char line[512];
    size_t used = 0;
    bool pressed = false;
    for (;;) {
        const bool down = gpio_get_level(BOOT_KEY) == 0;
        if (down && !pressed) {
            vTaskDelay(pdMS_TO_TICKS(35));
            if (gpio_get_level(BOOT_KEY) == 0) capture(true);
        }
        pressed = gpio_get_level(BOOT_KEY) == 0;
        char incoming[32];
        int n = usb_serial_jtag_read_bytes(incoming, sizeof(incoming), pdMS_TO_TICKS(30));
        for (int i = 0; i < n; ++i) {
            const char ch = incoming[i];
            if (ch == '\r') continue;
            if (ch == '\n') {
                line[used] = 0;
                configure(line);
                used = 0;
            } else if (used + 1 < sizeof(line)) {
                line[used++] = ch;
            }
        }
    }
}
