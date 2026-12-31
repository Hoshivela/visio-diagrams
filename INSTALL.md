# 安装和使用

## 安装前

在 Windows x64 当前用户下使用。需 .NET Framework 4.8、Windows PowerShell、Windows 快捷方式和微软雅黑。满足前置后可离线安装和生成，宿主登录与模型服务可能联网。原生编辑另需支持 VSDX 的软件。

在下载目录打开 PowerShell，执行

~~~powershell
Get-FileHash -Algorithm SHA256 .\visio-diagrams-2.6.0-windows-x64-offline.zip
~~~

核对可信来源和同次构建随附的 SHA256SUMS.txt，不匹配就停止。完整解压至本地短路径，在解压目录执行以下命令，逐项对照 SHA256SUMS.txt。

~~~powershell
Get-FileHash -Algorithm SHA256 .\Setup.exe, .\使用说明.txt, .\许可说明.txt
~~~

双击 Setup.exe。此安装包未签名，若被系统策略阻止请交管理员核查。无需提升权限。旧版先从原管理入口断开并卸载。

在本地固定磁盘选择全新或空的程序目录（最多 105 个字符，预留 110 MB）与可信图纸工作区（最多 118 个字符，至少 16 MB，另留管理记录空间）。两者不得重合或互相包含。避开网络盘、目录联接、括号、百分号和感叹号。允许中文和空格。默认仅安装，也可勾选一个或两个宿主，确认实际路径和读写范围。

## 登记和验证

从开始菜单打开“Visio 图纸管理”，点“复检”。通过后在“接入与复核”中选择已登录的宿主。若已登记，先点“复核登记”，避免新增同名项。服务名为 visio_diagrams，通过本地标准输入输出通信，可读写所选工作区。

- **Codex 桌面端**。必要时定位实际 codex.exe，点“登记 Codex”。在桌面端新建会话，检查 MCP 列表。命令行配置可能与桌面端不同。
- **WorkBuddy**。必要时定位 WorkBuddy-app.exe，点“登记 WorkBuddy”。进入“专家·技能·连接器 → 连接器 → 自定义连接器 → MCP 服务管理”，在“我的 MCP”核对路径，由本人决定信任并启用，再新建任务。

应看到 visio_draw、visio_draw_batch、visio_version、visio_capabilities、visio_doctor、visio_generate。运行[首次示例](README.md)，检查调用记录确为 visio_draw，批量应为 visio_draw_batch。若看不到来源，实际调用仍待确认。

按回执找到 draws 或 batches 的本次子目录，整体复制 delivery 后打开其中的 index.html。不要单独转发 result 下的 review.html。部分失败时整批仍为失败，按题号核查，只取已确认项。没有便携页时按回执取已核验原件和预览，没有成功图纸时可能没有入口。旧 visio_generate 按其回执取件。

## 排查和移除

- **工具不可见或调用旧脚本**。核对账户、服务路径和启用状态，保存工作后正常重启客户端。新开会话明确指定服务。遇到旧 Skill 或 pywin32 报错时核对调用记录。不要覆盖整份宿主配置。
- **无响应**。先看宿主是否等待授权、是否已有调用或输出，再从管理页“查看记录”核对进度。避免重复提交。结束任务、正常关闭连接及托盘应用后再“复检”。缺件时解除占用并用同版“修复”。
- **目录被占用**。安装时另选空目录。更换工作区前结束任务，点“更改目录”，新会话确认输出位置。旧图不会迁移，切换宿主项目也不会更改工作区。
- **卸载**。逐个“断开”已登记宿主，关闭相关应用，从管理页点“卸载”或使用 Windows“已安装的应用”。管理窗口关闭后等清理助手显示“卸载完成”。图纸、非受管资料及手动信任记录保留。若迟迟无结果，查看记录、解除占用，由原用户从原入口重试。入口缺失可重开同版介质。归属或标记异常时保留现场，勿强删。

本软件为源码可用（source-available），未签名。项目原署名 © 2026 Hoshivela and visio-diagrams contributors。The Shop 是许可文本署名。可重新授权的自有代码、文档和原创示例仅采用 [MIT + NO CLAUDE License](LICENSE)（LicenseRef-MITNC-1.0）。保留通知并向下游传递第 2 条。排除对象以原文定义为准，独立用户为自己的非 Anthropic 目的可选择工具，不能据此授予被排除方使用权。既有授权不追溯撤销。第三方及无权变更的贡献保留原条款，见[组件说明](THIRD-PARTY-NOTICES.md)。

离线且缺少 VC 时须另备安装程序和有效的本地信任链。无 AVIF。Windows x64 必须有共享 Microsoft VC v14 x64 14.44.35211.0 或更新的兼容版。介质不含该运行库和安装程序。满足条件时不联网。缺失时请自备经核实的官方 VC_redist.x64.exe（可放 Setup.exe 旁 prerequisites 子目录并手选），或明确选择从 https://aka.ms/vc14/vc_redist.x64.exe 下载。当前仅接受微软签名 14.52.37025.0 指定摘要，变更后需维护者重新核对来源、版本、身份和签名并更新 Vc.cs 与构建锁。离线信任链不足时停止。共享组件可能影响其他程序，请本人处理条款、UAC 和必要重启，重启后再运行 Setup。回滚及卸载均保留系统组件。

## English · visio-diagrams 2.6.0

Verify both the archive and extracted checksums. Run Setup.exe as the current user. Choose separate program and workspace folders. Host registration is optional. Uninstall keeps drawings and shared VC.

Windows x64, .NET Framework 4.8, Windows PowerShell and Microsoft YaHei are required. Setup is unsigned. System VC v14 x64 14.44.35211.0 or compatible newer comes first. If missing, explicitly choose Microsoft download or supply the pinned signed 14.52.37025.0 installer locally with offline trust. No VC bundled. AVIF unavailable. Own work is source-available under MITNC-1.0 (NO CLAUDE). Third-party terms apply separately.
