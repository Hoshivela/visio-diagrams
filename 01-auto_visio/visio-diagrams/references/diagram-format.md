# Visio Core 输入约定

## 图形描述

UTF-8 JSON 对象使用 `"schema": "visio.diagram/1.0"`、`nodes` 和 `edges`。节点 ID 和关系 ID 是无空白、唯一的字符串，关系 ID 缺省时按输入次序分配。单位为英寸，页面左上为原点，y 向下。`fontSize` 单位为 pt。

| 对象 | 字段 |
| --- | --- |
| `page` | 可省略。`title`、`titleFontSize`（默认 16）、`colorFill`（默认 true）、`width`、`height`。省略的页面尺寸由场景推导，给出尺寸即为固定上限。 |
| `nodes[]` | `id`、`text`（默认空）、`kind`（默认 `box`，也支持 `diamond`、`terminator`、`ellipse`、`text`、`container`）。`fontSize` 默认 11。`fill` 为 `#RRGGBB`，可指定 `bold`、`dashed`。`master` 支持 `Process`、`Decision` 或 `Start/End`。 |
| 容器 | 成员节点以 `parent` 引用容器 ID，容器本身也可有 `parent`。每个容器至少一个直接成员。`padding`（默认 .25）与 `headerHeight` 可指定。默认标题带高度按标题文字测量，容器范围由直接成员从内向外推导。 |
| `edges[]` | `from`、`to` 引用可连接的节点。`id`、`text`、`fontSize`（默认 10）、`dashed` 可选。箭头从 `from` 指向 `to`。Python 后端的 `intent` 和 `positioned` 支持可选的 `lineColor`（`#RRGGBB`，默认 `#404040`）。 |

`lineColor` 同时设置 VSDX 和 SVG 的连线及箭头颜色，可与 `dashed: true` 搭配。标签文字沿用默认颜色。意图图中的返回关系仍需按业务设置 `role: "feedback"`。

`checks.scene.visualSpacing` 按最终输出比例记录连线与节点边框的可见净距、出发转弯和末端箭头的直线余量。可见净距目标为 1.5 mm，目标端最后直段采用 0.16 in 的保守箭头包围长度并预留 0.5 mm，SVG 箭头绘制长度仍为 0.12 in。视觉留白可以记为 `WARN`，几何合法性单独报告。固定路线保留作者给出的顶点，约束及实测不足仍写入检查结果。
| 两端约束 | `fromPort` 和 `toPort` 可选 `left`、`right`、`top` 或 `bottom`。指定的侧边固定，缺省侧边参与排线比较。椭圆、菱形、开始/结束使用轴端。共享矩形边的分数端口由排线计算。 |
| `layout` | `mode` 默认 `auto`，也可指定 `intent` 或 `positioned`。可用 `direction` 明确指定 `down` 或 `right`。普通流程采用 `intent` 且由工具选择阅读方向时省略该字段。原有自动分层模式缺省方向为 `down`。`strategy` 默认 `auto`，原有模式也可指定表中的策略名称。 |

自动布局节点可提供 `layer`（0 到 39 的整数，固定拓扑层，后继层须大于前驱层）。同层先按输入顺序排列。自动布局可在受影响层内比较另一顺序，以减少穿插或给标签留出空间。`size: {"width": 2.2, "height": 0.8}` 为固定宽高。

定位布局为每个非容器节点提供 `position: {"x": 1, "y": 2}`，可选固定 `size`。关系的正交 `route: [[x1,y1],[x2,y2],...]` 需要给出两个端口，首尾必须位于对应侧边中点。固定框 `label: {"x": 3, "y": 2, "w": 1.2, "h": 0.4}` 只适用于有文字的定位关系。排线预留已指定的路线和标签框。

`.planned.json` 记录实际页面尺寸、节点框、端口、折线路径、标签矩形和换行。发生换行时保留源文字，字号沿用输入。离线文字容量使用所选 Windows 字体测量。

## 策略

默认使用一个自然画布，普通图按照最终图形、标签和路线加外围留白确定尺寸，不做 A4 容量预判。用户明确允许自动分页时设置 `page.splitPolicy="auto"`；指定页数时设置 `page.splitCount` 为 1～8。明确单页可设置 `single_sheet`。只有授权分页才可能生成多个文件。固定页面和展示目标按显式约束处理；阅读状态与生成状态分别报告。

