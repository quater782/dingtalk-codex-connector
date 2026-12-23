using System;
using System.IO;
using System.Drawing;
using System.Diagnostics;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using System.Collections.Generic;

// Small native Windows popup. No installation, registry change or admin rights.
// Payload is a JSON file, never executable command text.
class TwinNotice : Form {
    readonly string receipt;
    readonly string details;
    readonly Timer timer = new Timer();
    readonly DateTime deadline;
    bool acknowledged;
    protected override bool ShowWithoutActivation { get { return true; } }
    protected override CreateParams CreateParams {
        get { var cp = base.CreateParams; cp.ExStyle |= 0x08000000; return cp; }
    }
    static string Value(Dictionary<string,object> d, string k, string fallback) {
        return d.ContainsKey(k) ? Convert.ToString(d[k]) : fallback;
    }
    void Record(string state) {
        if (String.IsNullOrEmpty(receipt)) return;
        File.AppendAllText(receipt, new JavaScriptSerializer().Serialize(new {
            state = state, time = DateTimeOffset.Now.ToString("o"), pid = Process.GetCurrentProcess().Id
        }) + Environment.NewLine, new System.Text.UTF8Encoding(false));
    }
    TwinNotice(Dictionary<string,object> data) {
        receipt = Value(data, "receipt", "");
        details = Value(data, "details_path", "");
        int seconds;
        if (!Int32.TryParse(Value(data,"seconds","45"),out seconds)) seconds=45;
        deadline = DateTime.Now.AddSeconds(Math.Max(5,Math.Min(seconds,120)));
        Text = "本人分身 · 桌面提醒";
        ClientSize = new Size(480,252);
        AutoScaleMode = AutoScaleMode.Dpi;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false; MinimizeBox = false;
        ShowInTaskbar = true; TopMost = true;
        StartPosition = FormStartPosition.Manual;
        BackColor = Color.FromArgb(245,248,250);
        Font = new Font("Microsoft YaHei UI",10);
        Icon = SystemIcons.Information;
        var area = Screen.PrimaryScreen.WorkingArea;
        Location = new Point(area.Right-Width-22,area.Bottom-Height-22);
        var band = new Panel { BackColor=Color.FromArgb(19,96,85), Dock=DockStyle.Top, Height=7 };
        Controls.Add(band);
        var title = new Label { Text=Value(data,"title","需要你处理"), Left=22, Top=24,
            Width=436, Height=31, Font=new Font(Font.FontFamily,13,FontStyle.Bold),
            ForeColor=Color.FromArgb(24,48,55), AutoEllipsis=true };
        Controls.Add(title);
        var body = new Label { Text=Value(data,"body","请查看处理记录。"), Left=22, Top=65,
            Width=432, Height=105, ForeColor=Color.FromArgb(55,70,78), AutoEllipsis=true };
        Controls.Add(body);
        var open = new Button { Text="查看详情", Left=22,Top=188,Width=130,Height=36,
            FlatStyle=FlatStyle.Flat,BackColor=Color.FromArgb(19,96,85),ForeColor=Color.White };
        open.Enabled = File.Exists(details);
        open.Click += delegate {
            // Only a trusted local report path supplied by the supervisor can be opened.
            if (File.Exists(details)) Process.Start(new ProcessStartInfo(details) { UseShellExecute=true });
            acknowledged=true; Record("opened"); Close();
        };
        Controls.Add(open);
        var later = new Button { Text="稍后处理",Left=166,Top=188,Width=115,Height=36,FlatStyle=FlatStyle.Flat };
        later.Click += delegate { acknowledged=true; Record("dismissed"); Close(); };
        Controls.Add(later);
        var hint = new Label { Text="记录会保留",Left=336,Top=196,Width=105,Height=24,ForeColor=Color.Gray };
        Controls.Add(hint);
        Shown += delegate { Record("shown"); System.Media.SystemSounds.Asterisk.Play(); };
        timer.Interval=250;
        timer.Tick += delegate { if(DateTime.Now>=deadline){ Record("expired"); acknowledged=true; Close(); } };
        timer.Start();
        FormClosed += delegate { timer.Stop(); if(!acknowledged)Record("closed"); };
    }
    [STAThread] static int Main(string[] args) {
        try {
            if(args.Length!=1) return 2;
            var data = new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText(args[0]));
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new TwinNotice(data));
            return 0;
        } catch(Exception ex) { Console.Error.WriteLine(ex.Message); return 1; }
    }
}
