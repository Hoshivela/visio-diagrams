# Agent 执行契约

本文规定调用约定和目标信息，区别现已实现的字段与调用方需要自行记录的内容；不改变现有 CLI/API、Schema 或诊断码。版本检查和受保护调用见 [版本治理](TOOL-VERSION-COMPATIBILITY.md)，质量定义见 [验证契约](VALIDATION-CONTRACT.md)。

## 输入与前置条件

1. Agent 从用户原文确定对象、关系、方向、分组、语义和交付要求；关键事实缺失时澄清。图型标识使用能力矩阵中的名称，仅供选路，不写成不支持的 JSON 字段。
2. 普通图构造 `visio.diagram/1.0` JSON：`schema`、`nodes`、`edges`、`layout`、`page`；选择 `intent`、`auto` 或 `positioned`。泳道使用相应入口支持的 `lanes` 和节点归属，或已有定位双输入。Legacy Geometry 无 `schema`，仅按现有格式兼容处理。单独的 Semantic Document/Visual Intent/Spatial Recipe 不是当前已验证的正式输入。
3. 原文中的页面大小、阅读尺寸、最低字号、视觉约束、明确坐标和端点需明确记录并传入现有 JSON 或命令行选项。没有明确授权时不得自动分页。输出必须指向新文件路径；多图输出以实际回执为准。
4. 首次使用及版本、环境或实际输出位置变化时，按实际输出目录、字体、模具和用途执行 `run.py check`；满足复用条件时沿用已有检查。正常生成以实际宿主加载的 Skill、目标工作流和输入调用 `guarded`，其中已包含版本检查；需要单独诊断版本组合时才另用 `doctor`。`BLOCKED`、`UNKNOWN` 和 `INCOMPATIBLE` 时按回执处理原因，不能自动改用旧入口继续同一项被阻断的生成。仅发现安装目录的 Skill 文件不能证明宿主实际加载身份。版本检查不代替环境检查和生成器已有的输入校验。

## 入口及输出

| 用途 | 实际入口 | 实际输出与限制 |
| --- | --- | --- |
| 检查版本组合 | `run.py doctor --skill-file <当前加载SKILL.md> --workflow core --input <输入.json>`；泳道选择 `swimlane` | stdout JSON 含 `status`、`tool_version`、`kernel_version`、`schema_version`、`skill_version`、`skill_source`、`checks`、`warnings`、`environment`。未给出真实 Skill 时不能推断宿主加载情况 |
| 受保护生成 | `run.py guarded --skill-file <当前加载SKILL.md> core <输入.json> <输出.vsdx>`；逻辑泳道使用 `swimlane <输入.json> <输出.vsdx>`；定位双输入使用 `swimlane <定位流程.json> <泳道定义.json> <输出.vsdx>` | stdout JSON：拦截时 `status=BLOCKED`、`error`、`compatibility`；通过检查后 `status=EXECUTED`、`exit_code`、`receipt`、`stderr` 和 `compatibility`。`EXECUTED` 只表示已调用子进程，不代表生成或验收通过 |
| 兼容生成 | `run.py core ...`、`run.py swimlane ...`；`python -m visio_core` 和 Python `generate` | 原有接口和原有输出不变，不自动执行新增版本守卫。标准 Skill 普通入口默认紧凑回执并启用桌面门禁及会话保护；直接核心 CLI 默认完整回执 |
| 环境检查 | `run.py check core|desktop|swimlane --output-dir <目录>` | `status=READY/UNAVAILABLE` 及逐项 `checks`；根据需要指定模具、字体及导出探针 |
| 局部诊断 | `run.py inspect --report <完整报告> --ids <最多五个ID>` | 只读选定对象/诊断，不改变原报告；不扣生成会话配额 |
| 补做单文件门禁 | `run.py gate <原始输入.json> <终稿.vsdx> [选项]` | 实际输出门禁 JSON；应保留生成时相同的尺寸、字号、泳道输入等。分图须逐图及跨图汇总，不能用单文件结果代替整套 |

完整普通图回执使用 `version`（内核）、`status`、`backend`、`artifacts`、`strategy`、`checks`、`diagnostics`、`deliveryGate`、`visioAcceptance` 等；紧凑回执字段见 `agent_receipt.py:compact`，包括 `action_directive`、`gate_status` 和 `artifacts`。路径以实际回执为准，成功 Python 普通图通常产生 VSDX、`.svg`、`.planned.json`、`.validation.json`；泳道有原生 PNG 与 `.swimlane.json`。输出目录、实际 Skill 文件、图型标识及用户要求由 Agent 另行记录，现有回执不保证原生返回所有这些信息。`strategy.layout` 是选中的布局策略，不能从图型名称猜测。

## 错误分类与保留原始诊断

以下为跨宿主归类标签，**不是对现有错误码的替换**。应同时保留实际的 `diagnostics[].code`、`message`、`path`、`stage`、`details`、对象 ID 以及完整报告位置；现有代码不保证每一项都有精确位置。新守卫的阻断返回 `VERSION_INCOMPATIBLE` 或 `VERSION_UNKNOWN`；其他标签目前不保证由工具统一输出。

| 归类 | 示例或来源 | 后续处理 |
| --- | --- | --- |
| `ENVIRONMENT_ERROR` | 缺字体/模具、Python/Windows/Visio/COM 不可用、输出目录不可写 | 用 `check` 的实际组件与修复提示定位；不能把未验证说成图纸失败 |
| `VERSION_INCOMPATIBLE` | 守卫发现明确不兼容 Schema、清单或旧 Skill 的新泳道路径 | 输出实际版本和建议；恢复匹配包/转换输入后重检。未知组合用 `VERSION_UNKNOWN`，不得当作兼容 |
| `INPUT_SCHEMA_ERROR` | `UNKNOWN_SCHEMA`、`UNKNOWN_FIELD`、`INVALID_JSON` 等 | 根据原始路径修正输入；不擅改业务关系 |
| `LAYOUT_ERROR` | `LAYOUT_CYCLE`、`INTENT_RANK_CYCLE` 等 | 检查对应节点、顺序与硬约束，必要时由用户裁决 |
| `ROUTING_ERROR` | `ROUTE_UNAVAILABLE`、`PORT_CAPACITY` 等 | 保留实际边和端口诊断；在授权条件内修复后复验 |
| `GEOMETRY_CONSTRAINT_ERROR` | 页面、固定位置、容器、净距或分页约束冲突 | 保持硬要求；不能自行降低字号或增加页数 |
| `VALIDATION_ERROR` | 最终文件门禁 `FAIL` 或证据不足 `UNKNOWN` | 依据具体 G1–G5 和对象处理；UNKNOWN 先补证，不视为 FAIL 或 PASS |
| `EXPORT_ERROR` | 原生 PNG/PDF 导出失败 | 保留导出错误和已有工件，检查原生环境与目标格式 |

版本检查的短结构化结果和 `inspect` 用于避免反复阅读完整日志；它们不保证所有内部异常都已结构化。应记录一次原始错误，避免重复输出同一问题。
