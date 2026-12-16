**从 v1.6.4 升级，本次更新将需要重新配置。请勿点击旧控制台的增量更新。**

使用原生安装脚本的用户，请先关闭前台服务和 stdio 客户端，在安装目录外执行下方命令。安装器会停止已登记的后台服务，将旧安装整体移至旁边的 `Locket.previous.*` 目录，显示保留路径，再创建新环境。请重新选择功能、配置模型并连接 Agent 和设备。旧数据、配置和令牌不会自动导入。请妥善保管旧目录。

**Upgrading from v1.6.4 requires a fresh configuration. Skip the old console’s incremental update.** Close foreground servers and stdio clients. Run the appropriate command outside the previous installer-managed directory. The installer stops the registered service, moves the previous installation to a sibling directory and prints its location. Choose features again and reconnect agents and devices. Keep the old data and credentials secure.

**macOS / Linux**

```sh
curl -fsSL https://raw.githubusercontent.com/gyf2026/locket/v1.7.0/install.sh | LOCKET_FRESH=1 LOCKET_REF=v1.7.0 sh
```

**Windows PowerShell**

```powershell
powershell -NoProfile -ExecutionPolicy ByPass -Command { $env:LOCKET_FRESH="1"; $env:LOCKET_REF="v1.7.0"; irm https://raw.githubusercontent.com/gyf2026/locket/v1.7.0/install.ps1 | iex }
```

自定义安装位置请先指定原 `LOCKET_HOME`。外置数据请单独备份，并取消自定义环境路径。失败时先停止新版，将新目录移开，再把保留的旧安装移回原路径，按需重新登记后台服务。Docker 请使用新数据卷，源码安装请使用独立目录和虚拟环境。

For custom paths, set the original `LOCKET_HOME`. Back up external data separately and unset custom environment paths. If installation fails, stop the new instance, move its folder aside and return the saved installation to its original path. Register the service again if needed. Use a new volume for Docker or a separate checkout and virtual environment for source installs.
