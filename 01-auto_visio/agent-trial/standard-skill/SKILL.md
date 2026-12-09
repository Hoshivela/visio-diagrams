---
name: visio-diagrams
description: 将自然语言需求或业务数据绘制为可编辑的 Microsoft Visio 标准 VSDX，默认单画布，仅在用户明确授权时分页。用于流程图、架构图、关系图和横向或纵向免坐标泳道图。
license: MIT
metadata:
  version: "1.1.0"
  author: Hoshivela
  display_name: Visio 专业制图
  display_name_en: Visio Diagrams
  description_zh: 把业务需求绘制成可编辑的 Visio 图，默认单画布，用户明确授权后才分页。
  description_en: Create editable Visio diagrams on one canvas by default; paginate only when explicitly authorized.
---

# Visio 制图

用户明确提供分组结构和相对空间关系时，用 `layout.semantic` 表达阅读顺序、组内排列、组间关系、区域等跨度和边界对齐；尺寸、坐标、线路与标签由工具计算。具体字段见[输入格式：语义分组布局](references/input-format.md#语义分组布局)。

本地运行需要 Windows x64、Python 3.11+、可测量的字体及基本流程模具。桌面验收需要已授权的桌面 Visio 和 `pywin32`，原生泳道还需要 `Pillow` 与跨职能流程模具。

从用户原文提取业务对象、顺序、条件、终止点和归属。首轮定下硬要求及交付格式。字号按指定交付尺寸验收；只有缺失信息会改变图意或交付条件时才追问。

1. 从宿主提供的本文件位置定位技能根目录。按 [安装与环境说明](README.md) 加载 `scripts/resolve-python.ps1` 并调用 `Resolve-VisioPython`，将结果保存在 `$python`，将当前包 `scripts/run.py` 的实际路径赋给 `$run`。已有可靠的解释器完整路径时可直接使用。首次使用或版本、环境、实际输出位置变化时，对实际输出目录执行 `run.py check core --output-dir <目录>`。需要桌面复核时选 `check desktop`，泳道选 `check swimlane`。需要原生导出时附加 `--probe-export pdf` 或 `--probe-export png`；满足复用条件时沿用已有环境检查结果。
2. 用原文语言填写显示文字，用唯一 ID 关联对象，在工作目录保存 UTF-8 JSON。普通图优先用 `intent`，泳道图优先声明 `lanes` 和节点 `lane`。保留业务顺序、分支、分组和连接；只有用户给出硬坐标或固定画布时才写入相应约束。[结构、布局和路由字段](references/input-format.md)
3. 从用户原文确定分页授权：未提分页或明确单页时，省略分页字段或设置 `page.splitPolicy="single_sheet"`，默认使用单个自然画布；明确允许自动分页时才设置 `page.splitPolicy="auto"`；明确指定页数时设置 `page.splitCount` 为 1～8 的整数。模型对图面大小、质量、字号或路由难度的判断不构成授权。无法完成单画布或指定页数时报告原因，不能自行改成分页或其他页数。自动分页的跨页连接采用配对引脚。将变量设为本次输入和**新输出**的完整路径：

   将 `$skill` 设为宿主实际加载的本 `SKILL.md` 完整路径。以下两行按图型选一行，受保护入口会先检查包、Skill 和输入版本，未知或不兼容时阻止生成：

   ```powershell
   & $python.executable -E -B -X utf8 $run guarded --skill-file $skill core $spec $output
   & $python.executable -E -B -X utf8 $run guarded --skill-file $skill swimlane $spec $output
   ```

   定位双输入泳道沿用流程输入、泳道定义、输出的顺序：`& $python.executable -E -B -X utf8 $run guarded --skill-file $skill swimlane $spec $lanes $output`，其中 `$spec` 是定位流程 JSON、`$lanes` 是泳道定义 JSON。`$output` 始终指向本次新输出文件。

   `guarded` 已包含版本检查，通常不必再单独运行 `doctor`；如需独立诊断，使用 `run.py doctor --skill-file <实际加载的SKILL.md> --workflow core --input <输入.json>`，泳道将 `core` 换为 `swimlane`。遇到 `BLOCKED`、`UNKNOWN` 或 `INCOMPATIBLE` 时按回执处理原因，不能自动改用旧入口继续同一项被阻断的生成。仅找到安装目录的文件不能证明宿主实际加载身份。原 `core`、`swimlane` 和核心 CLI/API 保持兼容，不自动执行版本守卫。版本检查不替代环境检查、输入和质量验证。[版本与执行契约](docs/TOOL-VERSION-COMPATIBILITY.md)

4. `guarded` 的 stdout 是 JSON 包装：`compatibility` 为预检，`status=EXECUTED` 只表示子流程已执行，并不表示生成或交付成功；实际结果读取 `receipt` 和 `exit_code`。`status=BLOCKED` 时未调用生成器。直接使用旧入口时 stdout 就是短摘要（上限 2,048 字节）。重点查看短摘要的 `status`、`action_directive`、`retry_allowed`、`split_count`、`artifacts`（或触顶时的 `best_artifacts`）及 `session` 剩余配额。需要查看局部对象或跨图引脚（如 `P1`）详情时，用 `run.py inspect --report <报告路径> --ids P1,e08` 查询（只读查询不扣配额）。[运行和检查步骤](README.md#运行进度和重试)
5. **跨调用止损硬规则**：工具在输出目录启用会话账本保护（15 分钟活跃窗口内**最多 4 次生成调用、单次上限 90 秒、累计总上限 240 秒**）。
   - 只有当前终稿 `gate_status=PASS` 且 `action_directive=DELIVER` 时才能正式交付，随即停止重排。完整回执的 `deliveryGate` 标明最终文件 SHA-256 和五组门禁；多份分图另核对跨页关系。
   - 普通单画布首次搜索在完整回执的 `earlyAcceptance` 中记录首个候选的门禁决定。有剩余候选且当前候选通过时，发布已检查的原件。相同请求再次命中会话账本时，短回执的 `mechanism=REPEAT_REQUEST_GUARD` 表示找到了同一批已核对的历史文件；打开 `best_artifacts` 所列完整回执查看当时的验收证据。本次命中没有重新运行桌面门禁。
   - 正交连接线可交叉。每个交点须在 Visio 重开后验证一条线跳过、另一条线连续，并核对胶合。不同业务线分轨并保持净距。转折、长度、绕行与交叉数用于比较合法候选。
   - `FAIL` 查看具体缺陷和位置，仅在还有重试额度时修复并完整复验。`UNKNOWN` 进入补证，可用 `run.py gate 原始输入.json 终稿.vsdx` 对单文件重新启动桌面检查，同时传入原交付尺寸、字号和适用的定位泳道定义。`retry_allowed=false` 或 `QUOTA_LOCKED` 时停止重画。历史产物可用于定位待核文件，交付前必须复查实际文件。补证仍有缺口时如实报告。