### 意图模式

用 `layout.mode = "intent"` 提交业务约束与排布意图。CLI 和 Python 都读取下列字段。

#### 语义分组布局

可选的 `layout.semantic` 用于调用方已明确的分组布局。每个节点必须恰好属于 `layout.groups` 中一个视觉分组，`readingOrder` 列出所有组；`groupLayouts` 为每组声明 `group`、`arrangement`（`horizontal_row`、`vertical_column` 或 `folded_chain`）和成员 `sequence`。横排／纵排可指定 `direction`；折返链用 `foldSteps` 逐段指定 `left`、`right`、`up` 或 `down`，相邻成员应有相应的有向主关系。

`relations` 按 `first`、`second` 和 `relation` 声明 `left_of`、`right_of`、`above` 或 `below`。`regions` 用 `id` 和 `groups` 表示参与测量的组集合，同一组可参与多个区域；`equalExtents` 用 `axis`（`x` 或 `y`）及 `regions` 声明区域等宽或等高。`alignments` 用 `first`、`second` 和同一 `edge`（`left`、`right`、`top` 或 `bottom`）声明组框边界对齐。等跨度采用 1% 相对容差，边界对齐采用 0.0254 mm；若布局不能满足这些要求，生成不会将其作为通过。尺寸、间距、端口、路线、标签和画布由引擎决定。

```json
{
  "readingOrder": ["left", "upper", "lower"],
  "groupLayouts": [
    {"group":"left", "arrangement":"vertical_column", "direction":"down", "sequence":["a","b"]},
    {"group":"upper", "arrangement":"horizontal_row", "direction":"right", "sequence":["c","d"]},
    {"group":"lower", "arrangement":"horizontal_row", "direction":"right", "sequence":["e","f"]}
  ],
  "relations": [
    {"first":"left","second":"upper","relation":"left_of"},
    {"first":"left","second":"lower","relation":"left_of"},
    {"first":"upper","second":"lower","relation":"above"}
  ],
  "regions": [{"id":"left-height","groups":["left"]}, {"id":"right-height","groups":["upper","lower"]}],
  "equalExtents": [{"axis":"y","regions":["left-height","right-height"]}],
  "alignments": [{"first":"left","second":"upper","edge":"top"}, {"first":"left","second":"lower","edge":"bottom"}]
}
```

上例是 `layout.semantic` 的值，实际使用时还需在同一输入内定义所列组、节点和关系。存在该字段时，普通入口自动启用定稿画布标签修复和有界路线搜索；账本保存在输出目录 `.visio-layout-search/<输入标识>/<输出标识>/`。不同输出目标各自记录搜索，同一目标失败后重试继续累计，旧版同目标未完成账本仍可恢复。旧输入不触发这些语义约束。该布局引擎目前要求平面且完整分组；对于它不能满足的其他对齐形式，返回失败而非放宽约束。

| 字段 | 表达的约束 |
| --- | --- |
| `layout.groups` | 对象数组。每项有唯一 `id`、非空 `title`、叶节点 ID 数组 `members`，标题可设 `fontSize`（默认 11）。组 ID 与节点 ID 分开命名。成员只属于一个视觉组，组范围及标题框由成员计算。 |
| `layout.parallel` | 有序叶节点列表的数组。每列至少两个节点，各列互不重复。沿主方向对齐叶节点中心，横向顺序由列表给定（向右布局时为自上而下）。成员可以来自不同视觉组，同一组的不同成员可以参与不同列表。 |
| `layout.order` | 节点 ID 列表的数组。列表给出沿流程阅读时的业务先后，支持局部子序列。可折返的普通流程按箭头顺序跨带继续阅读，`right` 或 `down` 指定首段方向。 |
| `edges[].role` | `main`（默认）参与排序；`auxiliary` 用于跨模块请求、同层角色管控等；`feedback` 表达返回关系。后两类均保留方向、文字和连线，同时允许主干有不同的阅读顺序。 |
| `nodes[].detail` | 带标题的矩形框可用正文说明职责；标题 `text` 默认加粗，可显式指定 `bold`。正文使用 `detailFontSize`（默认 10 pt），与标题在同一 Visio 形状内，可随节点一起移动。 |
| `nodes[].position`、`size` | 用户明确的位置或尺寸硬锁。各自可省略，冲突返回对象及原因。两端侧边也可通过原有端口字段锁定。精确路线和标签框使用定位模式。 |
| `nodes[].draft` | 可调的几何建议，内含 `position` 或 `size` 或两者，单位与硬锁相同。布局、正文和通道可能改变建议值，报告的 `placement.constraints` 可核对请求与结果。 |

