// People and group candidates are selected explicitly; IDs remain attached to every row.
public class AllowedPerson {
 public string Name {get;set;} public string UserId {get;set;} public string OpenId {get;set;}
 public string JobNumber {get;set;} public string Department {get;set;} public string Token {get;set;}
 public string Kind {get;set;} public string ConversationId {get;set;} public bool IsOwner {get;set;}
 public string Label {get {return Name+(IsOwner&&Name!="本人"?"  ·  本人":"")+"\n"+(Kind=="group"?"群 · "+ConversationId:(Department.Length>0?Department+"  ·  ":"")+JobNumber+(JobNumber==UserId?"":"  ·  "+UserId));}}
}
class AllowlistWindow {
 readonly string root;readonly Window owner;readonly bool preview;
 Window dialog;TextBox query;ComboBox kind;TextBlock hint,groupHint,scopeHint;ListBox results,members,groups;Button lookup,add,remove,save;CheckBox limitGroups,globalDialogue,mentionsOnly;bool readingSaved,globalWarningConfirmed;TabControl tabs;
 string version="";bool busy,groupConfigured,dirty;List<AllowedPerson> people=new List<AllowedPerson>(),groupList=new List<AllowedPerson>();
 static string S(Dictionary<string,object> d,string key){return TwinSettingsUi.S(d,key);}
 static AllowedPerson Person(Dictionary<string,object> d,string category="person"){
  return new AllowedPerson{Name=S(d,"name"),UserId=S(d,"user_id"),OpenId=S(d,"open_id"),JobNumber=S(d,"job_number").Length>0?S(d,"job_number"):S(d,"user_id"),Department=S(d,"department"),Token=S(d,"token"),Kind=category,ConversationId=S(d,"conversation_id"),IsOwner=d.ContainsKey("self_test")&&Convert.ToBoolean(d["self_test"])};
 }
 public AllowlistWindow(string root,Window owner,bool preview=false){this.root=root;this.owner=owner;this.preview=preview;}
 AllowedPerson Selected(){return (tabs.SelectedIndex==1?groups:members).SelectedItem as AllowedPerson;}
 bool Duplicate(AllowedPerson p){return p.Kind=="group"?groupList.Any(x=>x.ConversationId==p.ConversationId):people.Any(x=>x.UserId==p.UserId||x.OpenId==p.OpenId);}
 void Buttons(){if(lookup==null||save==null)return;lookup.IsEnabled=!busy&&!preview&&version.Length>0&&query.Text.Trim().Length>0;query.IsEnabled=!busy;kind.IsEnabled=tabs.IsEnabled=!busy;results.IsEnabled=!busy;members.IsEnabled=!busy;groups.IsEnabled=!busy;
  var candidate=results.SelectedItem as AllowedPerson;add.IsEnabled=!busy&&candidate!=null&&!Duplicate(candidate);var chosen=Selected();remove.IsEnabled=!busy&&chosen!=null&&!chosen.IsOwner;save.IsEnabled=!busy&&!preview&&version.Length>0&&dirty;limitGroups.IsEnabled=!busy&&!groupConfigured;
  bool global=globalDialogue.IsChecked==true;
  globalDialogue.IsEnabled=!busy&&version.Length>0;mentionsOnly.IsEnabled=!busy&&global;
  scopeHint.Text=global?(mentionsOnly.IsChecked==true?"名单内可直接私聊，名单外私聊须 @ 你。所有群都须 @ 你。":"所有人可直接私聊，所有群都须 @ 你。"):
    "仅名单内的人可直接私聊。"+(limitGroups.IsChecked==true?(groupList.Count==0?"群名单为空，暂不回复群成员。":"仅名单内的群可通过 @ 你发起对话。"):"名单内的人可在任意群 @ 你。");
  groupHint.Text=global?"全局模式生效时，群名单不限制触发范围。":"选定群里的任何成员都能 @ 你，回复对全群可见。";
  results.Visibility=add.Visibility=results.Items.Count==0?Visibility.Collapsed:Visibility.Visible;
  add.Content=candidate!=null&&Duplicate(candidate)?"已在名单":"添加所选";
 }
 void Changed(){if(!readingSaved)dirty=true;Buttons();}
 void Bind(){
  members.ItemsSource=null;members.ItemsSource=people;groups.ItemsSource=null;groups.ItemsSource=groupList;
  ((TabItem)tabs.Items[0]).Header="人员  "+people.Count;
  ((TabItem)tabs.Items[1]).Header="群聊  "+groupList.Count;
  Buttons();
 }
 void Run(object request,Action<Dictionary<string,object>> done){
  if(preview)return;busy=true;Buttons();ThreadPool.QueueUserWorkItem(delegate{Dictionary<string,object> result=null;string failure=null;try{result=TwinSettingsUi.Call(root,"allowlist_settings.py",request,65000);}catch(Exception ex){failure=ex.Message;}
   dialog.Dispatcher.BeginInvoke(new Action(delegate{busy=false;if(failure!=null)hint.Text=failure;else done(result);Buttons();}));});
 }
 void ReadSaved(Dictionary<string,object> r){
  readingSaved=true;
  globalDialogue.IsChecked=r.ContainsKey("global_dialogue_enabled")&&Convert.ToBoolean(r["global_dialogue_enabled"]);
  mentionsOnly.IsChecked=r.ContainsKey("global_mentions_only")&&Convert.ToBoolean(r["global_mentions_only"]);
  globalWarningConfirmed=globalDialogue.IsChecked==true;
  version=S(r,"version");people.Clear();groupList.Clear();foreach(object item in (IEnumerable)r["people"])people.Add(Person((Dictionary<string,object>)item));if(r.ContainsKey("groups"))foreach(object item in (IEnumerable)r["groups"])groupList.Add(Person((Dictionary<string,object>)item,"group"));groupConfigured=S(r,"group_mode")=="selected";limitGroups.IsChecked=groupConfigured;readingSaved=dirty=false;Bind();
 }
 public void Show(){
  Build();
  dialog.ShowDialog();
 }
 internal static void ValidateMentionOption(string root,Window owner){
  var view=new AllowlistWindow(root,owner,true);
  view.Build();
  try{
   if(view.mentionsOnly.IsEnabled||view.mentionsOnly.IsChecked!=false)throw new Exception("The global mention option must default to off.");
   var saved=new Dictionary<string,object>{{"people",new object[0]},{"version","fixture"},{"global_dialogue_enabled",true},{"global_mentions_only",true}};
   view.ReadSaved(saved);
   if(!view.scopeHint.Text.Contains("名单外私聊须")||view.dirty||!view.mentionsOnly.IsEnabled||view.mentionsOnly.IsChecked!=true)throw new Exception("The saved global mention option did not load.");
   view.mentionsOnly.IsChecked=false;
   if(!view.scopeHint.Text.Contains("所有人可直接私聊")||!view.dirty)throw new Exception("Wrong all-direct description");
   view.tabs.SelectedIndex=1;
   if(view.kind.SelectedIndex!=1)throw new Exception("Group search not synchronized");
   view.globalDialogue.IsChecked=false;
   if(view.mentionsOnly.IsEnabled)throw new Exception("The mention option must apply only in global mode.");
  }finally{view.dialog.Close();}
 }
 internal static void RenderPreview(string root,Window owner,string output){
  var view=new AllowlistWindow(root,owner,true);view.Build();
  TwinSettingsUi.Render(view.dialog,output,"allowlist",710,630,view.save);
 }
 internal Window Build(){
  dialog=TwinSettingsUi.Dialog("回复白名单",owner,730,700);
  var layout=new Grid{Margin=new Thickness(22,20,22,0),MinHeight=490};
  for(int i=0;i<5;i++)layout.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});
  layout.RowDefinitions.Add(new RowDefinition());
  var scroll=new ScrollViewer{Background=Brushes.White,Content=layout,VerticalScrollBarVisibility=ScrollBarVisibility.Auto,HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled};
  scroll.SizeChanged+=delegate{layout.Height=Math.Max(490,scroll.ActualHeight-20);};
  var shell=new DockPanel{Background=Brushes.White};dialog.Content=shell;
  var header=new StackPanel();
  var title=TwinSettingsUi.Text("回复白名单",23);title.FontWeight=FontWeights.SemiBold;header.Children.Add(title);
  var sub=TwinSettingsUi.Text("选择谁能发起对话。提供资料前仍须核对访问权限，群内回复对所有成员可见。",13);sub.Foreground=TwinSettingsUi.Muted;sub.Margin=new Thickness(0,8,0,20);header.Children.Add(sub);
   var options=new WrapPanel();header.Children.Add(options);
   globalDialogue=new CheckBox{Content="开启全局对话",Margin=new Thickness(0,0,0,8)};options.Children.Add(globalDialogue);
   mentionsOnly=new CheckBox{Content="名单外私聊仅在 @ 我时回复",Margin=new Thickness(20,0,0,6),IsEnabled=false};options.Children.Add(mentionsOnly);
   scopeHint=TwinSettingsUi.Text("",13);scopeHint.Foreground=TwinSettingsUi.Accent;
   scopeHint.Margin=new Thickness(0,4,0,16);header.Children.Add(scopeHint);
   mentionsOnly.Checked+=delegate{Changed();};mentionsOnly.Unchecked+=delegate{Changed();};
   globalDialogue.Checked+=delegate{if(!readingSaved&&!preview){var answer=MessageBox.Show(owner,"全局模式默认处理全部私聊和群里的 @你。勾选「名单外私聊仅在 @ 我时回复」后，名单外私聊须 @ 你。名单外需要系统资料时仍须你逐次确认。群内回复对全部成员可见。\n\n确认开启全局对话模式？","请谨慎开启全局对话",MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No);globalWarningConfirmed=answer==MessageBoxResult.Yes;if(!globalWarningConfirmed)globalDialogue.IsChecked=false;}Changed();};
   globalDialogue.Unchecked+=delegate{globalWarningConfirmed=false;Changed();};layout.Children.Add(header);
  var search=new Grid();search.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(92)});search.ColumnDefinitions.Add(new ColumnDefinition());search.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
  kind=new ComboBox{ItemsSource=new[]{"人员","群"},SelectedIndex=0,Margin=new Thickness(0,0,8,0),MinHeight=36};query=new TextBox{ToolTip="输入姓名或群名",MaxLength=80,Padding=new Thickness(8),Margin=new Thickness(0,0,8,0),MinHeight=36};lookup=TwinSettingsUi.Button("搜索");search.Children.Add(kind);Grid.SetColumn(query,1);search.Children.Add(query);Grid.SetColumn(lookup,2);search.Children.Add(lookup);Grid.SetRow(search,1);layout.Children.Add(search);
  hint=TwinSettingsUi.Text("正在读取名单…",12);hint.Foreground=TwinSettingsUi.Muted;hint.Margin=new Thickness(0,10,0,8);hint.MaxHeight=54;hint.TextTrimming=TextTrimming.CharacterEllipsis;hint.SetBinding(TextBlock.ToolTipProperty,new System.Windows.Data.Binding("Text"){Source=hint});Grid.SetRow(hint,2);layout.Children.Add(hint);
  results=new ListBox{ItemContainerStyle=(Style)owner.Resources["DirectoryItem"],DisplayMemberPath="Label",MaxHeight=100,MinHeight=40,BorderBrush=TwinSettingsUi.Line,Background=Brushes.White};results.Visibility=Visibility.Collapsed;Grid.SetRow(results,3);layout.Children.Add(results);
  var addRow=new StackPanel{Visibility=Visibility.Collapsed,Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right,Margin=new Thickness(0,3,0,5)};add=TwinSettingsUi.Button("添加所选");addRow.Children.Add(add);Grid.SetRow(addRow,4);layout.Children.Add(addRow);
  tabs=new TabControl{BorderBrush=TwinSettingsUi.Line,Background=Brushes.White};members=new ListBox{ItemContainerStyle=(Style)owner.Resources["DirectoryItem"],DisplayMemberPath="Label",BorderThickness=new Thickness(0),Background=Brushes.White};groups=new ListBox{ItemContainerStyle=(Style)owner.Resources["DirectoryItem"],DisplayMemberPath="Label",BorderThickness=new Thickness(0),Background=Brushes.White};
  tabs.Items.Add(new TabItem{Header="人员",Content=members,Padding=new Thickness(12,8,12,8),Foreground=TwinSettingsUi.Ink,Background=TwinSettingsUi.Canvas});var groupPanel=new Grid();groupPanel.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});groupPanel.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});groupPanel.RowDefinitions.Add(new RowDefinition());
  limitGroups=new CheckBox{Content="限定群名单",Margin=new Thickness(12,12,12,4)};groupPanel.Children.Add(limitGroups);groupHint=TwinSettingsUi.Text("",12);groupHint.Foreground=TwinSettingsUi.Muted;groupHint.Margin=new Thickness(12,4,12,10);Grid.SetRow(groupHint,1);groupPanel.Children.Add(groupHint);Grid.SetRow(groups,2);groupPanel.Children.Add(groups);tabs.Items.Add(new TabItem{Header="群",Content=groupPanel,Padding=new Thickness(12,8,12,8),Foreground=TwinSettingsUi.Ink,Background=TwinSettingsUi.Canvas});tabs.SelectedIndex=0;Grid.SetRow(tabs,5);layout.Children.Add(tabs);
  var footer=new DockPanel{LastChildFill=false,Margin=new Thickness(22,12,14,16)};remove=TwinSettingsUi.Button("移除所选");var close=TwinSettingsUi.Button("关闭");save=TwinSettingsUi.Button("保存范围",true);DockPanel.SetDock(save,Dock.Right);DockPanel.SetDock(close,Dock.Right);footer.Children.Add(remove);footer.Children.Add(save);footer.Children.Add(close);DockPanel.SetDock(footer,Dock.Bottom);shell.Children.Add(footer);shell.Children.Add(scroll);
  ((System.Collections.Specialized.INotifyCollectionChanged)results.Items).CollectionChanged+=delegate{
   results.Visibility=addRow.Visibility=results.Items.Count>0?Visibility.Visible:Visibility.Collapsed;
  };
  query.TextChanged+=delegate{results.ItemsSource=null;Buttons();};kind.SelectionChanged+=delegate{results.ItemsSource=null;tabs.SelectedIndex=kind.SelectedIndex;query.Clear();query.ToolTip=kind.SelectedIndex==0?"输入姓名":"输入群名";Buttons();};results.SelectionChanged+=delegate{Buttons();};members.SelectionChanged+=delegate{Buttons();};groups.SelectionChanged+=delegate{Buttons();};tabs.SelectionChanged+=delegate{if(tabs.SelectedIndex>=0)kind.SelectedIndex=tabs.SelectedIndex;Buttons();};limitGroups.Checked+=delegate{Changed();};limitGroups.Unchecked+=delegate{Changed();};
  lookup.Click+=delegate{hint.Text="正在搜索并核对候选…";results.ItemsSource=null;Run(new{action="search",kind=kind.SelectedIndex==0?"person":"group",query=query.Text.Trim()},delegate(Dictionary<string,object> r){var list=new List<AllowedPerson>();foreach(object item in (IEnumerable)r["candidates"])list.Add(Person((Dictionary<string,object>)item,S(r,"kind")));results.ItemsSource=list;hint.Text=S(r,"message");});};
  query.KeyDown+=delegate(object sender,System.Windows.Input.KeyEventArgs e){if(e.Key==System.Windows.Input.Key.Enter&&lookup.IsEnabled){lookup.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));e.Handled=true;}};
  add.Click+=delegate{var p=results.SelectedItem as AllowedPerson;if(p==null||Duplicate(p))return;if(p.Kind=="group"){groupList.Add(p);limitGroups.IsChecked=true;tabs.SelectedIndex=1;}else{people.Add(p);tabs.SelectedIndex=0;}query.Clear();hint.Text="已加入，保存后生效。";dirty=true;Bind();};
  remove.Click+=delegate{var p=Selected();if(p==null||p.IsOwner)return;if(p.Kind=="group")groupList.Remove(p);else people.Remove(p);hint.Text="已移除，点击保存生效。";dirty=true;Bind();};close.Click+=delegate{dialog.Close();};
  save.Click+=delegate{var request=new Dictionary<string,object>{{"action","save"},{"confirmed",true},{"version",version},{"retain_user_ids",people.Where(p=>p.Token.Length==0).Select(p=>p.UserId).ToArray()},{"lookup_tokens",people.Where(p=>p.Token.Length>0).Select(p=>p.Token).ToArray()}};
   request["global_dialogue_enabled"]=globalDialogue.IsChecked==true;request["global_dialogue_warning_confirmed"]=globalWarningConfirmed;
   request["global_mentions_only"]=mentionsOnly.IsChecked==true;
    if(groupConfigured||limitGroups.IsChecked==true){request["retain_group_ids"]=groupList.Where(p=>p.Token.Length==0).Select(p=>p.ConversationId).ToArray();request["group_lookup_tokens"]=groupList.Where(p=>p.Token.Length>0).Select(p=>p.Token).ToArray();}
   hint.Text="正在保存…";Run(request,delegate(Dictionary<string,object> r){ReadSaved(r);results.ItemsSource=null;hint.Text=S(r,"message");});};
  dialog.Closing+=delegate(object sender,System.ComponentModel.CancelEventArgs e){if(busy){e.Cancel=true;hint.Text="请等待当前操作完成。";}
   else if(dirty&&!preview)e.Cancel=MessageBox.Show(owner,"放弃尚未保存的名单和回复范围更改？","回复白名单",MessageBoxButton.YesNo,MessageBoxImage.Question,MessageBoxResult.No)!=MessageBoxResult.Yes;};
  if(preview){version="preview";people.Add(Person(new Dictionary<string,object>{{"name","本人"},{"user_id","000001"},{"open_id","preview-owner"},{"self_test",true},{"department","示例部门"}}));people.Add(Person(new Dictionary<string,object>{{"name","示例同事"},{"user_id","000002"},{"open_id","preview-member"},{"department","示例部门"}}));groupList.Add(Person(new Dictionary<string,object>{{"name","项目协作群"},{"conversation_id","cid-preview"}},"group"));groupConfigured=true;limitGroups.IsChecked=true;hint.Text="预览 · 搜索后选中具体人员或群，再加入名单。";Bind();}else Run(new{action="snapshot"},delegate(Dictionary<string,object> r){ReadSaved(r);hint.Text="输入姓名或群名，搜索后选择具体对象。";});
  return dialog;
 }
}
