using System;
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
  Console.Error.WriteLine("  LightRecorderCli --output <file.mp4> [--seconds 5] [--fps 30] [--max-height 0] [--stop-file <path>] [--cursor 0|1] [--hw 0|1]");
  Console.Error.WriteLine("  LightRecorderCli --daemon --dir <bufferDir> [--seconds 30] [--segment-seconds 8] [--fps 30] [--max-height 0] [--cursor 0|1] [--hw 0|1]");
 }

 static void TargetArea(int maxHeight,out Rectangle area,out int width,out int height){
  area=Screen.PrimaryScreen.Bounds;
  area.Width&=~1;area.Height&=~1;
  if(area.Width<64||area.Height<64)throw new Exception("screen area is too small");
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

 static int OneShot(string output,double seconds,int fps,int maxHeight,bool cursor,bool hw,string stopFile){
  if(string.IsNullOrWhiteSpace(output)){Usage();return 2;}
  if(fps<5||fps>120){throw new ArgumentException("fps must be between 5 and 120");}
  if(maxHeight<0||(maxHeight!=0&&(maxHeight<240||maxHeight>4320))){throw new ArgumentException("max-height must be 0 or between 240 and 4320");}
  if(double.IsNaN(seconds)||double.IsInfinity(seconds)||seconds<0.2||seconds>600){throw new ArgumentException("seconds must be between 0.2 and 600");}
  string full=Path.GetFullPath(output);
  string dir=Path.GetDirectoryName(full);
  if(!string.IsNullOrEmpty(dir))Directory.CreateDirectory(dir);
  if(File.Exists(full))File.Delete(full);
  Rectangle area;int width,height;TargetArea(maxHeight,out area,out width,out height);
  Session session=new Session{fps=fps,width=width,height=height,area=area,path=full,mic=false,system=false,cursor=cursor,hw=hw};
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

 static int Daemon(string dir,double bufferSeconds,double segmentSeconds,int fps,int maxHeight,bool cursor,bool hw){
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
  Rectangle area;int width,height;TargetArea(maxHeight,out area,out width,out height);
  int seq=0;
  bool stop=false;
  while(!stop){
   if(File.Exists(stopRequest)){stop=true;break;}
   seq++;
   long startMs=UnixMs();
   string path=Path.Combine(bufferDir,"seg_"+seq.ToString("D6")+"_"+startMs.ToString()+".mp4");
   Session session=new Session{fps=fps,width=width,height=height,area=area,path=path,mic=false,system=false,cursor=cursor,hw=hw};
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
  try{
   bool daemon=false;
   string output=null,stopFile=null,dir=null;
   double seconds=5,segmentSeconds=8;
   int fps=30,maxHeight=0;
   bool cursor=true,hw=true;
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
    if(Flag(args,ref i,"--hw",out value)){hw=value!="0";continue;}
    throw new ArgumentException("unknown argument: "+args[i]);
   }
   if(daemon)return Daemon(dir,seconds,segmentSeconds,fps,maxHeight,cursor,hw);
   return OneShot(output,seconds,fps,maxHeight,cursor,hw,stopFile);
  }catch(Exception e){
   Console.Error.WriteLine(e.Message);
   return 1;
  }
 }
}