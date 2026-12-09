idf_component_register(
    SRCS "main.c"
    INCLUDE_DIRS "."
    REQUIRES app_update esp_driver_gpio esp_driver_i2c esp_driver_i2s
             esp_driver_usb_serial_jtag esp_lcd esp_http_client esp_wifi
             esp_netif esp_event nvs_flash mbedtls espressif__esp_codec_dev
)
