// Starts one program in a Windows AppContainer and a job that ends its whole process tree.
// contain.exe <profile> <lpac|plain> <cwd> <command line>   (prints nothing of its own on success)
// contain.exe <profile> sid                                  (creates the profile, prints its identity)
using System;
using System.Runtime.InteropServices;

static class Contain {
  [StructLayout(LayoutKind.Sequential)] struct SecurityCapabilities { public IntPtr Sid, Caps; public uint Count, Reserved; }
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] struct StartupInfo {
    public int cb; public string r1, desktop, title; public int x, y, xs, ys, xc, yc, fill, flags;
    public short show, r2; public IntPtr r3, input, output, error; }
  [StructLayout(LayoutKind.Sequential)] struct StartupInfoEx { public StartupInfo Info; public IntPtr Attributes; }
  [StructLayout(LayoutKind.Sequential)] struct ProcessInfo { public IntPtr Process, Thread; public int Pid, Tid; }
  [StructLayout(LayoutKind.Sequential)] struct BasicLimits {
    public long a, b; public uint Flags; public UIntPtr c, d; public uint e; public UIntPtr f; public uint g, h; }
  [StructLayout(LayoutKind.Sequential)] struct ExtendedLimits {
    public BasicLimits Basic; public ulong i1, i2, i3, i4, i5, i6; public UIntPtr m1, m2, m3, m4; }

  [DllImport("userenv.dll", CharSet = CharSet.Unicode)] static extern int CreateAppContainerProfile(string n, string d, string t, IntPtr c, uint k, out IntPtr sid);
  [DllImport("userenv.dll", CharSet = CharSet.Unicode)] static extern int DeriveAppContainerSidFromAppContainerName(string n, out IntPtr sid);
  [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool ConvertSidToStringSid(IntPtr sid, out string text);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool InitializeProcThreadAttributeList(IntPtr l, int n, int f, ref IntPtr size);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool UpdateProcThreadAttribute(IntPtr l, uint f, IntPtr a, IntPtr v, IntPtr size, IntPtr p, IntPtr r);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool CreateProcess(string app, System.Text.StringBuilder cmd, IntPtr pa, IntPtr ta, bool inherit, uint flags, IntPtr env, string cwd, ref StartupInfoEx si, out ProcessInfo pi);
  [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr CreateJobObject(IntPtr a, string n);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetInformationJobObject(IntPtr j, int c, ref ExtendedLimits l, int size);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
  [DllImport("kernel32.dll", SetLastError = true)] static extern uint ResumeThread(IntPtr t);
  [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr h, uint ms);
  [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr p, out uint code);
  [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr p, uint code);
  [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int n);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetHandleInformation(IntPtr h, uint mask, uint flags);

  [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr CreateFile(string n, uint access, uint share, IntPtr s, uint how, uint flags, IntPtr t);
  [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool ConvertStringSecurityDescriptorToSecurityDescriptor(string s, uint r, out IntPtr sd, IntPtr size);
  [DllImport("advapi32.dll", SetLastError = true)] static extern bool SetKernelObjectSecurity(IntPtr h, uint what, IntPtr sd);

  static void Check(bool ok, string what) {
    if (!ok) throw new Exception(what + " failed: " + Marshal.GetLastWin32Error());
  }

  static int Main(string[] args) {
    try { return Run(args); } catch (Exception error) { Console.Error.WriteLine("contain: " + error.Message); return 250; }
  }

  static int Run(string[] args) {
    IntPtr sid;
    int made = CreateAppContainerProfile(args[0], args[0], args[0], IntPtr.Zero, 0, out sid);
    if (made != 0 && DeriveAppContainerSidFromAppContainerName(args[0], out sid) != 0) throw new Exception("no profile " + made);
    if (args[1] == "sid") { string text; Check(ConvertSidToStringSid(sid, out text), "sid"); Console.WriteLine(text); return 0; }

    if (args[1] == "nul") {
      // Needs an administrator and lasts until the next restart. Disposable runner only.
      IntPtr device = CreateFile("\\\\.\\NUL", 0x60000, 7, IntPtr.Zero, 3, 0, IntPtr.Zero);
      Check(device != (IntPtr)(-1), "open NUL");
      IntPtr sd;
      Check(ConvertStringSecurityDescriptorToSecurityDescriptor("D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGWGX;;;WD)(A;;GRGWGX;;;RC)(A;;GRGWGX;;;AC)", 1, out sd, IntPtr.Zero), "descriptor");
      Check(SetKernelObjectSecurity(device, 4, sd), "NUL permissions");
      Console.WriteLine("ok");
      return 0;
    }

    IntPtr size = IntPtr.Zero;
    bool lpac = args[1] == "lpac";
    int count = lpac ? 3 : 2;
    InitializeProcThreadAttributeList(IntPtr.Zero, count, 0, ref size);
    IntPtr list = Marshal.AllocHGlobal(size);
    Check(InitializeProcThreadAttributeList(list, count, 0, ref size), "attributes");

    // No capabilities: no internet, no local network, no loopback.
    SecurityCapabilities caps = new SecurityCapabilities { Sid = sid };
    IntPtr capsMemory = Marshal.AllocHGlobal(Marshal.SizeOf(caps));
    Marshal.StructureToPtr(caps, capsMemory, false);
    Check(UpdateProcThreadAttribute(list, 0, (IntPtr)0x20009, capsMemory, (IntPtr)Marshal.SizeOf(caps), IntPtr.Zero, IntPtr.Zero), "container");

    // Only the three standard handles cross over.
    IntPtr input = GetStdHandle(-10), output = GetStdHandle(-11), error = GetStdHandle(-12);
    IntPtr[] handles = new[] { input, output, error };
    System.Collections.Generic.List<IntPtr> unique = new System.Collections.Generic.List<IntPtr>();
    foreach (IntPtr h in handles) if (h != IntPtr.Zero && !unique.Contains(h)) { SetHandleInformation(h, 1, 1); unique.Add(h); }
    IntPtr handleMemory = Marshal.AllocHGlobal(IntPtr.Size * 3);
    Marshal.Copy(unique.ToArray(), 0, handleMemory, unique.Count);
    Check(UpdateProcThreadAttribute(list, 0, (IntPtr)0x20002, handleMemory, (IntPtr)(IntPtr.Size * unique.Count), IntPtr.Zero, IntPtr.Zero), "handles");

    if (lpac) {
      IntPtr optOut = Marshal.AllocHGlobal(4);
      Marshal.WriteInt32(optOut, 1);
      Check(UpdateProcThreadAttribute(list, 0, (IntPtr)0x2000F, optOut, (IntPtr)4, IntPtr.Zero, IntPtr.Zero), "lpac");
    }

    StartupInfoEx start = new StartupInfoEx();
    start.Info.cb = Marshal.SizeOf(typeof(StartupInfoEx));
    start.Info.flags = 0x100;
    start.Info.input = input; start.Info.output = output; start.Info.error = error;
    start.Attributes = list;

    IntPtr job = CreateJobObject(IntPtr.Zero, null);
    Check(job != IntPtr.Zero, "job");
    ExtendedLimits limits = new ExtendedLimits();
    limits.Basic.Flags = 0x2000; // End every process when this program ends. Breaking away is not allowed.
    Check(SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(limits)), "job limits");

    ProcessInfo process;
    // Suspended until it is in the job, extended attributes, no console window.
    Check(CreateProcess(null, new System.Text.StringBuilder(args[3]), IntPtr.Zero, IntPtr.Zero, true, 0x4 | 0x80000 | 0x08000000, IntPtr.Zero, args[2], ref start, out process), "start");
    if (!AssignProcessToJobObject(job, process.Process)) { TerminateProcess(process.Process, 251); Check(false, "join job"); }
    ResumeThread(process.Thread);
    WaitForSingleObject(process.Process, 0xFFFFFFFF);
    uint code;
    GetExitCodeProcess(process.Process, out code);
    return (int)code;
  }
}
