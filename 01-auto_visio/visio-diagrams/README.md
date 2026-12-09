# Visio Core 1.5.0rc16 工作区候选

本文的核心 CLI 和 Python API 示例保留供直接调用与兼容使用，不自动执行发行包版本守卫。标准或 WorkBuddy Agent 使用各自发行包的 `SKILL.md` 和 `run.py guarded`；普通源码树没有发行清单，不能仅凭本目录推断宿主实际加载身份或兼容状态。

给出节点、关系、形状、样式和布局要求，生成单页可编辑 VSDX、SVG 几何预览、解析后的场景和 JSON 检查报告。Python API、命令行和 Skill 使用同一个生成服务。

本版在普通图候选选择中评估严重绕行，并在测字时保护技术词。独立 Skill 默认返回短回执。直接使用核心 CLI 时，可显式选择 `--receipt compact`。

## Windows 安装与资源

- Python 3.11 或更新。核心生成使用标准库及 Windows 文本测量 API。
- 使用已安装的基本流程图模具 `BASFLO_M.VSSX`。工具搜索 Office 安装目录及其中的语言子目录。可用 `--stencil` 或 `VISIO_CORE_STENCIL` 指定路径。模具由 Visio 提供，发布包未包含模具。
- 默认使用 Windows 已安装的 `Microsoft YaHei`（微软雅黑）。用户要求其他字体时传入明确的 `--font-family` 或 API 的 `font_family`。接收方打开文件时也需安装相应字体。见 [字体规则和旧配置迁移](references/fonts.md)。
- 生成 VSDX 和几何预览无需启动 Office。PNG 由 Windows 桌面 Visio 实际打开图后导出。
- 原生打开、移动、另存重开、样式和 PDF 通过 Python `pywin32` 调用桌面 Visio；泳道像素检查还需 `Pillow`。在实际选用的解释器中执行 `python -m pip install pywin32 Pillow`，或在安装项目时选用 `.[native]`。原生入口不要加 `-S`／`-s`，以免屏蔽已安装依赖。

## 解压并运行

在已有 Python 的 Windows PowerShell 中执行。示例路径相对于新解压目录。

```powershell
$coreZip = 'C:\实际发行文件\visio-core.zip' # 改为实际取得的内核 ZIP
Expand-Archive -LiteralPath $coreZip -DestinationPath .\visio-tool
Set-Location .\visio-tool\visio-diagrams\scripts
python -m visio_core --version
python -m visio_core ..\examples\intent-architecture.json .\out\intent-architecture.vsdx
python -m visio_core ..\examples\intent-flow.json .\out\intent-flow.vsdx
python -m visio_core ..\examples\flowchart.json .\out\flowchart.vsdx
python -m visio_core ..\examples\architecture.json .\out\architecture.vsdx
python -m visio_core ..\examples\interfaces.json .\out\interfaces.vsdx
python -m visio_core ..\examples\interfaces-extended.json .\out\interfaces-extended.vsdx
python -m visio_core ..\examples\incident-response.json .\out\incident-response.vsdx
```

自动发现失败时可用下列命令查找并明确指定资源。

```powershell
Get-ChildItem "$env:ProgramFiles\Microsoft Office" -Filter BASFLO_M.VSSX -File -Recurse
$env:VISIO_CORE_STENCIL = 'C:\资源\BASFLO_M.VSSX'
python -m visio_core ..\examples\interfaces.json .\out\interfaces-configured.vsdx --font-family 'Microsoft YaHei'
```

也可安装分发 wheel。以下从 ZIP 和 wheel 所在目录执行，输入必须指向实际存在的示例或自己的 JSON。

```powershell
python -m venv .venv
$wheel = 'C:\实际发行文件\visio_core.whl' # 改为实际取得的 wheel 文件名
.\.venv\Scripts\python.exe -m pip install --no-index $wheel
.\.venv\Scripts\visio-core.exe .\visio-tool\visio-diagrams\examples\flowchart.json .\out\flowchart.vsdx
```

从解压的源码构建安装包需要 setuptools 68 或更新。解压运行可跳过安装。

