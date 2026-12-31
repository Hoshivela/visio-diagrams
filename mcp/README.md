# visio-diagrams 2.6.0 · Windows x64 本地 MCP

安装包为 visio-diagrams-2.6.0-windows-x64-offline.zip。

## 旧 Skill 与 MCP 共存时怎样制图

在已接入本地 MCP 的会话里，任选下面一句直接提问。无需先让助手查版本、创建文件或运行命令。

**单图**　请只用 visio_diagrams 连接器的 visio_draw 画一张架构图。环境传感器 → 边缘网关 → 数据中心。返回 VSDX 原件、PNG 预览和离线审核入口。工具不可用时请说明，别切换旧 Skill。

**多图**　请只调用一次 visio_diagrams 的 visio_draw_batch，按顺序画两张图。第一张流程图从“收到申请”开始，到“登记完成”结束。第二张泳道图依次为申请人提交申请、主管审批、管理员发放设备、申请人签收。两图都在已有步骤标明起止，不另加节点。请列出可取图纸、失败原因、未确认项及离线入口，不拆单、不重试、不另跑命令。

**如何认出实际入口**

- 在宿主已有的连接记录中核对连接器和握手信息。此版 `serverInfo` 为 `visio-diagrams` / `2.6.0`，协议为 `2025-06-18`。`visio_version` 查的是内部 CLI，显示 `I2.0.1` 属正常。
- 工具列表（`tools/list`）中有 `visio_draw` 和 `visio_draw_batch`，只说明会话能看到工具。举例来说，本次连接器下有 `tools/call` 调用 `visio_draw` 的记录，且回执指向本次工作区的 `draws`，就能追溯这次单图调用。批量对应 `visio_draw_batch` 和 `batches`。是否成功另看回执。
- 若记录只显示旧 Skill 运行脚本并报缺少 pywin32，不能据此判断本版 MCP 失败。宿主隐藏了来源或版本时，将相应信息写为“未确认”。不要据此安装依赖或重画。

**看不到或选错工具时**　先看当前会话是否启用了预期的本地连接器，再核对连接状态、服务路径及独立工作区是否存在，最后在新会话看工具列表。仍不可见时请报告具体停在哪一步。经常选到旧入口时，若宿主提供独立开关，可自行记下旧 Skill 的原状态，仅暂时关闭该 Skill 并新开会话。需要恢复时按原状态打开并新开会话核对。没有独立开关时保持原设置，直接点名连接器和工具。工具选择与审批由宿主决定，本程序不会改动旧 Skill 或宿主配置，无需开启全局信任。

**优先提供便携审核页**　单图与批量的首次答复都要按回执取件。部分失败先说明批次失败、可取题号、失败原因和未确认项。data.delivery.status=READY 时，首个审核入口给出 data.delivery.root 与 entry 拼出的完整路径。按照 data.delivery.items 的 index 逐题用 root 拼接 vsdx 和 png。明确告诉用户“转交时请整体复制 delivery 文件夹，再打开其中的 index.html”。不要自行运行复制命令、查目录或追加工具调用。

**怎样带走图纸**　回执的 `data.delivery.status` 为 `READY` 时，请整体复制 `data.delivery.root` 指向的 **delivery** 文件夹，打开其中的 **index.html**。可离线看预览并下载相应的可编辑 VSDX。原技术审核页依赖本地证据目录，单独带走该页会断链。若便携副本创建失败，请保留原工作区，按回执中已核实的路径另存原件与预览，勿覆盖原文件。

## 接入参数

安装管理器登记名为 visio_diagrams。以下供集成人员查看参数。指定单独、已存在且可信的工作区，程序与工作区互不包含。使用随包解释器，标准输入输出由调用方连接，无需系统 Python、网络、管理员权限或常驻服务。示例按机器实际路径替换。

~~~json
{
  "command": "D:/VD/final/cli/engine/runtime/windows-x64/python.exe",
  "args": ["-I","-B","-S","-X","utf8","D:/VD/final/mcp_server.py","--workspace","D:/VD/workspace"]
}
~~~

## 直接提交一张图

