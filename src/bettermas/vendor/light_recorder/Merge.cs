using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using P = System.IntPtr;

// 无界面录屏的分段合并器：
// - 分辨率与编码参数一致时直接透传原始 H264/AAC 样本，无损且保留音轨；
// - 分辨率变化时用 Media Foundation 转码视频，在 NV12 平面上缩放，并保留/重编码音轨。
class MfMerge {
    [DllImport("mfplat")] static extern int MFStartup(int v, int f);
    [DllImport("mfplat")] static extern int MFShutdown();
    [DllImport("mfplat")] static extern int MFCreateMediaType(out P p);
    [DllImport("mfplat")] static extern int MFCreateMemoryBuffer(int n, out P p);
    [DllImport("mfplat")] static extern int MFCreateSample(out P p);
    [DllImport("mfreadwrite", CharSet = CharSet.Unicode, ExactSpelling = true)] static extern int MFCreateSourceReaderFromURL(string url, P attr, out P reader);
    [DllImport("mfreadwrite", CharSet = CharSet.Unicode, ExactSpelling = true)] static extern int MFCreateSinkWriterFromURL(string path, P stream, P attr, out P writer);

    delegate int Simple(P p);
    delegate int Num(P p, int n);
    delegate int GetNative(P p, int idx, int typeIdx, out P type);
    delegate int GetMajor(P p, out Guid g);
    delegate int SetCurType(P p, int idx, P reserved, P type);
    delegate int AddStream(P p, P type, out int index);
    delegate int SetInput(P p, int index, P type, P attr);
    delegate int WriteSample(P p, int index, P sample);
    delegate int ReadSample(P p, int idx, int flags, out int actual, out int streamFlags, out long ts, out P sample);
    delegate int TimeSet(P p, long t);
    delegate int TimeGet(P p, out long t);
    delegate int Attach(P p, P b);
    delegate int Lock(P p, out P data, P max, P len);
    delegate int GetLen(P p, out int len);
    delegate int ConvertBuf(P p, out P buf);
    delegate int GuidSet(P p, ref Guid k, ref Guid v);
    delegate int IntSet(P p, ref Guid k, int v);
    delegate int LongSet(P p, ref Guid k, long v);
    delegate int GetAttrGuid(P p, ref Guid key, out Guid val);
    delegate int GetU64(P p, ref Guid key, out long val);
    delegate int GetU32(P p, ref Guid key, out int val);

    static T Fn<T>(P p, int i) {
        return (T)(object)Marshal.GetDelegateForFunctionPointer(
            Marshal.ReadIntPtr(Marshal.ReadIntPtr(p), i * 8), typeof(T));
    }

    static void Check(int hr, string what) {
        if (hr < 0) throw new Exception(what + " hr=" + hr.ToString("X8"));
    }

    static void Release(P p) {
        if (p != P.Zero) Marshal.Release(p);
    }

    const string SUFFIX = "-0000-0010-8000-00aa00389b71";
    static Guid MAJOR_VIDEO = new Guid("73646976" + SUFFIX);
    static Guid MAJOR_AUDIO = new Guid("73647561" + SUFFIX);
    static Guid KEY_FRAME = new Guid("1652c33d-d6b2-4012-b834-72030849a37d");
    static Guid KEY_RATE = new Guid("c459a2e8-3d2c-4e44-b132-fee5156c7bb0");
    static Guid KEY_SUBTYPE = new Guid("f7e34c9a-42e8-4714-b74b-cb29d72c35e5");
    static Guid KEY_SR = new Guid("5faeeae7-0290-4c31-9e8a-c534f68d9dba");
    static Guid KEY_CH = new Guid("37e48bf5-645e-4c5b-89de-ada9e29b696a");

    class MediaInfo {
        public int Width, Height, Fps;
        public int VideoIndex = -1, AudioIndex = -1;
        public bool HasAudio;
        public Guid VideoSubtype, AudioSubtype;
        public int AudioSampleRate, AudioChannels;
    }

