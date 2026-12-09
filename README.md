# Visio 技术方案制图 / visio-diagrams

## v1.1.0 · 第二研发基线

visio-diagrams 将自然语言制图需求交给 AI Agent 整理为结构化输入，在 Windows 本地生成可在 Microsoft Visio 中编辑的原生 VSDX。图中的形状、文字和连接线可继续编辑；生成结果仍需根据原始需求和目标展示尺寸检查。

当前源码的产品与 Skill 版本为 **1.1.0**，布局内核为 **1.5.0rc16**。本版本已在多种 Agent 环境中开展制图兼容性测试；不同宿主的执行效率、异常恢复能力和输出质量仍有差异。此处提供研发基线源码，不代表已发布新的 GitHub Release 安装资产。

## 支持的图与能力

- 业务流程图、关系图、分组系统架构图，以及使用通用形状表达的网络拓扑图。
- 横向和纵向原生泳道图，支持逻辑泳道输入和既有定位输入。
- 根据节点、关系与布局意图进行自动布局；可表达分组内排列、组间相对位置、部分区域等跨度和边界对齐约束。复杂约束不保证都能求解。
- 自动正交布线、标签布置、页面与文字可读性诊断，以及 G1–G5 交付质量检查。原生 Visio 检查、业务核对和人工视觉评价分别结算。
- 默认使用单画布；仅在用户明确授权时分页，跨页关系使用配对引脚。

## 安装条件

需要 Windows x64、Python 3.11 或更新版本、能够覆盖图中文字的字体，以及本机可读取的 Visio 基本流程图模具 `BASFLO_M.VSSX`。桌面打开、编辑、保存、重开与导出验证需要可用的 Microsoft Visio 和 `pywin32`；原生泳道还需要 `Pillow` 和跨职能流程图模具 `XFUNC_M.VSSX`。模具、字体和 Visio 不随源码分发。完整说明见 [Skill 安装与使用](01-auto_visio/agent-trial/standard-skill/README.md)。

根目录包含与本源码构建对应的标准 Skill。可将整个仓库放入支持 Agent Skills 的宿主发现目录，在新会话中调用 `visio-diagrams`；也可按宿主要求安装下述构建包。WorkBuddy 使用单独构建的 WorkBuddy 包。

## 构建和使用

在仓库根目录运行；输出目录应是新的空目录：

```powershell
python -B 01-auto_visio/agent-trial/package_skill.py build/v1.1.0
```

命令生成标准 Skill、WorkBuddy 和源码 ZIP 及 SHA-256 清单。将标准包完整解压到所用 Agent 的技能目录，或将 WorkBuddy 包导入其技能界面。安装后保留完整目录，并在新会话中让宿主加载 `SKILL.md`。

也可以从本仓库根目录直接检查环境并运行普通图示例：

```powershell
$skill = (Resolve-Path .\SKILL.md).Path
$run = (Resolve-Path .\scripts\run.py).Path
$spec = (Resolve-Path .\01-auto_visio\visio-diagrams\examples\intent-flow.json).Path
$outDir = Join-Path $env:TEMP ('visio-example-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $outDir | Out-Null
python -B -X utf8 $run check core --output-dir $outDir
python -B -X utf8 $run guarded --skill-file $skill core $spec (Join-Path $outDir 'flow.vsdx')
```

应先确认环境检查结果，再根据实际回执判断生成和交付状态。泳道使用 `guarded --skill-file <SKILL.md> swimlane ...`；结构、语义布局字段和分页授权见 [输入格式](references/input-format.md)。受保护入口的 `EXECUTED` 仅表示执行过子流程，并不等于图纸通过验收。

## 自动化测试

安装现有测试工具 `pytest` 后，可在仓库根目录以 UTF-8 模式运行源码与 Skill 回归：

```powershell
python -B -X utf8 -m pytest -q 01-auto_visio/visio-diagrams/scripts 01-auto_visio/agent-trial/tests
```

历史 v1.0.1 安装器测试需要旧版 `1.5.0rc6` 独立内核 ZIP 及其配套清单；若当前 Git 历史不含该旧版源码，可将环境变量 `VISIO_LEGACY_CORE_ZIP` 指向已有的历史 ZIP。没有该夹具时应单独记录历史测试未完成，不能据此推断当前生成通过或失败。依赖 Visio、模具或其他环境的测试可能按实际条件跳过。

## 当前边界

- 部分泳道图调用条件下存在字号诊断异常。
- 无向连接的原生表达尚不完善；网络物理链路可能带有箭头，应对照业务要求核验。
- 高密度架构图仍可能出现空间组织、布线或标签归属问题；部分复杂指定布局约束尚无法完整表达或求解。
- 技术门禁通过不能替代业务核对、实际 Visio 编辑和人工视觉审查。未执行或证据不足的检查不能视为通过。

更多使用细节见 [SKILL.md](SKILL.md)、[能力矩阵](docs/TOOL-CAPABILITY-MATRIX.md)、[版本兼容说明](docs/TOOL-VERSION-COMPATIBILITY.md)和 [更新记录](CHANGELOG.md)。项目代码采用 [MIT 许可证](LICENSE)。历史 v1.0.1 安装包仍可从 [GitHub Release](https://github.com/Hoshivela/visio-diagrams/releases/tag/v1.0.1) 获取，与本研发基线不是同一构建。

## English

visio-diagrams turns structured requirements prepared by an AI agent into editable native Visio VSDX diagrams on Windows. It supports flowcharts, grouped architecture diagrams, relationship diagrams and horizontal or vertical swimlanes. Layout constraints, orthogonal routing and automated checks have bounded coverage; dense diagrams, undirected network links and some swimlane inputs still require particular care. See the Chinese instructions above for prerequisites, building, use and current limitations.
