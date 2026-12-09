# 输入格式

## 单页图

使用 UTF-8 JSON 对象，顶层字段为 `schema`（值为 `visio.diagram/1.0`）、`nodes`、`edges`，另可设置 `page` 和 `layout`。几何单位为英寸，页面左上角为原点，向右为 x 正向，向下为 y 正向。字体大小以磅计。

| 对象 | 字段与含义 |
| --- | --- |
| 页面 `page` | `width`、`height` 为固定页面尺寸，省略时按布局和路线推导。`title`、`titleFontSize` 设置标题。缺省禁止分页；用户明确允许自动分页时设置 `splitPolicy: "auto"`，明确单页可设置 `"single_sheet"`；指定张数设置 `splitCount: N`（1～8 的整数）。 |
| 节点 `nodes[]` | `id` 为唯一且无空白的字符串，`text` 为显示文字。`kind` 可取 `box`、`diamond`、`terminator`、`ellipse`、`text`、`container`、`pin`。基本流程模具的矩形、判断、起止框、跨图引脚分别使用 `Process`、`Decision`、`Start/End`、`On-page reference` 母版。 |
| 节点样式 | `fill` 接受 `#RRGGBB`，`fontSize` 为字号，`bold`、`dashed` 为布尔值。意图模式中的矩形可用 `detail`、`detailFontSize` 在同一形状内显示标题和正文。 |
| 尺寸与位置 | `size` 的字段为 `width`、`height`，`position` 的字段为 `x`、`y`。意图模式将显式位置和尺寸作为硬约束；可调整的建议放入节点的 `draft.position` 或 `draft.size`。 |
| 容器 | 成员以 `parent` 引用真实容器 ID。每个容器须有直接成员，`padding` 和 `headerHeight` 控制内边距与标题区。 |
| 连接 `edges[]` | `from`、`to` 引用起止节点 ID，箭头指向 `to`。可设唯一的 `id`、标签 `text`、`fontSize` 和 `dashed`。端口 `fromPort`、`toPort` 可取 `left`、`right`、`top`、`bottom`。Python 后端的 `intent` 和 `positioned` 支持可选的 `lineColor`。 |

`lineColor` 接受 `#RRGGBB`，默认 `#404040`。VSDX 和 SVG 中，箭头与其连线同色，可与 `dashed: true` 搭配。标签文字沿用默认颜色。意图图的返回关系用 `role: "feedback"` 表达。

## 布局和连线

用 `layout.mode` 选择布局。自动排线的输入上限为 40 个节点、80 条关系。

- `intent` 按意图排版。普通流程省略 `layout.direction` 时由工具选向。显式 `right` 或 `down` 指定可折返流程首段向右或向下，随后沿箭头跨带继续阅读。`layout.order` 是节点 ID 列表的数组，每个列表给出沿流程阅读时的局部业务先后。
- `layout.groups` 接受含 `id`、`title`、`members` 的对象数组，可另设标题 `fontSize`。视觉组为单层，成员互不重叠。`layout.parallel` 接受列表的数组，每个列表至少含两个叶节点 ID，列表顺序给出并列成员的次序。`edges[].role` 可取 `main`、`auxiliary`、`feedback`，每种角色均保留连接方向。包含辅助关系、反馈关系、分组或固定几何的输入沿用相应的原有排版与约束处理。
- `auto` 适合无环有向图，按拓扑层次计算节点位置。可用 `layer` 固定节点层号；前驱层号需小于后继层号。
- `positioned` 为每个非容器节点给出 `position`，按需给出 `size`。要锁定一条正交折线，同时指定两端侧边与 `route`。它是按行进方向排列的二维坐标点数组，首尾位于相应侧边中点。固定关系标签框用 `label` 的 `x`、`y`、`w`、`h`。图元移动后应复查独立标签的位置。

## 语义分组布局

可选的 `layout.semantic` 用于调用方已明确的分组布局。每个节点必须恰好属于 `layout.groups` 中一个视觉分组，`readingOrder` 列出所有组；`groupLayouts` 为每组声明 `group`、`arrangement`（`horizontal_row`、`vertical_column` 或 `folded_chain`）和成员 `sequence`。横排／纵排可指定 `direction`；折返链用 `foldSteps` 逐段指定 `left`、`right`、`up` 或 `down`，相邻成员应有相应的有向主关系。

`relations` 按 `first`、`second` 和 `relation` 声明 `left_of`、`right_of`、`above` 或 `below`。`regions` 用 `id` 和 `groups` 表示参与测量的组集合，同一组可参与多个区域；`equalExtents` 用 `axis`（`x` 或 `y`）及 `regions` 声明区域等宽或等高。`alignments` 用 `first`、`second` 和同一 `edge`（`left`、`right`、`top` 或 `bottom`）声明组框边界对齐。等跨度采用 1% 相对容差，边界对齐采用 0.0254 mm；若布局不能满足这些要求，生成不会将其作为通过。尺寸、间距、端口、路线、标签和画布由引擎决定。


存在该字段时，普通入口自动启用定稿画布标签修复和有界路线搜索；账本按输入与输出目标分别保存。不同输出目标各自记录搜索，同一目标失败后重试继续累计。旧输入不触发这些语义约束。该布局引擎目前要求平面且完整分组；不能满足的约束会返回失败。