    static MediaInfo Probe(string path) {
        MediaInfo info = new MediaInfo();
        P reader = P.Zero;
        try {
            Check(MFCreateSourceReaderFromURL(path, P.Zero, out reader), "open probe");
            for (int i = 0; i < 16; i++) {
                P t;
                int hr = Fn<GetNative>(reader, 5)(reader, i, 0, out t);
                if (hr < 0) break;
                try {
                    Guid g = Guid.Empty;
                    Fn<GetMajor>(t, 33)(t, out g);
                    Guid sub = Guid.Empty;
                    Guid subKey = KEY_SUBTYPE;
                    Fn<GetAttrGuid>(t, 10)(t, ref subKey, out sub);
                    if (g == MAJOR_VIDEO) {
                        info.VideoIndex = i;
                        info.VideoSubtype = sub;
                        long fs = 0;
                        Guid frameKey = KEY_FRAME;
                        Fn<GetU64>(t, 8)(t, ref frameKey, out fs);
                        info.Width = (int)(fs >> 32);
                        info.Height = (int)(fs & 0xffffffffL);
                        long fr = 0;
                        Guid rateKey = KEY_RATE;
                        Fn<GetU64>(t, 8)(t, ref rateKey, out fr);
                        info.Fps = (int)(fr >> 32);
                    } else if (g == MAJOR_AUDIO) {
                        info.AudioIndex = i;
                        info.AudioSubtype = sub;
                        info.HasAudio = true;
                        int ch = 0, sr = 0;
                        Guid chKey = KEY_CH, srKey = KEY_SR;
                        Fn<GetU32>(t, 7)(t, ref chKey, out ch);
                        Fn<GetU32>(t, 7)(t, ref srKey, out sr);
                        info.AudioChannels = ch;
                        info.AudioSampleRate = sr;
                    }
                } finally {
                    Marshal.Release(t);
                }
            }
        } finally {
            Release(reader);
        }
        if (info.VideoIndex < 0 || info.Width < 2 || info.Height < 2) {
            throw new Exception("segment has no usable video stream: " + path);
        }
        if (info.Fps <= 0) info.Fps = 30;
        return info;
    }

    static bool SameMedia(MediaInfo a, MediaInfo b) {
        if (a.Width != b.Width || a.Height != b.Height || a.Fps != b.Fps) return false;
        if (a.VideoSubtype != b.VideoSubtype) return false;
        if (a.HasAudio != b.HasAudio) return false;
        if (a.HasAudio) {
            if (a.AudioSubtype != b.AudioSubtype) return false;
            if (a.AudioSampleRate != b.AudioSampleRate) return false;
            if (a.AudioChannels != b.AudioChannels) return false;
        }
        return true;
    }

    static P NativeType(P reader, int streamIndex) {
        P t;
        Check(Fn<GetNative>(reader, 5)(reader, streamIndex, 0, out t), "native type");
        return t;
    }

    static void Set(P p, string key, int v) {
        Guid k = new Guid(key);
        Check(Fn<IntSet>(p, 21)(p, ref k, v), "set uint32");
    }

    static void Pair(P p, string key, int a, int b) {
        Guid k = new Guid(key);
        Check(Fn<LongSet>(p, 22)(p, ref k, ((long)a << 32) | (uint)b), "set uint64");
    }

    static void Id(P p, string key, string v) {
        Guid k = new Guid(key), g = new Guid(v);
        Check(Fn<GuidSet>(p, 24)(p, ref k, ref g), "set guid");
    }

    static P TypeOf(bool video, bool output, int w, int h, int fps) {
        P t;
        Check(MFCreateMediaType(out t), "create type");
        Id(t, "48eba18ef8c94687bf110a74c9f96a8f", (video ? "73646976" : "73647561") + SUFFIX);
        Id(t, "f7e34c9a42e84714b74bcb29d72c35e5",
            (video ? (output ? "34363248" : "3231564e") : (output ? "00001610" : "00000001")) + SUFFIX);
        if (video) {
            if (output) Set(t, "20332624fb0d4d9ebd0dcbf6786c102e",
                (int)Math.Min(40000000, Math.Max(2000000, w * (double)h * fps * 0.14)));
            Set(t, "e2724bb8e6764806b4b2a8d6efb44ccd", 2);
            Pair(t, "1652c33dd6b24012b83472030849a37d", w, h);
            Pair(t, "c459a2e83d2c4e44b132fee5156c7bb0", fps, 1);
            Pair(t, "c6376a1e8d0a4027be456d9a0ad39bb6", 1, 1);
        } else {
            Set(t, "37e48bf5645e4c5b89deada9e29b696a", 2);
            Set(t, "5faeeae702904c319e8ac534f68d9dba", 48000);
            Set(t, "f2deb57f40fa4764aa33ed4f2d1ff669", 16);
            Set(t, "1aab75c8cfef451cab95ac034b8e1731", output ? 16000 : 192000);
            if (!output) Set(t, "322de2309eeb43bdab7aff412251541d", 4);
        }
        return t;
    }