## 生成预算和终态诊断

```powershell
python -m visio_core $spec $output --time-budget-seconds 90 --progress-jsonl $progress
python -B .\render-visio.py -SpecPath $spec -OutputPath $output -TimeBudgetSeconds 90 -ProgressJsonl $progress
```

`generate(spec, output, config=GenerationConfig(time_budget_seconds=90, progress_jsonl=progress))` 与 CLI 使用同一执行控制。Python 路径使用有限正数秒，缺省时应用候选版本的默认预算。进度输出必须使用可写目录中的新文件路径。旧 COM 后端继续使用既有时限，传入这两个新参数时会返回配置错误。

CLI 标准输出是一次终态 JSON。进度文件每行一个 UTF-8 事件，可作为运行反馈。最终以 `page_fit.search.execution` 和 `diagnostics` 判断停止原因，并检查 `status` 和产物。超时仍可能发布完整校验的候选，失败继续返回空 `artifacts`。完整 VSDX 生成、目标尺寸下的字号和原生 Visio 验证各自审阅。计划超时与 Ctrl+C 是协作停止，阻塞的系统调用可能带来超额，进程被强制终止时可能缺少最终回执。

默认 Python 总预算为 240 秒，搜索为收尾预留 5 秒。兼容 Geometry 也使用同一入口截止。已保存的计划文件和验证回执中，`execution.timingScope=PRE_COMMIT` 表示固定的发布前快照。API 和 CLI 返回 `CALL_TERMINAL`，包括发布及收尾后的实际耗时和超额。验证回执提交前收到 Ctrl+C 时撤销本次创建的产物，提交后保留成功状态和产物。进度流仍可能在取消点截断。

## 指定插图尺寸与复核一轮输出

在独立包的 `scripts` 目录执行。以下示例按 160 mm 宽等比例显示，检查 9 pt 正文与标签。按实际文档栏宽设置参数。

```powershell
python -m visio_core ..\examples\intent-architecture.json .\out\architecture-print.vsdx --target-width-mm 160 --min-font-pt 9
python -m visio_core.review compare .\first.json .\final.json --mapping .\requirements.json --output .\diff.json
python -m visio_core.review summarize --figure-id architecture --report .\out\architecture-print.validation.json --input ..\examples\intent-architecture.json --output .\summary.json
```

API 使用 `GenerationConfig(target_width_mm=160, min_font_pt=9)`。可选高度为 `--target-height-mm` 或 `target_height_mm`。只限宽或高时，用目标尺寸除以原页面同一维度。两者均有限定时取较小比例。普通流程采用 `intent` 且版面可调整时，工具根据整页阅读效果比较候选。用户要求固定主方向时填写 `layout.direction`，由工具选向时省略该字段。通过回执核对目标尺寸、最低有效字号及对应文字。显式 COM 兼容后端用于旧几何，由 Visio 动态排线。

`deliveryLayout` 包含每段文字的原始及有效字号、页面与组空间占用、稀疏硬框和重大草案变化。`placement.attempts` 记录 intent 候选，`placement.selection` 给出选中序号、比较优先级和搜索耗时。遇到低于目标字号、标签离邻线更近或草案大幅回退，检查具体 ID、失败原因和目标尺寸预览；需要重排时使用新输出名。

默认单画布，普通图按图形、文字和布线的最终范围加外围留白确定尺寸。只有用户明确授权时才设置 `page.splitPolicy="auto"`；用户指定张数时使用 `page.splitCount`（1～8）。指定 A4 纸向或展示尺寸仍按对应显式目标计算，单画布不自动拆页。用 `page_margin_in` 或 `--page-margin-in` 设置边距，默认每边 0.55 in。两份 JSON 回执的 `page_fit` 记录实际画布、缩放与理由，阅读状态另行检查。

