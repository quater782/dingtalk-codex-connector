class OnboardingWindow {
 readonly string root;readonly Window owner;Window dialog;TextBlock hint;ComboBox profiles;
 Button codex,dws,finish;CheckBox distill;bool busy,openBuilder;
 public OnboardingWindow(string root,Window owner){this.root=root;this.owner=owner;}
 void Enabled(){codex.IsEnabled=dws.IsEnabled=finish.IsEnabled=profiles.IsEnabled=distill.IsEnabled=!busy;}
 void Run(string action,int timeout){
  busy=true;Enabled();hint.Text=action=="dws"?"正在同步 DWS 并连接钉钉，请使用本人账号完成验证。":"正在检查连接，请稍候…";
  var selected=profiles.SelectedItem as KeyValuePair<string,string>?;
  object request=new{action=action,profile=selected.HasValue?selected.Value.Key:""};
  ThreadPool.QueueUserWorkItem(delegate{
   Dictionary<string,object> result=null;string failure=null;
   try{result=TwinSettingsUi.Call(root,"onboarding.py",request,timeout);}catch(Exception ex){failure=ex.Message;}
   dialog.Dispatcher.BeginInvoke(new Action(delegate{
    busy=false;Enabled();if(failure!=null){hint.Text=failure;return;}
    hint.Text=TwinSettingsUi.S(result,"message");
    if(result.ContainsKey("profiles")){
     var list=new List<KeyValuePair<string,string>>();foreach(object item in (IEnumerable)result["profiles"]){var p=(Dictionary<string,object>)item;list.Add(new KeyValuePair<string,string>(TwinSettingsUi.S(p,"id"),TwinSettingsUi.S(p,"label")));}
     profiles.ItemsSource=list;profiles.DisplayMemberPath="Value";profiles.SelectedIndex=-1;profiles.Visibility=Visibility.Visible;
    }
    if(action=="initialize"&&result.ContainsKey("initialized")&&Convert.ToBoolean(result["initialized"])){openBuilder=distill.IsChecked==true;dialog.Close();}
   }));
  });
 }
 public Window Build(){
  dialog=TwinSettingsUi.Dialog("初始化你的数字分身",owner,660,720);
  var body=new StackPanel{Margin=new Thickness(28)};
  body.Children.Add(TwinSettingsUi.Text("连接你的数字分身",23));
  var intro=TwinSettingsUi.Text("请先登录 Codex 桌面应用。初始化只使用本人账号和材料。");intro.Foreground=TwinSettingsUi.Muted;intro.Margin=new Thickness(0,6,0,6);body.Children.Add(intro);
  TwinSettingsUi.Label(body,"1  验证 Codex 模型与工具连接");
  codex=TwinSettingsUi.Button("连接 Codex");codex.HorizontalAlignment=HorizontalAlignment.Left;body.Children.Add(codex);
  TwinSettingsUi.Label(body,"2  连接本人的钉钉账号与组织");
  body.Children.Add(TwinSettingsUi.Text("分身自动同步 DWS 1.0.72，不改动其他工具的版本。请使用本人的钉钉账号登录。",12));
  dws=TwinSettingsUi.Button("连接钉钉");dws.HorizontalAlignment=HorizontalAlignment.Left;dws.Margin=new Thickness(0,8,0,0);body.Children.Add(dws);
  profiles=new ComboBox{Visibility=Visibility.Collapsed,Margin=new Thickness(0,8,0,0),MinHeight=32};body.Children.Add(profiles);
  TwinSettingsUi.Label(body,"3  初始化个人 Skill 和本人审批私聊");
  body.Children.Add(TwinSettingsUi.Text("将向本人自聊发送一条连接测试。只将本人加入初始白名单，全局对话默认关闭。已有配置会保留。",12));
  var warning=new StackPanel();var heading=TwinSettingsUi.Text("本人入口 · 最高权限",16);heading.Foreground=TwinWorkbench.B("#914900");heading.Margin=new Thickness(0,0,0,5);warning.Children.Add(heading);
  warning.Children.Add(TwinSettingsUi.Text("你在钉钉给自己发消息或真实 @自己时，Codex 会判断是否续办已有 Session。新建和续办的本人任务可读写本机文件、联网和执行命令，无沙箱隔离，不逐次审批。其他人的消息和转发不能获得此权限。",13));
  body.Children.Add(new Border{Child=warning,Padding=new Thickness(14),Margin=new Thickness(0,16,0,0),Background=TwinWorkbench.B("#FFF7E9"),CornerRadius=new CornerRadius(10)});
  distill=new CheckBox{Content="初始化后构建个人画像（可选）",Margin=new Thickness(0,16,0,5)};
  body.Children.Add(distill);
  body.Children.Add(TwinSettingsUi.Text("选择材料后，由当前 AI 提炼知识技能、工作和表达习惯，预览后再启用。跳过也能派发任务，稍后可从工作台创建分身。",12));
  finish=TwinSettingsUi.Button("完成初始化",true);finish.Margin=new Thickness(12,0,0,0);finish.VerticalAlignment=VerticalAlignment.Center;
  hint=TwinSettingsUi.Text("请先安装并登录 Codex 桌面，然后按顺序连接。",12);hint.VerticalAlignment=VerticalAlignment.Center;var footer=new DockPanel{Margin=new Thickness(28,12,28,20)};DockPanel.SetDock(finish,Dock.Right);footer.Children.Add(finish);
  footer.Children.Add(hint);
  var layout=new DockPanel();DockPanel.SetDock(footer,Dock.Bottom);layout.Children.Add(footer);
  layout.Children.Add(new ScrollViewer{Content=body,VerticalScrollBarVisibility=ScrollBarVisibility.Auto});dialog.Content=layout;
  dialog.Loaded+=delegate{Run("snapshot",20000);};
  codex.Click+=delegate{Run("codex",120000);};dws.Click+=delegate{Run("dws",560000);};finish.Click+=delegate{Run("initialize",240000);};
  dialog.Closing+=delegate(object sender,System.ComponentModel.CancelEventArgs e){if(busy){e.Cancel=true;hint.Text="请等待本次连接完成或超时。";}};
  return dialog;
 }
 public void Show(){Build().ShowDialog();if(openBuilder)new TwinBuilderWindow(owner,root,false).Show();}
}