JSON-RPC 2.0，每行一个 UTF-8 JSON 对象。依次完成 initialize、notifications/initialized、tools/list。协议版本 2025-06-18。每次等到对应 id 返回，再发下一次请求。无需预先创建文件、列目录或调用能力查询。

~~~jsonl
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","clientInfo":{"name":"local-client","version":"1"},"capabilities":{}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"visio_draw","arguments":{"diagram_type":"architecture","content":{"nodes":[{"id":"a","text":"采集端"},{"id":"b","text":"服务端"}],"edges":[{"id":"e","from":"a","to":"b"}]}}}}
~~~

visio_draw 只收 diagram_type、content 和可选 layout_intent。服务补齐 visio.request/0.1-draft 与 operation=generate。节点 id、text 和边 id、from、to 必填。标识全图唯一、无空白。无边时显式提供空数组。只支持工具 inputSchema 列出的子集，无法表达的版式请说明限制。不要增删业务节点或用空格、换行、不可见字符模拟布局。

| 图型 | 使用方式 |
|---|---|
| architecture | 边从数据源指向接收端。省略节点 kind 与 lane。默认无分区，单图分区契约见下方。 |
| flow | 流程步骤的 kind 可取 start、process、decision、end。判断的不同出边分别写 label。退回先前业务步骤的边写 role=return，边不使用 kind。 |
| swimlane | content.lanes 按顺序提供 id 与 title。每个节点的 lane 引用泳道 id。起止按下方规则标注。 |
| tree | 按直接父子关系从父连向子。需要竖向叶节点时使用 layout_intent 的 direction=down 和 leaf_orientation=vertical。未提供独立等高开关。 |

流程、泳道和树的 direction 可选 down 或 right。竖向树叶要求向下展开。边标签 label 可选。流程和泳道仅在明确退回时给边设 role=return。

**单图流程的外围退回**　只要求退回时，标记退回边即可。明确要求所有退回边从主体外围绕回时，在 `flow` 的 `layout_intent` 中加 `return_route=perimeter`，至少一条边须标明 `role=return`。向下（默认）和向右展开均可。省略该字段不强制外围。只想约束部分退回边时，请说明目前不能逐边指定。

**单图泳道的总题**　`swimlane` 可用非空的 `content.title` 在全部泳道上方设置一份独立总题。`lanes[].title` 仍是各泳道名称。未提供总题时只保留道名。

**流程图与泳道图的起止规则适用于单图和批量。** “从某步开始”默认将该步标为 `kind=start`，“完成某步并结束”默认将该步标为 `kind=end`。保留业务文字，不追加同义框。明确要求独立的开始框或结束框时，单独建框并连接，相邻业务步骤保留原角色。服务不会自动删除或合并提交的节点。

上例泳道图按申请人、主管、管理员排列，四步三边，归属依次为 1、2、3、1。

| 申请人 | 主管 | 管理员 | 申请人 |
|---|---|---|---|
| 提交申请（start） | 审批（process） | 发放设备（process） | 签收（end） |

保留明确的多终点、判断、分支文字和退回边。起止关系不明确时先确认业务含义，不按数组先后或有无出边猜测。

### 单图架构分区

普通架构调用保持原样。需要视觉分区时，同时传 `content.groups` 与 `layout_intent.semantic`。可用 `content.title` 指定页题。分区需有唯一 id、非空 title 和成员节点 members，mode 默认 visual。每个节点只归属一个分区，覆盖全部节点。不支持嵌套、原生容器或坐标注入。至少提供一条非自环业务连线，边可携带 label，role 可选 main（默认）或 auxiliary。角色用于规划和技术核对，不保证能从线型单独恢复。

以下是 `visio_draw` 的 arguments 结构示例。使用 CLI 时，在同一对象顶层增加 `"schema":"visio.request/0.1-draft"` 和 `"operation":"generate"`。