    static P VideoDecodeType(int w, int h, int fps) {
        P t;
        Check(MFCreateMediaType(out t), "create decode type");
        Id(t, "48eba18ef8c94687bf110a74c9f96a8f", "73646976" + SUFFIX);
        Id(t, "f7e34c9a42e84714b74bcb29d72c35e5", "3231564e" + SUFFIX);
        Pair(t, "1652c33dd6b24012b83472030849a37d", w, h);
        Pair(t, "c459a2e83d2c4e44b132fee5156c7bb0", fps, 1);
        Pair(t, "c6376a1e8d0a4027be456d9a0ad39bb6", 1, 1);
        return t;
    }

    static P AudioDecodeType() {
        P t;
        Check(MFCreateMediaType(out t), "create audio decode type");
        Id(t, "48eba18ef8c94687bf110a74c9f96a8f", "73647561" + SUFFIX);
        Id(t, "f7e34c9a42e84714b74bcb29d72c35e5", "00000001" + SUFFIX);
        Set(t, "37e48bf5645e4c5b89deada9e29b696a", 2);
        Set(t, "5faeeae702904c319e8ac534f68d9dba", 48000);
        Set(t, "f2deb57f40fa4764aa33ed4f2d1ff669", 16);
        Set(t, "322de2309eeb43bdab7aff412251541d", 4);
        Set(t, "1aab75c8cfef451cab95ac034b8e1731", 192000);
        return t;
    }

    class Nv12Scaler {
        int srcW, srcH, dstW, dstH;
        int[] yX0, yX1, yW;
        int[] uvX0, uvX1, uvW;
        int[] yY0, yY1, yYW;
        int[] uvY0, uvY1, uvYW;

        public readonly int DstSize;

        public Nv12Scaler(int sw, int sh, int dw, int dh) {
            srcW = sw; srcH = sh; dstW = dw; dstH = dh;
            DstSize = dw * dh * 3 / 2;
            BuildAxis(sw, dw, out yX0, out yX1, out yW);
            BuildAxis(sw / 2, dw / 2, out uvX0, out uvX1, out uvW);
            BuildAxis(sh, dh, out yY0, out yY1, out yYW);
            BuildAxis(sh / 2, dh / 2, out uvY0, out uvY1, out uvYW);
        }

        static void BuildAxis(int src, int dst, out int[] p0, out int[] p1, out int[] mutW) {
            p0 = new int[dst];
            p1 = new int[dst];
            mutW = new int[dst];
            for (int i = 0; i < dst; i++) {
                double f = ((i + 0.5) * src / (double)dst) - 0.5;
                if (f < 0) f = 0;
                if (f > src - 1) f = src - 1;
                int a = (int)f;
                int b = a + 1 < src ? a + 1 : a;
                int w = (int)((f - a) * 256.0 + 0.5);
                p0[i] = a;
                p1[i] = b;
                mutW[i] = w;
            }
        }

        public unsafe void Scale(P srcPtr, P dstPtr, int srcStride) {
            byte* s = (byte*)srcPtr;
            byte* d = (byte*)dstPtr;
            int dstStride = dstW;
            for (int y = 0; y < dstH; y++) {
                int y0 = yY0[y], y1 = yY1[y], wy = yYW[y];
                byte* r0 = s + y0 * srcStride;
                byte* r1 = s + y1 * srcStride;
                byte* dr = d + y * dstStride;
                for (int x = 0; x < dstW; x++) {
                    int x0 = yX0[x], x1 = yX1[x], wx = yW[x];
                    int top = r0[x0] * (256 - wx) + r0[x1] * wx;
                    int bot = r1[x0] * (256 - wx) + r1[x1] * wx;
                    dr[x] = (byte)((top * (256 - wy) + bot * wy) >> 16);
                }
            }
            int sh = srcH / 2, dh = dstH / 2;
            byte* suv = s + srcStride * srcH;
            byte* duv = d + dstStride * dstH;
            for (int y = 0; y < dh; y++) {
                int y0 = uvY0[y], y1 = uvY1[y], wy = uvYW[y];
                byte* r0 = suv + y0 * srcStride;
                byte* r1 = suv + y1 * srcStride;
                byte* dr = duv + y * dstStride;
                for (int x = 0; x < dstW / 2; x++) {
                    int x0 = uvX0[x], x1 = uvX1[x], wx = uvW[x];
                    for (int c = 0; c < 2; c++) {
                        int top = r0[x0 * 2 + c] * (256 - wx) + r0[x1 * 2 + c] * wx;
                        int bot = r1[x0 * 2 + c] * (256 - wx) + r1[x1 * 2 + c] * wx;
                        dr[x * 2 + c] = (byte)((top * (256 - wy) + bot * wy) >> 16);
                    }
                }
            }
        }
    }

