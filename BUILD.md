# Windows x64 构建
使用短本地路径、pwsh 7、Windows PowerShell 5.1、.NET Framework 4.8 Framework64 csc、官方 x64 Python 3.14.3（zlib 1.3.1.zlib-ng）。保持原始字节。源码根执行
~~~powershell
pwsh -NoProfile -File ./automation/build-offline.ps1 -Output ../verified
~~~
输出目录须不存在。联网只取 [固定来源](mcp/cli/engine/sources.json)。离线构建追加 -Archives ../archives，目录放这两个原名制品，缺件不联网。临时目录核对官方归档并按锁排除 AVIF 原生扩展，再精确排除两个 VC DLL，恢复 715 项，核三层清单，再由 build.ps1 按 release-lock.json 构建。核对命名资源和 MCP 后仅输出 visio-diagrams-2.6.0-windows-x64-offline.zip 和 SHA256SUMS.txt。用 Get-FileHash 核对 ZIP。不同编译的 Setup.exe 可能有不同标识与时间，以本次摘要为准。
授权后可从独立构建分支手动运行 Actions，上传安装包与摘要供仓库授权用户核验。不会自动发布。终端用户无需构建工具，见 [安装](INSTALL.md)。
本软件为源码可用（source-available），未签名。项目原署名 © 2026 Hoshivela and visio-diagrams contributors。The Shop 是许可文本署名。可重新授权的自有代码、文档和原创示例仅采用 [MIT + NO CLAUDE License](LICENSE)（LicenseRef-MITNC-1.0）。保留通知并向下游传递第 2 条。排除对象以原文定义为准，独立用户为自己的非 Anthropic 目的可选择工具，不能据此授予被排除方使用权。既有授权不追溯撤销。第三方及无权变更的贡献保留原条款，见[组件说明](THIRD-PARTY-NOTICES.md)。

离线且缺少 VC 时须另备安装程序和有效的本地信任链。无 AVIF。Windows x64 必须有共享 Microsoft VC v14 x64 14.44.35211.0 或更新的兼容版。介质不含该运行库和安装程序。满足条件时不联网。缺失时请自备经核实的官方 VC_redist.x64.exe（可放 Setup.exe 旁 prerequisites 子目录并手选），或明确选择从 https://aka.ms/vc14/vc_redist.x64.exe 下载。当前仅接受微软签名 14.52.37025.0 指定摘要，变更后需维护者重新核对来源、版本、身份和签名并更新 Vc.cs 与构建锁。离线信任链不足时停止。共享组件可能影响其他程序，请本人处理条款、UAC 和必要重启，重启后再运行 Setup。回滚及卸载均保留系统组件。
构建机也须预装上述 VC。构建不会安装系统组件。

## English · visio-diagrams 2.6.0

Use PowerShell 7 x64, .NET Framework 4.8 csc and Python 3.14.3 x64 with zlib-ng 1.3.1. Run the command above with a new output path. Add -Archives ../archives for the two locked inputs offline. Verify SHA256SUMS.txt. Source excludes the runtime.

Windows x64, .NET Framework 4.8, Windows PowerShell and Microsoft YaHei are required. Setup is unsigned. System VC v14 x64 14.44.35211.0 or compatible newer comes first. If missing, explicitly choose Microsoft download or supply the pinned signed 14.52.37025.0 installer locally with offline trust. No VC bundled. AVIF unavailable. Own work is source-available under MITNC-1.0 (NO CLAUDE). Third-party terms apply separately.

## Release checks

After editing locked inputs, use Python 3.14.3 x64 from the source root. Run only in a clean isolated copy. Review all generated differences before committing.

    python -I -B automation/regenerate.py --archives ../archives --output ../proposal
    pwsh -NoProfile -File automation/build-offline.ps1 -Output ../verified -Archives ../archives
    python -I -B -X utf8 automation/preflight.py ../verified/visio-diagrams-2.6.0-windows-x64-offline.zip

生成步骤按引擎清单、CLI 固定摘要、CLI 清单、规则、冻结载荷、发行锁及源码清单顺序执行。构建和只读预检不会回填摘要。上传前必须通过实际 Setup 资源及自检、制图检查。运行环境需满足安装前置条件，包括系统 VC 和微软雅黑。预检不安装产品。失败诊断仅记录阶段、命令、退出码和输出长度，位于 %LOCALAPPDATA%\VisioDiagramsI24-Logs。
