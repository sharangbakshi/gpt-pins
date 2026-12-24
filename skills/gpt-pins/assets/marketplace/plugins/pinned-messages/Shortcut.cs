// Windows PowerShell 5.1 compiles this source with the .NET Framework C# compiler.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Windows.Automation;
using System.Windows.Forms;

public sealed class PinSource
{
    public string thread, turn, id, revision, title, project, sender, excerpt;
    public long? time, pinned;
    public PinArguments Reference()
    {
        return new PinArguments { thread = thread, turn = turn, id = id, revision = revision };
    }
}

public sealed class PinReply
{
    public string status;
    public PinSource[] messages;
    public long? pinned;
    public bool partial;
    public string store;
}

[DataContract]
public sealed class PinArguments
{
    [DataMember(EmitDefaultValue = false)] public string thread, turn, id, revision, selection;
}

public sealed class PinRequest
{
    public string jsonrpc = "2.0", method = "tools/call";
    public int id = 1;
    public Parameters @params;
    public sealed class Parameters { public string name; public PinArguments arguments; public Metadata _meta; }
    public sealed class Metadata { public string expectedStore; }

    public static PinRequest Match(string phrase)
    {
        return new PinRequest { @params = new Parameters {
            name = "pins_match", arguments = new PinArguments { selection = phrase } } };
    }

    public static PinRequest Save(PinReply result, int index)
    {
        if (result.status != "ok" || String.IsNullOrEmpty(result.store) || result.messages[index].pinned.HasValue)
            throw new InvalidOperationException();
        return new PinRequest { @params = new Parameters {
            name = "pins_save", arguments = result.messages[index].Reference(),
            _meta = new Metadata { expectedStore = result.store } } };
    }

    public sealed class Packet { public Result result; }
    public sealed class Result { public Meta _meta; }
    public sealed class Meta { public PinReply pins; }

    public byte[] Payload()
    {
        using (var stream = new MemoryStream()) {
            new DataContractJsonSerializer(typeof(PinRequest)).WriteObject(stream, this);
            stream.WriteByte(10);
            return stream.ToArray();
        }
    }

    public static PinReply Read(string output)
    {
        using (var stream = new MemoryStream(Encoding.UTF8.GetBytes(output))) {
            var packet = (Packet)new DataContractJsonSerializer(typeof(Packet)).ReadObject(stream);
            return packet.result._meta.pins;
        }
    }

    public static bool ValidPhrase(string value)
    {
        int count = 0;
        for (int i = 0; i < value.Length; ++i) {
            if (char.IsSurrogatePair(value, i)) ++i;
            else if (char.IsSurrogate(value[i]) || value[i] == '\0') return false;
            ++count;
        }
        return count >= 6 && count <= 8192;
    }

    public PinReply Call()
    {
        // As on Mac, only the local plugin may resolve or save a message.
        // The selection travels over stdin, never an argument or a file.
        var start = new ProcessStartInfo {
            FileName = Environment.GetEnvironmentVariable("GPT_PINS_PYTHON"),
            WorkingDirectory = Environment.GetEnvironmentVariable("GPT_PINS_PLUGIN"),
            Arguments = "-I -B -X utf8 ./server.py", UseShellExecute = false,
            CreateNoWindow = true, RedirectStandardInput = true,
            RedirectStandardOutput = true, StandardOutputEncoding = Encoding.UTF8
        };
        using (var process = Process.Start(start)) {
            var output = process.StandardOutput.ReadToEndAsync();
            var input = Payload();
            process.StandardInput.BaseStream.Write(input, 0, input.Length);
            process.StandardInput.BaseStream.Close();
            if (!process.WaitForExit(45000)) {
                process.Kill();
                throw new TimeoutException();
            }
            if (process.ExitCode != 0 || !output.Wait(2000)) throw new IOException();
            return Read(output.Result);
        }
    }
}

