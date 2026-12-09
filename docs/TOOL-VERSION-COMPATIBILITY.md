# 工具版本与兼容性治理

## 组件及来源

| 组件 | 当前可追溯的实际版本 | 来源和限定 |
| --- | --- | --- |
| 产品/标准与 WorkBuddy Skill 包 | `1.1.0` 研发基线 | `agent-trial/package_skill.py:VERSION`、标准 `SKILL.md` 的 `metadata.version`；不是内核号，也不代表已发布对应的安装资产 |
| 内核及 CLI | `1.5.0rc16` | `visio_core/service.py:VERSION`、`pyproject.toml`；CLI 没有独立版本，`visio-core --version` 返回内核版本 |
| 普通输入 Schema | `visio.diagram/1.0` | `visio_core/contracts.py:SCHEMA`；逻辑泳道是入口处理的扩展，不是新的独立已发布 Schema 版本 |
| 交付门禁格式 | `visio.delivery-gate/1.1` | `visio_core/delivery_gate.py:VERSION`，与输入 Schema 和软件版本不同 |
| Python 和依赖 | Python `>=3.11`；内核 `dependencies=[]`；Windows 原生扩展 `pywin32`、`Pillow` 未锁定具体版本 | `pyproject.toml`；实际安装版本由本机 doctor 的 `environment.optional_dependencies` 读取元数据，不能将安装元数据当作 Visio 可用的证据 |
| 旧 Skill 及旧后端 | 核心 Skill `1.5.0rc6`；另一发行包的 Skill 为 `1.5.0rc6-agent-trial.10`，内核 `1.5.0rc6` | 历史版本与当前构建分开识别；不能把后者的完整版本简写为已安装文件的版本 |

版本相等不保证字节相等。当前构建包包含 `release-manifest.json`，记录产品号、内核号、运行时文件的 SHA-256 及两个受支持 Skill 文本的 SHA-256。该清单用于检查意外混装和区分构建，**不是签名或真实性证明**；与旧发行包混装或原地修改代码时不应自动视为同一包。历史包保留其原有版本与清单，不回写为新版本。

## 兼容矩阵

| Tool | Kernel | 实际检查的 Skill | Schema/路径 | 状态和条件 |
| --- | --- | --- | --- | --- |
| 当前构建 `1.1.0` | `1.5.0rc16` | 同一构建的标准或 WorkBuddy `1.1.0`，文件指纹在清单内 | `visio.diagram/1.0` | `COMPATIBLE`：版本和文件组合匹配；仍须实际环境、输入和质量检查 |
| 同上 | 同上 | 同上 | 经识别的 Legacy Geometry | `COMPATIBLE_WITH_WARNING`：保留兼容生成；旧路径的行为与新布线路径不同 |
| 同上 | 同上 | 同上 | 含逻辑泳道字段的 JSON 选用 `core` | `INCOMPATIBLE`：这类输入必须交给 `swimlane` 入口 |
| 同上 | 同上 | 已识别的 `1.5.0rc6` 或 `1.5.0rc6-agent-trial.10` | 免坐标逻辑泳道 | `INCOMPATIBLE`：rc6 Skill 的泳道约定为定位双文件，不具备后来的免坐标调用契约；加载匹配 Skill 后重新规划该路径 |
| 同上 | 同上 | 以上旧 Skill | 其他路径 | `UNKNOWN`：不能仅由旧版本号推断跨版本所有能力或既有路径必然失败；先核验实际组合。原旧入口仍可用 |
| 同上 | 同上 | 未知、缺失、指纹不匹配或没有可追溯的清单 | 任意 | `UNKNOWN`，不自动升级为兼容；采用完整匹配包并核验宿主实际加载文件 |
| 同上 | 同上 | 同上 | 明确的其他 `schema` | `INCOMPATIBLE`；不得继续依赖该格式生成，按语义转换或使用真正支持它的工具 |
| 任意 | 运行时/元数据/清单内核不一致，或清单记录的运行文件不匹配 | 任意 | 任意 | `INCOMPATIBLE`；恢复完整一致的包 |

状态聚合优先级：`INCOMPATIBLE` > `UNKNOWN` > `COMPATIBLE_WITH_WARNING` > `COMPATIBLE`。其中 `UNKNOWN` 不是兼容。版本匹配不意味着版面合格、Visio 可用或业务语义正确。

## 如何检查

在解压后的 Skill 中，先把 `$run` 指向当前包的 `scripts/run.py`、`$skill` 指向**宿主实际加载的** `SKILL.md`，`$spec` 指向实际输入 JSON，`$output` 指向本次新输出。已有可靠解释器路径时可直接调用该解释器。普通图正常生成使用：

```powershell
& $python.executable -E -B -X utf8 $run guarded --skill-file $skill core $spec $output
```

逻辑泳道将 `core` 改为 `swimlane`；定位双输入按 `$spec`（流程）、`$lanes`（泳道定义）、`$output` 顺序传入。`guarded` 已包含版本检查，不必在常规流程重复运行 `doctor`。需要单独诊断时使用 `& $python.executable -E -B -X utf8 $run doctor --skill-file $skill --workflow core --input $spec`，泳道选择 `swimlane`。兼容或带警告时 doctor 退出码为 0，其余为 2。`guarded` 在 `UNKNOWN`/`INCOMPATIBLE` 时输出 `BLOCKED` 并退出 2；按回执处理具体原因，不能自动换用旧入口继续同一项被阻断的生成。`status=EXECUTED` 仅表示子进程已执行；实际生成及交付结果读取 `receipt`、退出码和质量门禁。`--schema visio.diagram/1.0` 可用于没有输入文件的版本查询，但不能验证文件内容；`guarded` 必须读取实际输入。

如不传 `--skill-file`，`run.py` 只能检查其安装目录里的 `SKILL.md`，结果标注 `skill_source.origin=installed_file`；由于无法观察宿主实际加载内容，整体状态为 `UNKNOWN`。不能据此声称远端或其他宿主当前加载了该文件。直接运行 `python -m visio_core doctor` 时必须传所需的 Skill 路径；普通源码树或旧包缺少新清单，结果为 `UNKNOWN`。旧 `core`、`swimlane` 和 API 不因本次改造改变行为，它们不自动经过新保护；Agent 应使用受保护入口，而不能宣称全部旧调用已被强制拦截。

doctor 检查 Schema 标识，不是完整业务输入验证；没有 `schema` 时仅在既有 Geometry 校验通过后才标记 `legacy-geometry`。`environment.readiness=NOT_CHECKED`：首次使用及版本、环境或实际输出位置变化时，对实际输出目录运行 `run.py check core|desktop|swimlane --output-dir <目录>`，必要时请求对应原生导出探针；满足复用条件时沿用已有检查。依赖版本是元数据探测，缺失/不可读统一为 `UNKNOWN`，不能证明依赖已可导入或 Visio 可启动。
