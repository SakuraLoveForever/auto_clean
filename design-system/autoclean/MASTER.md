# AutoClean 桌面动效设计系统

## 目标与范围

2026-12-03：用户批准直接按推荐实现「深色科技感 + 有分寸的流畅动效」。保留 Tkinter/ttk、紧凑桌面布局、五个标签、原有清理及托盘行为；本次只提升交互表现，不迁移框架，不增加运行依赖。保留开始工作前已有的 BoostNet 改动。

## 视觉与交互

- 沿用底色 #111827、卡片 #1f2937、正文 #f3f4f6、次要文字 #9ca3af、品牌蓝 #2563eb；指示条允许用青蓝色点亮。
- 沿用 Microsoft YaHei UI、现有字号和布局密度。功能状态不能只依靠颜色传达。
- 标签采用滑动选中指示条；原生 Notebook 保留鼠标和键盘语义。
- 按钮悬停平滑渐亮，按下有明确反馈；禁用态清晰，键盘焦点可见，不移动命中区域。
- 切换标签时，原先随页调整的窗口高度平滑变化；手动放大的窗口保持用户尺寸。快速切换以最后选择为准。
- 扫描/清理时显示流光进度；结束后有短暂状态强调。状态文案即时更新，动效不拖延操作。
- 保持内容可读，不做整窗闪烁、持续背景粒子、重模糊或装饰性无限动画。

## 动效规范

- 悬停约 120 ms，按压约 80 ms，导航与高度约 200 ms，状态强调约 360 ms；使用 ease-out，不使用夸张弹跳。
- 使用 Tk `after` 和单调时钟驱动，约 16 ms 帧间隔；取消或重定向正在运行的同类动画，不排队播放旧动画。
- 仅在需要时调度。隐藏、最小化、退出时取消视觉动画；恢复时立即对齐状态，忙碌进度按需恢复。
- 设置页新增「启用界面动效」，持久化保存，默认开启；同时尊重 Windows 客户区动画偏好。关闭时立即显示最终状态，忙碌状态仍有静态提示。

## 技术取舍与上游参考

选择原生 Tk/ttk + 已有 Pillow，避免引入另一套 GUI 或 Web 动效库。Motion 适合 Web，此项目不适配；整套 Canvas 重绘会扩大键盘/可访问性成本，因此保留原生控件。

- 主参考：[UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill)（MIT；采用设计方法，不复制其实现）。
- 复用：[Tcl after](https://www.tcl-lang.org/man/tcl8.6/TclCmd/after.htm)、[Tkinter 事件模型](https://docs.python.org/3/library/tkinter.html#threading-model)。
- 系统偏好：[SPI_GETCLIENTAREAANIMATION](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-systemparametersinfow)。

## 验收

实际 Tk 渲染检查五页、悬停/按压/焦点/禁用、忙碌/完成/空选择/错误文案、快速切页、手动改尺寸、关闭动效、隐藏恢复、退出取消。测试隔离真实清理、注册表、自启动、托盘和 BoostNet 进程操作；使用测试数据，不删除用户文件。记录代表性交互的帧间隔与闲置/隐藏回调数，指标作为观测而非承诺。独立 reviewer 必须检查完整候选并返回 PASS。
