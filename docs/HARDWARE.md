# 硬件信息

## 已确认(2026-11-24,通过 esptool 读取)
- 芯片:ESP32-S3(QFN56,revision v0.2),晶振 40MHz
- 闪存:16MB,四线
- PSRAM:内嵌 8MB(esptool 显示 AP_3v3,即八线 PSRAM)
- 连接:原生 USB(USB-Serial/JTAG),macOS 上为 `/dev/cu.usbmodem101`
- MAC:(不公开,本地记录)
- 屏幕:3.5 寸,非触摸
- 按键:4 个实体按键,其中 1 个为拨动开关
- 麦克风:板载(类型未确认)

## 未确认
- 板子具体型号和购买来源
- 屏幕驱动芯片(3.5 寸常见为 ST7796 或 ILI9488,接口多为 SPI,也可能是 8 位并口)
- 麦克风型号(I2S 数字麦,如 INMP441、MSM261S4030H0,或板载 ES7210 等编解码芯片)
- 所有引脚分配、背光控制脚、按键对应的 GPIO

## 确认引脚的办法(按优先级)
1. 用户提供板子型号,在厂商的原理图或示例代码中查引脚。
2. 用户提供板子正反面的清晰照片,读取丝印和芯片型号。
3. 烧录探测固件:扫描 I2C 地址(判断音频编解码芯片)、逐个读取 GPIO 电平并在串口打印(用户按键时观察变化,得到按键引脚)、对常见驱动尝试初始化屏幕。

## 烧录与调试
- 工具:项目根目录的 `.venv` 里装了 `esptool` 和 `platformio`。
- 烧录命令:在 `firmware/` 下运行 `../.venv/bin/pio run -t upload --upload-port /dev/cu.usbmodem101`。
- 串口日志:`../.venv/bin/pio device monitor -p /dev/cu.usbmodem101 -b 115200`。
- PlatformIO 参考配置:`board = esp32-s3-devkitc-1`,`board_build.arduino.memory_type = qio_opi`,`board_upload.flash_size = 16MB`,`build_flags = -DARDUINO_USB_MODE=1 -DARDUINO_USB_CDC_ON_BOOT=1`。
- 如果板子无法自动进入下载模式:按住 BOOT 键再按 RESET,松开 RESET 后松开 BOOT。