    static void WriteScaledVideo(P writer, int writerStream, P sample, long duration, long newTime, Nv12Scaler scaler, int srcH) {
        P srcBuf = P.Zero, dstBuf = P.Zero, outSample = P.Zero;
        bool srcLocked = false;
        try {
            Check(Fn<ConvertBuf>(sample, 41)(sample, out srcBuf), "contiguous");
            P srcPtr;
            Check(Fn<Lock>(srcBuf, 3)(srcBuf, out srcPtr, P.Zero, P.Zero), "lock src");
            srcLocked = true;
            int srcLen;
            Fn<GetLen>(srcBuf, 5)(srcBuf, out srcLen);
            int srcStride = srcLen * 2 / (3 * srcH);
            Check(MFCreateMemoryBuffer(scaler.DstSize, out dstBuf), "dst buffer");
            P dstPtr;
            Check(Fn<Lock>(dstBuf, 3)(dstBuf, out dstPtr, P.Zero, P.Zero), "lock dst");
            try {
                scaler.Scale(srcPtr, dstPtr, srcStride);
            } finally {
                Fn<Simple>(dstBuf, 4)(dstBuf);
            }
            Check(Fn<Num>(dstBuf, 6)(dstBuf, scaler.DstSize), "set length");
            Check(MFCreateSample(out outSample), "new sample");
            Check(Fn<Attach>(outSample, 42)(outSample, dstBuf), "attach");
            Fn<TimeSet>(outSample, 36)(outSample, newTime);
            if (duration > 0) Fn<TimeSet>(outSample, 38)(outSample, duration);
            Check(Fn<WriteSample>(writer, 6)(writer, writerStream, outSample), "write video scaled");
        } finally {
            if (srcLocked) Fn<Simple>(srcBuf, 4)(srcBuf);
            Release(outSample);
            Release(dstBuf);
            Release(srcBuf);
        }
    }

