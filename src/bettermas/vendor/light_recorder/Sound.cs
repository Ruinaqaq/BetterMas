using System;
using System.Runtime.InteropServices;
using System.Collections.Generic;
using P=System.IntPtr;
class Sound:Com {
 [DllImport("ole32")]static extern int CoCreateInstance(ref Guid cls,P outer,int flags,ref Guid iid,out P obj);
 delegate int Default(P p,int kind,int role,out P device);
 delegate int Activate(P p,ref Guid iid,int flags,P options,out P client);
 delegate int Mix(P p,out P fmt);
 delegate int Init(P p,int share,int flags,long duration,long period,P fmt,P session);
 delegate int Service(P p,ref Guid iid,out P capture);
 delegate int Read(P p,out P data,out int frames,out int flags,P pos,P time);
 P client,capture;int channels,rate,bits,acc;bool floating,running;
 Queue<float> q=new Queue<float>();
 public void Open(bool mic){
 Guid cls=new Guid("bcde0395e52f467c8e3dc4579291692e"),iid=new Guid("a95664d296144f35a746de8db63617e6");
 P e,dev,fmt;Check(CoCreateInstance(ref cls,P.Zero,1,ref iid,out e));Hold(e);
 Check(Fn<Default>(e,4)(e,mic?1:0,0,out dev));Hold(dev);
 iid=new Guid("1cb9ad4cdbfa4c32b178c2f568a703b2");
 Check(Fn<Activate>(dev,3)(dev,ref iid,23,P.Zero,out client));Hold(client);
 Check(Fn<Mix>(client,8)(client,out fmt));
 try{
 int tag=Marshal.ReadInt16(fmt);if(tag==-2)tag=Marshal.ReadInt32(fmt,24);
 channels=Marshal.ReadInt16(fmt,2);rate=Marshal.ReadInt32(fmt,4);bits=Marshal.ReadInt16(fmt,14);
 floating=tag==3 && bits==32;
 if(!floating && !(tag==1 && (bits==16||bits==32)))throw new Exception("音频格式不支持，请将设备设为 16 位 PCM");
 Check(Fn<Init>(client,3)(client,0,mic?0:0x20000,10000000,0,fmt,P.Zero));
 }finally{Marshal.FreeCoTaskMem(fmt);}
 iid=new Guid("c8adbd64e71e48a0a4de185c395cd317");
 Check(Fn<Service>(client,14)(client,ref iid,out capture));Hold(capture);
 Check(Fn<Simple>(client,10)(client));running=true;
 }
 unsafe float Value(P p,int i){return floating?((float*)p)[i]:bits==16?((short*)p)[i]/32768f:((int*)p)[i]/2147483648f;}
 public void Pump(bool discard){
 for(;;){P data;int n,f;int hr=Fn<Read>(capture,3)(capture,out data,out n,out f,P.Zero,P.Zero);Check(hr);if(n==0)break;
 if(!discard)for(int i=0;i<n;i++){
 acc+=48000;while(acc>=rate){acc-=rate;
 for(int c=0;c<2;c++)q.Enqueue((f&2)!=0?0:Value(data,i*channels+(channels>1?c:0)));
 }}
 Check(Fn<Num>(capture,4)(capture,n));
 }
 if(discard)q.Clear();while(q.Count>192000)q.Dequeue();
 }
 public float Next(){return q.Count>0?q.Dequeue():0;}
 public override void Dispose(){if(running)Fn<Simple>(client,11)(client);base.Dispose();}
}
