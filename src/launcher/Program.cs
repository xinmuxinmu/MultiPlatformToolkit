using System;
using System.Diagnostics;
using System.IO;
using System.Collections.Generic;
using System.Text;
using System.Windows.Forms;

internal static class Program
{
    private const string ConfiguredRoot = @"__PROJECT_ROOT__";
    private static readonly object LogLock = new object();

    [STAThread]
    private static int Main(string[] arguments)
    {
        string localRoot = AppDomain.CurrentDomain.BaseDirectory;
        string root = File.Exists(Path.Combine(localRoot, "src", "bootstrap.py"))
            ? localRoot : ConfiguredRoot;
        string logPath = null;
        try
        {
            string bootstrap = Path.Combine(root, "src", "bootstrap.py");
            if (!File.Exists(bootstrap))
                throw new FileNotFoundException("找不到程序目录中的 src/bootstrap.py，请重新生成桌面启动器。");
            string data = Environment.GetEnvironmentVariable("APP_DATA_DIR");
            string logDirectory = Path.Combine(Path.GetFullPath(
                Path.Combine(root, String.IsNullOrWhiteSpace(data) ? "data" : data)), "logs");
            Directory.CreateDirectory(logDirectory);
            logPath = Path.Combine(logDirectory, "launcher.log");
            using (StreamWriter log = new StreamWriter(new FileStream(
                logPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite), new UTF8Encoding(false)))
            {
                log.AutoFlush = true;
                log.WriteLine("\n===== " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " launcher =====");
                string[] candidates = { Path.Combine(root, ".venv", "Scripts", "python.exe"),
                                        "py.exe", "python.exe" };
                foreach (string python in candidates)
                {
                    if (Path.IsPathRooted(python) && !File.Exists(python)) continue;
                    string prefix = python == "py.exe" ? "-3 " : "";
                    if (!InterpreterUsable(python, prefix, root, log)) continue;
                    List<string> values = new List<string> { "-X", "utf8", bootstrap };
                    values.AddRange(arguments);
                    List<string> quoted = values.ConvertAll(QuoteArgument);
                    ProcessStartInfo start = HiddenStart(python, prefix + String.Join(" ", quoted.ToArray()), root);
                    using (Process process = new Process())
                    {
                        process.StartInfo = start;
                        process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e) { LogLine(log, e.Data); };
                        process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e) { LogLine(log, e.Data); };
                        process.Start();
                        process.StandardInput.Close();
                        process.BeginOutputReadLine();
                        process.BeginErrorReadLine();
                        process.WaitForExit();
                        int code = process.ExitCode;
                        log.WriteLine("Bootstrap exit code: " + code);
                        if (code != 0) ShowError("程序启动未完成（退出码 " + code + "）。", logPath);
                        return code;
                    }
                }
                throw new InvalidOperationException("未找到可用的 Python 3.10 或更新版本。请安装完整 Python 后重试。");
            }
        }
        catch (Exception ex)
        {
            try { if (logPath != null) File.AppendAllText(logPath, ex.ToString() + Environment.NewLine); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            ShowError(ex.Message, logPath);
            return 1;
        }
    }

    private static ProcessStartInfo HiddenStart(string executable, string arguments, string root)
    {
        ProcessStartInfo start = new ProcessStartInfo
        {
            FileName = executable, Arguments = arguments, WorkingDirectory = root,
            UseShellExecute = false, CreateNoWindow = true, WindowStyle = ProcessWindowStyle.Hidden,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
        start.EnvironmentVariables["PYTHONUTF8"] = "1";
        start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        start.EnvironmentVariables["APP_LAUNCHER_HIDDEN"] = "1";
        return start;
    }

    private static bool InterpreterUsable(string python, string prefix, string root, StreamWriter log)
    {
        try
        {
            using (Process process = Process.Start(HiddenStart(python, prefix +
                "-c " + QuoteArgument("import sys;sys.exit(0 if sys.version_info >= (3,10) else 1)"), root)))
            {
                process.StandardInput.Close();
                // Drain both pipes even for a broken interpreter that emits a long diagnostic.
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                if (!process.WaitForExit(15000))
                {
                    process.Kill();
                    process.WaitForExit();
                    log.WriteLine("Interpreter probe timed out.");
                    return false;
                }
                process.WaitForExit();
                return process.ExitCode == 0;
            }
        }
        catch (Exception ex)
        {
            log.WriteLine("Interpreter probe failed: " + ex.Message);
            return false;
        }
    }

    private static void LogLine(StreamWriter log, string line)
    {
        if (line == null) return;
        lock (LogLock) { log.WriteLine(line); }
    }

    private static string QuoteArgument(string value)
    {
        StringBuilder quoted = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in value)
        {
            if (character == '\\') { slashes++; continue; }
            quoted.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
            quoted.Append(character);
            slashes = 0;
        }
        quoted.Append('\\', slashes * 2);
        return quoted.Append('"').ToString();
    }

    private static void ShowError(string message, string logPath)
    {
        MessageBox.Show(message + (logPath == null ? "" : "\n\n诊断日志：" + logPath) +
            "\n也可在项目目录运行 启动.bat --verbose 查看详细错误。",
            "MultiPlatformToolkit", MessageBoxButtons.OK, MessageBoxIcon.Error);
    }
}
