using System;
using System.IO;
using System.Diagnostics;
using System.Drawing;
using System.Windows.Forms;
using System.Runtime.InteropServices;
using System.Threading;
using P=System.IntPtr;
class Crop:Form{
 Point a,tip;Rectangle box;bool drag;
 readonly Pen outline=new Pen(Color.Black,6),highlight=new Pen(Color.Yellow,3);
 protected override void Dispose(bool disposing){if(disposing){outline.Dispose();highlight.Dispose();}base.Dispose(disposing);}
 public Rectangle Area;
 public Crop(){
 AutoScaleMode=AutoScaleMode.None;StartPosition=FormStartPosition.Manual;FormBorderStyle=FormBorderStyle.None;Bounds=SystemInformation.VirtualScreen;
 BackColor=Color.Black;Opacity=.48;Cursor=Cursors.Arrow;DoubleBuffered=true;TopMost=true;ShowInTaskbar=false;
 }
 protected override void OnShown(EventArgs e){base.OnShown(e);tip=PointToClient(Cursor.Position);Cursor.Current=Cursors.Arrow;Invalidate();}
 protected override void OnKeyDown(KeyEventArgs e){if(e.KeyCode==Keys.Escape)Close();}
 protected override void OnMouseDown(MouseEventArgs e){if(e.Button!=MouseButtons.Left){Close();return;}tip=a=e.Location;drag=true;Capture=true;Invalidate();}
 protected override void OnMouseMove(MouseEventArgs e){
 if(!drag){Invalidate(new Rectangle(tip.X-26,tip.Y-26,52,52));tip=e.Location;Invalidate(new Rectangle(tip.X-26,tip.Y-26,52,52));return;}
 tip=e.Location;
 box=new Rectangle(Math.Min(a.X,e.X),Math.Min(a.Y,e.Y),Math.Abs(a.X-e.X)&~1,Math.Abs(a.Y-e.Y)&~1);Invalidate();}
 protected override void OnMouseUp(MouseEventArgs e){if(!drag)return;OnMouseMove(e);drag=false;
 if(box.Width>=64&&box.Height>=64){Area=RectangleToScreen(box);DialogResult=DialogResult.OK;}else Close();}
 protected override void OnPaint(PaintEventArgs e){
 if(drag){e.Graphics.FillRectangle(Brushes.LightSlateGray,box);e.Graphics.DrawRectangle(Pens.White,box);}
 using(var f=new Font("Microsoft YaHei UI",15,FontStyle.Bold)){
 string msg=drag?box.Width+" × "+box.Height:"按住鼠标左键拖选区域     Esc 取消";
 var r=drag?box:RectangleToClient(Screen.FromPoint(Cursor.Position).Bounds);
 e.Graphics.DrawString(msg,f,Brushes.White,r.X+Math.Max(0,(r.Width-e.Graphics.MeasureString(msg,f).Width)/2),r.Y+r.Height/2-15);
 }
 e.Graphics.SmoothingMode=System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
 var ring=new Rectangle(tip.X-18,tip.Y-18,36,36);
 e.Graphics.DrawEllipse(outline,ring);e.Graphics.DrawEllipse(highlight,ring);
 }
}
class Recorder:Form{
 [DllImport("user32")]static extern bool SetProcessDpiAwarenessContext(P context);
 [DllImport("user32")]static extern bool SetProcessDPIAware();
 [DllImport("user32")]static extern bool RegisterHotKey(P hwnd,int id,int mod,int key);
 [DllImport("user32")]static extern bool UnregisterHotKey(P hwnd,int id);
 [DllImport("user32")]static extern bool SetWindowDisplayAffinity(P hwnd,int mode);
 [STAThread]public static void Main(){
 try{if(!SetProcessDpiAwarenessContext(new P(-4)))SetProcessDPIAware();}catch{SetProcessDPIAware();}
 Application.EnableVisualStyles();Application.Run(new Recorder());}
 Color navy=Color.FromArgb(26,38,61),muted=Color.FromArgb(86,101,124),red=Color.FromArgb(218,48,62),pale=Color.FromArgb(235,240,247);
 Panel home=new Panel(),bar=new Panel();
 Button full,region,go,pause,end;CheckBox sys,mic,pointer,hardware;Label status,info,timer,folderLabel,keys;ComboBox rate;
 string folder=Environment.GetFolderPath(Environment.SpecialFolder.MyVideos),last="";
 static readonly string preference=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"LightRecorder.folder");
 Rectangle area;Session session;bool custom,key1,key2,choosing;Rectangle prior;float scale;
 int D(int v){return (int)Math.Round(v*scale);}
 Size S(int w,int h){return new Size(D(w),D(h));}
 T Put<T>(Control parent,T c,string text,int x,int y,int w,int h,int size,bool bold) where T:Control{
 c.Text=text;c.Bounds=new Rectangle(new Point(D(x),D(y)),S(w,h));c.Font=new Font("Microsoft YaHei UI",D(size),bold?FontStyle.Bold:FontStyle.Regular,GraphicsUnit.Pixel);
 c.ForeColor=navy;parent.Controls.Add(c);return c;}
 Label L(Control p,string t,int x,int y,int w,int h,int size,bool b=false){
 return Put(p,new Label{TextAlign=ContentAlignment.MiddleLeft,AutoEllipsis=true},t,x,y,w,h,size,b);}
 Button B(Control p,string t,int x,int y,int w,int h,Action fn){
 var btn=Put(p,new Button{FlatStyle=FlatStyle.Flat,Cursor=Cursors.Hand,BackColor=pale},t,x,y,w,h,14,true);
 btn.FlatAppearance.BorderSize=0;btn.Click+=delegate{fn();};return btn;}
 CheckBox C(string t,int x,int y,bool check){return Put(home,new CheckBox{Checked=check},t,x,y,165,32,14,false);}
 void PaintButton(Button b,Color bg){b.BackColor=bg;b.ForeColor=bg==pale?navy:Color.White;}
 public Recorder(){
 AutoScaleMode=AutoScaleMode.None;using(Graphics g=CreateGraphics())scale=Math.Min(g.DpiX/96f,(Screen.PrimaryScreen.WorkingArea.Height-60)/460f);
 Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);Text="轻录屏";FormBorderStyle=FormBorderStyle.FixedSingle;MaximizeBox=false;StartPosition=FormStartPosition.CenterScreen;
 ClientSize=S(404,460);BackColor=Color.White;home.Dock=bar.Dock=DockStyle.Fill;Controls.Add(home);Controls.Add(bar);bar.Visible=false;
 L(home,"轻录屏",22,14,130,42,24,true);L(home,"MP4   /   H.264",264,20,120,30,14,true).ForeColor=muted;
 full=B(home,"主屏全屏",24,70,173,42,delegate{custom=false;UpdateArea();});
 region=B(home,"拖选区域",207,70,173,42,SelectArea);
 info=L(home,"",23,117,230,32,14);info.ForeColor=muted;
 rate=Put(home,new ComboBox{DropDownStyle=ComboBoxStyle.DropDownList},"",260,120,120,30,14,false);
 rate.Items.AddRange(new object[]{"30 FPS","60 FPS"});rate.SelectedIndex=0;
 sys=C("系统声音",25,163,true);mic=C("麦克风",210,163,false);pointer=C("鼠标指针",25,200,true);hardware=C("允许硬件编码",210,200,true);
 if(String.IsNullOrEmpty(folder))folder=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),"Videos");
 try{
 if(File.Exists(preference)){
 string saved=File.ReadAllText(preference);
 if(Directory.Exists(saved)&&Path.IsPathRooted(saved))folder=saved;
 }
 }catch(IOException){}catch(UnauthorizedAccessException){}
 L(home,"保存位置",22,235,252,19,12).ForeColor=muted;
 folderLabel=L(home,folder,22,254,252,25,13);folderLabel.ForeColor=navy;
 B(home,"更改位置",282,246,98,34,Change);
 status=L(home,"准备就绪",22,295,250,36,13,true);
 B(home,"打开目录",282,295,98,34,OpenFolder);
 go=B(home,"●   开始录制",24,350,356,52,Start);PaintButton(go,red);
 keys=L(home,"",22,409,365,38,12);keys.ForeColor=muted;keys.TextAlign=ContentAlignment.MiddleCenter;
 timer=L(bar,"正在启动",10,5,134,40,16,true);timer.ForeColor=red;
 pause=B(bar,"暂停",145,6,70,38,Pause);end=B(bar,"停止",222,6,70,38,Stop);PaintButton(end,red);
 UpdateArea();
 var tick=new System.Windows.Forms.Timer{Interval=150};tick.Tick+=delegate{if(session!=null&&session.ready&&!session.stop){
 timer.Text=(session.pause?"暂停  ":"●  ")+session.clock.Elapsed.ToString(@"hh\:mm\:ss");pause.Enabled=true;}};tick.Start();
 }
 protected override void OnShown(EventArgs e){base.OnShown(e);
 key1=RegisterHotKey(Handle,1,0x4003,(int)Keys.F9);key2=RegisterHotKey(Handle,2,0x4003,(int)Keys.F8);
 keys.Text=(key1?"Ctrl+Alt+F9 开始 / 停止":"开始快捷键被占用")+"     "+(key2?"Ctrl+Alt+F8 暂停":"暂停快捷键被占用");}
 protected override void WndProc(ref Message m){if(m.Msg==0x312&&!choosing){if(m.WParam.ToInt32()==1){if(session==null)Start();else Stop();}else Pause();}base.WndProc(ref m);}
 protected override void OnFormClosing(FormClosingEventArgs e){if(session!=null){e.Cancel=true;Stop();}else{UnregisterHotKey(Handle,1);UnregisterHotKey(Handle,2);}base.OnFormClosing(e);}
 void UpdateArea(){if(!custom)area=Screen.PrimaryScreen.Bounds;area.Width&=~1;area.Height&=~1;
 PaintButton(full,custom?pale:navy);PaintButton(region,custom?navy:pale);
 info.Text=area.Width+" × "+area.Height+(custom?"   已选区域":"   主显示器");}
 void SelectArea(){choosing=true;Hide();try{using(var d=new Crop()){if(d.ShowDialog()==DialogResult.OK){custom=true;area=d.Area;UpdateArea();}}}finally{Show();choosing=false;}}
 void Change(){choosing=true;try{using(var d=new FolderBrowserDialog{SelectedPath=folder,Description="选择视频保存位置"})if(d.ShowDialog(this)==DialogResult.OK)UseFolder(d.SelectedPath);}finally{choosing=false;}}
 void UseFolder(string path){
 folderLabel.Text=folder=path;last="";
 try{File.WriteAllText(preference,path);status.Text="准备就绪";}
 catch(Exception){status.Text="仅本次生效，无法保存设置";}
 }
 void OpenFolder(){try{Directory.CreateDirectory(folder);if(File.Exists(last))Process.Start("explorer.exe","/select,\""+last+"\"");else Process.Start("explorer.exe","\""+folder+"\"");}catch(Exception ex){Error(ex);}}
 void Error(Exception ex){choosing=true;MessageBox.Show(this,ex.Message,"轻录屏",MessageBoxButtons.OK,MessageBoxIcon.Warning);choosing=false;}
 void Start(){
 if(session!=null||choosing)return;UpdateArea();
 try{Directory.CreateDirectory(folder);}catch(Exception e){Error(e);return;}
 string dest;do{dest=Path.Combine(folder,"轻录屏_"+DateTime.Now.ToString("yyyyMMdd_HHmmss_fff")+".mp4");}while(File.Exists(dest));
 var s=new Session{fps=rate.SelectedIndex==0?30:60,area=area,path=dest,mic=mic.Checked,system=sys.Checked,cursor=pointer.Checked,hw=hardware.Checked};
 session=s;WindowState=FormWindowState.Normal;prior=Bounds;home.Hide();bar.Show();TopMost=true;ClientSize=S(302,50);
 Rectangle r=Screen.FromControl(this).WorkingArea;Location=new Point(r.Right-Width-14,r.Top+14);
 pause.Text="暂停";pause.Enabled=false;end.Enabled=true;timer.Text="正在启动";
 SetWindowDisplayAffinity(Handle,0x11);
 var worker=new Thread(new ThreadStart(delegate{
 Exception err=null;try{s.Run();}catch(Exception e){err=e;}
 BeginInvoke(new Action(delegate{Done(s,err);}));
 }));worker.Start();
 }
 void Pause(){if(session==null||!session.ready||session.stop)return;session.pause=!session.pause;pause.Text=session.pause?"继续":"暂停";}
 void Stop(){if(session==null)return;session.stop=true;timer.Text="正在保存";end.Enabled=pause.Enabled=false;}
 void Done(Session s,Exception err){
 SetWindowDisplayAffinity(Handle,0);session=null;TopMost=false;WindowState=FormWindowState.Normal;Bounds=prior;bar.Hide();home.Show();Activate();
 if(err==null&&File.Exists(s.path)&&new FileInfo(s.path).Length>0){last=s.path;status.Text="已保存  "+Path.GetFileName(last);}
 else{status.Text="录制未完成";Error(new Exception((err==null?"没有生成视频":err.Message+"  (0x"+err.HResult.ToString("X8")+")")+"\n可尝试缩小区域、关闭硬件编码或检查系统媒体组件。"));}
 }
}