public sealed class PinsShortcut : Control
{
    const int HotkeyId = 0x4750, HotkeyMessage = 0x0312;
    const uint ForegroundEvent = 3, ControlShiftNoRepeat = 0x4006;
    const string Ready = @"Local\GptPinsShortcutRunning", Conflict = @"Local\GptPinsShortcutBusy";
    delegate void WinEvent(IntPtr hook, uint ev, IntPtr window, int obj, int child, uint thread, uint tick);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll")] static extern bool RegisterHotKey(IntPtr window, int id, uint mods, uint key);
    [DllImport("user32.dll")] static extern bool UnregisterHotKey(IntPtr window, int id);
    [DllImport("user32.dll")] static extern IntPtr SetWinEventHook(uint first, uint last, IntPtr module,
        WinEvent callback, uint pid, uint tid, uint flags);
    [DllImport("user32.dll")] static extern bool UnhookWinEvent(IntPtr hook);
    [DllImport("kernel32.dll")] static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr process);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    static extern int GetPackageFamilyName(IntPtr process, ref uint length, StringBuilder family);

    string family;
    bool registered, busy;
    EventWaitHandle conflict;

    public static string Status()
    {
        EventWaitHandle handle;
        if (EventWaitHandle.TryOpenExisting(Conflict, out handle))
            using (handle) if (handle.WaitOne(0)) return "Shortcut unavailable. Check for a conflicting hotkey.";
        if (EventWaitHandle.TryOpenExisting(Ready, out handle))
            using (handle) return "Helper running. Try the shortcut in Desktop.";
        return "Helper inactive. Reopen Pinned Messages in Desktop to start it.";
    }

    bool IsDesktop(IntPtr window)
    {
        if (window == IntPtr.Zero || window != GetForegroundWindow()) return false;
        uint pid;
        GetWindowThreadProcessId(window, out pid);
        var process = OpenProcess(0x1000, false, pid); // PROCESS_QUERY_LIMITED_INFORMATION
        if (process == IntPtr.Zero) return false;
        try {
            uint size = 256;
            var found = new StringBuilder((int)size);
            return GetPackageFamilyName(process, ref size, found) == 0 &&
                String.Equals(family, found.ToString(), StringComparison.OrdinalIgnoreCase) &&
                window == GetForegroundWindow();
        } finally { CloseHandle(process); }
    }

    void RefreshKey()
    {
        bool wanted = !busy && IsDesktop(GetForegroundWindow());
        if (!wanted && registered) {
            UnregisterHotKey(Handle, HotkeyId);
            registered = false;
        } else if (wanted && !registered) {
            registered = RegisterHotKey(Handle, HotkeyId, ControlShiftNoRepeat, (uint)Keys.K);
            if (registered) conflict.Reset();
            else conflict.Set();
        }
    }

    static string Selection(IntPtr window)
    {
        // Only inspect the focused element and its ancestors in the original
        // window. Never synthesize Copy or inspect the clipboard.
        var root = AutomationElement.FromHandle(window);
        var element = AutomationElement.FocusedElement;
        TextPattern selection = null;
        for (int n = 0; element != null && n < 64; ++n) {
            if (window != GetForegroundWindow() || element.Current.IsPassword) return null;
            object pattern;
            if (selection == null && element.TryGetCurrentPattern(TextPattern.Pattern, out pattern))
                selection = (TextPattern)pattern;
            if (Automation.Compare(element, root)) {
                if (selection == null || window != GetForegroundWindow()) return null;
                var ranges = selection.GetSelection();
                return ranges.Length == 1 ? ranges[0].GetText(16385) : null;
            }
            element = TreeWalker.RawViewWalker.GetParent(element);
        }
        return null;
    }

    protected override void WndProc(ref Message message)
    {
        if (message.Msg == HotkeyMessage && message.WParam.ToInt32() == HotkeyId) {
            var window = GetForegroundWindow();
            if (registered && !busy && IsDesktop(window)) Pick(window);
            return;
        }
        base.WndProc(ref message);
    }

    async void Pick(IntPtr window)
    {
        busy = true;
        RefreshKey();
        try {
            string text = null;
            try {
                var read = Task.Run(() => Selection(window));
                if (await Task.WhenAny(read, Task.Delay(2000)) == read) text = await read;
            } catch (Exception) { /* Accessibility can be unavailable. Offer manual paste. */ }
            if (!IsDesktop(window)) return;
            using (var dialog = new PinDialog(text)) dialog.ShowDialog();
        } finally {
            busy = false;
            if (!IsDisposed) RefreshKey();
        }
    }

    static bool StillInstalled()
    {
        var path = Path.Combine(Environment.GetEnvironmentVariable("GPT_PINS_PLUGIN"), ".mcp.json");
        try {
            using (var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            using (var reader = new StreamReader(stream))
                return reader.ReadToEnd().Contains("\"--shortcut\"");
        } catch (IOException) { return false; }
          catch (UnauthorizedAccessException) { return false; }
    }

    public static void Run(string packageFamily, int parentId)
    {
        Application.EnableVisualStyles();
        using (var parent = Process.GetProcessById(parentId))
        using (var listener = new PinsShortcut { family = packageFamily })
        using (var timer = new System.Windows.Forms.Timer { Interval = 1000 })
        using (var conflict = new EventWaitHandle(false, EventResetMode.ManualReset, Conflict))
        using (var running = new EventWaitHandle(true, EventResetMode.ManualReset, Ready)) {
            listener.conflict = conflict;
            var handle = listener.Handle;
            WinEvent changed = delegate { listener.RefreshKey(); };
            var hook = SetWinEventHook(ForegroundEvent, ForegroundEvent, IntPtr.Zero, changed, 0, 0, 0);
            if (hook == IntPtr.Zero) throw new InvalidOperationException();
            try {
                timer.Tick += delegate {
                    if (parent.HasExited || !StillInstalled()) Application.Exit();
                    else listener.RefreshKey();
                };
                timer.Start();
                listener.RefreshKey();
                Application.Run();
            } finally {
                if (listener.registered) UnregisterHotKey(handle, HotkeyId);
                UnhookWinEvent(hook);
                GC.KeepAlive(changed);
            }
        }
    }
}

