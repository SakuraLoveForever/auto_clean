# AutoClean 架构

## 范围与取舍

本次在原 Python/Tkinter 架构内划分职责，不迁移 GUI 框架，不新增运行依赖，不改变五页界面、动效设计、配置位置、清理项键名及默认选择。`app.py`、源码启动、自启动参数和 PyInstaller 入口不变。

采用小型分层和组合，不引入插件加载器、依赖注入框架、消息总线或异步事件循环。`autoclean.cleaners` 继续提供原有公开清理接口；内部实现和私有测试替身迁移至对应模块，不保留仅服务旧私有 mock 的兼容层。

## 模块依赖

```text
app.py
  autoclean/app.py           启动参数、Windows 单实例与窗口激活
    autoclean/ui.py          原生控件、交互、调度计时、主线程消息派送
      view.py               主题、复选框图像、提示气泡
      motion.py             可取消的 Tk 动效
      tasks.py              扫描/清理互斥、后台执行、快照、消息与关闭屏障
        cleaners.py         稳定的公开入口、按项目分发、批量顺序
          cleaning/catalog.py     清理项元数据、默认选择、结果类型
          cleaning/files.py       目录保护、文件扫描与删除、缩略图
          cleaning/app_cache.py   微信/QQ 目录检测与缓存白名单
          cleaning/windows.py     Win32、隐藏桌面、RAMMap、系统清理命令
        boostnet_cleanup.py 独立、可取消的异常副本检查
      reporting.py          纯结果摘要与详细日志文案
      scheduler.py          纯到期/下次运行时间计算
      config.py             JSON 默认合并与原子保存
      logfile.py            持久化日志
      startup.py            Windows 自启动与磁盘清理配置入口
```

清理实现不导入 UI 或 Tk，任务层也不导入 Tk。界面把外部动作交给任务层；纯摘要逻辑不读取控件、不写配置，可以独立单测。清理项名称、描述、风险提示、顺序、默认选中状态统一声明于 `catalog.py`，配置默认值从该目录生成。

## 线程与任务生命周期

1. 主线程读取勾选项、缓存目录与隐藏窗口选项，提交任务时复制为普通 Python 数据。后台线程不读取 `StringVar`，也不调用 `root.after` 或其他 Tk 接口。
2. `CleanupTasks` 只允许一个扫描或清理任务。只接受显式的 `scan` / `clean`，未知类型在启动线程前报错，不能误入删除路径。任务完成但尚未派送结果时仍占用槽位。
3. 工作者通过标准库 `SimpleQueue` 投递进度、完成或错误。界面以一个 50 ms 的 Tk 定时器在主线程接收消息。托盘菜单也只入队命令，Tk 调用仅发生在主线程派送时。
4. 手动、启动和定时清理共用同一执行路径。启动清理保持单次，恢复托盘不重复执行。扫描不更新最近清理时间；已完成的清理批次保持原先更新时间的语义，即使其中个别项目被跳过或报告错误。
5. 工作者未处理异常或线程启动失败会释放任务占用，恢复按钮并写入失败日志，不冒充完成、不更新最近清理时间。完成时间保存失败单独记录日志；任何视图回调抛错都不会永久停止消息泵。
6. BoostNet 检查有独立槽位，不受磁盘任务忙碌状态影响。关闭该开关或退出时设置取消事件；检查结果被接收前不启动第二个检查，避免重叠采样。
7. 退出时关闭消息入口、取消应用定时器和动效、取消 BoostNet 采样、丢弃未派送及迟到消息。主线程不等待工作线程，后台结果不能再访问已销毁的 Tk。退出不会为正在运行的文件/系统清理提供回滚或强制中止保证。

## 清理边界

- 批量入口先验证整个键列表，再按原顺序执行，未知键不会让批次先执行一部分删除。
- 扫描、删除和缩略图处理复用同一根目录保护。进入目录前检查原始路径及祖先中的联接点/符号链接，避免先 `resolve()` 后丢失链接信息；拒绝磁盘根、用户根和其他过宽范围。
- 微信/QQ 仍仅使用现有缓存白名单，不扩大到聊天数据库、接收文件和图片/视频原件。手动选择目录和自动检测候选也接受同一保护。
- 保留 Windows 临时文件保留期、未处理明细上限、RAMMap 标志、管理员检查、隐藏桌面和超时处理。RAMMap 源码路径仍是项目根的 `tools`，打包后仍是 EXE 同级 `tools`。
- 这些路径检查不宣称消除检查和文件操作之间所有并发改名/链接替换竞态。

## 添加清理项目

1. 在 `cleaning/catalog.py` 增加 `CleanerDefinition`，指定唯一键、名称、类型、风险提示和 `default_selected`。已有类型会自动按原有界面分组显示，并生成配置默认选中值。
2. 在对应实现模块添加扫描/清理逻辑，在 `cleaners.py` 路由。普通目录项目同时补充 `files._paths()`；RAMMap 项目同时补充对应标志。特殊目录选择控件仍需在 UI 中显式添加，不由元数据隐式生成。
3. 复用根目录保护与 `CleanResult`，保持扫描无破坏性。优先测试临时目录、异常、权限不足、链接边界、批量顺序和未处理日志，再测试 UI 入口。

## 复用依据

- 使用现有 Python 标准库 `threading`、`queue.SimpleQueue` 与 Tk `after`，不复制上游源码。标准库沿用 Python 的 [PSF 许可](https://docs.python.org/3.14/license.html)。相比新增异步框架，这些能力与现有 Tk 主循环、Windows PyInstaller 包兼容，集成成本小。
- 依据 [Tkinter 线程模型](https://docs.python.org/3.14/library/tkinter.html#threading-model)限制后台线程访问 Tk；参考开源 [CPython IDLE 的主线程轮询](https://github.com/python/cpython/blob/3.14/Lib/idlelib/pyshell.py)组织消息派送。
- 保留既有 pystray Win32 后端。上游 [Issue #94](https://github.com/moses-palmer/pystray/issues/94)和 [Issue #117](https://github.com/moses-palmer/pystray/issues/117)展示了 GUI 主循环和托盘线程的集成边界，不为 Linux/macOS 增加本项目不需要的兼容层。
- 参考 [CPython Windows junction Issue #75409](https://github.com/python/cpython/issues/75409)及 [`stat.FILE_ATTRIBUTE_REPARSE_POINT`](https://docs.python.org/3.14/library/stat.html#stat.FILE_ATTRIBUTE_REPARSE_POINT)。不改用整树 `shutil.rmtree`：现有项目还需要保留期、逐项计数、跳过原因和明细上限。

## 验证方式

在项目根目录执行：

```powershell
python -m unittest discover -s tests
python -m compileall -q app.py autoclean tests tools
git diff --check
```

任务/结果层测试覆盖快照、互斥、非法任务、异常恢复、取消、关闭后迟到消息和摘要。真实 Tk 隔离测试覆盖主线程派送、按钮恢复、完成时间、持久化失败、托盘命令及退出；原有启动、定时、休眠、缓存和动效测试继续运行。测试使用临时目录和模拟清理动作，部分用例启动无破坏性的 Python 子进程以检查隐藏桌面，不执行用户实际选择的清理任务。

`tools/preview_motion.py` 为当前应用注入捕获的模拟执行器；即使工作线程晚于预览退出才结束，也不能回落到真实清理。它仍可供 `tools/measure_motion.py --baseline <历史 ui.py>` 使用。隔离测试不等于真实管理员清理、真实托盘点击、系统自启动或发行版运行验收。
