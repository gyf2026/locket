# Locket ESP32-S3 录音固件

**建议由 Agent 协助刷入。** 先核实开发板完整型号，再决定使用现成镜像还是移植录音模块。可直接复制[刷机提示与代码参考](#agent)。

本页说明可选录音设备的接入。先在服务端启用设备输入和转写，声纹上传需额外启用声纹组件。配对与录音不会自动开启讲述。本页的录音固件功能不代表所有小智设备的能力。 采样流程见[声纹采集协议](../../docs/esp32-voice-capture-protocol.md)，服务端权限与功能开关见[接口契约](../../docs/API_CONTRACT.md)。

这份应用镜像适用于小智方盒 1.54 英寸 TFT Wi-Fi 版，板型 `xingzhi-cube-1.54tft-wifi`，ESP32-S3，16 MB Flash。基于小智 2.0.5。它支持人声触发、SD 卡缓存、按原始时间补传、屏幕静音状态和亮度控制。

- [应用镜像](locket-recorder.bin)
- [SHA-256 校验值](SHA256SUMS)
- [小智许可](LICENSE.xiaozhi)

## 刷机

镜像是应用分区文件。设备应已有同型号原厂固件及其 bootloader、分区表和资源分区。空白 Flash 先按板卡厂商说明安装匹配的原厂固件。

1. 识别 USB 串口和 ESP32-S3 芯片，核对实际板型、16 MB 容量和分区表。参考板的 `ota_0` 在 `0x20000`，`ota_1` 在 `0x410000`，两槽各为 `0x3f0000` 字节。
2. 备份现有 Flash 并确认当前启动槽。可用 ESP-IDF 的 `parttool.py` 和 `otatool.py` 核对分区与 OTA 状态。优先写到备用槽，并选择该槽启动，以便用原槽恢复。
3. 校验下载文件的 SHA-256，用 ESP-IDF 的 esptool 写入**已确认的应用分区**。若启动模式或分区布局不同，先处理板型或引导问题。镜像不能直接写到 `0x0`，也不需要整片擦除。

此前在参考板上通过板载 USB JTAG 写入 `0x410000`，校验后从该槽启动。该地址取决于实际分区和所选启动槽。USB 路径、刷机模式和调试接口以实机为准。

## 连接 Locket

插入 FAT32 microSD 卡并开机。在控制台打开「功能设置 → 终端接入管理 → 添加设备 → 添加 ESP32」，选设备将使用的网络并生成一次性地址。连接设备热点，在「高级选项」的「自定义 OTA 地址」填入完整链接，点该页底部的「保存」。看到 `Configuration saved` 后再切回 Wi-Fi 页连接网络。仅连接 Wi-Fi 不会保存高级选项。一次性地址只供第一台设备在 10 分钟内首次使用。跨网时选择已配置的 HTTPS 接入地址。

使用 Tailscale Funnel 的 `.ts.net` 配网地址时，方盒优先用当前 DNS 解析域名。若解析失败或返回 Tailscale 私网等不可用地址，固件依次尝试阿里、Google、腾讯和 Cloudflare 公共 DNS。查询只包含主机名。全部失败时恢复原 DNS。HTTPS 请求继续使用原域名和证书校验。见 [Funnel DNS 补丁](funnel-dns.patch)。

设备用 VADNet 在本地检测持续人声，触发后屏幕显示「聆听中」。连续 3 分钟无人说话后结束本轮录音并进入省电守听，计时在后台进行。录音按最长 15 秒分段，每段收到后端确认后立即从 SD 卡删除。设备根据设置接口响应和上传确认显示后端连接状态。缓存时长单独显示，后端在线时也可能有待上传录音。录音期间的停顿也计入缓存时长。

开机和重新挂载时会用临时文件检查 SD 卡写入、同步、改名、读回和删除。出现「SD 卡异常」和 `SD retry` 时，录音暂停。设备会在文件关闭后尝试重新挂载，失败后间隔至少 15 秒再试，成功后自动重新扫描并恢复。不会自动格式化卡。固件改动见 [SD 卡恢复补丁](sd-recovery.patch)。

开机显示 `SD scan` 时，设备正在后台读取卡上的旧缓存。此时可以长按 **+** 录制声纹。普通录音和缓存补传会在扫描完成后恢复。

录入专属声纹时，保持设备解除静音，长按 **+** 键约 1.5 秒。看到 `Voice REC: keep +` 后，继续按住并对着设备独自朗读控制台的标准文字，建议说 10 秒左右，读完松开。录制最长 120 秒。短按 **+** 仍调亮度。

设备通过 `POST /xiaozhi/recording/voice-sample` 单独提交声纹。离线时显示 `Voice queued`，联网后自动上传。看到 `Voice saved` 后，到「记忆仓库 → 需要确认」（或「功能设置 → 终端接入管理 → 收音设置 → 声纹」）刷新、试听并确认归属。这些音频跳过普通转写与记忆整理。若显示 `Voice: check web`，先在网页确认样本是否已收到，再录一份新样本，避免重复提交。

<a id="agent"></a>

## 交给 Agent 的刷机提示

将本目录链接和下面的提示交给能在本机访问 USB 串口的 Agent。只在已授权的开发板上操作。

> 帮我把这块 ESP32 开发板改成 Locket 录音设备。先通过丝印、厂商资料和串口识别准确型号、硬件版本、芯片、Flash、PSRAM、麦克风、SD 卡和分区。按板型查询[小智官方仓库](https://github.com/78/xiaozhi-esp32)的 main/boards 和[发布固件](https://github.com/78/xiaozhi-esp32/releases)，核对源码标签、板级配置及对应的 ESP-IDF 版本。记录匹配依据。仅凭芯片型号不能确定板型。
>
> 完全匹配本目录方盒及分区时可直接校验并使用已适配镜像。其他板型从匹配的上游源码构建，保留该板的驱动、引脚、配网和分区配置，按下表移植 Locket 的录音、状态、离线队列与 HTTP 上传。缺少 SD 卡或 VAD 资源时先说明降级范围。无法核实板型、分区、签名要求或恢复路径时停止写入并报告缺少的证据。
>
> 编译后检查镜像大小、目标芯片和分区边界。备份原 Flash、分区表与启动槽信息，校验备份并保存在本地。按实际分区刷入备用槽并校验，保留回退方案。首次启动用控制台生成的 ESP32 一次性地址配网，不把凭证写入源码或日志。实测重启、静音、收音、后端收到音频、有缓存时的断网与恢复补传。报告板型、版本、改动、校验值、回退步骤及未通过的项目。

### 模块移植参考

以下是基于 2.0.5 的方盒实现节选，需合入匹配板型源码。补丁来自不同开发阶段，不能按文件名顺序直接套用到官方源码。

| 上游位置 | Locket 参考与适配要点 |
|---|---|
| `main/boards/common/board.h`、`main/application.cc` | 给 Board 增加默认返回 false 的 `virtual bool StartRecorder()`。初始化显示后，在启动对话音频链前调用 `if (board.StartRecorder()) return;`。保留首次热点配网及保存 OTA 配置的流程，避免两个任务同时读麦克风。 |
| `main/boards/<板型>/` | 参考[板级入口](reference/xingzhi-cube-1.54tft-wifi.cc)的 `StartRecorder`、按键和状态回调及[接口](reference/locket_recorder.h)。使用目标板的 AudioCodec、屏幕和按键映射。字库及构建改动见[状态补丁](listening-and-backend.patch)。 |
| 录音与存储 | [录音模块](reference/locket_recorder.cc)的 `Capture`、`Mount`、`Recover`、`Trim` 负责 VAD、分段和缓存。替换方盒专用 SPI 引脚，核实采样通道、PSRAM、文件系统及电源策略。参考 [SD 恢复](sd-recovery.patch)和[缓存恢复](cache-recovery.patch)。 |
| 配网与上传 | 参考 `LoadDestination`、`RefreshClock`、`RefreshCacheLimit`、`Send`、`Upload`。保留设备标识与令牌。固件从 NVS 的 websocket 地址推导 HTTP(S) 上传地址，无需建立对话连接。普通录音收到 204 后再清除，重试保留原 ID 和时间。声纹单独上传。 |

## 离线缓存无法自动补传

屏幕上的分、秒表示缓存音频的累计时长。保持设备供电，确认设备能访问 Locket 的 `/xiaozhi/recording/time/`。同一计时会话录制的片段在成功校时后可以自动补传。若缓存接近上限，可按 BOOT 静音，暂停新增录音。

曾在离线录音后重启时，可以在电脑上使用本目录的 `recover_clock.py` 恢复旧固件的缓存。先备份整张 SD 卡，在备份副本上运行：

```text
python recover_clock.py LOCKREC
```

工具按计时会话列出首尾文件、待校时数量和累计时长。同一会话已有带时间的片段时，运行 `python recover_clock.py LOCKREC --output corrected`。若显示 `start time needed`，需要知道该会话中某个片段的实际开始时间。例如以下命令中的文件名、日期、时间和时区都必须替换为真实值：

```text
python recover_clock.py LOCKREC --clip R0000001.PCM --start 2026-12-07T12:00:00+08:00 --output corrected
```

输出目录必须是新目录。工具只生成已校时片段的副本，保留录音内容与上传 ID。核对结果后，在设备关机时将这些 PCM 文件按原名复制回原卡的 LOCKREC 目录，保留其他文件，再装卡开机联网。缺少时间依据的批次可以留在备份中，待确认后再恢复。
