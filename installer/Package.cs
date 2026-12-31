using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

public static class Package {
    public const string Digest=Release.Digest;
    const string ListHash=Release.ListHash;
    public const string Python=@"cli\engine\runtime\windows-x64\python.exe";
    public static readonly UTF8Encoding Utf=new UTF8Encoding(false,true);
    public static JavaScriptSerializer Json {get{return new JavaScriptSerializer{MaxJsonLength=8388608};}}
    public static readonly string Exe=typeof(Package).Assembly.Location;
    public static string Hash(Stream s){using(var sh=SHA256.Create())return BitConverter.ToString(sh.ComputeHash(s)).Replace("-","").ToLowerInvariant();}
    public static string Sha(string p){using(var f=File.OpenRead(p))return Hash(f);}
    public static void Require(bool good,string msg){if(!good)throw new InvalidOperationException(msg);}
    public static bool Same(string a,string b){return String.Equals(a,b,StringComparison.OrdinalIgnoreCase);}
    public static bool Under(string a,string b){return Same(a,b)||a.StartsWith(b.TrimEnd('\\')+"\\",StringComparison.OrdinalIgnoreCase);}
    public static void Separate(string a,string b){Require(!Under(a,b)&&!Under(b,a),"程序、图纸、管理记录必须使用互不包含的独立目录。");}
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]static extern uint GetFileAttributes(string path);
    public static bool Safe(string p){
        uint attr=GetFileAttributes(p);
        if(attr==0xffffffff){int e=Marshal.GetLastWin32Error();Require(e==2||e==3,"无法安全访问 "+p+"（系统错误 "+e+"）。");return false;}
        Require((attr&1024)==0,"路径经过链接或目录联接，请改用普通本地文件夹。\n"+p);
        return true;
    }
    static void Component(string c){
        Require(c.Length>0&&c==c.TrimEnd(' ','.')&&!c.StartsWith("--")&&c.IndexOfAny(Path.GetInvalidFileNameChars())<0&&
            !Regex.IsMatch(c,@"^(CON|PRN|AUX|NUL|CLOCK\$|COM[0-9¹²³]|LPT[0-9¹²³]) *(?:\.|$)",RegexOptions.IgnoreCase),"目录名不合法，请换用简短的普通文件夹名。");
    }
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)]static extern uint GetLongPathName(string path,StringBuilder name,uint size);
    public static string PathCheck(string input,int limit){
        Require(!String.IsNullOrEmpty(input)&&Regex.IsMatch(input,@"^[A-Za-z]:[\\/]")&&!Regex.IsMatch(input,@"[\x00-\x1f%!""&|<>^()*?]"),"请用本地绝对路径。目录支持中文和空格，不支持命令特殊字符。");
        string p=input.Replace('/','\\').TrimEnd('\\');
        Require(p.Length>=4&&p.Length<=limit,"请选择非根目录且不超过 "+limit+" 个字符的本地路径。");
        string part=p.Substring(0,3);
        var drive=new DriveInfo(part);
        Require(drive.DriveType==DriveType.Fixed&&drive.IsReady,"请选择可用的本地固定磁盘。");
        foreach(string c in p.Substring(3).Split('\\')){
            Component(c); part=Path.Combine(part,c);
            if(Safe(part)){
                Require(Directory.Exists(part),"路径上有同名文件。");
                var b=new StringBuilder(520);
                Require(GetLongPathName(part,b,520)>0&&Same(part,b.ToString()),"请用完整的实际路径，避免短文件名。");
            }
        }
        Require(Same(Path.GetFullPath(p),p),"路径不明确，请重新选择。");
        return p;
    }
    public static void Probe(string path,long mb){
        string dir=path;
        while(!Directory.Exists(dir))dir=Path.GetDirectoryName(dir);
        Require(new DriveInfo(Path.GetPathRoot(dir)).AvailableFreeSpace>=mb*1048576,"可用空间不足，请换盘或清理空间。");
        var p=Path.Combine(dir,".vd-"+Guid.NewGuid().ToString("N"));
        using(var f=new FileStream(p,FileMode.CreateNew,FileAccess.ReadWrite,FileShare.None,512,FileOptions.DeleteOnClose))f.WriteByte(1);
    }
    public static void EnsureDir(string p){Directory.CreateDirectory(p);PathCheck(p,205);}
    public static void Empty(string p){if(Safe(p)&&Directory.Exists(p)&&!Directory.EnumerateFileSystemEntries(p).Any())Directory.Delete(p,false);}
    static Stream Resource(string n){var s=typeof(Package).Assembly.GetManifestResourceStream(n);Require(s!=null,"安装介质不完整。");return s;}
    public static Dictionary<string,string> Open(string target){
        var entries=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
        using(var f=Resource("frozen")){
            Require(f.Length==Release.PayloadBytes&&Hash(f)==Digest,"内置 ZIP 摘要不符，请重新取得完整安装包。");
            f.Position=0;
            using(var z=new ZipArchive(f,ZipArchiveMode.Read)){
                Require(z.Entries.Count==Release.Files,"文件数量错误。");
                using(var m=z.GetEntry("SHA256SUMS.txt").Open())Require(Hash(m)==ListHash,"文件清单损坏。");
                using(var reader=new StreamReader(z.GetEntry("SHA256SUMS.txt").Open(),Utf)){
                    for(string line;(line=reader.ReadLine())!=null;){
                        Require(Regex.IsMatch(line,@"^[a-f0-9]{64}  .+"),"清单格式错误。");
                        entries.Add(line.Substring(66),line.Substring(0,64));
                    }
                }
                entries.Add("SHA256SUMS.txt",ListHash);
                Require(entries.Count==Release.Files,"清单项数不符。");
                var used=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                foreach(var e in z.Entries){
                    string k=e.FullName;
                    Require(used.Add(k)&&entries.ContainsKey(k)&&!k.Contains("\\")&&((e.ExternalAttributes>>16)&61440)!=40960&&(e.ExternalAttributes&1024)==0,"非法载荷条目。");
                    foreach(string c in k.Split('/'))Component(c);
                    if(target==null)continue;
                    string dst=Path.GetFullPath(Path.Combine(target,k));
                    Require(Under(dst,target),"载荷路径越界。");
                    string parent=Path.GetDirectoryName(dst);
                    Guard(target,dst);Directory.CreateDirectory(parent);Guard(target,dst);
                    using(var from=e.Open())using(var to=new FileStream(dst,FileMode.CreateNew,FileAccess.Write,FileShare.None))from.CopyTo(to);
                    File.SetLastWriteTime(dst,e.LastWriteTime.LocalDateTime);
                }
            }
        }
        if(target!=null)Verify(target,entries);
        return entries;
    }
    public static void Guard(string root,string f){
        Require(Under(f,root),"路径超出受管范围。");
        for(string s=f;;s=Path.GetDirectoryName(s)){Safe(s);if(Same(s,root))break;}
    }
    public static IEnumerable<string> Tree(string root){
        if(!Safe(root))yield break;
        foreach(string p in Directory.GetFileSystemEntries(root)){
            Safe(p);
            if(Directory.Exists(p)){foreach(string child in Tree(p))yield return child;}
            else yield return p;
        }
    }
    public static void Verify(string root,Dictionary<string,string> hashes){
        int n=0;
        foreach(string f in Tree(root)){
            string k=f.Substring(root.Length+1).Replace('\\','/');
            Require(hashes.ContainsKey(k)&&hashes[k]==Sha(f),"载荷存在未知或已更改文件，请保留并核查。\n"+k);
            n++;
        }
        Require(n==Release.Files,"载荷缺件，请从原安装介质修复。");
    }
    // Only remove named, unchanged files. Unknown data and nonempty folders stay.
    public static void Prune(string root,Dictionary<string,string> hashes){
        if(!Safe(root))return;
        var dirs=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach(var e in hashes){
            string p=Path.GetFullPath(Path.Combine(root,e.Key));Guard(root,p);
            if(File.Exists(p)&&Sha(p)==e.Value)File.Delete(p);
            for(string dir=Path.GetDirectoryName(p);Under(dir,root);dir=Path.GetDirectoryName(dir)){
                dirs.Add(dir);if(Same(dir,root))break;
            }
        }
        foreach(var dir in dirs.OrderByDescending(s=>s.Length))Empty(dir);
        Empty(root);
    }
    static string Canon(object v){
        var d=v as IDictionary<string,object>;
        if(d!=null)return "{"+String.Join(",",d.Keys.OrderBy(k=>k,StringComparer.Ordinal).Select(k=>Json.Serialize(k)+":"+Canon(d[k])))+"}";
        if(v is IList)return "["+String.Join(",",((IList)v).Cast<object>().Select(Canon))+"]";
        return Json.Serialize(v);
    }
    static readonly object InputGate=new object();
    static Process Start(string cwd,string file,string args){
        var psi=new ProcessStartInfo(file,args){WorkingDirectory=cwd,UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true,RedirectStandardInput=true,StandardOutputEncoding=Utf,StandardErrorEncoding=Utf};
        // Framework 4.8 constructs the redirected writer from Console.InputEncoding.
        // With a UTF-8 BOM it writes the preamble before our first JSON-RPC line.
        if(!args.Contains("mcp_server.py"))return Process.Start(psi);
        lock(InputGate){
            var encoding=Console.InputEncoding;
            if(encoding.CodePage!=Utf.CodePage || encoding.GetPreamble().Length==0)return Process.Start(psi);
            try{
                Console.InputEncoding=Utf;
                return Process.Start(psi);
            }finally{Console.InputEncoding=encoding;}
        }
    }
    // Drain both pipes independently. Never retain more than the protocol limit.
    static async Task<string> ReadBounded(StreamReader reader,bool line){
        var text=new StringBuilder();
        var buffer=new char[line?1:4096];
        bool overflow=false;
        for(;;){
            int count=await reader.ReadAsync(buffer,0,buffer.Length).ConfigureAwait(false);
            if(count==0 || (line && buffer[0]=='\n')){
                if(overflow)throw new InvalidDataException();
                return text.ToString();
            }
            if(text.Length+count>1048576)overflow=true;
            if(!overflow)text.Append(buffer,0,count);
        }
    }
    static string ReadResult(Task<string> task,int timeout){
        if(!task.Wait(timeout))throw new TimeoutException();
        return task.Result;
    }
    static void End(Process proc){
        proc.StandardInput.Close();
        if(!proc.WaitForExit(90000))throw new TimeoutException();
    }
    static string Stage(string raw){
        try{
            var result=Json.Deserialize<Dictionary<string,object>>(raw);
            var error=(Dictionary<string,object>)result["error"];
            var stage=error["stage"] as string;
            if(new[]{"manifest_read","manifest_mismatch","engine_start","doctor","verify","path","output","cli"}.Contains(stage))return stage;
        }catch(Exception){}
        return String.IsNullOrWhiteSpace(raw)?"empty_output":"invalid_response";
    }
    static string Record(string command,string stage,string exit,int stdout,int stderr){
        string id=Guid.NewGuid().ToString("N");
        try{
            string dir=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"VisioDiagramsI24-Logs");
            EnsureDir(dir);
            using(var file=new FileStream(Path.Combine(dir,id+".json"),FileMode.CreateNew,FileAccess.Write,FileShare.Read)){
                var bytes=Utf.GetBytes(Json.Serialize(new{utc=DateTime.UtcNow.ToString("o"),version=Release.Display,command,stage,exit,stdoutChars=stdout,stderrChars=stderr}));
                file.Write(bytes,0,bytes.Length);
            }
            return "\n诊断：%LOCALAPPDATA%\\VisioDiagramsI24-Logs\\"+id+".json";
        }catch(Exception){return "\n诊断文件未能保存。";}
    }
    static void Probe(string command,string cwd,string py,string args,Action<Process> exchange){
        Process proc=null;
        string stage="process_start",exit="unknown";
        int output=-1,error=-1;
        try{
            proc=Start(cwd,py,args);
            stage="process_error";
            var stderr=ReadBounded(proc.StandardError,false);
            var stdout=command=="MCP"?null:ReadBounded(proc.StandardOutput,false);
            if(exchange!=null){stage="invalid_response";exchange(proc);}
            if(stdout==null)stdout=ReadBounded(proc.StandardOutput,false);
            End(proc);
            exit=proc.ExitCode.ToString();
            string raw=ReadResult(stdout,5000);
            output=raw.Length;
            error=ReadResult(stderr,5000).Length;
            if(proc.ExitCode!=0){
                stage=command=="MCP"?"process_error":Stage(raw);
                if(stage=="invalid_response" && error>0)stage="process_error";
                throw new InvalidOperationException();
            }
            if(error!=0){stage="unexpected_stderr";throw new InvalidDataException();}
            if(command=="MCP"){
                Require(output==0,"unexpected trailing response");
                return;
            }
            stage=String.IsNullOrWhiteSpace(raw)?"empty_output":"invalid_response";
            var r=Json.Deserialize<Dictionary<string,object>>(raw);
            Require((bool)r["ok"]&&(int)r["exit_code"]==0&&(string)r["command"]==command&&r["elapsed_ms"]!=null&&r["request_id"] is string,"CLI");
        }catch(Exception ex){
            if(proc!=null)try{
                if(!proc.HasExited)proc.Kill();
                else exit=proc.ExitCode.ToString();
            }catch(Exception){}
            if(ex is TimeoutException)stage="timeout";
            if(ex is AggregateException)stage=ex.GetBaseException() is InvalidDataException?"output_limit":"stream_error";
            string reason=stage=="manifest_mismatch"?"引擎清单与程序版本不匹配":
                stage=="manifest_read"?"引擎清单不可读":stage=="timeout"?"子进程超时":
                stage=="invalid_response"?"返回格式异常":stage=="empty_output"?"无输出":"子进程检查失败";
            throw new InvalidOperationException(command+" · "+reason+" ("+stage+")，退出码 "+exit+Record(command,stage,exit,output,error));
        }finally{if(proc!=null)proc.Dispose();}
    }
    static string Receive(Process proc){
        string line=ReadResult(ReadBounded(proc.StandardOutput,true),40000);
        Require(!String.IsNullOrEmpty(line),"empty MCP response");return line;
    }
    public static string Test(string p,string w,string diag,Action<string> log){
        string py=Path.Combine(p,Python);
        foreach(string cmd in new[]{"version","capabilities","doctor"}){
            string args="-I -B -S -X utf8 \""+Path.Combine(p,@"cli\cli.py")+"\" "+cmd+" --json"+(cmd=="doctor"?" --out \""+diag+"\"":"");
            Probe(cmd,p,py,args,null);
            log("CLI "+cmd+"    PASS");
        }
        string version=null;
        Probe("MCP",p,py,"-I -B -S -X utf8 \""+Path.Combine(p,"mcp_server.py")+"\" --workspace \""+w+"\"",proc=>{
            proc.StandardInput.WriteLine(@"{""jsonrpc"":""2.0"",""id"":1,""method"":""initialize"",""params"":{""clientInfo"":{""name"":""setup"",""version"":"""+Release.Display+@"""},""capabilities"":{},""protocolVersion"":""2025-06-18""}}");
            proc.StandardInput.Flush();
            var hello=Json.Deserialize<Dictionary<string,object>>(Receive(proc));
            log("MCP initialize response id="+(hello.ContainsKey("id") && hello["id"] is int?(int)hello["id"]:-1));
            var info=(Dictionary<string,object>)((Dictionary<string,object>)hello["result"])["serverInfo"];
            version=(string)info["version"];
            Require((int)hello["id"]==1&&version==Release.Display&&(string)info["name"]=="visio-diagrams"&&
                    (string)((Dictionary<string,object>)hello["result"])["protocolVersion"]=="2025-06-18","实际服务版本不匹配。");
            proc.StandardInput.WriteLine(@"{""jsonrpc"":""2.0"",""method"":""notifications/initialized""}");
            proc.StandardInput.WriteLine(@"{""jsonrpc"":""2.0"",""id"":2,""method"":""tools/list"",""params"":{}}");
            proc.StandardInput.Flush();
            var tools=Json.Deserialize<Dictionary<string,object>>(Receive(proc));
            using(var stream=Resource("tools")){
                Require(stream.Length==Release.ToolsBytes&&Hash(stream)==Release.ToolsHash,"工具声明摘要不符。");
                stream.Position=0;
                using(var sr=new StreamReader(stream,Utf)){
                    Require((int)tools["id"]==2&&Canon(tools["result"])==Canon(Json.DeserializeObject(sr.ReadToEnd())),"MCP 六工具声明与冻结清单不一致。");
                }
            }
        });
        log("MCP "+version+"    PASS    6/6    initialize · tools/list");return version;
    }
}
