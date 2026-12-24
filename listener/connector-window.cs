// Shared workbench palette and settings components. Compiled with workbench.cs.
static class TwinSettingsUi {
 static ResourceDictionary theme;
 public static void UseTheme(ResourceDictionary resources){theme=resources;}
 public static Brush Ink {get{return (Brush)theme["Ink"];}}
 public static Brush Muted {get{return (Brush)theme["Muted"];}}
 public static Brush Canvas {get{return (Brush)theme["Canvas"];}}
 public static Brush Line {get{return (Brush)theme["Line"];}}
 public static Brush Accent {get{return (Brush)theme["Accent"];}}
 public static string S(Dictionary<string,object> d,string k){return d.ContainsKey(k)&&d[k]!=null?Convert.ToString(d[k]):"";}
 public static TextBlock Text(string text,int size=14){return new TextBlock{Text=text,FontSize=Math.Max(size,14),LineHeight=size>=20?32:22,FontWeight=size>=16?FontWeights.SemiBold:FontWeights.Normal,Foreground=Ink,TextWrapping=TextWrapping.Wrap};}
 public static Button Button(string label,bool primary=false){return new Button{Content=label,Padding=new Thickness(11,5,11,5),Margin=new Thickness(0,0,8,0),Background=primary?Accent:Brushes.White,Foreground=primary?Brushes.White:Ink,BorderBrush=primary?Accent:Line,MinHeight=36};}
 public static Border Card(UIElement content){return new Border{Background=Brushes.White,BorderBrush=Line,BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(8),Padding=new Thickness(16),Margin=new Thickness(0,12,0,0),Child=content};}
 public static void Label(StackPanel p,string text){var t=Text(text,15);t.FontWeight=FontWeights.SemiBold;t.Margin=new Thickness(0,16,0,7);p.Children.Add(t);}
 public static string Python(){string bundled=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),".cache","codex-runtimes","codex-primary-runtime","dependencies","python","python.exe");return File.Exists(bundled)?bundled:"python.exe";}
 public static Window Dialog(string title,Window owner,int width,int height){var dialog=new Window{Title=title,Owner=owner.IsLoaded?owner:null,Icon=owner.Icon,Width=Math.Min(width,SystemParameters.WorkArea.Width),Height=Math.Min(height,SystemParameters.WorkArea.Height),MinWidth=Math.Min(540,SystemParameters.WorkArea.Width),MinHeight=Math.Min(520,SystemParameters.WorkArea.Height),WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=Brushes.White,Foreground=Ink,FontFamily=owner.FontFamily,FontSize=owner.FontSize,Resources=owner.Resources,UseLayoutRounding=true};
  TextOptions.SetTextFormattingMode(dialog,TextOptions.GetTextFormattingMode(owner));
  TextOptions.SetTextRenderingMode(dialog,TextRenderingMode.Grayscale);
  return dialog;
 }
 internal static void Render(Window dialog,string output,string name,int width,int height,FrameworkElement footer=null){
  var body=(FrameworkElement)dialog.Content;dialog.Content=null;
  var content=new Border{Background=dialog.Background,Resources=dialog.Resources,Child=body,UseLayoutRounding=true};
  content.SetValue(System.Windows.Documents.TextElement.FontFamilyProperty,dialog.FontFamily);
  content.SetValue(System.Windows.Documents.TextElement.FontSizeProperty,dialog.FontSize);
  content.SetValue(System.Windows.Documents.TextElement.ForegroundProperty,dialog.Foreground);
  TextOptions.SetTextRenderingMode(content,TextRenderingMode.Grayscale);
  TextOptions.SetTextFormattingMode(content,TextOptions.GetTextFormattingMode(dialog));
  var size=new Size(width,height);
  content.Measure(size);content.Arrange(new Rect(size));content.UpdateLayout();
  if(footer!=null&&(footer.ActualHeight==0||footer.TranslatePoint(new Point(),content).Y+footer.ActualHeight>height))throw new Exception(name+" footer clipped");
  var bitmap=new RenderTargetBitmap(width,height,96,96,PixelFormats.Pbgra32);bitmap.Render(content);
  var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));
  using(var file=File.Create(Path.Combine(output,name+".png")))encoder.Save(file);
  dialog.Close();
 }
 public static Dictionary<string,object> Call(string root,string script,object request,int timeout){
  var json=new JavaScriptSerializer{MaxJsonLength=2000000};
  var info=new ProcessStartInfo(Python(),"-X utf8 \""+Path.Combine(root,script)+"\""){WorkingDirectory=root,UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=System.Text.Encoding.UTF8,StandardErrorEncoding=System.Text.Encoding.UTF8};
  using(var process=new Process{StartInfo=info})using(var outputDone=new ManualResetEventSlim(false))using(var errorDone=new ManualResetEventSlim(false)){
   var output=new System.Text.StringBuilder();
   process.OutputDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data==null)outputDone.Set();else lock(output)output.AppendLine(e.Data);};
   process.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data==null)errorDone.Set();};
   process.Start();process.BeginOutputReadLine();process.BeginErrorReadLine();var bytes=System.Text.Encoding.UTF8.GetBytes(json.Serialize(request));process.StandardInput.BaseStream.Write(bytes,0,bytes.Length);process.StandardInput.Close();
   if(!process.WaitForExit(timeout)){
    try{using(var stop=Process.Start(new ProcessStartInfo("taskkill.exe","/PID "+process.Id+" /T /F"){UseShellExecute=false,CreateNoWindow=true,RedirectStandardOutput=true,RedirectStandardError=true})){stop.WaitForExit(4000);}}catch{try{process.Kill();}catch{}}
    throw new TimeoutException("检查超时，请重试。");
   }
   if(!outputDone.Wait(2000)||!errorDone.Wait(2000))throw new TimeoutException("工具输出超时。");
   string raw;lock(output)raw=output.ToString();
   if(raw.Length==0)throw new Exception("未收到结果，请检查 Python 环境。");
   var result=json.Deserialize<Dictionary<string,object>>(raw);
   if(result==null||!result.ContainsKey("ok")||!Convert.ToBoolean(result["ok"]))throw new Exception(result==null?"未收到结果":S(result,"message"));
   return result;
  }
 }
}