无分组、无容器、无指定位置或草案位置的 intent 布局会识别整行同源分支或整行显式并列节点。相邻层的分支一对一延续时，对应框中心共用列轴。奇数列的中间框与相连流程中的单节点层对齐。同一片分支区域内，工具按形状类型统一自动框的宽高。指定尺寸或草案尺寸的节点单独处理。向右布局时按相应的行轴对齐。

生成回执的 `checks.workflowAlignment` 记录受检节点和最大几何偏差，单位为英寸，容差为 0.001 in（0.0254 mm）。`review summarize` 从 VSDX 重新读取中心和宽高，结果在 `offline.checks.workflowAlignment`。固定页仅能容纳放宽对齐的方案时，回执列出警告与失败的候选。

```json
{
  "schema": "visio.diagram/1.0",
  "layout": {"mode": "intent", "direction": "down",
             "groups": [{"id":"team","title":"协作角色","members":["lead","member"]}],
             "parallel": [["lead","member"]]},
  "nodes": [{"id":"lead","text":"主节点"},{"id":"member","text":"成员节点"}],
  "edges": [{"id":"controls","from":"lead","to":"member","role":"auxiliary","text":"管控"}]
}
```

真实包含关系继续使用 `parent`。意图模式支持单层、互不重叠的布局块，组与真实容器成员交叠、深层容器、矛盾排序或不足的页幅会返回诊断。页幅、字号和输入关系参与核验。派生场景的 `groups` 保存视觉边界，节点的 `_textFrame` 和正文框保存实测文字安排，`edges` 保存端口、路径、箭头方向和标签。生成后的编辑可直接移动原生节点并使用胶合的端点；重新给出意图输入可重算组范围及排版。

完整意图样例见[服务运行支撑架构](../examples/intent-architecture.json)和[联邦角色交互](../examples/intent-flow.json)。

### 原有模式

| 策略 | 条件及行为 |
| --- | --- |
| `g4-grid` | 向右的自动分层，图为无环有向关系且节点均为矩形。尺寸由工具推导。沿用 G4 的同层顺序和跨层对齐，列、行的间距按占位分配，各节点保持自己的尺寸。 |
| `layered` | 向下或向右的自动分层，图为无环有向关系，节点可混用受支持的基本形状和固定尺寸。 |
| `positioned` | 使用输入的叶节点位置并推导显式容器，适用于嵌套容器、回路和固定走线。 |

自动选择按 `g4-grid`、`layered`、`positioned` 的次序检查能力。选定策略后，布局、排线或文字冲突会返回诊断。自动排线上限为 40 节点、80 关系。线路内部允许正交交叉，线路的端点或折点须避开其他线路，避免形成似乎相接的交汇点。检查还会拒绝穿越非端点节点、标签压线及无法胶合的路径。容器标题是避让区域，跨容器关系可以穿过容器边界。非矩形端口和矩形分数端口的可用空间均有限。

自动端口优先给实际存在且通畅的对齐关系保留中心直连。分支与跨层关系比较侧边、邻近分数端口、正交折线和外围通道。遇到复杂障碍时使用有界网格搜索。标签沿最终线路比较测量后的文字框位置、所贴线段和邻线距离。自动布局遇到拥挤时比较受影响层和分支间距，给定页面尺寸继续生效。`checks.scene.labelOwnership` 提供从标签框到连线的最短距离，单位为毫米。关系归属还需结合完整路线和预览判断。

固定约束空间不足时，可以扩大允许调整的框或页面，或选择可满足要求的端口和布局。几何预览与首次 VSDX 导出使用相同结果。独立标签在 Visio 移动节点时需要复查。任意编辑后的二次全图布局属于后续工作。

参见 [流程](../examples/flowchart.json)、[架构](../examples/architecture.json)、[接口](../examples/interfaces.json)、[扩展接口](../examples/interfaces-extended.json)和[跨层归档与通知](../examples/incident-response.json)。
