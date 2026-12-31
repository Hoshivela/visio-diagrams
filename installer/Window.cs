using System;
using System.Collections.Generic;
using System.Drawing;
using System.Windows.Forms;
using System.IO;
using System.Text;
using System.Linq;
using System.Threading;
using System.Diagnostics;
using System.Reflection;

[assembly:AssemblyTitle("Visio 图纸管理")]
[assembly:AssemblyDescription("visio-diagrams 当前用户安装与管理")]
[assembly:AssemblyVersion(Release.AssemblyNumber)]
[assembly:AssemblyFileVersion(Release.AssemblyNumber)]
[assembly:AssemblyInformationalVersion(Release.Display)]
[assembly:AssemblyProduct("visio-diagrams")]
static class Start {
    [STAThread]static void Main(string[] args){
        Application.EnableVisualStyles();Application.SetCompatibleTextRenderingDefault(false);
        bool first;
        using(var m=new Mutex(true,@"Local\VisioDiagrams-I24-User-Setup",out first)){
            if(!first){MessageBox.Show("已有安装或管理窗口，请回到该窗口完成操作。","Visio 图纸管理");return;}
            try{
                var s=Store.User();
                if(s.State==null&&args.Length>0)throw new Exception("未找到本用户的有效管理记录，请保留原安装和图纸，先核对安装来源。");
                Application.Run(new Window24(s,args.Contains("--uninstall")));
            }catch(Exception ex){MessageBox.Show(ex.Message,"无法继续 · Visio 图纸管理",MessageBoxButtons.OK,MessageBoxIcon.Warning);}
        }
    }
}
class Window24:Form {
    readonly Store db;
    readonly Panel body=new Panel();
    readonly Color ink=Color.FromArgb(25,46,71),muted=Color.FromArgb(74,94,116),teal=Color.FromArgb(0,112,103),pale=Color.FromArgb(232,245,243);
    readonly Font regular=new Font("Microsoft YaHei UI",10),head=new Font("Microsoft YaHei UI",11,FontStyle.Bold);
    readonly Label subtitle=new Label();
    readonly Dictionary<string,string> exes=new Dictionary<string,string>();
    readonly string[] hosts={"Codex","WorkBuddy"};
    bool active;
    string message="";
    TextBox progress;
    float ratio;
    int Px(int n){return (int)Math.Round(n*ratio);}
    public Window24(Store store,bool uninstall){
        db=store;Font=regular;AutoScaleMode=AutoScaleMode.None;using(var g=Graphics.FromHwnd(IntPtr.Zero))ratio=g.DpiX/96f;
        Text="Visio 图纸管理 · "+Release.Display;FormBorderStyle=FormBorderStyle.FixedSingle;StartPosition=FormStartPosition.CenterScreen;
        MaximizeBox=false;BackColor=Color.White;ForeColor=ink;ClientSize=new Size(Math.Min(Px(806),Screen.PrimaryScreen.WorkingArea.Width-30),Math.Min(Px(622),Screen.PrimaryScreen.WorkingArea.Height-85));body.AutoScroll=true;body.AutoScrollMinSize=new Size(Px(793),Px(520));
        var header=new Panel{BackColor=ink,Dock=DockStyle.Top,Height=Px(84)};
        header.Paint+=(s,e)=>{
            var g=e.Graphics;g.ScaleTransform(ratio,ratio);g.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            using(var p=new Pen(Color.FromArgb(119,225,208),2)){
                g.DrawRectangle(p,31,24,17,14);g.DrawLine(p,40,38,40,53);g.DrawLine(p,40,53,56,53);g.DrawRectangle(p,56,46,17,14);
            }
        };
        header.Controls.Add(new Label{Text="Visio 图纸管理",Font=new Font(regular.FontFamily,16,FontStyle.Bold),ForeColor=Color.White,Location=new Point(Px(92),Px(12)),Size=new Size(Px(365),Px(34))});
        subtitle.SetBounds(Px(94),Px(48),Px(380),Px(24));subtitle.ForeColor=Color.FromArgb(197,220,237);header.Controls.Add(subtitle);
        header.Controls.Add(new Label{Text="visio-diagrams  /  "+Release.Display,Font=head,ForeColor=Color.White,TextAlign=ContentAlignment.MiddleRight,Location=new Point(Px(478),Px(21)),Size=new Size(Px(295),Px(36))});
        body.Dock=DockStyle.Fill;Controls.Add(body);Controls.Add(header);
        foreach(var h in hosts)exes[h]=Hosts.Find(h);
        db.Report=msg=>{if(IsHandleCreated)BeginInvoke((Action)(()=>{if(progress!=null&&!progress.IsDisposed)progress.AppendText(msg+Environment.NewLine);}));};
        FormClosing+=(s,e)=>{if(active)e.Cancel=true;};
        if(db.State==null)Setup();else Home();
        if(uninstall)Shown+=(s,e)=>Uninstall();
    }
    void Reset(string title){
        body.AutoScrollPosition=Point.Empty;body.SuspendLayout();
        while(body.Controls.Count>0)body.Controls[0].Dispose();
        body.BackColor=Color.White;subtitle.Text=title;progress=null;
    }
    void Done(){body.ResumeLayout(true);}
    T Put<T>(T x,int left,int top,int width,int height) where T:Control{
        x.SetBounds(Px(left),Px(top),Px(width),Px(height));body.Controls.Add(x);return x;
    }
    Label L(string s,int y,int height=27,int left=32,int width=740,bool bold=false){
        return Put(new Label{Text=s,UseMnemonic=false,Font=bold?head:regular,ForeColor=bold?ink:muted,TextAlign=ContentAlignment.MiddleLeft},left,y,width,height);
    }
    Button B(string s,int x,int y,int w,Action a,bool primary=false){
        var b=Put(new Button{Text=s,UseMnemonic=false,BackColor=primary?teal:Color.FromArgb(240,244,248),ForeColor=primary?Color.White:ink,FlatStyle=FlatStyle.Flat,Cursor=Cursors.Hand},x,y,w,37);
        b.FlatAppearance.BorderSize=0;b.Click+=(o,e)=>{try{a();}catch(Exception err){Error(err);}};return b;
    }
    TextBox Input(string path,string name,int y){
        var f=Put(new TextBox{Text=path,AccessibleName=name,Font=new Font(regular.FontFamily,11),BorderStyle=BorderStyle.FixedSingle},32,y,622,29);
        B("浏览…",666,y-5,108,()=>{
            using(var dlg=new FolderBrowserDialog{Description=name,ShowNewFolderButton=true}){
                if(Directory.Exists(f.Text))dlg.SelectedPath=f.Text;
                if(dlg.ShowDialog(this)==DialogResult.OK)f.Text=dlg.SelectedPath;
            }
        });return f;
    }
    void Note(string text,int y,int height){
        var n=L(text,y,height);n.BackColor=pale;n.ForeColor=teal;n.Padding=new Padding(12,0,10,0);
    }
    bool Confirm(string title,string msg){return MessageBox.Show(this,msg,title,MessageBoxButtons.OKCancel,MessageBoxIcon.Information,MessageBoxDefaultButton.Button2)==DialogResult.OK;}
    void Error(Exception ex){MessageBox.Show(this,ex.Message,"操作未完成 · 请检查后重试",MessageBoxButtons.OK,MessageBoxIcon.Warning);}
    string Found(string h){return String.IsNullOrEmpty(exes[h])?"未发现 · 可稍后指定":"已发现";}
    void Choose(string h){
        using(var f=new OpenFileDialog{Title="选择 "+h+" 的程序",Filter="Windows 应用程序 (*.exe)|*.exe"}){
            if(f.ShowDialog(this)==DialogResult.OK)exes[h]=f.FileName;
        }
    }
    string sessionRoot,sessionWork;
    void Setup(){
        Reset("Windows x64 · 缺 VC 须另备本地包或选择联网下载");
        L("选择安装位置",15,30,32,470,true);
        L("预留 110 MB，图纸另预留 16 MB",16,28,473,302);
        var root=Input(sessionRoot??Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),@"Programs\VisioDiagrams"),"程序目录",55);
        L("图纸工作区",100,30,32,500,true);
        var docs=Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        var work=Input(sessionWork??Path.Combine(String.IsNullOrEmpty(docs)?Environment.GetFolderPath(Environment.SpecialFolder.UserProfile):docs,"Visio 图纸"),"图纸工作区",139);
        L("请选择独立的本地文件夹。切换 Agent 项目不会改变此位置。卸载后图纸仍会保留。",172,31);
        L("接入哪些 Agent？",220,31,32,251,true);L("均不勾选时仅安装。以后可在开始菜单中管理。",221,30,275,499);
        var checks=new Dictionary<string,CheckBox>();int y=259;
        foreach(string h in hosts){
            string host=h;
            checks[h]=Put(new CheckBox{Text=h,ForeColor=ink},33,y,128,33);
            var status=L(Found(h),y,33,165,181);
            L(h=="Codex"?"当前用户 · 持久登记":"辅助登记 · 需本人信任",y,33,372,260);
            B("指定程序…",660,y,114,()=>{Choose(host);status.Text=Found(host);});y+=48;
        }
        Note("安装器、制图载荷及 MCP 服务    "+Release.Display+"    ·    安装时核对服务版本\n使用本地 stdio，不改审批策略。确认页将列出选中宿主的配置路径。",369,71);
        L("安装后可直接说“画一张传感器向网关上报数据的架构图”。",464,48,32,500);
        B("取消",548,470,90,Close);
        B("下一步",650,470,124,()=>{
            var r=Package.PathCheck(root.Text,105);var w=Package.PathCheck(work.Text,118);
            db.Paths(r,w,true);
            var choice=hosts.Where(h=>checks[h].Checked).ToArray();
            string msg="程序目录\n"+r+"\n\n图纸目录\n"+w+"\n\n"+(choice.Length==0?"仅安装，不改宿主配置。":"仅向以下当前用户配置登记 visio_diagrams\n"+String.Join("\n",choice.Select(h=>h+"    "+Hosts.Config(h)))+"\n\n允许宿主启动安装版程序，在所选图纸目录内读写。\n信任与制图审批仍由你决定。")+"\n\n添加开始菜单和当前用户卸载入口，确认安装？";
            if(!Confirm("确认安装范围",msg))return;
            sessionRoot=root.Text;sessionWork=work.Text;
            Run("正在安装",()=>{
                db.Install(r,w);message=Release.Display+" 已安装并通过本地自检。";
                foreach(string h in choice)try{db.Bind(h,exes[h]);message+=" "+h+" 已登记。";}
                    catch(Exception ex){message+=" "+h+" 待继续，"+ex.Message;}
            });
        },true);
        Done();
    }
    void Run(string text,Action action){
        if(active)return;
        active=true;message="";Reset(text);
        L("请保持窗口打开，留意前置检查弹窗",31,31,32,600,true);L("正在核对路径、产品文件与所选操作。不会关闭你的宿主或删除图纸。",72);
        Put(new ProgressBar{Style=ProgressBarStyle.Marquee,MarqueeAnimationSpeed=24},32,120,740,8);
        progress=Put(new TextBox{Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Vertical,BackColor=Color.White,BorderStyle=BorderStyle.None,ForeColor=muted},34,153,738,330);Done();
        var worker=new Thread(()=>{
            Exception fail=null;
            Vc.Owner=this;
            try{action();}catch(Exception ex){fail=ex;}
            finally{Vc.Owner=null;}
            BeginInvoke((Action)(()=>{
                active=false;
                if(fail!=null){Error(fail);message="操作未完成。请检查占用或配置，在管理页重试。";}
                if(fail==null&&db.HandedOff){Close();return;}
                if(db.State!=null)Home();
                else if(fail!=null)Setup();
                else{MessageBox.Show(this,message,"卸载完成");Close();}
            }));
        });
        worker.SetApartmentState(ApartmentState.STA);worker.Start();
    }
    string Status(string host){
        var b=db.Prior(host);
        try{
            switch(Hosts.Status(b??db.Want(host,exes[host]))){
                case "absent":return b==null?"未接入  ·  "+Found(host):"登记已缺失，请断开旧记录";
                case "owned":return host=="Codex"?"已登记  ·  请在新会话中验证":"已登记  ·  请在宿主确认信任与启用";
                case "changed":return "参数已改变，保留现状并核对";
                default:return "同名冲突，未接管";
            }
        }catch{return "配置待核对，点击查看操作方法";}
    }
    void Home(){
        Reset("安装后管理    /    当前用户    /    Windows x64");
        L("安装器  "+db.State.Installer+"     载荷  "+db.State.Revision+"     已测 MCP  "+(db.State.Service??"待复检"),14,34,32,684,true);
        L("SHA-256    "+Package.Digest,51,25);
        L("程序    "+db.State.Root,82,28);
        L("图纸    "+db.State.Work,116,32,32,535);B("打开图纸",570,112,97,()=>Process.Start(new ProcessStartInfo(db.State.Work){UseShellExecute=true}));B("更改目录",676,112,98,Switch);
        L("Agent 接入",171,31,32,183,true);L("当前用户  /  visio_diagrams  /  固定工作区",171,30,228,540);
        int y=210;
        foreach(string h in hosts){
            var host=h;
            L(h,y,36,32,125,true);L(Status(h),y,36,160,369);
            B("接入与复核",534,y,126,()=>HostPage(host),true);
            B("断开",670,y,104,()=>Disconnect(host)).Enabled=db.Prior(h)!=null;
            y+=52;
        }
        if(String.IsNullOrEmpty(message)&&!String.IsNullOrEmpty(db.State.Removal))message=db.State.Removal;
        var notice=message==""?"开始菜单可找回本窗口。改动登记后请新开会话，旧会话可能仍缓存工具。":message;
        Note(notice,321,70);
        L("试着说“用本地 Visio 工具画一张温度计向网关上报数据的架构图，给我便携审核页、原件和预览。”",396,57);
        B("复检",32,470,99,()=>Run("复检安装",()=>{db.Verify();message=Release.Display+" 的 "+Release.Files+" 项文件、三项 CLI 检查及六工具握手通过。请在新宿主会话中核验可见性。";}),true);
        B("修复",141,470,93,()=>{if(Confirm("修复此版本","从相同冻结版本恢复载荷。请先结束制图，已改变或额外的文件将单独保留。"))Run("正在修复",()=>{db.Repair();message="修复完成。变动和额外文件如有已保留在程序目录的“保留-”文件夹。";});});
        B("查看记录",245,470,104,History);B("卸载",537,470,100,Uninstall);B("关闭",648,470,126,Close);
        Done();
    }
    void History(){
        Reset("管理记录    /    最近 120 条");L(db.Record,16,32);
        var t=Put(new TextBox{Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Vertical,BackColor=Color.White,Text=String.Join(Environment.NewLine,db.State.History)},32,66,742,380);
        t.SelectionStart=t.Text.Length;t.ScrollToCaret();B("返回",651,470,123,Home,true);Done();
    }
    void Switch(){
        Reset("更改图纸工作区");L("以后将图纸保存到",30,36,32,620,true);
        var dest=Input(db.State.Work,"新图纸工作区",91);
        string affected=String.Join("、",db.State.Bindings.Keys);
        L("将更新的登记    "+(affected==""?"无":affected),158,40,32,741,true);
        Note("不会搬移或清空原有图纸。切换前请结束正在运行的制图任务。\n切换后请在宿主重新加载服务或新建会话，按提示再次确认信任并核对输出路径。",219,86);
        B("返回",520,470,100,Home);
        B("更改工作区",630,470,145,()=>{
            var path=Package.PathCheck(dest.Text,118);db.Paths(db.State.Root,path,true);
            if(Confirm("确认更改","仅更改未来输出至\n"+path+"\n受影响的服务    "+(affected==""?"无":affected)))Run("更改工作区",()=>{db.Switch(path);message="已更新工作区。请重开宿主会话或重新信任，并核对第一份新图的路径。";});
        },true);Done();
    }
    void HostPage(string h){
        Reset("接入与复核    /    "+h+"    /    仅当前用户");var b=db.Want(h,exes[h]);bool wb=h=="WorkBuddy";
        L(h+"    ·    "+Status(h),12,32,32,745,true);
        L("宿主    "+(exes[h]==""?"未发现":exes[h]),49,45,32,602);
        B("指定程序…",651,51,123,()=>{Choose(h);HostPage(h);});
        L("配置    "+b.Config,101,32);
        L("服务    "+b.Name+"    ·    本地 stdio    ·    允许宿主在所选图纸目录读写，不代替信任或制图许可",136,32);
        Put(new TextBox{Text=Hosts.Json(b),ReadOnly=true,Multiline=true,ScrollBars=ScrollBars.Vertical,BackColor=Color.White},32,175,742,100);
        int x=32;
        foreach(var item in new[]{new[]{"复制名称",b.Name},new[]{"复制程序",b.Command},new[]{"复制参数",Package.Json.Serialize(b.Args)},new[]{"复制完整配置",Hosts.Json(b)}}){
            var pair=item;B(pair[0],x,285,144,()=>Clipboard.SetText(pair[1]));x+=157;
        }
        Note(wb?"登记后打开 WorkBuddy 的“专家·技能·连接器 → 连接器 → 自定义连接器”。\n在 MCP 服务管理中找到本服务，按需在宿主内保存或重载。仅信任本项并启用，确认 6/6 工具。\n未显示时重开客户端。手动添加可用上方字段，勿覆盖原有服务。随后新建任务验证出图。":"确认后写入 Codex 当前用户配置并由本机 CLI 读回。需要先安装并登录 Codex。\n新开会话或重启客户端，在 MCP 工具列表中确认 visio_diagrams 下六个工具，再用自然语言制图。\n如果仍不可见，请复核使用的配置范围和程序路径。",334,112);
        B("返回",32,470,97,Home);B("复核登记",473,470,126,()=>{
            var old=db.Prior(h);if(old==null)throw new Exception("没有自有登记。请先登记，或在原宿主检查手动添加的服务。");
            Run("复核登记",()=>{Hosts.Validate(old);message=h+" 登记参数相符。仍须在宿主新会话中确认六个工具和实际输出。";});
        });
        B("登记 "+h,611,470,163,()=>{
            if(Confirm("确认当前用户登记","仅登记 "+h+" 的 "+b.Name+"\n"+b.Config+"\n\n程序\n"+b.Command+"\n图纸工作区\n"+db.State.Work+"\n\n不覆盖同名服务，也不更改权限。"))Run("登记 "+h,()=>{db.Bind(h,exes[h]);message=wb?"配置已登记。请在 WorkBuddy 自定义连接器中保存、信任并启用 visio_diagrams，再新建任务验证。":"已由 Codex CLI 读回登记。请通过新会话确认六个工具及实际制图。";});
        },true);Done();
    }
    void Disconnect(string h){
        if(Confirm("仅断开 "+h,"撤销本次安装在 "+h+" 的 "+Hosts.Name+" 登记，保留其他宿主和所有图纸。旧会话与信任记录请在宿主内管理。\n"+Hosts.Config(h)))
            Run("撤销登记",()=>{db.Unbind(h);message=h+" 登记已撤销。请在新会话中确认，必要时在宿主管理页重新加载。";});
    }
    void Uninstall(){
        if(db.State.Bindings.Count>0){MessageBox.Show(this,"请在管理页先分别断开已登记的宿主。若配置已变动，请核对后在原宿主移除并再次断开。","保留正在使用的程序");return;}
        var w=db.State.Work;
        if(Confirm("确认卸载 Visio 图纸管理","仅删除本次安装所属的程序、管理记录和入口。确认后窗口会关闭，请等待清理结果。遇到占用将停止。未知文件、手动添加的宿主信任记录和全部图纸保留。\n\n保留图纸目录\n"+w)){
            string last="";
            db.Report=s=>{last+=s+"\n";};
            Run("检查引用与占用",()=>{db.RemoveFromWindow();message=last;});
        }
    }
}

