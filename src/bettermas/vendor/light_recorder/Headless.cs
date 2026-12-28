using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;
using P=System.IntPtr;

// 无窗口命令行入口：复用 Capture.cs / Media.cs 的采集与编码能力，
// 不创建任何 WinForms 窗口，供 AUTO-MAS 插件内置调用。
// - 单次录制: --output <file.mp4> --seconds <n>
// - 分段缓冲: --daemon --dir <dir> --seconds <buffer> --segment-seconds <n>
//   控制文件位于缓冲目录：ready / save.request / save.ready / save.done / stop.request / error.txt
class Headless {
 [DllImport("user32")]static extern bool SetProcessDpiAwarenessContext(P context);
 [DllImport("user32")]static extern bool SetProcessDPIAware();

 static void Usage(){
  Console.Error.WriteLine("usage:");
  Console.Error.WriteLine("  LightRecorderCli --output <file.mp4> [--seconds 5] [--fps 30] [--max-height 0] [--stop-file <path>] [--cursor 0|1] [--system-audio 0|1] [--hw 0|1] [--capture-mode fullscreen|window] [--window-processes a.exe,b.exe]");
  Console.Error.WriteLine("  LightRecorderCli --daemon --dir <bufferDir> [--seconds 30] [--segment-seconds 8] [--fps 30] [--max-height 0] [--cursor 0|1] [--system-audio 0|1] [--hw 0|1] [--capture-mode fullscreen|window] [--window-processes a.exe,b.exe]");
  Console.Error.WriteLine("  LightRecorderCli --merge <output.mp4> <segment1.mp4> [segment2.mp4 ...]");
 }

 static class WindowCapture {
  [StructLayout(LayoutKind.Sequential)]struct RECT{public int Left,Top,Right,Bottom;}
  [StructLayout(LayoutKind.Sequential)]struct POINT{public int X,Y;}
  delegate bool EnumWindowsProc(P hwnd,P lparam);
  [DllImport("user32")]static extern bool EnumWindows(EnumWindowsProc callback,P lparam);
  [DllImport("user32")]static extern bool IsWindowVisible(P hwnd);
  [DllImport("user32")]static extern bool IsIconic(P hwnd);
  [DllImport("user32")]static extern P GetForegroundWindow();
  [DllImport("user32")]static extern P GetShellWindow();
  [DllImport("user32")]static extern uint GetWindowThreadProcessId(P hwnd,out uint pid);
  [DllImport("user32")]static extern bool GetClientRect(P hwnd,out RECT rect);
  [DllImport("user32")]static extern bool ClientToScreen(P hwnd,ref POINT pt);

  public static string NormalizeProcess(string name){
   name=(name??"").Trim().Trim('"').ToLowerInvariant();
   if(name.EndsWith(".exe"))name=name.Substring(0,name.Length-4);
   return name;
  }

  static string ProcessName(P hwnd,out uint pid){
   pid=0;
   try{
    GetWindowThreadProcessId(hwnd,out pid);
    if(pid==0)return "";
    using(Process process=Process.GetProcessById((int)pid)){
     return NormalizeProcess(process.ProcessName);
    }
   }catch{return "";}
  }

  static bool ClientArea(P hwnd,out Rectangle rect){
   rect=Rectangle.Empty;
   if(hwnd==P.Zero||!IsWindowVisible(hwnd)||IsIconic(hwnd))return false;
   P shell=GetShellWindow();
   if(shell!=P.Zero&&hwnd==shell)return false;
   RECT client;
   if(!GetClientRect(hwnd,out client))return false;
   int width=client.Right-client.Left,height=client.Bottom-client.Top;
   if(width<160||height<120)return false;
   POINT origin;origin.X=0;origin.Y=0;
   if(!ClientToScreen(hwnd,ref origin))return false;
   rect=new Rectangle(origin.X,origin.Y,width,height);
   return true;
  }

