// Compiled with the workbench; Python owns bounded local jobs and artifact validation.
class TwinBuilderWindow {
 readonly Window owner; readonly string root; readonly bool preview;
 readonly JavaScriptSerializer json=new JavaScriptSerializer{MaxJsonLength=2000000};
 readonly string[] targets={"codex","workbuddy","claudecode"};
 Window dialog; TextBox person,name,materials,details; ComboBox target,recent;
 TextBlock hint,hostLabel,stepLabel; Button applyProfile,discover,build,cancel,openReport,openFolder,browse;
 DispatcherTimer timer; bool busy,closed,loading; string jobId="",discoveryId="",reportPath="",folderPath="",state="";
 class JobItem {public string Id;public string Label{get;set;} public override string ToString(){return Label;}}
 static string S(Dictionary<string,object> d,string k){return d.ContainsKey(k)&&d[k]!=null?Convert.ToString(d[k]):"";}
 public TwinBuilderWindow(Window owner,string root,bool preview){this.owner=owner;this.root=root;this.preview=preview;}
 bool Active(){return state=="queued"||state=="discovering"||state=="building";}
 void Buttons(){
  bool editing=!busy&&!Active();person.IsEnabled=editing;name.IsEnabled=editing;materials.IsEnabled=editing;target.IsEnabled=editing;browse.IsEnabled=editing&&!preview;
  discover.IsEnabled=editing&&!preview;build.IsEnabled=editing&&!preview&&discoveryId.Length>0;
  cancel.IsEnabled=!busy&&!preview&&Active();recent.IsEnabled=!busy&&!Active()&&!preview;
  applyProfile.IsEnabled=editing&&!preview&&state=="ready";
  openReport.IsEnabled=reportPath.Length>0&&!preview;openFolder.IsEnabled=folderPath.Length>0&&!preview;
 }
 void Label(StackPanel panel,string text){panel.Children.Add(new TextBlock{Text=text,Margin=new Thickness(0,12,0,5),FontWeight=FontWeights.SemiBold});}
 void Changed(){if(loading||Active()||busy)return;discoveryId="";Buttons();}
 Dictionary<string,object> Call(object request){
  var info=new ProcessStartInfo(TwinSettingsUi.Python(),"-X utf8 \""+Path.Combine(root,"builder_service.py")+"\""){
   WorkingDirectory=root,UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
   StandardOutputEncoding=System.Text.Encoding.UTF8,StandardErrorEncoding=System.Text.Encoding.UTF8};
  using(var process=new Process{StartInfo=info})
  using(var outputDone=new ManualResetEventSlim(false))
  using(var errorDone=new ManualResetEventSlim(false)){
   var output=new System.Text.StringBuilder();
   process.OutputDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data==null)outputDone.Set();else lock(output)output.AppendLine(e.Data);};
   process.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data==null)errorDone.Set();};
   process.Start();process.BeginOutputReadLine();process.BeginErrorReadLine();
   process.StandardInput.Write(json.Serialize(request));process.StandardInput.Close();
   if(!process.WaitForExit(15000)){try{process.Kill();}catch{}throw new TimeoutException("构建页面请求超时；后台任务状态可稍后重新查看。");}
   if(!outputDone.Wait(1500)||!errorDone.Wait(1500))throw new TimeoutException("构建工具输出未完成。");
   string raw;lock(output)raw=output.ToString();
   var result=json.Deserialize<Dictionary<string,object>>(raw);
   if(result==null||!result.ContainsKey("ok")||!Convert.ToBoolean(result["ok"]))throw new Exception(result==null?"未收到构建服务结果。":S(result,"message"));
   return result;
  }
 }
 void Run(object request,Action<Dictionary<string,object>> done,bool polling){
  if(preview||busy||closed)return;busy=true;Buttons();
  if(!polling)hint.Text="正在处理…";
  ThreadPool.QueueUserWorkItem(delegate{
   Dictionary<string,object> result=null;string failure=null;
   try{result=Call(request);}catch(Exception ex){failure=ex.Message;}
   if(closed)return;
   dialog.Dispatcher.BeginInvoke(new Action(delegate{
    if(closed)return;busy=false;
    if(failure!=null)hint.Text=failure;else done(result);Buttons();
   }));
  });
 }
 string StateText(string value){
  switch(value){case "queued":return "准备中";case "discovering":return "发现材料";case "discovered":return "发现完成，等待AI归纳";
   case "building":return "AI构建中";case "ready":return "草稿与技能包已生成";case "cancelled":return "已取消";
   case "timed_out":return "达到时间上限";case "failed":return "未完成";default:return "尚未开始";}
 }
 void Render(Dictionary<string,object> result){
  jobId=S(result,"job_id");state=S(result,"state");folderPath=S(result,"folder");reportPath=S(result,"report");
  if(state=="discovered")discoveryId=jobId;
  if(S(result,"kind")=="build")discoveryId="";
  hint.Text=S(result,"message");stepLabel.Text=StateText(state);
  var text=new System.Text.StringBuilder();
  if(result.ContainsKey("counts")){
   var counts=result["counts"] as Dictionary<string,object>;
   var labels=new Dictionary<string,string>{{"installed_skill","已安装技能目录"},{"platform_tool","软件工具目录"},{"document_index","文档来源"},{"work_document","工作正文段落"},{"owner_message","本人历史发言"},{"work_message","办公AI会话消息"},{"task_index","办公AI会话索引"},{"prior_profile","已有画像参考"},{"evaluation","已有验证记录"}};
   if(counts!=null)foreach(var item in counts)text.AppendLine((labels.ContainsKey(item.Key)?labels[item.Key]:item.Key)+"："+Convert.ToString(item.Value));
   text.AppendLine();text.AppendLine("目录统计表示发现了材料，不代表本人已掌握技能。AI将区分本人经验、知识材料和工具。");
  }
  if(result.ContainsKey("domains")){
   text.AppendLine();text.AppendLine("覆盖领域");
   var domains=result["domains"] as Dictionary<string,object>;
   if(domains!=null)foreach(var item in domains)text.AppendLine("· "+item.Key+"  "+Convert.ToString(item.Value)+" 份来源");
  }
  if(result.ContainsKey("coverage")){
   text.AppendLine();text.AppendLine("读取情况");
   foreach(object item in (IEnumerable)result["coverage"]){var row=item as Dictionary<string,object>;if(row==null)continue;
    text.AppendLine("· "+S(row,"source")+" — "+S(row,"state")+(S(row,"reason").Length>0?"："+S(row,"reason"):""));}
  }
  if(result.ContainsKey("evidence_read"))text.AppendLine("AI 已展开证据："+S(result,"evidence_read")+" 条");
  if(state=="ready"){
   text.AppendLine("已生成：知识与技能、当前工作、回复决策与表达三个模块。");
   text.AppendLine("来源与状态格式检查通过；仍需要本人核对与真实工作验证。");
   text.AppendLine();text.AppendLine("技能目录："+S(result,"skill"));text.AppendLine("导入包："+S(result,"zip"));
  }
  if(folderPath.Length>0){text.AppendLine();text.AppendLine("任务产物："+folderPath);}
  details.Text=text.ToString();Buttons();
 }
 void Refresh(){if(jobId.Length>0&&Active())Run(new {action="status",job_id=jobId},Render,true);}
 void Open(string path){try{if(path.Length>0&&File.Exists(path)||Directory.Exists(path))Process.Start(new ProcessStartInfo(path){UseShellExecute=true});}catch(Exception ex){hint.Text="无法打开："+ex.Message;}}
 public void Show(){
  dialog=new Window{Title="创建或补齐数字分身",Owner=owner,Width=760,Height=820,MinWidth=650,MinHeight=680,
   WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=new SolidColorBrush(Color.FromRgb(248,249,250)),UseLayoutRounding=true};
  if(owner!=null){dialog.FontFamily=owner.FontFamily;dialog.Resources=owner.Resources;}dialog.FontSize=13;
  dialog.Width=Math.Min(dialog.Width,SystemParameters.WorkArea.Width);dialog.Height=Math.Min(dialog.Height,SystemParameters.WorkArea.Height);
  var page=new Grid{Margin=new Thickness(24)};
  page.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});page.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
  page.RowDefinitions.Add(new RowDefinition());page.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
  var header=new StackPanel();header.Children.Add(new TextBlock{Text="把已有工作沉淀成自己的分身",FontSize=17,FontWeight=FontWeights.SemiBold,Foreground=new SolidColorBrush(Color.FromRgb(35,39,43))});
  header.Children.Add(new TextBlock{Text="自我蒸馏：选择材料 → AI 梳理 → 预览后启用或导出",Foreground=Brushes.DimGray,Margin=new Thickness(0,10,0,5)});
  hostLabel=new TextBlock{Text="正在读取当前构建宿主…",TextWrapping=TextWrapping.Wrap,Foreground=Brushes.DimGray,Margin=new Thickness(0,0,0,12)};header.Children.Add(hostLabel);page.Children.Add(header);
  var form=new StackPanel();Grid.SetRow(form,1);page.Children.Add(form);
  var identity=new Grid();identity.ColumnDefinitions.Add(new ColumnDefinition());identity.ColumnDefinitions.Add(new ColumnDefinition());identity.ColumnDefinitions.Add(new ColumnDefinition());
  var a=new StackPanel{Margin=new Thickness(0,0,10,0)};Label(a,"本人称呼");person=new TextBox{MaxLength=80,Padding=new Thickness(7)};a.Children.Add(person);identity.Children.Add(a);
  var b=new StackPanel{Margin=new Thickness(0,0,10,0)};Label(b,"技能名");name=new TextBox{Text="my-work-twin",MaxLength=63,Padding=new Thickness(7)};b.Children.Add(name);Grid.SetColumn(b,1);identity.Children.Add(b);
  var c=new StackPanel();Label(c,"使用这个分身的软件");target=new ComboBox{ItemsSource=new[]{"Codex","WorkBuddy","Claude Code"},SelectedIndex=0,Padding=new Thickness(5)};c.Children.Add(target);Grid.SetColumn(c,2);identity.Children.Add(c);form.Children.Add(identity);
  Label(form,"工作材料位置（当前分身工程或明确选择的本地工作文件夹，只读）");
  var materialRow=new Grid();materialRow.ColumnDefinitions.Add(new ColumnDefinition());materialRow.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
  materials=new TextBox{Text=Path.GetFullPath(Path.Combine(root,"..")),Padding=new Thickness(7),Margin=new Thickness(0,0,8,0)};materialRow.Children.Add(materials);
  browse=new Button{Content="选择文件夹",Padding=new Thickness(12,6,12,6)};Grid.SetColumn(browse,1);materialRow.Children.Add(browse);form.Children.Add(materialRow);
  form.Children.Add(new TextBlock{Text="先读取目录与可用正文；AI 构建时将这些材料交给当前所选办公 AI。凭证和留出评测不参与。",TextWrapping=TextWrapping.Wrap,Foreground=Brushes.DimGray,FontSize=12,Margin=new Thickness(0,7,0,12)});
  var actions=new StackPanel{Orientation=Orientation.Horizontal};
  discover=new Button{Content="1  只读发现",Padding=new Thickness(15,8,15,8),Margin=new Thickness(0,0,8,0)};
  build=new Button{Content="2  交给 AI 构建",Padding=new Thickness(15,8,15,8),Margin=new Thickness(0,0,8,0)};
  cancel=new Button{Content="取消任务",Padding=new Thickness(12,8,12,8)};actions.Children.Add(discover);actions.Children.Add(build);actions.Children.Add(cancel);form.Children.Add(actions);
  var historyRow=new Grid{Margin=new Thickness(0,14,0,10)};historyRow.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});historyRow.ColumnDefinitions.Add(new ColumnDefinition());
  historyRow.Children.Add(new TextBlock{Text="最近任务",VerticalAlignment=VerticalAlignment.Center,Margin=new Thickness(0,0,10,0)});recent=new ComboBox{DisplayMemberPath="Label",MinWidth=280};Grid.SetColumn(recent,1);historyRow.Children.Add(recent);form.Children.Add(historyRow);
  stepLabel=new TextBlock{Text="尚未开始",FontWeight=FontWeights.SemiBold,Margin=new Thickness(0,2,0,5)};form.Children.Add(stepLabel);
  hint=new TextBlock{Text="填写本人称呼后，开始只读发现。",TextWrapping=TextWrapping.Wrap,Foreground=Brushes.DimGray,Margin=new Thickness(0,0,0,10)};form.Children.Add(hint);
  details=new TextBox{IsReadOnly=true,TextWrapping=TextWrapping.Wrap,AcceptsReturn=true,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,VerticalContentAlignment=VerticalAlignment.Top,
   Background=Brushes.White,BorderBrush=new SolidColorBrush(Color.FromRgb(222,225,228)),Padding=new Thickness(14),Text="这里会显示发现范围、材料数量、AI 构建进度与产物。"};Grid.SetRow(details,2);page.Children.Add(details);
  var footer=new StackPanel{Margin=new Thickness(0,14,0,0)};footer.Children.Add(new TextBlock{Text="新分身保存在独立任务目录。关闭窗口后后台任务继续，可从最近任务恢复查看；本次不会替换在用分身。",TextWrapping=TextWrapping.Wrap,Foreground=Brushes.DimGray,FontSize=12,Margin=new Thickness(0,0,0,10)});
  var links=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right};openReport=new Button{Content="预览报告",Margin=new Thickness(0,0,8,0),Padding=new Thickness(12,7,12,7)};openFolder=new Button{Content="打开产物文件夹",Margin=new Thickness(0,0,8,0),Padding=new Thickness(12,7,12,7)};var close=new Button{Content="关闭",Padding=new Thickness(12,7,12,7)};applyProfile=TwinSettingsUi.Button("启用本人画像",true);links.Children.Add(openReport);links.Children.Add(applyProfile);links.Children.Add(openFolder);links.Children.Add(close);footer.Children.Add(links);Grid.SetRow(footer,3);page.Children.Add(footer);dialog.Content=page;
  person.TextChanged+=delegate{Changed();};name.TextChanged+=delegate{Changed();};materials.TextChanged+=delegate{Changed();};target.SelectionChanged+=delegate{Changed();};
  browse.Click+=delegate{using(var picker=new Forms.FolderBrowserDialog{Description="选择本地工作材料文件夹（只读，产物另存）",SelectedPath=materials.Text,ShowNewFolderButton=false})if(picker.ShowDialog()==Forms.DialogResult.OK)materials.Text=picker.SelectedPath;};
  discover.Click+=delegate{Run(new {action="start_discovery",owner=person.Text.Trim(),name=name.Text.Trim(),target=targets[target.SelectedIndex],materials=materials.Text.Trim()},Render,false);};
  build.Click+=delegate{Run(new {action="start_build",discovery_job=discoveryId},Render,false);};
  cancel.Click+=delegate{Run(new {action="cancel",job_id=jobId},Render,false);};
  applyProfile.Click+=delegate{Run(new {action="apply_profile",job_id=jobId},delegate(Dictionary<string,object> result){hint.Text=S(result,"message");},false);};
  openReport.Click+=delegate{Open(reportPath);};openFolder.Click+=delegate{Open(folderPath);};close.Click+=delegate{dialog.Close();};
  recent.SelectionChanged+=delegate{if(loading)return;var item=recent.SelectedItem as JobItem;if(item!=null)Run(new {action="status",job_id=item.Id},Render,false);};
  timer=new DispatcherTimer{Interval=TimeSpan.FromSeconds(2)};timer.Tick+=delegate{Refresh();};
  dialog.Closed+=delegate{closed=true;timer.Stop();};
  if(preview){loading=true;person.Text="本人";hostLabel.Text="构建宿主：Codex（界面预览，不读取材料或调用 AI）";loading=false;Buttons();}
  else Run(new {action="snapshot"},delegate(Dictionary<string,object> result){
   hostLabel.Text="构建宿主："+S(result,"host_label")+" · 导出目标可单独选择；最长约11分钟，可随时取消。";
   loading=true;materials.Text=S(result,"materials");person.Text=S(result,"owner_name");
   if(result.ContainsKey("recent_jobs")){foreach(object item in (IEnumerable)result["recent_jobs"]){var row=item as Dictionary<string,object>;if(row==null)continue;recent.Items.Add(new JobItem{Id=S(row,"job_id"),Label=S(row,"owner")+" · "+S(row,"name")+" · "+StateText(S(row,"state"))});
     if(jobId.Length==0){person.Text=S(row,"owner");name.Text=S(row,"name");int at=Array.IndexOf(targets,S(row,"target"));if(at>=0)target.SelectedIndex=at;Render(row);}}}
   loading=false;hint.Text=jobId.Length>0?hint.Text:S(result,"message");timer.Start();
  },false);
  Buttons();dialog.ShowDialog();
 }
}
