# Locket 小草莓 XX4.1 测试固件

本页只说明该板型的采集自检与样本上传。联调需启用设备接入和声纹组件并完成配对。样本上传无需语音讲述。 采样流程见[声纹采集协议](../../docs/esp32-voice-capture-protocol.md)，服务端权限与功能开关见[接口契约](../../docs/API_CONTRACT.md)。

适用于原厂镜像为 `xmini-c3` 的 ESP32-C3 16 MB 板。板载 ES8311 负责 16 kHz、16 位单声道录音，SSD1306 OLED 用一条横线表示就绪、三条表示录音。正常启动后按住 BOOT 约 4–5 秒再松开。

在 ESP-IDF 5.4 环境中，从本目录运行 `idf.py set-target esp32c3` 和 `idf.py build`。本次实机测试仅将应用写入原厂空闲的 `ota_1`（`0x700000`）并切换启动槽，保留 `ota_0`、分区表和原有 NVS。

USB Serial/JTAG 接收以换行结尾的 `CHECK`，采集一秒并报告 PCM 样本数、平均振幅及峰值。需要联调后端时，经 USB 发送一行 `CONFIG<TAB>SSID<TAB>密码<TAB>完整声纹上传URL<TAB>配对令牌`，其中 URL 路径为 `/xiaozhi/recording/voice-sample`，令牌为该设备已获授权的 `lk_` 令牌。配置和录音都保存在 RAM 中。设备重启后需重新配置，样本上限为五秒。