sealed class PinDialog : Form
{
    readonly Label heading = new Label { AutoSize = true, Font = new Font("Segoe UI", 14, FontStyle.Bold) };
    readonly Label hint = new Label { AutoSize = true, MaximumSize = new Size(480, 0) };
    readonly ComboBox source = new ComboBox { Dock = DockStyle.Fill, DropDownStyle = ComboBoxStyle.DropDownList };
    readonly Label sent = new Label { AutoSize = true, ForeColor = SystemColors.GrayText };
    readonly TextBox phrase = new TextBox { Multiline = true, Dock = DockStyle.Fill, ScrollBars = ScrollBars.Vertical };
    readonly Button cancel = new Button { Text = "Cancel", AutoSize = true, DialogResult = DialogResult.Cancel };
    readonly Button primary = new Button { Text = "Find message", AutoSize = true };
    PinReply match;
    PinSource[] rows;
    bool saving;

    public PinDialog(string selection)
    {
        Text = "Pinned Messages";
        Font = SystemFonts.MessageBoxFont;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        AutoScaleDimensions = new SizeF(96, 96);
        ClientSize = new Size(536, 358);
        MinimumSize = Size;
        MaximizeBox = false;
        MinimizeBox = false;
        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(18),
            ColumnCount = 1, RowCount = 6 };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        for (int n = 0; n < 6; ++n)
            layout.RowStyles.Add(new RowStyle(n == 4 ? SizeType.Percent : SizeType.AutoSize, 100));
        var actions = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Fill,
            FlowDirection = FlowDirection.RightToLeft, WrapContents = false };
        actions.Controls.AddRange(new Control[] { primary, cancel });
        layout.Controls.AddRange(new Control[] { heading, hint, source, sent, phrase, actions });
        Controls.Add(layout);
        AcceptButton = primary;
        CancelButton = cancel;
        source.SelectedIndexChanged += delegate { Preview(); };
        primary.Click += async delegate {
            if (rows == null) await Find();
            else await Save();
        };
        FormClosing += delegate(object sender, FormClosingEventArgs e) {
            if (saving && e.CloseReason == CloseReason.UserClosing) e.Cancel = true;
        };
        Manual("Windows couldn't read a selection. Paste a phrase from a saved Codex message with Ctrl+V.");
        Shown += async delegate {
            Activate();
            if (String.IsNullOrWhiteSpace(selection)) { phrase.Focus(); return; }
            phrase.Text = selection.Trim();
            await Find();
        };
    }

    void Manual(string detail)
    {
        rows = null;
        heading.Text = "Find a message";
        hint.Text = detail;
        sent.Visible = source.Visible = phrase.ReadOnly = false;
        primary.Enabled = true;
        primary.Text = "Find message";
        phrase.Focus();
    }

    async Task Find()
    {
        string selection = phrase.Text.Trim();
        if (!PinRequest.ValidPhrase(selection)) {
            Manual("Choose between 6 and 8,192 characters from one saved message.");
            return;
        }
        primary.Enabled = false;
        phrase.ReadOnly = true;
        heading.Text = "Finding the original message...";
        hint.Text = "Searching your local Codex chats.";
        PinReply result = null;
        try { result = await Task.Run(() => PinRequest.Match(selection).Call()); }
        catch (Exception) { }
        if (IsDisposed) return;
        if (result == null || result.status != "ok" || result.messages == null) {
            Manual("Search unavailable. Check sign-in or use Add pin in Pinned Messages.");
            return;
        }
        if (result.messages.Length == 0) {
            Manual("No match. Try a shorter phrase or use Add pin to browse archived chats.");
            return;
        }
        match = result;
        rows = result.messages;
        heading.Text = "Pin the full message?";
        hint.Text = rows.Length > 1 || result.partial
            ? "Check the chat and date. Several messages may contain the same words."
            : "Check the source before saving a copy on this PC.";
        for (int index = 0; index < rows.Length; ++index) {
            var item = rows[index];
            source.Items.Add((index + 1) + ". " + item.sender + "  |  " + item.title +
                (String.IsNullOrEmpty(item.project) ? "" : "  |  " + item.project));
        }
        source.Visible = sent.Visible = true;
        source.SelectedIndex = 0;
        source.Focus();
    }

    void Preview()
    {
        if (rows == null || source.SelectedIndex < 0) return;
        var item = rows[source.SelectedIndex];
        sent.Text = item.time.HasValue && item.time.Value >= 0 && item.time.Value < 253402300799999L
            ? new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddMilliseconds(item.time.Value).ToLocalTime().ToString("g")
            : "";
        phrase.Text = item.excerpt ?? "";
        primary.Text = item.pinned.HasValue ? "Already pinned" : "Pin message";
        primary.Enabled = !item.pinned.HasValue;
    }

    async Task Save()
    {
        if (saving || source.SelectedIndex < 0) return;
        int selected = source.SelectedIndex;
        if (rows[selected].pinned.HasValue) return;
        saving = true;
        cancel.Enabled = primary.Enabled = source.Enabled = false;
        heading.Text = "Pinning message...";
        PinReply result = null;
        try { result = await Task.Run(() => PinRequest.Save(match, selected).Call()); }
        catch (Exception) { }
        if (IsDisposed) return;
        saving = false;
        cancel.Enabled = true;
        cancel.Text = "Close";
        primary.Visible = false;
        bool ok = result != null && result.status == "ok" && result.pinned.HasValue;
        heading.Text = ok ? "Message pinned" : "Couldn't confirm the pin";
        hint.Text = ok ? "Your library will refresh automatically."
            : "Check Pinned Messages before retrying. The source or account may have changed.";
        if (ok) {
            await Task.Delay(1400);
            if (!IsDisposed) Close();
        }
    }
}