## 纸张与展示目标

| 需求 | 输入 |
| --- | --- |
| 选择 A4 打印纸向 | 设置 `page.paperOrientation` 为 `portrait` 或 `landscape`，或使用 `--paper-orientation`。流程首段方向仍由 `layout.direction` 决定。 |
| 调整外围或打印安全边距 | `--page-margin-in` 指定四边一致的英寸值，默认 0.55 in。 |
| 固定画布或交付宽屏/PPT | 用英寸指定 `page.width`、`page.height`。显式非 A4 绘图页按实际尺寸处理。 |
| 指定阅读大小或字号 | `--target-width-mm`、`--target-height-mm` 指定展示宽、高，可只给一项。`--min-font-pt` 设置源图按最终比例显示时的字号下限。 |

只锁定 A4 纸向时，设置 `--paper-orientation landscape` 即可。如调用方同时给出全幅展示尺寸，横向须为 `--target-width-mm 297 --target-height-mm 210`，纵向须为 210、297 mm。仅传展示宽高时按显式展示目标处理，原宽高顺序保留。半幅尺寸、方向颠倒或非 A4 绘图页与 A4 纸向锁组合时返回冲突诊断。自定义页可以同时指定自身的独立展示大小。

页面尺寸及展示尺寸均需使用实际单位和正的有限数值。A4 按每英寸 25.4 mm 精确换算，几何比较容差为 0.000001 in。`8.27 × 11.69 in` 是展示近似值，写入这两个舍入值会得到自定义页。边距取有限的非负英寸值，须严格小于 A4 短边的一半。`--min-font-pt` 须为正的有限磅值。

用户授权自动分页或明确指定 A4 时，A4 策略只比较通过必要检查的候选。两个方向都能 1:1 放下时，按原有交叉、转折和绕行规则比较。

两份 JSON 回执共用 `page_fit`。默认普通图为 `policy_source: "natural_canvas"`、`output_scale_ratio: 1`，没有 A4 缩放值。显式 A4 使用 `A4_PORTRAIT`、`A4_LANDSCAPE` 或 `OVERSIZED_SCALED`。显式非 A4 页或展示尺寸走显式目标路径。阅读状态仍需单独核对。

## 泳道方向、免坐标逻辑输入与兼容边界

标准 Agent 使用 `run.py guarded --skill-file <实际加载的SKILL.md> swimlane <spec.json> <output.vsdx>` 提交免坐标逻辑泳道 JSON：声明 `lanes`、可选 `laneOrientation` 和各节点的 `lane`。默认在一个自然画布上排版。仅明确允许自动分页时设置 `page.splitPolicy: "auto"`，或以 `page.splitCount` 指定张数；跨页时使用配对引脚。

如需精确复刻手写坐标，可使用 `run.py guarded --skill-file <实际加载的SKILL.md> swimlane <flow.json> <lanes.json> <output.vsdx>`，依次传入定位流程、显式边界泳道定义和新输出。`run.py swimlane` 和 `render-swimlane.py` 仍保留原有参数作为兼容入口。此时流程文件包含 `page.width`、`page.height` 及位于各道内的定位节点。泳道定义的顶层 `orientation` 接受 `horizontal` 和 `vertical`，省略时使用 `horizontal`。两个文件均使用页面左上角原点和英寸。

| 方向 | 泳道表的公共边界 | 每道的边界和顺序 | 节点所在区域 |
| --- | --- | --- | --- |
| 横向 `horizontal` | `left < headerRight < right` | 每行 `top < bottom`，从上往下，相邻行共边 | 左侧标题栏以右、本行上下界以内 |
| 纵向 `vertical` | `top < headerBottom < bottom` | 每列 `left < right`，从左往右，相邻列共边 | 顶部标题栏以下、本列左右界以内 |

仅填写所选方向的边界，全部边界须在页面内。不同行可以有不同高度，不同列可以有不同宽度。标题文字在编排后的页面上水平阅读。

| 泳道文件字段 | 含义 |
| --- | --- |
| `page.width`、`page.height` | 与已生成流程页面相同的正数尺寸。 |
| `lanes` | 按所选方向排序的非空对象数组。 |
| `lanes[].id`、`title` | 标识符和非空标题，标识符忽略大小写后仍须唯一。 |
| `lanes[].members` | 业务节点 ID 数组。每个节点恰好隶属一条泳道，整个节点框须落在该道的内容区内。成员须可加入原生容器。 |
| `lanes[].fill`、`headerFill` | 可选，用 `#RRGGBB` 分别设置道体和标题栏的填充色。 |

## 既有 Geometry 输入

既有 Geometry JSON 可交给同一核心命令。其 `page.width`、`page.height` 指定页幅，节点几何直接写作 `x`、`y`、`w`、`h`，仍以页面左上角为原点。连接通过 `from`、`to` 引用节点。需要 Visio 控制旧输入的排线时可显式指定 `--backend com`。使用已有 VSDX 作为输入进行原位编辑属于另一个工作流；本生成器从结构化描述创建新的原生文件。