class ConnectorWindow {
 readonly string root;readonly Window owner;readonly bool preview;
 readonly JavaScriptSerializer json=new JavaScriptSerializer{MaxJsonLength=2000000};
 ComboBox messageEffort,taskEffort;
 WrapPanel allowedModels,allowedEfforts;
 string[] efforts;
 static string[] Values(object items){return ((IEnumerable)items).Cast<object>().Select(x=>x.ToString()).ToArray();}
 static string[] Checked(WrapPanel panel){return panel.Children.OfType<CheckBox>().Where(x=>x.IsChecked==true).Select(x=>x.Content.ToString()).ToArray();}
 void Choices(WrapPanel panel,IEnumerable<string> choices,string[] selected,string required){
  panel.Children.Clear();
  foreach(string name in choices.Concat(selected).Distinct()){
   var item=new CheckBox{Content=name,IsChecked=selected.Contains(name)||name==required,IsEnabled=name!=required,Margin=new Thickness(0,5,16,5)};
   panel.Children.Add(item);
  }
 }
 void RefreshChoices(){
  if(loading||efforts==null||provider.SelectedIndex!=0)return;
  string floor=Convert.ToString(taskEffort.SelectedItem);
  var levels=efforts.SkipWhile(x=>x!=floor).ToArray();
  Choices(allowedEfforts,levels,Checked(allowedEfforts).Intersect(levels).ToArray(),floor);
  var names=new List<string>{"latest-sol","latest-astra"};
  if(taskModel.ItemsSource!=null)names.AddRange(Values(taskModel.ItemsSource));
  string current=Convert.ToString(taskModel.SelectedItem);if(current.Length>0)names.Add(current);
  Choices(allowedModels,names,Checked(allowedModels),current);
 }
 void ReadPolicy(Dictionary<string,object> r){
  loading=true;efforts=Values(r["effort_choices"]);
  messageEffort.ItemsSource=taskEffort.ItemsSource=efforts;
  messageEffort.SelectedItem=r["reasoning_effort"];taskEffort.SelectedItem=r["task_reasoning_effort"];
  taskModel.ItemsSource=new[]{"latest-sol","latest-astra"}.Concat(Values(r["task_models"])).Distinct().ToArray();
  taskModel.SelectedItem=r["task_model"];
  Choices(allowedModels,new string[0],Values(r["task_models"]),taskModel.Text);
  Choices(allowedEfforts,new string[0],Values(r["task_efforts"]),taskEffort.Text);
  loading=false;
 }
 Window dialog;ComboBox provider,model,taskModel;TextBox command,seconds;StackPanel taskPanel;Button loadModels;TextBlock hint,cliState,modelState;Button check,save,rescan;
 Dictionary<string,object> profiles,discovery;string version="";bool busy,connected,loading;
 readonly string[] ids={"codex","workbuddy","claudecode"};
 public ConnectorWindow(string root,Window owner,bool preview){this.root=root;this.owner=owner;this.preview=preview;}
 void Enabled(){provider.IsEnabled=!busy;command.IsEnabled=!busy&&provider.SelectedIndex!=0;model.IsEnabled=!busy;taskPanel.IsEnabled=!busy;loadModels.IsEnabled=!busy&&!preview;seconds.IsEnabled=!busy;check.IsEnabled=!busy&&!preview&&version.Length>0;save.IsEnabled=!busy&&!preview&&version.Length>0;rescan.IsEnabled=!busy&&!preview;}
 void Changed(){if(loading)return;connected=false;modelState.Text="模型响应    未检查";Enabled();}
 void LoadProfile(){
  if(profiles==null||provider.SelectedIndex<0)return;loading=true;connected=false;
  string id=ids[provider.SelectedIndex];var p=(Dictionary<string,object>)profiles[id];
  model.ItemsSource=id=="codex"?taskModel.ItemsSource:null;taskPanel.Visibility=id=="codex"?Visibility.Visible:Visibility.Collapsed;command.Text=json.Serialize(p["command"]);model.Text=TwinSettingsUi.S(p,"model");model.ToolTip=provider.SelectedIndex==0?"latest-astra、latest-sol 或指定模型名称":null;seconds.Text=TwinSettingsUi.S(p,"timeout_seconds");
  var found=(Dictionary<string,object>)discovery[id];
  cliState.Text="执行入口    "+(Convert.ToBoolean(found["installed"])?"已发现":"未发现");modelState.Text="模型响应    未检查";
  hint.Text="读取 CLI 目录可添加具体版本。保存时仅核对模型目录，重启监听后生效。";loading=false;RefreshChoices();Enabled();
 }
 object Request(string action){int timeout;if(!Int32.TryParse(seconds.Text,out timeout))throw new Exception("超时须为整数秒。");return new{action=action,selected=ids[provider.SelectedIndex],version=version,task_model=taskModel.SelectedItem,reasoning_effort=messageEffort.SelectedItem,task_reasoning_effort=taskEffort.SelectedItem,task_models=Checked(allowedModels),task_efforts=Checked(allowedEfforts),profile=new{command=json.DeserializeObject(command.Text),model=model.Text,timeout_seconds=timeout}};}
 void Run(object request,Action<Dictionary<string,object>> done,int timeout=30000){
  if(preview)return;busy=true;Enabled();
  ThreadPool.QueueUserWorkItem(delegate{Dictionary<string,object> result=null;string failure=null;try{result=TwinSettingsUi.Call(root,"connector_settings.py",request,timeout);}catch(Exception ex){failure=ex.Message;}
   dialog.Dispatcher.BeginInvoke(new Action(delegate{busy=false;if(failure!=null){connected=false;hint.Text=failure;}else done(result);Enabled();}));});
 }
 void Snapshot(){hint.Text="正在发现已安装软件…";Run(new{action="snapshot"},delegate(Dictionary<string,object> r){version=TwinSettingsUi.S(r,"version");ReadPolicy(r);profiles=(Dictionary<string,object>)r["profiles"];discovery=(Dictionary<string,object>)r["discovery"];provider.SelectedIndex=Math.Max(0,Array.IndexOf(ids,TwinSettingsUi.S(r,"selected")));LoadProfile();});}
 public void Show(){Build().ShowDialog();}
 internal void ValidateEditor(){
  var field=(TextBox)model.Template.FindName("PART_EditableTextBox",model);
  if(field==null||field.Text!="gpt-6.3-astra"||field.Visibility!=Visibility.Visible)throw new Exception("Model input hidden");
  field.Text="offline-model";
  if(model.Text!=field.Text)throw new Exception("Model input not bound");
 }
 internal Window Build(){
  dialog=TwinSettingsUi.Dialog("模型与连接",owner,660,Math.Min(820,(int)SystemParameters.WorkArea.Height-40));
  var shell=new DockPanel();dialog.Content=shell;
  var panel=new StackPanel{Margin=new Thickness(28,22,28,12)};
  panel.Children.Add(TwinSettingsUi.Text("模型与连接",23));var subtitle=TwinSettingsUi.Text("使用所选应用的登录账号处理消息。",13);subtitle.Foreground=TwinSettingsUi.Muted;subtitle.Margin=new Thickness(0,8,0,8);panel.Children.Add(subtitle);
  TwinSettingsUi.Label(panel,"消息处理软件");provider=new ComboBox{ItemsSource=new[]{"Codex","WorkBuddy","Claude Code"},SelectedIndex=0,MinHeight=36,Padding=new Thickness(8)};panel.Children.Add(provider);
  var state=new WrapPanel();cliState=TwinSettingsUi.Text("执行入口    正在检测");modelState=TwinSettingsUi.Text("模型响应    未检查");modelState.Margin=new Thickness(32,0,0,0);state.Children.Add(cliState);state.Children.Add(modelState);state.Margin=new Thickness(2,10,0,0);cliState.Foreground=modelState.Foreground=TwinSettingsUi.Muted;panel.Children.Add(state);
  var advanced=new StackPanel{Margin=new Thickness(0,4,0,12)};
  TwinSettingsUi.Label(advanced,"执行入口（自动发现；特殊安装可修改）");command=new TextBox{Text="[\"codex\"]",Padding=new Thickness(8),TextWrapping=TextWrapping.Wrap,MinHeight=36};advanced.Children.Add(command);
  TwinSettingsUi.Label(panel,"接收消息的默认模型");model=new ComboBox{IsEditable=true,Padding=new Thickness(8),MinHeight=36};
  var pickModel=new DockPanel();loadModels=TwinSettingsUi.Button("读取模型列表");loadModels.Margin=new Thickness(10,0,0,0);DockPanel.SetDock(loadModels,Dock.Right);pickModel.Children.Add(loadModels);pickModel.Children.Add(model);panel.Children.Add(pickModel);
  taskPanel=new StackPanel();panel.Children.Add(taskPanel);
  TwinSettingsUi.Label(taskPanel,"消息推理强度");messageEffort=new ComboBox{Padding=new Thickness(8),MinHeight=36};taskPanel.Children.Add(messageEffort);
  var tasks=new StackPanel();taskPanel.Children.Add(TwinSettingsUi.Card(tasks));
  tasks.Children.Add(TwinSettingsUi.Text("独立任务",17));
  TwinSettingsUi.Label(tasks,"默认模型");taskModel=new ComboBox{IsEditable=false,Padding=new Thickness(8),MinHeight=36};tasks.Children.Add(taskModel);
  TwinSettingsUi.Label(tasks,"可选模型（多选，含默认模型）");allowedModels=new WrapPanel();tasks.Children.Add(allowedModels);
  TwinSettingsUi.Label(tasks,"默认推理强度（也是最低强度）");taskEffort=new ComboBox{Padding=new Thickness(8),MinHeight=36};tasks.Children.Add(taskEffort);
  TwinSettingsUi.Label(tasks,"可选强度（多选，须为所有已选模型支持）");allowedEfforts=new WrapPanel();tasks.Children.Add(allowedEfforts);
  taskEffort.SelectionChanged+=delegate{RefreshChoices();};
  taskModel.SelectionChanged+=delegate{RefreshChoices();Changed();};
  TwinSettingsUi.Label(advanced,"消息处理超时 / 秒");seconds=new TextBox{Text="600",Padding=new Thickness(8),MinHeight=36};advanced.Children.Add(seconds);
  panel.Children.Add(new Expander{Header="高级设置",Content=advanced,Margin=new Thickness(0,16,0,12)});
  var row=new WrapPanel();check=TwinSettingsUi.Button("测试模型响应（消耗额度）");rescan=TwinSettingsUi.Button("重新扫描");row.Children.Add(check);row.Children.Add(rescan);panel.Children.Add(row);
  hint=TwinSettingsUi.Text("正在读取配置…",12);hint.Foreground=TwinSettingsUi.Muted;hint.Margin=new Thickness(0,0,0,8);hint.MaxHeight=66;hint.TextTrimming=TextTrimming.CharacterEllipsis;hint.SetBinding(TextBlock.ToolTipProperty,new System.Windows.Data.Binding("Text"){Source=hint});
  var foot=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right};save=TwinSettingsUi.Button("保存连接与模型",true);var close=TwinSettingsUi.Button("关闭");foot.Children.Add(close);foot.Children.Add(save);var actions=new StackPanel{Margin=new Thickness(28,12,20,20)};actions.Children.Add(hint);actions.Children.Add(foot);
  DockPanel.SetDock(actions,Dock.Bottom);shell.Children.Add(actions);shell.Children.Add(new ScrollViewer{Content=panel,VerticalScrollBarVisibility=ScrollBarVisibility.Auto});
  provider.SelectionChanged+=delegate{LoadProfile();};command.TextChanged+=delegate{Changed();};model.AddHandler(TextBox.TextChangedEvent,new TextChangedEventHandler(delegate{Changed();}));messageEffort.SelectionChanged+=delegate{Changed();};seconds.TextChanged+=delegate{Changed();};rescan.Click+=delegate{Snapshot();};close.Click+=delegate{dialog.Close();};
  loadModels.Click+=delegate{try{hint.Text="正在读取 CLI 模型目录…";Run(Request("models"),delegate(Dictionary<string,object> r){var choices=new List<string>();if(provider.SelectedIndex==0){choices.Add("latest-astra");choices.Add("latest-sol");}foreach(var item in (System.Collections.IEnumerable)r["models"]){var m=(Dictionary<string,object>)item;choices.Add(TwinSettingsUi.S(m,"id"));}loading=true;string prior=model.Text;model.ItemsSource=choices;model.Text=prior;if(provider.SelectedIndex==0){object task=taskModel.SelectedItem;taskModel.ItemsSource=choices.Concat(Checked(allowedModels)).Distinct().ToArray();taskModel.SelectedItem=task;}loading=false;RefreshChoices();hint.Text=TwinSettingsUi.S(r,"message");},65000);}catch(Exception ex){hint.Text=ex.Message;}};
  check.Click+=delegate{try{hint.Text="正在验证模型响应和工具通信，通常需要几十秒…";connected=false;Run(Request("connect"),delegate(Dictionary<string,object> r){connected=TwinSettingsUi.S(r,"status")=="connected";cliState.Text="执行入口    "+(Convert.ToBoolean(r["cli_available"])?"可用":"未通过");modelState.Text="模型响应    "+(connected?"已连接 · 工具正常":Convert.ToBoolean(r["model_available"])?"已响应 · 工具待核验":"未通过");hint.Text=TwinSettingsUi.S(r,"message");},140000);}catch(Exception ex){hint.Text=ex.Message;}};
  save.Click+=delegate{try{hint.Text="正在保存…";Run(Request("save"),delegate(Dictionary<string,object> r){version=TwinSettingsUi.S(r,"version");profiles=(Dictionary<string,object>)r["profiles"];hint.Text=TwinSettingsUi.S(r,"message");},65000);}catch(Exception ex){hint.Text=ex.Message;}};
  dialog.Closing+=delegate(object sender,System.ComponentModel.CancelEventArgs e){if(busy){e.Cancel=true;hint.Text="检查正在进行，完成后即可关闭。";}};
  if(preview){loading=true;model.Text="gpt-6.3-astra";messageEffort.ItemsSource=taskEffort.ItemsSource=new[]{"medium"};messageEffort.SelectedIndex=taskEffort.SelectedIndex=0;taskModel.ItemsSource=new[]{"gpt-6.3-astra"};taskModel.SelectedIndex=0;Choices(allowedModels,new[]{"gpt-6.3-astra"},new[]{"gpt-6.3-astra"},"gpt-6.3-astra");Choices(allowedEfforts,new[]{"medium"},new[]{"medium"},"medium");loading=false;cliState.Text="执行入口    已发现";modelState.Text="模型响应    未检查";hint.Text="预览 · 连接检查仅使用隔离回声工具，不发送业务消息。";Enabled();}else Snapshot();
  return dialog;
 }
}
