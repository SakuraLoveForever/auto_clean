# AutoClean

AutoClean 是一个 Windows 定时清理工具，最终可打包为无需安装 Python 的单文件 `AutoClean.exe`。

## 界面预览

| 磁盘清理 | 日志 |
| --- | --- |
| ![磁盘清理页](docs/images/autoclean-preview.png) | ![日志页](docs/images/autoclean-logs.png) |

<details>
<summary>查看应用缓存、RAMMap 和设置</summary>

| 应用缓存 | RAMMap 内存清理 |
| --- | --- |
| ![应用缓存页](docs/images/autoclean-app-cache.png) | ![RAMMap 内存清理页](docs/images/autoclean-rammap.png) |

![设置页](docs/images/autoclean-settings.png)

</details>

## 功能

- 可单独选择 `%TEMP%`、Windows Temp、回收站、缩略图缓存、最近使用记录和 C 盘清理
- RAMMap 内存清理支持分别勾选 `-Ew`、`-Es`、`-Em`、`-Et`、`-E0`，自动使用 AutoClean 的 `tools` 目录里的程序
- 微信与 QQ 缓存可分别勾选，兼容微信 3.x/4.x、QQ NT 和经典 QQ 的常见缓存目录
- 微信/QQ目录支持自动检测、从运行中进程附近检测和手动选择，适配自定义磁盘位置
- 支持每隔若干小时或每天固定时间自动清理
- “启动时自动清理一次”默认勾选，每次新启动（含后台启动）按所选项目清理，可在设置中关闭；从托盘恢复窗口不重复执行
- “关闭 Windows 休眠”默认勾选，立即清理和定时清理都会执行 `powercfg /h off`；取消勾选会保存
- 紧凑的深色界面，悬停在清理项目名称上可查看说明和风险提示
- 支持开机自启动、启动后自动最小化到托盘、关闭后隐藏到托盘
- “清理时后台隐藏所有弹窗”默认勾选并记住选择，手动清理和定时清理均生效；磁盘清理、RAMMap 在独立隐藏桌面运行，不显示窗口、不抢前台激活，取消勾选后允许工具显示窗口；完成结果只写入状态栏和日志
- 配置自动保存在 `%LOCALAPPDATA%\AutoClean\config.json`
- 清理时跳过联接点/符号链接，用户临时目录全部删除（不保留最近项目）
- “快速访问最近记录”通过 Windows Shell 清除最近文件和常用项目，并保留用户固定的项目

## 使用

[下载 AutoClean.exe](https://github.com/SakuraLoveForever/auto_clean/releases/latest/download/AutoClean.exe) 后双击运行。首次使用“清理 C 盘”前，请在程序内点击“配置 C 盘清理项目”，选择 Windows 磁盘清理项目并确认。

Windows Temp 中部分文件可能需要管理员权限，普通权限下无法删除的项目会被跳过，不影响其余清理。清理日志会列出未能处理项目的完整路径及原因；为避免海量日志拖慢界面，单个清理类别最多展开 100 项，并明确显示其余未展开数量。

“日志”标签页显示运行记录，并提供“打开日志”和“日志位置”按钮。持久化日志保存在 `%LOCALAPPDATA%\AutoClean\AutoClean.log`。

启动清理与“立即清理”共用执行路径：没有勾选项目时静默跳过；完成后同样计入最近清理时间，间隔定时会从本次完成时间继续计算。既有每日/间隔调度逻辑保持不变。“启动时自动清理一次”的选择会保存，旧配置中未包含此设置时默认开启。

AutoClean 会自动使用同级 `tools` 目录中的 `RAMMap.exe`，也支持 `RAMMap64.exe`。普通权限运行时，先验证 RAMMap 的 Microsoft 签名和程序身份，再由 Windows 为所选 RAMMap 命令请求管理员授权。取消授权后，本批其余 RAMMap 项目跳过，结果写入日志；普通命令错误按项记录并继续执行其他选中项。Windows 授权提示可能在定时清理时出现。直接运行源码时，使用项目根目录下的 `tools`。

更新程序后可用 `AutoClean.exe --background --skip-startup-cleanup` 在后台启动并跳过这一次启动清理，保存的启动清理选项和定时设置继续生效。

“关闭 Windows 休眠”使用 Windows 自带的 `powercfg.exe`，不增加依赖；旧配置未包含此项时也默认勾选。此项需要以管理员身份运行 AutoClean，权限不足时只记录错误，不弹出提权窗口。执行后会释放休眠文件占用，同时停用休眠、快速启动和混合睡眠；取消勾选仅停止后续执行，不会恢复这些功能。如需恢复，可在管理员终端执行 `powercfg /h on`。命令与影响参见[微软文档](https://learn.microsoft.com/en-us/windows-hardware/design/device-experiences/powercfg-command-line-options)。

微信/QQ 清理仅覆盖明确的缓存和临时目录，不包含聊天数据库、接收文件、图片或视频原件。建议先退出微信和 QQ，以免部分缓存因被占用而跳过。

如果数据目录不在默认位置，可先打开微信或 QQ，再点击对应的“进程检测”。程序只搜索进程目录、有限层级的上级目录和附近的标准数据目录；仍未找到时可点击“选择…”指定 `xwechat_files`、`WeChat Files`、`Tencent Files`、`nt_qq` 或 `QQNT` 目录。

## 开发与架构

项目保留 Python/Tkinter 与原有配置格式，按界面、后台任务、结果呈现和清理实现分层，不增加运行依赖。清理目录与默认选择统一定义；扫描和删除共用路径保护。模块职责、线程规则、扩展步骤和复用取舍见[架构文档](docs/architecture.md)。

```powershell
python -m unittest discover -s tests
python -m compileall -q app.py autoclean tests tools
```

测试使用隔离配置、临时目录和模拟清理动作，不执行用户配置所选的真实清理。

## 构建

在 PowerShell 中运行：

```powershell
.\build.ps1
```

输出文件为 `dist\AutoClean.exe`。项目 `tools` 中已有的本地 RAMMap 文件会复制到 `dist\tools`。


### 界面动效

“设置 → 启用界面动效”控制标签指示条、按钮反馈、窗口自动高度和忙碌流光，立即生效并保存。程序同时遵循 Windows 客户区动画偏好；系统关闭动画时，即使勾选此项也使用静态反馈。手动放大的窗口不会因切页而缩小，隐藏或最小化时暂停视觉动画。

隔离预览（只使用模拟清理数据，不写入配置、不改自启动、不操作真实 BoostNet 进程）：

```powershell
python tools/preview_motion.py
```

快捷键：F6 忙碌、F7 完成、F8 未处理项、F9 动效开关、F10 隐藏后自动恢复。预览为展示效果强制启用系统动画查询结果，不修改 Windows 设置。
