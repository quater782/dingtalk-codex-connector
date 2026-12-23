// People and group candidates are selected explicitly; IDs remain attached to every row.
public class AllowedPerson {
 public string Name {get;set;} public string UserId {get;set;} public string OpenId {get;set;}
 public string JobNumber {get;set;} public string Department {get;set;} public string Token {get;set;}
 public string Kind {get;set;} public string ConversationId {get;set;} public bool IsOwner {get;set;}
 public string Label {get {return Name+(IsOwner?"  ·  本人":"")+"\n"+(Kind=="group"?"群 · "+ConversationId:(Department.Length>0?Department+"  ·  ":"")+JobNumber+"  ·  "+UserId);}}
}
class AllowlistWindow {
 readonly string root;readonly Window owner;readonly bool preview;
 Window dialog;TextBox query;ComboBox kind;TextBlock hint,groupHint;ListBox results,members,groups;Button lookup,add,remove,save;CheckBox limitGroups,globalDialogue,mentionsOnly;bool readingSaved,globalWarningConfirmed;TabControl tabs;
 string version="";bool busy,groupConfigured;List<AllowedPerson> people=new List<AllowedPerson>(),groupList=new List<AllowedPerson>();
 static string S(Dictionary<string,object> d,string key){return TwinSettingsUi.S(d,key);}
 static AllowedPerson Person(Dictionary<string,object> d,string category="person"){
  return new AllowedPerson{Name=S(d,"name"),UserId=S(d,"user_id"),OpenId=S(d,"open_id"),JobNumber=S(d,"job_number").Length>0?S(d,"job_number"):S(d,"user_id"),Department=S(d,"department"),Token=S(d,"token"),Kind=category,ConversationId=S(d,"conversation_id"),IsOwner=d.ContainsKey("self_test")&&Convert.ToBoolean(d["self_test"])};
 }
 public AllowlistWindow(string root,Window owner,bool preview=false){this.root=root;this.owner=owner;this.preview=preview;}
 AllowedPerson Selected(){return (tabs.SelectedIndex==1?groups:members).SelectedItem as AllowedPerson;}
 bool Duplicate(AllowedPerson p){return p.Kind=="group"?groupList.Any(x=>x.ConversationId==p.ConversationId):people.Any(x=>x.UserId==p.UserId||x.OpenId==p.OpenId);}
 void Buttons(){if(lookup==null||save==null)return;lookup.IsEnabled=!busy&&!preview;query.IsEnabled=!busy;kind.IsEnabled=!busy;results.IsEnabled=!busy;members.IsEnabled=!busy;groups.IsEnabled=!busy;
  var candidate=results.SelectedItem as AllowedPerson;add.IsEnabled=!busy&&candidate!=null&&!Duplicate(candidate);var chosen=Selected();remove.IsEnabled=!busy&&chosen!=null&&!chosen.IsOwner;save.IsEnabled=!busy&&!preview&&version.Length>0;limitGroups.IsEnabled=!busy&&!groupConfigured;
  globalDialogue.IsEnabled=!busy;mentionsOnly.IsEnabled=!busy&&globalDialogue.IsChecked==true;}
 void Bind(){members.ItemsSource=null;members.ItemsSource=people;groups.ItemsSource=null;groups.ItemsSource=groupList;groupHint.Text=(groupConfigured||limitGroups.IsChecked==true)?"仅接收名单群的 @你；任何群成员均可触发。空名单将关闭群回复。":"兼容模式：人员名单中的成员可在任意群 @你。启用群名单后将只接收选定群。";Buttons();}
 void Run(object request,Action<Dictionary<string,object>> done){
  if(preview)return;busy=true;Buttons();ThreadPool.QueueUserWorkItem(delegate{Dictionary<string,object> result=null;string failure=null;try{result=TwinSettingsUi.Call(root,"allowlist_settings.py",request,65000);}catch(Exception ex){failure=ex.Message;}
   dialog.Dispatcher.BeginInvoke(new Action(delegate{busy=false;if(failure!=null)hint.Text=failure;else done(result);Buttons();}));});
 }
 void ReadSaved(Dictionary<string,object> r){
  readingSaved=true;
  globalDialogue.IsChecked=r.ContainsKey("global_dialogue_enabled")&&Convert.ToBoolean(r["global_dialogue_enabled"]);
  mentionsOnly.IsChecked=r.ContainsKey("global_mentions_only")&&Convert.ToBoolean(r["global_mentions_only"]);
  globalWarningConfirmed=globalDialogue.IsChecked==true;
  readingSaved=false;version=S(r,"version");people.Clear();groupList.Clear();foreach(object item in (IEnumerable)r["people"])people.Add(Person((Dictionary<string,object>)item));if(r.ContainsKey("groups"))foreach(object item in (IEnumerable)r["groups"])groupList.Add(Person((Dictionary<string,object>)item,"group"));groupConfigured=S(r,"group_mode")=="selected";limitGroups.IsChecked=groupConfigured;Bind();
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
   if(!view.mentionsOnly.IsEnabled||view.mentionsOnly.IsChecked!=true)throw new Exception("The saved global mention option did not load.");
   view.globalDialogue.IsChecked=false;
   if(view.mentionsOnly.IsEnabled)throw new Exception("The mention option must apply only in global mode.");
  }finally{view.dialog.Close();}
 }
 void Build(){
  dialog=TwinSettingsUi.Dialog("回复范围",owner,760,760);dialog.Width=Math.Min(dialog.Width,SystemParameters.WorkArea.Width);dialog.Height=Math.Min(dialog.Height,SystemParameters.WorkArea.Height);
  var layout=new Grid{Margin=new Thickness(24)};for(int i=0;i<5;i++)layout.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});layout.RowDefinitions.Add(new RowDefinition());layout.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});dialog.Content=layout;
  var header=new StackPanel();header.Children.Add(TwinSettingsUi.Text("回复范围",17));var sub=TwinSettingsUi.Text("白名单人员可直接查询并获取信息；名单外须先确认是否可提供系统资料。群名单意味着允许群内共享结果。",13);sub.Foreground=TwinSettingsUi.Muted;sub.Margin=new Thickness(0,8,0,20);header.Children.Add(sub);
   globalDialogue=new CheckBox{Content="全局对话模式",Margin=new Thickness(0,0,0,10)};header.Children.Add(globalDialogue);
   mentionsOnly=new CheckBox{Content="仅被 @ 时自动回复",Margin=new Thickness(20,0,0,6),IsEnabled=false};header.Children.Add(mentionsOnly);
   header.Children.Add(new TextBlock{Text="全局模式下，名单外私聊须 @ 你。白名单私聊和本人自聊可直接使用，群聊须 @ 你。",TextWrapping=TextWrapping.Wrap,Foreground=TwinSettingsUi.Muted,Margin=new Thickness(20,0,0,12)});
   globalDialogue.Checked+=delegate{if(!readingSaved&&!preview){var answer=MessageBox.Show(dialog,"全局模式默认处理全部私聊和群里的 @你。勾选「仅被 @ 时自动回复」后，名单外私聊须 @ 你。名单外需要系统资料时仍须你逐次确认。群内回复对全部成员可见。\n\n确认开启全局对话模式？","请谨慎开启全局对话",MessageBoxButton.YesNo,MessageBoxImage.Warning,MessageBoxResult.No);globalWarningConfirmed=answer==MessageBoxResult.Yes;if(!globalWarningConfirmed)globalDialogue.IsChecked=false;}Buttons();};
   globalDialogue.Unchecked+=delegate{globalWarningConfirmed=false;Buttons();};layout.Children.Add(header);
  var search=new Grid();search.ColumnDefinitions.Add(new ColumnDefinition{Width=new GridLength(92)});search.ColumnDefinitions.Add(new ColumnDefinition());search.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
  kind=new ComboBox{ItemsSource=new[]{"人员","群"},SelectedIndex=0,Margin=new Thickness(0,0,8,0),MinHeight=36};query=new TextBox{ToolTip="输入姓名或群名",MaxLength=80,Padding=new Thickness(8),Margin=new Thickness(0,0,8,0),MinHeight=36};lookup=TwinSettingsUi.Button("搜索");search.Children.Add(kind);Grid.SetColumn(query,1);search.Children.Add(query);Grid.SetColumn(lookup,2);search.Children.Add(lookup);Grid.SetRow(search,1);layout.Children.Add(search);
  hint=TwinSettingsUi.Text("正在读取名单…",12);hint.Foreground=TwinSettingsUi.Muted;hint.Margin=new Thickness(0,10,0,8);Grid.SetRow(hint,2);layout.Children.Add(hint);
  results=new ListBox{DisplayMemberPath="Label",MaxHeight=126,MinHeight=40,BorderBrush=TwinSettingsUi.Line,Background=Brushes.White};Grid.SetRow(results,3);layout.Children.Add(results);
  var addRow=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right,Margin=new Thickness(0,8,0,14)};add=TwinSettingsUi.Button("添加所选");addRow.Children.Add(add);Grid.SetRow(addRow,4);layout.Children.Add(addRow);
  tabs=new TabControl{BorderBrush=TwinSettingsUi.Line,Background=Brushes.White};members=new ListBox{DisplayMemberPath="Label",BorderThickness=new Thickness(0),Background=Brushes.White};groups=new ListBox{DisplayMemberPath="Label",BorderThickness=new Thickness(0),Background=Brushes.White};
  tabs.Items.Add(new TabItem{Header="人员",Content=members,Padding=new Thickness(12,8,12,8),Foreground=TwinSettingsUi.Ink,Background=TwinSettingsUi.Canvas});var groupPanel=new Grid();groupPanel.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});groupPanel.RowDefinitions.Add(new RowDefinition{Height=GridLength.Auto});groupPanel.RowDefinitions.Add(new RowDefinition());
  limitGroups=new CheckBox{Content="限定群名单",Margin=new Thickness(12,12,12,4)};groupPanel.Children.Add(limitGroups);groupHint=TwinSettingsUi.Text("",12);groupHint.Foreground=TwinSettingsUi.Muted;groupHint.Margin=new Thickness(12,4,12,10);Grid.SetRow(groupHint,1);groupPanel.Children.Add(groupHint);Grid.SetRow(groups,2);groupPanel.Children.Add(groups);tabs.Items.Add(new TabItem{Header="群",Content=groupPanel,Padding=new Thickness(12,8,12,8),Foreground=TwinSettingsUi.Ink,Background=TwinSettingsUi.Canvas});tabs.SelectedIndex=0;Grid.SetRow(tabs,5);layout.Children.Add(tabs);
  var footer=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right,Margin=new Thickness(0,16,0,0)};remove=TwinSettingsUi.Button("移除所选");var close=TwinSettingsUi.Button("关闭");save=TwinSettingsUi.Button("保存范围",true);footer.Children.Add(remove);footer.Children.Add(close);footer.Children.Add(save);Grid.SetRow(footer,6);layout.Children.Add(footer);
  query.TextChanged+=delegate{results.ItemsSource=null;Buttons();};kind.SelectionChanged+=delegate{results.ItemsSource=null;query.ToolTip=kind.SelectedIndex==0?"输入姓名":"输入群名";Buttons();};results.SelectionChanged+=delegate{Buttons();};members.SelectionChanged+=delegate{Buttons();};groups.SelectionChanged+=delegate{Buttons();};tabs.SelectionChanged+=delegate{Buttons();};limitGroups.Checked+=delegate{Bind();};limitGroups.Unchecked+=delegate{Bind();};
  lookup.Click+=delegate{hint.Text="正在搜索并核对候选…";results.ItemsSource=null;Run(new{action="search",kind=kind.SelectedIndex==0?"person":"group",query=query.Text.Trim()},delegate(Dictionary<string,object> r){var list=new List<AllowedPerson>();foreach(object item in (IEnumerable)r["candidates"])list.Add(Person((Dictionary<string,object>)item,S(r,"kind")));results.ItemsSource=list;hint.Text=S(r,"message");});};
  query.KeyDown+=delegate(object sender,System.Windows.Input.KeyEventArgs e){if(e.Key==System.Windows.Input.Key.Enter&&lookup.IsEnabled){lookup.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));e.Handled=true;}};
  add.Click+=delegate{var p=results.SelectedItem as AllowedPerson;if(p==null||Duplicate(p))return;if(p.Kind=="group"){groupList.Add(p);limitGroups.IsChecked=true;tabs.SelectedIndex=1;}else{people.Add(p);tabs.SelectedIndex=0;}hint.Text="已加入待保存名单。";Bind();};
  remove.Click+=delegate{var p=Selected();if(p==null||p.IsOwner)return;if(p.Kind=="group")groupList.Remove(p);else people.Remove(p);hint.Text="已移除，点击保存生效。";Bind();};close.Click+=delegate{dialog.Close();};
  save.Click+=delegate{var request=new Dictionary<string,object>{{"action","save"},{"confirmed",true},{"version",version},{"retain_user_ids",people.Where(p=>p.Token.Length==0).Select(p=>p.UserId).ToArray()},{"lookup_tokens",people.Where(p=>p.Token.Length>0).Select(p=>p.Token).ToArray()}};
   request["global_dialogue_enabled"]=globalDialogue.IsChecked==true;request["global_dialogue_warning_confirmed"]=globalWarningConfirmed;
   request["global_mentions_only"]=mentionsOnly.IsChecked==true;
    if(groupConfigured||limitGroups.IsChecked==true){request["retain_group_ids"]=groupList.Where(p=>p.Token.Length==0).Select(p=>p.ConversationId).ToArray();request["group_lookup_tokens"]=groupList.Where(p=>p.Token.Length>0).Select(p=>p.Token).ToArray();}
   hint.Text="正在保存…";Run(request,delegate(Dictionary<string,object> r){ReadSaved(r);results.ItemsSource=null;hint.Text=S(r,"message");});};
  dialog.Closing+=delegate(object sender,System.ComponentModel.CancelEventArgs e){if(busy){e.Cancel=true;hint.Text="请等待当前操作完成。";}};
  if(preview){version="preview";people.Add(Person(new Dictionary<string,object>{{"name","本人"},{"user_id","000001"},{"open_id","preview-owner"},{"self_test",true},{"department","示例部门"}}));people.Add(Person(new Dictionary<string,object>{{"name","示例同事"},{"user_id","000002"},{"open_id","preview-member"},{"department","示例部门"}}));groupList.Add(Person(new Dictionary<string,object>{{"name","项目协作群"},{"conversation_id","cid-preview"}},"group"));groupConfigured=true;limitGroups.IsChecked=true;hint.Text="预览 · 搜索后选中具体人员或群，再加入名单。";Bind();}else Run(new{action="snapshot"},delegate(Dictionary<string,object> r){ReadSaved(r);hint.Text="输入姓名或群名，搜索后选择具体对象。";});
 }
}
