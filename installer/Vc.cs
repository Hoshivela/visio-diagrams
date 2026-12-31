using System;
using System.IO;
using System.Net;
using System.Threading;
using System.Diagnostics;
using Microsoft.Win32;
using System.Runtime.InteropServices;
using System.Security.Cryptography.X509Certificates;
using System.Windows.Forms;

public static class Vc {
    const string Start="https://aka.ms/vc14/vc_redist.x64.exe";
    const string Pin="7aca0477c32519e54d888102ecf02495c8c05f83d61858a73bf75958ddc29835";
    const string Target="Microsoft Visual C++ v14 Redistributable (x64) - 14.52.37025";
    const int Size=18863152;
    static readonly Version Min=new Version(14,44,35211,0);
    static readonly string Sys=Environment.SystemDirectory;
    static void Check(bool ok,string msg){Package.Require(ok,msg);}
    public static bool Compatible(Version v,Version other,bool installed){
        return installed && v!=null && v.Major==14 && v>=Min && (other==null || other==v);
    }
    static Version RegistryVersion(RegistryView view){
        using(var root=RegistryKey.OpenBaseKey(RegistryHive.LocalMachine,view))
        using(var k=root.OpenSubKey(@"SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64")){
            if(k==null)return null;
            var v=new Version((int)k.GetValue("Major"),(int)k.GetValue("Minor"),(int)k.GetValue("Bld"),(int)k.GetValue("Rbld"));
            Check(Compatible(v,null,Object.Equals(k.GetValue("Installed"),1)) &&
                new Version(((string)k.GetValue("Version")).TrimStart('v','V'))==v,"注册状态或版本不满足 "+v);
            return v;
        }
    }
    public static void SystemCheck(string dir,Action<string> report){
        var x=RegistryVersion(RegistryView.Registry32);
        var y=RegistryVersion(RegistryView.Registry64);
        Check(Environment.Is64BitProcess && Compatible(y,x,true),"缺少 x64 运行库或注册视图冲突 "+x+" / "+y);
        foreach(string name in new[]{"vcruntime140.dll","vcruntime140_1.dll"}){
            string file=Path.Combine(Sys,name);
            Check(Package.Safe(file),"缺失 "+file);
            using(var b=new BinaryReader(File.OpenRead(file))){
                Check(b.ReadUInt16()==0x5a4d,"非 PE");b.BaseStream.Position=60;
                b.BaseStream.Position=b.ReadUInt32();
                Check(b.ReadUInt32()==17744 && b.ReadUInt16()==0x8664,"非 x64 "+file);
                var f=FileVersionInfo.GetVersionInfo(file);
                var v=new Version(f.FileMajorPart,f.FileMinorPart,f.FileBuildPart,f.FilePrivatePart);
                Check(Compatible(v,y,true),"文件与注册信息不一致 "+v+" / "+x);
                report(file+" "+v);
            }
        }
        try{Package.Open(dir);}catch(Exception e){throw new InvalidDataException("介质展开失败",e);}
        string code=@"import ctypes as c,os,sys,_wmi; k=c.windll.kernel32; k.GetModuleHandleW.restype=c.c_void_p; b=c.create_unicode_buffer(32768); names=['vcruntime140.dll','vcruntime140_1.dll']; handles=[k.GetModuleHandleW(n) for n in names]; paths=[b.value if h and k.GetModuleFileNameW(c.c_void_p(h),b,len(b)) else '' for h in handles]; print(sys.executable,_wmi.__file__,paths); sys.exit(0 if all(os.path.normcase(p)==os.path.normcase(os.path.join(sys.argv[1],n)) for n,p in zip(names,paths)) else 2)";
        var info=new ProcessStartInfo(Path.Combine(dir,Package.Python),"-I -B -S -X utf8 -c \""+code+"\" \""+Sys+"\""){
            UseShellExecute=false,WorkingDirectory=dir,RedirectStandardOutput=true,StandardOutputEncoding=Package.Utf,CreateNoWindow=true};
        info.EnvironmentVariables.Clear();info.EnvironmentVariables["PATH"]=Sys;
        info.EnvironmentVariables["SystemRoot"]=Path.GetDirectoryName(Sys);
        using(var proc=Process.Start(info)){
            if(!proc.WaitForExit(30000)){proc.Kill();throw new TimeoutException("Python 探针超时");}
            report(proc.StandardOutput.ReadToEnd());
            Check(proc.ExitCode==0,"内置 Python / _wmi 系统加载失败 "+proc.ExitCode);
        }
    }
    [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
    class FileData {public int size=Marshal.SizeOf(typeof(FileData));public string path;public IntPtr handle,subject;}
    [StructLayout(LayoutKind.Sequential)]
    class Trust {public int size=Marshal.SizeOf(typeof(Trust));public IntPtr policy,sip;public int ui=2,revocation=0,choice=1;public IntPtr file;public int action;public IntPtr state,url;public int flags=0x1000,context;public IntPtr settings;}
    [DllImport("wintrust.dll",ExactSpelling=true)]
    static extern int WinVerifyTrust(IntPtr hwnd,ref Guid action,Trust data);
    public static void Verify(string path,FileStream file){
        Check(Package.Same(file.Name,path),"暂存文件路径不符");
        Check(file.Length==Size && Package.Hash(file)==Pin,"文件未列入已验证的 x64 版本，或内容已改变。请核对介质更新。");
        var id=new Guid("00AAC56B-CD44-11d0-8CC2-00C04FC295EE");
        var f=new FileData{path=path,handle=file.SafeFileHandle.DangerousGetHandle()};
        var data=new Trust{file=Marshal.AllocHGlobal(f.size)};
        Marshal.StructureToPtr(f,data.file,false);
        try{
            int status=WinVerifyTrust(new IntPtr(-1),ref id,data);
            Check(status==0,"本地签名信任链无法确认 0x"+status.ToString("X8"));
        }finally{Marshal.DestroyStructure(data.file,typeof(FileData));Marshal.FreeHGlobal(data.file);}
        var v=FileVersionInfo.GetVersionInfo(path);
        using(var cert=new X509Certificate2(X509Certificate.CreateFromSignedFile(path)))
            Check(cert.GetNameInfo(X509NameType.SimpleName,false)=="Microsoft Corporation" &&
                v.ProductName==Target && v.ProductVersion=="14.52.37025.0","微软签名者或产品版本错误");
    }
    public static bool Allowed(Uri u){
        return u.Scheme=="https" && u.IsDefaultPort && u.UserInfo=="" &&
            (u.Host=="aka.ms" || u.Host=="download.visualstudio.microsoft.com");
    }
    public static string Download(string path, CancellationToken cancel){
        ServicePointManager.SecurityProtocol=SecurityProtocolType.Tls12;
        Uri u=new Uri(Start);
        using(var to=CancellationTokenSource.CreateLinkedTokenSource(cancel)){
            to.CancelAfter(180000);
            for(int i=0;i<5;i++){
                Check(Allowed(u),"禁止此下载地址");
                var req=(HttpWebRequest)WebRequest.Create(u);
                req.AllowAutoRedirect=false;req.Timeout=req.ReadWriteTimeout=30000;
                using(to.Token.Register(req.Abort))
                using(var res=(HttpWebResponse)req.GetResponse()){
                    if((int)res.StatusCode/100==3){u=new Uri(u,res.Headers["Location"]);continue;}
                    Check(res.StatusCode==HttpStatusCode.OK && res.ContentLength==Size && u.Host=="download.visualstudio.microsoft.com","来源或文件大小已变，请检查更新");
                    using(var input=res.GetResponseStream())Copy(input,path,to.Token);
                    return u.AbsoluteUri;
                }
            }
            throw new IOException("重定向次数超限");
        }
    }
    static void Copy(Stream input,string path,CancellationToken token){
        using(var output=new FileStream(path,FileMode.CreateNew,FileAccess.Write,FileShare.None)){
            byte[] buf=new byte[65536];int n;
            while((n=input.Read(buf,0,buf.Length))>0){
                token.ThrowIfCancellationRequested();Check(output.Length+n<=Size,"超出长度");
                output.Write(buf,0,n);
            }
            Check(output.Length==Size,"文件不完整");
        }
    }
    static string Online(string path,Attempt attempt){
        using(var dlg=new Form{Text="正在从微软下载 VC x64",Width=380,Height=125,ControlBox=false,StartPosition=FormStartPosition.CenterScreen})
        using(var stop=new CancellationTokenSource()){
            var button=new Button{Text="取消下载",Dock=DockStyle.Fill};
            button.Click+=delegate{attempt.State=Phase.Stop;stop.Cancel();};dlg.Controls.Add(button);
            string url=null;Exception error=null;
            dlg.Shown+=delegate{
                new Thread(delegate(){
                    try{url=Download(path,stop.Token);}catch(Exception e){error=e;}
                    dlg.BeginInvoke((Action)dlg.Close);
                }).Start();
            };
            dlg.ShowDialog();stop.Token.ThrowIfCancellationRequested();
            if(error!=null)throw error;return url;
        }
    }
    public static string Outcome(int n){
        if(n==3010||n==1641)return "请自行重启后重新运行 Setup";
        if(n==1602||n==1223)return "安装或 UAC 已取消";
        if(n==1638)return "已有版本，复检";
        return n==0?"安装完成，复检":"安装失败";
    }
    static string Temp(){
        string dir=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"VCheck-"+Guid.NewGuid().ToString("N"));
        Package.PathCheck(dir,155);
        Check(!Package.Safe(dir),"临时目录冲突");Package.EnsureDir(dir);return dir;
    }
    enum Phase { Selecting, Unknown, Stop, Recheck }
    // Each installation worker is an STA. Marshal only window operations to its UI.
    [ThreadStatic] public static Form Owner;
    static void WithOwner(Func<bool> confirm,Action launch,Action wait){
        var form=Owner;
        bool hidden=false;
        Action begin=()=>{
            if(!confirm())throw new OperationCanceledException();
            launch();
            if(form!=null && form.Visible){hidden=true;form.Hide();}
        };
        try{
            if(form==null)begin();
            else{
                Exception error=null;
                form.Invoke((Action)(()=>{try{begin();}catch(Exception e){error=e;}}));
                if(error!=null)throw error;
            }
            wait();
        }finally{
            if(hidden)form.Invoke((Action)(()=>{form.Show();form.Activate();}));
        }
    }
    static void ShowResult(string text,string title){
        var form=Owner;
        if(form==null)MessageBox.Show(text,title);
        else form.Invoke((Action)(()=>MessageBox.Show(form,text,title)));
    }
    sealed class Attempt {
        public Phase State;
        public int Code;
    }
    static void Secondary(string step,Action action,Action<string> report){
        try{action();}
        catch(Exception e){
            try{report(step+"："+e.Message);}
            catch(Exception){/* A failing progress callback must not mask the primary result. */}
        }
    }
    static void Get(string reason,Action<string> report,Attempt attempt){
        var title="Microsoft VC v14 x64 ≥ 14.44.35211.0";
        var choice=MessageBox.Show(reason+"\n是：选择本地安装程序\n否：从微软下载\n取消：停止产品部署",title,MessageBoxButtons.YesNoCancel,MessageBoxIcon.Question,MessageBoxDefaultButton.Button3);
        if(choice==DialogResult.Cancel)throw new OperationCanceledException();
        string dir=Temp(),path=Path.Combine(dir,"VC_redist.x64.exe");
        try{
            string source;
            if(choice==DialogResult.Yes){
                using(var dialog=new OpenFileDialog{Filter="VC x64|*.exe",InitialDirectory=Path.Combine(Path.GetDirectoryName(Package.Exe),"prerequisites"),RestoreDirectory=true}){
                    if(dialog.ShowDialog()!=DialogResult.OK){attempt.State=Phase.Stop;throw new OperationCanceledException();}
                    source=dialog.FileName;
                    Check(Path.IsPathRooted(source) && !source.StartsWith(@"\\") && new DriveInfo(Path.GetPathRoot(source)).DriveType!=DriveType.Network,"请先复制到本地磁盘");
                    using(var input=File.OpenRead(source))Copy(input,path,CancellationToken.None);
                }
            }else source=Online(path,attempt);
            var file=File.OpenRead(path);
            try{
                Verify(path,file);
                string prompt=source+"\n"+Target+"\n将更改系统共享组件，可能影响其他程序。请本人处理许可和 UAC。产品回滚或卸载仍保留共享组件。\n\n"+
                    "接下来请在 Microsoft Visual C++ 安装窗口中确认许可和安装。\n"+
                    "如果看不到安装进度或结果，请在 Windows 任务栏中\n"+
                    "选择 Microsoft Visual C++ 安装窗口。\n"+
                    "安装成功后，点击微软窗口中的“关闭”，本程序将自动继续。\n\n继续？";
                var info=new ProcessStartInfo(path,"/install /norestart"){WorkingDirectory=dir,UseShellExecute=true};
                var promptOwner=Owner;
                Process p=null;
                try{
                    WithOwner(()=>{
                        var options=MessageBoxButtons.YesNo;
                        var icon=MessageBoxIcon.Warning;
                        var no=MessageBoxDefaultButton.Button2;
                        return (promptOwner==null
                            ?MessageBox.Show(prompt,title,options,icon,no)
                            :MessageBox.Show(promptOwner,prompt,title,options,icon,no))==DialogResult.Yes;
                    },()=>{
                        Check(Package.Sha(path)==Pin,"文件被替换");
                        attempt.State=Phase.Unknown;
                        p=Process.Start(info);
                        if(p==null)throw new InvalidOperationException("VC 启动结果未知");
                    },()=>{
                        p.WaitForExit();
                        attempt.Code=p.ExitCode;
                        attempt.State=attempt.Code==0 || attempt.Code==1638 ? Phase.Recheck : Phase.Stop;
                    });
                }finally{if(p!=null)Secondary("释放 VC 进程",p.Dispose,report);}
                string msg=Outcome(attempt.Code)+" ("+attempt.Code+")";
                Secondary("报告 VC 结果",()=>report(msg),report);
                Secondary("显示 VC 结果",()=>ShowResult(msg+"。如已安装，共享组件将保留。",title),report);
                if(attempt.State!=Phase.Recheck)throw new OperationCanceledException(msg);
            }finally{Secondary("关闭 VC 文件",file.Dispose,report);}
        }finally{
            Secondary("删除 VC 文件",()=>{if(File.Exists(path))File.Delete(path);},report);
            Secondary("清理 VC 目录",()=>Package.Empty(dir),report);
        }
    }
    public static void Ensure(Action<string> report){
        var attempt=new Attempt();
        for(;;){
            string dir=Temp(),reason;
            try{SystemCheck(dir,report);return;}
            catch(InvalidDataException){throw;}
            catch(Exception e){reason="系统检查未通过："+e.Message;report(reason);}
            finally{if(Package.Safe(dir))Directory.Delete(dir,true);}
            if(attempt.State==Phase.Recheck)throw new OperationCanceledException(reason);
            try{Get(reason,report,attempt);}
            catch(OperationCanceledException){throw;}
            catch(Exception e){
                var w=e as System.ComponentModel.Win32Exception;
                if(w!=null && w.NativeErrorCode==1223)throw new OperationCanceledException("UAC 已取消 (1223)");
                if(attempt.State!=Phase.Selecting)throw;
                if(MessageBox.Show(e.Message+"\n重新选择前置组件来源？","前置未完成",MessageBoxButtons.RetryCancel)!=DialogResult.Retry)throw;
            }
        }
    }
}

