using System;
using System.Diagnostics;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using System.Threading;
using System.Text;

public class Installation {
    public string Id,Root,Work,ManagerHash,Link,LinkHash,Service,Installer,Revision,Digest;
    public bool RootExisted;
    public string Removal;
    public Dictionary<string,string> Files;
    public Dictionary<string,HostBinding> Bindings=new Dictionary<string,HostBinding>();
    public List<string> History=new List<string>();
}
public class Store {
    readonly string data,file,shortcut,key;
    public Installation State;
    public Action<string> Report=delegate{};
    string stamp;
    public string Payload{get{return Path.Combine(State.Root,"payload");}}
    public string Manager{get{return Path.Combine(State.Root,"Manage.exe");}}
    public string Record{get{return file;}}
    public static Store User(){
        return new Store(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"VisioDiagramsI24"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs),"Visio 图纸管理.lnk"),
            @"Software\Microsoft\Windows\CurrentVersion\Uninstall\VisioDiagrams.I24");
    }
    public Store(string folder,string link,string registryPath){
        data=folder;file=Path.Combine(data,"install.json");shortcut=link;key=registryPath;
        Package.PathCheck(data,160);
        if(Package.Safe(file)){
            stamp=Package.Sha(file);State=Package.Json.Deserialize<Installation>(File.ReadAllText(file,Package.Utf));
            Package.Require(State!=null&&State.Installer==Release.Display&&State.Revision==Release.Display&&State.Service==Release.Display&&State.Digest==Package.Digest&&State.Link==link&&State.Bindings!=null&&State.Files!=null&&State.Files.Count==Release.Files,
                "管理记录与本版不匹配，未更改。旧版请从原管理入口卸载后再安装。若归属不明，请保留现场并核对来源。");
            Paths(State.Root,State.Work,false);
            Owner();
        }
    }
    static string Id(){return Guid.NewGuid().ToString("N");}
    string Marker{get{return Path.Combine(State.Root,".vd-install");}}
    void Owner(){
        Package.PathCheck(State.Root,105);
        Package.Require(Package.Safe(Marker)&&File.ReadAllText(Marker)==State.Id&&State.Id.Length==32,"无法确认安装标记，已停止更改。请核对原安装目录。");
        Package.Safe(Payload);
    }
    void Current(){
        Package.PathCheck(data,160);
        Package.Require(Package.Safe(file)?stamp==Package.Sha(file):stamp==null,"管理记录已变化，请关闭后重新打开。");
    }
    void Log(string msg){
        State.History.Add(DateTime.UtcNow.ToString("o")+" "+msg);
        if(State.History.Count>120)State.History.RemoveAt(0);
        Report(msg);
    }
    void Save(){
        Owner();Current();
        string tmp=file+"."+Id();
        try{
            using(var f=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write,FileShare.None)){
                var bytes=Package.Utf.GetBytes(Package.Json.Serialize(State));f.Write(bytes,0,bytes.Length);f.Flush(true);
            }
            Current();
            if(stamp==null)File.Move(tmp,file);else File.Replace(tmp,file,null);
            stamp=Package.Sha(file);
        }finally{if(File.Exists(tmp))File.Delete(tmp);}
    }
    public void Paths(string root,string work,bool probe){
        Package.Require(Environment.Is64BitOperatingSystem&&Environment.Is64BitProcess,"仅支持 Windows x64。");
        root=Package.PathCheck(root,105);work=Package.PathCheck(work,118);
        Package.Separate(root,work);Package.Separate(root,data);Package.Separate(work,data);
        Package.Require(!Package.Under(Package.Exe,work),"请把安装介质放到图纸目录之外。");
        Package.Require(!Package.Under(shortcut,root)&&!Package.Under(shortcut,work),"请使用独立于开始菜单的目录。");
        if(probe){Package.Probe(root,110);Package.Probe(work,16);Package.Probe(data,12);}
    }
    void Shortcut(){
        Package.Require(!Package.Safe(shortcut),"开始菜单已有同名快捷方式，请检查旧安装。");
        Directory.CreateDirectory(Path.GetDirectoryName(shortcut));
        dynamic shell=Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        dynamic link=shell.CreateShortcut(shortcut);
        try{
            link.TargetPath=Manager;link.Arguments="--manage";link.WorkingDirectory=State.Root;
            link.Description="Visio 图纸管理 · 复检、工作区和 Agent 接入";link.IconLocation=Manager+",0";link.Save();
        }finally{Marshal.FinalReleaseComObject(link);Marshal.FinalReleaseComObject(shell);}
        State.LinkHash=Package.Sha(shortcut);
    }
    void Entry(){
        if(key==null)return;
        using(var existing=Registry.CurrentUser.OpenSubKey(key))Package.Require(existing==null,"已有卸载记录，请检查旧安装。");
        using(var k=Registry.CurrentUser.CreateSubKey(key)){
            k.SetValue("Owner",State.Id);k.SetValue("DisplayName","Visio 图纸管理 · visio-diagrams");
            k.SetValue("DisplayVersion",Release.Display);k.SetValue("InstallLocation",State.Root);
            k.SetValue("DisplayIcon",Manager+",0");k.SetValue("UninstallString","\""+Manager+"\" --uninstall");
            k.SetValue("ModifyPath","\""+Manager+"\" --manage");k.SetValue("NoRepair",1);k.SetValue("EstimatedSize",68000);
        }
    }
    void Entries(bool delete){
        if(Package.Safe(shortcut)){
            Package.Require(State.LinkHash!=null&&Package.Sha(shortcut)==State.LinkHash,"同名快捷方式已被外部修改。请先移走它再继续。");
        }
        if(key!=null){
            using(var k=Registry.CurrentUser.OpenSubKey(key)){
                if(k!=null)Package.Require((string)k.GetValue("Owner")==State.Id&&k.SubKeyCount==0&&
                    (string)k.GetValue("UninstallString")=="\""+Manager+"\" --uninstall"&&
                    k.GetValueNames().All(s=>new[]{"Owner","DisplayName","DisplayVersion","InstallLocation","DisplayIcon","UninstallString","ModifyPath","NoRepair","EstimatedSize"}.Contains(s)),"卸载登记归属或内容已变化，请先核对。");
            }
            if(delete)Registry.CurrentUser.DeleteSubKey(key,false);
        }
        if(delete&&File.Exists(shortcut))File.Delete(shortcut);
    }
    void Test(){
        string dir=Path.Combine(data,"check-"+Id().Substring(0,12));
        Exception failure=null;
        try{
            State.Service=Package.Test(Payload,State.Work,dir,Log);
        }catch(Exception ex){failure=ex;throw;}
        finally{
            try{
                if(Package.Safe(dir)){
                    var scratch=Package.Tree(dir).ToDictionary(f=>f.Substring(dir.Length+1),f=>Package.Sha(f));
                    Package.Prune(dir,scratch);
                }
            }catch(Exception){
                if(failure==null)throw;
                try{Report("诊断临时目录清理未完成。");}catch(Exception){}
            }
        }
    }
    void Files(){
        Owner();
        var hashes=Package.Open(null);
        Package.Require(State.Files.Count==Release.Files&&hashes.All(e=>State.Files.ContainsKey(e.Key)&&State.Files[e.Key]==e.Value),"文件清单与内置基线不一致。");
        Package.Verify(Payload,hashes);
        Package.Require(Package.Safe(Manager)&&Package.Sha(Manager)==State.ManagerHash,"管理程序已改变，请保留现场。");
        Log(Release.Files+" / "+Release.Files+"    文件与冻结载荷一致");
    }
    public void Verify(){
        Current();Files();Paths(State.Root,State.Work,true);
        Package.EnsureDir(State.Work);Test();Entries(false);Save();
    }
    public void Install(string root,string work){
        root=Package.PathCheck(root,105);work=Package.PathCheck(work,118);
        if(State!=null){
            Package.Require(Package.Same(root,State.Root)&&Package.Same(work,State.Work),"已安装，请从管理页修改工作区。");Verify();return;
        }
        Vc.Ensure(Report);
        Current();Paths(root,work,true);
        bool existed=Directory.Exists(root);
        Package.Require(!existed||!Directory.EnumerateFileSystemEntries(root).Any(),"安装目录已有内容，请选用新目录或空目录。不会覆盖未知文件。");
        Package.Require(!Package.Safe(shortcut),"开始菜单已有同名入口，未改动。");
        if(key!=null)using(var k=Registry.CurrentUser.OpenSubKey(key))Package.Require(k==null,"已有安装记录，未覆盖。");
        var id=Id();string stage=Path.Combine(root,".new-"+id.Substring(0,8));
        var hashes=Package.Open(null);
        State=new Installation{Installer=Release.Display,Revision=Release.Display,Digest=Package.Digest,Id=id,Root=root,RootExisted=existed,Work=work,Files=hashes,ManagerHash=Package.Sha(Package.Exe),Link=shortcut};
        bool marker=false,moved=false;
        try{
            Package.EnsureDir(data);Package.EnsureDir(root);Package.EnsureDir(work);
            Package.Probe(work,16);
            using(var f=new FileStream(Marker,FileMode.CreateNew)){var b=Encoding.ASCII.GetBytes(id);f.Write(b,0,b.Length);}
            marker=true;
            Log("正在展开 "+Release.Files+" 个文件并逐项核对 SHA-256");
            Package.Require(!Package.Safe(stage),"暂存位置被占用。");
            Package.Open(stage);
            File.Copy(Package.Exe,Manager,false);
            Package.Require(Package.Sha(Manager)==State.ManagerHash,"管理入口复制失败。");
            Directory.Move(stage,Payload);moved=true;
            Files();Test();Shortcut();Entry();
            Log("安装完成    当前用户    "+Release.Display);Save();
        }catch(Exception primary){
            try{
                if(marker){
                    Owner();
                    if(State.LinkHash!=null)Entries(true);
                    if(Package.Safe(Manager)&&Package.Sha(Manager)==State.ManagerHash)File.Delete(Manager);
                    Package.Prune(moved?Payload:stage,hashes);
                    if(File.ReadAllText(Marker)==id)File.Delete(Marker);
                }
                if(!existed)Package.Empty(root);
                Package.Empty(data);
            }catch(Exception){
                throw new InvalidOperationException(primary.Message+"\n安装清理未完成，请保留现场。",primary);
            }finally{State=null;}
            throw;
        }
    }
    static void Unlocked(string dir){
        foreach(var f in Package.Tree(dir)){
            try{using(var test=File.Open(f,FileMode.Open,FileAccess.Read,FileShare.None)){}}
            catch(IOException){throw new IOException("文件正被占用，请结束宿主的制图任务并关闭连接后重试。\n"+Path.GetFileName(f));}
        }
        foreach(var p in Process.GetProcessesByName("python")){
            using(p){
                try{
                    var path=p.MainModule.FileName;
                    if(Package.Under(path,dir))throw new IOException("服务正在运行。请先结束本程序的宿主会话，不会强制关闭进程。");
                }catch(System.ComponentModel.Win32Exception){}catch(InvalidOperationException){}
            }
        }
    }
    public void Repair(){
        Current();Owner();Paths(State.Root,State.Work,true);Entries(false);
        Vc.Ensure(Report);
        var hashes=Package.Open(null);
        Package.Require(Package.Safe(Manager)&&Package.Sha(Manager)==State.ManagerHash,"管理程序已更改，请先核对原始介质。");
        Unlocked(Payload);
        string suffix=Id().Substring(0,9),stage=Path.Combine(State.Root,".fix-"+suffix),saved=Path.Combine(State.Root,"保留-"+suffix);
        bool was=Directory.Exists(Payload),back=false,switched=false;
        try{
            Package.Require(!Package.Safe(stage)&&!Package.Safe(saved),"修复位置被占用。");
            Package.Open(stage);
            if(was){Directory.Move(Payload,saved);back=true;}
            Directory.Move(stage,Payload);switched=true;
            Package.EnsureDir(State.Work);Test();
            if(!Package.Safe(shortcut))Shortcut();
            if(key!=null){bool missing;using(var k=Registry.CurrentUser.OpenSubKey(key))missing=k==null;if(missing)Entry();}
            State.Files=hashes;Log("修复成功，变动文件如有将保留于 "+saved);Save();
        }catch{
            if(switched)Directory.Move(Payload,stage);
            if(back)Directory.Move(saved,Payload);
            Package.Prune(stage,hashes);throw;
        }
        if(back)Package.Prune(saved,hashes);
    }
    public HostBinding Want(string host,string exe){return Hosts.Make(host,Payload,State.Work,exe);}
    public HostBinding Prior(string host){HostBinding b;State.Bindings.TryGetValue(host,out b);return b;}
    public void Bind(string host,string exe){
        Current();Files();Package.PathCheck(State.Work,118);Package.Probe(State.Work,16);
        Package.Require(Directory.Exists(State.Work),"图纸目录缺失，请先复检或更改目录。");
        var prev=Prior(host);var next=Hosts.Connect(Want(host,exe),prev);
        State.Bindings[host]=next;
        Log(host+"    已保存用户级登记，等待宿主发现");
        try{Save();}catch{
            if(prev==null){Hosts.Disconnect(next);State.Bindings.Remove(host);}
            else State.Bindings[host]=Hosts.Connect(prev,next);
            throw;
        }
        Hosts.Validate(next);
    }
    public void Unbind(string host){
        Current();Owner();var old=Prior(host);
        Package.Require(old!=null,"没有本安装所有的登记。请在原宿主管理。");
        Hosts.Disconnect(old);State.Bindings.Remove(host);Log(host+"    登记已撤销，旧会话可能仍缓存工具");Save();
    }
    public void Switch(string next){
        Current();Files();next=Package.PathCheck(next,118);Paths(State.Root,next,true);
        Package.EnsureDir(next);Package.Probe(next,16);
        string old=State.Work;
        var changed=new List<HostBinding>();
        foreach(var b in State.Bindings.Values)Hosts.Validate(b);
        try{
            State.Work=next;Test();
            foreach(var prev in State.Bindings.Values.ToArray()){
                var now=Hosts.Connect(Want(prev.Host,prev.Exe),prev);
                State.Bindings[prev.Host]=now;changed.Add(prev);Hosts.Validate(now);
            }
            Log("工作区已更新    "+next);Save();
        }catch{
            State.Work=old;
            foreach(var b in changed.AsEnumerable().Reverse()){
                try{State.Bindings[b.Host]=Hosts.Connect(Hosts.Make(b.Host,Payload,old,b.Exe),Prior(b.Host));}
                catch{Log(b.Host+"    还原未完成，请核对实际绑定。");}
            }
            Save();throw;
        }
    }
    // Confirm the same registration both before handoff and just before cleanup.
    void CheckRemoval(){
        Current();Owner();Entries(false);
        foreach(var b in State.Bindings.Values)
            Package.Require(Hosts.Status(b)=="absent","请先在管理页断开 "+b.Host+"，再卸载。");
        if(key!=null)Hosts.CheckNoReferences(Payload);
        Package.Require(!Package.Safe(Manager)||Package.Sha(Manager)==State.ManagerHash,"管理程序已变化，已停止卸载。");
        Unlocked(Payload);
    }
    const string Retry="解除占用后，请从开始菜单重新卸载。入口缺失时使用同一安装包。";
    void RecordFailure(Exception error){
        if(State==null)return;
        try{
            Current();Owner();
            State.Removal="清理未完成。"+error.Message+" "+Retry;
            Log(State.Removal+" 0x"+error.HResult.ToString("X8"));Save();
        }catch{ /* Never replace a changed or unowned record. */ }
    }
    void FinishRemoval(){
        var hashes=Package.Open(null);
        CheckRemoval();
        // A sharing violation must leave an identifiable, retryable installation.
        if(Package.Safe(Manager)){
            try{using(var s=File.Open(Manager,FileMode.Open,FileAccess.Read,FileShare.None))
                Package.Require(Package.Hash(s)==State.ManagerHash,"Manage.exe 内容已变化。");}
            catch(IOException ex){throw new IOException("Manage.exe 被占用或无法访问。"+ex.Message,ex);}
        }
        Current();Owner();Entries(false);
        if(key!=null)Hosts.CheckNoReferences(Payload);
        Package.Prune(Payload,hashes);
        if(Directory.Exists(Payload))Report("保留未知或已修改的内容    "+Payload);
        Current();Owner();Entries(false);
        if(Package.Safe(Manager)){
            Package.Require(Package.Sha(Manager)==State.ManagerHash,"Manage.exe 内容已变化。");
            File.Delete(Manager);
        }
        Package.Require(!Package.Safe(Manager),"Manage.exe 仍存在，已保留管理记录。");
        Entries(true);
        Current();Owner();
        File.Delete(Marker);
        try{Current();File.Delete(file);}
        catch{
            if(!Package.Safe(Marker))using(var stream=new FileStream(Marker,FileMode.CreateNew,FileAccess.Write)){
                var bytes=Encoding.ASCII.GetBytes(State.Id);stream.Write(bytes,0,bytes.Length);
            }
            throw;
        }
        if(!State.RootExisted)Package.Empty(State.Root);
        Package.Empty(data);
        if(Directory.Exists(State.Root)&&Directory.GetFileSystemEntries(State.Root).Length!=0)
            Report("安装目录中还有其他文件，已保留    "+State.Root);
        Package.Require(!Package.Safe(shortcut)&&!Package.Safe(Marker)&&!Package.Safe(file)&&!Package.Safe(Manager),"仍有管理文件，请核对原安装位置。");
        if(key!=null)using(var k=Registry.CurrentUser.OpenSubKey(key))Package.Require(k==null,"卸载入口仍在，请核对归属。");
        Report("管理程序及入口已清理。图纸保留于 "+State.Work);State=null;stamp=null;
    }
    // The helper loads only the hash-checked bytes of the same manager, without
    // mapping Manage.exe. The parent handle is opened before READY, not after exit.
    public static int AfterExit(Process caller){
        Func<string,string> env=k=>Environment.GetEnvironmentVariable("VD_"+k);
        bool ui=env("UI")=="1";
        Store db=null;
        var result=new StringBuilder();
        try{
            Package.Require(caller.WaitForExit(120000),"等待卸载发起进程退出超时。");
            var current=User();
            Package.Require(current.State!=null&&current.State.Id==env("ID")&&current.stamp==env("RECORD")&&
                Package.Same(current.Manager,env("SELF"))&&current.State.ManagerHash==env("HASH")&&
                Package.Safe(current.Manager)&&!String.IsNullOrEmpty(current.State.Removal),"安装身份或文件已变化，已停止清理。");
            db=current;
            db.Report=s=>result.AppendLine(s);
            db.FinishRemoval();
        }catch(Exception ex){
            if(db!=null)db.RecordFailure(ex);
            if(ui)System.Windows.Forms.MessageBox.Show(ex.Message+"\n"+Retry,"卸载未完成",System.Windows.Forms.MessageBoxButtons.OK,System.Windows.Forms.MessageBoxIcon.Warning);
            return 12;
        }
        if(ui)System.Windows.Forms.MessageBox.Show(result.ToString(),"卸载完成");
        return 0;
    }
    void Deferred(bool ui){
        string command=@"$ErrorActionPreference='Stop'; $f=$env:VD_SELF; $p=[Diagnostics.Process]::GetProcessById([int]$env:VD_PID); $null=$p.Handle; if([IO.Path]::GetFileName($f) -ne 'Manage.exe' -or ((Get-Item -LiteralPath $f).Attributes -band [IO.FileAttributes]::ReparsePoint)){exit 3}; $bytes=[IO.File]::ReadAllBytes($f); if([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-','') -ne $env:VD_HASH){exit 4}; $type=[Reflection.Assembly]::Load($bytes).GetType('Store',$true); 'READY'; if([Console]::ReadLine() -ne 'CLOSE'){exit 11}; exit ($type::AfterExit($p))";
        var info=new ProcessStartInfo(Path.Combine(Environment.SystemDirectory,@"WindowsPowerShell\v1.0\powershell.exe"),"-NoProfile -NonInteractive -STA -Command \""+command+"\""){UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,WorkingDirectory=Environment.SystemDirectory};
        info.EnvironmentVariables["VD_SELF"]=Manager;info.EnvironmentVariables["VD_PID"]=Process.GetCurrentProcess().Id.ToString();
        info.EnvironmentVariables["VD_ID"]=State.Id;info.EnvironmentVariables["VD_RECORD"]=stamp;
        info.EnvironmentVariables["VD_HASH"]=State.ManagerHash;info.EnvironmentVariables["VD_UI"]=ui?"1":"0";
        using(var p=Process.Start(info))using(var input=p.StandardInput){
            var line=p.StandardOutput.ReadLineAsync();
            Package.Require(line.Wait(15000)&&line.Result=="READY","清理助手启动失败。请从同一安装包重试。");
            Current();Owner();
            input.WriteLine("CLOSE");input.Flush();
        }
    }
    public void Remove(){RemoveCore(false);}
    public void RemoveFromWindow(){RemoveCore(true);}
    public bool HandedOff{get;private set;}
    void RemoveCore(bool ui){
        if(!Package.Same(Package.Exe,Manager)){FinishRemoval();return;}
        CheckRemoval();
        State.Removal="卸载已受理，等待程序退出并核验清理结果。如长时间未完成，请重新卸载。";
        Log(State.Removal);Save();
        try{Deferred(ui);}
        catch(Exception ex){RecordFailure(ex);throw;}
        HandedOff=true;
    }
}

