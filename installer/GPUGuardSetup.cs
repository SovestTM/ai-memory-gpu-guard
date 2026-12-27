using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

namespace GpuGuardSetup
{
    public class PythonInfo
    {
        public string Exe { get; set; }
        public string Pythonw { get; set; }
        public string Version { get; set; }
        public int Major { get; set; }
        public int Minor { get; set; }
        public override string ToString()
        {
            return string.Format("Python {0}  —  {1}", Version, Exe);
        }
    }

    public class InstallOptions
    {
        public string PythonExe { get; set; }
        public string PythonwExe { get; set; }
        public string GitExe { get; set; }
        public string InstallDir { get; set; }
        public string RuntimeDir { get; set; }
        public string TaskName { get; set; }
        public string UiTaskName { get; set; }
        public int Port { get; set; }
        public bool InstallUi { get; set; }
        public bool StartMenuShortcut { get; set; }
        public bool DesktopShortcut { get; set; }
        public bool LaunchUi { get; set; }
    }

    public class InstallInfo
    {
        public string Version { get; set; }
        public string InstallDir { get; set; }
        public string RuntimeDir { get; set; }
        public string TaskName { get; set; }
        public string UiTaskName { get; set; }
        public int Port { get; set; }

        public InstallInfo()
        {
            Version = SetupCore.SetupVersion;
            InstallDir = "";
            RuntimeDir = "";
            TaskName = "GpuGuard-Arbiter";
            UiTaskName = "GpuGuard-UI";
            Port = 49317;
        }

        public static InstallInfo Load(string directory)
        {
            InstallInfo info = new InstallInfo();
            info.InstallDir = SetupCore.NormalizeDir(directory);
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            info.RuntimeDir = Path.Combine(local, "GpuGuard");
            string path = Path.Combine(directory, "install-info.ini");
            try
            {
                if (File.Exists(path))
                {
                    foreach (string raw in File.ReadAllLines(path, Encoding.UTF8))
                    {
                        int at = raw.IndexOf('=');
                        if (at <= 0) continue;
                        string key = raw.Substring(0, at).Trim();
                        string value = raw.Substring(at + 1).Trim();
                        if (key == "version") info.Version = value;
                        if (key == "runtimeDir") info.RuntimeDir = value;
                        if (key == "taskName") info.TaskName = value;
                        if (key == "uiTaskName") info.UiTaskName = value;
                        if (key == "port") { int port; if (int.TryParse(value, out port)) info.Port = port; }
                    }
                }
            }
            catch { }
            return info;
        }

        public void Save(string directory)
        {
            InstallDir = SetupCore.NormalizeDir(directory);
            string[] lines = new string[]
            {
                "version=" + Version,
                "runtimeDir=" + RuntimeDir,
                "taskName=" + TaskName,
                "uiTaskName=" + UiTaskName,
                "port=" + Port
            };
            File.WriteAllLines(Path.Combine(directory, "install-info.ini"), lines, new UTF8Encoding(false));
        }
    }

    public static class SetupCore
    {
        public const string SetupVersion = "2.1.3";
        public const string RepoUrl = "https://github.com/SovestTM/ai-memory-gpu-guard.git";
        const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\GPUGuard";
        const string ShortcutName = "GPU Guard.lnk";

        public static string NormalizeDir(string path)
        {
            if (string.IsNullOrEmpty(path)) return "";
            try
            {
                string full = Path.GetFullPath(path);
                string root = Path.GetPathRoot(full) ?? "";
                if (full.Length > root.Length)
                    full = full.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
                return full;
            }
            catch
            {
                return path.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            }
        }

        public static bool SamePath(string first, string second)
        {
            if (string.IsNullOrEmpty(first) || string.IsNullOrEmpty(second)) return false;
            return string.Equals(NormalizeDir(first), NormalizeDir(second), StringComparison.OrdinalIgnoreCase);
        }

        public static string Quote(string value)
        {
            return "\"" + value.Replace("\"", "\\\"") + "\"";
        }

        public static int RunProcess(string file, string arguments, string workingDirectory, out string output)
        {
            ProcessStartInfo psi = new ProcessStartInfo(file, arguments);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            if (!string.IsNullOrEmpty(workingDirectory))
                psi.WorkingDirectory = workingDirectory;
            Process process = new Process();
            process.StartInfo = psi;
            StringBuilder buffer = new StringBuilder();
            DataReceivedEventHandler handler = delegate(object sender, DataReceivedEventArgs e)
            {
                if (e.Data != null)
                {
                    lock (buffer)
                    {
                        buffer.AppendLine(e.Data);
                    }
                }
            };
            process.OutputDataReceived += handler;
            process.ErrorDataReceived += handler;
            process.Start();
            process.BeginOutputReadLine();
            process.BeginErrorReadLine();
            if (!process.WaitForExit(120000))
            {
                try { process.Kill(); } catch { }
                process.Dispose();
                throw new Exception("Команда не завершилась за 2 минуты: " + file);
            }
            process.WaitForExit();
            int code = process.ExitCode;
            process.Dispose();
            lock (buffer)
            {
                output = buffer.ToString();
            }
            return code;
        }

        public static string Tail(string text, int maxChars)
        {
            if (string.IsNullOrEmpty(text)) return "";
            text = text.Trim();
            if (text.Length <= maxChars) return text;
            return text.Substring(text.Length - maxChars);
        }