    static void Passthrough(string output, string[] segments, MediaInfo[] infos) {
        P writer = P.Zero;
        try {
            Check(MFCreateSinkWriterFromURL(output, P.Zero, P.Zero, out writer), "sink");
            int vid = -1, aud = -1;
            P firstReader = P.Zero;
            try {
                Check(MFCreateSourceReaderFromURL(segments[0], P.Zero, out firstReader), "reader first");
                P vt = NativeType(firstReader, infos[0].VideoIndex);
                try {
                    Check(Fn<AddStream>(writer, 3)(writer, vt, out vid), "add video");
                    Check(Fn<SetInput>(writer, 4)(writer, vid, vt, P.Zero), "input video");
                } finally {
                    Release(vt);
                }
                if (infos[0].HasAudio) {
                    P at = NativeType(firstReader, infos[0].AudioIndex);
                    try {
                        Check(Fn<AddStream>(writer, 3)(writer, at, out aud), "add audio");
                        Check(Fn<SetInput>(writer, 4)(writer, aud, at, P.Zero), "input audio");
                    } finally {
                        Release(at);
                    }
                }
            } finally {
                Release(firstReader);
            }
            Check(Fn<Simple>(writer, 5)(writer), "begin");
            long offset = 0;
            for (int i = 0; i < segments.Length; i++) {
                MediaInfo info = infos[i];
                P reader = P.Zero;
                try {
                    Check(MFCreateSourceReaderFromURL(segments[i], P.Zero, out reader), "reader");
                    P vt = NativeType(reader, info.VideoIndex);
                    try {
                        Check(Fn<SetCurType>(reader, 7)(reader, info.VideoIndex, P.Zero, vt), "set native video");
                    } finally {
                        Release(vt);
                    }
                    long segEnd = 0;
                    while (true) {
                        int actual, sf;
                        long ts;
                        P sample;
                        Check(Fn<ReadSample>(reader, 9)(reader, info.VideoIndex, 0, out actual, out sf, out ts, out sample), "read video");
                        if ((sf & 2) != 0 || sample == P.Zero) break;
                        long dur = 0;
                        Fn<TimeGet>(sample, 37)(sample, out dur);
                        if (dur > 0 && ts + dur > segEnd) segEnd = ts + dur;
                        Fn<TimeSet>(sample, 36)(sample, ts + offset);
                        Check(Fn<WriteSample>(writer, 6)(writer, vid, sample), "write video");
                        Release(sample);
                    }
                    if (aud >= 0 && info.HasAudio && info.AudioIndex >= 0) {
                        P at = NativeType(reader, info.AudioIndex);
                        try {
                            Check(Fn<SetCurType>(reader, 7)(reader, info.AudioIndex, P.Zero, at), "set native audio");
                        } finally {
                            Release(at);
                        }
                        while (true) {
                            int actual, sf;
                            long ts;
                            P sample;
                            Check(Fn<ReadSample>(reader, 9)(reader, info.AudioIndex, 0, out actual, out sf, out ts, out sample), "read audio");
                            if ((sf & 2) != 0 || sample == P.Zero) break;
                            long dur = 0;
                            Fn<TimeGet>(sample, 37)(sample, out dur);
                            if (dur > 0 && ts + dur > segEnd) segEnd = ts + dur;
                            Fn<TimeSet>(sample, 36)(sample, ts + offset);
                            Check(Fn<WriteSample>(writer, 6)(writer, aud, sample), "write audio");
                            Release(sample);
                        }
                    }
                    offset += segEnd;
                } finally {
                    Release(reader);
                }
            }
            Check(Fn<Simple>(writer, 11)(writer), "finalize");
        } finally {
            Release(writer);
        }
    }

