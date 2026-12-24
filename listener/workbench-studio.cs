// Native workbench navigation and local presentation preferences.
// Service state and all message mutations remain in the existing controller.
public partial class TwinWorkbench {
 readonly string[] pages={"General","Policy","Allowlist","Execution","Connector","Builder","About"};
 readonly string[] titles={"通用","对外回复","回复白名单","执行权限","模型与连接","构建分身","关于"};
 readonly List<int> history=new List<int>{0};
 int pageIndex;
 Window embedded;
 bool changingPage;
 string configStamp="";
 void BindSettings(){
  for(int i=0;i<pages.Length;i++){
   int page=i;Find<Button>(pages[i]+"Button").Click+=delegate{NavigateSettings(page);};
  }
  Find<Button>("PrevSetting").Click+=delegate{if(pageIndex==0)ResumeConversation();else NavigateSettings(history[pageIndex-1],-1);};
  Find<Button>("NextSetting").Click+=delegate{if(pageIndex+1<history.Count)NavigateSettings(history[pageIndex+1],1);};
  Find<Button>("AudienceLink").Click+=delegate{NavigateSettings(2);};
  Find<Button>("PermissionLink").Click+=delegate{NavigateSettings(3);};
  foreach(string link in new[]{"ModelLink","EffortLink"})Find<Button>(link).Click+=delegate{NavigateSettings(4);};
  Find<CheckBox>("AutoRespond").Click+=delegate{
   if(!Preview)SetAiPaused(Find<CheckBox>("AutoRespond").IsChecked!=true);
   RefreshControl();
  };
  var search=Find<TextBox>("SettingsSearch");
  Find<Button>("ClearSettingsSearch").Click+=delegate{search.Clear();search.Focus();};
  search.TextChanged+=delegate{
   string q=search.Text.Trim();bool found=false;
   for(int i=0;i<pages.Length;i++){
    bool show=Matches(titles[i]+(i==0?" DWS 钉钉 自动回复 版本同步 连接状态":i==4?" 模型 推理强度 Codex":i==2?" 人员 群聊":""),q);
    Find<Button>(pages[i]+"Button").Visibility=show?Visibility.Visible:Visibility.Collapsed;found|=show;
   }
   Find<Border>("GeneralRule").Visibility=Find<Border>("ConnectorRule").Visibility=q.Length==0?Visibility.Visible:Visibility.Collapsed;
   Find<TextBlock>("NoSetting").Visibility=found?Visibility.Collapsed:Visibility.Visible;
  };
  search.KeyDown+=delegate(object sender,KeyEventArgs e){
   if(e.Key!=Key.Enter)return;
   for(int i=0;i<pages.Length;i++)if(Find<Button>(pages[i]+"Button").Visibility==Visibility.Visible){NavigateSettings(i);break;}
  };
 }
 void GeneralState(){
  var toggle=Find<CheckBox>("AutoRespond");
  bool draft=S(serviceView.Status,"mode")=="draft_only";
  toggle.IsChecked=!draft&&!serviceView.AiPaused;
  toggle.IsEnabled=!Preview&&!draft&&serviceView.AiControlError.Length==0&&serviceView.CanReply;
  toggle.ToolTip=draft?"当前仅生成草稿":serviceView.CanReply?"暂停或恢复全部会话的分身回复":"请先启动监听";
  string state=Find<TextBlock>("ModeText").Text;
  Text("OwnerState",state=="分身运行中"?"运行中":state);
  Text("NetworkValue",serviceView.State=="监听已连接"?"已连接":serviceView.State);
  Text("DwsValue",S(serviceView.Status,"dws_version","待核验"));
  Text("BuildInfo","版本 "+S(D(serviceView.Status.ContainsKey("build")?serviceView.Status["build"]:null),"version","待核验"));
  if(Preview)return;
  try{
   var file=new FileInfo(Path.Combine(Root,"config.json"));
   string stamp=file.LastWriteTimeUtc.Ticks+"-"+file.Length;
   if(stamp==configStamp)return;
   var cfg=Read(file.FullName);
   string self=S(cfg,"self_user_id"),name="";
   if(cfg.ContainsKey("allowlist"))foreach(var value in (IEnumerable)cfg["allowlist"]){
    if(self.Length>0&&S(D(value),"user_id")==self){name=S(D(value),"name");break;}
   }
   Text("OwnerName",(name.Length>0?name:"我")+"的数字分身");
   var policy=D(cfg.ContainsKey("execution_policy")?cfg["execution_policy"]:null);
   string mode=S(policy,"mode","legacy");
   Text("PermissionValue",mode=="readonly"?"只读":mode=="approve_writes"?"写入需批准":mode=="legacy"?"自定义":"待核验");
   Text("AudienceValue",S(cfg,"global_dialogue_enabled")=="True"?"全局对话":"人员与群聊");
   configStamp=stamp;
  }catch{Text("PermissionValue","待核验");Text("AudienceValue","待核验");Text("OwnerName","我的数字分身");}
 }
 void NavigateSettings(int next,int step=0){
  if(changingPage)return;
  if(next==4&&!Preview&&!File.Exists(Path.Combine(Root,"config.json"))){new OnboardingWindow(Root,window).Show();return;}
  if(next==history[pageIndex]&&embedded!=null)return;
  var host=Find<Border>("SettingsHost");
  changingPage=true;
  try{
   // Respect the page's existing busy and unsaved-change guards.
   if(embedded!=null){embedded.Close();if(embedded!=null)return;}
   if(step!=0)pageIndex+=step;
   else if(history[pageIndex]!=next){
    history.RemoveRange(pageIndex+1,history.Count-pageIndex-1);
    history.Add(next);if(history.Count>32)history.RemoveAt(0);pageIndex=history.Count-1;
   }
   Find<Button>("NextSetting").IsEnabled=pageIndex+1<history.Count;
   Find<Button>("PrevSetting").ToolTip=pageIndex==0?"返回工作台":"后退";
   Text("SettingsTitle",titles[next]);
   for(int i=0;i<pages.Length;i++){
    var b=Find<Button>(pages[i]+"Button");
    b.Background=next==i?B("#007AFF"):Brushes.Transparent;
    b.Foreground=next==i?Brushes.White:B("#161618");
    b.FontWeight=next==i?FontWeights.SemiBold:FontWeights.Normal;
    System.Windows.Automation.AutomationProperties.SetItemStatus(b,next==i?"当前页面":"");
   }
   Find<ScrollViewer>("GeneralPage").Visibility=next==0?Visibility.Visible:Visibility.Collapsed;
   Find<Grid>("PolicyPage").Visibility=next==1?Visibility.Visible:Visibility.Collapsed;
   Find<StackPanel>("AboutPage").Visibility=next==6?Visibility.Visible:Visibility.Collapsed;
   host.Visibility=next>=2&&next<=5?Visibility.Visible:Visibility.Collapsed;
   if(next==0)GeneralState();
   if(next==1&&replyPolicyVersion.Length==0&&!Preview)ReplyPolicyCall(false);
   if(next==2)embedded=new AllowlistWindow(Root,window,Preview).Build();
   if(next==3)embedded=new ExecutionWindow(Root,window,Preview).Build();
   if(next==4)embedded=new ConnectorWindow(Root,window,Preview).Build();
   if(next==5)embedded=new TwinBuilderWindow(window,Root,Preview).Build();
   if(embedded!=null){
    var body=(FrameworkElement)embedded.Content;embedded.Content=null;host.Child=body;
    embedded.Closed+=delegate{
     host.Child=null;embedded=null;
     if(!changingPage&&!exit)NavigateSettings(0);
    };
   }
  }finally{changingPage=false;}
 }
 readonly List<string> pinned=new List<string>();
 string pinStamp="";
 void BindStudio(){
  BindSettings();
  if(!Preview)try{
   var saved=Read(Path.Combine(Runtime,"workbench-pins.json"));
   pinned.AddRange(((IEnumerable)saved["keys"]).Cast<object>().Select(x=>x.ToString()).Distinct().Take(3));
  }catch{}
  Find<Button>("ModePicker").Click+=delegate{Find<ComboBox>("SendMode").IsDropDownOpen=true;};
  Find<Button>("FilterMenu").Click+=delegate{
   var panel=Find<Border>("Segments");
   panel.Visibility=panel.Visibility==Visibility.Visible?Visibility.Collapsed:Visibility.Visible;
   Find<Button>("FilterMenu").ToolTip=panel.Visibility==Visibility.Visible?"收起筛选":"筛选会话";
  };
  Find<Button>("MoreButton").Click+=delegate{ContactMenu(Find<Button>("MoreButton"));};
  Find<Button>("ContactInfo").Click+=delegate{ContactMenu(Find<Button>("ContactInfo"));};
 }
 void ContactMenu(Button source){
  var row=Find<ListBox>("MessageList").SelectedItem as MessageView;
  if(row==null)return;
  var menu=new ContextMenu{PlacementTarget=source,Placement=System.Windows.Controls.Primitives.PlacementMode.MousePoint};
  menu.Items.Add(new MenuItem{Header=row.Sender+"  ·  "+(String.IsNullOrEmpty(row.ContextLabel)?row.ChannelLabel:row.ContextLabel),IsEnabled=false});
  bool fixedItem=pinned.Contains(row.Key);
  var pin=new MenuItem{Header=fixedItem?"取消固定":"固定到常用会话",IsEnabled=!Preview&&(fixedItem||pinned.Count<3)};
  pin.ToolTip="最多固定三个常用会话，空位按消息量补齐";
  pin.Click+=delegate{
   var updated=pinned.Where(k=>k!=row.Key).ToList();if(!fixedItem)updated.Insert(0,row.Key);
   try{SaveHostReceipt(Path.Combine(Runtime,"workbench-pins.json"),new{keys=updated});pinned.Clear();pinned.AddRange(updated);Favorites();}
   catch{Text("ActionHint","无法保存常用会话");}
  };
  menu.Items.Add(pin);
  var choose=new MenuItem{Header="设置本地头像…",IsEnabled=!Preview};menu.Items.Add(choose);
  choose.Click+=delegate{
   var picker=new Microsoft.Win32.OpenFileDialog{Filter="图片|*.jpg;*.jpeg;*.png",Title="选择本机头像"};
   if(picker.ShowDialog(window)!=true)return;
   try{
    var file=new FileInfo(picker.FileName);
    if(file.Length>10*1024*1024)throw new InvalidDataException();
    var bitmap=AvatarImage(file.FullName);
    var path=PortraitPath(row.Key);Directory.CreateDirectory(Path.GetDirectoryName(path));
    var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));
    using(var output=File.Create(path))encoder.Save(output);
    pinStamp="";lastVersion="";
   }catch{Text("ActionHint","图片无法使用，请选择 10 MB 以内的 PNG 或 JPG");}
  };
  var reset=new MenuItem{Header="恢复钉钉头像",IsEnabled=!Preview&&File.Exists(PortraitPath(row.Key))};
  reset.Click+=delegate{try{File.Delete(PortraitPath(row.Key));lastVersion="";pinStamp="";}catch{Text("ActionHint","无法恢复头像");}};
  menu.Items.Add(reset);
  var mode=new MenuItem{Header=delegateMode?"改为本人回复":"改为分身代发"};
  mode.Click+=delegate{if(selectedKey==row.Key)Find<ComboBox>("SendMode").SelectedIndex=delegateMode?0:1;};
  menu.Items.Add(mode);menu.IsOpen=true;
 }
 static string PortraitPath(string key){
  using(var hash=System.Security.Cryptography.SHA256.Create()){
   string id=BitConverter.ToString(hash.ComputeHash(System.Text.Encoding.UTF8.GetBytes(key))).Replace("-","");
   return Path.Combine(Runtime,"portraits",id+".png");
  }
 }
 static BitmapImage AvatarImage(string path){
  using(var input=File.OpenRead(path)){
   var image=new BitmapImage();image.BeginInit();image.CacheOption=BitmapCacheOption.OnLoad;
   image.StreamSource=input;image.DecodePixelWidth=128;image.EndInit();image.Freeze();return image;
  }
 }
 readonly Dictionary<string,Tuple<long,Brush>> portraits=new Dictionary<string,Tuple<long,Brush>>();
 void ReadPortrait(MessageView row){
  if(Preview||String.IsNullOrEmpty(row.Key))return;
  try{
   var info=new FileInfo(PortraitPath(row.Key));
   if(!info.Exists&&row.Channel=="direct")info=new FileInfo(DwsPortraitPath(row.Key));
   if(!info.Exists)return;
   Tuple<long,Brush> prior;
   if(!portraits.TryGetValue(row.Key,out prior)||prior.Item1!=info.LastWriteTimeUtc.Ticks){
    var photo=new ImageBrush(AvatarImage(info.FullName)){Stretch=Stretch.UniformToFill};photo.Freeze();
    prior=Tuple.Create(info.LastWriteTimeUtc.Ticks,(Brush)photo);portraits[row.Key]=prior;
   }
   row.Photo=prior.Item2;
  }catch{}
 }
 static string DwsPortraitPath(string key){
  return Path.Combine(Runtime,"portraits","dws",Path.GetFileNameWithoutExtension(PortraitPath(key))+".img");
 }
 string[] visiblePeers=new string[0];
 readonly Dictionary<string,DateTime> portraitDue=new Dictionary<string,DateTime>();
 bool fetchingPhotos;
 DateTime nextPhotos;
 void UpdatePortraits(){
  var now=DateTime.UtcNow;
  if(Preview||fetchingPhotos||now<nextPhotos||!window.IsVisible||window.WindowState==WindowState.Minimized||
    !serviceView.CanReply||!VisibleInbox())return;
  nextPhotos=now.AddSeconds(4);
  var wanted=new[]{selectedKey}.Concat(visiblePeers).Distinct();
  var keys=new List<string>();
  foreach(var key in wanted){
   if(String.IsNullOrEmpty(key)||!messages.Any(m=>m.Key==key&&m.Channel=="direct"))continue;
   DateTime due;if(portraitDue.TryGetValue(key,out due)&&due>now)continue;
   if(File.Exists(PortraitPath(key)))continue;
   var file=new FileInfo(DwsPortraitPath(key));
   if(file.Exists&&file.LastWriteTimeUtc>now.AddDays(-1)){portraitDue[key]=file.LastWriteTimeUtc.AddDays(1);continue;}
   keys.Add(key);if(keys.Count==2)break;
  }
  if(keys.Count==0)return;
  fetchingPhotos=true;
  ThreadPool.QueueUserWorkItem(delegate{
   bool failed=true;
   try{
    var result=TwinSettingsUi.Call(Root,"dws_portraits.py",new{keys=keys},90000);
    failed=Convert.ToInt32(result["failed"])>0;
   }catch{}
   if(window.Dispatcher.HasShutdownStarted)return;
   window.Dispatcher.BeginInvoke(new Action(delegate{
    fetchingPhotos=false;
    nextPhotos=DateTime.UtcNow.AddSeconds(failed?60:3);
    foreach(var key in keys){
     portraitDue[key]=DateTime.UtcNow.AddHours(failed?1:6);
     var row=messages.FirstOrDefault(m=>m.Key==key);
     if(row!=null)ReadPortrait(row);
    }
    pinStamp="";Favorites();
   }));
  });
 }
 bool VisibleInbox(){return Find<Grid>("Workspace").Visibility==Visibility.Visible;}
 void Favorites(){
#if WEBVIEW
  if(nativeFrame!=null)return;
#endif
  var panel=Find<System.Windows.Controls.Primitives.UniformGrid>("Favorites");
  var top=messages.OrderBy(m=>pinned.Contains(m.Key)?pinned.IndexOf(m.Key):3).ThenByDescending(m=>m.Timeline.Count).Take(3).ToList();
  panel.Visibility=messages.Count>=4&&!activeOnly&&!pendingOnly&&Find<TextBox>("SearchBox").Text.Length==0?Visibility.Visible:Visibility.Collapsed;
  var stamp=Json.Serialize(top.Select(m=>new{m.Key,m.Sender,m.Channel,pin=pinned.Contains(m.Key)}).ToList());
  if(stamp==pinStamp)return;pinStamp=stamp;panel.Children.Clear();
  foreach(var item in top){
   var key=item.Key;var stack=new StackPanel();
   var circle=new Border{Width=64,Height=64,CornerRadius=new CornerRadius(32),Background=item.AvatarBrush};
   if(item.Photo==null)circle.Child=new TextBlock{Text=item.Initial,HorizontalAlignment=HorizontalAlignment.Center,VerticalAlignment=VerticalAlignment.Center,FontFamily=new FontFamily("Segoe MDL2 Assets"),Foreground=B("#68768B"),FontSize=23,FontWeight=FontWeights.SemiBold};
   stack.Children.Add(circle);
   stack.Children.Add(new TextBlock{Text=item.Sender,FontSize=13,TextAlignment=TextAlignment.Center,TextTrimming=TextTrimming.CharacterEllipsis,Margin=new Thickness(0,7,0,1)});
   var b=new Button{Style=(Style)window.Resources["Quiet"],Content=stack,HorizontalContentAlignment=HorizontalAlignment.Stretch,Padding=new Thickness(3),ToolTip=(pinned.Contains(key)?"已固定 · ":"常用 · ")+item.Sender};
   b.Click+=delegate{
    var live=messages.FirstOrDefault(m=>m.Key==key);if(live==null)return;
    var list=Find<ListBox>("MessageList");if(!list.Items.Contains(live))return;
    list.SelectedItem=live;list.ScrollIntoView(live);OpenDetail(false);
   };
   panel.Children.Add(b);
  }
 }
}
