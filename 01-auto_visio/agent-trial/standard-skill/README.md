# Visio 制图工具 v1.1.0

> 本文件也是源码打包模板。`references/fonts.md`、`docs/` 和 `LICENSE` 在构建出的完整 Skill 目录中提供；请以构建包中的相对链接为准。

在 Windows x64 本地生成可编辑的标准 VSDX。默认单画布，只有用户明确授权才分页。安装时保留完整的 `visio-diagrams` 目录，可放在有空格和中文的路径下。产品及 Skill 版本为 1.1.0，内核 1.5.0rc16；本研发基线可从源码构建。[版本变化](CHANGELOG.md) · [Python 迁移记录](references/python-migration.md)

## 安装和首次制图

| 使用方式 | 安装方法 |
| --- | --- |
| WorkBuddy | 打开「专家·技能·连接器 → 技能 → 添加技能 → 上传技能」，选择 `visio-diagrams-v1.1.0-workbuddy.zip` 做本地导入。在「已安装」中启用并新建本地会话。此包附有市场格式所需的双语展示字段。[客户端操作](https://www.codebuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Skills-Market) |
| Codex | 将标准 ZIP 解压到项目的 `.agents/skills/`，确认下一层为 `visio-diagrams/SKILL.md`。在此项目打开新会话，查看技能列表或显式调用 `$visio-diagrams`。[技能发现目录](https://developers.openai.com/codex/skills) |
| DeepSeek Harness | 在启用 filesystem 技能提供器的配置中，把标准 ZIP 解压到项目的 `.dsh/skills/`，或用户 DSH 根目录的 `skills/`。配置了 `DSH_HOME` 时使用该根目录；关闭默认发现时使用已配置的技能目录。在新任务中核对技能名称。[提供器配置](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/skill/skill-filesystem/README.md) |
| 其他 Agent 或本机脚本 | 标准 ZIP 解压后，让支持 Agent Skills 的宿主加载整个目录，或直接运行下文的命令。宿主需要能访问本机文件、运行 Python；通过保留的脚本发现解释器时使用 PowerShell。 |

## 运行环境

| 功能 | 本机条件 |
| --- | --- |
| 普通图、自动拆图、正交排线、SVG 预览、离线包检查 | Windows x64、Windows GDI、能覆盖输入文字的字体（默认 Microsoft YaHei）、Python 3.11+ 标准库，以及本机合法安装或可读取的基本流程模具 `BASFLO_M.VSSX`（含 `On-page reference` 引脚母版）。 |
| 原生打开、移动、另存、重开和 PNG／PDF 导出；样式处理；Geometry 的显式 COM 后端 | 可用且已激活的 Microsoft Visio 桌面版、可交互 Windows 会话，以及所选 Python 环境中的 `pywin32`。 |
| 横向或纵向原生泳道（免坐标自动排版、自动拆图及兼容定位输入） | 普通制图和桌面条件，另需跨职能流程图模具 `XFUNC_M.VSSX` 与所选 Python 环境中的 `Pillow`。 |

```powershell
$scripts = (Resolve-Path -LiteralPath .\scripts).ProviderPath
. (Join-Path $scripts 'resolve-python.ps1')
$python = Resolve-VisioPython
if ($python.status -ne 'READY') { throw ($python | ConvertTo-Json -Depth 4) }
$run = Join-Path $scripts 'run.py'
$outputDir = 'C:\work\visio-output' # 改为本次实际输出目录
& $python.executable -E -B -X utf8 $run check core --output-dir $outputDir
```

从当前包根目录执行上述示例；实际使用时将 `$outputDir` 改为本次输出所在目录。首次使用及版本、环境或实际输出位置变化时检查；满足复用条件时沿用已有检查结果。桌面与泳道功能依赖声明见 `pyproject.toml` 的 `native` 可选项（`pywin32`、`Pillow`），缺项时在所选解释器中安装后对实际输出目录执行 `check swimlane`。字体与模具详情见 [字体与实际字形](references/fonts.md)。

## 使用和兼容接口

将 `$run` 设为当前包入口、`$skill` 设为宿主**实际加载的** Skill 文件，`$spec` 和 `$output` 设为本次业务输入和新 VSDX 的绝对路径。普通图和免坐标逻辑泳道分别使用：

已知分组及空间组织时，可使用 `layout.semantic` 表达组内排列、组间关系、部分区域等跨度与组框边界对齐；约束适用条件和字段见[输入格式](references/input-format.md#语义分组布局)。无法满足硬约束时应保留失败诊断。

```powershell
& $python.executable -E -B -X utf8 $run guarded --skill-file $skill core $spec $output
& $python.executable -E -B -X utf8 $run guarded --skill-file $skill swimlane $spec $output
```

定位双输入泳道把 `$spec` 设为定位流程 JSON、`$lanes` 设为泳道定义 JSON，顺序为流程、泳道定义、输出：

```powershell
& $python.executable -E -B -X utf8 $run guarded --skill-file $skill swimlane $spec $lanes $output
```

`guarded` 已做版本检查；需要单独诊断版本组合时才使用 `doctor`，`check` 负责实际环境。若返回 `BLOCKED`、`UNKNOWN` 或 `INCOMPATIBLE`，应按回执处理具体原因，不能自动切换旧入口继续同一项被阻断的生成。仅找到安装目录的 `SKILL.md` 不能证明宿主加载身份。`guarded.status=EXECUTED` 只表示子流程执行过；生成状态、产物及交付结论查看 `receipt`、退出码、最终质量门禁和必要预览。详见 [版本治理](docs/TOOL-VERSION-COMPATIBILITY.md) 和 [执行契约](docs/EXECUTION-CONTRACT.md)。

原有 `run.py core`、`run.py swimlane`、`python -m visio_core`、`render_native.py`、`render-visio.py`、`render-swimlane.py` 及其参数继续用于兼容调用，不自动执行版本守卫。Python API 为 `from visio_core import generate, GenerationConfig`。输入图式、跨图引脚母版、免坐标泳道字段及自动拆图约定见 [输入格式](references/input-format.md)。

### 运行进度和重试

`guarded` 允许后调用原有 `core` 或 `swimlane` 工作流，它们默认启用目录级会话账本 `.visio-session.json`：

- **硬配额上限**：15 分钟活跃时间窗内，同一输出目录最多允许 **4 次重排生成调用**，**单次上限 90 秒**，**整轮累计上限 240 秒**。`run.py check` 与 `run.py inspect` 不计入配额；快速输入语法报错最多容忍 2 次。
- 正式入口对最终 VSDX 执行版本化的五组门禁，并调用桌面验证。仅 `gate_status=PASS` 的本次终稿可返回 `DELIVER`。当场接受后，同一目录、同一请求的后续生成会提前停止。配额锁定仍可返回候选路径；复查单图使用 `run.py gate 原始输入.json 终稿.vsdx`，保留原有 `--min-font-pt`、`--target-width-mm`、`--target-height-mm`，定位泳道可加 `--lanes 定义.json`。复查失败或缺少证据时查看 `defects` 中的检查项与位置。

```powershell
$progress = [IO.Path]::ChangeExtension($output, '.progress.jsonl')
& $python.executable -E -B -X utf8 $run guarded --skill-file $skill core $spec $output --time-budget-seconds 90 --progress-jsonl $progress
& $python.executable -E -B -X utf8 $run inspect --report ([IO.Path]::ChangeExtension($output, '.validation.json')) --ids P1,e08
```

### 自动拆图与纸张策略

默认和明确单页请求均使用单画布，不执行自动分页预判；普通图的自然画布按已布线路径、图形和外围留白确定。使用 `page.splitPolicy: "single_sheet"` 可显式要求单页；普通图 CLI 也可使用 `--single-sheet`。

用户明确允许自动分页时才设置 `page.splitPolicy: "auto"`；指定页数使用 `page.splitCount: N`（整数 1～8，N=1 为单画布）。自动分页沿用原有 A4 可行性与分图流程，跨页边以配对引脚连接。不能满足指定数量、固定约束或质量要求时返回失败，不自行换页数。固定页面与显式展示目标仍按用户提供的约束处理。

## 桌面验证

部分泳道调用条件下存在字号诊断异常；无向连接表达尚不完善。高密度架构图可能出现布局、布线或标签问题，部分复杂指定布局约束不能完整表达或求解。技术门禁通过不能替代业务和人工视觉验收。

将变量设为实际单页或各分图文件路径，验证器读取对应 `.planned.json`，移动代表节点并核对端点胶合，另存、重开并导出 PNG；需要 PDF 时调用 `export-pdf.py`：

```powershell
& $python.executable -E -B -X utf8 (Join-Path $scripts 'validate-vsdx.py') -Vsdx $output -Report $report -PreviewPath $png -RoundTripPath $copy -MoveNode $nodeId
& $python.executable -E -B -X utf8 (Join-Path $scripts 'export-pdf.py') -Vsdx $output -Planned $planned -Output $pdf
```

已有样式后处理可单独使用 `scripts/style-workflow.py`，结合 `scripts/review-style.py` 审查。支持审阅和差异比较的 `python -m visio_core.review` 保留原接口。

项目原创代码采用 [MIT 许可证](LICENSE)。[版本变化](CHANGELOG.md)
