# 随包组件
[来源与摘要](mcp/cli/engine/sources.json) · [调整记录](mcp/cli/engine/README.txt)
安装载荷 cli/engine/runtime/windows-x64 下 LICENSE.txt 为 CPython 3.14.3 及其附带声明，vendor/site-packages/pillow-12.2.0.dist-info/licenses/LICENSE 为 Pillow 12.2.0 和随附声明。两者全文也在安装介质许可说明.txt。ImageFont.py 中的 Aileron 和 courB08 资源见 Pillow 和 Core.txt 声明。系统微软雅黑和构建编译器不随包分发。

Expat 和 courB08 补充声明见 [Core.txt](mcp/cli/engine/licenses/Core.txt) 末尾及介质许可说明。

离线且缺少 VC 时须另备安装程序和有效的本地信任链。无 AVIF。Windows x64 必须有共享 Microsoft VC v14 x64 14.44.35211.0 或更新的兼容版。介质不含该运行库和安装程序。满足条件时不联网。缺失时请自备经核实的官方 VC_redist.x64.exe（可放 Setup.exe 旁 prerequisites 子目录并手选），或明确选择从 https://aka.ms/vc14/vc_redist.x64.exe 下载。当前仅接受微软签名 14.52.37025.0 指定摘要，变更后需维护者重新核对来源、版本、身份和签名并更新 Vc.cs 与构建锁。离线信任链不足时停止。共享组件可能影响其他程序，请本人处理条款、UAC 和必要重启，重启后再运行 Setup。回滚及卸载均保留系统组件。

## Bundled notices / 随附声明

See automation/runtime.lock.json for per-file SHA-256 values and exclusions. The slim runtime omits the AVIF extension and private VC DLLs. For FreeType 2.14.3 we use the FreeType License (FTL). The installer includes both HarfBuzz 13.2.1 notices (Old MIT and Microsoft ms-use MIT) for the font module and WebP 1.6.0 COPYING and PATENTS for WebP and SharpYUV, including possible TIFF use. These notices cover possible static links. Exact retained objects are unknown without the wheel producer’s link map. They do not change the license of our code.
