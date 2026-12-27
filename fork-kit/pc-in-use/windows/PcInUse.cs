// The reporter of fork-kit/pc-in-use: does someone play a game or use a full-screen program on this PC?
// Built by setup.ps1 with the C# compiler that ships with Windows (.NET Framework 4, C# 5) into
//   pc-in-use.exe        no window; looks every LookMs and sends one line to each `send` of config.txt
//   pc-in-use-look.exe   the same source as a console program: prints once what it sees here, sends nothing
// It shows no window, hooks nothing, reads no window title and asks for no administrator right. What it sends is one of
// three states, a fixed rule and uptime in ms. Program names never leave the PC, and are not in its log either.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Threading;
using Microsoft.Win32;

public static class PcInUse
{
    public const string Free = "free", InUse = "in use", Unknown = "unknown";
    const int LookMs = 5000, SendMs = 15000, RestoreMs = 120000, GameListMs = 600000;

    // ---- the rules: no Windows call, tested on Linux (tests/reporter.test.py) ---------------------------------------
    // Folders the game stores install into, and the runtime of Minecraft's launcher (its javaw.exe).
    static readonly string[] GameFolders = {
        @"\steamapps\common\", @"\epic games\", @"\xboxgames\", @"\gog galaxy\games\", @"\gog games\",
        @"\riot games\", @"\ea games\", @"\ubisoft game launcher\games\", @"\rockstar games\", @"\battle.net games\",
        @"\.minecraft\runtime\", @"\microsoft.4297127d64ec6_8wekyb3d8bbwe\localcache\local\runtime\",
        @"\curseforge\minecraft\" };
    // The stores' own programs and helpers, which run all day below those folders.
    static readonly string[] NotGames = {
        "epicgameslauncher", "epicwebhelper", "epiconlineservicesuserhelper", "riotclientservices", "riotclientux",
        "riotclientuxrender", "riotclientcrashhandler", "crashreportclient", "unitycrashhandler64",
        "rockstarservice", "launcher", "wallpaper32", "wallpaper64", "wallpaperservice32", "steamwebhelper" };
    // Window classes of game engines: Unreal (its editor too), Unity, GLFW (Minecraft), older LWJGL, SDL.
    static readonly string[] GameWindows = { "unrealwindow", "unitywndclass", "glfw30", "lwjgl", "sdl_app" };
    // Windows' own surfaces that cover the whole screen.
    static readonly string[] ShellWindows = {
        "progman", "workerw", "shell_traywnd", "shell_secondarytraywnd", "windows.ui.core.corewindow",
        "xamlexplorerhostislandwindow", "multitaskingviewframe", "foregroundstaging", "applicationmanager_desktopshellwindow" };

    public static bool IsGame(string path, string name, ICollection<string> known, ICollection<string> games,
        ICollection<string> folders, ICollection<string> notGames)
    {
        string bare = name.ToLowerInvariant();
        if (bare.EndsWith(".exe")) bare = bare.Substring(0, bare.Length - 4);
        if (notGames.Contains(bare)) return false;      // the PC's config wins over every other rule
        if (games.Contains(bare)) return true;
        if (Array.IndexOf(NotGames, bare) >= 0 || path == null) return false;
        string low = path.ToLowerInvariant();
        if (known.Contains(low)) return true;
        foreach (string folder in GameFolders) if (low.Contains(folder)) return true;
        foreach (string folder in folders) if (low.Contains(folder)) return true;
        return false;
    }

    public static bool IsGameWindow(string windowClass)
    {
        string low = windowClass.ToLowerInvariant();
        foreach (string known in GameWindows) if (low.StartsWith(known)) return true;
        return false;
    }

    // A window of a program that covers a whole screen: exclusive, borderless, or a browser's full screen; behind other
    // windows too. A maximized window has a title bar, or leaves the taskbar's edge free.
    public static bool IsFullScreen(string windowClass, bool caption, bool maximized, int[] window, int[] monitor)
    {
        if (Array.IndexOf(ShellWindows, windowClass.ToLowerInvariant()) >= 0) return false;
        if (caption || maximized && window[1] < monitor[1]) return false;
        return window[0] <= monitor[0] && window[1] <= monitor[1] && window[2] >= monitor[2] && window[3] >= monitor[3];
    }

    public enum Rule { Clear, GameProcess, GameWindow, FullScreen, Busy, Direct3D, Presentation, NotPresent,
        Locked, ScreenSaver, OtherUser, Unreadable }

    // WTSActive = 0. A missing console, a session switch, or an unknown flag proves nothing.
    public static Rule SessionRule(int mine, int console, int id, int connection, int flags, int saver)
    {
        if (mine <= 0 || mine != console || mine != id || connection != 0) return Rule.Unreadable;
        if (flags == 0) return Rule.Locked;
        if (flags != 1 || (saver != 0 && saver != 1)) return Rule.Unreadable;
        return saver == 1 ? Rule.ScreenSaver : Rule.Clear;
    }

    public class Look
    {
        public string State { get; private set; }
        public Rule Reason { get; private set; }
        public readonly List<string> Why = new List<string>();      // local details for pc-in-use-look.exe alone
        public readonly Dictionary<int, int> Parents = new Dictionary<int, int>();
        public readonly Dictionary<int, string> Names = new Dictionary<int, string>();

        readonly Config config;
        public readonly bool Away;

        public Look(Config config, Rule session)
        {
            this.config = config;
            State = Free;
            bool absent = session == Rule.Locked || session == Rule.ScreenSaver;
            Away = absent && config.LockedFree;
            if (Away) Reason = session;
            else if (session != Rule.Clear) Says(Unknown, session);
        }

        public void Says(string state, Rule reason, string detail = null)
        {
            if (Both(State, state) != State) { State = state; Reason = reason; }
            Why.Add(state + ": " + reason + (detail == null ? "" : " - " + detail));
        }

        public bool Program(string path, string name, ICollection<string> listed, bool own)
        {
            bool game = IsGame(path, name, listed, config.Games, config.Folders, config.NotGames);
            if (game) Says(InUse, Rule.GameProcess, name);
            else if (Away && own && string.IsNullOrEmpty(path) && !config.NotGames.Contains(Bare(name)))
                Says(Unknown, Rule.Unreadable, "program path");
            return game;
        }

        public void Window(string program, bool game, bool full)
        {
            if ((!game && (!full || Away)) || config.NotGames.Contains(program)) return;
            Says(InUse, game ? Rule.GameWindow : Rule.FullScreen, program);
        }

        public void Shell(int state, string foreground)
        {
            if (state < 1 || state > 7) Says(Unknown, Rule.Unreadable, "Windows' notification state");
            else if (state == 1 && !Away) Says(Unknown, Rule.NotPresent);
            else if (state == 2 && !config.NotGames.Contains(foreground)) Says(InUse, Rule.Busy);
            else if (state == 3) Says(InUse, Rule.Direct3D);
            else if (state == 4) Says(InUse, Rule.Presentation);
        }
    }

    // In use beats unknown beats free: a game that is seen is seen, whatever else could not be read.
    public static string Both(string a, string b)
    {
        if (a == InUse || b == InUse) return InUse;
        return a == Free && b == Free ? Free : Unknown;
    }

    public static string Line(string state, Rule why, long up)
    {
        return "{\"v\":1,\"state\":\"" + state + "\",\"why\":\"" + why + "\",\"up\":" + up + "}";
    }

    public class Config
    {
        public bool LockedFree;
        public readonly List<string[]> Sends = new List<string[]>();      // {program, arguments, distro or null}
        public readonly HashSet<string> Games = new HashSet<string>(), NotGames = new HashSet<string>(),
            Folders = new HashSet<string>(), Slow = new HashSet<string>();
    }

    static string Bare(string name)
    {
        string low = name.ToLowerInvariant();
        return low.EndsWith(".exe") ? low.Substring(0, low.Length - 4) : low;
    }

    // config.txt, one setting a line (README.md). A line it does not know stops the reporter: then every reader says
    // unknown, instead of a typo that quietly leaves a game out.
    public static Config Read(string[] lines)
    {
        Config c = new Config();
        foreach (string raw in lines)
        {
            string line = raw.Trim();
            if (line == "" || line[0] == '#') continue;
            int cut = line.IndexOf(' ');
            string word = cut < 0 ? line : line.Substring(0, cut), rest = cut < 0 ? "" : line.Substring(cut + 1).Trim();
            if (rest == "") throw new FormatException("config.txt: " + word + " needs a value");
            if (word == "game") c.Games.Add(Bare(rest));
            else if (word == "notgame") c.NotGames.Add(Bare(rest));
            else if (word == "gamefolder") c.Folders.Add(rest.ToLowerInvariant());
            else if (word == "lockedfree" && (rest == "on" || rest == "off")) c.LockedFree = rest == "on";
            else if (word == "slow") c.Slow.Add(Bare(rest));
            else if (word == "ssh")
                c.Sends.Add(new string[] { "ssh.exe", "-T -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 "
                    + "-o ServerAliveCountMax=3 " + rest, null });
            else if (word == "wsl")
            {
                foreach (char ch in rest)
                    if (!(char.IsLetterOrDigit(ch) || ch == '-' || ch == '_' || ch == '.'))
                        throw new FormatException("config.txt: wsl takes one distro name");
                c.Sends.Add(new string[] { "wsl.exe", "-d " + rest + " -u root --cd / -- /opt/pc-agents/current/sbin/pc-agents give-way", rest });
            }
            else throw new FormatException("config.txt: " + word + " is no setting");
        }
        foreach (string desktop in new string[] { "t3 code (beta)", "t3 code (nightly)", "snippingtool" })
            if (!c.Games.Contains(desktop)) c.NotGames.Add(desktop);
        return c;
    }

    // The programs below `roots` (T3's), not the roots themselves nor their own windows: {pid: parent pid} and names.
    // A parent that started after its child is another process with an old number.
    public static List<int> Below(IDictionary<int, int> parents, IDictionary<int, string> names, ICollection<string> roots,
        Func<int, long> started)
    {
        List<int> found = new List<int>();
        foreach (int pid in parents.Keys)
        {
            if (roots.Contains(names[pid])) continue;
            int at = pid;
            for (int hops = 0; hops < 64; hops++)
            {
                int up = parents[at];
                if (up == at || !parents.ContainsKey(up) || started(up) > started(at)) break;
                if (roots.Contains(names[up])) { found.Add(pid); break; }
                at = up;
            }
        }
        return found;
    }

    // ---- the log (pc-in-use.log): starts, normal ends and connections ------------------------------------------------
    // `pc-in-use.running` is there from a start to its normal end; setup.ps1 writes the end of one that it stops.
    public class Journal
    {
        public const int Most = 64 * 1024;      // then it becomes pc-in-use.old.log, over the one before
        readonly string log, old, running;
        readonly object one = new object();

        public Journal(string folder)
        {
            log = Path.Combine(folder, "pc-in-use.log");
            old = Path.Combine(folder, "pc-in-use.old.log");
            running = Path.Combine(folder, "pc-in-use.running");
        }

        public void Say(string what)
        {
            try
            {
                lock (one)
                {
                    if (File.Exists(log) && new FileInfo(log).Length > Most)
                    {
                        File.Delete(old);
                        File.Move(log, old);
                    }
                    File.AppendAllText(log, DateTime.UtcNow.ToString("s") + "Z " + what + "\r\n");
                }
            }
            catch (Exception) { }       // a full disk stops no report
        }

        public void Start(string version)
        {
            bool cut = File.Exists(running);
            try { File.WriteAllText(running, ""); } catch (Exception) { }
            Say("start, version " + version + (cut ? "; the last one did not end normally" : ""));
        }

        public void End(string reason)
        {
            try { File.Delete(running); } catch (Exception) { }
            Say("end: " + reason);
        }
    }

    // ---- Windows ---------------------------------------------------------------------------------------------------
    [StructLayout(LayoutKind.Sequential)]
    struct Rect { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    struct MonitorInfo { public int Size; public Rect Monitor, Work; public int Flags; }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct ProcessEntry
    {
        public uint Size, Usage, Id;
        public IntPtr Heap;
        public uint Module, Threads, Parent;
        public int Priority;
        public uint Flags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string Name;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct SessionInfo { public int Id; public IntPtr Station; public int State; }

    [StructLayout(LayoutKind.Sequential)]
    struct ProcessInfo { public int Session, Id; public IntPtr Name, Sid; }

    [StructLayout(LayoutKind.Sequential)]
    struct Throttle { public uint Version, Control, State; }

    delegate bool WindowProc(IntPtr window, IntPtr data);

    [DllImport("shell32.dll")] static extern int SHQueryUserNotificationState(out int state);
    [DllImport("user32.dll", SetLastError = true)] static extern bool EnumWindows(WindowProc each, IntPtr data);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsZoomed(IntPtr window);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr window, out Rect rect);
    [DllImport("user32.dll", EntryPoint = "GetWindowLongW")] static extern int GetWindowLong(IntPtr window, int index);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassNameW(IntPtr window, StringBuilder name, int size);
    [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr window, int flags);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool GetMonitorInfoW(IntPtr monitor, ref MonitorInfo info);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr window, int what, out int value, int size);
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool Process32FirstW(IntPtr snap, ref ProcessEntry entry);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern bool Process32NextW(IntPtr snap, ref ProcessEntry entry);
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool QueryFullProcessImageNameW(IntPtr process, int flags, StringBuilder path, ref int size);
    [DllImport("kernel32.dll")] static extern bool GetProcessTimes(IntPtr process, out long started, out long ended, out long kernel, out long user);
    [DllImport("kernel32.dll")] static extern bool SetPriorityClass(IntPtr process, uint priority);
    [DllImport("kernel32.dll")] static extern bool SetProcessInformation(IntPtr process, int what, ref Throttle value, int size);
    [DllImport("kernel32.dll", EntryPoint = "SetProcessInformation")] static extern bool SetProcessMemory(IntPtr process, int what, ref uint value, int size);
    [DllImport("kernel32.dll")] static extern ulong GetTickCount64();
    [DllImport("kernel32.dll")] static extern int WTSGetActiveConsoleSessionId();
    [DllImport("user32.dll")] static extern bool SystemParametersInfoW(uint action, uint param, out int value, uint flags);
    [DllImport("kernel32.dll")] static extern bool ProcessIdToSessionId(int pid, out int session);
    [DllImport("wtsapi32.dll", SetLastError = true)] static extern bool WTSEnumerateSessionsW(IntPtr server, int reserved, int version, out IntPtr list, out int count);
    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode)] static extern bool WTSQuerySessionInformationW(IntPtr server, int session, int what, out IntPtr text, out int bytes);
    [DllImport("wtsapi32.dll")] static extern bool WTSEnumerateProcessesW(IntPtr server, int reserved, int version, out IntPtr list, out int count);
    [DllImport("wtsapi32.dll")] static extern void WTSFreeMemory(IntPtr memory);

    const uint QueryLimited = 0x1000, SetInformation = 0x0200;

    // Games Windows itself recognised on this PC (the Game Bar's list), as full paths in lower case.
    static HashSet<string> KnownGames()
    {
        HashSet<string> found = new HashSet<string>();
        using (Microsoft.Win32.RegistryKey top = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(@"System\GameConfigStore\Children"))
        {
            if (top == null) return found;
            foreach (string name in top.GetSubKeyNames())
                using (Microsoft.Win32.RegistryKey one = top.OpenSubKey(name))
                {
                    string path = one == null ? null : one.GetValue("MatchedExeFullPath") as string;
                    if (!string.IsNullOrEmpty(path)) found.Add(path.ToLowerInvariant());
                }
        }
        return found;
    }

    static string PathOf(int pid)
    {
        IntPtr process = OpenProcess(QueryLimited, false, pid);
        if (process == IntPtr.Zero) return null;
        try
        {
            StringBuilder path = new StringBuilder(1024);
            int size = path.Capacity;
            return QueryFullProcessImageNameW(process, 0, path, ref size) ? path.ToString() : null;
        }
        finally { CloseHandle(process); }
    }

    static long Started(int pid)
    {
        IntPtr process = OpenProcess(QueryLimited, false, pid);
        if (process == IntPtr.Zero) return 0;
        long started, ended, kernel, user;
        try { return GetProcessTimes(process, out started, out ended, out kernel, out user) ? started : 0; }
        finally { CloseHandle(process); }
    }

    // Recheck the user's paths while away, including failed reads and reused PIDs from the interactive cache.
    static Dictionary<string, bool> seen = new Dictionary<string, bool>();
    static HashSet<string> known = new HashSet<string>();
    static ulong knownAt = 0;

    static Look Now(Config config)
    {
        Look look = new Look(config, Session());
        int shell;
        if (knownAt == 0 || GetTickCount64() - knownAt > GameListMs) { known = KnownGames(); knownAt = GetTickCount64(); seen.Clear(); }
        Programs(look);
        Windows(look);
        IntPtr front = GetForegroundWindow();
        if (SHQueryUserNotificationState(out shell) != 0) shell = 0;
        string program = shell == 2 ? WindowProgram(front) : null;
        look.Shell(shell, front == GetForegroundWindow() ? program : null);
        return look;
    }

    static Rule Session()
    {
        IntPtr list;
        int count, mine;
        if (!ProcessIdToSessionId(Process.GetCurrentProcess().Id, out mine) || mine <= 0 ||
            !WTSEnumerateSessionsW(IntPtr.Zero, 0, 1, out list, out count)) return Rule.Unreadable;
        bool found = false;
        try
        {
            int size = Marshal.SizeOf(typeof(SessionInfo));
            for (int i = 0; i < count; i++)
            {
                SessionInfo one = (SessionInfo)Marshal.PtrToStructure(IntPtr.Add(list, i * size), typeof(SessionInfo));
                if (one.Id == 0 || one.State == 6) continue;  // services and listeners have no signed-in user
                IntPtr text;
                int bytes;
                if (!WTSQuerySessionInformationW(IntPtr.Zero, one.Id, 5, out text, out bytes)) return Rule.Unreadable;
                try
                {
                    if (text == IntPtr.Zero || bytes < 2) return Rule.Unreadable;
                    bool signedIn = Marshal.ReadInt16(text) != 0;
                    if (one.Id == mine) found = signedIn && one.State == 0;
                    else if (signedIn) return Rule.OtherUser;
                }
                finally { WTSFreeMemory(text); }
            }
        }
        finally { WTSFreeMemory(list); }

        // Windows 7 / Server 2008 R2 invert the lock flags. WTSINFOEXW's level-1 union is 8-byte aligned.
        IntPtr info;
        int length;
        if (!found || Environment.OSVersion.Version < new Version(6, 2) ||
            !WTSQuerySessionInformationW(IntPtr.Zero, mine, 25, out info, out length)) return Rule.Unreadable;
        try
        {
            if (info == IntPtr.Zero || length < 20 || Marshal.ReadInt32(info) != 1) return Rule.Unreadable;
            int flags = Marshal.ReadInt32(info, 16), saver = 0;
            if (flags == 1 && !SystemParametersInfoW(0x72, 0, out saver, 0)) return Rule.Unreadable;
            return SessionRule(mine, WTSGetActiveConsoleSessionId(), Marshal.ReadInt32(info, 8),
                Marshal.ReadInt32(info, 12), flags, saver);
        }
        finally { WTSFreeMemory(info); }
    }

    // Protected system services routinely deny path access. Require readable paths for the reporting user.
    static HashSet<int> UserPrograms()
    {
        IntPtr list;
        int count;
        if (!WTSEnumerateProcessesW(IntPtr.Zero, 0, 1, out list, out count)) return null;
        try
        {
            HashSet<int> ids = new HashSet<int>();
            SecurityIdentifier user;
            using (WindowsIdentity identity = WindowsIdentity.GetCurrent()) user = identity.User;
            int size = Marshal.SizeOf(typeof(ProcessInfo));
            for (int i = 0; i < count; i++)
            {
                ProcessInfo one = (ProcessInfo)Marshal.PtrToStructure(IntPtr.Add(list, i * size), typeof(ProcessInfo));
                if (one.Session == 0) continue;
                if (one.Sid == IntPtr.Zero) return null;
                if (user.Equals(new SecurityIdentifier(one.Sid))) ids.Add(one.Id);
            }
            return ids.Contains(Process.GetCurrentProcess().Id) ? ids : null;
        }
        finally { WTSFreeMemory(list); }
    }

    static void Programs(Look look)
    {
        HashSet<int> own = look.Away ? UserPrograms() : null;
        if (look.Away && own == null) look.Says(Unknown, Rule.Unreadable, "program owners");
        Dictionary<string, bool> now = new Dictionary<string, bool>();
        IntPtr snap = CreateToolhelp32Snapshot(2, 0);
        if (snap == new IntPtr(-1)) { look.Says(Unknown, Rule.Unreadable, "the programs cannot be listed"); return; }
        try
        {
            ProcessEntry entry = new ProcessEntry();
            entry.Size = (uint)Marshal.SizeOf(typeof(ProcessEntry));
            for (bool more = Process32FirstW(snap, ref entry); more; more = Process32NextW(snap, ref entry))
            {
                int pid = (int)entry.Id;
                look.Parents[pid] = (int)entry.Parent;
                look.Names[pid] = Bare(entry.Name);
                string key = pid + " " + entry.Parent + " " + entry.Name;
                bool game;
                bool verify = own != null && own.Remove(pid);
                if (verify || !seen.TryGetValue(key, out game))
                    game = look.Program(pid > 4 ? PathOf(pid) : null, entry.Name, known, verify);
                else if (game) look.Says(InUse, Rule.GameProcess, entry.Name);
                now[key] = game;
            }
            if (Marshal.GetLastWin32Error() != 18) look.Says(Unknown, Rule.Unreadable, "incomplete process list");
        }
        finally { CloseHandle(snap); }
        seen = now;
        if (look.Names.Count < 5 || (own != null && own.Count != 0)) look.Says(Unknown, Rule.Unreadable, "the programs cannot be listed");
    }

    // A snapshot PID can have been reused. Check the image of the live owner before granting an exception.
    static string WindowProgram(IntPtr window)
    {
        int pid, after;
        if (window == IntPtr.Zero || GetWindowThreadProcessId(window, out pid) == 0) return null;
        string path = PathOf(pid);
        if (string.IsNullOrEmpty(path) || GetWindowThreadProcessId(window, out after) == 0 || after != pid) return null;
        return Bare(Path.GetFileName(path));
    }

    static void Windows(Look look)
    {
        int visible = 0;
        bool whole = EnumWindows(delegate(IntPtr window, IntPtr data)
        {
            if (!IsWindowVisible(window)) return true;
            int cloaked;
            if (!look.Away && DwmGetWindowAttribute(window, 14, out cloaked, 4) == 0 && cloaked != 0) return true;   // a suspended app, another desktop
            visible++;
            StringBuilder name = new StringBuilder(256);
            if (GetClassNameW(window, name, name.Capacity) == 0)
                look.Says(Unknown, Rule.Unreadable, "window class");
            string windowClass = name.ToString();
            bool game = IsGameWindow(windowClass), full = false;
            Rect at;
            MonitorInfo monitor = new MonitorInfo();
            monitor.Size = Marshal.SizeOf(typeof(MonitorInfo));
            if (!look.Away && !IsIconic(window) && GetWindowRect(window, out at) && GetMonitorInfoW(MonitorFromWindow(window, 2), ref monitor))
                full = IsFullScreen(windowClass, (GetWindowLong(window, -16) & 0x00C00000) == 0x00C00000, IsZoomed(window),
                    new int[] { at.Left, at.Top, at.Right, at.Bottom },
                    new int[] { monitor.Monitor.Left, monitor.Monitor.Top, monitor.Monitor.Right, monitor.Monitor.Bottom });
            if (full && (GetWindowLong(window, -20) & 0x08000020) != 0) full = false;     // an overlay: clicks go through it, or it never takes the keyboard
            if (!game && !full) return true;
            look.Window(WindowProgram(window), game, full);
            return true;
        }, IntPtr.Zero);
        if (!whole || visible == 0) look.Says(Unknown, Rule.Unreadable, "the windows cannot be listed");
    }

    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr window, out int pid);

    // ---- a heavy step that runs already: the lowest priority, never paused or stopped (README.md, "What steps aside") ---
    static readonly HashSet<string> slowed = new HashSet<string>();

    static void Slow(Look look, Config config, bool aside)
    {
        if (config.Slow.Count == 0) return;
        HashSet<string> alive = new HashSet<string>();
        foreach (int pid in Below(look.Parents, look.Names, config.Slow, Started))
        {
            string key = pid + " " + Started(pid);
            alive.Add(key);
            if (slowed.Contains(key) == aside) continue;
            IntPtr process = OpenProcess(SetInformation | QueryLimited, false, pid);
            if (process == IntPtr.Zero) continue;
            try
            {
                SetPriorityClass(process, aside ? 0x40u : 0x20u);              // IDLE or NORMAL
                Throttle power = new Throttle();
                power.Version = 1;
                power.Control = aside ? 1u : 0u;                               // EXECUTION_SPEED (EcoQoS), or Windows decides
                power.State = aside ? 1u : 0u;
                SetProcessInformation(process, 4, ref power, Marshal.SizeOf(typeof(Throttle)));
                uint memory = aside ? 1u : 5u;                                 // its pages go first, or NORMAL
                SetProcessMemory(process, 0, ref memory, 4);
            }
            finally { CloseHandle(process); }
            if (aside) slowed.Add(key); else slowed.Remove(key);
        }
        slowed.IntersectWith(alive);
    }

    // ---- starting a reader's command -----------------------------------------------------------------------------------
    static Process Start(string program, string arguments, bool output)
    {
        ProcessStartInfo start = new ProcessStartInfo(program, arguments);
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.RedirectStandardInput = !output;
        start.RedirectStandardOutput = output;
        if (output) start.StandardOutputEncoding = Encoding.Unicode;       // wsl.exe's own lines
        return Process.Start(start);
    }

    // Why no command may start in this distro now, or null. wsl.exe would start a distro that is off: one the owner shut
    // down stays off. The words go to the log, so they name no distro.
    public static string NotRunning(string distro)
    {
        Environment.SetEnvironmentVariable("WSL_UTF8", null);       // set to 1, wsl.exe writes UTF-8, and no name would match
        using (Process list = Start("wsl.exe", "--list --running --quiet", true))
        {
            System.Threading.Tasks.Task<string> text = list.StandardOutput.ReadToEndAsync();
            if (!list.WaitForExit(5000)) { list.Kill(); return "wsl.exe did not list the distros in 5 s"; }
            if (!text.Wait(1000)) return "the list of distros did not end";
            int running = 0;
            foreach (string line in text.Result.Split('\n'))
            {
                if (string.Equals(line.Trim(), distro, StringComparison.OrdinalIgnoreCase)) return null;
                if (line.Trim() != "") running++;
            }
            return list.ExitCode != 0 ? "listing the distros ended with code " + list.ExitCode
                : "the distro is not one of the " + running + " that run for this Windows user";
        }
    }

    // ---- one connection to one reader ---------------------------------------------------------------------------------
    class Sender
    {
        readonly string[] to;
        readonly string name;
        readonly Journal journal;
        Process process;
        ulong next = 0, wait = 0, began = 0;
        bool? up = null;
        string because = null;
        public Sender(string[] to, string name, Journal journal) { this.to = to; this.name = name; this.journal = journal; }

        void Holds(bool now, string why)
        {
            if (up == now && because == why) return;
            journal.Say(name + (now ? ": up" : (up == true ? ": lost, " : ": not up yet, ") + why));
            up = now;
            because = why;
        }

        static string Ended(Process process) { return "its command ended with code " + process.ExitCode; }

        public void Send(string line)
        {
            try
            {
                if (process != null && process.HasExited) { Holds(false, Ended(process)); process.Dispose(); process = null; }
                if (process == null)
                {
                    if (GetTickCount64() < next) return;
                    wait = Math.Min(wait == 0 ? 15000 : wait * 2, 120000);
                    next = GetTickCount64() + wait;
                    string off = to[2] == null ? null : NotRunning(to[2]);
                    if (off != null) { Holds(false, off); return; }
                    process = Start(to[0], to[1], false);
                    process.StandardInput.NewLine = "\n";
                    process.StandardInput.AutoFlush = true;
                    began = GetTickCount64();
                }
                process.StandardInput.WriteLine(line);
                if (GetTickCount64() - began > 30000) Holds(true, null);             // past ssh's ConnectTimeout
                if (GetTickCount64() > next + 60000) wait = 0;                 // it holds: the next break starts from 15 s
            }
            catch (Exception e)    // the reader's end is gone: it says unknown by itself, and a later look connects again
            {
                System.ComponentModel.Win32Exception native = e as System.ComponentModel.Win32Exception;
                string why = native == null ? e.GetType().Name : "its command did not start, Windows error " + native.NativeErrorCode;
                if (process != null)
                {
                    if (process.WaitForExit(1000)) why = Ended(process);
                    process.Dispose();
                    process = null;
                }
                Holds(false, why);
            }
        }
    }

    static Journal journal;            // set once this is the reporter
    static volatile bool over;

    static int Main()
    {
        bool look = Path.GetFileNameWithoutExtension(Process.GetCurrentProcess().MainModule.FileName).EndsWith("-look");
        try { return Run(look); }
        catch (Exception e)        // never Windows' crash window over a game: the readers say unknown
        {
            if (look) Console.WriteLine(e.Message);
            else if (journal != null) journal.End(e is FormatException ? "a wrong line in config.txt" : e.GetType().Name);
            return 2;
        }
    }

    static int Run(bool onlyLook)
    {
        SetProcessDPIAware();      // window and monitor sizes in the same pixels
        string folder = AppDomain.CurrentDomain.BaseDirectory, settings = Path.Combine(folder, "config.txt");
        if (onlyLook)
        {
            Look once = Now(Read(File.ReadAllLines(settings)));
            foreach (string why in once.Why) Console.WriteLine("  " + why);
            Console.WriteLine(once.State);
            return 0;
        }
        if (Process.GetCurrentProcess().SessionId == 0) return 0;      // ssh or a service: no desktop to look at
        bool mine;
        using (Mutex only = new Mutex(true, @"Local\t3-pc-in-use", out mine))
        {
            if (!mine) return 0;       // one reporter for each signed-in user; the task tries every minute, so no word of it
            journal = new Journal(folder);
            object[] version = typeof(PcInUse).Assembly.GetCustomAttributes(typeof(AssemblyInformationalVersionAttribute), false);
            journal.Start(version.Length == 0 ? "unknown" : ((AssemblyInformationalVersionAttribute)version[0]).InformationalVersion);
            // Needs a Main that is not STA: then .NET gives it a thread and a hidden window of its own.
            try
            {
                SystemEvents.SessionEnded += delegate(object from, SessionEndedEventArgs e)
                {
                    over = true;
                    journal.End(e.Reason == SessionEndReasons.Logoff ? "sign-out" : "shutdown");
                };
            }
            catch (Exception) { journal.Say("a sign-out will not be seen"); }
            Config config = Read(File.ReadAllLines(settings));
            Process.GetCurrentProcess().PriorityClass = ProcessPriorityClass.BelowNormal;
            List<Sender> senders = new List<Sender>();
            foreach (string[] to in config.Sends)
                senders.Add(new Sender(to, "connection " + (senders.Count + 1) + (to[2] == null ? " (ssh)" : " (wsl)"), journal));
            string said = null;
            Rule lastReason = Rule.Clear;
            ulong sent = 0, busy = GetTickCount64();
            while (!over)
            {
                string state = Unknown;
                Rule reason = Rule.Unreadable;
                try
                {
                    Look look = Now(config);
                    state = look.State;
                    reason = look.Reason;
                    if (state != Free) busy = GetTickCount64();
                    Slow(look, config, GetTickCount64() - busy < RestoreMs);
                }
                catch (Exception) { state = Unknown; reason = Rule.Unreadable; busy = GetTickCount64(); }
                if (state != said || reason != lastReason || GetTickCount64() - sent >= SendMs)
                {
                    foreach (Sender sender in senders) sender.Send(Line(state, reason, (long)GetTickCount64()));
                    said = state;
                    lastReason = reason;
                    sent = GetTickCount64();
                }
                Thread.Sleep(LookMs);
            }
            return 0;
        }
    }
}
