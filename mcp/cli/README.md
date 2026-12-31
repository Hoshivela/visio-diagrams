# visio-diagrams 随附命令行组件 I2.0.1（完整装配后使用）
Windows x64 完整解压到普通本地路径。在 PowerShell 运行
```powershell
.\visio-diagrams.cmd --help
.\visio-diagrams.cmd version --json
.\visio-diagrams.cmd capabilities --json
.\visio-diagrams.cmd doctor --out ..\诊断 --json
.\visio-diagrams.cmd generate "..\examples\T02.json" --out ..\单图 --json
.\visio-diagrams.cmd generate ..\examples --out ..\批量 --json
```
请自行准备 ..\examples\T02.json 等请求，以上命令从 cli 目录执行。每次更换输出目录。只接受可信结构化请求，路径有空格请加双引号，避免 CMD 特殊字符。目录只取首层 JSON。
进程码 0 且 ok 为真时，用 data.output_dir 拼接 review_html 或 items 中的 artifacts 各路径。doctor 只说明环境自检结果。技术通过后仍须人工审核，原生编辑未验证。
入口启动前被系统拒绝、解释器无法初始化或 shell 已展开参数时可能无有效回执，调用方须按失败处理。

本版沿用 visio.request/0.1-draft 和 visio.cli/1。生成成功前逐题核对根页、单题审核页和本地资源。引擎退出 0 但审核页不合格时，CLI 返回 7（RESULT，verify），保留输出目录用于诊断，不提供可交付项。请按错误消息检查相应页面，用新目录重试。

冻结的单题模板没有运行编号。校验依据包括请求摘要、计数、预览尺寸及显示精度内的回读耗时，无法区分这些信息与链接完全相同的副本。报告内 I0.6 是原有审核模板标识，程序构建号以 version 为准。

## 分区架构图

旧版无分区请求保持不变。单图生成可在请求顶层指定 `diagram_type` 为 `architecture`，同时提交 `content.groups` 和 `layout_intent.semantic`，语义必须包含 `readingOrder` 与 `groupLayouts`。可用 `content.title` 提供页题，边角色可用 main 或 auxiliary。每个节点恰好属于一个视觉分区。分区不支持原生容器、嵌套或显式几何。方位、对齐与组合等跨度的字段及完整参数示例见随包 [单图架构分区](../README.md#单图架构分区)。照该例在参数对象顶层加上 `"schema":"visio.request/0.1-draft"` 与 `"operation":"generate"`，保存为 UTF-8 请求文件，用原 generate 命令调用。
