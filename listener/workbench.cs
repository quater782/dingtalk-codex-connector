using System;
using System.IO;
using System.Linq;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using System.Web.Script.Serialization;
using Forms = System.Windows.Forms;

public class ReplyTarget {public string Key {get;set;} public string Label {get;set;} public override string ToString(){return Label;}}
public class MessageView {
 public string Key {get;set;} public string Sender {get;set;} public string Preview {get;set;}
 public string TimeLabel {get;set;} public string StatusLabel {get;set;} public string StatusColor {get;set;}
 public string Summary {get;set;} public string Reason {get;set;} public int Pending {get;set;} public int Active {get;set;}
 public string Channel {get;set;} public string ContextLabel {get;set;} public string Decision {get;set;}
 public string ChannelLabel {get{return Channel=="group"?"群聊":"私聊";}}
 public string Initial {get{
  if(String.IsNullOrEmpty(Sender))return "信";
  var initials=new System.Globalization.StringInfo(Sender);
  return initials.SubstringByTextElements(0,Math.Min(initials.LengthInTextElements,Channel=="group"?2:1));
 }}
 public bool NeedsAttention {get{return Pending>0||Approvals.Count>0||Decision=="send_unknown";}}
 public bool IsWorking {get;set;}
 public bool Taken;
 public string AvatarBackground {get{return Channel=="group"?"#515157":"#D8D8DE";}}
 public string AvatarForeground {get{return Channel=="group"?"#FFFFFF":"#313135";}}
 public string DisplayStatusColor {get{return NeedsAttention?"#FFFFFF":IsWorking?"#242428":"#616167";}}
 public string StatusBackground {get{return NeedsAttention?"#2E2E32":IsWorking?"#DFDFE3":"#F3F3F5";}}
 public bool ShowStatus {get{return NeedsAttention||IsWorking||StatusLabel=="人工接管中"||Decision=="draft_ready"||Decision=="sending";}}
 public string Description {get{return Sender+" · "+ChannelLabel+" · "+ActivityLabel+" · "+TimeLabel;}}
 public override string ToString(){return Description;}
 public string ActivityLabel {get{return Approvals.Count>0?"待确认  "+Approvals.Count:Decision=="send_unknown"?"投递待核实":Pending>0?"需关注  "+Pending:IsWorking?"处理中":String.IsNullOrEmpty(StatusLabel)?"已收录":StatusLabel;}}
 public List<ReplyTarget> Targets=new List<ReplyTarget>();
 public List<Dictionary<string,object>> AttentionItems=new List<Dictionary<string,object>>();
 public List<Dictionary<string,object>> Timeline=new List<Dictionary<string,object>>();
 public List<Dictionary<string,object>> Approvals=new List<Dictionary<string,object>>();
}
// A virtualized row has a fixed extent. Bind once per recycled container,
// avoiding a binding, style trigger and converter for every label.
public sealed class InboxRow : DockPanel {
 readonly TextBlock name=Label(13,true),preview=Label(12,false),time=Label(11,false),state=Label(11,false),initial=Label(12,true);
 readonly Border avatar=new Border{Width=32,Height=32,Margin=new Thickness(0,0,10,0)};
 readonly Border badge=new Border{MaxWidth=83,CornerRadius=new CornerRadius(5),Padding=new Thickness(5,1,5,1),VerticalAlignment=VerticalAlignment.Center};
 static TextBlock Label(double size,bool bold) {
  return new TextBlock{FontSize=size,FontWeight=bold?FontWeights.SemiBold:FontWeights.Normal,
   Foreground=TwinWorkbench.B(bold?"#222326":"#616268"),VerticalAlignment=VerticalAlignment.Center,
   TextWrapping=TextWrapping.NoWrap,TextTrimming=TextTrimming.CharacterEllipsis};
 }
 public InboxRow(){
  Height=58;Margin=new Thickness(10,1,9,1);
  initial.HorizontalAlignment=HorizontalAlignment.Center;avatar.Child=initial;Children.Add(avatar);
  var body=new StackPanel{VerticalAlignment=VerticalAlignment.Center};Children.Add(body);
  var top=new DockPanel();body.Children.Add(top);
  time.MaxWidth=62;time.Margin=new Thickness(8,0,0,0);SetDock(time,Dock.Right);top.Children.Add(time);
  badge.Child=state;SetDock(badge,Dock.Right);top.Children.Add(badge);
  name.Margin=new Thickness(0,0,5,0);top.Children.Add(name);
  preview.Margin=new Thickness(0,4,0,0);body.Children.Add(preview);
  DataContextChanged+=delegate(object sender,DependencyPropertyChangedEventArgs e){
   var row=e.NewValue as MessageView;if(row==null)return;
   name.Text=row.Sender;time.Text=row.TimeLabel;preview.Text=row.Preview;
   initial.Text=row.Initial;initial.Foreground=TwinWorkbench.B(row.AvatarForeground);
   avatar.CornerRadius=new CornerRadius(row.Channel=="group"?10:16);
   avatar.Background=TwinWorkbench.B(row.AvatarBackground);
   state.Text=row.ActivityLabel;state.Foreground=TwinWorkbench.B(row.DisplayStatusColor);
   badge.Background=TwinWorkbench.B(row.StatusBackground);
   badge.Visibility=row.ShowStatus?Visibility.Visible:Visibility.Collapsed;
   ToolTip=row.Description;
  };
 }
}
class PendingAction {public string Person;public string Text;public string Action;public string ItemId;}

