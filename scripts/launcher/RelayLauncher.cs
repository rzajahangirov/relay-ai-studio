using System;
using System.Diagnostics;
using System.IO;
using System.Text;

internal static class RelayLauncher
{
    private static string Quote(string text)
    {
        var value = new StringBuilder("\"");
        int slashes = 0;
        foreach (char character in text)
        {
            if (character == '\\')
            {
                slashes++;
                continue;
            }
            value.Append('\\', character == '"' ? slashes * 2 + 1 : slashes);
            value.Append(character);
            slashes = 0;
        }
        value.Append('\\', slashes * 2).Append('"');
        return value.ToString();
    }

    private static int Main(string[] args)
    {
        if (!String.IsNullOrEmpty(Environment.GetEnvironmentVariable("RELAY_AI_CHILD")) ||
            !String.IsNullOrEmpty(Environment.GetEnvironmentVariable("RZA_AI_CHILD")))
        {
            Console.Error.WriteLine("Nested Relay AI Studio workers are disabled.");
            return 2;
        }
        try
        {
            string root = Directory.GetParent(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\')).FullName;
            string srcRoot = Directory.Exists(Path.Combine(root, "src")) ? Path.Combine(root, "src") : root;
            string python = File.ReadAllText(Path.Combine(root, "python-path.txt")).Trim();
            var arguments = new StringBuilder("-I -B -c ").Append(Quote(
                "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('relay_ai_studio',run_name='__main__')"
            )).Append(' ').Append(Quote(srcRoot));
            foreach (string arg in args)
                arguments.Append(' ').Append(Quote(arg));
            var info = new ProcessStartInfo(python, arguments.ToString());
            info.UseShellExecute = false;
            info.WorkingDirectory = Environment.CurrentDirectory;
            info.EnvironmentVariables["RELAY_AI_HOME"] = root;
            Console.CancelKeyPress += delegate(object sender, ConsoleCancelEventArgs e) { e.Cancel = true; };
            using (Process process = Process.Start(info))
            {
                process.WaitForExit();
                return process.ExitCode;
            }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("Relay AI Studio launcher: " + error.Message);
            return 2;
        }
    }
}
