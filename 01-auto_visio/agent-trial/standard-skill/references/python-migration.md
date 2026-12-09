# Python 脚本迁移 · v1.0.9 候选

本文保留 v1.0.9 迁移阶段的范围、运行方式和当时的验证记录；当前版本状态以 README 与 CHANGELOG 为准。后续 v1.0.10 已修复本文当时列为待办的菱形轮廓净距漏报问题。

本迁移记录产生时的内核为 `1.5.0rc13`；当前发行候选版本见包根目录的 `README.md`，不能将此历史版本当作当前运行内核。用户指定保留解释器发现脚本，其余当时提供的 PowerShell 源文件均已迁移。绘图输入、核心生成 API、几何与页面策略的迁移范围以本记录为准。

## 入口对应

| 原入口 | 本候选入口 | 用途 |
| --- | --- | --- |
| `resolve-python.ps1` | 保留 | 发现 Python 3.11+，返回所选解释器的真实路径 |
| `run.ps1` | `run.py` | 分派 `check`、`core`、`swimlane` |
| `render-visio.ps1` | `render-visio.py` | 兼容原参数名的绘图入口 |
| `validate-vsdx.ps1` | `validate-vsdx.py` | 真实打开、字体、胶合、移动、另存、重开及 PNG |
| `export-pdf.ps1` | `export-pdf.py` | 按计划导出 PDF，保留超大页的整页等比缩放 |
| `finalize-swimlane.ps1` | `finalize-swimlane.py` | 登记原生泳道列表与成员，复核后导出预览 |
| `style-workflow.ps1` | `style-workflow.py` | 便笺折角、结束双圆、圆角及保色选项 |
| `visio_core/compat_com.ps1` | `visio_core/compat_com.py` | 旧 Geometry 的显式 COM 后端 |
| `visio_core/verify_edits.ps1` | `visio_core/verify_edits.py` | 源码包中的原生编辑采集驱动 |
| `tools/verify_native.ps1` | `tools/verify_native.py` | 源码包中的原生批量复验驱动 |

原 `.ps1` 业务入口已移除，调用方需改为所选 Python 加对应 `.py` 文件。原脚本中公开使用的 `-Vsdx`、`-SpecPath`、`-OutputPath` 等参数别名保留；新增长选项可用各入口 `--help` 查询。`run.py` 继续支持 `check/core/swimlane` 动作及后续参数透传。

## 运行方式与依赖

在新解压的 `visio-diagrams` 根目录打开 PowerShell：

```powershell
$scripts = (Resolve-Path -LiteralPath .\scripts).ProviderPath
. (Join-Path $scripts 'resolve-python.ps1')
$python = Resolve-VisioPython
if ($python.status -ne 'READY') { throw ($python | ConvertTo-Json -Depth 4) }
$run = Join-Path $scripts 'run.py'
& $python.executable -E -B -X utf8 $run check core
```

所选解释器必须为正常启用 `site` 的 Python 环境。核心生成仍只依赖标准库；需要桌面操作时安装 `pywin32`，需要泳道像素检查时另安装 `Pillow`。安装到发现出的同一个解释器，避免“另一个 Python 已安装、实际调用仍缺包”：

```powershell
& $python.executable -m pip install pywin32 Pillow
& $python.executable -E -B -X utf8 $run check desktop
& $python.executable -E -B -X utf8 $run check swimlane
```

这些命令预期返回 `READY`，否则按具体缺项修复后重跑。运行脚本本身不会安装包或启动软件安装器。直接调用原生 `.py` 入口时不要使用 `-S` 或 `-s`。`run.py` 在内部隔离核心生成进程，原生子进程会使用同一个解释器并加载其已安装依赖。所有子进程通过参数列表传参，可处理包含空格和中文的路径。

`pywin32` 负责访问 Windows COM，即 Visio 对外提供的桌面自动化接口。它没有替代 Visio；Windows GDI、字体、Visio 授权、桌面会话和模具条件仍适用。

## 原生行为与安全发布

各原生功能共用 `visio_core.desktop`：新建独立的 Visio 实例，配对初始化和清理 COM 线程；传入已有实例时只借用，交由调用者关闭。原生调用使用 Visio 类型信息处理坐标等输出参数，依赖只在需要桌面功能时加载。

验收器保留打开、另存后、重开三个阶段，逐文档解析实际字体 ID，核对文字、字号、几何、泳道关系、胶合对象及节点移动后的实际端点位移。PNG 导出结束后恢复原导出设置。回执继续绑定图纸、计划、预览或保存副本的哈希。

PDF 保留原 A4 导出和超大画布分支：先输出包含整张绘图页的 EMF，再按计划比例放进 A4 纸面，导出单页 PDF。泳道继续对实际 PNG 采样，检查道底色和表头没有被业务图形遮住。输出拒绝覆盖已有文件；事务发布失败时撤销本次创建的产物。

## 本轮验证边界

本轮交付的离线测试覆盖迁移接口、错误处理、COM 实例所有权、导出设置恢复、字体和端点检查、PDF 比例、泳道像素、文件哈希与发布回滚。COM 测试替身只证明相应 Python 分支按约定工作。

当前执行环境不是 Windows，未启动真实 Visio。本版本的桌面打开、绘图、移动、另存重开、PNG／PDF 和两向泳道均为 `NOT_RUN`；旧版本原生 `PASS` 不能沿用。本候选没有修改此前独立审查记录的局部留白诊断问题，仍属另项待办。

## Windows 独立包复验

源码包提供 `01-auto_visio/agent-trial/tests/verify_python_migration.py`。它解压指定的新技能包，使用当前解释器和少量固定输入，运行核心、旧 COM、原生验收、样式、两类 PDF 和横纵泳道；保存命令、标准输出、错误输出、回执及文件哈希。请使用新的结果目录。

在源码根目录，将两个路径改为实际的技能 ZIP 和一个尚不存在的结果目录：

```powershell
& $python.executable -E -B -X utf8 .\01-auto_visio\agent-trial\tests\verify_python_migration.py --bundle 'C:\交付\visio-diagrams-v1.0.9-skill.zip' --output 'C:\验收\visio-python-migration'
```

预期退出码为 0，最终报告各项为 `PASS`，并产生可打开的 VSDX、PNG 和 PDF。非 Windows 返回 `BLOCKED`；无法完成检查时返回非零，保留诊断。还需在 Visio 中抽查图形可编辑性、终稿阅读效果以及真实打印结果。按需运行同源码包中的 `verify_skill_environment.py`，复验保留的 PowerShell 解释器发现逻辑；该脚本的 `--help` 列出所需路径。

## 重建

在解压后的源码根目录运行：

```powershell
& $python.executable -B .\01-auto_visio\agent-trial\package_skill.py .\rebuilt-release
```

输出标准 Skill、WorkBuddy 和源码三个 ZIP，以及 SHA-256 清单。使用一个新的目标目录可避免覆盖旧包。`package_trial.py` 是早期安装器的历史源码，不参与当前候选构建；本次提供的源包不包含它依赖的早期安装器资产。