public class TwinWorkbench {
 static string Root=Path.GetFullPath(Directory.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"listener"))?Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"listener"):Path.Combine(AppDomain.CurrentDomain.BaseDirectory,".."));
 static string Runtime=Path.Combine(Root,"runtime");
 static bool Preview=false;
 static string StartupReceipt="";
 static void HostReceipt(string state,string detail="") {if(StartupReceipt.Length>0)SaveHostReceipt(StartupReceipt,new {state=state,detail=detail,pid=Process.GetCurrentProcess().Id,at=DateTimeOffset.Now.ToString("o")});}
 static void SaveHostReceipt(string path,object data) {Directory.CreateDirectory(Path.GetDirectoryName(path));string tmp=path+"."+Guid.NewGuid().ToString("N");File.WriteAllText(tmp,Json.Serialize(data),new System.Text.UTF8Encoding(false));if(File.Exists(path))File.Replace(tmp,path,null);else File.Move(tmp,path);}
 [System.Runtime.InteropServices.DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
 void ConfirmShown(string receipt) {
  window.Dispatcher.BeginInvoke(new Action(delegate {
   window.UpdateLayout();var hwnd=new System.Windows.Interop.WindowInteropHelper(window).Handle;
   bool visible=window.IsVisible&&window.WindowState!=WindowState.Minimized&&IsWindowVisible(hwnd);
   SaveHostReceipt(receipt,new {state=visible?"shown":"failed",visible=visible,hwnd=hwnd.ToInt64(),ui_version="2026-12-14",module_id=typeof(TwinWorkbench).Module.ModuleVersionId.ToString(),detail=visible?"":"Workbench window is not visible",pid=Process.GetCurrentProcess().Id,at=DateTimeOffset.Now.ToString("o")});
  }),DispatcherPriority.ApplicationIdle);
 }
 void PollOpenRequests() {
  string directory=Path.Combine(Runtime,"workbench-open");if(!Directory.Exists(directory))return;
  foreach(string request in Directory.GetFiles(directory,"*.json")) {
   try {var data=Read(request);string receipt=Path.GetFullPath(S(data,"receipt"));
    if(!String.Equals(Path.GetDirectoryName(receipt),Runtime,StringComparison.OrdinalIgnoreCase)||!Path.GetFileName(receipt).StartsWith("workbench-start-",StringComparison.Ordinal))throw new Exception("Invalid workbench receipt path");
    File.Delete(request);Show();ConfirmShown(receipt);
   }catch(Exception ex){File.AppendAllText(Path.Combine(Runtime,"workbench-open.error.log"),DateTimeOffset.Now.ToString("o")+" "+ex.Message+Environment.NewLine);}
  }
 }
 public static int RunScript(string root,string notice,string receipt) {Root=Path.GetFullPath(root);Runtime=Path.Combine(Root,"runtime");StartupReceipt=receipt??"";return Main(String.IsNullOrEmpty(notice)?new string[0]:new[]{"--notice",notice});}
 public static void ValidateScript(string root) {
  // Compilation/CI path only: no window activation or desktop input.
  // Exercise decision handlers with detached controls and a temporary runtime.
  Root=Path.GetFullPath(root);Runtime=Path.Combine(Root,"runtime");
  var w=LoadWindow();
  try {
   foreach(string name in new[]{"StopConversationButton","StopReplyButton","ProactiveButton","ConnectorButton","ApprovalPanel","Timeline","ReplyPolicyEnabled","ReplyPolicyPrompt","ReplyPolicySave","ReplyPolicyHint"})
    if(w.FindName(name)==null)throw new Exception("Required control missing: "+name);
   var host=new TwinWorkbench();host.window=w;host.BindMessageControls();
   var row=new MessageView{Key="isolated-test",Channel="direct",Sender="示例用户"};
   row.Approvals.Add(new Dictionary<string,object>{{"id","headless-fixture"},{"method","item/commandExecution/requestApproval"},{"turn_id","fixture"},{"reason","离线控件校验，无业务操作"}});
   string scope=host.ConversationScope(row);
   var active=new Dictionary<string,object>{{"key",scope},{"reply_token","fixture-reply"}};
   host.processingTasks[scope]=active;
   host.RenderStopReply(row);
   var stop=host.Find<Button>("StopReplyButton");
   if(!stop.IsEnabled||stop.Tag!=active)throw new Exception("Active reply target missing");
   host.RenderStopReply(new MessageView{Key="other"});
   if(stop.IsEnabled||stop.Tag!=null||stop.Visibility!=Visibility.Collapsed)throw new Exception("Cross-conversation stop target");
   host.processingTasks[scope]=new Dictionary<string,object>{{"key",scope},{"thread_id","background-task"}};
   host.RenderStopReply(row);
   if(stop.IsEnabled)throw new Exception("Background task treated as a reply");
   host.RenderApprovals(row);
   if(host.Find<StackPanel>("ApprovalPanel").Children.Count!=1)throw new Exception("Approval card missing");
   var approvalToggle=host.Find<Expander>("ApprovalToggle");
   if(approvalToggle.IsExpanded||approvalToggle.Visibility!=Visibility.Visible)throw new Exception("Approval should begin folded");
   approvalToggle.IsExpanded=true;host.RenderApprovals(row);
   if(!approvalToggle.IsExpanded||host.Find<Border>("Composer").Visibility!=Visibility.Collapsed)throw new Exception("Approval layout lost on refresh");
   host.RenderApprovals(null);
   if(approvalToggle.IsExpanded||approvalToggle.Visibility!=Visibility.Collapsed||host.Find<Border>("Composer").Visibility!=Visibility.Visible)throw new Exception("Approval still open");
   if(host.Find<StackPanel>("ApprovalPanel").Children.Count!=0)throw new Exception("Cross-conversation approval card remained");
   var item=new Dictionary<string,object>{{"id","headless-information"},{"method","twin/informationDisclosure"},{"scope",scope},{"turn_id","fixture"}};
   var info=host.InformationCard(row,item);
   var body=(StackPanel)info.Child;
   if(body.Children.OfType<ComboBox>().Single().SelectedIndex!=0||body.Children.OfType<Button>().Single().IsEnabled)
    throw new Exception("Information disclosure must require an explicit choice");
   var decisionRuntime=Path.Combine(Path.GetTempPath(),"TwinApprovalTest-"+Guid.NewGuid().ToString("N"));
   var realRuntime=Runtime;
   try {
    Runtime=decisionRuntime;
    string hint;
    if(!host.SubmitApproval(item,scope,new{decision="decline",scope=scope},out hint)||
       !host.SubmitApproval(item,scope,new{decision="accept",scope=scope},out hint))
     throw new Exception("Approval decision handler did not acknowledge a recorded decision");
    var saved=Read(Path.Combine(decisionRuntime,"information-responses","headless-information.json"));
    if(S(saved,"decision")!="decline"||S(saved,"scope")!=scope)
     throw new Exception("Second decision overwrote the first approval response");
    host.controller=new ListenerController(Root,decisionRuntime);
    host.processingTasks.Clear();
    row.Approvals.Clear();row.Pending=1;row.StatusLabel="待确认";row.Decision="";row.Summary="";
    row.Timeline.Add(new Dictionary<string,object>{{"direction","in"},{"text","离线消息"}});
    host.messages.Add(row);host.messages.Add(new MessageView{Key="second",Sender="另一位",Channel="direct",IsWorking=true,Decision=""});
    host.Filter();
    var list=host.Find<ListBox>("MessageList");
    if(host.InDetail()||list.Items.Count!=2||host.Find<StackPanel>("Timeline").Children.Count!=0)throw new Exception("Opening the stream should not draw history");
    host.OpenDetail(false);
    if(!host.InDetail()||host.Find<StackPanel>("Timeline").Children.Count!=1)throw new Exception("Message detail unavailable");
    host.Find<TextBox>("ReplyInput").Text="草稿";
    host.LayoutInbox(1280);
    if(host.Find<Grid>("Workspace").Visibility!=Visibility.Visible)throw new Exception("Reading list missing");
    list.SelectedIndex=1;
    if(host.Find<TextBox>("ReplyInput").Text.Length!=0)throw new Exception("Draft leaked into another conversation");
    list.SelectedIndex=0;
    if(host.Find<TextBox>("ReplyInput").Text!="草稿")throw new Exception("Switching rows lost draft");
    row.Targets=new List<ReplyTarget>{new ReplyTarget{Key="q1",Label="引用一"},new ReplyTarget{Key="q2",Label="引用二"}};
    host.Select();
    var quote=host.Find<ComboBox>("ReplyTarget");
    quote.SelectedIndex=1;
    var mode=host.Find<ComboBox>("SendMode");
    mode.SelectedIndex=1;
    var editor=host.Find<TextBox>("ReplyInput");
    if(editor.Text!=""||host.Find<Button>("SendButton").Visibility!=Visibility.Collapsed)throw new Exception("Manual draft leaked into intent");
    editor.Text="代发意图";list.SelectedIndex=1;
    if(editor.Text!=""||mode.SelectedIndex!=0)throw new Exception("Intent leaked into another conversation");
    list.SelectedIndex=0;
    if(editor.Text!="代发意图"||mode.SelectedIndex!=1)throw new Exception("Intent not restored");
    mode.SelectedIndex=0;
    if(editor.Text!="草稿"||host.Find<Button>("ProactiveButton").Visibility!=Visibility.Collapsed)throw new Exception("Manual draft lost");
    if(quote.SelectedIndex!=1)throw new Exception("Quote selection lost");
    row.Targets=new List<ReplyTarget>{row.Targets[0]};host.Select();
    if(quote.SelectedItem!=null)throw new Exception("Unavailable quote silently replaced");
    host.LayoutInbox(900);
    if(!host.InDetail()||host.Find<Grid>("Workspace").Visibility!=Visibility.Visible)throw new Exception("Compact reading view failed");
    host.HandleShortcut(Key.Escape,ModifierKeys.None);
    host.SetFilter("ActiveFilter");
    if(host.InDetail()||list.Items.Count!=1||list.SelectedItem==row)throw new Exception("Working filter failed");
    host.SetFilter("PendingFilter");
    if(list.Items.Count!=1||list.SelectedItem!=row||host.Find<TextBox>("ReplyInput").Text!="草稿")throw new Exception("Pending filter lost draft");
    host.OpenDetail(false);row.Pending=0;host.Filter();
    if(host.InDetail()||list.SelectedItem!=null)throw new Exception("A closed request must not retarget a reply");
   }finally{Runtime=realRuntime;if(Directory.Exists(decisionRuntime))Directory.Delete(decisionRuntime,true);}
   var setup=new OnboardingWindow(Path.Combine(Root,"verification","empty-install"),w).Build();
   if(setup.Title!="初始化你的数字分身")throw new Exception("Fresh setup controls missing");
   setup.Close();
   ValidateReplyPolicyEditor(host);
   AllowlistWindow.ValidateMentionOption(Root,w);
  } finally {w.Close();}
 }
 static void WaitReplyPolicy(TwinWorkbench host,bool expectSuccess=true) {
  var frame=new DispatcherFrame();var clock=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(20)};var started=Stopwatch.StartNew();
  clock.Tick+=delegate{if(!host.replyPolicyBusy||started.ElapsedMilliseconds>65000){clock.Stop();frame.Continue=false;}};
  clock.Start();Dispatcher.PushFrame(frame);
  if(host.replyPolicyBusy||host.replyPolicyVersion.Length==0||host.replyPolicySucceeded!=expectSuccess)throw new Exception("Reply policy editor failed: "+host.Find<TextBlock>("ReplyPolicyHint").Text);
 }
 static void ValidateReplyPolicyEditor(TwinWorkbench host) {
  string original=Root;string isolated=Path.Combine(Root,"verification","reply-policy-ui",Guid.NewGuid().ToString("N"));Directory.CreateDirectory(isolated);
  foreach(string name in new[]{"reply_policy.py","reply_control.py"})File.Copy(Path.Combine(Root,name),Path.Combine(isolated,name));
  string assets=Path.GetFullPath(Path.Combine(isolated,"..","skills","digital-twin-skill-builder","assets"));Directory.CreateDirectory(assets);File.Copy(Path.Combine(original,"..","skills","digital-twin-skill-builder","assets","communication-principles.md"),Path.Combine(assets,"communication-principles.md"),true);
  try {
   Root=isolated;host.ReplyPolicyCall(false);WaitReplyPolicy(host);
   host.Find<CheckBox>("ReplyPolicyEnabled").IsChecked=true;host.Find<TextBox>("ReplyPolicyPrompt").Text="只答本人自己的项目与任务。\n其他权限请找指定同事。";
   host.ReplyPolicyCall(true);WaitReplyPolicy(host);
   var saved=Read(Path.Combine(isolated,"runtime","reply-policy.json"));
   if(!Convert.ToBoolean(saved["enabled"])||S(saved,"prompt")!=host.Find<TextBox>("ReplyPolicyPrompt").Text)throw new Exception("Reply policy Unicode save did not persist");
   host.Find<TextBox>("ReplyPolicyPrompt").Text="";host.ReplyPolicyCall(true);WaitReplyPolicy(host,false);
   var rejected=Read(Path.Combine(isolated,"runtime","reply-policy.json"));
   if(S(rejected,"prompt")!=S(saved,"prompt")||!Convert.ToBoolean(rejected["enabled"]))throw new Exception("Invalid editor save replaced the active rule");
   host.Find<TextBox>("ReplyPolicyPrompt").Text=S(saved,"prompt");
   host.Find<CheckBox>("ReplyPolicyEnabled").IsChecked=false;host.ReplyPolicyCall(true);WaitReplyPolicy(host);
   host.Find<TextBox>("ReplyPolicyPrompt").Text="";host.ReplyPolicyCall(false);WaitReplyPolicy(host);
   if(host.Find<CheckBox>("ReplyPolicyEnabled").IsChecked==true||host.Find<TextBox>("ReplyPolicyPrompt").Text!=S(saved,"prompt"))throw new Exception("Disabling reply policy lost the editor text");
  } finally {Root=original;}
 }
 static JavaScriptSerializer Json=new JavaScriptSerializer {MaxJsonLength=8000000};
 public static void RenderOffline(string root,string output) {
  // File-only rendering: detached content, synthetic examples, no HWND, tray,
  // controller, input automation, network, or business-state reads/writes.
  Root=Path.GetFullPath(root);Preview=true;WorkbenchMotion.Suppress=true;Directory.CreateDirectory(output);
  var w=LoadWindow();var host=new TwinWorkbench{window=w};host.BindPanels();
  var row=new MessageView{Key="fixture",Sender="示例用户甲",Channel="direct",Preview="好，确认后把结论补到原来的记录里。",TimeLabel="10:42",StatusLabel="已回复",Decision="sent"};
  row.Timeline.Add(new Dictionary<string,object>{{"direction","in"},{"label","示例用户甲 · 10:40"},{"text","周会材料已经整理好了。帮我确认一下，还有哪些事项需要跟进？"}});
  row.Timeline.Add(new Dictionary<string,object>{{"direction","out"},{"label","分身 · 10:41"},{"text","材料已整理。还有两项需要确认：\n\n• 项目验收时间，等负责人回复后补齐。\n• 本周新增需求，周会时一起确认优先级。\n\n我会保留跟进记录。"}});
  row.Timeline.Add(new Dictionary<string,object>{{"direction","in"},{"label","示例用户甲 · 10:42"},{"text","好，确认后把结论补到原来的记录里。"}});
  host.messages.Add(row);host.messages.Add(new MessageView{Sender="示例群组甲",Channel="group",Preview="本周的需求范围需要你确认。",TimeLabel="10:28",Pending=1,StatusLabel="1 项待确认"});
  host.messages.Add(new MessageView{Sender="示例用户乙",Channel="direct",Preview="收到，我下午补齐测试结果。",TimeLabel="09:56",StatusLabel="已回复"});
  host.messages.Add(new MessageView{Sender="示例群组乙",Channel="group",Preview="设计评审定在明天下午。",TimeLabel="昨天",StatusLabel="已处理"});
  host.BoardCount(2);
  foreach(string button in new[]{"StopConversationButton","ProactiveButton","ReconnectButton","ServiceButton"})host.Find<Button>(button).IsEnabled=true;
  host.Find<Button>("PauseAiButton").ToolTip="暂停回复";
  host.Find<Button>("PendingFilter").Content="需要我  1";
  host.Find<Button>("ActiveFilter").Content="处理中  1";host.messages[2].IsWorking=true;
  host.Find<Button>("ServiceButton").Foreground=B("#AC3732");
  host.Find<ListBox>("MessageList").ItemsSource=host.messages;host.Find<ListBox>("MessageList").SelectedIndex=0;
  host.Text("PersonText",row.Sender);host.Text("PersonInitial","示");host.Text("MetaText","钉钉 · 私聊");host.Text("ContactCount","4 个会话");
  host.Text("StateText","监听已连接");host.Text("ModeText","自动回复");host.Text("ReceiveText","已连接钉钉 · 最近收件 10:42");host.Text("ActionHint","");
  host.Text("HeartbeatText","离线示例");host.Text("ModelText","Astra · xhigh");host.Find<Button>("ServiceButton").Content="停止监听";
  host.Find<System.Windows.Shapes.Ellipse>("StateDot").Fill=B("#248457");host.Find<ComboBox>("ReplyTarget").Items.Add(new ReplyTarget{Label="示例用户甲：确认后把结论补到原来的记录里。"});host.Find<ComboBox>("ReplyTarget").SelectedIndex=0;
  host.StyleFilters();host.InitMode();host.Find<TextBlock>("ListEmpty").Visibility=Visibility.Collapsed;
  host.Find<Border>("ConversationStateBadge").Visibility=Visibility.Visible;host.Text("ConversationStateText","已回复");host.RenderTimeline(row,false);host.SelectNavigation("ChatsButton","Workspace");
  var content=(FrameworkElement)w.Content;content.Resources=w.Resources;
  content.SetValue(System.Windows.Documents.TextElement.FontFamilyProperty,w.FontFamily);content.SetValue(System.Windows.Documents.TextElement.FontSizeProperty,w.FontSize);content.SetValue(System.Windows.Documents.TextElement.ForegroundProperty,w.Foreground);
  content.UseLayoutRounding=true;content.SnapsToDevicePixels=true;TextOptions.SetTextFormattingMode(content,TextFormattingMode.Display);w.Content=null;
  Action<string,int,int> render=(name,width,height)=>{
   WindowExperience.FitContent(w,height);host.LayoutInbox(width);
   content.Measure(new Size(width,height));content.Arrange(new Rect(0,0,width,height));content.UpdateLayout();
   var scroll=host.Find<ScrollViewer>("TimelineScroll");scroll.ScrollToEnd();content.UpdateLayout();
   if(host.InDetail()&&scroll.ActualHeight<86)throw new Exception("Timeline clipped: "+name);
   var bitmap=new RenderTargetBitmap(width,height,96,96,PixelFormats.Pbgra32);bitmap.Render(content);
   var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using(var stream=File.Create(Path.Combine(output,name+".png")))encoder.Save(stream);
   foreach(string control in new[]{"ServiceButton","PauseAiButton","SendButton","ProactiveButton","ReplyInput","SearchBox"}){
    if(control=="ServiceButton"&&host.Find<StackPanel>("Health").Visibility!=Visibility.Visible)continue;
    if(control=="SearchBox"&&host.Find<Grid>("Workspace").Visibility!=Visibility.Visible)continue;
    if((control=="SendButton"||control=="ProactiveButton")&&host.Find<Button>(control).Visibility!=Visibility.Visible)continue;
    if((control=="ReplyInput"||control=="SendButton"||control=="ProactiveButton")&&(!host.InDetail()||host.Find<Border>("Composer").Visibility!=Visibility.Visible))continue;
    var element=host.Find<FrameworkElement>(control);
    if(element.ActualWidth<1||element.ActualHeight<1)throw new Exception("Missing layout for "+control);
    var point=element.TranslatePoint(new Point(),content);
    if(point.X<0||point.Y<0||point.X+element.ActualWidth>width+1||point.Y+element.ActualHeight>height+1)throw new Exception("Control outside canvas: "+name+" / "+control);
   }
  };
  host.SelectNavigation("ChatsButton","ConversationPane");render("home",1120,760);render("home-small",900,620);
  // Hit-test the shared toolbar without activating a desktop window.
  var takeover=host.Find<Button>("StopConversationButton");
  Point middle=takeover.TranslatePoint(new Point(takeover.ActualWidth/2,takeover.ActualHeight/2),content);
  // Detached controls have no presentation source for InputHitTest.
  var hit=VisualTreeHelper.HitTest(content,middle);
  if(hit==null||!(hit.VisualHit==takeover||takeover.IsAncestorOf(hit.VisualHit))||!System.Windows.Shell.WindowChrome.GetIsHitTestVisibleInChrome(takeover))
   throw new Exception("Conversation action obscured by caption");
  var editor=host.Find<TextBox>("ReplyInput");
  double emptyHeight=editor.ActualHeight;
  editor.Text="确认一下这两项安排。\n周五上午评审材料。\n下周一同步结果。";
  render("multiline",900,620);
  if(editor.ActualHeight<=emptyHeight||editor.ActualHeight>editor.MaxHeight)throw new Exception("Composer did not grow with draft");
  editor.Clear();
  host.delegated.Add(host.selectedKey);host.LoadComposer();
  render("delegate",900,620);
  host.delegated.Clear();host.LoadComposer();
  host.SetHealth(true);host.Text("StateText","本人私聊延迟");host.Text("ReceiveText","监听已连接 · 10:43:12 再检查");host.Find<System.Windows.Shapes.Ellipse>("StateDot").Fill=B("#B87212");render("delayed",900,620);
  host.SetHealth(false);host.Text("StateText","监听已连接");host.Text("ReceiveText","已连接钉钉 · 最近收件 10:42");host.Find<System.Windows.Shapes.Ellipse>("StateDot").Fill=B("#248457");
  host.SelectNavigation("ChatsButton","ConversationPane");
  render("conversation",1280,840);render("split-min",1110,620);render("compact",1000,650);
  host.Find<Grid>("OwnerBoard").Visibility=Visibility.Visible;
  host.SelectNavigation("OwnerBoardButton","OwnerBoard");
  host.ownerItems.Add(new Dictionary<string,object>{{"status","todo"},{"title","确认验收时间"},{"question","周五上午可以安排评审吗？"},{"source_name","示例群组甲"}});
  host.ownerItems.Add(new Dictionary<string,object>{{"status","in_progress"},{"title","补齐测试记录"},{"question","收齐两个版本的执行结果后更新周报。"},{"source_name","示例用户乙"}});
  host.RenderOwnerBoard();render("board",1280,840);render("board-small",1000,650);
  host.Find<Grid>("OwnerBoard").Visibility=Visibility.Collapsed;
  host.Find<Grid>("SettingsPanel").Visibility=Visibility.Visible;
  host.Find<TextBox>("CommunicationPrompt").IsEnabled=true;host.Find<TextBox>("CommunicationPrompt").Text="先给出结论，再说明需要对方确认的事项。\n\n遇到尚未核实的信息，说明缺少什么、下一步怎么查。";
  host.Find<Button>("ReplyPolicySave").IsEnabled=true;host.Text("SettingsSummary","Codex · 已连接");host.Text("ReplyPolicyHint","当前设置已保存");host.Find<CheckBox>("ReplyPolicyEnabled").IsEnabled=true;host.Find<CheckBox>("ReplyPolicyEnabled").IsChecked=true;
  host.Find<TextBox>("ReplyPolicyPrompt").IsEnabled=true;host.Find<TextBox>("ReplyPolicyPrompt").Text="回答工作范围内的问题。涉及私人资料时，先核对对方的访问权限。\n\n需要我决定的事项，整理清楚后交给我确认。";
  host.SelectNavigation("SettingsButton","SettingsPanel");render("settings",1280,840);render("settings-small",1000,650);
  host.Find<Grid>("SettingsPanel").Visibility=Visibility.Collapsed;host.Find<Grid>("Workspace").Visibility=Visibility.Visible;
  host.SelectNavigation("ChatsButton","ConversationPane");row.Approvals.Add(new Dictionary<string,object>{{"id","offline-only"},{"method","item/commandExecution/requestApproval"},{"turn_id","fixture"},{"reason","更新项目记录前，需要确认这次操作的范围。"},{"command","更新已选项目的跟进记录"}});host.RenderApprovals(row);render("approval-folded",1000,650);host.Find<Expander>("ApprovalToggle").IsExpanded=true;render("approval",1280,840);render("approval-small",900,620);
  host.RenderApprovals(null);host.RenderTimeline(null,false);host.Find<ListBox>("MessageList").SelectedIndex=-1;
  host.Find<Border>("ConversationStateBadge").Visibility=Visibility.Collapsed;host.Find<ComboBox>("ReplyTarget").Items.Clear();
  host.Text("PersonText","选择一个会话");host.Text("PersonInitial","信");host.Text("MetaText","查看来信，或处理需要你决定的事项");
  foreach(string button in new[]{"StopConversationButton","ProactiveButton","DoneButton","SendButton"})host.Find<Button>(button).IsEnabled=false;
  render("empty",1280,840);
  w.Close();
 }
 static string S(Dictionary<string,object> d,string k,string fallback="") {return d.ContainsKey(k)&&d[k]!=null?Convert.ToString(d[k]):fallback;}
 static Dictionary<string,object> D(object d) {return d as Dictionary<string,object> ?? new Dictionary<string,object>();}
 static Dictionary<string,object> Read(string path) {using(var stream=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))using(var reader=new StreamReader(stream)){return Json.Deserialize<Dictionary<string,object>>(reader.ReadToEnd());}}
 static void Write(string path,object data) {Directory.CreateDirectory(Path.GetDirectoryName(path)); string tmp=path+"."+Guid.NewGuid().ToString("N");try{File.WriteAllText(tmp,Json.Serialize(data),new System.Text.UTF8Encoding(false)); File.Move(tmp,path);}finally{if(File.Exists(tmp))File.Delete(tmp);}}
 static readonly Dictionary<string,SolidColorBrush> brushes=new Dictionary<string,SolidColorBrush>();
 internal static SolidColorBrush B(string color) {
  SolidColorBrush brush;
  if(!brushes.TryGetValue(color,out brush)){
   brush=(SolidColorBrush)new BrushConverter().ConvertFromString(color);
   brush.Freeze();brushes.Add(color,brush);
  }
  return brush;
 }
 static Window LoadWindow() {using(var stream=File.OpenRead(Path.Combine(Root,"workbench.xaml"))){var window=(Window)XamlReader.Load(stream);window.Icon=BitmapFrame.Create(new Uri(Path.Combine(Root,"twin.ico")));
  ((ListBox)window.FindName("MessageList")).ItemTemplate=new DataTemplate{VisualTree=new FrameworkElementFactory(typeof(InboxRow))};
  return window;}}
 Window window; Window imagePreview; Forms.NotifyIcon tray; DispatcherTimer timer; bool exit; bool pendingOnly=false,activeOnly=false,fromBoard=false; bool updating;
 WindowExperience windowExperience;
 ListenerController controller; ListenerView serviceView=new ListenerView(); Forms.ToolStripItem startMenu,stopMenu,pauseAiMenu;
 string selectedKey="",lastVersion=""; List<MessageView> messages=new List<MessageView>();
 Dictionary<string,Dictionary<string,object>> processingTasks=new Dictionary<string,Dictionary<string,object>>();
 Dictionary<string,string> approvalDrafts=new Dictionary<string,string>();
 Dictionary<string,Window> approvalPopups=new Dictionary<string,Window>();
 HashSet<string> dismissedApprovals=new HashSet<string>();
 bool closingApprovalPopup;
 Dictionary<string,string> drafts=new Dictionary<string,string>();
 Dictionary<string,string> selectedTargets=new Dictionary<string,string>();
 Dictionary<string,string> hints=new Dictionary<string,string>();
 Dictionary<string,PendingAction> pendingActions=new Dictionary<string,PendingAction>();
 List<Dictionary<string,object>> ownerItems=new List<Dictionary<string,object>>();
 bool boardCanReply;
 T Find<T>(string name) where T:class {return window.FindName(name) as T;}
 void Text(string name,string value) {Find<TextBlock>(name).Text=value;}
 void Show() {window.Show();if(window.WindowState==WindowState.Minimized)window.WindowState=WindowState.Normal;window.Activate();Refresh(true);}
 void BindWindowControls() {
  window.SizeChanged+=delegate(object sender,SizeChangedEventArgs e){if(e.WidthChanged)LayoutInbox(e.NewSize.Width);};
  windowExperience=new WindowExperience(window,Path.Combine(Runtime,"window-layout.json"));
  // WindowChrome supplies native caption dragging, double-click, snapping and edge resize.
  Find<Button>("HideButton").Click+=delegate{window.WindowState=WindowState.Minimized;};
  Find<Button>("CloseButton").Click+=delegate{SaveDraftFile();windowExperience.Save();window.Hide();};
  Find<Button>("MaxButton").Click+=delegate{window.WindowState=window.WindowState==WindowState.Maximized?WindowState.Normal:WindowState.Maximized;};
  window.PreviewKeyDown+=delegate(object sender,KeyEventArgs e){
   if(HandleShortcut(e.Key,Keyboard.Modifiers))e.Handled=true;
  };
 }
 bool HandleShortcut(Key key,ModifierKeys modifiers) {
  if(modifiers==ModifierKeys.Control){
   if(key==Key.D1){ShowOwnerBoard(false);return true;}
   if(key==Key.D2){ShowOwnerBoard(true);return true;}
   if(key==Key.D3){if(Find<Grid>("SettingsPanel").Visibility!=Visibility.Visible)ShowSettings(true);return true;}
  }
  var search=Find<TextBox>("SearchBox");
  if(key==Key.Escape&&modifiers==ModifierKeys.None&&search.IsKeyboardFocusWithin&&search.Text.Length>0){search.Clear();return true;}
  if(modifiers==(ModifierKeys.Control|ModifierKeys.Shift)&&key==Key.P){SetAiPaused(true);return true;}
  if(key==Key.Escape&&modifiers==ModifierKeys.None&&!InDetail()&&Find<StackPanel>("Welcome").Visibility!=Visibility.Visible){ResumeConversation();return true;}
  if(key==Key.Escape&&modifiers==ModifierKeys.None&&InDetail()&&!Find<ComboBox>("SendMode").IsDropDownOpen&&!Find<ComboBox>("ReplyTarget").IsDropDownOpen){ReturnToList();return true;}
  if(modifiers==ModifierKeys.Control&&key==Key.F){ShowChats();Find<TextBox>("SearchBox").Focus();Find<TextBox>("SearchBox").SelectAll();return true;}
  if(modifiers==ModifierKeys.Control&&key==Key.Enter&&InDetail()&&Find<Border>("Composer").Visibility==Visibility.Visible&&Find<TextBox>("ReplyInput").IsKeyboardFocusWithin&&!delegateMode&&Find<Button>("SendButton").IsEnabled){QueueAction("reply");return true;}
  return false;
 }
 void Start() {
  if(Preview)return;
  if(!File.Exists(Path.Combine(Root,"config.json"))){new OnboardingWindow(Root,window).Show();if(!File.Exists(Path.Combine(Root,"config.json")))return;}
  controller.Start(delegate(string error){if(!window.Dispatcher.HasShutdownStarted)window.Dispatcher.BeginInvoke(new Action(delegate{Refresh(true);}));});
  RefreshControl();UpdateButtons(Find<ListBox>("MessageList").SelectedItem as MessageView);
 }
 void Stop() {
  if(Preview)return;
  try{controller.Stop();RefreshControl();UpdateButtons(Find<ListBox>("MessageList").SelectedItem as MessageView);}
  catch(Exception ex){MessageBox.Show(window,ex.Message,"停止未完成",MessageBoxButton.OK,MessageBoxImage.Error);}
 }
 void ToggleService() {if(serviceView.CanStart)Start();else if(serviceView.CanStop)Stop();}
 void SetAiPaused(bool paused) {
  if(Preview)return;
  try{controller.SetAiPaused(paused);RefreshControl();RefreshConversationState();UpdateButtons(Find<ListBox>("MessageList").SelectedItem as MessageView);}
  catch(Exception ex){Text("ReceiveText","AI 开关未更新："+ex.Message);Find<TextBlock>("ReceiveText").ToolTip=ex.ToString();}
 }
 void ToggleAi() {SetAiPaused(!controller.Inspect().AiPaused);}
 string ConversationScope(MessageView row){return row.Key.StartsWith("group:")?row.Key:"direct:"+row.Key;}
 void ToggleConversation() {
  var row=Find<ListBox>("MessageList").SelectedItem as MessageView;if(row==null||Preview)return;
  try{
   string scope=ConversationScope(row);bool paused=!controller.ConversationPaused(scope);controller.SetConversationPaused(scope,paused);row.Taken=paused;
   hints[row.Key]=paused?"已停止此会话的 AI 回复；继续收件，其他会话不受影响。":"此会话已恢复；全局暂停仍然生效。";
   RefreshConversationState();UpdateButtons(row);
  }catch(Exception ex){Text("ActionHint","停止未完成："+ex.Message);}
 }
 void SetHealth(bool open) {
  Find<StackPanel>("Health").Visibility=open?Visibility.Visible:Visibility.Collapsed;
  Text("Disclosure",open?"\uE70D":"\uE70E");
 }
 bool connectionWarning;
 void BindServiceButton() {
  Find<Button>("ConnectionButton").Click+=delegate{SetHealth(Find<StackPanel>("Health").Visibility!=Visibility.Visible);};
  Find<Button>("PauseAiButton").Click+=delegate{ToggleAi();};
  Find<Button>("ServiceButton").Click+=delegate{ToggleService();};
  Find<Button>("ReconnectButton").Click+=delegate{if(!Preview){if(controller.Inspect().NeedsVerify)controller.Verify();else controller.Reconnect();RefreshControl();}};
  var connectionMenu=new ContextMenu();var verify=new MenuItem{Header="重新验证钉钉账号"};
  verify.Click+=delegate{if(!Preview){controller.Verify();RefreshControl();}};connectionMenu.Items.Add(verify);
  connectionMenu.Opened+=delegate{verify.IsEnabled=!Preview&&controller.Inspect().CanVerify;};Find<Button>("ReconnectButton").ContextMenu=connectionMenu;
 }
 void RefreshControl() {
  serviceView=Preview?new ListenerView{State="界面预览",Detail="虚构会话 · 可以浏览配置，不连接真实消息或执行操作。",ButtonText="预览模式"}:controller.Inspect();var button=Find<Button>("ServiceButton");
  if(!Preview&&serviceView.CanStart&&!File.Exists(Path.Combine(Root,"config.json"))){serviceView.State="等待配置";serviceView.Detail="完成账号连接后自动开始监听。";serviceView.ButtonText="连接账号";}
  var ai=Find<Button>("PauseAiButton");ai.IsEnabled=!Preview;
  ai.Content=serviceView.AiPaused?"\uE768":"\uE769";
  System.Windows.Automation.AutomationProperties.SetName(ai,serviceView.AiPaused?"恢复自动回复":"暂停全部自动回复");
  ai.ToolTip=serviceView.AiControlError.Length>0?serviceView.AiControlError:serviceView.AiPaused?"AI 已暂停。恢复后处理排队的新来信，已取消的轮次不会重发；手动回复仍可用。":"暂停 AI 回复（Ctrl+Shift+P）。保留收件和手动回复；已经提交到钉钉的消息继续核验，无法由暂停撤回。";
  Text("ModeText",serviceView.AiPaused?"AI 已暂停":S(serviceView.Status,"mode")=="draft_only"?"仅生成草稿":"AI 自动回复");Find<TextBlock>("ModeText").Foreground=B(serviceView.AiPaused?"#91510C":"#68686F");
  if(pauseAiMenu!=null){pauseAiMenu.Enabled=!Preview;pauseAiMenu.Text=serviceView.AiPaused?"恢复分身":"全局暂停";}
  button.Content=serviceView.ButtonText;button.IsEnabled=!Preview&&(serviceView.CanStart||serviceView.CanStop);
  button.Background=B(serviceView.CanStop?"#FFFFFF":"#29292C");button.Foreground=B(serviceView.CanStop?"#AC3732":"#FFFFFF");button.BorderBrush=B(serviceView.CanStop?"#D2D2D6":"#29292C");
  Find<System.Windows.Shapes.Ellipse>("StateDot").Fill=B(serviceView.CanReply&&serviceView.State=="监听已连接"&&S(serviceView.Status,"ingress_verified")=="True"?"#248457":serviceView.State=="已停止"?"#999999":"#B87212");
  var maintenance=new Dictionary<string,object>();try{maintenance=Read(Path.Combine(Runtime,"update.json"));}catch{}
  var updateLabel=S(maintenance,"label");
  button.ToolTip=serviceView.Detail+(updateLabel.Length>0?"\n"+updateLabel+" · "+S(maintenance,"error"):"");Text("StateText",(serviceView.State=="收件待核验"?"实时收件未确认":serviceView.State)+(updateLabel.Length>0?" · "+updateLabel:""));
  var reconnect=Find<Button>("ReconnectButton");reconnect.IsEnabled=!Preview&&(serviceView.CanReconnect||serviceView.CanVerify);reconnect.Content=serviceView.ReconnectText;
  reconnect.ToolTip=serviceView.NeedsVerify?"在浏览器完成一次本人钉钉验证，成功后自动恢复收件。":"核验并重建本工作台独占的钉钉收件连接。右键可重新验证账号。";
  Text("ReceiveText",serviceView.Detail);
  if(S(serviceView.Status,"reconnect_error").Length>0&&S(serviceView.Status,"auth_state")!="required"&&S(serviceView.Status,"auth_state")!="login")Text("ReceiveText","重连未完成："+S(serviceView.Status,"reconnect_error"));
  if(serviceView.CanReply&&S(serviceView.Status,"self_test_error").Length>0&&S(serviceView.Status,"reconnect_error").Length==0){
   DateTimeOffset due;
   string next=DateTimeOffset.TryParse(S(serviceView.Status,"self_test_next_poll_at"),out due)?" · "+due.ToLocalTime().ToString("HH:mm:ss")+" 再检查":"";
   if(serviceView.State=="监听已连接"){
    Text("StateText","本人私聊延迟");
    Text("ReceiveText","监听已连接"+next+(updateLabel.Length>0?" · "+updateLabel:""));
   }else Text("ReceiveText","本人私聊延迟"+next);
   Find<System.Windows.Shapes.Ellipse>("StateDot").Fill=B("#B87212");
  }
  bool warning=!Preview&&(!serviceView.CanReply||serviceView.NeedsVerify||S(serviceView.Status,"self_test_error").Length>0||S(serviceView.Status,"reconnect_error").Length>0);
  if(warning&&!connectionWarning)SetHealth(true);
  connectionWarning=warning;
  Find<TextBlock>("ReceiveText").ToolTip=serviceView.Detail;
  if(startMenu!=null)startMenu.Enabled=!Preview&&serviceView.CanStart;if(stopMenu!=null)stopMenu.Enabled=!Preview&&serviceView.CanStop;
  DateTimeOffset heartbeat;
  Text("HeartbeatText",serviceView.CanStop&&DateTimeOffset.TryParse(S(serviceView.Status,"heartbeat"),out heartbeat)?"后台心跳 "+heartbeat.ToLocalTime().ToString("HH:mm:ss")+" · 关闭后驻留托盘":"关闭窗口后继续驻留托盘");
 }
 bool delegateMode;
 readonly Dictionary<string,string> intentions=new Dictionary<string,string>();
 readonly HashSet<string> delegated=new HashSet<string>();
 Dictionary<string,string> DraftsFor(bool useTwin){return useTwin?intentions:drafts;}
 void SaveDraft() {
  if(selectedKey.Length==0||updating)return;
  DraftsFor(delegateMode)[selectedKey]=Find<TextBox>("ReplyInput").Text;
  var target=Find<ComboBox>("ReplyTarget").SelectedItem as ReplyTarget;
  if(!delegateMode&&target!=null&&drafts[selectedKey].Length>0)selectedTargets[selectedKey]=target.Key;
 }
 void SaveDraftFile() {
  SaveDraft();
  SaveHostReceipt(Path.Combine(Runtime,"composer-drafts.json"),drafts);
  SaveHostReceipt(Path.Combine(Runtime,"composer-intents.json"),intentions);
  SaveHostReceipt(Path.Combine(Runtime,"composer-targets.json"),selectedTargets);
 }
 void InitMode() {
  var mode=Find<ComboBox>("SendMode");
  mode.ItemsSource=new[]{"我来回复","分身代发"};
  mode.SelectedIndex=0;
  mode.SelectionChanged+=delegate{
   if(updating||selectedKey.Length==0)return;
   SaveDraft();
   if(mode.SelectedIndex==1)delegated.Add(selectedKey);else delegated.Remove(selectedKey);
   LoadComposer();
   UpdateButtons(Find<ListBox>("MessageList").SelectedItem as MessageView);
   Find<TextBox>("ReplyInput").Focus();
  };
  var bar=Find<Border>("Segments");
  bar.SizeChanged+=delegate{PositionFilter(false);};
 }
 void LoadComposer() {
  updating=true;
  delegateMode=delegated.Contains(selectedKey);
  Find<ComboBox>("SendMode").SelectedIndex=delegateMode?1:0;
  string text;DraftsFor(delegateMode).TryGetValue(selectedKey,out text);
  var input=Find<TextBox>("ReplyInput");input.Text=text??"";input.CaretIndex=input.Text.Length;
  Find<Button>("ProactiveButton").Visibility=Find<TextBlock>("DirectNotice").Visibility=delegateMode?Visibility.Visible:Visibility.Collapsed;
  Find<Button>("SendButton").Visibility=Find<DockPanel>("QuoteBar").Visibility=delegateMode?Visibility.Collapsed:Visibility.Visible;
  Text("Placeholder",delegateMode?"告诉分身你想表达什么…":"回复"+Find<TextBlock>("PersonText").Text+"…");
  input.ToolTip=delegateMode?"点击「生成并发送」直接发到当前会话":"Ctrl+Enter 发送，Enter 换行";
  System.Windows.Automation.AutomationProperties.SetName(input,delegateMode?"分身代发意图":"回复正文");
  updating=false;
 }
 void QueueAction(string action) {
  if((action=="reply"&&delegateMode)||(action=="proactive"&&!delegateMode))return;
  if(!Preview&&!controller.Inspect().CanReply){Text("ActionHint","请先启动监听，再处理消息。");return;}
  var row=Find<ListBox>("MessageList").SelectedItem as MessageView;var target=Find<ComboBox>("ReplyTarget").SelectedItem as ReplyTarget;if(row==null||(target==null&&action=="reply"))return;
  if(row.Key!=selectedKey||pendingActions.Values.Any(p=>p.Person==row.Key))return;
  if(action=="proactive"&&processingTasks.ContainsKey(ConversationScope(row))){Text("ActionHint","此会话正在处理，请先停止或等待完成。");return;}
  if(action=="proactive"&&(controller.Inspect().AiPaused||controller.ConversationPaused(ConversationScope(row)))){Text("ActionHint","请先恢复 AI 和此会话，再主动发言。");return;}
  string reply=Find<TextBox>("ReplyInput").Text.Trim();
  if(action=="reply"&&String.IsNullOrWhiteSpace(reply)){Text("ActionHint","先填写要发送的内容");return;}
  if((action=="reply"||action=="proactive")&&reply.Length>2000){Text("ActionHint","正文或表达目的不能超过 2000 字");return;}
  string id=Guid.NewGuid().ToString("N");
  Write(Path.Combine(Runtime,"actions",id+".json"),new {id=id,action=action,key=target==null?"":target.Key,scope=ConversationScope(row),text=action=="reply"||action=="proactive"?reply:"",items=action=="done"?row.AttentionItems:null});
  pendingActions[id]=new PendingAction{Person=row.Key,Text=reply,Action=action};
  hints[row.Key]=action=="proactive"?"正在读取此会话上下文，生成后直接发送…":action=="reply"?"正在发送到钉钉…":"正在更新当前会话的待办…";
  UpdateButtons(row);
 }
 void RenderStopReply(MessageView row) {
  Dictionary<string,object> task=null;
  bool available=!Preview&&row!=null&&processingTasks.TryGetValue(ConversationScope(row),out task)&&S(task,"reply_token").Length>0;
  var stop=Find<Button>("StopReplyButton");
  stop.Tag=available?task:null;stop.Visibility=available?Visibility.Visible:Visibility.Collapsed;
  stop.IsEnabled=available&&!pendingActions.Values.Any(p=>p.Person==row.Key&&p.Action=="stop_reply");
 }
 void StopReply() {
  var row=Find<ListBox>("MessageList").SelectedItem as MessageView;
  var button=Find<Button>("StopReplyButton");
  var task=button.Tag as Dictionary<string,object>;
  if(Preview||row==null||task==null||S(task,"key")!=ConversationScope(row)||S(task,"reply_token").Length==0)return;
  string id="stop-"+Guid.NewGuid().ToString("N");
  try{Write(Path.Combine(Runtime,"actions",id+".json"),new {id=id,action="stop_reply",scope=S(task,"key"),reply_token=S(task,"reply_token")});}
  catch(System.IO.IOException ex){Text("ActionHint","终止请求未保存："+ex.Message);return;}
  pendingActions[id]=new PendingAction{Person=row.Key,Action="stop_reply"};
  hints[row.Key]="正在终止所选回复…";
  UpdateButtons(row);
 }
 void PollActions() {
  foreach(string id in pendingActions.Keys.ToList()) {
   string path=Path.Combine(Runtime,"action-results",id+".json");if(!File.Exists(path))continue;
   var receipt=Read(path);var pending=pendingActions[id];string state=S(receipt,"state");
   if(pending.Action=="owner_item"){
    Text("OwnerBoardHint",S(receipt,"reason","事项状态已更新"));pendingActions.Remove(id);lastVersion="";continue;
   }
   if(state=="generating"){hints[pending.Person]=S(receipt,"reason");continue;}
   hints[pending.Person]=state=="sent"?"已发到钉钉，并读回核验":S(receipt,"reason",state=="done"?"当前会话已标记处理完成":"操作未完成，正文已保留");
   if(state=="done")lastVersion="";
   var saved=DraftsFor(pending.Action=="proactive");
   if(state=="sent"&&saved.ContainsKey(pending.Person)&&saved[pending.Person].Trim()==pending.Text){
    saved[pending.Person]="";
    if(pending.Action=="reply")selectedTargets.Remove(pending.Person);
    if(selectedKey==pending.Person&&delegateMode==(pending.Action=="proactive"))Find<TextBox>("ReplyInput").Clear();
   }
   pendingActions.Remove(id);
  }
  var row=Find<ListBox>("MessageList").SelectedItem as MessageView;UpdateButtons(row);
 }
 bool InDetail(){return Find<Grid>("ConversationPane").Visibility==Visibility.Visible;}
 void ShowOwnerBoard(bool show) {
  SaveDraft();SelectNavigation(show?"OwnerBoardButton":"ChatsButton",show?"OwnerBoard":"Workspace");
  if(show)RenderOwnerBoard();
 }
 void ShowSettings(bool show) {
  if(show&&Find<Grid>("SettingsPanel").Visibility==Visibility.Visible)return;
  SaveDraft();
  Text("SettingsSummary",Find<TextBlock>("ModelText").Text+" · "+serviceView.State);
  SelectNavigation(show?"SettingsButton":"ChatsButton",show?"SettingsPanel":"Workspace");
  if(show)ReplyPolicyCall(false);
 }
 void OpenDetail(bool owner) {
  if(Find<ListBox>("MessageList").SelectedItem==null)return;
  if(InDetail()&&!owner&&!fromBoard)return;
  fromBoard=owner;
  SelectNavigation(owner?"OwnerBoardButton":"ChatsButton","ConversationPane");
  var row=(MessageView)Find<ListBox>("MessageList").SelectedItem;
  RenderTimeline(row,true);RenderApprovals(row);RefreshConversationState();
  if(owner)Find<Button>("BackToStream").Focus();
 }
 void ReturnToList() {
  ShowOwnerBoard(fromBoard);
  if(!fromBoard){
   var list=Find<ListBox>("MessageList");
   if(list.SelectedItem!=null)list.ScrollIntoView(list.SelectedItem);
   list.Focus();
  }
 }
 void ResumeConversation() {
  ShowOwnerBoard(false);
  if(Find<ListBox>("MessageList").SelectedItem!=null)OpenDetail(false);
 }
 void LayoutInbox(double width) {
  Find<ColumnDefinition>("SidebarColumn").MaxWidth=Math.Max(252,Math.Min(440,width-574));
 }
 void SelectNavigation(string active,string pane) {
  var target=Find<Grid>(pane);
  bool entering=target.Visibility!=Visibility.Visible;
  foreach(string page in new[]{"OwnerBoard","SettingsPanel","ConversationPane"})
   Find<Grid>(page).Visibility=page==pane?Visibility.Visible:Visibility.Collapsed;
  Find<Grid>("Workspace").Visibility=Visibility.Visible;
  Find<StackPanel>("Welcome").Visibility=pane=="Workspace"?Visibility.Visible:Visibility.Collapsed;
  bool back=fromBoard&&pane=="ConversationPane";
  Find<Button>("BackToStream").Visibility=back?Visibility.Visible:Visibility.Collapsed;
  Find<Border>("HeaderAvatar").Visibility=back?Visibility.Collapsed:Visibility.Visible;
  foreach(string name in new[]{"OwnerBoardButton","SettingsButton"}) {
   var button=Find<Button>(name);
   button.Background=name==active?B("#DEDEE2"):Brushes.Transparent;
   System.Windows.Automation.AutomationProperties.SetItemStatus(button,name==active?"当前页面":"");
  }
  if(entering&&pane!="Workspace")WorkbenchMotion.Reveal(target);
 }
 string replyPolicyVersion="";bool replyPolicyBusy,replyPolicySucceeded;
 void ReplyPolicyCall(bool save) {
  if(replyPolicyBusy)return;
  var enabled=Find<CheckBox>("ReplyPolicyEnabled");var prompt=Find<TextBox>("ReplyPolicyPrompt");var principles=Find<TextBox>("CommunicationPrompt");var button=Find<Button>("ReplyPolicySave");
  if(Preview){Text("ReplyPolicyHint","界面预览 · 不修改实际回复限制");return;}
  object request=save?(object)new {action="save",version=replyPolicyVersion,enabled=enabled.IsChecked==true,prompt=prompt.Text,communication_prompt=principles.Text}:(object)new {action="snapshot"};
  replyPolicyBusy=true;replyPolicySucceeded=false;enabled.IsEnabled=prompt.IsEnabled=principles.IsEnabled=button.IsEnabled=false;Text("ReplyPolicyHint",save?"正在保存…":"正在读取…");
  ThreadPool.QueueUserWorkItem(delegate {
   Dictionary<string,object> result=null;string error=null;
   try {
    result=TwinSettingsUi.Call(Root,"reply_policy.py",request,45000);
   } catch(Exception ex){error=ex.Message;}
   window.Dispatcher.BeginInvoke(new Action(delegate {
    replyPolicyBusy=false;
    if(error!=null){Text("ReplyPolicyHint",error);enabled.IsEnabled=prompt.IsEnabled=principles.IsEnabled=replyPolicyVersion.Length>0;button.IsEnabled=replyPolicyVersion.Length>0;return;}
    replyPolicyVersion=Convert.ToString(result["version"]);enabled.IsChecked=Convert.ToBoolean(result["enabled"]);prompt.Text=Convert.ToString(result["prompt"]);principles.Text=Convert.ToString(result["communication_prompt"]);
    replyPolicySucceeded=true;
    enabled.IsEnabled=prompt.IsEnabled=principles.IsEnabled=button.IsEnabled=true;
    Text("ReplyPolicyHint",result.ContainsKey("read_error")?Convert.ToString(result["read_error"]):save?Convert.ToString(result["message"]):enabled.IsChecked==true?"当前已启用；修改后点击保存。":"当前未启用；关闭时保留文字。");
   }));
  });
 }
 void QueueOwnerItem(Dictionary<string,object> item,string status) {
  if(!Preview&&!controller.Inspect().CanReply){Text("OwnerBoardHint","请先启动监听，再更新事项状态。");return;}
  if(pendingActions.Values.Any(p=>p.ItemId==S(item,"id")))return;
  string id=Guid.NewGuid().ToString("N");
  Write(Path.Combine(Runtime,"actions",id+".json"),new {id=id,action="owner_item",item_id=S(item,"id"),token=S(item,"token"),status=status});
  pendingActions[id]=new PendingAction{Person=S(item,"scope"),Action="owner_item",ItemId=S(item,"id")};
  Text("OwnerBoardHint","正在更新这一项…");RenderOwnerBoard();
 }
 void OpenOwnerSource(Dictionary<string,object> item) {
  string scope=S(item,"scope");string key=scope.StartsWith("direct:")?scope.Substring(7):scope;
  SaveDraft();pendingOnly=activeOnly=false;Find<TextBox>("SearchBox").Text="";Filter();
  var row=messages.FirstOrDefault(m=>m.Key==key);
  if(row==null){Text("OwnerBoardHint","当前会话列表未包含此来源；事项卡中的来源原文仍可查看。");return;}
  Find<ListBox>("MessageList").SelectedItem=row;
  var target=row.Targets.FirstOrDefault(t=>t.Key==S(item,"source_key"));
  if(target!=null)Find<ComboBox>("ReplyTarget").SelectedItem=target;
  OpenDetail(true);
 }
 void BoardCount(int count) {
  Text("BoardCount",count.ToString());
  Find<Border>("BoardBadge").Visibility=count>0?Visibility.Visible:Visibility.Collapsed;
 }
 void RenderOwnerBoard() {
  boardCanReply=!Preview&&serviceView.CanReply;
  string[] states={"todo","in_progress","done"};string[] panels={"OwnerTodoItems","OwnerProgressItems","OwnerDoneItems"};
  string[] labels={"待办","处理中","已处理"};string[] counts={"OwnerTodoCount","OwnerProgressCount","OwnerDoneCount"};
  int active=ownerItems.Count(i=>S(i,"status")!="done");
  BoardCount(active);
  Text("OwnerBoardSummary","共 "+ownerItems.Count+" 项 · "+active+" 项待处理");
  for(int column=0;column<states.Length;column++){
   string state=states[column];var panel=Find<StackPanel>(panels[column]);panel.Children.Clear();
   var rows=ownerItems.Where(i=>S(i,"status")==state).ToList();Text(counts[column],labels[column]+"  "+rows.Count);
   if(state=="done"&&!Find<Expander>("CompletedToggle").IsExpanded)continue;
   if(rows.Count==0)panel.Children.Add(new TextBlock{Text=state=="todo"?"暂无待办事项":state=="in_progress"?"暂无处理中的事项":"处理完成的事项会保留在这里",Foreground=B("#68686F"),FontSize=12,TextWrapping=TextWrapping.Wrap,Margin=new Thickness(8,16,8,0)});
   foreach(var item in rows){
    var body=new StackPanel();body.Children.Add(new TextBlock{Text=S(item,"kind_label","需要关注")+" · "+PriorityLabel(item),FontSize=12,Foreground=B(Priority(item)>=3?"#AC3732":"#68686F"),Margin=new Thickness(0,0,0,6)});
    body.Children.Add(new TextBlock{Text=S(item,"title"),FontSize=13,FontWeight=FontWeights.SemiBold,TextWrapping=TextWrapping.Wrap});
    string sync=S(item,"ding_state");string ding=sync=="synced"?"已同步到钉钉待办":sync=="queued"||sync=="submitting"?"钉钉待办同步中":sync=="failed"?"钉钉待办创建失败":sync=="unknown"||sync=="unverified"?"钉钉待办待核对":"";
    if(ding.Length>0)body.Children.Add(new TextBlock{Text=ding,FontSize=11,Foreground=B("#68686F"),Margin=new Thickness(0,4,0,0)});
    string detail=S(item,"question");if(S(item,"context").Length>0)detail+="\n\n背景："+S(item,"context");
    body.Children.Add(new TextBlock{Text=detail,TextWrapping=TextWrapping.Wrap,FontSize=12,Foreground=B("#49494F"),Margin=new Thickness(0,9,0,9)});
    var source=new StackPanel();source.Children.Add(new TextBlock{Text=S(item,"source_name")+" · "+S(item,"source_sender"),FontSize=10,Foreground=B("#68686F"),TextWrapping=TextWrapping.Wrap});
    source.Children.Add(new TextBox{Text=S(item,"source_message"),IsReadOnly=true,TextWrapping=TextWrapping.Wrap,FontSize=11,MaxHeight=120,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Margin=new Thickness(0,6,0,0),Padding=new Thickness(7),Background=B("#F4F4F6")});
    body.Children.Add(new Expander{Header=new TextBlock{Text="来源："+S(item,"source_name"),TextWrapping=TextWrapping.Wrap,FontSize=11},Content=source,Margin=new Thickness(0,0,0,10)});
    var buttons=new WrapPanel();var open=new Button{Content="查看会话",Padding=new Thickness(8,5,8,5),FontSize=12,Margin=new Thickness(0,0,6,5)};
    open.Click+=delegate{OpenOwnerSource(item);};buttons.Children.Add(open);
    bool busy=pendingActions.Values.Any(p=>p.ItemId==S(item,"id"));
    if(state!="in_progress"&&state!="done"){
     var start=new Button{Content="开始处理",Style=(Style)window.Resources["PrimaryButton"],Padding=new Thickness(8,5,8,5),FontSize=12,Margin=new Thickness(0,0,6,5),IsEnabled=!busy&&!Preview&&serviceView.CanReply};
     start.Click+=delegate{QueueOwnerItem(item,"in_progress");};buttons.Children.Add(start);
    }
    var done=new Button{Content=busy?"更新中…":state=="done"?"重新打开":"已处理",Padding=new Thickness(8,5,8,5),FontSize=12,Margin=new Thickness(0,0,0,5),IsEnabled=!busy&&!Preview&&serviceView.CanReply};
    string next=state=="done"?"todo":"done";done.Click+=delegate{QueueOwnerItem(item,next);};buttons.Children.Add(done);buttons.VerticalAlignment=VerticalAlignment.Center;
    var line=new DockPanel();DockPanel.SetDock(buttons,Dock.Right);line.Children.Add(buttons);body.Margin=new Thickness(0,0,20,0);line.Children.Add(body);
    panel.Children.Add(new Border{Tag=S(item,"id"),Child=line,Background=Brushes.White,BorderBrush=B("#E4E4E7"),BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(14),Padding=new Thickness(18,14,18,8),Margin=new Thickness(0,0,0,10)});
   }
  }
 }
 void UpdateButtons(MessageView row) {
  bool busy=row!=null&&pendingActions.Values.Any(p=>p.Person==row.Key);
  bool scopedPaused=row!=null&&row.Taken;
  bool aiBusy=row!=null&&processingTasks.ContainsKey(ConversationScope(row));
  RenderStopReply(row);
  Find<Button>("StopConversationButton").IsEnabled=row!=null&&!Preview;
  Find<Button>("StopConversationButton").Content=scopedPaused?"交回分身":"人工接管";
  Find<Button>("ProactiveButton").IsEnabled=row!=null&&!busy&&!aiBusy&&!Preview&&serviceView.CanReply&&!serviceView.AiPaused&&!scopedPaused;
  Find<Button>("ProactiveButton").Content=busy&&pendingActions.Values.Any(p=>p.Person==row.Key&&p.Action=="proactive")?"正在准备…":"生成并发送";
  Find<Button>("DoneButton").Visibility=row!=null&&row.Pending>0?Visibility.Visible:Visibility.Collapsed;
  Find<Button>("SendButton").IsEnabled=row!=null&&Find<ComboBox>("ReplyTarget").SelectedItem!=null&&!busy&&!Preview&&serviceView.CanReply;
  Find<Button>("DoneButton").IsEnabled=row!=null&&row.Pending>0&&!busy&&!Preview&&serviceView.CanReply;
  Find<Button>("DoneButton").Content=busy&&pendingActions.Values.Any(p=>p.Person==row.Key&&p.Action=="done")?"正在标记…":row!=null&&row.Decision=="owner_handled"?"已处理":"标为已处理";
  Find<Button>("DoneButton").ToolTip="将当前显示的待处理事项标为本人已处理；保留发送回执，不中断正在运行的任务。";
  Find<TextBox>("ReplyInput").IsEnabled=row!=null;Find<ComboBox>("ReplyTarget").IsEnabled=row!=null&&row.Targets.Count>0;
  Text("ActionHint",row==null?"":!serviceView.CanReply?"监听已暂停，可先写草稿":hints.ContainsKey(row.Key)?hints[row.Key]:
   delegateMode&&(serviceView.AiPaused||scopedPaused)?"自动回复已暂停，仍可手动回复":
   !delegateMode&&row.Targets.Count>0&&Find<ComboBox>("ReplyTarget").SelectedItem==null?"原引用已不在列表中，请重新选择消息。":"");
 }
 BitmapImage ReadImage(string path,int decodeWidth) {
  string full=Path.GetFullPath(path),root=Path.GetFullPath(Path.Combine(Runtime,"media"))+Path.DirectorySeparatorChar;
  if(!full.StartsWith(root,StringComparison.OrdinalIgnoreCase)||!File.Exists(full))throw new IOException("图片缓存不存在");
  var bitmap=new BitmapImage();bitmap.BeginInit();bitmap.CacheOption=BitmapCacheOption.OnLoad;
  if(decodeWidth>0)bitmap.DecodePixelWidth=decodeWidth;
  using(var stream=new FileStream(full,FileMode.Open,FileAccess.Read,FileShare.Read)){bitmap.StreamSource=stream;bitmap.EndInit();}
  bitmap.Freeze();return bitmap;
 }
 void ShowImage(string path) {
  try {
   var bitmap=ReadImage(path,0);
   if(imagePreview!=null)imagePreview.Close();
   var preview=new Window{Owner=window,Title="查看图片",Width=Math.Min(1000,SystemParameters.WorkArea.Width*.85),Height=Math.Min(760,SystemParameters.WorkArea.Height*.85),MinWidth=400,MinHeight=300,WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=B("#F4F4F6")};
   imagePreview=preview;preview.Closed+=delegate{if(imagePreview==preview)imagePreview=null;};
   var layout=new DockPanel();var toolbar=new StackPanel{Orientation=Orientation.Horizontal,Margin=new Thickness(16,10,16,10)};DockPanel.SetDock(toolbar,Dock.Top);layout.Children.Add(toolbar);
   toolbar.Children.Add(new TextBlock{Text=bitmap.PixelWidth+" × "+bitmap.PixelHeight+"  ·  滑动缩放",VerticalAlignment=VerticalAlignment.Center,Foreground=B("#49494F"),Margin=new Thickness(0,0,18,0)});
   var zoom=new Slider{Minimum=.1,Maximum=3,Width=160,VerticalAlignment=VerticalAlignment.Center};toolbar.Children.Add(zoom);
   var percent=new TextBlock{Width=48,VerticalAlignment=VerticalAlignment.Center,Margin=new Thickness(10,0,14,0),Foreground=B("#49494F")};toolbar.Children.Add(percent);
   var actual=new Button{Content="100%",Padding=new Thickness(10,4,10,4),Margin=new Thickness(0,0,8,0)};toolbar.Children.Add(actual);
   var fit=new Button{Content="适应窗口",Padding=new Thickness(10,4,10,4)};toolbar.Children.Add(fit);
   var picture=new Image{Source=bitmap,Width=bitmap.PixelWidth,Height=bitmap.PixelHeight,Stretch=Stretch.Fill,HorizontalAlignment=HorizontalAlignment.Center,VerticalAlignment=VerticalAlignment.Center};
   var scale=new ScaleTransform(1,1);picture.LayoutTransform=scale;
   var scroll=new ScrollViewer{Content=picture,HorizontalScrollBarVisibility=ScrollBarVisibility.Auto,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Padding=new Thickness(16)};layout.Children.Add(scroll);
   Action fitImage=delegate{zoom.Value=Math.Max(.1,Math.Min(1,Math.Min((preview.ActualWidth-50)/bitmap.PixelWidth,(preview.ActualHeight-115)/bitmap.PixelHeight)));};
   zoom.ValueChanged+=delegate{scale.ScaleX=scale.ScaleY=zoom.Value;percent.Text=Math.Round(zoom.Value*100)+"%";};actual.Click+=delegate{zoom.Value=1;};fit.Click+=delegate{fitImage();};
   preview.PreviewKeyDown+=delegate(object sender,KeyEventArgs e){if(e.Key==Key.Escape){preview.Close();e.Handled=true;}};
   preview.Content=layout;preview.Loaded+=delegate{fitImage();};preview.Show();
  }catch {MessageBox.Show(window,"本地图片暂时无法打开，请查看这条消息的下载状态。","图片未打开",MessageBoxButton.OK,MessageBoxImage.Information);}
 }
 void RenderApprovals(MessageView row) {
  var panel=Find<StackPanel>("ApprovalPanel");panel.Children.Clear();
  var toggle=Find<Expander>("ApprovalToggle");
  bool pending=row!=null&&row.Approvals.Count>0;
  string key=pending?row.Key+"\n"+S(row.Approvals[0],"id"):"";
  if(!pending||key!=(toggle.Tag as string))toggle.IsExpanded=false;
  toggle.Tag=key;toggle.Visibility=pending?Visibility.Visible:Visibility.Collapsed;
  if(pending)toggle.Header=row.Approvals.Count+" 项待确认    ·    查看请求并决定";
  if(row==null)return;
  foreach(var item in row.Approvals)panel.Children.Add(ApprovalCard(row,item));
 }
 string ApprovalResponseFolder(Dictionary<string,object> item){return S(item,"method")=="twin/informationDisclosure"?"information-responses":"codex-approval-responses";}
 bool SubmitApproval(Dictionary<string,object> item,string scope,object answer,out string hint) {
  string path=Path.Combine(Runtime,ApprovalResponseFolder(item),S(item,"id")+".json");
  try {
   if(File.Exists(path)){hint="本次请求已有决定，保留最先提交的结果。";return true;}
   if(item.ContainsKey("expires")&&Convert.ToDouble(item["expires"])<=(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds){
    hint="本次请求已过期，未提交决定。";return true;
   }
   if(S(item,"scope",scope)!=scope){hint="请求不属于当前会话，未提交决定。";return false;}
   Write(path,answer);
   hint="决定已提交，等待后台确认结果。";return true;
  }catch(IOException ex){
   if(File.Exists(path)){hint="本次请求已有决定，保留最先提交的结果。";return true;}
   hint="未提交决定："+ex.Message;return false;
  }catch(Exception ex){hint="未提交决定："+ex.Message;return false;}
 }
 FrameworkElement ApprovalTitle(string id,string text,bool floating) {
  var title=new TextBlock{Text=floating?"分身 · 待确认":text,FontSize=floating?11:14,FontWeight=floating?FontWeights.Normal:FontWeights.SemiBold,Foreground=B(floating?"#68686F":"#1D1D1F"),VerticalAlignment=VerticalAlignment.Center};
  if(!floating)return title;
  var heading=new DockPanel();var dismiss=new Button{Content="−",FontFamily=new FontFamily("Segoe UI"),FontSize=18,Width=26,MinHeight=24,Height=24,Padding=new Thickness(0),BorderThickness=new Thickness(0),Background=Brushes.Transparent,Foreground=B("#68686F"),ToolTip="收起到右侧，稍后继续确认"};DockPanel.SetDock(dismiss,Dock.Right);heading.Children.Add(dismiss);heading.Children.Add(title);
  System.Windows.Automation.AutomationProperties.SetName(dismiss,"收起到右侧");
  dismiss.Click+=delegate{CollapseApprovalPopup(id);};return heading;
 }
 Border InformationCard(MessageView row,Dictionary<string,object> item,bool floating=false){
  string id=S(item,"id");var body=new StackPanel();
  body.Children.Add(ApprovalTitle(id,"是否允许提供本次信息？",floating));
  string details="咨询者："+S(item,"requester")+"\n接收范围："+S(item,"approval_scope")+"\n\n原问题：\n"+S(item,"question")+"\n\n拟提供的信息："+S(item,"reason");
  if(item.ContainsKey("sources"))details+="\n需要查询："+String.Join("、",((IEnumerable)item["sources"]).Cast<object>().Select(Convert.ToString).ToArray());
  body.Children.Add(new TextBox{Text=details,IsReadOnly=true,TextWrapping=TextWrapping.Wrap,MaxHeight=floating?200:270,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,Margin=new Thickness(0,12,0,12)});
  body.Children.Add(new TextBlock{Text="这是信息提供确认。批准前不会把私人资料交给 AI 查询；此次确认不授予 Codex 执行权限。",TextWrapping=TextWrapping.Wrap,Foreground=B("#49494F")});
  string draftKey=id+":information";
  string savedChoice;int selected=0;if(approvalDrafts.TryGetValue(draftKey,out savedChoice))Int32.TryParse(savedChoice,out selected);
  var choice=new ComboBox{ItemsSource=new[]{"请选择","允许回答本次问题","不提供此信息"},SelectedIndex=selected,MinHeight=36,Margin=new Thickness(0,12,0,8)};body.Children.Add(choice);
  var third=new CheckBox{Content="本次允许提供问题所必需的第三方个人明细（默认不允许）",IsChecked=false,IsEnabled=false,Margin=new Thickness(0,4,0,12)};body.Children.Add(third);
  var submit=new Button{Content="提交决定",IsEnabled=false,HorizontalAlignment=HorizontalAlignment.Left,Padding=new Thickness(12,7,12,7)};body.Children.Add(submit);
  Func<bool> alreadyAnswered=()=>File.Exists(Path.Combine(Runtime,"information-responses",id+".json"));
  submit.IsEnabled=selected>0&&!alreadyAnswered();third.IsEnabled=selected==1&&!alreadyAnswered();
  third.IsChecked=third.IsEnabled&&approvalDrafts.ContainsKey(draftKey+":details");
  choice.SelectionChanged+=delegate{approvalDrafts[draftKey]=choice.SelectedIndex.ToString();submit.IsEnabled=choice.SelectedIndex>0&&!alreadyAnswered();third.IsEnabled=choice.SelectedIndex==1&&!alreadyAnswered();if(!third.IsEnabled)third.IsChecked=false;};
  third.Checked+=delegate{approvalDrafts[draftKey+":details"]="1";};third.Unchecked+=delegate{approvalDrafts.Remove(draftKey+":details");};
  var feedback=new TextBlock{TextWrapping=TextWrapping.Wrap,Foreground=B("#49494F"),Margin=new Thickness(0,8,0,0)};body.Children.Add(feedback);
  submit.Click+=delegate{
   if(choice.SelectedIndex<=0)return;
   string scope=ConversationScope(row),hint;
   if(SubmitApproval(item,scope,new{id=id,scope=scope,turn_id=S(item,"turn_id"),decision=choice.SelectedIndex==1?"accept":"decline",source="desktop_popup",third_party_details=third.IsChecked==true},out hint)){
    approvalDrafts.Remove(draftKey);approvalDrafts.Remove(draftKey+":details");
    submit.IsEnabled=false;choice.IsEnabled=false;third.IsEnabled=false;CloseApprovalPopup(id);
   }
   feedback.Text=hint;Text("ActionHint",hint);
  };
  return new Border{Child=body,Padding=new Thickness(16),Background=Brushes.White,BorderBrush=B("#E4E4E7"),BorderThickness=new Thickness(1)};
 }
 Border ApprovalCard(MessageView row,Dictionary<string,object> item,bool floating=false) {
   if(S(item,"method")=="twin/informationDisclosure")return InformationCard(row,item,floating);
   string id=S(item,"id"),method=S(item,"method");var body=new StackPanel();
   if(floating)body.Children.Add(ApprovalTitle(id,method=="item/tool/requestUserInput"?"AI 需要你的回答":"有一项操作待确认",floating));
   if(floating&&Priority(item)>0)body.Children.Add(new TextBlock{Text=PriorityLabel(item),Foreground=B(Priority(item)>=3?"#AC3732":"#68686F"),FontSize=11,Margin=new Thickness(0,8,0,3)});
   string detail="会话："+row.Sender+"\n授权范围："+S(item,"approval_scope","仅本次操作")+"\n"+S(item,"reason");
   if(S(item,"importance_reason").Length>0)detail+="\n影响："+S(item,"importance_reason");
   if(S(item,"urgency_reason").Length>0)detail+="\n时效："+S(item,"urgency_reason");
   if(S(item,"command").Length>0)detail+="\n命令："+S(item,"command");
   if(S(item,"cwd").Length>0)detail+="\n目录："+S(item,"cwd");
   if(item.ContainsKey("permissions")&&item["permissions"]!=null)detail+="\n请求权限："+Json.Serialize(item["permissions"]);
   if(S(item,"grant_root").Length>0)detail+="\n请求文件范围："+S(item,"grant_root")+"（本次决定不保存为会话授权）";
   if(item.ContainsKey("changes")){
    var proposed=D(item["changes"]);
    if(proposed.ContainsKey("changes"))foreach(object raw in (IEnumerable)proposed["changes"]){var change=D(raw);detail+="\n\n文件："+S(change,"path")+"\n"+S(change,"diff");}
   }
   if(item.ContainsKey("expires"))detail+="\n有效期至："+new DateTime(1970,1,1,0,0,0,DateTimeKind.Utc).AddSeconds(Convert.ToDouble(item["expires"])).ToLocalTime().ToString("HH:mm:ss");
   var details=new TextBox{Text=detail.Trim(),IsReadOnly=true,TextWrapping=TextWrapping.Wrap,FontSize=12,Foreground=B("#49494F"),Margin=new Thickness(0,6,0,6),MaxHeight=floating?190:340,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
   if(floating){
    body.Children.Add(new TextBlock{Text=S(item,"reason",method=="item/tool/requestUserInput"?"需要你补充信息":"允许本次操作？"),FontSize=13,FontWeight=FontWeights.SemiBold,Foreground=B("#1D1D1F"),TextWrapping=TextWrapping.Wrap,LineHeight=24,MaxHeight=72,TextTrimming=TextTrimming.CharacterEllipsis,Margin=new Thickness(0,9,0,6)});
    body.Children.Add(new TextBlock{Text=S(item,"approval_scope","仅本次操作"),FontSize=12,Foreground=B("#68686F"),TextWrapping=TextWrapping.Wrap,MaxHeight=40,Margin=new Thickness(0,0,0,10)});
    details.Background=B("#F4F4F6");details.BorderThickness=new Thickness(0);
    var disclosure=new Expander{Header="查看操作详情",Content=details,FontSize=11,Foreground=B("#68686F"),Margin=new Thickness(0,0,0,10)};body.Children.Add(disclosure);
   }else {
    body.Children.Add(new TextBlock{Text=(method=="item/tool/requestUserInput"?"请补充信息":"操作授权")+"    ·    "+PriorityLabel(item),FontWeight=FontWeights.SemiBold,Foreground=B(Priority(item)>=3?"#AC3732":"#49494F")});
    details.BorderThickness=new Thickness(0);details.Padding=new Thickness(0);details.MaxHeight=88;
    body.Children.Add(details);
   }
   bool dual=item.ContainsKey("native")&&Convert.ToBoolean(item["native"]);
   if(dual||floating){string hint=dual?"钉钉也可确认":"仅本次有效";if(item.ContainsKey("expires"))hint+=" · "+new DateTime(1970,1,1,0,0,0,DateTimeKind.Utc).AddSeconds(Convert.ToDouble(item["expires"])).ToLocalTime().ToString("HH:mm")+" 前";body.Children.Add(new TextBlock{Text=hint,FontSize=11,Foreground=B("#68686F"),Margin=new Thickness(0,2,0,4)});}
   var inputs=new Dictionary<string,TextBox>();
   if(item.ContainsKey("questions"))foreach(object raw in (IEnumerable)item["questions"]) {
    var q=D(raw);string qid=S(q,"id"),draftKey=id+":"+qid;
    body.Children.Add(new TextBlock{Text=S(q,"question"),TextWrapping=TextWrapping.Wrap,FontSize=12,Margin=new Thickness(0,6,0,4)});
    var box=new TextBox{Text=approvalDrafts.ContainsKey(draftKey)?approvalDrafts[draftKey]:"",TextWrapping=TextWrapping.Wrap,AcceptsReturn=true,MinHeight=32,MaxHeight=80,VerticalScrollBarVisibility=ScrollBarVisibility.Auto};
    box.TextChanged+=delegate{approvalDrafts[draftKey]=box.Text;};inputs[qid]=box;body.Children.Add(box);
    if(q.ContainsKey("options")&&q["options"]!=null)foreach(object option in (IEnumerable)q["options"]){
     var choice=D(option);string label=S(choice,"label");var select=new Button{Content=label,ToolTip=S(choice,"description"),HorizontalAlignment=HorizontalAlignment.Left,Padding=new Thickness(8,3,8,3),Margin=new Thickness(0,4,0,0)};
     select.Click+=delegate{box.Text=label;};body.Children.Add(select);
    }
   }
   var buttons=new StackPanel{Orientation=Orientation.Horizontal,Margin=new Thickness(0,8,0,0)};
   var accept=new Button{Content=method=="item/tool/requestUserInput"?"提交回答":S(item,"approval_scope").Contains("文档链接")?"允许编辑此文档":"允许这一次",Padding=new Thickness(10,5,10,5),Margin=new Thickness(0,0,8,0)};
   var decline=new Button{Content="拒绝",Padding=new Thickness(10,5,10,5)};
   if(File.Exists(Path.Combine(Runtime,ApprovalResponseFolder(item),id+".json"))){accept.IsEnabled=false;decline.IsEnabled=false;}
   if(!floating)buttons.Margin=new Thickness(0,2,0,0);
   if(floating){accept.Style=(Style)window.FindResource("PrimaryButton");accept.Padding=new Thickness(16,8,16,8);decline.Padding=new Thickness(16,8,16,8);buttons.HorizontalAlignment=HorizontalAlignment.Right;}
   var feedback=new TextBlock{TextWrapping=TextWrapping.Wrap,Foreground=B("#49494F"),Margin=new Thickness(0,8,0,0)};
   Action<bool> answer=delegate(bool allowed) {
     if(allowed&&inputs.Values.Any(b=>String.IsNullOrWhiteSpace(b.Text))){feedback.Text="请先回答上方的问题。";return;}
     string scope=ConversationScope(row),hint;
     var answers=inputs.ToDictionary(kv=>kv.Key,kv=>(object)new {answers=new[]{kv.Value.Text}});
     if(SubmitApproval(item,scope,new {id=id,scope=scope,turn_id=S(item,"turn_id"),decision=allowed?"accept":"decline",source="desktop_popup",answers=answers},out hint)){
      accept.IsEnabled=false;decline.IsEnabled=false;CloseApprovalPopup(id);
     }
     feedback.Text=hint;Text("ActionHint",hint);
   };
   accept.Click+=delegate{answer(true);};decline.Click+=delegate{answer(false);};buttons.Children.Add(accept);buttons.Children.Add(decline);body.Children.Add(buttons);body.Children.Add(feedback);
   return new Border{Background=Brushes.White,BorderBrush=B("#E4E4E7"),BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(floating?12:7),Padding=new Thickness(floating?18:12),Margin=new Thickness(0,0,0,8),Child=body};
 }
 static int Priority(Dictionary<string,object> item) {return (S(item,"urgency")=="urgent"?4:S(item,"urgency")=="high"?3:0)+(S(item,"importance")=="high"?2:0);}
 static string PriorityLabel(Dictionary<string,object> item) {return (S(item,"importance")=="high"?"重要":"普通重要度")+" · "+(S(item,"urgency")=="urgent"||S(item,"urgency")=="high"?"紧急":"正常时效");}
 void CloseApprovalPopup(string id) {
  Window popup;if(!approvalPopups.TryGetValue(id,out popup))return;
  approvalPopups.Remove(id);closingApprovalPopup=true;try{popup.Close();}finally{closingApprovalPopup=false;}
 }
 void CollapseApprovalPopup(string id) {
  Window popup;if(!approvalPopups.TryGetValue(id,out popup)||popup.Tag!=null)return;
  popup.Tag=popup.Content;popup.BeginAnimation(Window.LeftProperty,null);
  var reopen=new Button{Content="‹  待确认",FontSize=12,Padding=new Thickness(9,6,9,6),BorderThickness=new Thickness(0),Foreground=B("#91510C"),Background=Brushes.Transparent,ToolTip="展开本次确认"};
  popup.Content=new Border{Child=reopen,Background=Brushes.White,BorderBrush=B("#E4E4E7"),BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(10,0,0,10)};
  popup.Width=82;popup.UpdateLayout();var area=SystemParameters.WorkArea;popup.Left=area.Right-popup.Width;popup.Top=area.Top+area.Height*.62;
  reopen.Click+=delegate{popup.Content=popup.Tag;popup.Tag=null;popup.Width=Math.Min(380,area.Width-32);popup.UpdateLayout();popup.Top=area.Bottom-popup.ActualHeight-16;WorkbenchMotion.SlideFromRight(popup,area.Right-popup.Width-16);};
 }
 void SyncApprovalPopups() {
  if(Preview)return;
  var live=new Dictionary<string,Tuple<MessageView,Dictionary<string,object>>>();
  double now=(DateTime.UtcNow-new DateTime(1970,1,1)).TotalSeconds;
  foreach(var row in messages)foreach(var item in row.Approvals){
   string id=S(item,"id");
   if(S(item,"state")=="pending"&&item.ContainsKey("expires")&&Convert.ToDouble(item["expires"])>now&&!File.Exists(Path.Combine(Runtime,ApprovalResponseFolder(item),id+".json")))live[id]=Tuple.Create(row,item);
  }
  foreach(string id in approvalPopups.Keys.ToArray())if(!live.ContainsKey(id))CloseApprovalPopup(id);
  dismissedApprovals.RemoveWhere(id=>!live.ContainsKey(id));
  var candidates=live.Where(p=>!dismissedApprovals.Contains(p.Key)).OrderByDescending(p=>Priority(p.Value.Item2)).ToList();
  if(approvalPopups.Count>0||candidates.Count==0)return;
  var next=candidates[0];string requestId=next.Key;var pair=next.Value;var area=SystemParameters.WorkArea;
  var popup=new Window{Title="分身 · 待确认",Width=Math.Min(380,area.Width-32),MaxHeight=Math.Min(480,area.Height-32),SizeToContent=SizeToContent.Height,Topmost=true,ShowInTaskbar=false,ShowActivated=false,WindowStyle=WindowStyle.None,AllowsTransparency=true,ResizeMode=ResizeMode.NoResize,WindowStartupLocation=WindowStartupLocation.Manual,Background=Brushes.Transparent,FontFamily=new FontFamily("Microsoft YaHei UI"),UseLayoutRounding=true,SnapsToDevicePixels=true,Resources=window.Resources};
  popup.Left=area.Right-popup.Width-16;popup.Top=area.Bottom-popup.MaxHeight-16;
  var card=ApprovalCard(pair.Item1,pair.Item2,true);card.Margin=new Thickness(0);
  popup.Content=new ScrollViewer{Content=card,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,MaxHeight=popup.MaxHeight};
  popup.Closed+=delegate{
   approvalPopups.Remove(requestId);
   if(!closingApprovalPopup)dismissedApprovals.Add(requestId);
  };
  popup.SizeChanged+=delegate{popup.Top=popup.Tag==null?area.Bottom-popup.ActualHeight-16:area.Top+area.Height*.62;};
  approvalPopups[requestId]=popup;CollapseApprovalPopup(requestId);popup.Show();popup.UpdateLayout();popup.Top=area.Top+area.Height*.62;
  WorkbenchMotion.SlideFromRight(popup,area.Right-popup.Width);
 }
 string renderedKey,renderedText;
 void RenderTimeline(MessageView row,bool changed) {
  // A different chat can update the shared snapshot. Keep this reader's
  // scroll position and controls when its text has not changed. Media may
  // finish downloading independently of the text snapshot.
  string snapshot=row!=null&&!row.Timeline.Any(i=>S(i,"image_state").Length>0||(i.ContainsKey("images")&&i["images"] is IEnumerable&&((IEnumerable)i["images"]).Cast<object>().Any()))?Json.Serialize(row.Timeline):null;
  if(!changed&&snapshot!=null&&renderedKey==row.Key&&renderedText==snapshot)return;
  renderedKey=row==null?null:row.Key;renderedText=snapshot;
  var panel=Find<StackPanel>("Timeline");var scroll=Find<ScrollViewer>("TimelineScroll");
  bool atBottom=scroll.ScrollableHeight-scroll.VerticalOffset<30;
  panel.Children.Clear();
  var concerns=Find<StackPanel>("OwnerAttentionPanel");concerns.Children.Clear();Find<Border>("ReasonPanel").Visibility=Visibility.Collapsed;
  Find<StackPanel>("ConversationEmpty").Visibility=row==null||row.Timeline.Count==0?Visibility.Visible:Visibility.Collapsed;
  if(row==null||row.Timeline.Count==0)return;
  foreach(var item in row.Timeline.AsEnumerable().Reverse())if(item.ContainsKey("attention")&&Convert.ToBoolean(item["attention"])){
   var concern=new StackPanel();concern.Children.Add(new TextBlock{Text=S(item,"label"),Foreground=B("#49494F"),FontSize=12,FontWeight=FontWeights.SemiBold,TextWrapping=TextWrapping.Wrap});
   concern.Children.Add(new TextBlock{Text=S(item,"text"),Foreground=B("#49494F"),FontSize=12,TextWrapping=TextWrapping.Wrap,Margin=new Thickness(0,8,0,0),LineHeight=20});
   concerns.Children.Add(new Border{Tag="owner-attention-card",Child=concern,Background=B("#F4F4F6"),BorderBrush=B("#E4E4E7"),BorderThickness=new Thickness(1),CornerRadius=new CornerRadius(8),Padding=new Thickness(12),Margin=new Thickness(0,0,0,8)});
  }
  var toggle=Find<Expander>("ConcernToggle");
  if(changed)toggle.IsExpanded=false;
  if(concerns.Children.Count>0){
   toggle.Header=new TextBlock{Text="需要关注  "+concerns.Children.Count+"  ·  "+S(row.Timeline.Last(t=>t.ContainsKey("attention")&&Convert.ToBoolean(t["attention"])),"label"),Foreground=B("#91510C"),TextTrimming=TextTrimming.CharacterEllipsis,MaxWidth=340};
   Find<Border>("ReasonPanel").Visibility=Visibility.Visible;
  }
  foreach(var item in row.Timeline) {
   if(S(item,"direction")=="note"){
    if(item.ContainsKey("attention")&&Convert.ToBoolean(item["attention"]))continue;
    panel.Children.Add(new TextBlock{Text=S(item,"label")+"\n"+S(item,"text"),Foreground=B("#68686F"),FontSize=11,TextWrapping=TextWrapping.Wrap,Margin=new Thickness(0,0,0,18)});continue;
   }
   bool outbound=S(item,"direction")=="out";
   var stack=new StackPanel{HorizontalAlignment=outbound?HorizontalAlignment.Right:HorizontalAlignment.Left,MaxWidth=608};
   stack.Children.Add(new TextBlock{Text=S(item,"label"),FontSize=11,HorizontalAlignment=stack.HorizontalAlignment,Foreground=B("#6E6E73"),TextWrapping=TextWrapping.Wrap,Margin=new Thickness(5,0,5,3)});
   var body=new StackPanel();
   if(S(item,"quote").Length>0)body.Children.Add(new Border{BorderBrush=B("#D2D2D6"),BorderThickness=new Thickness(2,0,0,0),Padding=new Thickness(8,0,0,0),Margin=new Thickness(0,0,0,8),Child=new TextBlock{Text=S(item,"quote"),FontSize=11,Foreground=B(outbound?"#ECECF1":"#5F5F64"),TextWrapping=TextWrapping.Wrap,MaxHeight=40,ToolTip=S(item,"quote")}});
   int pictures=0;
   if(item.ContainsKey("images"))foreach(object value in (IEnumerable)item["images"]){
    string path=Convert.ToString(value);
    try {
     var picture=new Image{Source=ReadImage(path,560),MaxWidth=400,MaxHeight=240,Stretch=Stretch.Uniform,HorizontalAlignment=HorizontalAlignment.Left};
     var thumbnail=new Button{Content=picture,Tag="image-thumbnail",Background=Brushes.Transparent,BorderThickness=new Thickness(0),Padding=new Thickness(0),Margin=new Thickness(0,0,0,6),HorizontalAlignment=HorizontalAlignment.Left,Cursor=Cursors.Hand,ToolTip="点击放大查看图片"};
     thumbnail.Click+=delegate{ShowImage(path);};body.Children.Add(thumbnail);pictures++;
    }catch {body.Children.Add(new TextBlock{Text="本地图片无法打开",Foreground=B("#91510C"),FontSize=11});}
   }
   if(pictures>0)body.Children.Add(new TextBlock{Text="点击图片放大",FontSize=10,Foreground=B("#68686F"),Margin=new Thickness(0,0,0,5)});
   if(S(item,"image_state").Length>0&&S(item,"image_state")!="ready")body.Children.Add(new TextBlock{Text=S(item,"image_state")=="unavailable"?"图片下载未完成 · "+S(item,"image_reason"):S(item,"image_state")=="downloading"?"正在下载图片…":"图片等待下载",Foreground=B(outbound?"#FFE6B2":"#91510C"),FontSize=11,TextWrapping=TextWrapping.Wrap,Margin=new Thickness(0,0,0,5)});
   string messageText=System.Text.RegularExpressions.Regex.Replace(S(item,"text"),@"\[图片(?:消息)?\]\(mediaId=[^\s)]+\)","").Trim();
   if(pictures>0&&(messageText=="[图片消息]"||messageText=="[图片]"))messageText="";
   var copyMenu=new ContextMenu();var copy=new MenuItem{Header="复制消息"};copy.Click+=delegate{try{Clipboard.SetText(messageText.Length>0?messageText:"[图片]");}catch{}};copyMenu.Items.Add(copy);
   if(messageText.Length>0)body.Children.Add(new TextBlock{Text=messageText,TextWrapping=TextWrapping.Wrap,FontSize=13,LineHeight=19,Foreground=B(outbound?"#FFFFFF":"#1D1D1F"),ContextMenu=copyMenu});
   stack.Children.Add(new Border{Padding=new Thickness(12,7,12,7),Background=B(outbound?"#505158":"#EFEFF1"),
    CornerRadius=outbound?new CornerRadius(15,15,5,15):new CornerRadius(15,15,15,5),Child=body});
   stack.Margin=new Thickness(outbound?36:0,0,outbound?0:36,13);
   panel.Children.Add(stack);
  }
  if(changed||atBottom)scroll.Dispatcher.BeginInvoke(new Action(()=>scroll.ScrollToEnd()),DispatcherPriority.Loaded);
  if(changed)WorkbenchMotion.Reveal(panel);
 }
 void Select() {
  if(updating)return;SaveDraft();
  var row=Find<ListBox>("MessageList").SelectedItem as MessageView;
  bool changed=selectedKey!=(row==null?"":row.Key);selectedKey=row==null?"":row.Key;
  updating=true;
  Text("PersonText",row==null?"选择一个会话":row.Sender);Text("PersonInitial",row==null?"信":row.Initial);
  Text("MetaText",row==null?"选择私聊或群聊，查看连续对话":(String.IsNullOrEmpty(row.ContextLabel)?row.ChannelLabel:row.ContextLabel));
  Find<TextBlock>("MetaText").ToolTip=Find<TextBlock>("MetaText").Text;
  var target=Find<ComboBox>("ReplyTarget");
  var prior=target.ItemsSource as List<ReplyTarget>;
  bool replace=changed||row==null||prior==null||prior.Count!=row.Targets.Count||
   prior.Where((item,i)=>item.Key!=row.Targets[i].Key||item.Label!=row.Targets[i].Label).Any();
  if(replace)target.ItemsSource=row==null?null:row.Targets;
  if(row!=null&&replace){
   string key;
   target.SelectedItem=selectedTargets.TryGetValue(row.Key,out key)?row.Targets.FirstOrDefault(t=>t.Key==key):row.Targets.FirstOrDefault();
   if(target.SelectedItem==null&&row.Targets.Count>0&&(!drafts.ContainsKey(row.Key)||drafts[row.Key].Length==0))target.SelectedIndex=0;
  }
  if(changed)LoadComposer();
  updating=false;
  if(InDetail()){
   if(changed&&fromBoard&&!updating){
    fromBoard=false;
    SelectNavigation("ChatsButton","ConversationPane");
   }
   RenderTimeline(row,changed);RenderApprovals(row);RefreshConversationState();
  }
  UpdateButtons(row);
 }
 readonly DispatcherTimer searchDelay=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(85)};
 void Filter() {
  searchDelay.Stop();
  SaveDraft();string search=Find<TextBox>("SearchBox").Text.Trim();string previous=selectedKey;
  var visible=messages.Where(m=>(!pendingOnly||m.NeedsAttention)&&(!activeOnly||m.IsWorking)&&
   (search.Length==0||Matches(m.Sender,search)||Matches(m.Preview,search)||Matches(m.Summary,search)||Matches(m.Reason,search))).ToList();
  // Never retarget an open editor if a refresh removes the current row.
  bool detailLost=InDetail()&&!visible.Any(m=>m.Key==previous);
  if(detailLost)ShowOwnerBoard(fromBoard);
  var list=Find<ListBox>("MessageList");
  var selected=visible.FirstOrDefault(m=>m.Key==previous)??visible.FirstOrDefault();
  bool sameRow=selected!=null&&list.SelectedItem==selected;
  updating=true;
  list.ItemsSource=visible;
  list.SelectedItem=selected;
  updating=false;
  if(!sameRow)Select();
  Find<Button>("PendingFilter").Content="需要我  "+messages.Count(m=>m.NeedsAttention);
  Find<Button>("ActiveFilter").Content="处理中  "+messages.Count(m=>m.IsWorking);
  StyleFilters();
  Text("ContactCount",visible.Count==messages.Count?messages.Count+" 个会话":visible.Count+" / "+messages.Count+" 个会话");Find<TextBlock>("ListEmpty").Visibility=visible.Count==0?Visibility.Visible:Visibility.Collapsed;
  Text("ListEmpty",search.Length>0?"没有匹配的会话\n试试姓名或其他关键词":pendingOnly?"暂时没有需要你确认的消息":activeOnly?"目前没有正在处理的消息":"还没有会话\n启动监听后，新消息会出现在这里");
 }
 static bool Matches(string text,string search) {
  return text!=null&&text.IndexOf(search,StringComparison.OrdinalIgnoreCase)>=0;
 }
 void PositionFilter(bool animate) {
  var pill=Find<Border>("SelectionPill");
  double width=Find<Border>("Segments").ActualWidth;
  if(width<=4)return;
  pill.Width=(width-4)/3;
  var shift=(TranslateTransform)pill.RenderTransform;
  double destination=pill.Width*(pendingOnly?1:activeOnly?2:0);
  double start=shift.X;
  if(start==destination&&animate)return;
  shift.BeginAnimation(TranslateTransform.XProperty,null);
  shift.X=destination;
  if(animate&&WorkbenchMotion.Enabled)
   shift.BeginAnimation(TranslateTransform.XProperty,WorkbenchMotion.Move(start,destination));
 }
 void StyleFilters() {
  PositionFilter(true);
  foreach(string name in new[]{"PendingFilter","AllFilter","ActiveFilter"}){
   var button=Find<Button>(name);bool active=name==(pendingOnly?"PendingFilter":activeOnly?"ActiveFilter":"AllFilter");
   button.Foreground=B(active?"#1D1D1F":"#606066");
   button.FontWeight=active?FontWeights.SemiBold:FontWeights.Normal;
   System.Windows.Automation.AutomationProperties.SetItemStatus(button,active?"已选中":"");
  }
 }
 bool readingView,openedInbox;
 DateTime loadedAtUtc;
 long loadedBytes;
 Dictionary<string,object> loadedView;
 Dictionary<string,object> ReadView() {
  var file=new FileInfo(Path.Combine(Runtime,"workbench.json"));
  if(loadedView==null||loadedAtUtc!=file.LastWriteTimeUtc||loadedBytes!=file.Length){
   if(timer!=null&&!Preview){
    if(!readingView)ReadSnapshot(file);
    return loadedView;
   }
   var data=Read(file.FullName);
   loadedAtUtc=file.LastWriteTimeUtc;loadedBytes=file.Length;loadedView=data;
  }
  return loadedView;
 }
 // One reader at a time. Never share the UI serializer across threads.
 void ReadSnapshot(FileInfo file) {
  var stamp=file.LastWriteTimeUtc;
  long size=file.Length;
  readingView=true;
  ThreadPool.QueueUserWorkItem(delegate{
   Dictionary<string,object> result=null;
   try{
    using(var stream=new FileStream(file.FullName,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))
    using(var reader=new StreamReader(stream)){
     result=new JavaScriptSerializer{MaxJsonLength=8000000}.Deserialize<Dictionary<string,object>>(reader.ReadToEnd());
    }
   }catch(Exception ex){Trace.TraceWarning("Snapshot: "+ex.GetType().Name);}
   if(window.Dispatcher.HasShutdownStarted)return;
   window.Dispatcher.BeginInvoke(new Action(delegate{
    readingView=false;
    if(exit)return;
    if(result==null){
     if(loadedView==null)Text("ListEmpty","消息暂不可用，正在重试…");
     return;
    }
    loadedView=result;loadedAtUtc=stamp;loadedBytes=size;
    Refresh();
   }),DispatcherPriority.Background);
  });
 }
 void Refresh(bool force=false) {
  RefreshControl();
  if(!File.Exists(Path.Combine(Root,"config.json"))&&!Preview){Text("ScopeText","尚未初始化 · 点击启动监听打开连接向导");return;}
  try {
   SaveDraft();PollActions();
   string open=Path.Combine(Runtime,"open.request");if(File.Exists(open)){File.Delete(open);window.Show();if(window.WindowState==WindowState.Minimized)window.WindowState=WindowState.Normal;window.Activate();}
   var data=ReadView();if(data==null)return;
   var status=serviceView.Status;
   if(serviceView.CanStart){var config=Read(Path.Combine(Root,"config.json"));Text("ScopeText",String.Join(" · ",((IEnumerable)config["allowlist"]).Cast<object>().Select(p=>S(D(p),"name")).ToArray())+"　|　下次启动生效");}
   else if(status.ContainsKey("allowlist"))Text("ScopeText",String.Join(" · ",((IEnumerable)status["allowlist"]).Cast<object>().Select(p=>Convert.ToString(p)).ToArray())+"　|　私聊与 @我");
   Find<Button>("AllowlistButton").ToolTip=Find<TextBlock>("ScopeText").Text;
   string receive=S(status,"last_event_received");string self=S(status,"self_test_checked_at");
   if(serviceView.CanReply)Find<TextBlock>("ReceiveText").ToolTip=serviceView.Detail+(receive.Length>=19?" · 最近事件 "+receive.Substring(11,8):"")+(self.Length>=19?" · 本人私聊检查 "+self.Substring(11,8):"");
   Text("ModelText",(S(data,"connector_label").Length>0?S(data,"connector_label"):"Codex")+" · "+S(data,"model")+(S(data,"reasoning_effort").Length>0?" · "+S(data,"reasoning_effort"):""));
   var activity=data.ContainsKey("reply_activity")?D(data["reply_activity"]):new Dictionary<string,object>();
   Text("ReplyActivityText",S(activity,"label"));Find<TextBlock>("ReplyActivityText").ToolTip=S(activity,"detail");
   processingTasks.Clear();
   var processing=data.ContainsKey("processing")?D(data["processing"]):new Dictionary<string,object>();
   if(processing.ContainsKey("tasks"))foreach(object raw in (IEnumerable)processing["tasks"]){var task=D(raw);string key=S(task,"key");if(!processingTasks.ContainsKey(key)||S(task,"reply_token").Length>0)processingTasks[key]=task;}
   if(Find<Grid>("OwnerBoard").Visibility==Visibility.Visible&&boardCanReply!=(!Preview&&serviceView.CanReply))RenderOwnerBoard();
   string version=S(data,"version");
   if(!force&&version==lastVersion&&openedInbox){
    var current=Find<ListBox>("MessageList").SelectedItem as MessageView;
    if(current!=null)current.Taken=controller.ConversationPaused(ConversationScope(current));
    SyncApprovalPopups();if(InDetail())RefreshConversationState();UpdateButtons(current);return;
   }
   ownerItems.Clear();if(data.ContainsKey("owner_items"))foreach(object raw in (IEnumerable)data["owner_items"])ownerItems.Add(D(raw));
   if(Find<Grid>("OwnerBoard").Visibility==Visibility.Visible)RenderOwnerBoard();
   else {int count=ownerItems.Count(i=>S(i,"status")!="done");BoardCount(count);}
   var decisions=new Dictionary<string,string>();
   if(data.ContainsKey("messages"))foreach(object raw in (IEnumerable)data["messages"]){var message=D(raw);decisions[S(message,"key")]=S(message,"status");}
   messages=new List<MessageView>();
   if(data.ContainsKey("contacts"))foreach(object raw in (IEnumerable)data["contacts"]){var r=D(raw);var row=new MessageView{Key=S(r,"key"),Sender=S(r,"sender"),Channel=S(r,"channel","direct"),ContextLabel=S(r,"context_label"),Preview=S(r,"content"),TimeLabel=S(r,"time"),StatusLabel=S(r,"status_label"),StatusColor=S(r,"status_color"),Summary=S(r,"summary"),Reason=S(r,"reason"),Pending=Convert.ToInt32(r["pending_count"]),Active=Convert.ToInt32(r["active_count"])};
    foreach(object t in (IEnumerable)r["targets"]){var target=D(t);row.Targets.Add(new ReplyTarget{Key=S(target,"key"),Label=S(target,"label")});}
    foreach(object t in (IEnumerable)r["timeline"])row.Timeline.Add(D(t));
    if(r.ContainsKey("attention_items"))foreach(object t in (IEnumerable)r["attention_items"])row.AttentionItems.Add(D(t));
    if(r.ContainsKey("approvals"))foreach(object t in (IEnumerable)r["approvals"])row.Approvals.Add(D(t));
    string decision;row.Decision=row.Targets.Count>0&&decisions.TryGetValue(row.Targets[0].Key,out decision)?decision:"";
    if(S(r,"decision").Length>0)row.Decision=S(r,"decision");
    row.IsWorking=row.Active>0||processingTasks.ContainsKey(ConversationScope(row));
    if(row.Active==0&&row.Decision.Length>0&&row.Approvals.Count==0)row.StatusLabel=DecisionLabel(row.Decision)+(row.Pending>0?" · "+row.Pending+" 项需关注":"");
    row.Taken=controller.ConversationPaused(ConversationScope(row));if(row.Taken){row.IsWorking=false;row.StatusLabel="人工接管中";row.StatusColor="#91510C";}
    messages.Add(row);
   }
   SyncApprovalPopups();Filter();
   if(!openedInbox&&timer!=null&&!Preview&&Find<StackPanel>("Welcome").Visibility==Visibility.Visible&&Find<TextBox>("SearchBox").Text.Length==0&&!pendingOnly&&!activeOnly)
    OpenDetail(false);
   openedInbox=true;lastVersion=version;
   if(tray!=null)tray.Text="数字分身 · "+serviceView.State+" · "+messages.Count(m=>m.Pending>0)+" 位待处理";
  } catch(Exception ex) {Text("ActionHint","消息记录暂不可用；仍可使用启停按钮。详见工作台日志。");File.WriteAllText(Path.Combine(Runtime,"workbench-ui.error.log"),ex.Message);}
 }
 static string DecisionLabel(string decision) {
  switch(decision){case "cancelled":return "已停止";case "owner_handled":return "本人已处理";case "ignore":return "本轮未回复";case "sent":return "已回复";case "send_unknown":return "投递待核实";case "sending":return "正在发送";case "pending":return "等待处理";case "processing":return "处理中";case "owner_attention":return "请你关注";case "needs_user":return "需要你处理";case "draft_ready":return "草稿未发送";default:return "已处理";}
 }
 void RefreshConversationState() {
  var row=Find<ListBox>("MessageList").SelectedItem as MessageView;
  bool visible=row!=null&&(row.Targets.Count>0||!String.IsNullOrEmpty(row.Decision)||processingTasks.ContainsKey(ConversationScope(row))||pendingActions.Values.Any(p=>p.Person==row.Key)||row.Taken);
  Find<Border>("ConversationActivity").Visibility=visible?Visibility.Visible:Visibility.Collapsed;
  Find<Border>("ConversationStateBadge").Visibility=visible?Visibility.Visible:Visibility.Collapsed;
  var bar=Find<ProgressBar>("ConversationBusy");
  if(!visible){bar.IsIndeterminate=false;bar.Visibility=Visibility.Collapsed;return;}
  string scope=ConversationScope(row);
  Dictionary<string,object> task;bool busy=processingTasks.TryGetValue(scope,out task);
  string label=row.Decision.Length>0?DecisionLabel(row.Decision):row.StatusLabel;
  string detail=row.Summary;
  if(row.Pending>0&&row.Decision!="send_unknown"){label=row.Pending+" 项需关注";detail="具体事项和回复投递状态已列在本会话的关注卡片中；关注事项不阻塞普通回复。";}
  if(row.Approvals.Count>0){label="等待确认";detail="展开上方待确认事项，查看权限、改动或问题。";}
  if(busy){
   label=S(task,"label","正在处理");double since;
   if(Double.TryParse(S(task,"since"),System.Globalization.NumberStyles.Float,System.Globalization.CultureInfo.InvariantCulture,out since)&&!Double.IsNaN(since)&&!Double.IsInfinity(since)){
    double elapsed=Math.Max(0,(DateTimeOffset.UtcNow-new DateTimeOffset(1970,1,1,0,0,0,TimeSpan.Zero)).TotalSeconds-since);label+=" · "+((int)elapsed)+" 秒";
   }
   detail="正在处理这条会话的来信，完成后会在这里保留回复结果。";
  }else if(row.Active>0){label="等待处理";detail="来信已保存，等待处理线程接手。";}
  if(!busy&&pendingActions.Values.Any(p=>p.Person==row.Key&&p.Action=="proactive")){busy=true;label="正在主动发言";detail=hints.ContainsKey(row.Key)?hints[row.Key]:"读取此会话上下文，生成后直接发送。";}
  if(row.Active>0||busy){
   if(serviceView.AiPaused){busy=false;label="AI 已暂停";detail="来信仍会保存，可手动回复；点击「恢复分身」后处理排队的新来信。";}
   else if(!serviceView.CanReply){busy=false;label="处理已暂停";detail=serviceView.Detail;}
   else if(S(serviceView.Status,"cli_state")=="failed"){busy=false;label="处理失败";detail=S(serviceView.Status,"cli_error");}
  }
  if(row.Taken){busy=false;label="人工接管中";detail="本轮未提交的回复已取消，来信继续保存；其他会话仍按原设置处理。点击「交回分身」继续。";}
  bool attention=row.NeedsAttention||label=="人工接管中"||label=="AI 已暂停"||label=="投递待核实"||label=="处理失败"||label=="处理已暂停";
  var badge=Find<Border>("ConversationStateBadge");badge.Background=B(attention?"#F0F0F2":busy?"#F0F0F2":"#F0F0F2");
  Text("ConversationStateText",label);Find<TextBlock>("ConversationStateText").Foreground=B(attention?"#91510C":busy?"#29292C":"#49494F");
  badge.ToolTip=String.IsNullOrEmpty(detail)?label:label+"\n"+detail;
  if(!busy&&row.Active==0&&!attention&&row.Decision=="sent"&&Find<Button>("StopReplyButton").Visibility!=Visibility.Visible)Find<Border>("ConversationActivity").Visibility=Visibility.Collapsed;
  Text("ConversationActivityTitle","分身 · "+label);Text("ConversationActivityDetail",detail);
  bar.IsIndeterminate=busy;bar.Visibility=busy?Visibility.Visible:Visibility.Collapsed;
 }
 void BindPanels() {
  var approval=Find<Expander>("ApprovalToggle");var attention=Find<Expander>("ConcernToggle");
  approval.Expanded+=delegate{attention.IsExpanded=false;Find<Border>("Composer").Visibility=Visibility.Collapsed;};
  approval.Collapsed+=delegate{Find<Border>("Composer").Visibility=Visibility.Visible;};
  attention.Expanded+=delegate{approval.IsExpanded=false;};
 }
 void BindMessageControls() {
  BindPanels();InitMode();
  Find<Expander>("CompletedToggle").Expanded+=delegate(object sender,RoutedEventArgs e){if(e.OriginalSource==sender)RenderOwnerBoard();};

  Find<Button>("OwnerBoardButton").Click+=delegate{ShowOwnerBoard(true);};Find<Button>("OwnerBoardBack").Click+=delegate{ResumeConversation();};
  Find<TextBox>("ReplyInput").TextChanged+=delegate{SaveDraft();};
  Find<ComboBox>("ReplyTarget").SelectionChanged+=delegate{
   var target=Find<ComboBox>("ReplyTarget").SelectedItem as ReplyTarget;
   if(!updating&&target!=null&&selectedKey.Length>0){
    selectedTargets[selectedKey]=target.Key;
    UpdateButtons(Find<ListBox>("MessageList").SelectedItem as MessageView);
   }
  };
  BindServiceButton();Find<Button>("SendButton").Click+=delegate{QueueAction("reply");};Find<Button>("DoneButton").Click+=delegate{QueueAction("done");};
  Find<Button>("StopReplyButton").Click+=delegate{StopReply();};
  Find<Button>("StopConversationButton").Click+=delegate{ToggleConversation();};Find<Button>("ProactiveButton").Click+=delegate{QueueAction("proactive");};
  Find<Button>("AllowlistButton").Click+=delegate{new AllowlistWindow(Root,window,Preview).Show();};
  Find<Button>("ConnectorButton").Click+=delegate{if(!File.Exists(Path.Combine(Root,"config.json"))&&!Preview)new OnboardingWindow(Root,window).Show();else new ConnectorWindow(Root,window,Preview).Show();};
  Find<Button>("SettingsButton").Click+=delegate{ShowSettings(true);};Find<Button>("SettingsBack").Click+=delegate{ResumeConversation();};
  Find<Button>("ReplyPolicySave").Click+=delegate{ReplyPolicyCall(true);};
  Find<Button>("ExecutionButton").Click+=delegate{new ExecutionWindow(Root,window,Preview).Show();};
  Find<Button>("BuilderButton").Click+=delegate{new TwinBuilderWindow(window,Root,Preview).Show();};
  Find<Button>("BackToStream").Click+=delegate{ReturnToList();};
  foreach(string name in new[]{"ActiveFilter","PendingFilter","AllFilter"})
   Find<Button>(name).Click+=delegate(object sender,RoutedEventArgs e){SetFilter(((Button)sender).Name);};
  var search=Find<TextBox>("SearchBox");
  Find<Button>("ClearSearch").Click+=delegate{search.Clear();search.Focus();};
  searchDelay.Tick+=delegate{Filter();};
  search.TextChanged+=delegate{
   searchDelay.Stop();
   if(messages.Count<300||search.Text.Length==0)Filter();
   else searchDelay.Start();
  };
  search.KeyDown+=delegate(object sender,KeyEventArgs e){
   if(e.Key==Key.Enter&&Keyboard.Modifiers==ModifierKeys.None){if(searchDelay.IsEnabled)Filter();OpenDetail(false);e.Handled=true;}
  };
  var list=Find<ListBox>("MessageList");
  list.SelectionChanged+=delegate{Select();};
  list.PreviewMouseLeftButtonUp+=delegate(object sender,MouseButtonEventArgs e){
   var hit=ItemsControl.ContainerFromElement(list,e.OriginalSource as DependencyObject) as ListBoxItem;
   if(hit!=null&&hit.IsSelected)OpenDetail(false);
  };
  list.PreviewKeyDown+=delegate(object sender,KeyEventArgs e){if(e.Key==Key.Enter&&list.SelectedItem!=null){OpenDetail(false);e.Handled=true;}};
 }
 void SetFilter(string name){
  activeOnly=name=="ActiveFilter";
  pendingOnly=name=="PendingFilter";
  Filter();
 }
 void ShowChats(){
  if(!InDetail())ShowOwnerBoard(false);
 }
 void Run() {
  Directory.CreateDirectory(Runtime);window=LoadWindow();
  if(Environment.GetEnvironmentVariable("TWIN_RELOAD_NO_ACTIVATE")=="1"){
   window.ShowActivated=false;
   Environment.SetEnvironmentVariable("TWIN_RELOAD_NO_ACTIVATE",null);
  }
  window.Title="数字分身 · 消息工作台";
  window.ContentRendered+=delegate{if(StartupReceipt.Length>0)ConfirmShown(StartupReceipt);if(!Preview&&!File.Exists(Path.Combine(Root,"config.json")))window.Dispatcher.BeginInvoke(new Action(delegate{new OnboardingWindow(Root,window).Show();}));};
  BindWindowControls();
  controller=new ListenerController(Root,Runtime);
  try{foreach(var pair in Read(Path.Combine(Runtime,"composer-drafts.json")))drafts[pair.Key]=Convert.ToString(pair.Value);}catch{}
  try{foreach(var pair in Read(Path.Combine(Runtime,"composer-intents.json")))intentions[pair.Key]=Convert.ToString(pair.Value);}catch{}
  try{foreach(var pair in Read(Path.Combine(Runtime,"composer-targets.json")))selectedTargets[pair.Key]=Convert.ToString(pair.Value);}catch{}
  BindMessageControls();
  SelectNavigation("ChatsButton","Workspace");
  tray=new Forms.NotifyIcon{Icon=new System.Drawing.Icon(Path.Combine(Root,"twin.ico")),Text="数字分身 · 消息工作台",Visible=true};
  var menu=new Forms.ContextMenuStrip();menu.Items.Add("打开消息工作台",null,delegate{Show();});pauseAiMenu=menu.Items.Add("暂停 AI 回复",null,delegate{ToggleAi();});startMenu=menu.Items.Add("启动监听",null,delegate{Start();});stopMenu=menu.Items.Add("停止监听",null,delegate{Stop();});menu.Items.Add(new Forms.ToolStripSeparator());menu.Items.Add("退出工作台（不改变监听状态）",null,delegate{exit=true;window.Close();});tray.ContextMenuStrip=menu;tray.DoubleClick+=delegate{Show();};
  menu.Opening+=delegate{RefreshControl();};
  window.Closing+=delegate(object sender,System.ComponentModel.CancelEventArgs e){SaveDraftFile();windowExperience.Save();if(!exit){e.Cancel=true;window.Hide();}};
  window.Closed+=delegate{timer.Stop();tray.Visible=false;tray.Dispose();Application.Current.Shutdown();};
  timer=new DispatcherTimer{Interval=TimeSpan.FromSeconds(1)};timer.Tick+=delegate{
   if(File.Exists(Path.Combine(Runtime,"exit-ui.request"))){File.Delete(Path.Combine(Runtime,"exit-ui.request"));exit=true;window.Close();return;}
   if(!Preview)controller.AutoStart(delegate(string error){});
   PollOpenRequests();Refresh();
  };timer.Start();window.Show();Refresh(true);
  if(Preview){Find<Button>("ServiceButton").IsEnabled=false;Find<Button>("SendButton").IsEnabled=false;Find<Button>("DoneButton").IsEnabled=false;
   window.Dispatcher.BeginInvoke(new Action(delegate{
    Find<Button>("AllFilter").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));bool all=Find<ListBox>("MessageList").Items.Count==2;
    Find<TextBox>("SearchBox").Text="预算";bool search=Find<ListBox>("MessageList").Items.Count==1;
    Find<TextBox>("SearchBox").Text="";Find<Button>("PendingFilter").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));bool pending=Find<ListBox>("MessageList").Items.Count==1;
    // This mode writes only to verification/ui-preview; no listener reads its actions.
    Find<TextBox>("ReplyInput").Text="草稿应保留";Find<Button>("AllFilter").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));Find<ListBox>("MessageList").SelectedIndex=1;Find<ListBox>("MessageList").SelectedIndex=0;
    bool draft=Find<TextBox>("ReplyInput").Text=="草稿应保留";
    Find<ComboBox>("ReplyTarget").SelectedIndex=1;string targetKey=((ReplyTarget)Find<ComboBox>("ReplyTarget").SelectedItem).Key;
    Find<TextBox>("ReplyInput").Text="工作台机械发送测试";Find<Button>("SendButton").IsEnabled=true;Find<Button>("SendButton").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    string actionId=pendingActions.Keys.Single();var queued=Read(Path.Combine(Runtime,"actions",actionId+".json"));bool targetMatches=S(queued,"key")==targetKey&&S(queued,"text")=="工作台机械发送测试";
    Write(Path.Combine(Runtime,"action-results",actionId+".json"),new {id=actionId,state="sent",reason="模拟投递已核验"});PollActions();bool cleared=Find<TextBox>("ReplyInput").Text.Length==0&&pendingActions.Count==0;
    Find<Button>("PendingFilter").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
    Find<Button>("CloseButton").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));bool hidden=!window.IsVisible&&tray.Visible;window.Show();
    File.WriteAllText(Path.Combine(Runtime,"ui-checks.json"),Json.Serialize(new {all_filter=all,search=search,pending_filter=pending,close_to_tray=hidden,draft_preserved=draft,selected_quote=targetMatches,send_receipt_clears_input=cleared,window_style=window.WindowStyle.ToString()}));
    window.UpdateLayout();var bitmap=new RenderTargetBitmap((int)window.ActualWidth,(int)window.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(window);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using(var file=File.Create(Path.Combine(Runtime,"preview.png")))encoder.Save(file);}),DispatcherPriority.ApplicationIdle);}
  Application.Current.Run();
 }
 static void Notice(string path) {
  var data=Read(path);string receipt=S(data,"receipt");Action<string> record=state=>{if(receipt.Length>0)File.AppendAllText(receipt,Json.Serialize(new {state=state,time=DateTimeOffset.Now.ToString("o"),pid=Process.GetCurrentProcess().Id})+Environment.NewLine);};
  var baseWindow=LoadWindow();var w=new Window{Title="数字分身 · 提醒",Width=316,MaxHeight=140,WindowStyle=WindowStyle.None,AllowsTransparency=true,Background=Brushes.Transparent,ResizeMode=ResizeMode.NoResize,ShowInTaskbar=false,Topmost=true,ShowActivated=false,WindowStartupLocation=WindowStartupLocation.Manual,FontFamily=new FontFamily("Microsoft YaHei UI"),Resources=baseWindow.Resources};
  var area=SystemParameters.WorkArea;w.Left=area.Right-w.Width-20;w.Top=area.Bottom-w.Height-20;w.SizeToContent=SizeToContent.Height;
  var border=new Border{Background=Brushes.White,CornerRadius=new CornerRadius(10),BorderBrush=B("#E4E4E7"),BorderThickness=new Thickness(1),Padding=new Thickness(14,9,10,10)};
  var stack=new StackPanel();border.Child=stack;w.Content=border;
  var line=new DockPanel();
  var dismiss=new Button{Content="×",FontSize=17,Padding=new Thickness(7,0,7,0),BorderThickness=new Thickness(0),ToolTip="关闭提醒，保留记录"};
  DockPanel.SetDock(dismiss,Dock.Right);line.Children.Add(dismiss);
  line.Children.Add(new TextBlock{Text="数字分身  /  "+PriorityLabel(data),FontSize=11,Foreground=B(Priority(data)>=3?"#AC3732":"#29292C"),VerticalAlignment=VerticalAlignment.Center});stack.Children.Add(line);
  var open=new Button{HorizontalContentAlignment=HorizontalAlignment.Left,Padding=new Thickness(0,3,0,4),BorderThickness=new Thickness(0),ToolTip="打开工作台"};
  open.Content=new TextBlock{Text=S(data,"title","有消息需要处理")+"  ›",MaxWidth=284,FontSize=14,FontWeight=FontWeights.SemiBold,TextTrimming=TextTrimming.CharacterEllipsis};
  stack.Children.Add(open);
  stack.Children.Add(new TextBlock{Text=S(data,"body"),FontSize=12,Foreground=B("#49494F"),TextWrapping=TextWrapping.Wrap,TextTrimming=TextTrimming.CharacterEllipsis,MaxHeight=36,LineHeight=18});
  open.Click+=delegate{Process.Start(new ProcessStartInfo("powershell.exe","-NoProfile -NonInteractive -File \""+Path.Combine(Root,"open-workbench.ps1")+"\""){UseShellExecute=false,CreateNoWindow=true});record("opened");w.Close();};dismiss.Click+=delegate{record("closed");w.Close();};
  int seconds; if(!Int32.TryParse(S(data,"seconds","20"),out seconds))seconds=20;
  var clock=new DispatcherTimer{Interval=TimeSpan.FromSeconds(Math.Max(5,Math.Min(seconds,15)))};clock.Tick+=delegate{if(w.IsMouseOver||w.IsKeyboardFocusWithin)return;record("expired");w.Close();};w.Closed+=delegate{clock.Stop();Application.Current.Shutdown();};w.Loaded+=delegate{w.Top=area.Bottom-w.ActualHeight-20;record("shown");clock.Start();if(data.ContainsKey("preview")){w.Dispatcher.BeginInvoke(new Action(delegate{w.UpdateLayout();var bitmap=new RenderTargetBitmap((int)w.ActualWidth,(int)w.ActualHeight,96,96,PixelFormats.Pbgra32);bitmap.Render(w);var encoder=new PngBitmapEncoder();encoder.Frames.Add(BitmapFrame.Create(bitmap));using(var file=File.Create(Path.Combine(Root,"verification","notice-preview.png")))encoder.Save(file);}),DispatcherPriority.ApplicationIdle);}};Application.Current.Run(w);
 }
 [STAThread] static int Main(string[] args) {
  try {
   if(args.Length==2&&args[0]=="--startup-receipt")StartupReceipt=Path.GetFullPath(args[1]);
   if(args.Length==1&&args[0]=="--validate"){ValidateScript(Root);return 0;}
   if(args.Length==2&&args[0]=="--render-preview"){RenderOffline(Root,args[1]);return 0;}
   // A stable native identity keeps the taskbar separate from PowerShell.
   SetCurrentProcessExplicitAppUserModelID("DigitalTwin.Workbench");
   var app=new Application{ShutdownMode=ShutdownMode.OnExplicitShutdown};
   if(args.Length==1&&args[0]=="--settings-preview"){var host=LoadWindow();host.Show();new AllowlistWindow(Root,host,true).Show();host.Close();app.Shutdown();return 0;}
   if(args.Length==1&&args[0]=="--preview"){Preview=true;Runtime=Path.Combine(Root,"verification","ui-preview");}
   if(args.Length==2&&args[0]=="--notice"){Notice(args[1]);return 0;}
   bool created;using(var mutex=new Mutex(true,"Local\\DigitalTwinWorkbench_"+System.BitConverter.ToString(System.Security.Cryptography.SHA256.Create().ComputeHash(System.Text.Encoding.UTF8.GetBytes(Root.ToLowerInvariant()))).Replace("-","")+(Preview?"Preview":""),out created)){
    if(!created&&WorkbenchNeedsUpgrade()) {
     // User-launched migration only: ask the old UI to save drafts and close;
     // leave the listener and all business tasks running. Never kill a shell.
     File.WriteAllText(Path.Combine(Runtime,"exit-ui.request"),"replace previous workbench build");
     try{created=mutex.WaitOne(12000);}catch(AbandonedMutexException){created=true;}
     if(!created)throw new TimeoutException("旧工作台尚未退出，请从托盘退出工作台后重试。监听和任务未停止。");
    }
    if(!created){if(StartupReceipt.Length>0)Write(Path.Combine(Runtime,"workbench-open",Guid.NewGuid().ToString("N")+".json"),new {receipt=StartupReceipt});else File.WriteAllText(Path.Combine(Runtime,"open.request"),"open");return 0;}
    SaveHostReceipt(Path.Combine(Runtime,"workbench-host.json"),new {pid=Process.GetCurrentProcess().Id,module_id=typeof(TwinWorkbench).Module.ModuleVersionId.ToString()});
    new TwinWorkbench().Run();mutex.ReleaseMutex();
   }return 0;
  }catch(Exception ex){Directory.CreateDirectory(Runtime);File.WriteAllText(Path.Combine(Runtime,"workbench-fatal.log"),ex.ToString());HostReceipt("failed",ex.Message);if(args.Length==0&&!Preview)Forms.MessageBox.Show("工作台未能启动。请保持应用文件夹完整，查看日志：\n"+Path.Combine(Runtime,"workbench-fatal.log"),"数字分身",Forms.MessageBoxButtons.OK,Forms.MessageBoxIcon.Error);return 1;}
 }
 static bool WorkbenchNeedsUpgrade() {
  string path=Path.Combine(Runtime,"workbench-host.json");
  for(int attempt=0;attempt<5&&!File.Exists(path);attempt++)Thread.Sleep(100);
  try{return S(Read(path),"module_id")!=typeof(TwinWorkbench).Module.ModuleVersionId.ToString();}
  catch(IOException){return true;}catch(ArgumentException){return true;}
 }
 [System.Runtime.InteropServices.DllImport("shell32.dll",CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
 static extern int SetCurrentProcessExplicitAppUserModelID(string appId);
}
