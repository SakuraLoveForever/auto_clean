# AutoClean

AutoClean 是一个 Windows 定时清理工具，最终可打包为无需安装 Python 的单文件 `AutoClean.exe`。

## 界面预览

![AutoClean：清理项目、定时设置与运行记录](docs/images/autoclean-preview.png)

## 功能

- 可单独选择 `%TEMP%`、Windows Temp、回收站、缩略图缓存、最近使用记录和 C 盘清理
- RAMMap 内存清理支持分别勾选 `-Ew`、`-Es`、`-Em`、`-Et`、`-E0`，可自动检测或手动选择 RAMMap 程序
- 微信与 QQ 缓存可分别勾选，兼容微信 3.x/4.x、QQ NT 和经典 QQ 的常见缓存目录
- 微信/QQ目录支持自动检测、从运行中进程附近检测和手动选择，适配自定义磁盘位置
- 支持每隔若干小时或每天固定时间自动清理
- 紧凑界面，支持深色模式并记住选择
- 支持开机自启动、启动后自动最小化到托盘、关闭后隐藏到托盘
- 清理过程中的外部工具在独立隐藏桌面运行，不显示窗口、不抢前台激活；完成结果只写入状态栏和日志
- 配置自动保存在 `%LOCALAPPDATA%\AutoClean\config.json`
- 清理时跳过联接点/符号链接，用户临时目录全部删除（不保留最近项目）
- “快速访问最近记录”通过 Windows Shell 清除最近文件和常用项目，并保留用户固定的项目

## 使用

直接双击 `dist\AutoClean.exe`。首次使用“清理 C 盘”前，请在程序内点击“配置 C 盘清理项目”，选择 Windows 磁盘清理项目并确认。

Windows Temp 中部分文件可能需要管理员权限，普通权限下无法删除的项目会被跳过，不影响其余清理。清理日志会列出未能处理项目的完整路径及原因；为避免海量日志拖慢界面，单个清理类别最多展开 100 项，并明确显示其余未展开数量。

界面“运行记录”旁提供“打开日志”和“日志位置”按钮。持久化日志保存在 `%LOCALAPPDATA%\AutoClean\AutoClean.log`。

RAMMap 命令需要管理员权限。可将 `RAMMap64.exe` 或 `RAMMap.exe` 放到 AutoClean 同目录，也可以在“RAMMap 内存清理”标签页中选择其路径；未找到程序或权限不足时会写入运行记录。

微信/QQ 清理仅覆盖明确的缓存和临时目录，不包含聊天数据库、接收文件、图片或视频原件。建议先退出微信和 QQ，以免部分缓存因被占用而跳过。

如果数据目录不在默认位置，可先打开微信或 QQ，再点击对应的“进程检测”。程序只搜索进程目录、有限层级的上级目录和附近的标准数据目录；仍未找到时可点击“选择…”指定 `xwechat_files`、`WeChat Files`、`Tencent Files`、`nt_qq` 或 `QQNT` 目录。

## 构建

在 PowerShell 中运行：

```powershell
.\build.ps1
```

输出文件为 `dist\AutoClean.exe`。