    static void Transcode(string output, string[] segments, MediaInfo[] infos) {
        MediaInfo first = infos[0];
        MediaInfo last = infos[infos.Length - 1];
        int fps = first.Fps > 0 ? first.Fps : 30;
        int dstW = last.Width > 0 ? last.Width : first.Width;
        int dstH = last.Height > 0 ? last.Height : first.Height;
        if (dstW < 2 || dstH < 2) throw new Exception("invalid target size");
        dstW &= ~1;
        dstH &= ~1;
        bool withAudio = first.HasAudio;
        P writer = P.Zero;
        try {
            Check(MFCreateSinkWriterFromURL(output, P.Zero, P.Zero, out writer), "sink");
            int vid = -1, aud = -1;
            P vOut = TypeOf(true, true, dstW, dstH, fps);
            try {
                Check(Fn<AddStream>(writer, 3)(writer, vOut, out vid), "add video");
            } finally {
                Release(vOut);
            }
            P vIn = TypeOf(true, false, dstW, dstH, fps);
            try {
                Check(Fn<SetInput>(writer, 4)(writer, vid, vIn, P.Zero), "input video");
            } finally {
                Release(vIn);
            }
            if (withAudio) {
                P aOut = TypeOf(false, true, 0, 0, 0);
                try {
                    Check(Fn<AddStream>(writer, 3)(writer, aOut, out aud), "add audio");
                } finally {
                    Release(aOut);
                }
                P aIn = TypeOf(false, false, 0, 0, 0);
                try {
                    Check(Fn<SetInput>(writer, 4)(writer, aud, aIn, P.Zero), "input audio");
                } finally {
                    Release(aIn);
                }
            }
            Check(Fn<Simple>(writer, 5)(writer), "begin");
            long offset = 0;
            for (int i = 0; i < segments.Length; i++) {
                MediaInfo info = infos[i];
                Nv12Scaler scaler = (info.Width == dstW && info.Height == dstH)
                    ? null : new Nv12Scaler(info.Width, info.Height, dstW, dstH);
                P reader = P.Zero, vDec = P.Zero, aDec = P.Zero;
                try {
                    Check(MFCreateSourceReaderFromURL(segments[i], P.Zero, out reader), "reader");
                    vDec = VideoDecodeType(info.Width, info.Height, fps);
                    Check(Fn<SetCurType>(reader, 7)(reader, info.VideoIndex, P.Zero, vDec), "set video decode");
                    bool segAudio = withAudio && info.HasAudio && info.AudioIndex >= 0;
                    if (segAudio) {
                        aDec = AudioDecodeType();
                        Check(Fn<SetCurType>(reader, 7)(reader, info.AudioIndex, P.Zero, aDec), "set audio decode");
                    }
                    long maxvt = 0, maxat = 0;
                    while (true) {
                        int actual, sf;
                        long ts;
                        P sample;
                        Check(Fn<ReadSample>(reader, 9)(reader, info.VideoIndex, 0, out actual, out sf, out ts, out sample), "read video");
                        if ((sf & 2) != 0 || sample == P.Zero) break;
                        long dur = 0;
                        Fn<TimeGet>(sample, 37)(sample, out dur);
                        if (dur > 0 && ts + dur > maxvt) maxvt = ts + dur;
                        if (scaler == null) {
                            Fn<TimeSet>(sample, 36)(sample, ts + offset);
                            Check(Fn<WriteSample>(writer, 6)(writer, vid, sample), "write video direct");
                        } else {
                            WriteScaledVideo(writer, vid, sample, dur, ts + offset, scaler, info.Height);
                        }
                        Release(sample);
                    }
                    if (segAudio) {
                        while (true) {
                            int actual, sf;
                            long ts;
                            P sample;
                            Check(Fn<ReadSample>(reader, 9)(reader, info.AudioIndex, 0, out actual, out sf, out ts, out sample), "read audio");
                            if ((sf & 2) != 0 || sample == P.Zero) break;
                            long dur = 0;
                            Fn<TimeGet>(sample, 37)(sample, out dur);
                            if (dur > 0 && ts + dur > maxat) maxat = ts + dur;
                            Fn<TimeSet>(sample, 36)(sample, ts + offset);
                            Check(Fn<WriteSample>(writer, 6)(writer, aud, sample), "write audio");
                            Release(sample);
                        }
                    }
                    offset += Math.Max(maxvt, maxat);
                } finally {
                    Release(aDec);
                    Release(vDec);
                    Release(reader);
                }
            }
            Check(Fn<Simple>(writer, 11)(writer), "finalize");
        } finally {
            Release(writer);
        }
    }

    public static int Run(string output, string[] segments) {
        if (string.IsNullOrWhiteSpace(output) || segments == null || segments.Length == 0) {
            Console.Error.WriteLine("merge requires output and at least one segment");
            return 2;
        }
        string full = System.IO.Path.GetFullPath(output);
        string dir = System.IO.Path.GetDirectoryName(full);
        try {
            if (!string.IsNullOrEmpty(dir)) System.IO.Directory.CreateDirectory(dir);
            if (System.IO.File.Exists(full)) System.IO.File.Delete(full);
        } catch {}
        bool started = false;
        try {
            int shr = MFStartup(0x20070, 0);
            Check(shr, "MFStartup");
            started = true;
            MediaInfo[] infos = new MediaInfo[segments.Length];
            for (int i = 0; i < segments.Length; i++) infos[i] = Probe(segments[i]);
            bool compatible = true;
            for (int i = 1; i < infos.Length; i++) {
                if (!SameMedia(infos[0], infos[i])) { compatible = false; break; }
            }
            if (compatible) {
                try {
                    Passthrough(full, segments, infos);
                    Console.WriteLine("MERGED " + full);
                    return 0;
                } catch (Exception ex) {
                    Console.Error.WriteLine("passthrough failed: " + ex.Message);
                    try { if (System.IO.File.Exists(full)) System.IO.File.Delete(full); } catch {}
                }
            }
            Transcode(full, segments, infos);
            Console.WriteLine("MERGED " + full);
            return 0;
        } catch (Exception ex) {
            try { if (System.IO.File.Exists(full)) System.IO.File.Delete(full); } catch {}
            Console.Error.WriteLine(ex.Message);
            return 1;
        } finally {
            if (started) MFShutdown();
        }
    }
}