        public static List<PythonInfo> FindPythonCandidates()
        {
            List<string> paths = new List<string>();
            AddPathCandidate(paths, Environment.GetEnvironmentVariable("PATH"));
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string programFilesX86 = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86);
            AddPythonDirs(paths, Path.Combine(local, @"Programs\Python"));
            AddPythonDirs(paths, programFiles);
            AddPythonDirs(paths, programFilesX86);
            AddRegistryPython(paths, Registry.CurrentUser, @"Software\Python\PythonCore");
            AddRegistryPython(paths, Registry.LocalMachine, @"Software\Python\PythonCore");
            List<PythonInfo> result = new List<PythonInfo>();
            HashSet<string> seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string path in paths)
            {
                if (!seen.Add(path)) continue;
                PythonInfo info = ProbePython(path);
                if (info != null) result.Add(info);
            }
            result.Sort(delegate(PythonInfo a, PythonInfo b) { return b.Version.CompareTo(a.Version); });
            return result;
        }

        static void AddPathCandidate(List<string> paths, string pathList)
        {
            if (string.IsNullOrEmpty(pathList)) return;
            foreach (string part in pathList.Split(';'))
            {
                string dir = part.Trim().Trim('"');
                if (dir.Length == 0) continue;
                try
                {
                    string path = Path.Combine(dir, "python.exe");
                    if (File.Exists(path)) paths.Add(path);
                }
                catch { }
            }
        }

        static void AddPythonDirs(List<string> paths, string root)
        {
            try
            {
                if (!Directory.Exists(root)) return;
                foreach (string dir in Directory.GetDirectories(root, "Python3*"))
                {
                    string path = Path.Combine(dir, "python.exe");
                    if (File.Exists(path)) paths.Add(path);
                }
            }
            catch { }
        }

        static void AddRegistryPython(List<string> paths, RegistryKey root, string subkey)
        {
            try
            {
                using (RegistryKey core = root.OpenSubKey(subkey))
                {
                    if (core == null) return;
                    foreach (string name in core.GetSubKeyNames())
                    {
                        using (RegistryKey install = core.OpenSubKey(name + @"\InstallPath"))
                        {
                            if (install == null) continue;
                            object value = install.GetValue("ExecutablePath");
                            string path = value as string;
                            if (!string.IsNullOrEmpty(path) && File.Exists(path)) paths.Add(path);
                        }
                    }
                }
            }
            catch { }
        }

        public static PythonInfo ProbePython(string pythonExe)
        {
            if (string.IsNullOrEmpty(pythonExe) || !File.Exists(pythonExe)) return null;
            string dir = Path.GetDirectoryName(pythonExe);
            string pythonw = Path.Combine(dir, "pythonw.exe");
            if (!File.Exists(pythonw)) return null;
            string ci = "-c \"import sys, tkinter; print(sys.version_info[0]); print(sys.version_info[1]); print(sys.version.split()[0])\"";
            string output;
            try
            {
                int code = RunProcess(pythonExe, ci, dir, out output);
                if (code != 0) return null;
            }
            catch { return null; }
            string[] lines = output.Split(new char[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
            if (lines.Length < 3) return null;
            int major, minor;
            if (!int.TryParse(lines[0].Trim(), out major) || !int.TryParse(lines[1].Trim(), out minor)) return null;
            if (major < 3 || (major == 3 && minor < 10)) return null;
            return new PythonInfo { Exe = pythonExe, Pythonw = pythonw, Version = lines[2].Trim(), Major = major, Minor = minor };
        }

        public static string FindGit()
        {
            string pathList = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string part in pathList.Split(';'))
            {
                string dir = part.Trim().Trim('"');
                if (dir.Length == 0) continue;
                try
                {
                    string path = Path.Combine(dir, "git.exe");
                    if (File.Exists(path)) return path;
                }
                catch { }
            }
            string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string[] candidates = new string[]
            {
                Path.Combine(programFiles, @"Git\cmd\git.exe"),
                Path.Combine(programFiles, @"Git\bin\git.exe"),
                Path.Combine(local, @"Programs\Git\cmd\git.exe"),
                Path.Combine(local, @"Programs\Git\bin\git.exe")
            };
            foreach (string candidate in candidates)
            {
                if (File.Exists(candidate)) return candidate;
            }
            return "";
        }

        public static void CreateShortcut(string linkPath, string target, string arguments, string workingDir, string iconPath, string description)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            if (shellType == null) throw new Exception("Не удалось создать ярлык: WScript.Shell недоступен.");
            object shell = Activator.CreateInstance(shellType);
            object shortcut = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { linkPath });
            Type shortcutType = shortcut.GetType();
            shortcutType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, shortcut, new object[] { target });
            shortcutType.InvokeMember("Arguments", BindingFlags.SetProperty, null, shortcut, new object[] { arguments });
            shortcutType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, shortcut, new object[] { workingDir });
            shortcutType.InvokeMember("Description", BindingFlags.SetProperty, null, shortcut, new object[] { description });
            shortcutType.InvokeMember("IconLocation", BindingFlags.SetProperty, null, shortcut, new object[] { iconPath + ",0" });
            shortcutType.InvokeMember("Save", BindingFlags.InvokeMethod, null, shortcut, null);
            Marshal.ReleaseComObject(shortcut);
            Marshal.ReleaseComObject(shell);
        }

        public static bool IsInstalledAt(string directory)
        {
            string dir = NormalizeDir(directory);
            if (string.IsNullOrEmpty(dir)) return false;
            return File.Exists(Path.Combine(dir, "install-info.ini")) &&
                   File.Exists(Path.Combine(dir, "uninstall.ps1"));
        }

        static bool IsProtectedDirectory(string directory)
        {
            string full = NormalizeDir(directory);
            if (string.IsNullOrEmpty(full)) return true;
            string root = NormalizeDir(Path.GetPathRoot(full));
            if (SamePath(full, root)) return true;
            Environment.SpecialFolder[] specialFolders = new Environment.SpecialFolder[]
            {
                Environment.SpecialFolder.UserProfile,
                Environment.SpecialFolder.Desktop,
                Environment.SpecialFolder.DesktopDirectory,
                Environment.SpecialFolder.MyDocuments,
                Environment.SpecialFolder.ApplicationData,
                Environment.SpecialFolder.LocalApplicationData,
                Environment.SpecialFolder.CommonApplicationData,
                Environment.SpecialFolder.ProgramFiles,
                Environment.SpecialFolder.ProgramFilesX86,
                Environment.SpecialFolder.Windows,
                Environment.SpecialFolder.System
            };
            foreach (Environment.SpecialFolder special in specialFolders)
            {
                string path;
                try { path = NormalizeDir(Environment.GetFolderPath(special)); }
                catch { continue; }
                if (string.IsNullOrEmpty(path)) continue;
                if (SamePath(full, path)) return true;
                if (path.StartsWith(full + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase)) return true;
            }
            return false;
        }

        static bool IsSafeDataDirectory(string directory, string installDir)
        {
            string full = NormalizeDir(directory);
            string install = NormalizeDir(installDir);
            if (string.IsNullOrEmpty(full) || IsProtectedDirectory(full)) return false;
            if (!string.IsNullOrEmpty(install))
            {
                string sep = Path.DirectorySeparatorChar.ToString();
                if (SamePath(full, install)) return false;
                if (install.StartsWith(full + sep, StringComparison.OrdinalIgnoreCase)) return false;
                if (full.StartsWith(install + sep, StringComparison.OrdinalIgnoreCase)) return false;
            }
            return true;
        }

        static int DirectorySizeKb(string directory)
        {
            try
            {
                long bytes = 0;
                foreach (string file in Directory.GetFiles(directory, "*", SearchOption.AllDirectories))
                {
                    try { bytes += new FileInfo(file).Length; } catch { }
                }
                long kilobytes = (bytes + 1023) / 1024;
                if (kilobytes > Int32.MaxValue) return Int32.MaxValue;
                return (int)kilobytes;
            }
            catch { return 0; }
        }

        static void RegisterUninstallEntry(InstallInfo info)
        {
            string uninstaller = Path.Combine(info.InstallDir, "GPUGuard-Uninstall.exe");
            using (RegistryKey key = Registry.CurrentUser.CreateSubKey(UninstallKey))
            {
                if (key == null) throw new Exception("Не удалось создать запись удаления в реестре.");
                key.SetValue("DisplayName", "GPU Guard");
                key.SetValue("DisplayVersion", SetupVersion);
                key.SetValue("Publisher", "SovestTM");
                key.SetValue("InstallLocation", info.InstallDir);
                key.SetValue("DisplayIcon", Path.Combine(info.InstallDir, @"ui\assets\app.ico"));
                key.SetValue("UninstallString", Quote(uninstaller) + " /uninstall");
                key.SetValue("QuietUninstallString", Quote(uninstaller) + " /uninstall /quiet");
                key.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
                key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                key.SetValue("URLInfoAbout", "https://github.com/SovestTM/ai-memory-gpu-guard");
                key.SetValue("URLUpdateInfo", "https://github.com/SovestTM/ai-memory-gpu-guard/releases");
                int kilobytes = DirectorySizeKb(info.InstallDir);
                if (kilobytes > 0) key.SetValue("EstimatedSize", kilobytes, RegistryValueKind.DWord);
            }
        }

        static void ExcludeInstallerFiles(string installDir)
        {
            try
            {
                string infoDir = Path.Combine(installDir, @".git\info");
                if (!Directory.Exists(Path.Combine(installDir, ".git"))) return;
                Directory.CreateDirectory(infoDir);
                string exclude = Path.Combine(infoDir, "exclude");
                string existing = File.Exists(exclude) ? File.ReadAllText(exclude) : "";
                StringBuilder append = new StringBuilder();
                if (existing.IndexOf("/install-info.ini", StringComparison.OrdinalIgnoreCase) < 0)
                    append.AppendLine("/install-info.ini");
                if (existing.IndexOf("/GPUGuard-Uninstall.exe", StringComparison.OrdinalIgnoreCase) < 0)
                    append.AppendLine("/GPUGuard-Uninstall.exe");
                if (append.Length > 0)
                {
                    if (existing.Length > 0 && !existing.EndsWith("\n", StringComparison.Ordinal))
                        append.Insert(0, Environment.NewLine);
                    File.AppendAllText(exclude, append.ToString(), new UTF8Encoding(false));
                }
            }
            catch { }
        }

        static void DeleteFileIfExists(string path, Action<string> log)
        {
            try
            {
                if (!File.Exists(path)) return;
                File.Delete(path);
                log("Удалён ярлык: " + path);
            }
            catch (Exception ex)
            {
                throw new Exception("Не удалось удалить ярлык " + path + ": " + ex.Message, ex);
            }
        }

        static bool ShortcutBelongsToInstallation(string linkPath, string installDir)
        {
            try
            {
                string normalizedInstall = NormalizeDir(installDir);
                string uiScript = Path.Combine(normalizedInstall, @"ui\gpu_guard_ui.py");
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                if (shellType == null) return false;
                object shell = Activator.CreateInstance(shellType);
                object shortcut = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { linkPath });
                Type shortcutType = shortcut.GetType();
                string target = Convert.ToString(shortcutType.InvokeMember("TargetPath", BindingFlags.GetProperty, null, shortcut, null));
                string arguments = Convert.ToString(shortcutType.InvokeMember("Arguments", BindingFlags.GetProperty, null, shortcut, null));
                Marshal.ReleaseComObject(shortcut);
                Marshal.ReleaseComObject(shell);
                string normalizedTarget = NormalizeDir(target);
                if (!string.IsNullOrEmpty(normalizedTarget) &&
                    normalizedTarget.StartsWith(normalizedInstall + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase))
                    return true;
                return !string.IsNullOrEmpty(arguments) &&
                    arguments.IndexOf(uiScript, StringComparison.OrdinalIgnoreCase) >= 0;
            }
            catch { return false; }
        }

        static void RemoveShortcutIfOwned(string path, string installDir, Action<string> log)
        {
            if (!File.Exists(path)) return;
            if (!ShortcutBelongsToInstallation(path, installDir))
            {
                log("Ярлык не относится к этой установке и оставлен: " + path);
                return;
            }
            DeleteFileIfExists(path, log);
        }

        static void RemoveShortcuts(string installDir, Action<string> log)
        {
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
            if (string.IsNullOrEmpty(programs))
                programs = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), @"Microsoft\Windows\Start Menu\Programs");
            RemoveShortcutIfOwned(Path.Combine(programs, ShortcutName), installDir, log);
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            if (!string.IsNullOrEmpty(desktop)) RemoveShortcutIfOwned(Path.Combine(desktop, ShortcutName), installDir, log);
        }

        static void RemoveOneTask(string taskName, Action<string> log)
        {
            if (string.IsNullOrEmpty(taskName)) return;
            string schtasks = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "schtasks.exe");
            string output;
            int query = RunProcess(schtasks, "/Query /TN " + Quote(taskName), null, out output);
            if (query != 0) return;
            RunProcess(schtasks, "/End /TN " + Quote(taskName), null, out output);
            int delete = RunProcess(schtasks, "/Delete /TN " + Quote(taskName) + " /F", null, out output);
            if (delete != 0) throw new Exception("Не удалось удалить задачу «" + taskName + "»: " + Tail(output, 240));
            log("Удалена задача: " + taskName);
        }

        static void RemoveTasks(InstallInfo info, Action<string> log)
        {
            string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            string powershell = Path.Combine(windows, @"System32\WindowsPowerShell\v1.0\powershell.exe");
            string installDir = NormalizeDir(info.InstallDir);
            string script = Path.Combine(installDir, "uninstall.ps1");
            if (File.Exists(script))
            {
                string scriptArgs = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File " + Quote(script) +
                    " -TaskName " + Quote(info.TaskName) +
                    " -UiTaskName " + Quote(info.UiTaskName) +
                    " -RuntimeDir " + Quote(info.RuntimeDir);
                string output;
                int code = RunProcess(powershell, scriptArgs, installDir, out output);
                if (code != 0) log("Предупреждение: uninstall.ps1 завершился с кодом " + code + "; удаляю задачи напрямую.");
            }
            RemoveOneTask(info.UiTaskName, log);
            RemoveOneTask(info.TaskName, log);
        }

        static void RemoveUninstallRegistry(Action<string> log)
        {
            try
            {
                Registry.CurrentUser.DeleteSubKeyTree(UninstallKey, false);
                log("Удалена запись из «Установленных приложений».");
            }
            catch (Exception ex)
            {
                throw new Exception("Не удалось удалить запись GPU Guard из «Установленных приложений»: " + ex.Message, ex);
            }
        }

        static bool TryDeleteDirectoryWithRetries(string directory, int attempts, int delayMs)
        {
            for (int i = 0; i < attempts; i++)
            {
                try
                {
                    if (Directory.Exists(directory)) Directory.Delete(directory, true);
                }
                catch { }
                if (!Directory.Exists(directory)) return true;
                if (i + 1 < attempts) Thread.Sleep(delayMs);
            }
            return !Directory.Exists(directory);
        }

        public static void Uninstall(InstallInfo info, bool removeData, Action<string> log)
        {
            if (info == null) throw new ArgumentNullException("info");
            string installDir = NormalizeDir(info.InstallDir);
            string runtimeDir = NormalizeDir(info.RuntimeDir);
            info.InstallDir = installDir;
            info.RuntimeDir = runtimeDir;
            if (!IsInstalledAt(installDir))
                throw new Exception("В папке " + installDir + " нет установленной копии GPU Guard. Удаление отменено.");

            log("Останавливаю и удаляю задачи Windows…");
            RemoveTasks(info, log);
            log("Удаляю ярлыки…");
            RemoveShortcuts(installDir, log);
            log("Убираю запись из «Установленных приложений»…");
            RemoveUninstallRegistry(log);

            if (removeData)
            {
                if (IsSafeDataDirectory(runtimeDir, installDir))
                {
                    log("Удаляю настройки и журналы…");
                    if (!TryDeleteDirectoryWithRetries(runtimeDir, 5, 250))
                        log("Папка настроек ещё используется; она будет удалена после завершения удаления.");
                }
                else
                {
                    log("Папка настроек имеет неожиданный путь и не будет удалена: " + runtimeDir);
                }
            }
            else
            {
                log("Настройки и журналы сохранены в " + runtimeDir);
            }
            log("Программа удалена.");
        }

        static string PsQuote(string value)
        {
            return "'" + (value ?? "").Replace("'", "''") + "'";
        }

        public static bool ScheduleDirectoryCleanup(InstallInfo info, bool removeData)
        {
            try
            {
                if (info == null) return false;
                string installDir = NormalizeDir(info.InstallDir);
                if (!IsInstalledAt(installDir) || IsProtectedDirectory(installDir)) return false;
                string exeDir = Path.GetDirectoryName(Path.GetFullPath(Application.ExecutablePath));
                if (!SamePath(exeDir, installDir)) return false;

                string runtimeDir = "";
                if (removeData && IsSafeDataDirectory(info.RuntimeDir, installDir))
                    runtimeDir = NormalizeDir(info.RuntimeDir);
                string scriptPath = Path.Combine(Path.GetTempPath(), "gpuguard-uninstall-" + Guid.NewGuid().ToString("N") + ".ps1");
                string[] lines = new string[]
                {
                    "$ErrorActionPreference = 'SilentlyContinue'",
                    "Start-Sleep -Milliseconds 800",
                    "$install = " + PsQuote(installDir),
                    "$runtime = " + PsQuote(runtimeDir),
                    "$until = (Get-Date).AddSeconds(30)",
                    "while ((Test-Path -LiteralPath $install) -and ((Get-Date) -lt $until)) {",
                    "    Remove-Item -LiteralPath $install -Recurse -Force",
                    "    if (Test-Path -LiteralPath $install) { Start-Sleep -Milliseconds 500 }",
                    "}",
                    "if ($runtime -and (Test-Path -LiteralPath $runtime)) {",
                    "    $until = (Get-Date).AddSeconds(20)",
                    "    while ((Test-Path -LiteralPath $runtime) -and ((Get-Date) -lt $until)) {",
                    "        Remove-Item -LiteralPath $runtime -Recurse -Force",
                    "        if (Test-Path -LiteralPath $runtime) { Start-Sleep -Milliseconds 500 }",
                    "    }",
                    "}",
                    "Remove-Item -LiteralPath $PSCommandPath -Force"
                };
                File.WriteAllText(scriptPath, string.Join("\r\n", lines) + "\r\n", new UTF8Encoding(true));
                string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
                string powershell = Path.Combine(windows, @"System32\WindowsPowerShell\v1.0\powershell.exe");
                ProcessStartInfo psi = new ProcessStartInfo(powershell,
                    "-NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File " + Quote(scriptPath));
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = Path.GetTempPath();
                using (Process helper = Process.Start(psi))
                {
                    if (helper == null) return false;
                }
                return true;
            }
            catch { return false; }
        }

        public static bool IsUpgradeableInstallation(string directory)
        {
            string dir = NormalizeDir(directory);
            if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir)) return false;
            if (!Directory.Exists(Path.Combine(dir, ".git"))) return false;
            return File.Exists(Path.Combine(dir, "install.ps1")) &&
                   File.Exists(Path.Combine(dir, @"daemon\gpu_guard_daemon.py")) &&
                   File.Exists(Path.Combine(dir, @"ui\gpu_guard_ui.py"));
        }

        static void UpdateExistingInstallation(InstallOptions options, string installDir, Action<string> log)
        {
            string git = options.GitExe;
            string gitPrefix = "-C " + Quote(installDir) + " ";
            string output;
            int code = RunProcess(git, gitPrefix + "rev-parse --abbrev-ref HEAD", null, out output);
            if (code != 0) throw new Exception("Не удалось проверить установленную копию GPU Guard:\n" + Tail(output, 300));
            string branch = output.Trim();
            if (branch != "main")
                throw new Exception("Обновить через установщик можно только копию ветки main (сейчас: " + branch + "). Сохраните свои изменения или выберите другую папку.");

            code = RunProcess(git, gitPrefix + "remote get-url origin", null, out output);
            string remote = output.Trim().TrimEnd('/');
            if (remote.EndsWith(".git", StringComparison.OrdinalIgnoreCase))
                remote = remote.Substring(0, remote.Length - 4);
            if (code != 0 || remote.IndexOf("SovestTM/ai-memory-gpu-guard", StringComparison.OrdinalIgnoreCase) < 0)
                throw new Exception("Папка " + installDir + " не является установкой GPU Guard: неожиданный адрес репозитория.");

            code = RunProcess(git, gitPrefix + "status --porcelain --untracked-files=no", null, out output);
            if (code != 0) throw new Exception("Не удалось проверить состояние установленной копии:\n" + Tail(output, 300));
            if (!string.IsNullOrWhiteSpace(output))
                throw new Exception("В папке установки есть изменённые отслеживаемые файлы. Чтобы не потерять их, установка остановлена. Сохраните изменения или выберите другую папку.");

            log("Проверяю обновление установленной копии…");
            code = RunProcess(git, gitPrefix + "fetch --tags origin", null, out output);
            if (code != 0) throw new Exception("Не удалось получить обновление с GitHub:\n" + Tail(output, 500));
            code = RunProcess(git, gitPrefix + "merge-base --is-ancestor HEAD origin/main", null, out output);
            if (code != 0)
                throw new Exception("Установленная копия содержит неопубликованные коммиты или разошлась с main. Установка остановлена, чтобы не потерять изменения.");

            log("Останавливаю старые задачи перед обновлением…");
            string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            string powershell = Path.Combine(windows, @"System32\WindowsPowerShell\v1.0\powershell.exe");
            string uninstallScript = Path.Combine(installDir, "uninstall.ps1");
            if (File.Exists(uninstallScript) && Directory.Exists(Path.Combine(installDir, ".git")))
            {
                string stopArgs = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File " + Quote(uninstallScript) +
                    " -TaskName " + Quote(options.TaskName) +
                    " -UiTaskName " + Quote(options.UiTaskName) +
                    " -RuntimeDir " + Quote(options.RuntimeDir);
                code = RunProcess(powershell, stopArgs, installDir, out output);
                if (code != 0) log("Предупреждение: не удалось штатно остановить старые задачи; продолжаю обновление.");
                Thread.Sleep(1500);
            }

            log("Обновляю файлы GPU Guard…");
            code = RunProcess(git, gitPrefix + "merge --ff-only origin/main", null, out output);
            if (code != 0) throw new Exception("Не удалось обновить установленную копию:\n" + Tail(output, 500));
        }

        public static void Install(InstallOptions options, Action<string> log)
        {
            if (string.IsNullOrEmpty(options.PythonExe) || !File.Exists(options.PythonExe))
                throw new Exception("Python не выбран или не найден.");
            if (string.IsNullOrEmpty(options.GitExe) || !File.Exists(options.GitExe))
                throw new Exception("Git не найден. Установите Git для Windows и нажмите «Проверить снова».");
            string installDir = NormalizeDir(options.InstallDir);
            string runtimeDir = NormalizeDir(options.RuntimeDir);
            bool upgrading = Directory.Exists(installDir) && Directory.GetFileSystemEntries(installDir).Length > 0;
            if (upgrading && !IsUpgradeableInstallation(installDir))
                throw new Exception("Папка установки уже существует и не пуста. Выберите другую папку.");
            Directory.CreateDirectory(Path.GetDirectoryName(installDir));
            Directory.CreateDirectory(runtimeDir);

            if (upgrading)
            {
                UpdateExistingInstallation(options, installDir, log);
            }
            else
            {
                log("Клонирую репозиторий GPU Guard с GitHub…");
                string cloneArgs = "clone --branch main --single-branch " + Quote(RepoUrl) + " " + Quote(installDir);
                string cloneOutput;
                int cloneCode = RunProcess(options.GitExe, cloneArgs, Path.GetDirectoryName(installDir), out cloneOutput);
                if (cloneCode != 0) throw new Exception("Не удалось скачать GPU Guard с GitHub:\n" + Tail(cloneOutput, 500));
            }
            string installScript = Path.Combine(installDir, "install.ps1");
            if (!File.Exists(installScript)) throw new Exception("В загруженном репозитории нет install.ps1.");

            log("Регистрирую задачи Windows и запускаю арбитр…");
            string output;
            int code;
            string windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            string powershell = Path.Combine(windows, @"System32\WindowsPowerShell\v1.0\powershell.exe");
            string psArgs = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File " + Quote(installScript) +
                " -PythonPath " + Quote(options.PythonwExe) +
                " -RuntimeDir " + Quote(runtimeDir) +
                " -TaskName " + Quote(options.TaskName) +
                " -UiTaskName " + Quote(options.UiTaskName) +
                " -Port " + options.Port;
            if (!options.InstallUi) psArgs += " -NoUi";
            code = RunProcess(powershell, psArgs, installDir, out output);
            if (code != 0) throw new Exception("Установка задач не удалась:\n" + Tail(output, 700));

            string uiScript = Path.Combine(installDir, @"ui\gpu_guard_ui.py");
            string uiDir = Path.GetDirectoryName(uiScript);
            string iconPath = Path.Combine(installDir, @"ui\assets\app.ico");
            string shortcutArgs = "-X utf8 " + Quote(uiScript) + " --runtime-dir " + Quote(runtimeDir);
            if (options.InstallUi)
            {
                if (options.StartMenuShortcut || options.DesktopShortcut) log("Создаю ярлыки…");
                if (options.StartMenuShortcut)
                {
                    string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
                    if (string.IsNullOrEmpty(programs))
                        programs = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), @"Microsoft\Windows\Start Menu\Programs");
                    Directory.CreateDirectory(programs);
                    CreateShortcut(Path.Combine(programs, "GPU Guard.lnk"), options.PythonwExe, shortcutArgs, uiDir, iconPath, "GPU Guard — контроль видеопамяти");
                }
                if (options.DesktopShortcut)
                {
                    string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                    if (!string.IsNullOrEmpty(desktop) && Directory.Exists(desktop))
                        CreateShortcut(Path.Combine(desktop, "GPU Guard.lnk"), options.PythonwExe, shortcutArgs, uiDir, iconPath, "GPU Guard — контроль видеопамяти");
                }
            }

            log("Настраиваю удаление программы…");
            InstallInfo info = new InstallInfo();
            info.Version = SetupVersion;
            info.InstallDir = installDir;
            info.RuntimeDir = runtimeDir;
            info.TaskName = options.TaskName;
            info.UiTaskName = options.UiTaskName;
            info.Port = options.Port;
            info.Save(installDir);
            string uninstaller = Path.Combine(installDir, "GPUGuard-Uninstall.exe");
            string currentExe = Path.GetFullPath(Application.ExecutablePath);
            if (!SamePath(currentExe, uninstaller)) File.Copy(currentExe, uninstaller, true);
            ExcludeInstallerFiles(installDir);
            RegisterUninstallEntry(info);

            if (options.InstallUi && options.LaunchUi)
            {
                log("Открываю окно GPU Guard…");
                string wakeOutput;
                RunProcess(options.PythonwExe, shortcutArgs, uiDir, out wakeOutput);
            }
            log("Готово. GPU Guard установлен.");
        }
    }

    public class SetupForm : Form
    {
        static readonly Color BG = Color.FromArgb(11, 18, 32);
        static readonly Color CARD = Color.FromArgb(17, 28, 46);
        static readonly Color CARD_ALT = Color.FromArgb(22, 35, 56);
        static readonly Color BORDER = Color.FromArgb(34, 49, 74);
        static readonly Color TEXT = Color.FromArgb(241, 245, 249);
        static readonly Color MUTED = Color.FromArgb(148, 163, 184);
        static readonly Color SUBTLE = Color.FromArgb(100, 116, 139);
        static readonly Color GREEN = Color.FromArgb(52, 211, 153);
        static readonly Color RED = Color.FromArgb(248, 113, 113);

        readonly Panel[] pages = new Panel[6];
        readonly List<PythonInfo> pythons = new List<PythonInfo>();
        PythonInfo selectedPython;
        string gitExe = "";
        int pageIndex;
        bool installing;

        Label stepLabel;
        Button backButton;
        Button nextButton;
        Button cancelButton;
        ComboBox pythonCombo;
        Label pythonStatus;
        Label gitStatus;
        Button gitDownloadButton;
        TextBox dirBox;
        CheckBox chkUi;
        CheckBox chkDesktop;
        CheckBox chkLaunch;
        ProgressBar progress;
        Label progressStatus;
        TextBox logBox;
        Label finishText;

        public SetupForm()
        {
            Text = "Установка GPU Guard " + SetupCore.SetupVersion;
            ClientSize = new Size(760, 520);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            BackColor = BG;
            ForeColor = TEXT;
            Font = new Font("Segoe UI", 9.5F);
            AutoScaleMode = AutoScaleMode.Font;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            Label brand = new Label();
            brand.Text = "GPU Guard";
            brand.Font = new Font("Segoe UI", 18F, FontStyle.Bold);
            brand.ForeColor = TEXT;
            brand.AutoSize = true;
            brand.Location = new Point(26, 18);
            Controls.Add(brand);
            Label sub = new Label();
            sub.Text = "Лёгкий диспетчер видеопамяти для Windows  ·  установка " + SetupCore.SetupVersion;
            sub.ForeColor = MUTED;
            sub.AutoSize = true;
            sub.Location = new Point(28, 52);
            Controls.Add(sub);
            stepLabel = new Label();
            stepLabel.ForeColor = SUBTLE;
            stepLabel.TextAlign = ContentAlignment.MiddleRight;
            stepLabel.Location = new Point(440, 28);
            stepLabel.Size = new Size(294, 24);
            Controls.Add(stepLabel);

            Panel host = new Panel();
            host.BackColor = CARD;
            host.Location = new Point(24, 86);
            host.Size = new Size(712, 342);
            host.Paint += delegate(object sender, PaintEventArgs e)
            {
                using (Pen pen = new Pen(BORDER)) e.Graphics.DrawRectangle(pen, 0, 0, host.Width - 1, host.Height - 1);
            };
            Controls.Add(host);
            for (int i = 0; i < pages.Length; i++)
            {
                pages[i] = new Panel();
                pages[i].BackColor = CARD;
                pages[i].Dock = DockStyle.Fill;
                pages[i].Visible = false;
                host.Controls.Add(pages[i]);
            }
            BuildWelcome();
            BuildPython();
            BuildGit();
            BuildDestination();
            BuildProgress();
            BuildFinish();

            backButton = MakeButton("‹ Назад", false);
            backButton.Location = new Point(474, 448);
            backButton.Size = new Size(112, 38);
            backButton.Click += delegate { GoBack(); };
            Controls.Add(backButton);
            nextButton = MakeButton("Далее ›", true);
            nextButton.Location = new Point(596, 448);
            nextButton.Size = new Size(140, 38);
            nextButton.Click += async delegate { await GoNext(); };
            Controls.Add(nextButton);
            cancelButton = MakeButton("Отмена", false);
            cancelButton.Location = new Point(24, 448);
            cancelButton.Size = new Size(112, 38);
            cancelButton.Click += delegate { Close(); };
            Controls.Add(cancelButton);

            RefreshPython(true);
            gitExe = SetupCore.FindGit();
            UpdateGitStatus();
            ShowPage(0);
        }

        static Color Mix(Color a, Color b, double amount)
        {
            return Color.FromArgb(
                (int)(a.R + (b.R - a.R) * amount),
                (int)(a.G + (b.G - a.G) * amount),
                (int)(a.B + (b.B - a.B) * amount));
        }

        Button MakeButton(string text, bool primary)
        {
            Button button = new Button();
            button.Text = text;
            button.FlatStyle = FlatStyle.Flat;
            button.FlatAppearance.BorderSize = primary ? 0 : 1;
            button.FlatAppearance.BorderColor = BORDER;
            button.BackColor = primary ? GREEN : CARD_ALT;
            button.ForeColor = primary ? BG : TEXT;
            button.Font = new Font("Segoe UI", 9.5F, primary ? FontStyle.Bold : FontStyle.Regular);
            button.Cursor = Cursors.Hand;
            button.UseVisualStyleBackColor = false;
            button.FlatAppearance.MouseOverBackColor = primary ? Color.FromArgb(110, 231, 183) : BORDER;
            return button;
        }

        Label AddLabel(Panel page, string text, float size, bool bold, Color color, int x, int y, int width, int height)
        {
            Label label = new Label();
            label.Text = text;
            label.Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular);
            label.ForeColor = color;
            label.BackColor = CARD;
            label.AutoSize = false;
            label.Location = new Point(x, y);
            label.Size = new Size(width, height);
            label.TextAlign = ContentAlignment.TopLeft;
            page.Controls.Add(label);
            return label;
        }

        Button AddButton(Panel page, string text, int x, int y, int width)
        {
            Button button = MakeButton(text, false);
            button.Location = new Point(x, y);
            button.Size = new Size(width, 34);
            page.Controls.Add(button);
            return button;
        }

        void BuildWelcome()
        {
            Panel p = pages[0];
            AddLabel(p, "Установка GPU Guard", 20F, true, TEXT, 24, 22, 660, 38);
            AddLabel(p, "GPU Guard освобождает видеопамять для игр и тяжёлых приложений и возвращает локальные ИИ-модели после освобождения видеокарты.", 10.5F, false, MUTED, 24, 74, 660, 46);
            AddLabel(p, "·  Окно, трей и понятный журнал\r\n·  Вкладка «Видеопамять»: кто занимает VRAM и управление процессами\r\n·  Аренды GPU для коротких задач и интеграция с другими агентами\r\n·  Работает автономно, без DeepSeek Harness", 10F, false, TEXT, 24, 138, 650, 110);
            AddLabel(p, "Установка для текущего пользователя — права администратора не требуются.\r\nДля установки нужны Python 3.10+ (с Tkinter) и Git.", 9.5F, false, SUBTLE, 24, 262, 660, 46);
        }

        void BuildPython()
        {
            Panel p = pages[1];
            AddLabel(p, "Проверка Python", 20F, true, TEXT, 24, 22, 660, 38);
            AddLabel(p, "GPU Guard написан на Python и использует Tkinter. Нужен Python 3.10 или новее.", 10F, false, MUTED, 24, 68, 660, 30);
            AddLabel(p, "Найденный Python:", 9.5F, true, TEXT, 24, 120, 200, 24);
            pythonCombo = new ComboBox();
            pythonCombo.DropDownStyle = ComboBoxStyle.DropDownList;
            pythonCombo.FlatStyle = FlatStyle.Flat;
            pythonCombo.BackColor = CARD_ALT;
            pythonCombo.ForeColor = TEXT;
            pythonCombo.Location = new Point(24, 148);
            pythonCombo.Size = new Size(650, 30);
            pythonCombo.SelectedIndexChanged += delegate { SelectPythonFromCombo(); };
            p.Controls.Add(pythonCombo);
            pythonStatus = AddLabel(p, "", 10F, true, MUTED, 24, 194, 650, 34);
            Button refresh = AddButton(p, "Проверить снова", 24, 244, 160);
            refresh.Click += delegate { RefreshPython(false); };
            Button browse = AddButton(p, "Выбрать python.exe…", 196, 244, 190);
            browse.Click += delegate { BrowsePython(); };
            Button download = AddButton(p, "Скачать Python", 398, 244, 160);
            download.Click += delegate { OpenUrl("https://www.python.org/downloads/windows/"); };
        }

        void BuildGit()
        {
            Panel p = pages[2];
            AddLabel(p, "Проверка Git", 20F, true, TEXT, 24, 22, 660, 38);
            AddLabel(p, "Git нужен, чтобы скачать актуальную версию GPU Guard с GitHub и потом автообновлять её.", 10F, false, MUTED, 24, 68, 660, 46);
            gitStatus = AddLabel(p, "", 10.5F, true, MUTED, 24, 156, 650, 50);
            Button refresh = AddButton(p, "Проверить снова", 24, 230, 160);
            refresh.Click += delegate { gitExe = SetupCore.FindGit(); UpdateGitStatus(); UpdateNavigation(); };
            gitDownloadButton = AddButton(p, "Скачать Git", 196, 230, 160);
            gitDownloadButton.Click += delegate { OpenUrl("https://git-scm.com/download/win"); };
            AddLabel(p, "После установки Git нажмите «Проверить снова».", 9F, false, SUBTLE, 24, 286, 650, 22);
        }

        void BuildDestination()
        {
            Panel p = pages[3];
            AddLabel(p, "Куда установить", 20F, true, TEXT, 24, 22, 660, 38);
            AddLabel(p, "Папка установки:", 9.5F, true, TEXT, 24, 74, 200, 24);
            dirBox = new TextBox();
            dirBox.BackColor = CARD_ALT;
            dirBox.ForeColor = TEXT;
            dirBox.BorderStyle = BorderStyle.FixedSingle;
            dirBox.Location = new Point(24, 102);
            dirBox.Size = new Size(520, 30);
            BoxStyle(dirBox);
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            dirBox.Text = Path.Combine(local, @"Programs\GPU Guard");
            p.Controls.Add(dirBox);
            Button browse = AddButton(p, "Обзор…", 556, 100, 112);
            browse.Click += delegate { BrowseDirectory(); };
            chkUi = new CheckBox();
            chkUi.Text = "Установить окно и значок в системном трее";
            chkUi.Checked = true;
            chkUi.ForeColor = TEXT;
            chkUi.BackColor = CARD;
            chkUi.FlatStyle = FlatStyle.Flat;
            chkUi.AutoSize = true;
            chkUi.Location = new Point(24, 162);
            p.Controls.Add(chkUi);
            chkDesktop = new CheckBox();
            chkDesktop.Text = "Создать ярлык на рабочем столе";
            chkDesktop.Checked = true;
            chkDesktop.ForeColor = TEXT;
            chkDesktop.BackColor = CARD;
            chkDesktop.FlatStyle = FlatStyle.Flat;
            chkDesktop.AutoSize = true;
            chkDesktop.Location = new Point(24, 198);
            p.Controls.Add(chkDesktop);
            chkLaunch = new CheckBox();
            chkLaunch.Text = "Открыть окно GPU Guard после установки";
            chkLaunch.Checked = true;
            chkLaunch.ForeColor = TEXT;
            chkLaunch.BackColor = CARD;
            chkLaunch.FlatStyle = FlatStyle.Flat;
            chkLaunch.AutoSize = true;
            chkLaunch.Location = new Point(24, 234);
            p.Controls.Add(chkLaunch);
            AddLabel(p, "Установка идёт для текущего пользователя. Повторный запуск в ту же папку обновит установленную копию.\r\nНастройки арбитра и окна хранятся отдельно, в папке runtime.", 9F, false, SUBTLE, 24, 282, 660, 40);
        }

        void BoxStyle(TextBox box)
        {
            box.BorderStyle = BorderStyle.FixedSingle;
            box.BackColor = CARD_ALT;
            box.ForeColor = TEXT;
            box.Font = new Font("Segoe UI", 9.5F);
        }

        void BuildProgress()
        {
            Panel p = pages[4];
            AddLabel(p, "Установка GPU Guard", 20F, true, TEXT, 24, 22, 660, 38);
            progressStatus = AddLabel(p, "Подготовка…", 10F, true, MUTED, 24, 70, 660, 24);
            progress = new ProgressBar();
            progress.Location = new Point(24, 100);
            progress.Size = new Size(650, 16);
            progress.Minimum = 0;
            progress.Maximum = 100;
            progress.Style = ProgressBarStyle.Continuous;
            p.Controls.Add(progress);
            logBox = new TextBox();
            logBox.Multiline = true;
            logBox.ReadOnly = true;
            logBox.ScrollBars = ScrollBars.Vertical;
            logBox.BackColor = CARD_ALT;
            logBox.ForeColor = MUTED;
            logBox.BorderStyle = BorderStyle.FixedSingle;
            logBox.Font = new Font("Consolas", 8.5F);
            logBox.Location = new Point(24, 132);
            logBox.Size = new Size(650, 184);
            p.Controls.Add(logBox);
        }

        void BuildFinish()
        {
            Panel p = pages[5];
            AddLabel(p, "GPU Guard установлен", 20F, true, GREEN, 24, 26, 660, 38);
            finishText = AddLabel(p, "", 10.5F, false, TEXT, 24, 84, 650, 150);
            AddLabel(p, "Арбитр продолжит работать в фоне под задачей GpuGuard-Arbiter.\r\nЯрлык GPU Guard добавлен в меню «Пуск».", 9.5F, false, MUTED, 24, 244, 650, 46);
        }

        static void OpenUrl(string url)
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(url);
                psi.UseShellExecute = true;
                Process.Start(psi);
            }
            catch { }
        }

        void RefreshPython(bool initial)
        {
            pythons.Clear();
            pythons.AddRange(SetupCore.FindPythonCandidates());
            pythonCombo.Items.Clear();
            foreach (PythonInfo info in pythons) pythonCombo.Items.Add(info);
            if (pythons.Count > 0)
            {
                pythonCombo.SelectedIndex = 0;
                selectedPython = pythons[0];
                pythonStatus.Text = "Подходит: Python " + selectedPython.Version + " с Tkinter";
                pythonStatus.ForeColor = GREEN;
            }
            else
            {
                selectedPython = null;
                pythonStatus.Text = "Python 3.10+ с Tkinter не найден. Установите Python или укажите python.exe вручную.";
                pythonStatus.ForeColor = RED;
            }
            UpdateNavigation();
        }

        void SelectPythonFromCombo()
        {
            selectedPython = pythonCombo.SelectedItem as PythonInfo;
            if (selectedPython != null)
            {
                pythonStatus.Text = "Подходит: Python " + selectedPython.Version + " с Tkinter";
                pythonStatus.ForeColor = GREEN;
            }
            UpdateNavigation();
        }

        void BrowsePython()
        {
            using (OpenFileDialog dialog = new OpenFileDialog())
            {
                dialog.Title = "Выберите python.exe";
                dialog.Filter = "Python (python.exe)|python.exe|Все файлы (*.*)|*.*";
                if (dialog.ShowDialog(this) != DialogResult.OK) return;
                PythonInfo info = SetupCore.ProbePython(dialog.FileName);
                if (info == null)
                {
                    MessageBox.Show(this, "Этот Python не подходит: нужен Python 3.10+ с установленным Tkinter и pythonw.exe рядом.", "GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return;
                }
                selectedPython = info;
                bool exists = false;
                foreach (PythonInfo item in pythons)
                {
                    if (string.Equals(item.Exe, info.Exe, StringComparison.OrdinalIgnoreCase)) { exists = true; break; }
                }
                if (!exists)
                {
                    pythons.Insert(0, info);
                    pythonCombo.Items.Insert(0, info);
                }
                pythonCombo.SelectedItem = info;
                pythonStatus.Text = "Подходит: Python " + info.Version + " с Tkinter";
                pythonStatus.ForeColor = GREEN;
                UpdateNavigation();
            }
        }

        void UpdateGitStatus()
        {
            if (!string.IsNullOrEmpty(gitExe) && File.Exists(gitExe))
            {
                gitStatus.Text = "Git найден: " + gitExe;
                gitStatus.ForeColor = GREEN;
            }
            else
            {
                gitStatus.Text = "Git не найден. Установите Git для Windows, затем нажмите «Проверить снова».";
                gitStatus.ForeColor = RED;
            }
            UpdateNavigation();
        }

        void BrowseDirectory()
        {
            using (FolderBrowserDialog dialog = new FolderBrowserDialog())
            {
                dialog.Description = "Куда установить GPU Guard";
                dialog.ShowNewFolderButton = true;
                if (Directory.Exists(dirBox.Text)) dialog.SelectedPath = dirBox.Text;
                if (dialog.ShowDialog(this) == DialogResult.OK) dirBox.Text = dialog.SelectedPath;
            }
        }

        void ShowPage(int index)
        {
            pageIndex = index;
            for (int i = 0; i < pages.Length; i++) pages[i].Visible = i == index;
            UpdateNavigation();
        }

        void UpdateNavigation()
        {
            if (installing)
            {
                backButton.Enabled = false;
                nextButton.Enabled = false;
                cancelButton.Enabled = false;
                nextButton.Text = "Установка…";
                return;
            }
            backButton.Enabled = pageIndex >= 1 && pageIndex <= 3;
            cancelButton.Enabled = pageIndex != 5;
            if (pageIndex == 0) stepLabel.Text = "Добро пожаловать";
            if (pageIndex == 1) stepLabel.Text = "Шаг 1 из 3 · Python";
            if (pageIndex == 2) stepLabel.Text = "Шаг 2 из 3 · Git";
            if (pageIndex == 3) stepLabel.Text = "Шаг 3 из 3 · Папка";
            if (pageIndex == 4) stepLabel.Text = "Установка";
            if (pageIndex == 5) stepLabel.Text = "Готово";
            backButton.Visible = pageIndex <= 3;
            backButton.Enabled = pageIndex >= 1 && pageIndex <= 3;
            nextButton.Enabled = true;
            if (pageIndex == 1) nextButton.Enabled = selectedPython != null;
            if (pageIndex == 2) nextButton.Enabled = !string.IsNullOrEmpty(gitExe) && File.Exists(gitExe);
            if (pageIndex == 4) nextButton.Enabled = false;
            nextButton.Text = pageIndex == 3 ? "Установить" : (pageIndex == 5 ? "Готово" : "Далее ›");
            cancelButton.Visible = pageIndex != 5;
        }

        async Task GoNext()
        {
            if (installing) return;
            if (pageIndex == 0) { ShowPage(1); return; }
            if (pageIndex == 1)
            {
                if (selectedPython == null) return;
                ShowPage(2);
                return;
            }
            if (pageIndex == 2)
            {
                if (string.IsNullOrEmpty(gitExe) || !File.Exists(gitExe)) return;
                ShowPage(3);
                return;
            }
            if (pageIndex == 3)
            {
                await StartInstall();
                return;
            }
            if (pageIndex == 5) Close();
        }

        void GoBack()
        {
            if (installing) return;
            if (pageIndex >= 1 && pageIndex <= 3) ShowPage(pageIndex - 1);
        }

        void AppendLog(string message)
        {
            if (logBox == null) return;
            if (logBox.InvokeRequired)
            {
                logBox.BeginInvoke(new Action<string>(AppendLog), message);
                return;
            }
            logBox.AppendText("[" + DateTime.Now.ToString("HH:mm:ss") + "] " + message + "\r\n");
            if (progressStatus != null) progressStatus.Text = message;
        }

        async Task StartInstall()
        {
            string dir = dirBox.Text.Trim();
            if (dir.Length == 0)
            {
                MessageBox.Show(this, "Укажите папку установки.", "GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            try { dir = SetupCore.NormalizeDir(dir); }
            catch
            {
                MessageBox.Show(this, "Некорректный путь установки.", "GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }
            if (Directory.Exists(dir) && Directory.GetFileSystemEntries(dir).Length > 0)
            {
                if (!SetupCore.IsUpgradeableInstallation(dir))
                {
                    MessageBox.Show(this, "Папка уже существует и не пуста. Выберите другую папку.", "GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return;
                }
            }
            string runtime = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "GpuGuard");
            InstallOptions options = new InstallOptions();
            options.PythonExe = selectedPython.Exe;
            options.PythonwExe = selectedPython.Pythonw;
            options.GitExe = gitExe;
            options.InstallDir = dir;
            options.RuntimeDir = runtime;
            options.TaskName = "GpuGuard-Arbiter";
            options.UiTaskName = "GpuGuard-UI";
            options.Port = 49317;
            options.InstallUi = chkUi.Checked;
            options.StartMenuShortcut = true;
            options.DesktopShortcut = chkDesktop.Checked;
            options.LaunchUi = chkLaunch.Checked;
            if (File.Exists(Path.Combine(dir, "install-info.ini")))
            {
                InstallInfo previous = InstallInfo.Load(dir);
                options.RuntimeDir = previous.RuntimeDir;
                options.TaskName = previous.TaskName;
                options.UiTaskName = previous.UiTaskName;
                options.Port = previous.Port;
            }
            installing = true;
            logBox.Clear();
            progress.Value = 8;
            ShowPage(4);
            string error = null;
            progressStatus.Text = "Устанавливаю…";
            Action<string> progressLog = delegate(string message) { AppendLog(message); };
            await Task.Run(delegate
            {
                try
                {
                    SetupCore.Install(options, progressLog);
                }
                catch (Exception ex)
                {
                    error = ex.Message;
                }
            });
            installing = false;
            if (error != null)
            {
                AppendLog("Ошибка: " + error);
                MessageBox.Show(this, error, "Не удалось установить GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Error);
                ShowPage(3);
                return;
            }
            progress.Value = 100;
            finishText.Text = "GPU Guard установлен в:\r\n" + dir + "\r\n\r\nАрбитр запущен. Окно можно открыть из меню «Пуск» или с рабочего стола.\r\n\r\nУдалить программу можно в «Параметрах Windows → Приложения → Установленные приложения».";
            ShowPage(5);
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (installing)
            {
                e.Cancel = true;
                return;
            }
            base.OnFormClosing(e);
        }
    }

    public class UninstallForm : Form
    {
        static readonly Color BG = Color.FromArgb(11, 18, 32);
        static readonly Color CARD = Color.FromArgb(17, 28, 46);
        static readonly Color CARD_ALT = Color.FromArgb(22, 35, 56);
        static readonly Color BORDER = Color.FromArgb(34, 49, 74);
        static readonly Color TEXT = Color.FromArgb(241, 245, 249);
        static readonly Color MUTED = Color.FromArgb(148, 163, 184);
        static readonly Color SUBTLE = Color.FromArgb(100, 116, 139);
        static readonly Color DANGER = Color.FromArgb(185, 28, 28);
        static readonly Color DANGER_HOVER = Color.FromArgb(220, 38, 38);
        static readonly Color ERROR_TEXT = Color.FromArgb(248, 113, 113);

        readonly InstallInfo info;
        CheckBox chkData;
        Button cancelButton;
        Button removeButton;
        Label statusLabel;
        bool uninstalling;

        public UninstallForm()
        {
            string installDir = SetupCore.NormalizeDir(AppDomain.CurrentDomain.BaseDirectory);
            info = InstallInfo.Load(installDir);
            info.InstallDir = installDir;
            Text = "Удаление GPU Guard " + info.Version;
            ClientSize = new Size(640, 480);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            MaximizeBox = false;
            MinimizeBox = false;
            BackColor = BG;
            ForeColor = TEXT;
            Font = new Font("Segoe UI", 9.5F);
            AutoScaleMode = AutoScaleMode.Font;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            Label brand = new Label();
            brand.Text = "GPU Guard";
            brand.Font = new Font("Segoe UI", 18F, FontStyle.Bold);
            brand.ForeColor = TEXT;
            brand.AutoSize = true;
            brand.Location = new Point(26, 18);
            Controls.Add(brand);
            Label sub = new Label();
            sub.Text = "Удаление программы  ·  версия " + info.Version;
            sub.ForeColor = MUTED;
            sub.AutoSize = true;
            sub.Location = new Point(28, 52);
            Controls.Add(sub);

            Panel card = new Panel();
            card.BackColor = CARD;
            card.Location = new Point(24, 86);
            card.Size = new Size(592, 306);
            card.Paint += delegate(object sender, PaintEventArgs e)
            {
                using (Pen pen = new Pen(BORDER)) e.Graphics.DrawRectangle(pen, 0, 0, card.Width - 1, card.Height - 1);
            };
            Controls.Add(card);

            AddLabel(card, "Удалить GPU Guard?", 16F, true, TEXT, 24, 20, 544, 34);
            AddLabel(card, "Фоновые задачи, ярлыки и запись в «Установленных приложениях» будут удалены. Это действие нельзя отменить.", 9.5F, false, MUTED, 24, 58, 544, 42);
            Label details = AddLabel(card,
                "Задачи Windows:\r\n    " + info.TaskName + "  и  " + info.UiTaskName + "\r\nПапка программы:\r\n    " + installDir,
                9.5F, false, TEXT, 24, 104, 544, 86);
            details.AutoEllipsis = true;

            chkData = new CheckBox();
            chkData.Text = "Удалить также настройки и журналы";
            chkData.Checked = true;
            chkData.AutoSize = true;
            chkData.ForeColor = TEXT;
            chkData.BackColor = CARD;
            chkData.Location = new Point(22, 202);
            card.Controls.Add(chkData);
            Label runtimeLabel = AddLabel(card, "Настройки и журналы: " + info.RuntimeDir, 8.5F, false, SUBTLE, 44, 232, 520, 24);
            runtimeLabel.AutoEllipsis = true;
            statusLabel = AddLabel(card, "Готово к удалению.", 9F, false, SUBTLE, 24, 270, 544, 22);

            cancelButton = MakeButton("Отмена", false);
            cancelButton.Location = new Point(24, 416);
            cancelButton.Size = new Size(112, 40);
            cancelButton.Click += delegate { Close(); };
            Controls.Add(cancelButton);
            CancelButton = cancelButton;
            removeButton = MakeButton("Удалить", true);
            removeButton.Location = new Point(432, 416);
            removeButton.Size = new Size(184, 40);
            removeButton.Click += async delegate { await RemoveAsync(); };
            Controls.Add(removeButton);
        }

        Label AddLabel(Control parent, string text, float size, bool bold, Color color, int x, int y, int width, int height)
        {
            Label label = new Label();
            label.Text = text;
            label.Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular);
            label.ForeColor = color;
            label.BackColor = CARD;
            label.AutoSize = false;
            label.Location = new Point(x, y);
            label.Size = new Size(width, height);
            label.TextAlign = ContentAlignment.TopLeft;
            parent.Controls.Add(label);
            return label;
        }

        Button MakeButton(string text, bool danger)
        {
            Button button = new Button();
            button.Text = text;
            button.FlatStyle = FlatStyle.Flat;
            button.FlatAppearance.BorderSize = danger ? 0 : 1;
            button.FlatAppearance.BorderColor = BORDER;
            button.BackColor = danger ? DANGER : CARD_ALT;
            button.ForeColor = danger ? Color.White : TEXT;
            button.Font = new Font("Segoe UI", 9.5F, danger ? FontStyle.Bold : FontStyle.Regular);
            button.Cursor = Cursors.Hand;
            button.UseVisualStyleBackColor = false;
            button.FlatAppearance.MouseOverBackColor = danger ? DANGER_HOVER : BORDER;
            return button;
        }

        async Task RemoveAsync()
        {
            if (uninstalling) return;
            uninstalling = true;
            removeButton.Enabled = false;
            cancelButton.Enabled = false;
            chkData.Enabled = false;
            Cursor = Cursors.WaitCursor;
            statusLabel.ForeColor = MUTED;
            statusLabel.Text = "Удаляю GPU Guard…";
            bool removeData = chkData.Checked;
            string error = null;
            await Task.Run(delegate
            {
                try { SetupCore.Uninstall(info, removeData, delegate(string ignored) { }); }
                catch (Exception ex) { error = ex.Message; }
            });
            Cursor = Cursors.Default;
            if (error != null)
            {
                uninstalling = false;
                statusLabel.ForeColor = ERROR_TEXT;
                statusLabel.Text = "Удаление не завершено.";
                removeButton.Enabled = true;
                cancelButton.Enabled = true;
                chkData.Enabled = true;
                MessageBox.Show(this, "Не удалось полностью удалить GPU Guard:\n\n" + error + "\n\nМожно повторить попытку.", "Удаление GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
            statusLabel.Text = "Готово.";
            string resultText = "GPU Guard удалён.\n\nЗадачи Windows, ярлыки и запись в «Установленных приложениях» удалены.";
            if (removeData) resultText += "\n\nНастройки и журналы будут очищены после закрытия этого окна.";
            else resultText += "\n\nНастройки и журналы сохранены:\n" + info.RuntimeDir;
            MessageBox.Show(this, resultText, "Удаление GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Information);
            bool scheduled = SetupCore.ScheduleDirectoryCleanup(info, removeData);
            uninstalling = false;
            if (!scheduled)
            {
                MessageBox.Show(this, "Не удалось запустить очистку папки программы. Удалите её вручную:\n\n" + info.InstallDir, "Удаление GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
            Close();
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (uninstalling)
            {
                e.Cancel = true;
                return;
            }
            base.OnFormClosing(e);
        }
    }

    static class Program
    {
        static bool HasArg(string[] args, string name)
        {
            foreach (string arg in args) if (string.Equals(arg, name, StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        static string ArgValue(string[] args, string name, string fallback)
        {
            string prefix = name + "=";
            foreach (string arg in args)
            {
                if (arg.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) return arg.Substring(prefix.Length);
            }
            return fallback;
        }

        [STAThread]
        static int Main(string[] args)
        {
            if (HasArg(args, "/uninstall") || HasArg(args, "--uninstall"))
            {
                bool quiet = HasArg(args, "/quiet") || HasArg(args, "--quiet") || HasArg(args, "/q") ||
                    HasArg(args, "/silent") || HasArg(args, "--silent");
                string baseDir = SetupCore.NormalizeDir(AppDomain.CurrentDomain.BaseDirectory);
                if (quiet) return RunSilentUninstall(args, baseDir);
                if (!SetupCore.IsInstalledAt(baseDir))
                {
                    MessageBox.Show("GPU Guard не найден в этой папке.\n\nЗапустите GPUGuard-Uninstall.exe из папки установки или удалите GPU Guard через «Установленные приложения» в параметрах Windows.", "Удаление GPU Guard", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    return 2;
                }
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new UninstallForm());
                return 0;
            }
            if (HasArg(args, "/silent") || HasArg(args, "--silent"))
                return RunSilent(args);
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new SetupForm());
            return 0;
        }

        static int RunSilentUninstall(string[] args, string baseDir)
        {
            string logPath = ArgValue(args, "/log", Path.Combine(Path.GetTempPath(), "GPUGuard-Uninstall.log"));
            Action<string> log = delegate(string message)
            {
                try { File.AppendAllText(logPath, DateTime.Now.ToString("o") + " " + message + Environment.NewLine, Encoding.UTF8); } catch { }
            };
            try
            {
                if (!SetupCore.IsInstalledAt(baseDir))
                    throw new Exception("GPU Guard не найден в папке " + baseDir + ". Запустите удаление из «Установленных приложений».");
                InstallInfo info = InstallInfo.Load(baseDir);
                info.InstallDir = baseDir;
                bool removeData = !(HasArg(args, "/keepdata") || HasArg(args, "--keepdata"));
                log("Starting silent uninstall. removeData=" + (removeData ? "true" : "false") + ".");
                SetupCore.Uninstall(info, removeData, log);
                if (!SetupCore.ScheduleDirectoryCleanup(info, removeData))
                    throw new Exception("Не удалось запустить очистку папки программы. Удалите её вручную: " + info.InstallDir);
                log("Directory cleanup scheduled. Silent uninstall finished.");
                return 0;
            }
            catch (Exception ex)
            {
                log("ERROR: " + ex.Message);
                return 1;
            }
        }

        static int RunSilent(string[] args)
        {
            string logPath = ArgValue(args, "/log", Path.Combine(Path.GetTempPath(), "GPUGuard-Setup.log"));
            Action<string> log = delegate(string message)
            {
                try { File.AppendAllText(logPath, DateTime.Now.ToString("o") + " " + message + Environment.NewLine, Encoding.UTF8); } catch { }
            };
            try
            {
                string pythonExe = ArgValue(args, "/python", "");
                PythonInfo python = null;
                if (pythonExe.Length > 0) python = SetupCore.ProbePython(pythonExe);
                if (python == null)
                {
                    List<PythonInfo> candidates = SetupCore.FindPythonCandidates();
                    if (candidates.Count > 0) python = candidates[0];
                }
                if (python == null) throw new Exception("Подходящий Python не найден.");
                string git = ArgValue(args, "/git", "");
                if (git.Length == 0) git = SetupCore.FindGit();
                if (string.IsNullOrEmpty(git)) throw new Exception("Git не найден.");
                string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                InstallOptions options = new InstallOptions();
                options.PythonExe = python.Exe;
                options.PythonwExe = python.Pythonw;
                options.GitExe = git;
                string installDir = ArgValue(args, "/dir", Path.Combine(local, @"Programs\GPU Guard"));
                InstallInfo existing = null;
                string infoPath = Path.Combine(SetupCore.NormalizeDir(installDir), "install-info.ini");
                if (File.Exists(infoPath)) existing = InstallInfo.Load(installDir);
                options.InstallDir = installDir;
                options.RuntimeDir = ArgValue(args, "/runtime", existing != null ? existing.RuntimeDir : Path.Combine(local, "GpuGuard"));
                options.TaskName = ArgValue(args, "/task", existing != null ? existing.TaskName : "GpuGuard-Arbiter");
                options.UiTaskName = ArgValue(args, "/uitask", existing != null ? existing.UiTaskName : "GpuGuard-UI");
                int defaultPort = existing != null ? existing.Port : 49317;
                int port;
                if (!int.TryParse(ArgValue(args, "/port", defaultPort.ToString()), out port)) port = defaultPort;
                options.Port = port;
                options.InstallUi = !HasArg(args, "/noui");
                options.StartMenuShortcut = !HasArg(args, "/noshortcut");
                options.DesktopShortcut = !HasArg(args, "/nodesktop") && !HasArg(args, "/noshortcut");
                options.LaunchUi = HasArg(args, "/launch") || (!HasArg(args, "/nolaunch") && !HasArg(args, "/silent"));
                log("Starting silent installation.");
                SetupCore.Install(options, log);
                log("Silent installation finished.");
                return 0;
            }
            catch (Exception ex)
            {
                log("ERROR: " + ex.Message);
                return 1;
            }
        }
    }
}
