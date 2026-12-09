# 质量验证契约

## 真实状态与最终门禁

`GENERATED` 说明生成阶段完成，不等于最终交付通过。当前最终门禁版本为 `visio.delivery-gate/1.1`，包括 G1 业务对象和关系、G2 几何与净距、G3 字体和可读性、G4 连接及线路、G5 文件结构和桌面可编辑性。每组及整图实际只有 `PASS`、`FAIL`、`UNKNOWN`：任何 FAIL 得到 FAIL；没有 FAIL 但有 UNKNOWN 得到 UNKNOWN；只有各组均 PASS 才 `deliverable=true`。详细规则见 `visio_core/delivery_gate.py:RULES` 和 `delivery_review.py`。门禁未给出的结果不能自行补成 PASS。

下表的 WARNING 是本契约对已有诊断/建议的解释，不声称最终门禁存在 `WARNING` 状态。原有 `checks.scene.visualSpacing`、`workflowAlignment`、`page_fit.readability_status` 等字段有各自状态语义；保留原值。严重绕行等可作为 `deliveryGate.advisories`，但不能覆盖实际 `FAIL` 或 `UNKNOWN`。任何缺失、过期、不可复核的证据均为 UNKNOWN，不等于通过。

| 检查 | 对象及输入 | 现有输出字段 | PASS 条件 | WARNING 条件 | FAIL 条件 | 允许局部修复与复验 |
| --- | --- | --- | --- | --- | --- | --- |
| 输入 | 原始 JSON、配置、节点/边 ID、字段及约束；泳道另有泳道和成员 | `checks.input.status/schema`；失败时 `diagnostics[].code/message/path/details` | 对当前入口的格式、引用、约束校验通过 | 限定兼容路径或非阻断诊断；不能把缺失信息记为通过 | 如不支持的 Schema、未知字段、无效引用或冲突约束 | 可在不改变用户语义的情况下局部修正输入；随后重新生成并执行受影响的全部检查及最终门禁 |
| 布局 | 输入拓扑、分组、节点尺寸、页面及排版结果 `.planned.json` | `strategy`、`layout`、`checks.workflowAlignment`、`diagnostics`、`deliveryGate.groups.G1/G2` | 原始对象及分组保留，合法布局和强约束满足 | 非阻断的 `workflowAlignment=WARNING` 或布局降级信息，须阅读具体诊断 | 排序环、硬约束冲突、丢失对象/分组或最终门禁失败 | 可在授权内调整非硬布局；一旦版面或文件变更，重新检查输入、布局、路由、文字、结构与原生门禁 |
| 几何约束 | 已排版场景、页面、容器、间距、形状和线 | `checks.scene`、`deliveryGate.groups.G2`、`defects` | 页界、包含、重叠及规定净距均满足适用规则 | 现有非阻断视觉间距诊断或其他建议；不可覆盖 G2 FAIL | 实际超界、重叠、违反硬几何或净距要求 | 可局部改动非锁定几何；修改后完整重新路由并执行最终文件全门禁 |
| 连接关系 | 原始 `edges`、计划路径、VSDX `Connects`、原生移动读数 | `checks.scene`、`routing`、`deliveryGate.groups.G1/G4`、`defects`、`advisories` | 业务边及方向一致、端点正确胶合、正交路径和所需跳线/轨道规则满足 | 实际 `advisories` 所列绕行等非阻断项；交叉本身不等于失败，但需相应原生证据 | 错边/缺边/错端点、未胶合、禁止穿越、非法重合或其他门禁缺陷 | 可局部改路或端口，但须保留用户硬约束；重新检查全部关系、几何、文字和原生 G1–G5 |
| 文本可读性 | 原文、字体测量、目标展示尺寸、布局和 Visio 原生排字 | `page_fit`、`deliveryLayout`、`checks`、`deliveryGate.groups.G3` | 字体、内容、换行、实际框内排字及目标有效字号满足要求 | 实际回执的非阻断阅读诊断或 `BELOW_TARGET`；不能将未达用户要求视为合格 | 字符缺失/改变、裁切或违反适用的最低字号等门禁 | 在用户约束内局部调整文本框或布局；重新测量并执行完整门禁，不降低字号门槛 |
| VSDX 结构 | 最终 VSDX ZIP/XML、计划场景和实际文件哈希 | `checks.vsdx`/`structure`、`hashes`、`deliveryGate.groups.G5`、`sha256` | 包、关系、形状及几何检查通过，文件与证据一致 | 非阻断格式或附加检查提示；无明确告警字段时不得虚构 | ZIP/关系损坏、形状或几何不一致、已确认文件缺陷 | 对生成输入或允许的图元局部修复后重新输出；对最终新文件重做结构与全门禁 |
| 原生 Visio | 与最终文件哈希匹配的桌面打开、保存、重开、可编辑移动和连接读数 | 普通图的 `deliveryGate.nativeEvidence` 和 `visioAcceptance`；泳道回执的顶层 `native`；另看 G5.2、文件哈希及阶段信息 | 实际桌面 Visio 打开、保存、重开、移动并保存重开，相关连接仍胶合，字体等适用检查通过 | 环境待确认/非阻断视觉建议保留原值；桌面缺证属于 UNKNOWN | 有确凿的原生图纸不匹配、编辑或胶合失败 | 可在授权内修正实际图纸或输入；文件一旦改变，旧哈希证据失效，必须对新文件重做 G1–G5 和原生验证 |

局部修复并不意味着工具具有局部修复 API；可用操作以现有生成器和桌面 Visio 为准。对于分页，逐图复验并核对跨页引脚及业务关系，按 `delivery_review.split_review` 汇总。只打开文件、仅通过 XML 检查、使用旧文件的截图、或从进程退出码推断，都不能取代原生证据。视觉审阅、人工评分及不同宿主中新会话加载的结果也须单独记录。
