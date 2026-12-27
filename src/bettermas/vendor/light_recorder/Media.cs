using System;
using System.Runtime.InteropServices;
using System.Collections.Generic;
using P=System.IntPtr;
class Com : IDisposable {
 protected List<P> refs=new List<P>();
 protected P Hold(P p){refs.Add(p);return p;}
 public virtual void Dispose(){for(int i=refs.Count-1;i>=0;i--)Marshal.Release(refs[i]);refs.Clear();}
 public static T Fn<T>(P p,int i){return (T)(object)Marshal.GetDelegateForFunctionPointer(Marshal.ReadIntPtr(Marshal.ReadIntPtr(p),i*8),typeof(T));}
 protected static void Check(int hr){if(hr<0)Marshal.ThrowExceptionForHR(hr);}
 protected delegate int Simple(P p);
 protected delegate int Num(P p,int n);
}
class Movie:Com {
 [DllImport("mfplat")] static extern int MFStartup(int v,int f);
 [DllImport("mfplat")] static extern int MFShutdown();
 [DllImport("mfplat")] static extern int MFCreateMediaType(out P p);
 [DllImport("mfplat")] static extern int MFCreateAttributes(out P p,int n);
 [DllImport("mfplat")] static extern int MFCreateMemoryBuffer(int n,out P p);
 [DllImport("mfplat")] static extern int MFCreateSample(out P p);
 [DllImport("mfreadwrite",CharSet=CharSet.Unicode,ExactSpelling=true)] static extern int MFCreateSinkWriterFromURL(string path,P stream,P attr,out P writer);
 delegate int GuidSet(P p,ref Guid k,ref Guid v);
 delegate int IntSet(P p,ref Guid k,int v);
 delegate int LongSet(P p,ref Guid k,long v);
 delegate int Add(P p,P type,out int index);
 delegate int Input(P p,int index,P type,P attr);
 delegate int Write(P p,int index,P sample);
 delegate int TimeSet(P p,long t);
 delegate int Attach(P p,P b);
 delegate int Lock(P p,out P data,P max,P len);
 static void Set(P p,string key,int v){Guid k=new Guid(key);Check(Fn<IntSet>(p,21)(p,ref k,v));}
 static void Pair(P p,string key,int a,int b){Guid k=new Guid(key);Check(Fn<LongSet>(p,22)(p,ref k,((long)a<<32)|(uint)b));}
 static void Id(P p,string key,string v){Guid k=new Guid(key),g=new Guid(v);Check(Fn<GuidSet>(p,24)(p,ref k,ref g));}
 const string suffix="-0000-0010-8000-00aa00389b71";
 P TypeOf(bool video,bool output){
 P t;Check(MFCreateMediaType(out t));Hold(t);
 Id(t,"48eba18ef8c94687bf110a74c9f96a8f",(video?"73646976":"73647561")+suffix);
 Id(t,"f7e34c9a42e84714b74bcb29d72c35e5",(video?(output?"34363248":"00000016"):(output?"00001610":"00000001"))+suffix);
 if(video){
 if(output)Set(t,"20332624fb0d4d9ebd0dcbf6786c102e",(int)Math.Min(40000000,Math.Max(2000000,w*(double)h*fps*.14)));
 Set(t,"e2724bb8e6764806b4b2a8d6efb44ccd",2);
 Pair(t,"1652c33dd6b24012b83472030849a37d",w,h);
 Pair(t,"c459a2e83d2c4e44b132fee5156c7bb0",fps,1);
 Pair(t,"c6376a1e8d0a4027be456d9a0ad39bb6",1,1);
 }else{
 Set(t,"37e48bf5645e4c5b89deada9e29b696a",2);
 Set(t,"5faeeae702904c319e8ac534f68d9dba",48000);
 Set(t,"f2deb57f40fa4764aa33ed4f2d1ff669",16);
 Set(t,"1aab75c8cfef451cab95ac034b8e1731",output?16000:192000);
 if(!output)Set(t,"322de2309eeb43bdab7aff412251541d",4);
 }
 return t;
 }
 P writer;int w,h,fps,vid,aud;bool started,writing;
 public void Open(string path,int width,int height,int rate,bool sound,bool hw){
 w=width;h=height;fps=rate;Check(MFStartup(0x20070,0));started=true;
 P a;Check(MFCreateAttributes(out a,2));Hold(a);
 if(hw)Set(a,"a634a91c822b41b9a4944de4643612b0",1);
 Check(MFCreateSinkWriterFromURL(path,P.Zero,a,out writer));Hold(writer);
 Add add=Fn<Add>(writer,3);Input input=Fn<Input>(writer,4);
 Check(add(writer,TypeOf(true,true),out vid));
 if(sound)Check(add(writer,TypeOf(false,true),out aud));
 Check(input(writer,vid,TypeOf(true,false),P.Zero));
 if(sound)Check(input(writer,aud,TypeOf(false,false),P.Zero));
 Check(Fn<Simple>(writer,5)(writer));writing=true;
 }
 [DllImport("kernel32",EntryPoint="RtlMoveMemory")]static extern void Copy(P dst,P src,int n);
 public void Send(P pixels,short[] audio,int bytes,long time,long duration){
 P b=P.Zero,s=P.Zero,d;
 try{
 Check(MFCreateMemoryBuffer(bytes,out b));Check(Fn<Lock>(b,3)(b,out d,P.Zero,P.Zero));
 if(audio==null)Copy(d,pixels,bytes);else Marshal.Copy(audio,0,d,bytes/2);
 Check(Fn<Simple>(b,4)(b));Check(Fn<Num>(b,6)(b,bytes));
 Check(MFCreateSample(out s));Check(Fn<Attach>(s,42)(s,b));
 Check(Fn<TimeSet>(s,36)(s,time));Check(Fn<TimeSet>(s,38)(s,duration));
 Check(Fn<Write>(writer,6)(writer,audio==null?vid:aud,s));
 }finally{if(s!=P.Zero)Marshal.Release(s);if(b!=P.Zero)Marshal.Release(b);}
 }
 public override void Dispose(){try{if(writing)Check(Fn<Simple>(writer,11)(writer));}finally{base.Dispose();if(started)MFShutdown();}}
}