  public static Rectangle FindTarget(HashSet<string> processNames){
   P foreground=GetForegroundWindow();
   bool filtered=processNames!=null&&processNames.Count>0;
   if(!filtered&&foreground!=P.Zero){
    Rectangle current;
    if(ClientArea(foreground,out current)){
     uint pid;string proc=ProcessName(foreground,out pid);
     if(proc!="explorer"&&proc!="progman"&&proc!="shellhost")return current;
    }
   }
   Rectangle best=Rectangle.Empty;
   long bestArea=0;
   EnumWindows(delegate(P hwnd,P lparam){
    Rectangle rect;
    if(!ClientArea(hwnd,out rect))return true;
    uint pid;
    string proc=ProcessName(hwnd,out pid);
    if(proc.Length==0)return true;
    if(filtered){
     if(!processNames.Contains(proc))return true;
     if(hwnd==foreground){best=rect;bestArea=long.MaxValue;return false;}
    }else{
     if(proc=="explorer"||proc=="progman"||proc=="shellhost"||proc=="searchapp"||proc=="applicationframehost"||proc=="startmenuexperiencehost")return true;
    }
    long area=(long)rect.Width*rect.Height;
    if(area>bestArea){best=rect;bestArea=area;}
    return true;
   },P.Zero);
   return best;
  }
 }

 static void TargetArea(int maxHeight,string captureMode,HashSet<string> windowProcesses,out Rectangle area,out int width,out int height){
  area=Screen.PrimaryScreen.Bounds;
  if(captureMode=="window"){
   Rectangle window=WindowCapture.FindTarget(windowProcesses);
   if(!window.IsEmpty)area=window;
  }
  area.Width&=~1;area.Height&=~1;
  if(area.Width<64||area.Height<64)throw new Exception("screen or window area is too small");
  width=area.Width;height=area.Height;
  if(maxHeight>0&&maxHeight<height){
   height=maxHeight&~1;
   width=(int)Math.Round((double)area.Width*height/area.Height)&~1;
   if(width<64||height<64)throw new Exception("target resolution is too small");
  }
 }

 static bool Flag(string[] args, ref int i, string name, out string value){
  if(args[i]==name){
   if(i+1>=args.Length){ throw new ArgumentException("missing value for "+name); }
   value=args[++i];return true;
  }
  value="";return false;
 }

 static long UnixMs(){
  return (long)(DateTime.UtcNow - new DateTime(1970,1,1,0,0,0,DateTimeKind.Utc)).TotalMilliseconds;
 }

 static string SafeRead(string path){
  try{return File.Exists(path)?File.ReadAllText(path):"";}catch{return "";}
 }

 static void WriteAtomic(string path, string text){
  string tmp=path+".tmp";
  File.WriteAllText(tmp,text);
  if(File.Exists(path))File.Delete(path);
  File.Move(tmp,path);
 }

 static int OneShot(string output,double seconds,int fps,int maxHeight,bool cursor,bool systemAudio,bool hw,string stopFile,string captureMode,HashSet<string> windowProcesses){
  if(string.IsNullOrWhiteSpace(output)){Usage();return 2;}
  if(fps<5||fps>120){throw new ArgumentException("fps must be between 5 and 120");}
  if(maxHeight<0||(maxHeight!=0&&(maxHeight<240||maxHeight>4320))){throw new ArgumentException("max-height must be 0 or between 240 and 4320");}
  if(double.IsNaN(seconds)||double.IsInfinity(seconds)||seconds<0.2||seconds>600){throw new ArgumentException("seconds must be between 0.2 and 600");}
  string full=Path.GetFullPath(output);
  string dir=Path.GetDirectoryName(full);
  if(!string.IsNullOrEmpty(dir))Directory.CreateDirectory(dir);
  if(File.Exists(full))File.Delete(full);
  Rectangle area;int width,height;TargetArea(maxHeight,captureMode,windowProcesses,out area,out width,out height);
  Session session=new Session{fps=fps,width=width,height=height,area=area,path=full,mic=false,system=systemAudio,cursor=cursor,hw=hw};
  Exception err=null;
  Stopwatch wall=Stopwatch.StartNew();
  Stopwatch active=new Stopwatch();
  Thread worker=new Thread(new ThreadStart(delegate{
   try{session.Run();}catch(Exception e){err=e;}
  }));
  worker.IsBackground=true;
  worker.Start();
  while(worker.IsAlive){
   if(session.ready&&!active.IsRunning)active.Start();
   if(stopFile!=null&&File.Exists(stopFile))session.stop=true;
   if(active.IsRunning&&active.Elapsed.TotalSeconds>=seconds)session.stop=true;
   if(wall.Elapsed.TotalSeconds>=seconds+20){session.stop=true;break;}
   Thread.Sleep(20);
  }
  if(!worker.Join(8000)){
   Console.Error.WriteLine("recorder did not stop in time");
   return 5;
  }
  if(err!=null){
   Console.Error.WriteLine(err.Message);
   return 3;
  }
  if(!File.Exists(full)||new FileInfo(full).Length<=0){
   Console.Error.WriteLine("no video generated");
   return 4;
  }
  Console.WriteLine("SAVED "+full);
  return 0;
 }

