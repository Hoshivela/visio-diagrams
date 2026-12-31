Windows x64 离线制图引擎（装配后）
从 engine 目录运行。仅使用可信请求，输入、输出均放程序目录外。需要本机微软雅黑常规和粗体，系统字体不随包复制。Pillow 的 ImageFont.py 另含 Aileron Regular 子集及 courB08 位图资源。
核心许可见 licenses/Core.txt。诊断用 SelfCheck.cmd，不代表制图或原生编辑验收。
默认在 %LOCALAPPDATA%\visio-diagrams\I1.1\随机编号 下创建独立结果，屏幕会打印具体路径。
也可在 PowerShell 当前解压根执行
.\SelfCheck.cmd --out "D:\验证 结果\首次自检"
可更换路径，最后一级必须是不存在的新目录，且位于程序目录之外。

查看 SUCCESS.json 和 controller\sample.png。只有返回 0 且存在本次成功收据才算自检通过。
子任务的普通文件读写、受限导入和图像结果分别保存在 plain 与 image 目录。
失败请查屏幕阶段、退出码及已建输出中的 FAILURE.json。9 为启动前缺少关键文件，
10 为启动环境或清单异常，12 为输出冲突，14 为字面或图像问题，17/18 为子进程超时或出错。
勿从系统补拷 DLL。缺文件请核对来源并重新完整展开。缺少微软雅黑常规、粗体或所需字形时中文自检将阻断。

CPython 3.14.3 embeddable AMD64，标准库按原字节展开，PYD 放入 DLLs，调整 python314._pth。
官方许可位于 runtime/windows-x64/LICENSE.txt。Pillow 12.2.0 官方 wheel 展开后仅移除 _avif.cp314-win_amd64.pyd 并同步 RECORD，AVIF 不可用；保留上游通知不代表相应编解码器仍可用，许可见
runtime/windows-x64/vendor/site-packages/pillow-12.2.0.dist-info/licenses/LICENSE。
两份原始文件的官方来源与锁定摘要见 sources.json。所有上游权利声明继续有效。

离线且缺少 VC 时须另备安装程序和有效的本地信任链。无 AVIF。Windows x64 必须有共享 Microsoft VC v14 x64 14.44.35211.0 或更新的兼容版。介质不含该运行库和安装程序。满足条件时不联网。缺失时请自备经核实的官方 VC_redist.x64.exe（可放 Setup.exe 旁 prerequisites 子目录并手选），或明确选择从 https://aka.ms/vc14/vc_redist.x64.exe 下载。当前仅接受微软签名 14.52.37025.0 指定摘要，变更后需维护者重新核对来源、版本、身份和签名并更新 Vc.cs 与构建锁。离线信任链不足时停止。共享组件可能影响其他程序，请本人处理条款、UAC 和必要重启，重启后再运行 Setup。回滚及卸载均保留系统组件。
