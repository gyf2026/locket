## Locket 1.7.9 · 后端更新 / Backend update

本次只更新后端，录音客户端保持 1.7.8。修复 Windows 在线更新和回退后普通账户可能无法读取程序文件的问题。Windows、macOS 和 Linux 会在切换前及重启复查时检查控制台、录音页和引用的资源。脚本安装的 Windows 和 macOS 后端在更新验证通过后尝试补建缺失的桌面入口。

### 从旧版 Windows 恢复

正在运行的旧版本负责执行第一次升级。若服务停止，先用原安装账户双击桌面 **Locket**，或在任务计划程序里运行已有的 **Locket** 任务。服务能打开时，从控制台更新到 1.7.9。

仅当旧版曾以管理员身份更新，普通账户启动报程序文件拒绝访问时，才需要以下步骤。下载本页的后端 ZIP，对照 SHA256SUMS.txt 校验后解压。在解压出的 locket-v1.7.9 文件夹内，以原账户打开管理员 PowerShell。以下示例适用于默认安装位置。自定义安装请改成原安装目录。

```powershell
$root = Join-Path $HOME 'Locket'
& "$root\server\.venv\Scripts\python.exe" -I -S .\server\src\locket_server\windows_update_acl.py $root
```

此工具仅对最近两次快照中内容仍匹配、且权限符合旧版临时文件特征的程序文件恢复目录权限继承。不会重装或更改数据与配置。关闭管理员窗口，用普通账户重新启动原服务，再从控制台升级。若没有匹配的更新快照，请保留原目录和日志以供排查。

### Windows recovery

The recorder stays at 1.7.8. This backend release fixes Windows file permissions during updates and rollback, verifies web assets across all three native platforms and restores missing console shortcuts on installer-managed Windows and macOS desktops.

The old updater performs the first upgrade. Try the Locket desktop shortcut or the existing Locket scheduled task first. If the console opens, update from there. Only use the command above if an earlier elevated update left the regular account unable to read program files. Verify the backend ZIP against SHA256SUMS.txt, extract it and open an elevated PowerShell as the original user in the extracted locket-v1.7.9 directory. Adjust the installation path if needed. The tool restores inheritance only for unmodified program files with matching snapshot hashes and the old private staging permissions. Close the elevated shell, start the service as the regular user and update from the console. Keep the installation and logs for diagnosis if no matching snapshot exists.
