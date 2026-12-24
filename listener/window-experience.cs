// Window mechanics stay separate from message state and service control.
static class WorkbenchMotion {
 public static bool Suppress;
 public static bool Enabled {get{return !Suppress&&SystemParameters.ClientAreaAnimation;}}
 public static void SlideFromRight(Window window,double destination) {
  if(!Enabled){window.Left=destination;return;}
  window.Left=destination+window.Width+16;
  var animation=new System.Windows.Media.Animation.DoubleAnimation(window.Left,destination,TimeSpan.FromMilliseconds(220)){EasingFunction=new System.Windows.Media.Animation.QuadraticEase{EasingMode=System.Windows.Media.Animation.EasingMode.EaseOut}};
  animation.Completed+=delegate{window.Left=destination;window.BeginAnimation(Window.LeftProperty,null);};window.BeginAnimation(Window.LeftProperty,animation);
 }
 public static System.Windows.Media.Animation.DoubleAnimation Move(double from,double to) {
  return new System.Windows.Media.Animation.DoubleAnimation(from,to,TimeSpan.FromMilliseconds(165)){
   EasingFunction=new System.Windows.Media.Animation.CubicEase{EasingMode=System.Windows.Media.Animation.EasingMode.EaseOut},
   FillBehavior=System.Windows.Media.Animation.FillBehavior.Stop
  };
 }
 public static void Reveal(UIElement element) {
  if(!Enabled)return;
  var move=new TranslateTransform();element.RenderTransform=move;
  move.BeginAnimation(TranslateTransform.YProperty,Move(7,0));
 }
 static void Hover(object sender,MouseEventArgs args) {
  var button=(Button)sender;
  bool over=button.IsMouseOver;
  var fade=Enabled?new System.Windows.Media.Animation.DoubleAnimation(over?1:.86,over ? .86 : 1,TimeSpan.FromMilliseconds(110)):null;
  if(fade!=null&&!over)fade.FillBehavior=System.Windows.Media.Animation.FillBehavior.Stop;
  button.BeginAnimation(UIElement.OpacityProperty,fade);
 }
 public static void ButtonFeedback(Button button) {
  button.MouseEnter-=Hover;button.MouseLeave-=Hover;
  button.MouseEnter+=Hover;button.MouseLeave+=Hover;
 }
 public static void BindButtons(DependencyObject root) {
  var button=root as Button;if(button!=null)ButtonFeedback(button);
  for(int i=0;i<VisualTreeHelper.GetChildrenCount(root);i++)BindButtons(VisualTreeHelper.GetChild(root,i));
 }
}

