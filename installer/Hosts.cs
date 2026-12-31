using System;
using System.Text;
using System.Linq;
using System.Collections.Generic;
using System.Security.Cryptography;
using System.IO;
using System.Diagnostics;
using System.Text.RegularExpressions;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;
using System.Web.Script.Serialization;

public class HostBinding
{
    public string Host, Scope, Config, Name, Command, Source, Fingerprint, Exe;
    public string[] Args;
    // Only our own generated stanza is persisted, never a copy of a host's config.
    public string Stanza;
    public bool CreatedFile, AddedLine;
}

public static class Hosts
{
    public const string Name = "visio_diagrams";
    static readonly UTF8Encoding Utf = new UTF8Encoding(false, true);
    static JavaScriptSerializer Js { get { return new JavaScriptSerializer { MaxJsonLength = 8388608 }; } }
    static void Need(bool ok,string msg) { if (!ok) throw new InvalidOperationException(msg); }
    static bool IsCodex(string host) {
        Need(host=="Codex" || host=="WorkBuddy","未知宿主");
        return host=="Codex";
    }
    public static string Config(string host) {
        string home=Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        if (!IsCodex(host)) return Path.Combine(home,".workbuddy","mcp.json");
        string dir=Environment.GetEnvironmentVariable("CODEX_HOME");
        if (String.IsNullOrEmpty(dir)) dir=Path.Combine(home,".codex");
        Need(Regex.IsMatch(dir,@"^[A-Za-z]:[\\/]"),"CODEX_HOME 不是本地绝对路径，请先确认 Codex 的用户配置位置。");
        return Path.Combine(Path.GetFullPath(dir),"config.toml");
    }
    public static string Find(string host) {
        bool cx=IsCodex(host);
        string file=cx?"codex.exe":"WorkBuddy-app.exe";
        var found=new List<string>();
        foreach (var p in Process.GetProcessesByName(Path.GetFileNameWithoutExtension(file))) {
            using (p) try { found.Add(p.MainModule.FileName); } catch {}
        }
        foreach (string dir in (Environment.GetEnvironmentVariable("PATH")??"").Split(';')) {
            try { string d=dir.Trim('"',' '); if (Regex.IsMatch(d,@"^[A-Za-z]:[\\/]")) found.Add(Path.Combine(d,file)); } catch {}
        }
        string apps=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if(cx) found.Add(Path.Combine(apps,"Microsoft","WindowsApps",file));
        foreach (var hive in new[]{Registry.CurrentUser,Registry.LocalMachine}) {
            try {
                using (var key=hive.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\App Paths\"+file))
                    if (key!=null) found.Add(Convert.ToString(key.GetValue(null)).Trim('"'));
                using (var key=hive.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall")) {
                    if(key==null) continue;
                    foreach(string id in key.GetSubKeyNames())
                        using(var app=key.OpenSubKey(id)) {
                            if(app==null || !Convert.ToString(app.GetValue("DisplayName")).StartsWith(host,StringComparison.OrdinalIgnoreCase)) continue;
                            string dir=Convert.ToString(app.GetValue("InstallLocation")).Trim('"');
                            if(Regex.IsMatch(dir,@"^[A-Za-z]:[\\/]")) found.Add(Path.Combine(dir,file));
                            found.Add(Convert.ToString(app.GetValue("DisplayIcon")).Split(',')[0].Trim('"'));
                        }
                }
            } catch {}
        }
        foreach (string f in found) try {
            if(!Regex.IsMatch(f,@"^[A-Za-z]:[\\/]") || !Path.GetFileName(f).Equals(file,StringComparison.OrdinalIgnoreCase) || !File.Exists(f)) continue;
            return cx?CliPath(f):f;
        } catch {}
        return "";
    }
    // Installed Codex desktop uses Codex.exe for its window and resources\codex.exe
    // for management. Invoking the former as a CLI could just open another window.
    static string CliPath(string exe) {
        string cli=Path.Combine(Path.GetDirectoryName(exe),"resources","codex.exe");
        return File.Exists(cli)?cli:exe;
    }
    static string Slash(string value) { return value.Replace('\\','/'); }
    public static HostBinding Make(string host,string payload,string workspace,string exe) {
        string root=Slash(Path.GetFullPath(payload)).TrimEnd('/');
        return new HostBinding {Host=host,Scope="当前用户",Config=Config(host),Name=Name,Exe=IsCodex(host)&&!String.IsNullOrEmpty(exe)?CliPath(exe):exe??"",
            Command=root+"/cli/engine/runtime/windows-x64/python.exe",
            Args=new[]{"-I","-B","-S","-X","utf8",root+"/mcp_server.py","--workspace",Slash(Path.GetFullPath(workspace))},
            Source=IsCodex(host)?"Codex CLI 用户配置":"WorkBuddy 自定义连接器（辅助）"};
    }
    static string Entry(HostBinding b) { return Js.Serialize(new {type="stdio",command=b.Command,args=b.Args}); }
    public static string Json(HostBinding b) { return "{\"mcpServers\":{\""+Name+"\":"+Entry(b)+"}}"; }
    static void Scope(HostBinding b) {
        Need(b.Name==Name && String.Equals(b.Config,Config(b.Host),StringComparison.OrdinalIgnoreCase),
             "宿主配置位置或记录已变化，请回到原宿主配置确认并手动撤销旧绑定。");
    }
    public static string Status(HostBinding b) {
        Scope(b);
        var raw=Read(b.Config);return raw==null?"absent":Inspect(b,Text(raw)).Status;
    }
    public static void Validate(HostBinding b) {
        Scope(b);
        CheckBinding(b);
    }
    public static HostBinding Connect(HostBinding desired,HostBinding prior) {
        Scope(desired); if(prior!=null) Scope(prior);
        return Update(desired,prior);
    }
    public static void Disconnect(HostBinding b) {
        Scope(b); Update(null,b);
    }
    public static void CheckNoReferences(string payload) {
        foreach(string host in new[]{"Codex","WorkBuddy"}) {
            string config=Config(host);
            string data=Text(Read(config));
            string path=Slash(Path.GetFullPath(payload)).TrimEnd('/')+"/";
            if (host=="WorkBuddy" && data.Trim().Length>0) {
                var json=HostJson.Parse(data);
                Need(!json.References(path),host+" 仍引用本安装目录，请在连接器中撤销后再卸载。");
            } else {
                Need(Slash(data.Replace("\\\\","\\")).IndexOf(path,StringComparison.OrdinalIgnoreCase)<0,
                     host+" 仍引用本安装目录，请在宿主中撤销后再卸载。");
            }
        }
    }

    static string Fingerprint(HostBinding b) {
        using(var h=SHA256.Create())
            return String.Concat(h.ComputeHash(Utf.GetBytes(b.Host+"\n"+b.Config+"\n"+Name+"\n"+Entry(b)+"\n"+b.Stanza)).Select(x=>x.ToString("x2")));
    }
    static bool Owner(HostBinding b) {
        return !String.IsNullOrEmpty(b.Fingerprint) && b.Fingerprint==Fingerprint(b);
    }
    const string Header="[mcp_servers."+Name+"]";
    static string Quote(string part) {
        Need(part!=null && part.IndexOfAny(new[]{'"','\r','\n','\0'})<0,"宿主启动参数无效。");
        return "\""+part+"\"";
    }
    // Only management verbs are run. Never print or persist Codex stdout/stderr.
    static string Codex(HostBinding b,string profile,params string[] args) {
        var info=new ProcessStartInfo {
            FileName=b.Exe,Arguments=String.Join(" ",args.Select(Quote)),
            UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true,
            WorkingDirectory=Path.GetTempPath(),StandardOutputEncoding=Utf,StandardErrorEncoding=Utf
        };
        info.EnvironmentVariables["CODEX_HOME"]=profile;
        using (var p=Process.Start(info)) {
            var output=p.StandardOutput.ReadToEndAsync();var error=p.StandardError.ReadToEndAsync();
            if(!p.WaitForExit(20000)) throw new IOException("Codex 管理命令超时。请关闭卡住的管理命令，再复检当前配置。");
            if (p.ExitCode!=0 && args[1]=="get" && error.Result.Contains("No MCP server named '"+Name+"' found")) return null;
            Need(p.ExitCode==0,"Codex 未能读取配置，请检查用户配置语法、版本和文件权限后重试。");
            return output.Result;
        }
    }
    static string Toml(HostBinding b) {
        // Ask this CLI to generate only its own stanza under an isolated CODEX_HOME.
        // Direct add/remove can reformat unrelated tables, and add replaces names.
        string tmp=Path.Combine(Path.GetTempPath(),"VD-mcp-"+Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tmp);
        try {
            var args=new[]{"mcp","add",Name,"--",b.Command}.Concat(b.Args);
            Codex(b,tmp,args.ToArray());
            string stanza=Text(Read(Path.Combine(tmp,"config.toml")));
            string expected=Header+"\ncommand = "+Quote(b.Command)+"\nargs = ["+
                String.Join(", ",b.Args.Select(Quote))+"]\n";
            Need(stanza.Replace("\r\n","\n")==expected,"Codex 生成的配置格式与已验证版本不同，已停止登记。");
            string result=Codex(b,tmp,"mcp","get","--json",Name);
            Need(result!=null && TransportMatches(b,result),"Codex 没有读回正确的制图参数。");
            return expected;
        } finally {
            // Remove only known files/directories in this new scratch profile.
            try {
                string f=Path.Combine(tmp,"config.toml");
                if(File.Exists(f)) File.Delete(f);
                string arg=Path.Combine(tmp,"tmp","arg0-windows");
                if(Directory.Exists(arg)) Directory.Delete(arg,false);
                if(Directory.Exists(Path.Combine(tmp,"tmp"))) Directory.Delete(Path.Combine(tmp,"tmp"),false);
                Directory.Delete(tmp,false);
            } catch(IOException) {}
        }
    }
    static bool TransportMatches(HostBinding b,string source) {
        var map=Js.Deserialize<Dictionary<string,object>>(source);
        var t=(Dictionary<string,object>)map["transport"];
        var args=(System.Collections.IEnumerable)t["args"];
        return map["name"] as string==Name && (bool)map["enabled"] && t["type"] as string=="stdio"
               && t["command"] as string==b.Command && args.Cast<string>().SequenceEqual(b.Args);
    }
    static void CheckBinding(HostBinding b) {
        Need(Inspect(b,Text(Read(b.Config))).Status=="owned","登记不存在或配置已变更，请复核宿主中的服务。");
        if(IsCodex(b.Host)) {
            string result=Codex(b,Path.GetDirectoryName(b.Config),"mcp","get","--json",Name);
            Need(result!=null && TransportMatches(b,result),"Codex 未读回准确的安装路径和工作区，请检查配置范围。");
        }
    }
    class Edit {
        public string Status="absent";
        public int Start,Length,Cut,CutLength;
        public string Prefix="";
        public string Remove(string text) { return text.Remove(Cut,CutLength); }
        public string Put(string text,string value) { return text.Remove(Start,Length).Insert(Start,Prefix+value); }
    }
    static Edit Inspect(HostBinding b,string text) {
        if(!IsCodex(b.Host)) return InspectWB(b,text);
        bool known=Owner(b);
        var named=Regex.Matches(text,@"(?im)^[ \t]*(?:\[[ \t]*)?[""']?mcp_servers[""']?[ \t]*\.[ \t]*[""']?"+Name+@"[""']?(?=[\s.\]=])");
        if(named.Count==0) return new Edit{Start=text.Length,Prefix=(text=="" || text.EndsWith("\n"))?"":"\n"};
        var item=new Edit{Status=known?"changed":"conflict"};
        if(!known || named.Count!=1 || String.IsNullOrEmpty(b.Stanza)) return item;
        int at=named[0].Index;
        if(!text.Substring(at).StartsWith(b.Stanza,StringComparison.Ordinal) || !b.Stanza.StartsWith(Header+"\n",StringComparison.Ordinal)) return item;
        string tail=text.Substring(at+b.Stanza.Length);
        foreach(var line in tail.Split('\n')) {
            string trim=line.Trim();
            if(trim.StartsWith("[")) break;
            if(trim!="" && !trim.StartsWith("#")) return item;
        }
        item.Start=item.Cut=at;item.Length=item.CutLength=b.Stanza.Length;
        if(b.AddedLine && at>0 && text[at-1]=='\n' && tail.Length==0) { item.Cut--;item.CutLength++; }
        item.Status="owned";return item;
    }
    static Edit InspectWB(HostBinding b,string text) {
        var doc=HostJson.Parse(text);
        var servers=doc.Member("mcpServers");
        Need(servers!=null && servers.Key=="mcpServers" && servers.Object,"WorkBuddy 当前配置格式无法确认，请在连接器管理内检查 mcpServers。");
        var item=servers.Member(Name);
        if(item==null) return new Edit{Start=servers.Start+1,Prefix="\""+Name+"\":"};
        bool known=Owner(b);
        var edit=new Edit{Status=known?"changed":"conflict"};
        if(!known || item.Key!=Name || !item.Object || item.Children.Count!=3) return edit;
        var args=item.Member("args");
        if(item.Member("type")==null || item.Member("type").Key!="type" || item.Member("type").Value!="stdio" || item.Member("command")==null || item.Member("command").Key!="command" ||
           item.Member("command").Value!=b.Command || args==null || args.Key!="args" || !args.Array ||
           !args.Children.Select(x=>x.Value).SequenceEqual(b.Args)) return edit;
        edit.Status="owned";edit.Start=item.Start;edit.Length=item.End-item.Start;edit.Cut=item.KeyStart;
        int end=item.End,i=servers.Children.IndexOf(item);
        if(i+1<servers.Children.Count) end=text.IndexOf(',',end)+1;
        else if(i>0) edit.Cut=text.IndexOf(',',servers.Children[i-1].End);
        edit.CutLength=end-edit.Cut;return edit;
    }
    const string EmptyWB="{\"mcpServers\":{}}";
    internal static HostBinding Update(HostBinding desired,HostBinding prior) {
        var b=desired??prior;
        bool cx=IsCodex(b.Host);
        Need(prior==null || prior.Host==b.Host && prior.Config==b.Config,"配置路径已变化，先核对原服务。");
        Need(prior==null || Owner(prior),"缺少有效的登记所有权记录，已保留原配置。");
        if(desired!=null) {
            Need(Path.IsPathRooted(b.Exe) && File.Exists(b.Exe) &&
                 (cx?Path.GetFileName(b.Exe).Equals("codex.exe",StringComparison.OrdinalIgnoreCase):
                 Regex.IsMatch(Path.GetFileName(b.Exe),@"(?i)^WorkBuddy(?:-app)?\.exe$")),
                 "未发现 "+b.Host+"，请指定正确的宿主程序后再试。");
        }
        byte[] before=Read(b.Config);
        string text=before==null&&!cx ? EmptyWB : Text(before);
        Edit edit=Inspect(prior??desired,text);
        Need(edit.Status!="changed","登记项的内容、权限或参数已变更。已保留原项，请在相应宿主中核对并手动移除后再操作。");
        Need(edit.Status!="conflict","同名服务已存在且不属于此安装。不会覆盖或撤销，请先在宿主中处理同名冲突。");
        if(desired==null && edit.Status=="absent") return null;
        if(cx && (desired!=null || File.Exists(b.Exe))) {
            var listed=Codex(b,Path.GetDirectoryName(b.Config),"mcp","get","--json",Name);
            Need(edit.Status=="owned" ? listed!=null && TransportMatches(prior,listed) : listed==null,
                 "Codex 当前读取的服务与登记记录不一致，无法安全更新。");
        }
        if(desired!=null && edit.Status=="owned" && Entry(prior)==Entry(desired)) return prior;
        string next;
        if(desired==null) {
            next=edit.Remove(text);
            if(b.CreatedFile && next==(cx?"":EmptyWB)) next=null;
        } else {
            var result=Js.Deserialize<HostBinding>(Js.Serialize(desired));
            result.Stanza=cx?Toml(b):null;
            result.CreatedFile=before==null || edit.Status=="owned" && prior.CreatedFile;
            result.AddedLine=cx && (edit.Status=="owned"?prior.AddedLine:edit.Prefix.Length!=0);
            result.Fingerprint=Fingerprint(result);
            string val=cx?result.Stanza:Entry(result);
            if(!cx && edit.Status=="absent" && HostJson.Parse(text).Member("mcpServers").Children.Count!=0) val+=",";
            next=edit.Put(text,val);
            Need(Inspect(result,next).Status=="owned","生成的登记项未能通过自检。");
            desired=result;
        }
        byte[] after=Encode(before,next);
        Commit(b.Config,before,after);
        try {
            if(desired!=null) CheckBinding(desired);
            else { var current=Read(b.Config);
                Need(current==null || Inspect(b,Text(current)).Status=="absent","未能确认撤销。");
            }
        } catch {
            try { Commit(b.Config,after,before); }
            catch { throw new IOException("宿主复检时配置已变化，未覆盖并发修改，请在宿主内核对 visio_diagrams 的实际状态。"); }
            throw;
        }
        return desired;
    }

    // Hold a non-shared handle across re-read, compare and commit. A stale snapshot
    // can never replace someone else's edit or serve as a rollback over new changes.
    static void Parents(string file) {
        for(var p=Path.GetFullPath(file);p!=null;p=Path.GetDirectoryName(p)) {
            try { Need((File.GetAttributes(p)&FileAttributes.ReparsePoint)==0,"宿主配置路径包含重解析点。请在宿主中手动管理。"); }
            catch(FileNotFoundException) {} catch(DirectoryNotFoundException) {}
        }
    }
    [StructLayout(LayoutKind.Sequential)] struct FileInfoNative {
        public uint attr,create1,create2,access1,access2,write1,write2,volume,size1,size2,links,index1,index2;
    }
    [DllImport("kernel32.dll",SetLastError=true)]
    static extern bool GetFileInformationByHandle(SafeFileHandle file,out FileInfoNative info);
    static byte[] Bytes(FileStream s) {
        FileInfoNative info;
        Need(GetFileInformationByHandle(s.SafeFileHandle,out info) && (info.attr&1024)==0 && info.links==1,"无法确认宿主配置为独立文件。");
        Need(s.Length<=8388608,"宿主配置过大，已停止自动修改。");
        using(var ms=new MemoryStream()) {s.CopyTo(ms);return ms.ToArray();}
    }
    static byte[] Read(string file) {
        Parents(file);
        try { using(var s=new FileStream(file,FileMode.Open,FileAccess.Read,FileShare.Read)) return Bytes(s); }
        catch(FileNotFoundException) {return null;} catch(DirectoryNotFoundException) {return null;}
    }
    static string Text(byte[] raw) {
        if(raw==null) return "";
        string s=Utf.GetString(raw);
        return s.StartsWith("\uFEFF",StringComparison.Ordinal)?s.Substring(1):s;
    }
    static byte[] Encode(byte[] before,string text) {
        if(text==null) return null;
        return Utf.GetBytes((before!=null && before.Take(3).SequenceEqual(new byte[]{239,187,191})?"\uFEFF":"")+text);
    }
    static void Write(FileStream s,byte[] data,int skip) {
        s.Position=skip;s.Write(data,skip,data.Length-skip);s.SetLength(data.Length);s.Flush(true);
    }
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
    static extern SafeFileHandle CreateFile(string path,uint access,uint share,IntPtr security,uint mode,uint flags,IntPtr template);
    [DllImport("kernel32.dll",SetLastError=true)]
    static extern bool SetFileInformationByHandle(SafeFileHandle handle,int cls,ref int value,uint length);
    internal static void Commit(string file,byte[] original,byte[] replacement) {
        Parents(file);
        if(original==null) {
            Directory.CreateDirectory(Path.GetDirectoryName(file));
            Parents(file);
            using(var fs=new FileStream(file,FileMode.CreateNew,FileAccess.Write,FileShare.None)) Write(fs,replacement,0);
            return;
        }
        using(var h=CreateFile(file,0x80000000u|(replacement==null?0x10000u:0x40000000u),0,IntPtr.Zero,3,0x200000u,IntPtr.Zero)) {
            Need(!h.IsInvalid,"配置已占用或不可写。请保存宿主中的修改并关闭设置页后重试。");
            using(var fs=new FileStream(h,replacement==null?FileAccess.Read:FileAccess.ReadWrite)) {
                Need(Bytes(fs).SequenceEqual(original),"配置出现并发更改，未覆盖。请复检后重试。");
                if(replacement==null) {
                    // Delete only a file this installation created, by the same locked handle.
                    int del=1;
                    Need(SetFileInformationByHandle(h,4,ref del,4),"无法撤销本次创建的配置文件。");
                } else {
                    int n=0;while(n<original.Length && n<replacement.Length && original[n]==replacement[n]) n++;
                    try { Write(fs,replacement,n); }
                    catch { Write(fs,original,n);throw; }
                }
            }
        }
    }

    // Keep byte ranges for surgical edits. Reject duplicate keys and malformed JSON;
    // no reserialization of the rest of WorkBuddy's settings.
    class HostJson {
        public bool Object,Array;
        public string Key,Value;
        public int KeyStart,Start,End;
        public readonly List<HostJson> Children=new List<HostJson>();
        public HostJson Member(string key) { return Children.FirstOrDefault(v=>String.Equals(key,v.Key,StringComparison.OrdinalIgnoreCase)); }
        public bool References(string path) {
            return (Value!=null && Slash(Value).IndexOf(path,StringComparison.OrdinalIgnoreCase)>=0) || Children.Any(v=>v.References(path));
        }
        public static HostJson Parse(string text) {
            var p=new Parser(text);
            var root=p.Node(0);
            Check(root.Object && p.Next()=='\0' && p.At==text.Length);
            return root;
        }
        static void Check(bool ok) {Need(ok,"WorkBuddy 配置损坏或键名重复。已停止修改，请在连接器管理中检查。");}
        class Parser {
            string text;
            public int At;
            public Parser(string s) {text=s;}
            public char Next() {
                while(At<text.Length && " \t\r\n".IndexOf(text[At])>=0) At++;
                return At<text.Length?text[At]:'\0';
            }
            string Str() {
                Check(Next()=='"');int pos=At++;
                while(At<text.Length) {
                    char c=text[At++];Check(c>31);
                    if(c=='"') return Js.Deserialize<string>(text.Substring(pos,At-pos));
                    if(c=='\\') {
                        Check(At<text.Length && "\"\\/bfnrtu".IndexOf(text[At])>=0);
                        if(text[At++]=='u') for(int i=0;i<4;i++) Check(At<text.Length && Uri.IsHexDigit(text[At++]));
                    }
                }
                Check(false);return null;
            }
            public HostJson Node(int depth) {
                Check(depth<64);char c=Next();
                var item=new HostJson{Start=At,Object=c=='{',Array=c=='['};
                if(item.Object||item.Array) {
                    At++;char close=item.Object?'}':']';
                    var keys=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    if(Next()!=close) for(;;) {
                        Next();int start=At;string key=null;
                        if(item.Object) {key=Str();Check(keys.Add(key)&&Next()==':');At++;}
                        var value=Node(depth+1);value.Key=key;value.KeyStart=start;item.Children.Add(value);
                        if(Next()==close) break;
                        Check(Next()==',');At++;
                    }
                    At++;
                } else if(c=='"') item.Value=Str();
                else {
                    while(At<text.Length && ",]} \r\n\t".IndexOf(text[At])<0) At++;
                    Check(Regex.IsMatch(text.Substring(item.Start,At-item.Start),@"^(?:true|false|null|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)$"));
                }
                item.End=At;return item;
            }
        }
    }
}

