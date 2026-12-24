// Local-only WebView2 presentation. The native controller owns all business actions.
public partial class TwinWorkbench {
 [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd,int attribute,ref int value,int length);
 [DllImport("user32.dll")] static extern bool GetClientRect(IntPtr hwnd,out System.Drawing.Rectangle bounds);
 WebSurface web;
 Border nativeFrame;
 void PrepareWebHost(){
  // Keep the named controls as state, but never present a WPF text frame
  // under the browser, even during initial navigation or a DPI change.
  nativeFrame=Find<Border>("WindowFrame");
  window.Content=new Border();
  nativeFrame.Visibility=Visibility.Collapsed;
 }
 bool FrameDetached(){
  return nativeFrame!=null&&nativeFrame.Visibility==Visibility.Collapsed&&
   nativeFrame.Parent==null&&PresentationSource.FromVisual(nativeFrame)==null&&
   window.Content is Border&&((Border)window.Content).Child==null;
 }
 void OpenWeb(){
  try{web=new WebSurface(this);web.Start();}
  catch(Exception error){WebFailure(error);}
 }
 void PushWeb(){if(web!=null)try{web.Push();}catch(Exception error){WebFailure(error);}}
 void WebFailure(Exception error){
  var old=web;web=null;
  try{if(old!=null)old.Dispose();}catch{}
  string detail="工作台未能加载，请检查 WebView2 运行时和应用文件。后台监听状态未改变。";
  try{
   SaveHostReceipt(Path.Combine(Runtime,"workbench-renderer.json"),new{pid=Process.GetCurrentProcess().Id,engine="WebView2",state="failed",nativeDetached=FrameDetached(),error=error.GetType().Name,code=error.HResult});
   if(Preview)File.WriteAllText(Path.Combine(Runtime,"error.log"),error.ToString());
   else HostReceipt("failed",detail);
  }catch{}
  if(Preview){Application.Current.Shutdown(2);return;}
  window.Dispatcher.BeginInvoke(new Action(delegate{
   if(exit)return;
   exit=true;
   if(StartupReceipt.Length==0&&window.ShowActivated)Forms.MessageBox.Show(detail,"数字分身",Forms.MessageBoxButtons.OK,Forms.MessageBoxIcon.Error);
   window.Close();
  }));
 }
 static int RenderWeb(string folder){
  Preview=true;WorkbenchMotion.Suppress=true;Runtime=folder;Directory.CreateDirectory(folder);
  var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
  var host=new TwinWorkbench{window=LoadWindow(),controller=new ListenerController(Root,Runtime)};
  host.PrepareWebHost();host.BindMessageControls();SeedExample(host);
  host.messages[0].Targets.Add(new ReplyTarget{Label="陈晓：收到，那就周五见。",Key="demo"});
  host.Filter();host.OpenDetail(false);
  host.Text("ModeText","分身运行中");host.Text("StateText","监听已连接");host.Text("ActionHint","");
  host.Text("OwnerName","我的数字分身");host.Text("OwnerState","运行中");host.Text("NetworkValue","已连接");host.Text("DwsValue","1.0.72");
  host.Text("PermissionValue","写入需批准");host.Text("ModelValue","gpt-6.3-astra");host.Text("EffortValue","medium");
  host.Find<CheckBox>("AutoRespond").IsChecked=true;host.Find<CheckBox>("AutoRespond").IsEnabled=true;
  new System.Windows.Interop.WindowInteropHelper(host.window).EnsureHandle();
  app.Dispatcher.BeginInvoke(new Action(host.OpenWeb));return app.Run();
 }
 sealed class WebSurface {
  readonly TwinWorkbench host;
  readonly Window window;
  CoreWebView2Controller view;
  CoreWebView2 core;
  IntPtr handle;
  bool ready,disposed,acrylic;
  string last="";
  readonly JavaScriptSerializer webJson=new JavaScriptSerializer{MaxJsonLength=64000000};
  public WebSurface(TwinWorkbench owner){host=owner;window=owner.window;}
  public async void Start(){
   try{
    handle=new System.Windows.Interop.WindowInteropHelper(window).Handle;
    CoreWebView2Environment.SetLoaderDllFolderPath(Path.Combine(Root,"webview2"));
    var profile=Path.Combine(Preview?Runtime:Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"DigitalTwin","WorkbenchWeb");
    var env=await CoreWebView2Environment.CreateAsync(null,profile,null);
    if(disposed)return;
    view=await env.CreateCoreWebView2ControllerAsync(handle);
    if(disposed){view.Close();return;}
    view.DefaultBackgroundColor=System.Drawing.Color.White;
    core=view.CoreWebView2;
    core.Settings.AreDevToolsEnabled=false;core.Settings.AreHostObjectsAllowed=false;
    core.Settings.AreDefaultContextMenusEnabled=false;core.Settings.AreBrowserAcceleratorKeysEnabled=false;
    core.Settings.IsNonClientRegionSupportEnabled=true;
    core.Settings.IsZoomControlEnabled=false;core.Settings.IsPinchZoomEnabled=false;
    core.Settings.IsPasswordAutosaveEnabled=false;core.Settings.IsGeneralAutofillEnabled=false;
    core.NewWindowRequested+=(s,e)=>e.Handled=true;
    core.PermissionRequested+=(s,e)=>e.State=CoreWebView2PermissionState.Deny;
    bool initial=true;core.NavigationStarting+=(s,e)=>{e.Cancel=!initial;initial=false;};
    core.ProcessFailed+=(s,e)=>{if(!disposed&&e.ProcessFailedKind==CoreWebView2ProcessFailedKind.RenderProcessExited)host.WebFailure(new InvalidOperationException("renderer exited"));};
    core.WebMessageReceived+=Receive;
    window.SizeChanged+=Resize;window.LocationChanged+=Move;window.Closed+=Closed;
    if(!Preview)System.Windows.Interop.HwndSource.FromHwnd(handle).AddHook(ClientSize);
    view.IsVisible=false;Resize(null,null);
    core.NavigateToString(File.ReadAllText(Path.Combine(Root,"workbench.html")));
    await Task.Delay(9000);
    if(!ready&&!disposed)throw new TimeoutException("renderer startup");
   }catch(Exception error){if(!disposed)host.WebFailure(error);}
  }
  bool resizing;
  IntPtr ClientSize(IntPtr hwnd,int message,IntPtr wp,IntPtr lp,ref bool handled){
   // Snap, restore and DPI transitions can change the client even when
   // WPF reports the same layout size. Sample the final physical bounds.
   if(!disposed&&!resizing&&(message==5||message==0x02E0||message==0x0047)){
    resizing=true;
    window.Dispatcher.BeginInvoke(new Action(delegate{
     resizing=false;if(!disposed)Resize(null,null);
    }),DispatcherPriority.Render);
   }
   return IntPtr.Zero;
  }
  void Resize(object sender,SizeChangedEventArgs e){
   System.Drawing.Rectangle rect;
   if(view!=null&&GetClientRect(handle,out rect)){
    if(Preview){view.ShouldDetectMonitorScaleChanges=false;view.RasterizationScale=1;rect=new System.Drawing.Rectangle(0,0,1000,796);}
    if(!Preview&&window.WindowState==WindowState.Normal){
     // A full-size child HWND consumes the parent's non-client resize area.
     var source=System.Windows.Interop.HwndSource.FromHwnd(handle);
     double scale=source.CompositionTarget.TransformToDevice.M11;
     int edge=(int)Math.Ceiling(5*scale);
     rect.Inflate(-edge,-edge);
    }
    if(rect.Width>0&&rect.Height>0&&view.Bounds!=rect)view.Bounds=rect;
   }
  }
  void Move(object sender,EventArgs e){if(view!=null)view.NotifyParentWindowPositionChanged();}
  void Closed(object sender,EventArgs e){Dispose();}
  public void Dispose(){
   disposed=true;
   var source=System.Windows.Interop.HwndSource.FromHwnd(handle);
   if(!Preview&&source!=null&&!source.IsDisposed)source.RemoveHook(ClientSize);
   window.SizeChanged-=Resize;window.LocationChanged-=Move;window.Closed-=Closed;
   if(view!=null){view.Close();view=null;}
  }
  void StyleWindowEdge(){
   System.Windows.Shell.WindowChrome.GetWindowChrome(window).GlassFrameThickness=new Thickness(-1);
   window.Background=Brushes.Transparent;
   var source=System.Windows.Interop.HwndSource.FromHwnd(handle);
   source.CompositionTarget.BackgroundColor=Colors.Transparent;
   int mode=3,rounded=2,light=0;
   DwmSetWindowAttribute(handle,20,ref light,4);DwmSetWindowAttribute(handle,33,ref rounded,4);
   acrylic=DwmSetWindowAttribute(handle,38,ref mode,4)==0;
   if(!host.FrameDetached())throw new InvalidOperationException("Native text layer still attached");
  }
  async void Receive(object sender,CoreWebView2WebMessageReceivedEventArgs e){
   if(disposed||e.Source!="about:blank")return;
   try{
    var msg=Json.Deserialize<Dictionary<string,object>>(e.TryGetWebMessageAsString());
    if(!ready&&S(msg,"op")=="ready"){
     ready=true;StyleWindowEdge();Push();view.IsVisible=true;
     SaveHostReceipt(Path.Combine(Runtime,"workbench-renderer.json"),new{engine="WebView2",state="ready",pid=Process.GetCurrentProcess().Id,edgeAcrylic=acrylic,nativeDetached=host.FrameDetached(),opaque=view.DefaultBackgroundColor.A==255,font=S(msg,"font"),at=DateTimeOffset.Now.ToString("o")});
     if(Preview)await Examples();
     else{
      if(StartupReceipt.Length>0)host.ConfirmShown(StartupReceipt);
      if(!File.Exists(Path.Combine(Root,"config.json")))window.Dispatcher.BeginInvoke(new Action(delegate{new OnboardingWindow(Root,window).Show();}));
     }
    }else if(ready&&!Preview&&S(msg,"op")=="photos"){
     try{SaveHostReceipt(Path.Combine(Runtime,"workbench-photos.json"),new{pid=Process.GetCurrentProcess().Id,loaded=Index(msg,"loaded"),total=Index(msg,"total")});}catch(IOException){}
    }else if(ready&&!Preview){
     // Leave the WebView callback before opening a modal native dialog.
     window.Dispatcher.BeginInvoke(new Action(delegate{
      if(disposed)return;
      try{host.WebCommand(msg);if(S(msg,"op")!="draft"&&!(S(msg,"op")=="field"&&S(msg,"typing")=="True")){last="";Push();}}
      catch(Exception ex){host.WebFailure(ex);}
     }));
    }
   }catch(Exception error){if(!disposed)host.WebFailure(error);}
  }
  public void Push(){
   if(!ready||disposed)return;
   var state=webJson.Serialize(host.WebState());
   if(last==state)return;
   core.PostWebMessageAsJson(state);last=state;
  }
  async Task Shot(string name){
   if(!host.FrameDetached()||view.DefaultBackgroundColor.A!=255)throw new Exception("Unexpected text underlay");
   Push();await Task.Delay(420);
   var report=await core.ExecuteScriptAsync("window.checkLayout()");
   if(report=="null"||report.Contains("\"error\":true")||!report.Contains("\"page\":"))throw new Exception(name+report);
   File.WriteAllText(Path.Combine(Runtime,name+".json"),report);
   using(var stream=File.Create(Path.Combine(Runtime,name+".png")))await core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,stream);
  }
  async Task Small(string name,int width,int height,bool list,double scale=1){
   view.RasterizationScale=scale;
   view.Bounds=new System.Drawing.Rectangle(0,0,width,height);
   await Task.Delay(130);
   await core.ExecuteScriptAsync(list?"pane(true)":"pane(false)");
   await Shot(name);
  }
  async Task Examples(){
   await Shot("home");
   // Replace the previous chat and verify that no old message survives.
   await core.ExecuteScriptAsync("document.querySelector('#flow').scrollTop=0");
   var list=host.Find<ListBox>("MessageList");
   list.SelectedIndex=1;
   await Shot("cleared");
   if(await core.ExecuteScriptAsync("document.querySelectorAll('.bubble').length===0 && !document.querySelector('#flow').innerText.includes('评审')")!="true")throw new Exception("Stale timeline");
   list.SelectedIndex=0;
   await Shot("returned");
   if(await core.ExecuteScriptAsync("document.querySelectorAll('.out .caption').length===2 && getComputedStyle(document.querySelector('.bubble')).fontSize==='13px' && getComputedStyle(document.querySelector('.chat time')).fontSize==='11px'")!="true")throw new Exception("web typography");
   await Small("phone",439,486,false);
   if(await core.ExecuteScriptAsync("document.querySelector('#grow').getBoundingClientRect().width>0 && document.querySelector('#compactBack').getBoundingClientRect().width>0")!="true")throw new Exception("missing resize controls");
   await core.ExecuteScriptAsync("document.querySelector('#compactBack').click()");
   await Shot("list");
   if(await core.ExecuteScriptAsync("document.querySelector('.chat').getBoundingClientRect().width>0 && document.querySelector('main').offsetWidth===0")!="true")throw new Exception("missing compact list");
   await core.ExecuteScriptAsync("document.querySelector('.chat').click()");
   if(await core.ExecuteScriptAsync("document.querySelector('#send').offsetWidth>0")!="true")throw new Exception("missing compact reply");
   await Small("minimum",350,350,false);
   await Small("minimum-list",350,350,true);
   await Small("landscape",674,360,false);
   await Small("split",720,500,false);
   await Small("narrow",719,500,false);
   await Small("restored",1120,780,false);
   if(await core.ExecuteScriptAsync("document.querySelector('aside').offsetWidth>0 && document.querySelector('#send').offsetWidth>0 && document.querySelector('.lights').offsetWidth>0")!="true")throw new Exception("restore panes");
   await Small("dpi125",1250,995,false,1.25);
   await Small("dpi150",1500,1194,false,1.5);
   await Small("scaled",878,972,false,2);
   view.RasterizationScale=1;view.Bounds=new System.Drawing.Rectangle(0,0,1000,796);
   // Exercise the same scoped controller commands without sending or writing settings.
   var fixture=host.messages[0];
   var command=new Dictionary<string,object>{{"page","chat"},{"tab",0},{"key",fixture.Key},{"agent",true},{"op","draft"},{"value","代发示例"}};
   host.WebCommand(command);command["op"]="mode";command["index"]=0;host.WebCommand(command);
   if(host.delegateMode||host.Find<TextBox>("ReplyInput").Text!="")throw new Exception("draft isolation");
   command["op"]="draft";command["value"]="stale";host.WebCommand(command);
   if(host.Find<TextBox>("ReplyInput").Text!="")throw new Exception("stale mode");
   command["agent"]=false;command["op"]="mode";command["index"]=1;host.WebCommand(command);
   if(host.Find<TextBox>("ReplyInput").Text!="代发示例")throw new Exception("draft lost");
   host.Find<TextBox>("ReplyInput").Clear();host.Text("ActionHint","");
   fixture.Approvals.Add(new Dictionary<string,object>{{"id","offline-only"},{"method","item/commandExecution/requestApproval"},{"turn_id","fixture"},{"reason","更新项目记录前，需要确认这次操作的范围。"},{"command","更新已选项目的跟进记录"}});
   host.RenderApprovals(fixture);await Shot("approval");
   await Small("small-approval",439,486,false);
   view.Bounds=new System.Drawing.Rectangle(0,0,1000,796);
   fixture.Approvals.Clear();host.RenderApprovals(null);
   view.Bounds=new System.Drawing.Rectangle(0,0,900,620);await Shot("compact");
   view.Bounds=new System.Drawing.Rectangle(0,0,1000,796);
   host.ShowSettings(true);
   host.Text("NetworkValue","已连接");host.Text("DwsValue","1.0.72");host.Find<CheckBox>("AutoRespond").IsEnabled=true;
   await Shot("settings");
   await Small("preferences",439,486,false);
   await Small("directory",439,486,true);
   view.Bounds=new System.Drawing.Rectangle(0,0,1000,796);
   for(int i=1;i<host.pages.Length;i++){host.NavigateSettings(i);await Shot(host.pages[i]);
    await Small("small-"+host.pages[i],375,440,false);
    view.Bounds=new System.Drawing.Rectangle(0,0,1000,796);
   }
   host.ShowOwnerBoard(true);await Shot("board");await Small("small-board",439,486,false);
   Dispose();if(!host.FrameDetached())throw new Exception("Unexpected second workbench");
   Application.Current.Shutdown(0);
  }
 }
 // Only controls present on the current page can receive a web event.
 int webId;
 readonly System.Runtime.CompilerServices.ConditionalWeakTable<FrameworkElement,Tuple<int>> webKeys=new System.Runtime.CompilerServices.ConditionalWeakTable<FrameworkElement,Tuple<int>>();
 readonly Dictionary<int,FrameworkElement> webControls=new Dictionary<int,FrameworkElement>();
 readonly Dictionary<string,string> webImages=new Dictionary<string,string>();
 readonly System.Runtime.CompilerServices.ConditionalWeakTable<BitmapSource,string> webBitmaps=new System.Runtime.CompilerServices.ConditionalWeakTable<BitmapSource,string>();
 string Png(BitmapSource source){
  return webBitmaps.GetValue(source,delegate(BitmapSource image){
   var png=new PngBitmapEncoder();png.Frames.Add(BitmapFrame.Create(image));
   using(var stream=new MemoryStream()){png.Save(stream);return "data:image/png;base64,"+Convert.ToBase64String(stream.ToArray());}
  });
 }
 string Picture(MessageView row){
  if(row.Photo==null)return "";
  return webBitmaps.GetValue((BitmapSource)((ImageBrush)row.Photo).ImageSource,delegate(BitmapSource image){
   var jpg=new JpegBitmapEncoder{QualityLevel=88};jpg.Frames.Add(BitmapFrame.Create(image));
   using(var stream=new MemoryStream()){jpg.Save(stream);return "data:image/jpeg;base64,"+Convert.ToBase64String(stream.ToArray());}
  });
 }
 IEnumerable<object> Pictures(Dictionary<string,object> item){
  if(!item.ContainsKey("images"))yield break;
  foreach(var value in (IEnumerable)item["images"]){
   string path=Convert.ToString(value),src="";
   try{
    if(!webImages.TryGetValue(path,out src)){
     src=Png(ReadImage(path,320));if(webImages.Count>=48)webImages.Clear();webImages[path]=src;
    }
   }catch{src="";}
   yield return src;
  }
 }
 static string Caption(object v){
  if(v is TextBlock)return ((TextBlock)v).Text;
  if(v is TabItem)return Caption(((TabItem)v).Header);
  if(v is ContentControl)return Caption(((ContentControl)v).Content);
  if(v is Panel)return String.Join(" ",((Panel)v).Children.Cast<object>().Select(Caption));
  if(v==null)return "";
  var property=v.GetType().GetProperty("Label");
  return Convert.ToString(property==null?v:property.GetValue(v,null));
 }
 object Form(object node){
  var f=node as FrameworkElement;
  if(f==null||f.Visibility!=Visibility.Visible)return null;
  if(f is Border)return Form(((Border)f).Child);
  if(f is ScrollViewer)return Form(((ScrollViewer)f).Content);
  if(f is Panel){
   var p=(Panel)f;
   var nodes=p.Children.Cast<UIElement>();
   bool docked=p is DockPanel&&nodes.Any(child=>DockPanel.GetDock(child)==Dock.Bottom);
   if(docked)nodes=nodes.OrderBy(child=>DockPanel.GetDock(child)==Dock.Bottom?1:0);
   var children=nodes.Select(Form).Where(c=>c!=null).ToArray();
   if(children.Length==0)return null;
   bool horizontal=f is WrapPanel||(f is DockPanel&&!docked)||(f is StackPanel&&((StackPanel)f).Orientation==Orientation.Horizontal);
   return new{kind=horizontal?"row":"stack",children=children};
  }
  if(f is TextBlock){
   var t=(TextBlock)f;if(String.IsNullOrEmpty(t.Text)||(WebPage()=="settings"&&t.Text==titles[history[pageIndex]]))return null;
   return new{kind="label",text=t.Text,strong=t.FontWeight.ToOpenTypeWeight()>=600};
  }
  int id=webKeys.GetValue(f,unused=>Tuple.Create(++webId)).Item1;webControls[id]=f;
  bool off=!f.IsEnabled;var field=f as TextBox;
  if(field!=null)return new{kind=field.AcceptsReturn||field.IsReadOnly?"area":"input",id,off,text=field.Text,locked=field.IsReadOnly,limit=field.MaxLength,tip=Convert.ToString(f.ToolTip)};
  if(f is Expander){
   var exp=(Expander)f;return new{kind="expand",id,off,text=Caption(exp.Header),on=exp.IsExpanded,child=exp.IsExpanded?Form(exp.Content):null};
  }
  if(f is System.Windows.Controls.Primitives.ToggleButton){
   var check=(System.Windows.Controls.Primitives.ToggleButton)f;
   return new{kind=f is RadioButton?"radio":"check",id,off,on=check.IsChecked==true,text=Caption(check.Content)};
  }
  var select=f as System.Windows.Controls.Primitives.Selector;
  if(select!=null){
   var combo=f as ComboBox;var tabs=f as TabControl;
   return new{kind=tabs!=null?"tabs":f is ListBox?"list":combo!=null&&combo.IsEditable?"combo":"select",id,off,
    options=select.Items.Cast<object>().Select(Caption).ToArray(),index=select.SelectedIndex,text=combo==null?"":combo.Text,
    child=tabs==null?null:Form(tabs.SelectedContent)};
  }
  if(f is Button)return new{kind="button",id,off,text=Caption(f),tip=Convert.ToString(f.ToolTip)};
  if(f is ContentControl)return Form(((ContentControl)f).Content);
  return null;
 }
 string WebPage(){return Find<Grid>("SettingsPanel").Visibility==Visibility.Visible?"settings":Find<Grid>("OwnerBoard").Visibility==Visibility.Visible?"board":"chat";}
 string Txt(string key){return Find<TextBlock>(key).Text;}
 bool Visible(string name){return Find<FrameworkElement>(name).Visibility==Visibility.Visible;}
 static readonly string[] webButtons={"CloseButton","HideButton","MaxButton","PrevSetting","NextSetting","ChatsButton","OwnerBoardButton","SettingsButton","PauseAiButton","ReconnectButton","ServiceButton","StopConversationButton","StopReplyButton","DoneButton","MoreButton","BackToStream","AllFilter","PendingFilter","ActiveFilter","BoardAll","BoardTodo","BoardProgress","BoardDone"};
 object WebState(){
  webControls.Clear();var page=WebPage();int tab=history[pageIndex];
  var list=Find<ListBox>("MessageList");
  var row=page=="chat"?list.SelectedItem as MessageView:null;
  var target=Find<ComboBox>("ReplyTarget");
  var toggle=Find<CheckBox>("AutoRespond");
  var aux=new[]{"StateText","ModeText","ReceiveText","ScopeText","ModelText","HeartbeatText","ReplyActivityText","BoardCount","OwnerName","OwnerState","NetworkValue","DwsValue","PermissionValue","AudienceValue","ModelValue","EffortValue","BuildInfo","SettingsSummary","SyncValue","ActionHint","ListEmpty","ConversationActivityTitle","ConversationActivityDetail","ConversationStateText","DirectNotice","OwnerBoardHint","OwnerBoardSummary","BoardTitle","PageTitle"};
  return new{page,tab,titles,boardTab,maximized=window.WindowState==WindowState.Maximized,warning=connectionWarning,canVerify=serviceView.CanVerify,preview=Preview,today=DateTime.Now.ToString("MM-dd"),
   width=Find<ColumnDefinition>("SidebarColumn").Width.Value,
   text=aux.ToDictionary(n=>n,n=>Txt(n)),
   active=new[]{"ConversationActivity","ConversationStateBadge","DirectNotice","BackToStream"}.Where(Visible).ToArray(),
   buttons=webButtons.ToDictionary(n=>n,n=>{var b=Find<Button>(n);return new{off=!b.IsEnabled,label=b.Content as string,show=Visible(n)};}),
   filter=activeOnly?"ActiveFilter":pendingOnly?"PendingFilter":"AllFilter",
   rows=page!="chat"?null:list.Items.Cast<MessageView>().Select(m=>new{key=m.Key,name=m.Sender,initial=m.Initial,group=m.Channel=="group",preview=m.Preview,time=m.TimeLabel,attention=m.NeedsAttention,status=m.ShowStatus?m.ActivityLabel:"",photo=Picture(m)}).ToArray(),
   pins=messages.OrderBy(m=>pinned.Contains(m.Key)?pinned.IndexOf(m.Key):3).ThenByDescending(m=>m.Timeline.Count).Take(3).Select(m=>m.Key).ToArray(),
   token=S(D(Find<Button>("StopReplyButton").Tag),"reply_token"),key=selectedKey,agent=delegateMode,draft=Find<TextBox>("ReplyInput").Text,
   canSend=Find<Button>(delegateMode?"ProactiveButton":"SendButton").IsEnabled,
   targets=target.Items.Cast<ReplyTarget>().Select(t=>new{key=t.Key,text=t.Label}).ToArray(),target=target.SelectedIndex,
   timeline=row==null?null:row.Timeline.Select((i,index)=>new{index,dir=S(i,"direction"),body=S(i,"text"),label=S(i,"label"),quote=S(i,"quote"),attention=S(i,"attention")=="True",pictures=Pictures(i).ToArray(),image=S(i,"image_state")}).ToArray(),
   approval=row!=null?Form(window.FindName("ApprovalPanel")):null,concern=row!=null?Form(window.FindName("OwnerAttentionPanel")):null,
   counts=boardTabs.Select(b=>Txt(b+"Total")).ToArray(),
   board=page=="board"?Form(window.FindName("BoardScroll")):null,
   respond=toggle.IsChecked==true,respondOff=!toggle.IsEnabled,
   form=page!="settings"?null:Form(window.FindName(tab==1?"PolicyPage":tab==6?"AboutPage":"SettingsHost"))};
 }
 static int Index(Dictionary<string,object> m,string key){
  int result;return Int32.TryParse(S(m,key),out result)?result:-1;
 }
 void WebCommand(Dictionary<string,object> m){
  string op=S(m,"op"),name=S(m,"name"),value=S(m,"value");
  int index=Index(m,"index");
  if(S(m,"page")!=WebPage()||Index(m,"tab")!=history[pageIndex])return;
  if(op=="visible"){
   var keys=m.ContainsKey("keys")?m["keys"] as IEnumerable:null;
   if(keys!=null)visiblePeers=keys.Cast<object>().Take(32).Select(k=>Convert.ToString(k)).ToArray();
   return;
  }
  if(op=="size"){
   var col=Find<ColumnDefinition>("SidebarColumn");col.Width=new GridLength(Math.Max(col.MinWidth,Math.Min(index,col.MaxWidth)));return;
  }
  if(op=="search"){Find<TextBox>("SearchBox").Text=value;return;}
  var list=Find<ListBox>("MessageList");
  if(op=="select"){
   var live=list.Items.Cast<MessageView>().FirstOrDefault(i=>i.Key==value);
   if(live!=null){list.SelectedItem=live;OpenDetail(false);}return;
  }
  if(op=="settings"&&index>=0&&index<pages.Length&&WebPage()=="settings"){NavigateSettings(index);return;}
  if(op=="auto"&&WebPage()=="settings"&&history[pageIndex]==0){
   var toggle=Find<CheckBox>("AutoRespond");
   if(toggle.IsEnabled&&toggle.IsChecked!=(value=="1"))SetAiPaused(value!="1");return;
  }
  if(op=="verify"&&controller.Inspect().CanVerify){controller.Verify();RefreshControl();return;}
  if(op=="button"&&webButtons.Contains(name)){
   if(name=="SettingsButton"||name=="OwnerBoardButton")Find<TextBox>("SearchBox").Clear();
   if((name=="StopConversationButton"||name=="StopReplyButton"||name=="DoneButton"||name=="MoreButton")&&S(m,"key")!=selectedKey)return;
   if(name=="StopReplyButton"&&S(m,"token")!=S(D(Find<Button>(name).Tag),"reply_token"))return;
   var b=Find<Button>(name);if(b.IsEnabled&&Visible(name))b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));return;
  }
  if(WebPage()=="chat"&&S(m,"key")!=selectedKey)return;
  if(op=="field"){
   if(WebPage()=="board"&&Index(m,"boardTab")!=boardTab)return;
   FrameworkElement f;
   if(!webControls.TryGetValue(Index(m,"id"),out f)||!f.IsEnabled||f.Visibility!=Visibility.Visible)return;
   var input=f as TextBox;var combo=f as ComboBox;var select=f as System.Windows.Controls.Primitives.Selector;
   if(input!=null&&!input.IsReadOnly&&(input.MaxLength==0||value.Length<=input.MaxLength))input.Text=value;
   else if(combo!=null&&combo.IsEditable)combo.Text=value;
   else if(select!=null&&index>=0&&index<select.Items.Count&&Caption(select.Items[index])==value)select.SelectedIndex=index;
   else if(f is Expander)((Expander)f).IsExpanded=value=="1";
   else if(f is System.Windows.Controls.Primitives.ToggleButton){
    var check=(System.Windows.Controls.Primitives.ToggleButton)f;check.IsChecked=value=="1";check.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
   }else if(f is Button)((Button)f).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
   return;
  }
  var row=list.SelectedItem as MessageView;
  if(row==null||WebPage()!="chat"||row.Key!=selectedKey||delegateMode!=(S(m,"agent")=="True"))return;
  if(op=="mode"){Find<ComboBox>("SendMode").SelectedIndex=index==0?0:1;return;}
  if(op=="target"){Find<ComboBox>("ReplyTarget").SelectedItem=row.Targets.FirstOrDefault(t=>t.Key==value);return;}
  if(op=="image"&&index>=0&&index<row.Timeline.Count&&row.Timeline[index].ContainsKey("images")){
   var path=((IEnumerable)row.Timeline[index]["images"]).Cast<object>().ElementAtOrDefault(Index(m,"pic"));
   if(path!=null)ShowImage(Convert.ToString(path));return;
  }
  if(op!="draft"&&op!="send")return;
  if(op=="send"&&!delegateMode){
   var selected=Find<ComboBox>("ReplyTarget").SelectedItem as ReplyTarget;
   if(selected==null||selected.Key!=S(m,"target"))return;
  }
  Find<TextBox>("ReplyInput").Text=value;
  if(op=="send"&&Find<Button>(delegateMode?"ProactiveButton":"SendButton").IsEnabled)QueueAction(delegateMode?"proactive":"reply");
 }
}
