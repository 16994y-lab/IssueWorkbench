using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class Launcher
{
    [STAThread]
    private static int Main(string[] args)
    {
        bool check = args.Length == 1 && args[0] == "--check";
        try
        {
            string folder = AppDomain.CurrentDomain.BaseDirectory;
            string runtime = Path.Combine(folder, "runtime");
            string entry = Path.Combine(folder, "app", "main.pyw");
            string python = Path.Combine(runtime, "pythonw.exe");
            if (!File.Exists(python) || !File.Exists(entry))
            {
                throw new FileNotFoundException("请先完整解压问题收集台，保留 app 和 runtime 两个目录。");
            }

            var start = new ProcessStartInfo
            {
                FileName = python,
                Arguments = "-s -B \"" + entry + "\"" + (check ? " --check" : ""),
                WorkingDirectory = Path.GetDirectoryName(entry),
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            start.EnvironmentVariables["PYTHONHOME"] = runtime;
            start.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
            start.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"] = "1";
            start.EnvironmentVariables["TCL_LIBRARY"] = Path.Combine(runtime, "tcl", "tcl8.6");
            start.EnvironmentVariables["TK_LIBRARY"] = Path.Combine(runtime, "tcl", "tk8.6");
            start.EnvironmentVariables.Remove("PYTHONPATH");
            using (Process child = Process.Start(start))
            {
                if (check)
                {
                    if (child == null || !child.WaitForExit(15000)) return 2;
                    return child.ExitCode;
                }
                if (child == null || (child.WaitForExit(450) && child.ExitCode != 0))
                {
                    throw new InvalidOperationException("桌面程序启动失败。请重新完整解压试用包。");
                }
            }
            return 0;
        }
        catch (Exception error)
        {
            if (check) return 3;
            MessageBox.Show(error.Message, "问题收集台", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