已知视觉分组及其排列关系时，`layout.semantic` 可表达组内横排、纵排或折返、组间方向、区域等跨度和组框边界对齐。直接将该字段放入业务 JSON，仍使用 `python -m visio_core input.json output.vsdx --min-font-pt 8 --verify-delivery`；不需要坐标、旧图或实验脚本。字段约定见 [语义分组布局](references/diagram-format.md#语义分组布局)。工具自行管理标签修复及完整路线去重预算，并按输入和输出目标在输出目录的 `.visio-layout-search` 下保留账本和快照；同一目标失败后重试沿用原账本。未提供此字段时原有布局入口不变。

需要交付 PDF 时，在 Windows 上运行 `python -B scripts/export-pdf.py -Vsdx $drawing -Planned $plan -Output $pdf`，提供新的 PDF 输出路径和同次生成的 VSDX 与计划文件。PDF 导出结果与实际打印结果分别验收。

### 需求映射与证据摘要

CORE-06 的 `review summarize` 返回 `quality` 和 `artifactChain`。检查 `quality.disposition` 与各阶段回执。S0 表示语义、原生结构、端点、字体或硬锁失真；S1 表示排版、文字或指定展示尺寸的阻断；S2 表示需在预览中复核的警告。诊断标有对象、触发条件和证据。容量等输入拒绝记录失败原因，保留空的最终图引用。未执行原生或视觉审阅时，该阶段返回 `NOT_RUN`。运行摘要成功的退出码表示已生成摘要。

在试排前固定初始业务输入。每项原文要求保存稳定编号、原文依据、对应的节点／边／分组 ID、是否推断和审阅结论。映射文件采用 `{"requirements":[{"id":"R01","basis":"原文摘录","objects":["node-a","edge-ab"],"inferred":false,"conclusion":"…","evidence":"…"}],"assumptions":[],"arrowConvention":"…"}`。同一 ID 可覆盖多条要求；用显式边 ID 使重新排序前后可比。修订映射时同时向 compare 传入 `--previous-mapping`。坐标、几何和换行单列。业务差异或失效映射返回退出码 1，请核对每一处删改；输入错误返回 2。

summary 可加 `--before`、`--mapping`、`--native`、`--edits`、`--visual` 及 `--business`。每份可选回执均带生成报告中的 `identity.runId` 和 VSDX 的 `sourceSha256`。`validate-vsdx.py` 从相邻的生成报告读取运行标识。摘要读取并核验文件哈希；配套文件可与报告一同移动。编辑须记录实际动作和保存后重开结果。仅有打开／保存／重开回执时，移动状态为 NOT_RUN。视觉和业务意见标记 `reviewerType` 为 agent 或 human，分别附预览来源、哈希、目标尺寸、发现及处置，以及逐条业务结论。文件字段示例见本轮交付四图回执。技术检查与人工、Agent 审阅各自报告覆盖。

### 1.4.1 编辑与移动回执

从解压目录的 `scripts` 运行以下命令。示例中的 `host` 目录应包含同一运行的生成报告、输入、全部列有哈希的生成产物、编辑回执和编辑产物。

```powershell
python -m visio_core.review summarize --figure-id host --input .\host\final.input.json --report .\host\final.validation.json --edits .\host\edits.json --output .\host\summary.json
```

新回执用 `source`、`saved`、`preview` 定位原图、编辑副本和 PNG。相对路径以回执所在目录为基准。三者分别对应 `sourceSha256`、`savedSha256`、`previewSha256`。旧回执可通过生成报告和原图哈希关联源图。缺少编辑产物路径的旧回执，须依据原始 SHA-256 核对文件后，在审计副本中补齐路径。输出中的 `version` 是图纸生成版本，`reviewVersion` 是摘要程序版本。

对于移动，摘要用已绑定的场景、源图和编辑副本核对操作对象、位移及抽样端点。已执行的无连接对象移动，其端点跟随检查为 `NOT_APPLICABLE`。未执行移动时为 `NOT_RUN`。无效的 PASS 回执会使摘要命令以非零退出码结束，具体原因写入标准错误。

CORE-05 四图原生编辑采集脚本随包提供。将每图的 `final.vsdx`、`final.planned.json`、`final.validation.json` 复制到新的工作目录，再执行。wheel 安装后采集脚本在 `visio_core` 包中，原生检查器在安装前缀的 `share/visio-core` 中。

```powershell
python -B .\visio_core\verify_edits.py -Drawings .\work\drawings -Validator .\validate-vsdx.py
```

## Python 接口

```python
from visio_core import GenerationConfig, generate

request = {
    "schema": "visio.diagram/1.0",
    "layout": {"direction": "down"},
    "nodes": [
        {"id": "start", "kind": "terminator", "text": "开始"},
        {"id": "work", "kind": "box", "text": "处理请求", "fontSize": 12},
    ],
    "edges": [{"id": "begin", "from": "start", "to": "work"}],
}
result = generate(request, "out/request.vsdx", config=GenerationConfig())
if result["status"] == "GENERATED":
    print(result["artifacts"]["vsdx"])
else:
    print(result["diagnostics"])
```

`generate` 也接受 UTF-8 JSON 文件路径。架构图和带角色关系的流程图可以使用 `layout.mode: "intent"`。将分组、并列和顺序交给布局器，说明哪些关系参与主干排序。节点可另设 `detail`，将标题与职责作为同一形状的两种文字格式输出。输入可省略全部几何，工具会根据文字和布线求解。CLI 与 API 使用相同的[输入格式](references/diagram-format.md)。

## 产物与诊断

| 后缀 | 内容 |
| --- | --- |
| `.vsdx` | 原生形状、母版、连接点及胶合记录、显式容器成员关系 |
| `.svg` | 使用相同场景的几何预览，含解析后的换行和路径 |
| `.planned.json` | 页面、文字框、节点坐标、端口和逐条路线，可用于 Visio 检查 |
| `.validation.json` | 实际策略、产物路径和哈希、输入/场景/VSDX 检查以及诊断 |

CLI 在标准输出返回同样的 JSON。`GENERATED` 表示自动检查通过且已发布产物。`FAILED` 返回非零退出码、空产物字典和具体诊断。旧输入显式设置 `failurePolicy: "preserve"` 时，可在局部调整失败而原位置通过排线及检查后得到 `DEGRADED`。结果保留失败原因。文件采用新名称发布，成功报告在最后写入。

自动布局根据内容、形状及端口需求确定各节点框。默认排线联合比较可用端口、直连、短折线和外围通道。报告的 `routing` 记录采用的算法、转折、正交交叉和搜索用量。场景检查中的 `labelOwnership` 记录标签框到所属线和最近邻线的距离，供结合实际预览判断归属。空间不足时比较换行方案、受影响的层间距和同层间距。报告的 `placement.attempts` 记录布局候选和选择依据。

几何预览用于查看布局和排线。Visio 文字光栅化、导出背景和编辑后的布局可在真实预览中检查。生成报告的 `visioAcceptance` 默认为 `NOT_RUN`。

## 旧输入与真实 Visio 检查

无 `schema` 的旧 Geometry JSON 仍可用 `python -m visio_core` 生成，也可使用同目录的旧入口。显式容器使用 `parent`。旧成组排线、折排、固定路线和局部布局见 [旧格式](references/schema.md)。

```powershell
python .\render_native.py ..\assets\grouped-example.json .\out\compat.vsdx
python -B .\render-visio.py -SpecPath ..\assets\grouped-example.json -OutputPath .\out\compat-python.vsdx
```

`render-visio.py -Backend com` 保留旧视觉边界及 Visio 动态排线。它处理旧 Geometry JSON，预览由 Visio 导出。显式原生容器和新版输入使用默认 Python 后端。

```powershell
python -B .\validate-vsdx.py -Vsdx .\out\flowchart.vsdx -RoundTripPath .\out\flowchart.saved.vsdx -PreviewPath .\out\flowchart.visio.png -Report .\out\flowchart.visio-validation.json -MoveNode submit
```

验证脚本在 Visio 打开原件、保存新副本和重开副本后解析西文及东亚字体和字号。它也可导出 PNG，再在副本内移动代表节点并测量胶合。用 `-ExportDpi 144` 导出保留整个页面的固定物理比例 PNG。只需验证打开、保存和预览时可加 `-SkipMove`。几何和 COM 检查结果供人工验收。
