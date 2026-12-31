# Hoshivela visio-diagrams · 2.6.0 发行说明

Windows x64，程序集 2.6.0.4。满足前置后当前用户离线安装，提供本地 MCP 服务。可从 Codex 桌面端或 WorkBuddy 生成流程图、泳道图、架构图及树形图，批量支持 1～30 张。可在便携页核对预览并取回 VSDX。转交时请复制整个 delivery 目录。

## 介质与安装

附件 visio-diagrams-2.6.0-windows-x64-offline.zip 的摘要见同次输出 SHA256SUMS.txt。

核对来源、摘要和解压后的 SHA256SUMS.txt，再运行未签名的 Setup.exe。准备 .NET Framework 4.8、Windows PowerShell、快捷方式和微软雅黑。选择空程序目录及独立工作区，打开“Visio 图纸管理”复检并登记宿主。由用户确认信任，新会话核对六个工具和实际调用。无需另装 Python、Visio 或 Skill。

## 验证范围与限制

单张流程图可指定所有明确标记的退回线从外围返回。单张泳道图可在道名之外设置独立总题。批量仍支持普通退回和道名，不接收上述两项单图约束。分区架构使用视觉分区，不承诺原生容器。

同一载荷在 Codex 命令行客户端的两份自然语言样本中完成了上述两项单图要求。结果限于该客户端与样本。以往桌面客户端的结果不能代替对本介质的安装、宿主接入或 Visio 原生编辑验证。宿主服务可能联网，批量部分失败仍按失败处理。

本软件为源码可用（source-available），未签名。项目原署名 © 2026 Hoshivela and visio-diagrams contributors。The Shop 是许可文本署名。可重新授权的自有代码、文档和原创示例仅采用 [MIT + NO CLAUDE License](LICENSE)（LicenseRef-MITNC-1.0）。保留通知并向下游传递第 2 条。排除对象以原文定义为准，独立用户为自己的非 Anthropic 目的可选择工具，不能据此授予被排除方使用权。既有授权不追溯撤销。第三方及无权变更的贡献保留原条款，见[组件说明](THIRD-PARTY-NOTICES.md)。

离线且缺少 VC 时须另备安装程序和有效的本地信任链。无 AVIF。Windows x64 必须有共享 Microsoft VC v14 x64 14.44.35211.0 或更新的兼容版。介质不含该运行库和安装程序。满足条件时不联网。缺失时请自备经核实的官方 VC_redist.x64.exe（可放 Setup.exe 旁 prerequisites 子目录并手选），或明确选择从 https://aka.ms/vc14/vc_redist.x64.exe 下载。当前仅接受微软签名 14.52.37025.0 指定摘要，变更后需维护者重新核对来源、版本、身份和签名并更新 Vc.cs 与构建锁。离线信任链不足时停止。共享组件可能影响其他程序，请本人处理条款、UAC 和必要重启，重启后再运行 Setup。回滚及卸载均保留系统组件。

VC 安装程序运行时主窗口暂时隐藏。取消或要求重启时停止部署。请先用原管理器卸载旧版，再安装新版。

## English · visio-diagrams 2.6.0

Setup hides its window during VC installation and restores it on return. Cancellation or a required restart stops product deployment. Remove older installations with their original manager first.

Windows x64, .NET Framework 4.8, Windows PowerShell and Microsoft YaHei are required. Setup is unsigned. System VC v14 x64 14.44.35211.0 or compatible newer comes first. If missing, explicitly choose Microsoft download or supply the pinned signed 14.52.37025.0 installer locally with offline trust. No VC bundled. AVIF unavailable. Own work is source-available under MITNC-1.0 (NO CLAUDE). Third-party terms apply separately.
