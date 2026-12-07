# Locket ESP32-S3 录音固件

这份应用镜像适用于小智方盒 1.54 英寸 TFT Wi-Fi 版，板型 `xingzhi-cube-1.54tft-wifi`，ESP32-S3，16 MB Flash。基于小智 2.0.5。它支持人声触发、SD 卡缓存、按原始时间补传、屏幕静音状态和亮度控制。

- [下载应用镜像](https://raw.githubusercontent.com/gyf2026/locket/main/firmware/esp32s3-xingzhi-cube-1.54tft-wifi/locket-recorder.bin)
- [SHA-256 校验值](SHA256SUMS)
- [小智许可](LICENSE.xiaozhi)

## 刷机

镜像是应用分区文件。设备应已有同型号原厂固件及其 bootloader、分区表和资源分区。空白 Flash 先按板卡厂商说明安装匹配的原厂固件。

1. 识别 USB 串口和 ESP32-S3 芯片，核对实际板型、16 MB 容量和分区表。参考板的 `ota_0` 在 `0x20000`，`ota_1` 在 `0x410000`，两槽各为 `0x3f0000` 字节。
2. 备份现有 Flash 并确认当前启动槽。可用 ESP-IDF 的 `parttool.py` 和 `otatool.py` 核对分区与 OTA 状态。优先写到备用槽，并选择该槽启动，以便用原槽恢复。
3. 校验下载文件的 SHA-256，用 ESP-IDF 的 esptool 写入**已确认的应用分区**。若启动模式或分区布局不同，先处理板型或引导问题。镜像不能直接写到 `0x0`，也不需要整片擦除。

此前在参考板上通过板载 USB JTAG 写入 `0x410000`，校验后从该槽启动。该地址取决于实际分区和所选启动槽。USB 路径、刷机模式和调试接口以实机为准。

## 连接 Locket

插入 FAT32 microSD 卡并开机。在控制台打开「录音与设备 → ESP32」，选设备将使用的网络并生成一次性地址。连接设备热点，在「高级选项」的「自定义 OTA 地址」填入完整链接，然后配置 Wi-Fi。一次性地址只供第一台设备在 10 分钟内首次使用。跨网时选择已配置的 HTTPS 接入地址。

## 交给刷机助手

把本仓库目录地址交给 Codex、Claude Code、DeepSeek Harness 或 WorkBuddy，并使用类似指令：

> 帮我为已连接的 ESP32-S3 安装这个 Locket 固件。先识别 USB 串口，核对板型、Flash 容量、分区和当前启动槽，下载镜像并验证校验值，备份后按本目录说明刷入并验证开机。板型或分区对不上时停在检查阶段。配网由我在设备热点页面完成。