 static int Daemon(string dir,double bufferSeconds,double segmentSeconds,int fps,int maxHeight,bool cursor,bool systemAudio,bool hw,string captureMode,HashSet<string> windowProcesses){
  if(string.IsNullOrWhiteSpace(dir)){Usage();return 2;}
  if(fps<5||fps>120){throw new ArgumentException("fps must be between 5 and 120");}
  if(maxHeight<0||(maxHeight!=0&&(maxHeight<240||maxHeight>4320))){throw new ArgumentException("max-height must be 0 or between 240 and 4320");}
  if(double.IsNaN(segmentSeconds)||segmentSeconds<1||segmentSeconds>60)throw new ArgumentException("segment-seconds must be between 1 and 60");
  if(double.IsNaN(bufferSeconds)||bufferSeconds<segmentSeconds||bufferSeconds>600)throw new ArgumentException("seconds must be >= segment-seconds and <= 600");
  string bufferDir=Path.GetFullPath(dir);
  Directory.CreateDirectory(bufferDir);
  string readyFile=Path.Combine(bufferDir,"ready");
  string saveRequest=Path.Combine(bufferDir,"save.request");
  string saveReady=Path.Combine(bufferDir,"save.ready");
  string saveDone=Path.Combine(bufferDir,"save.done");
  string saveAck=Path.Combine(bufferDir,"save.ack");
  string stopRequest=Path.Combine(bufferDir,"stop.request");
  string errorFile=Path.Combine(bufferDir,"error.txt");
  foreach(string f in new string[]{readyFile,saveRequest,saveReady,saveDone,saveAck,stopRequest,errorFile}){
   try{if(File.Exists(f))File.Delete(f);}catch{}
  }
  int seq=0;
  bool stop=false;
  while(!stop){
   if(File.Exists(stopRequest)){stop=true;break;}
   Rectangle area;int width,height;TargetArea(maxHeight,captureMode,windowProcesses,out area,out width,out height);
   seq++;
   long startMs=UnixMs();
   string path=Path.Combine(bufferDir,"seg_"+seq.ToString("D6")+"_"+startMs.ToString()+".mp4");
   Session session=new Session{fps=fps,width=width,height=height,area=area,path=path,mic=false,system=systemAudio,cursor=cursor,hw=hw};
   Exception err=null;
   Stopwatch wall=Stopwatch.StartNew();
   Stopwatch active=new Stopwatch();
   bool readyWritten=false, savePending=false;
   string saveToken="";
   Thread worker=new Thread(new ThreadStart(delegate{
    try{session.Run();}catch(Exception e){err=e;}
   }));
   worker.IsBackground=true;
   worker.Start();
   while(worker.IsAlive){
    if(session.ready){
     if(active!=null&&!active.IsRunning)active.Start();
     if(!readyWritten&&!File.Exists(readyFile)){
      WriteAtomic(readyFile,"ok");
      readyWritten=true;
     }
    }
    if(File.Exists(stopRequest)){stop=true;session.stop=true;}
    if(File.Exists(saveRequest)&&!savePending){
     saveToken=SafeRead(saveRequest).Trim();
     if(saveToken.Length>0){savePending=true;session.stop=true;}
    }
    if(active.IsRunning&&active.Elapsed.TotalSeconds>=segmentSeconds)session.stop=true;
    if(wall.Elapsed.TotalSeconds>=segmentSeconds+20){session.stop=true;break;}
    Thread.Sleep(15);
   }
   if(!worker.Join(8000)){
    File.WriteAllText(errorFile,"recorder did not stop in time");
    return 5;
   }
   if(err!=null){
    File.WriteAllText(errorFile,err.Message);
    Console.Error.WriteLine(err.Message);
    return 3;
   }
   if(!File.Exists(path)||new FileInfo(path).Length<=0){
    File.WriteAllText(errorFile,"no video generated");
    Console.Error.WriteLine("no video generated");
    return 4;
   }
   Console.WriteLine("SEGMENT "+path);
   // 只保留覆盖缓冲时长所需的最新分段，暂停保存期间不清理。
   try{
    long keepMs=(long)((bufferSeconds+segmentSeconds*2+5)*1000);
    long cutoff=UnixMs()-keepMs;
    foreach(string file in Directory.GetFiles(bufferDir,"seg_*.mp4")){
     string name=Path.GetFileNameWithoutExtension(file);
     string[] parts=name.Split('_');
     long started;
     if(parts.Length==3&&long.TryParse(parts[2],out started)&&started<cutoff&&file!=path){
      try{File.Delete(file);}catch{}
     }
    }
   }catch{}
   if(stop)break;
   if(savePending){
    // 通知插件当前分段落盘完成；等待插件合并完所有片段后再继续录制。
    WriteAtomic(saveReady,saveToken);
    while(SafeRead(saveDone).Trim()!=saveToken){
     if(File.Exists(stopRequest)){stop=true;break;}
     Thread.Sleep(25);
    }
    if(!stop){
     try{if(SafeRead(saveRequest).Trim()==saveToken)File.Delete(saveRequest);}catch{}
     try{if(SafeRead(saveReady).Trim()==saveToken)File.Delete(saveReady);}catch{}
     try{if(SafeRead(saveDone).Trim()==saveToken)File.Delete(saveDone);}catch{}
     try{WriteAtomic(saveAck,saveToken);}catch{}
    }
   }
  }
  try{if(File.Exists(readyFile))File.Delete(readyFile);}catch{}
  return 0;
 }