~~~json
{
  "diagram_type": "architecture",
  "content": {
    "title": "设备数据处理",
    "nodes": [{"id":"a","text":"采集端"},{"id":"b","text":"处理服务"}],
    "edges": [{"id":"e","from":"a","to":"b","label":"上报数据","role":"main"}],
    "groups": [
      {"id":"site","title":"现场","members":["a"],"mode":"visual"},
      {"id":"center","title":"中心","members":["b"],"mode":"visual"}
    ]
  },
  "layout_intent": {
    "semantic": {
      "readingOrder": ["site","center"],
      "groupLayouts": [
        {"group":"site","sequence":["a"],"arrangement":"horizontal_row"},
        {"group":"center","sequence":["b"],"arrangement":"horizontal_row"}
      ],
      "relations": [{"first":"site","second":"center","relation":"left_of"}],
      "alignments": [{"first":"site","second":"center","edge":"top"}]
    }
  }
}
~~~

- `readingOrder` 按阅读顺序列出所有分区，`groupLayouts` 为各分区指定排列。每个分区的 `sequence` 恰好覆盖全部成员。单行用 horizontal_row（direction 为 right 或 left），单列用 vertical_column（down 或 up），折返用 folded_chain 和 `foldSteps`（每对相邻成员一步，取 right、left、down 或 up，不另传 direction）。
- 可选 `relations` 的 relation 取 above、below、left_of、right_of，表示 first 相对 second 的位置。可选 `alignments` 按 edge 指定两个分区的同侧对齐，可用 top、bottom、left 或 right。
- 如需组合等跨度，用 `regions` 声明范围，如 `[{"id":"pair","groups":["u","v"]},{"id":"single","groups":["w"]}]`。再以 `equalExtents` 指定 `[{"axis":"x","regions":["pair","single"]}]` 比较含间距的外包络总宽，y 比较总高。范围中的分区必须存在。约束不可同时满足时应检查具体失败记录。

每次单图调用独占新建工作区内 draws/随机标识/，内部 request.json 为该次输入，旁边 result 由一次冻结 CLI 调用生成。以回执 data.output_dir 确认位置，上一层保留请求。失败材料也保留，服务不会自动重试或清理过往记录。审核完毕、备份所需交付物并关闭会话后，可按确认的标识手动删除对应调用目录。避免在制图期间修改调用目录、替换文件或重定向路径。本工具适用于可信本机工作区，不提供操作系统级隔离。

## 一次生成多张独立图纸

新建多张图时调用 visio_draw_batch。jobs 为 1～30 个单图参数，沿用上方各图型的基础规则。批量仍支持普通退回和各泳道名称，不接收 return_route、content.title、架构分区及其语义和边角色。无法表达时请说明限制，不要省略要求。各题独立，标识仅需在题内唯一。允许混合四类图型。只接收结构化内容，不接收输入、输出路径。visio_generate 仅用于已有合规文件或目录，不自动代建文件。

~~~json
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"visio_draw_batch","arguments":{"jobs":[{"diagram_type":"architecture","content":{"nodes":[{"id":"a","text":"传感器"},{"id":"b","text":"网关"}],"edges":[{"id":"e","from":"a","to":"b"}]}},{"diagram_type":"tree","content":{"nodes":[{"id":"a","text":"部门"},{"id":"b","text":"小组"}],"edges":[{"id":"e","from":"a","to":"b"}]}}]}}}
~~~

这是写操作。先逐题预检全部参数，再在可信工作区独占建立 batches/随机标识/requests，按提交顺序保留 001.json、002.json 等文件。整批调用一次原 CLI 的目录模式，结果在同级 result。宿主应为整批生成留足时间。不要在制图期间替换工作区或修改调用目录。

若需本机技术核验，全成功时可用 data.output_dir 拼接 data.review_html 打开原技术总页。按 data.items 原顺序拼接各项 artifacts.vsdx、png、svg、review_html 取得每题原件、预览和单题审核页。input 是 requests 下的文件名，request_id 属于整批，run_id 标识单题。宿主显示不完整时以完整回执、总审核页和实际产物为准，不根据截断的文字推断成功数。

协议参数错误返回 -32602，见 error.data.path 与 hint，未开始生成。引擎失败时仍保留整批失败状态与原错误。能可靠定位时 diagnostic.index 从 1 开始，path 中 jobs 下标从 0 开始，其他已定位错误见可选 additional。无法可靠归因时不猜测题号。批量 CLI 原始标准输出超过 1 MiB 时适配层拒绝确认交付。

