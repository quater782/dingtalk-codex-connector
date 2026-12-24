// The execution mode controls business mutations; message handover is independent.
class ExecutionWindow {
 readonly string root; readonly Window owner; readonly bool preview;
 readonly JavaScriptSerializer json=new JavaScriptSerializer();
 Window dialog;RadioButton readOnly,approve,custom;TextBlock hint;Button save;string version="";bool busy;
 public ExecutionWindow(string root,Window owner,bool preview){this.root=root;this.owner=owner;this.preview=preview;}
 Dictionary<string,object> Call(object request){
  var start=new ProcessStartInfo(TwinSettingsUi.Python(),"-X utf8 \""+Path.Combine(root,"execution_policy.py")+"\""){WorkingDirectory=root,UseShellExecute=false,CreateNoWindow=true,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,StandardOutputEncoding=System.Text.Encoding.UTF8};
  using(var p=new Process{StartInfo=start}){
   p.Start();var output=p.StandardOutput.ReadToEndAsync();var error=p.StandardError.ReadToEndAsync();p.StandardInput.Write(json.Serialize(request));p.StandardInput.Close();
   if(!p.WaitForExit(15000)){try{p.Kill();}catch{}throw new TimeoutException("读取执行方案超时，请重试。");}
   if(!output.Wait(2000)||!error.Wait(2000))throw new TimeoutException("设置结果读取超时。");
   var result=json.Deserialize<Dictionary<string,object>>(output.Result);
   if(result==null||!result.ContainsKey("ok")||!Convert.ToBoolean(result["ok"]))throw new Exception(result!=null&&result.ContainsKey("message")?Convert.ToString(result["message"]):"设置未完成。");return result;
  }
 }
 void Run(object request,Action<Dictionary<string,object>> done){
  if(preview)return;busy=true;save.IsEnabled=false;hint.Text="正在读取并核对配置…";
  ThreadPool.QueueUserWorkItem(delegate{Dictionary<string,object> result=null;string error=null;try{result=Call(request);}catch(Exception ex){error=ex.Message;}
   dialog.Dispatcher.BeginInvoke(new Action(delegate{busy=false;if(error!=null)hint.Text=error;else done(result);UpdateSave();}));});
 }
 void UpdateSave(){if(save!=null)save.IsEnabled=!preview&&!busy&&version.Length>0&&(readOnly.IsChecked==true||approve.IsChecked==true||custom.IsChecked==true);}
 RadioButton Choice(StackPanel panel,string title,string text){
  var content=new StackPanel();content.Children.Add(new TextBlock{Text=title,FontWeight=FontWeights.SemiBold,FontSize=16});content.Children.Add(new TextBlock{Text=text,TextWrapping=TextWrapping.Wrap,Foreground=TwinSettingsUi.Muted,LineHeight=22,Margin=new Thickness(0,6,0,0)});
  var choice=new RadioButton{Content=content,GroupName="execution",Padding=new Thickness(8),VerticalContentAlignment=VerticalAlignment.Top};
  panel.Children.Add(new Border{Child=choice,Padding=new Thickness(12),Margin=new Thickness(0,0,0,12),CornerRadius=new CornerRadius(10),BorderBrush=TwinSettingsUi.Line,BorderThickness=new Thickness(1)});return choice;
 }
 public void Show(){Build().ShowDialog();}
 internal Window Build(){
  dialog=TwinSettingsUi.Dialog("执行权限",owner,660,660);
  var panel=new StackPanel{Margin=new Thickness(28,24,28,0)};var scroll=new ScrollViewer{Content=panel,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
  panel.Children.Add(new TextBlock{Text="执行权限",FontSize=23,FontWeight=FontWeights.SemiBold,Margin=new Thickness(0,0,0,8)});
  panel.Children.Add(new TextBlock{Text="设置分身何时可以写入文件和业务系统。",Foreground=TwinSettingsUi.Muted,Margin=new Thickness(0,0,0,22)});
  readOnly=Choice(panel,"只读","读取本机可访问文件、已有技能和 runtime 对话记录；查询已连接系统。禁止文件和业务系统写入。不会自动恢复旧的写入请求。");
  approve=Choice(panel,"写入需批准","每次本地文档、代码、钉钉文档写入或危险操作，都在工作台显示具体内容并弹窗申请；拒绝或过期即不执行。");
  custom=Choice(panel,"config.toml 自定义","使用 listener/codex-config.toml 的沙箱和审批设置，重启监听后生效。Codex 任务协作、附件及钉钉审批按本人配置开放。");
  panel.Children.Add(new TextBlock{Text="普通消息回复由白名单、每个会话的人工接管和全局暂停独立控制。读取仍受操作系统权限约束，账号密钥不会作为工作材料导出。",TextWrapping=TextWrapping.Wrap,Foreground=TwinSettingsUi.Muted,Margin=new Thickness(0,4,0,18)});
  save=new Button{Content="保存执行方案",HorizontalAlignment=HorizontalAlignment.Right,Style=(Style)owner.FindResource("PrimaryButton"),IsEnabled=false};
  hint=new TextBlock{Text=preview?"界面预览 · 不更改真实执行权限":"正在读取…",TextWrapping=TextWrapping.Wrap,Foreground=TwinSettingsUi.Muted,VerticalAlignment=VerticalAlignment.Center,Margin=new Thickness(0,0,10,0)};var footer=new DockPanel{Margin=new Thickness(28,12,28,22)};
  DockPanel.SetDock(save,Dock.Right);footer.Children.Add(save);footer.Children.Add(hint);
  var shell=new DockPanel();DockPanel.SetDock(footer,Dock.Bottom);shell.Children.Add(footer);shell.Children.Add(scroll);dialog.Content=shell;
  readOnly.Checked+=delegate{UpdateSave();};approve.Checked+=delegate{UpdateSave();};custom.Checked+=delegate{UpdateSave();};
  save.Click+=delegate{if(busy||(readOnly.IsChecked!=true&&approve.IsChecked!=true&&custom.IsChecked!=true))return;Run(new{action="save",version=version,mode=readOnly.IsChecked==true?"readonly":approve.IsChecked==true?"approve_writes":"legacy",local_read_scope="all_local"},delegate(Dictionary<string,object> r){if(r.ContainsKey("version"))version=Convert.ToString(r["version"]);hint.Text=Convert.ToString(r["message"]);});};
  if(preview)readOnly.IsChecked=true;
  else Run(new{action="snapshot"},delegate(Dictionary<string,object> r){version=Convert.ToString(r["version"]);var value=r.ContainsKey("policy")?r["policy"] as Dictionary<string,object>:r.ContainsKey("execution_policy")?r["execution_policy"] as Dictionary<string,object>:r;string mode=value!=null&&value.ContainsKey("mode")?Convert.ToString(value["mode"]):"legacy";readOnly.IsChecked=mode=="readonly";approve.IsChecked=mode=="approve_writes";custom.IsChecked=mode=="legacy";hint.Text=mode=="legacy"?"当前使用 config.toml 自定义配置。":"已读取当前执行方案。";});
  return dialog;
 }
}