 [STAThread]public static int Main(string[] args){
  try{if(!SetProcessDpiAwarenessContext(new P(-4)))SetProcessDPIAware();}catch{try{SetProcessDPIAware();}catch{}}
  if(args.Length>=3&&args[0]=="--merge"){
   try{
    string[] mergeSegments=new string[args.Length-2];
    Array.Copy(args,2,mergeSegments,0,mergeSegments.Length);
    return MfMerge.Run(args[1],mergeSegments);
   }catch(Exception e){
    Console.Error.WriteLine(e.Message);
    return 1;
   }
  }
  try{
   bool daemon=false;
   string output=null,stopFile=null,dir=null,captureMode="fullscreen",windowProcessesRaw="";
   double seconds=5,segmentSeconds=8;
   int fps=30,maxHeight=0;
   bool cursor=true,systemAudio=false,hw=true;
   for(int i=0;i<args.Length;i++){
    string value;
    if(args[i]=="--version"){Console.WriteLine("LightRecorderCli 1.0.2 (headless wrapper)");return 0;}
    if(args[i]=="--help"||args[i]=="-h"){Usage();return 0;}
    if(args[i]=="--daemon"){daemon=true;continue;}
    if(Flag(args,ref i,"--output",out value)){output=value;continue;}
    if(Flag(args,ref i,"--stop-file",out value)){stopFile=value;continue;}
    if(Flag(args,ref i,"--dir",out value)){dir=value;continue;}
    if(Flag(args,ref i,"--seconds",out value)){seconds=double.Parse(value,System.Globalization.CultureInfo.InvariantCulture);continue;}
    if(Flag(args,ref i,"--segment-seconds",out value)){segmentSeconds=double.Parse(value,System.Globalization.CultureInfo.InvariantCulture);continue;}
    if(Flag(args,ref i,"--fps",out value)){fps=int.Parse(value,System.Globalization.CultureInfo.InvariantCulture);continue;}
    if(Flag(args,ref i,"--max-height",out value)){maxHeight=int.Parse(value,System.Globalization.CultureInfo.InvariantCulture);continue;}
    if(Flag(args,ref i,"--cursor",out value)){cursor=value!="0";continue;}
    if(Flag(args,ref i,"--system-audio",out value)){systemAudio=value!="0";continue;}
    if(Flag(args,ref i,"--hw",out value)){hw=value!="0";continue;}
    if(Flag(args,ref i,"--capture-mode",out value)){captureMode=value.Trim().ToLowerInvariant();continue;}
    if(Flag(args,ref i,"--window-processes",out value)){windowProcessesRaw=value;continue;}
    throw new ArgumentException("unknown argument: "+args[i]);
   }
   if(captureMode!="fullscreen"&&captureMode!="window")throw new ArgumentException("capture-mode must be fullscreen or window");
   HashSet<string> windowProcesses=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
   foreach(string raw in windowProcessesRaw.Split(new char[]{',',';'},StringSplitOptions.RemoveEmptyEntries)){
    string name=WindowCapture.NormalizeProcess(raw);
    if(name.Length>0)windowProcesses.Add(name);
   }
   if(daemon)return Daemon(dir,seconds,segmentSeconds,fps,maxHeight,cursor,systemAudio,hw,captureMode,windowProcesses);
   return OneShot(output,seconds,fps,maxHeight,cursor,systemAudio,hw,stopFile,captureMode,windowProcesses);
  }catch(Exception e){
   Console.Error.WriteLine(e.Message);
   return 1;
  }
 }
}