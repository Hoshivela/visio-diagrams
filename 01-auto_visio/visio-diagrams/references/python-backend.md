# 原生 Python 写入与证据

默认入口经 `visio_core.generate` 计算场景，用同一份场景生成 SVG 和 VSDX。原生写入器将本地基本流程 VSSX 中用到的母版部件与随包分发的页面、窗口及文档 XML 组装成 VSDX。目录 `scripts/visio_core/resources` 包含包资源。旧 Python 脚本共享相同服务。

矩形、菱形、开始/结束分别映射为 Process、Decision 和 Start/End。椭圆和文字保有自身几何和文本。连接线使用 Dynamic connector 母版，端点通过连接行公式和 Connect 记录胶合。显式容器在图形有独立坐标的同时，保存父子两侧的原生依赖关系。嵌套容器从内向外派生边界。

旧 Geometry JSON 支持人工坐标、成组排线、固定路线、有限局部调整和折排。原先未规划的线保留端口间直线，统一检查非端点节点穿越。现代输入支持自动分层和显式定位，见 [正式输入](diagram-format.md)。

| 证据 | 范围 |
| --- | --- |
| `checks.input` | JSON、形状、节点和关系的引用、样式及要求 |
| `checks.scene` | 节点和文字、端点与路线、穿越及标签净空 |
| `checks.vsdx` | ZIP、XML、部件关系、实际形状/文字/字号、容器、路线和胶合 |
| `.svg` | 同场景几何预览 |
| `.visio-validation.json` 与 PNG | 运行独立 Visio 检查后，记录实际打开、保存重开、渲染和指定节点移动 |

完整的资源配置、旧 COM 兼容后端和验证命令见 [使用说明](../README.md)。自动或 COM 检查所得证据用于人工验收。