class WindowExperience {
 readonly Window window;readonly string path;readonly JavaScriptSerializer json=new JavaScriptSerializer();
 public WindowExperience(Window window,string path) {
  this.window=window;this.path=path;
  window.SourceInitialized+=delegate{
   var source=(System.Windows.Interop.HwndSource)PresentationSource.FromVisual(window);
   source.AddHook(WorkAreaHook);
  };
  Restore();
  window.Loaded+=delegate{WorkbenchMotion.BindButtons(window);FitHeight();};
  window.SizeChanged+=delegate{FitHeight();};
  window.StateChanged+=delegate{var button=window.FindName("MaxButton") as Button;if(button!=null){button.Content=window.WindowState==WindowState.Maximized?"\uE923":"\uE922";button.ToolTip=window.WindowState==WindowState.Maximized?"还原窗口":"最大化";}};
 }
 // WM_GETMINMAXINFO is in device pixels relative to the target monitor.
 // Do not mix in WPF DIPs or the primary monitor's taskbar.
 [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
 internal struct Bounds {public int Left,Top,Right,Bottom;}
 [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
 struct MonitorInfo {public int Size;public Bounds Monitor,Work;public int Flags;}
 [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
 internal struct Limits {public int ReservedX,ReservedY,Width,Height,X,Y,MinX,MinY,MaxX,MaxY;}
 [System.Runtime.InteropServices.DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr hwnd,int flags);
 [System.Runtime.InteropServices.DllImport("user32.dll",EntryPoint="GetMonitorInfoW")] static extern bool GetMonitorInfo(IntPtr monitor,ref MonitorInfo info);
 internal static void Maximize(ref Limits limits,Bounds monitor,Bounds work){
  limits.X=work.Left-monitor.Left;limits.Y=work.Top-monitor.Top;
  limits.Width=work.Right-work.Left;limits.Height=work.Bottom-work.Top;
 }
 IntPtr WorkAreaHook(IntPtr hwnd,int message,IntPtr wParam,IntPtr lParam,ref bool handled){
  if(message!=0x24||lParam==IntPtr.Zero)return IntPtr.Zero;
  var info=new MonitorInfo{Size=System.Runtime.InteropServices.Marshal.SizeOf(typeof(MonitorInfo))};
  if(GetMonitorInfo(MonitorFromWindow(hwnd,2),ref info)&&info.Work.Right>info.Work.Left&&info.Work.Bottom>info.Work.Top){
   var limits=(Limits)System.Runtime.InteropServices.Marshal.PtrToStructure(lParam,typeof(Limits));
   Maximize(ref limits,info.Monitor,info.Work);
   // This hook handles WM_GETMINMAXINFO, so WPF will not add its minimum track size.
   var source=System.Windows.Interop.HwndSource.FromHwnd(hwnd);
   var dpi=source==null||source.CompositionTarget==null?Matrix.Identity:source.CompositionTarget.TransformToDevice;
   limits.MinX=Math.Min(limits.Width,(int)Math.Ceiling(window.MinWidth*dpi.M11));
   limits.MinY=Math.Min(limits.Height,(int)Math.Ceiling(window.MinHeight*dpi.M22));
   System.Runtime.InteropServices.Marshal.StructureToPtr(limits,lParam,false);
   handled=true;
  }
  return IntPtr.Zero;
 }
 void FitHeight() { FitContent(window,window.ActualHeight); }
 public static void FitContent(Window window,double height) {
  var input=window.FindName("ReplyInput") as TextBox;
  if(input!=null)input.MaxHeight=height>0&&height<740?72:116;
 }
 static double Number(Dictionary<string,object> data,string key,double fallback){double n;return data.ContainsKey(key)&&Double.TryParse(Convert.ToString(data[key]),out n)&&!Double.IsNaN(n)&&!Double.IsInfinity(n)?n:fallback;}
 void Restore() {
  var area=SystemParameters.WorkArea;
  window.MinWidth=Math.Min(window.MinWidth,area.Width);window.MinHeight=Math.Min(window.MinHeight,area.Height);
  window.Width=Math.Max(window.MinWidth,Math.Min(window.Width,area.Width-32));window.Height=Math.Max(window.MinHeight,Math.Min(window.Height,area.Height-32));
  try {
   if(!File.Exists(path))return;var data=json.Deserialize<Dictionary<string,object>>(File.ReadAllText(path));
   window.Width=Math.Max(window.MinWidth,Math.Min(Number(data,"width",window.Width),area.Width));window.Height=Math.Max(window.MinHeight,Math.Min(Number(data,"height",window.Height),area.Height));
   window.Left=Math.Max(area.Left,Math.Min(Number(data,"left",area.Left+24),area.Right-window.Width));window.Top=Math.Max(area.Top,Math.Min(Number(data,"top",area.Top+24),area.Bottom-window.Height));window.WindowStartupLocation=WindowStartupLocation.Manual;
   var side=window.FindName("SidebarColumn") as ColumnDefinition;if(side!=null)side.Width=new GridLength(Math.Max(side.MinWidth,Math.Min(Number(data,"sidebar",276),side.MaxWidth)));
   if(data.ContainsKey("maximized")&&Convert.ToBoolean(data["maximized"]))window.WindowState=WindowState.Maximized;
  }catch{/* An old or invalid layout must never prevent opening the workbench. */}
 }
 public void Save() {
  try {
   var bounds=window.WindowState==WindowState.Normal?new Rect(window.Left,window.Top,window.ActualWidth,window.ActualHeight):window.RestoreBounds;
   if(bounds.IsEmpty||Double.IsNaN(bounds.Left)||bounds.Width<=0)return;
   var side=window.FindName("SidebarColumn") as ColumnDefinition;
   var data=new {left=bounds.Left,top=bounds.Top,width=bounds.Width,height=bounds.Height,sidebar=side==null?280:side.Width.Value,maximized=window.WindowState==WindowState.Maximized};
   Directory.CreateDirectory(Path.GetDirectoryName(path));string temp=path+".tmp";File.WriteAllText(temp,json.Serialize(data));if(File.Exists(path))File.Replace(temp,path,null);else File.Move(temp,path);
  }catch{/* Layout persistence is optional; message actions remain independent. */}
 }
}
