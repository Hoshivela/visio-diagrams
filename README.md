# Hoshivela · visio-diagrams

在 Codex 桌面端或 WorkBuddy 里描述流程，取回 VSDX 图纸和 PNG 预览。工具通过 MCP（宿主调用本地工具的协议）运行，支持流程图、泳道图、架构图和树形图，可一次提交 1～30 张。

当前为 Windows x64  2.6.0，程序集 2.6.0.4。源码不含运行时。

## 第一次画图

1. 准备 .NET Framework 4.8、Windows PowerShell、快捷方式支持和微软雅黑。无需单装 Python、Visio 或 Skill。请先登录所用宿主。
2. 取得经确认的安装包后，按[安装与接入](INSTALL.md)核对摘要，解压并运行 Setup.exe。选定程序目录和独立工作区，登记宿主，复检并新建会话。
3. 确认能看到六项工具，再发送下面的原创需求。

> 请用 visio_diagrams 的 visio_draw 画一张种子借阅流程图。从“挑选种子”开始，接着判断“库存充足？”。“是”走“登记借出”，“否”走“加入候补”。两条分支都到“发送通知”结束。在业务步骤上标起止，不另加框。请给出便携审核页、VSDX 和 PNG 的位置。

预期有五个节点、五条有向连线。判断框引出两条带标签的线，最终汇入同一个“发送通知”。这是结构示例，未附实测图。

在工作区的 draws 下找到本次调用，打开 delivery/index.html。转交时复制**整个 delivery 文件夹**，在新位置重新打开首页。批量结果在 batches 下。先核对业务内容和接收范围，再分享。

## 构建和许可

见[构建步骤](BUILD.md)及[发行说明](RELEASE-NOTES.md)。

本软件为源码可用（source-available），未签名。项目原署名 © 2026 Hoshivela and visio-diagrams contributors。The Shop 是许可文本署名。可重新授权的自有代码、文档和原创示例仅采用 [MIT + NO CLAUDE License](LICENSE)（LicenseRef-MITNC-1.0）。保留通知并向下游传递第 2 条。排除对象以原文定义为准，独立用户为自己的非 Anthropic 目的可选择工具，不能据此授予被排除方使用权。既有授权不追溯撤销。第三方及无权变更的贡献保留原条款，见[组件说明](THIRD-PARTY-NOTICES.md)。

离线且缺少 VC 时须另备安装程序和有效的本地信任链。无 AVIF。Windows x64 必须有共享 Microsoft VC v14 x64 14.44.35211.0 或更新的兼容版。介质不含该运行库和安装程序。满足条件时不联网。缺失时请自备经核实的官方 VC_redist.x64.exe（可放 Setup.exe 旁 prerequisites 子目录并手选），或明确选择从 https://aka.ms/vc14/vc_redist.x64.exe 下载。当前仅接受微软签名 14.52.37025.0 指定摘要，变更后需维护者重新核对来源、版本、身份和签名并更新 Vc.cs 与构建锁。离线信任链不足时停止。共享组件可能影响其他程序，请本人处理条款、UAC 和必要重启，重启后再运行 Setup。回滚及卸载均保留系统组件。

## English · visio-diagrams 2.6.0

Create editable VSDX and PNG previews. After registration, ask visio_draw to draw a flow from Receive to Review to Archive. See INSTALL.md for setup and BUILD.md for source builds.

Windows x64, .NET Framework 4.8, Windows PowerShell and Microsoft YaHei are required. Setup is unsigned. System VC v14 x64 14.44.35211.0 or compatible newer comes first. If missing, explicitly choose Microsoft download or supply the pinned signed 14.52.37025.0 installer locally with offline trust. No VC bundled. AVIF unavailable. Own work is source-available under MITNC-1.0 (NO CLAUDE). Third-party terms apply separately.