收到 `data.batch` 时，先按原题号说明总数、可取项、失败项及原因、未确认项。三类数量分别为 succeeded、failed、unknown。在 `data.batch.entries` 中，只有 `SUCCEEDED` 项可以用 data.output_dir 拼接该项 artifacts.vsdx 和 artifacts.png 取件。`FAILED` 项看题级诊断，`UNVERIFIED` 项证据不足。不要从残留目录中猜测可取文件，也不要自动重试。

单图与批量的便携副本在同一次请求中生成，位于 result 旁。仅当 `data.delivery.status=READY` 时，用 root 拼接 entry 打开离线页，items 对应可取题。若状态为 `FAILED`，表示便携目录未完成，原图状态仍以本次技术回执和逐项核验为准。没有可取图时不提供便携入口。

## 兼容入口

| 工具 | arguments | 用途 |
|---|---|---|
| visio_version | {} | 查看 CLI 构建号及引擎版本 |
| visio_capabilities | {} | 查询冻结 CLI 的能力与限制 |
| visio_doctor | {"out":"诊断 01"} | 环境自检 |
| visio_generate | {"input":"requests","out":"成果 01"} | 已有 JSON 文件或目录内按名称排序的首层 JSON。输入须带完整请求协议字段。 |

文件模式路径相对于工作区，支持中文及空格。拒绝绝对路径、父级跳转、联接、符号链接与命令特殊字符。输出目录不能预建。visio_generate 保持原有文件与目录模式，不附加 delivery。

## 回执与异常

读取 result.structuredContent，content 的唯一文本块是同一 JSON。成功返回 visio.cli/1，request_id 对应 CLI 调用，run_id 对应单题。仅本机技术复核时，将 data.output_dir 与 data.review_html、data.items 各项 artifacts 中的 vsdx、png、svg、review_html 拼接。technical=PASS 表示生成、回读及技术核对通过。visual、outcome 保持 UNKNOWN，formal 保持 NOT_RUN。需另行核对原文、图面和原生 Visio 编辑能力。

参数错误为 JSON-RPC -32602，直接制图的字段错误见 error.data 的 code、path、hint。执行失败时 isError=true，保留原 CLI 退出码和错误。直接制图另读 diagnostic，无法归因时 located=false。AMBIGUOUS_CYCLE 需确认退回条件与目标。MISSING_SUCCESSOR 表示有步骤没有后继且未标终点。若业务确已结束，在原步骤标 kind=end，若遗漏了后续步骤或连线，应补全真实关系。source=mcp_adapter 表示适配层未确认结果。未核实的文件不作交付。

本地串行处理。最后一个响应返回后关闭标准输入，服务退出。调用中途关闭可能中止制图，保留不完整目录。程序不管理宿主审批。

离线且缺少 VC 时须另备安装程序和有效的本地信任链。无 AVIF。Windows x64 必须有共享 Microsoft VC v14 x64 14.44.35211.0 或更新的兼容版。介质不含该运行库和安装程序。满足条件时不联网。缺失时请自备经核实的官方 VC_redist.x64.exe（可放 Setup.exe 旁 prerequisites 子目录并手选），或明确选择从 https://aka.ms/vc14/vc_redist.x64.exe 下载。当前仅接受微软签名 14.52.37025.0 指定摘要，变更后需维护者重新核对来源、版本、身份和签名并更新 Vc.cs 与构建锁。离线信任链不足时停止。共享组件可能影响其他程序，请本人处理条款、UAC 和必要重启，重启后再运行 Setup。回滚及卸载均保留系统组件。

## English · visio-diagrams 2.6.0

The MCP server reports 2.6.0. The CLI build remains I2.0.1 and the protocol remains 2025-06-18.

Windows x64, .NET Framework 4.8, Windows PowerShell and Microsoft YaHei are required. Setup is unsigned. System VC v14 x64 14.44.35211.0 or compatible newer comes first. If missing, explicitly choose Microsoft download or supply the pinned signed 14.52.37025.0 installer locally with offline trust. No VC bundled. AVIF unavailable. Own work is source-available under MITNC-1.0 (NO CLAUDE). Third-party terms apply separately.
