// Shared by the workbench button and tray menu. No message or subscription logic here.
public class ListenerView {
 public string State, Detail, ButtonText;
 public bool CanStart, CanStop, CanReply, CanReconnect, CanVerify, NeedsVerify;
 public bool AiPaused;
 public string AiControlError="";
 public string ReconnectText="重新连接";
 public Dictionary<string,object> Status=new Dictionary<string,object>();
}

class ListenerController {
 [System.Runtime.InteropServices.DllImport("kernel32.dll",CharSet=System.Runtime.InteropServices.CharSet.Unicode,SetLastError=true)]
 static extern bool MoveFileEx(string existing,string destination,int flags);
 readonly string root,runtime;
 readonly Func<int,DateTimeOffset,bool?> probe;
 readonly Action launch;
 readonly JavaScriptSerializer json=new JavaScriptSerializer();
 int starting;
 int automaticAttempted;
 int stopIssued;
 string launchError="";
 string ReplyPath {get{return Path.Combine(runtime,"ai-replies.json");}}
 string ScopePath(string scope) {
  if(String.IsNullOrEmpty(scope)||(!scope.StartsWith("direct:")&&!scope.StartsWith("group:"))||scope.Length>512)throw new ArgumentException("无效的会话范围");
  using(var sha=System.Security.Cryptography.SHA256.Create())return Path.Combine(runtime,"conversation-controls",BitConverter.ToString(sha.ComputeHash(System.Text.Encoding.UTF8.GetBytes(scope))).Replace("-","").ToLowerInvariant()+".json");
 }
 public bool ConversationPaused(string scope) {
  try{
   string path=ScopePath(scope);if(!File.Exists(path))return false;
   Dictionary<string,object> state;
   using(var stream=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))using(var reader=new StreamReader(stream))state=json.Deserialize<Dictionary<string,object>>(reader.ReadToEnd());
   return state==null||S(state,"scope")!=scope||!state.ContainsKey("paused")||!(state["paused"] is bool)||S(state,"generation").Length==0||(bool)state["paused"];
  }catch{return true;}
 }
 public void SetConversationPaused(string scope,bool paused) {
  string path=ScopePath(scope);Directory.CreateDirectory(Path.GetDirectoryName(path));
  using(var mutex=new Mutex(false,ReplyMutexName)){
   bool owned=false;
   try{
    try{owned=mutex.WaitOne(750);}catch(AbandonedMutexException){owned=true;}
    if(!owned)throw new TimeoutException("会话开关忙，请稍后重试。");
    string temporary=path+"."+Guid.NewGuid().ToString("N")+".tmp";
    try{
     File.WriteAllText(temporary,json.Serialize(new {scope=scope,paused=paused,generation=Guid.NewGuid().ToString("N"),changed_at=(DateTimeOffset.UtcNow-new DateTimeOffset(1970,1,1,0,0,0,TimeSpan.Zero)).TotalSeconds}),new System.Text.UTF8Encoding(false));
     if(!MoveFileEx(temporary,path,9))throw new System.ComponentModel.Win32Exception(System.Runtime.InteropServices.Marshal.GetLastWin32Error());
    }finally{if(File.Exists(temporary))File.Delete(temporary);}
   }finally{if(owned)mutex.ReleaseMutex();}
  }
 }
 string ReplyMutexName {
  get{using(var sha=System.Security.Cryptography.SHA256.Create())return "Local\\OwnerTwinReplies_"+BitConverter.ToString(sha.ComputeHash(System.Text.Encoding.UTF8.GetBytes(Path.GetFullPath(runtime).TrimEnd('\\','/').ToLowerInvariant()))).Replace("-","").ToLowerInvariant().Substring(0,24);}
 }
 ListenerView ReadAiState(ListenerView view) {
  try{
   if(File.Exists(ReplyPath)){
    Dictionary<string,object> control;
    using(var stream=new FileStream(ReplyPath,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))using(var reader=new StreamReader(stream))control=json.Deserialize<Dictionary<string,object>>(reader.ReadToEnd());
    if(control==null||!control.ContainsKey("paused")||!(control["paused"] is bool)||S(control,"generation").Length==0)throw new IOException("AI 开关数据无效");
    view.AiPaused=(bool)control["paused"];
   }else view.AiPaused=S(view.Status,"ai_replies_paused")=="True";
  }catch(Exception ex){view.AiPaused=true;view.AiControlError="AI 开关读取失败，已禁止自动发送："+ex.Message;}
  return view;
 }
 public void SetAiPaused(bool paused) {
  Directory.CreateDirectory(runtime);
  using(var mutex=new Mutex(false,ReplyMutexName)){
   bool owned=false;
   try{
    try{owned=mutex.WaitOne(750);}catch(AbandonedMutexException){owned=true;}
    if(!owned)throw new TimeoutException("AI 开关忙，请稍后重试。");
    var prior=ReadAiState(new ListenerView());
    if(File.Exists(ReplyPath)&&prior.AiPaused==paused&&prior.AiControlError.Length==0)return;
    string temporary=ReplyPath+"."+Guid.NewGuid().ToString("N")+".tmp";
    try{
     File.WriteAllText(temporary,json.Serialize(new {paused=paused,generation=Guid.NewGuid().ToString("N"),changed_at=(DateTimeOffset.UtcNow-new DateTimeOffset(1970,1,1,0,0,0,TimeSpan.Zero)).TotalSeconds}),new System.Text.UTF8Encoding(false));
     // Same atomic replacement as Python os.replace, without File.Replace's
     // extra ACL/metadata merge permissions. Readers never see partial JSON.
     if(!MoveFileEx(temporary,ReplyPath,1|8))throw new System.ComponentModel.Win32Exception(System.Runtime.InteropServices.Marshal.GetLastWin32Error());
    }finally{if(File.Exists(temporary))File.Delete(temporary);}
   }finally{if(owned)mutex.ReleaseMutex();}
  }
 }
 static string S(Dictionary<string,object> data,string key) {return data.ContainsKey(key)&&data[key]!=null?Convert.ToString(data[key]):"";}
 public ListenerController(string root,string runtime,Func<int,DateTimeOffset,bool?> probe=null,Action launch=null) {
  this.root=root;this.runtime=runtime;this.probe=probe??Probe;this.launch=launch;
 }
 static bool? Probe(int pid,DateTimeOffset started) {
  try{using(var process=Process.GetProcessById(pid)){
   if(process.HasExited)return false;
   // PID reuse must not turn an unrelated process into this listener.
   return process.ProcessName.StartsWith("python",StringComparison.OrdinalIgnoreCase)
    &&Math.Abs((new DateTimeOffset(process.StartTime)-started).TotalSeconds)<10;
  }}catch(ArgumentException){return false;}catch(System.ComponentModel.Win32Exception){return null;}catch(InvalidOperationException){return false;}
 }
 public static ListenerView Evaluate(Dictionary<string,object> status,bool? processAlive,bool stopRequested,bool starting,string error,DateTimeOffset now) {
  var view=new ListenerView{Status=status};string state=S(status,"state");DateTimeOffset heartbeat;
  bool fresh=DateTimeOffset.TryParse(S(status,"heartbeat"),out heartbeat)&&(now-heartbeat).TotalSeconds>=-5&&(now-heartbeat).TotalSeconds<90;
  if(processAlive==null){view.State="状态待核验";view.Detail="无法核验后台进程，请检查运行权限或日志。";view.ButtonText="状态待核验";return view;}
  if(processAlive==true){
   if(stopRequested||state=="已停止") {view.State="正在停止";view.Detail="等待后台完成清理，结束后可再次启动。";view.ButtonText="正在停止…";return view;}
   view.CanStop=true;view.ButtonText="停止监听";
   view.CanReconnect=fresh&&state!="正在连接"&&state!="正在重连"&&state!="启动失败";
   if(state=="正在重连")view.ReconnectText="正在重连…";
   view.State=state=="正在连接"?"正在启动":fresh?(state.Length>0?state:"监听中"):"连接已中断";
   view.Detail=fresh?S(status,"health_detail"):"后台进程仍在，但超过 90 秒未更新心跳；可停止后重新启动。";
   if(view.Detail.Length==0)view.Detail=S(status,"detail");
   view.CanReply=fresh&&state!="正在连接"&&state!="启动失败";
   string auth=S(status,"auth_state");
   view.CanVerify=fresh&&state!="正在连接"&&state!="正在重连";
   if(auth=="required"||auth=="mismatch"){
    view.NeedsVerify=true;view.CanVerify=fresh;view.CanReconnect=false;view.CanReply=false;view.ReconnectText="钉钉验证";view.Detail=S(status,"auth_detail");
   }else if(auth=="login"||auth=="refreshing"){
    view.CanVerify=false;view.CanReconnect=false;view.CanReply=false;view.ReconnectText=auth=="login"?"正在验证…":"正在续期…";view.Detail=S(status,"auth_detail");
   }else if(auth=="check_failed"){
    view.CanVerify=false;view.CanReconnect=false;view.CanReply=false;view.ReconnectText="自动恢复中…";view.Detail=S(status,"auth_detail");
   }
   object raw;
   if(view.CanReply&&status.TryGetValue("owner_mention_index",out raw)){
    var index=raw as Dictionary<string,object>;
    if(index!=null&&(S(index,"state")=="retry_wait"||S(index,"state")=="failed")&&(view.State=="监听已连接"||view.State=="收件待核验")){
     view.State="@ 提及检查异常";
     double epoch;
     string next=Double.TryParse(S(index,"next_retry_at"),out epoch)&&epoch>0&&epoch<253402214400?
      new DateTimeOffset(1970,1,1,0,0,0,TimeSpan.Zero).AddSeconds(epoch).ToLocalTime().ToString("HH:mm:ss")+" 再检查":"请检查 DWS 后重启监听";
     view.Detail="@ 自己可能延迟，"+next+"。";
    }
   }
   return view;
  }
  if(starting){view.State="正在启动";view.Detail="正在启动后台并核验连接，可停止启动。";view.ButtonText="停止启动";view.CanStop=true;return view;}
  view.CanStart=true;view.ButtonText="启动监听";
  if(state=="启动失败"&&S(status,"dws_problem").Length>0){view.State="请检查 DWS";view.Detail=S(status,"dws_problem");}
  else if(error.Length>0){view.State="启动失败";view.Detail=error;}
  else if(state=="启动失败"){view.State=state;view.Detail=S(status,"detail");}
  else if(stopRequested||state=="已停止"||status.Count==0){view.State="已停止";view.Detail="点击「启动监听」继续，已保存的白名单会在启动时生效。";}
  else {view.State="连接已中断";view.Detail="后台进程已退出，可点击「启动监听」恢复。";}
  return view;
 }
 public ListenerView Inspect() {
  try {
   var status=new Dictionary<string,object>();string path=Path.Combine(runtime,"status.json");
   if(File.Exists(path))using(var stream=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))using(var reader=new StreamReader(stream))status=json.Deserialize<Dictionary<string,object>>(reader.ReadToEnd());
   bool? alive=false;int pid;DateTimeOffset started;
   if(status.Count>0){
    if(!Int32.TryParse(S(status,"pid"),out pid)||!DateTimeOffset.TryParse(S(status,"started_at"),out started))alive=null;
    else alive=probe(pid,started);
   }
   var view=Evaluate(status,alive,File.Exists(Path.Combine(runtime,"stop.request")),Interlocked.CompareExchange(ref starting,0,0)!=0,launchError,DateTimeOffset.Now);
   if(File.Exists(Path.Combine(runtime,"reconnect.request"))){view.CanReconnect=false;view.CanVerify=false;view.ReconnectText="正在核验…";}
   if(File.Exists(Path.Combine(runtime,"auth-login.request"))){view.CanVerify=false;view.CanReconnect=false;view.ReconnectText="打开验证…";}
   if(S(status,"reconnect_error").Length>0)view.Detail+=" · "+S(status,"reconnect_error");
   return ReadAiState(view);
  }catch(Exception ex){return ReadAiState(new ListenerView{State="状态读取失败",Detail=ex.Message,ButtonText="状态待核验"});}
 }
 public bool AutoStart(Action<string> completed) {
  if(!File.Exists(Path.Combine(root,"config.json")))return false;
  if(Interlocked.CompareExchange(ref automaticAttempted,1,0)!=0)return false;
  if(File.Exists(Path.Combine(runtime,"stop.request")))return false;
  return Start(completed,true);
 }
 public bool Start(Action<string> completed,bool automatic=false) {
  string token="absent",path=Path.Combine(runtime,"stop.request");
  try{if(File.Exists(path))using(var hash=System.Security.Cryptography.SHA256.Create())token=BitConverter.ToString(hash.ComputeHash(File.ReadAllBytes(path))).Replace("-","").ToLowerInvariant();}
  catch(IOException){return false;}
  if(!Inspect().CanStart||Interlocked.CompareExchange(ref starting,1,0)!=0)return false;
  launchError="";
  Interlocked.Exchange(ref stopIssued,0);
  ThreadPool.QueueUserWorkItem(delegate{
   string failure="";
   try{if(Interlocked.CompareExchange(ref stopIssued,0,0)==0){if(launch!=null)launch();else Launch(automatic,token);}}catch(Exception ex){if(Interlocked.CompareExchange(ref stopIssued,0,0)==0){failure=ex.Message;launchError=failure;}}
   finally{Interlocked.Exchange(ref starting,0);}
   completed(failure);
  });
  return true;
 }
 public void Stop() {
  if(!Inspect().CanStop)return;
  using(var mutex=new Mutex(false,ReplyMutexName)){
   bool owned=false;
   try{
    try{owned=mutex.WaitOne(750);}catch(AbandonedMutexException){owned=true;}
    if(!owned)throw new TimeoutException("停止控制忙，请重试。");
    SetAiPaused(true);
    Directory.CreateDirectory(runtime);
    File.WriteAllText(Path.Combine(runtime,"stop.request"),Guid.NewGuid().ToString("N"));
    Interlocked.Exchange(ref stopIssued,1);
   }finally{if(owned)mutex.ReleaseMutex();}
  }
 }
 public bool Reconnect() {
  if(!Inspect().CanReconnect)return false;
  Directory.CreateDirectory(runtime);
  string request=Path.Combine(runtime,"reconnect.request"),temporary=request+"."+Guid.NewGuid().ToString("N")+".tmp";
  try{File.WriteAllText(temporary,DateTimeOffset.Now.ToString("o"));File.Move(temporary,request);return true;}
  catch(IOException){return false;}finally{if(File.Exists(temporary))File.Delete(temporary);}
 }
 public bool Verify() {
  if(!Inspect().CanVerify)return false;
  Directory.CreateDirectory(runtime);
  string request=Path.Combine(runtime,"auth-login.request"),temporary=request+"."+Guid.NewGuid().ToString("N")+".tmp";
  try{File.WriteAllText(temporary,DateTimeOffset.Now.ToString("o"));File.Move(temporary,request);return true;}
  catch(IOException){return false;}finally{if(File.Exists(temporary))File.Delete(temporary);}
 }
 void Launch(bool automatic,string token) {
  Directory.CreateDirectory(runtime);
  var info=new ProcessStartInfo("powershell.exe","-NoProfile -NonInteractive -File \""+Path.Combine(root,"control.ps1")+"\" -Action "+(automatic?"auto-start":"start")+" -ExpectedStop "+token+" -NoDashboard"){
   UseShellExecute=false,CreateNoWindow=true,WorkingDirectory=root,RedirectStandardOutput=true,RedirectStandardError=true};
  using(var process=new Process{StartInfo=info}) {
   var output=new System.Text.StringBuilder();bool stdoutDone=false,stderrDone=false;
   process.OutputDataReceived+=delegate(object sender,DataReceivedEventArgs e){lock(output){if(e.Data!=null)output.AppendLine(e.Data);else stdoutDone=true;}};
   process.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs e){lock(output){if(e.Data!=null)output.AppendLine(e.Data);else stderrDone=true;}};
   process.Start();process.BeginOutputReadLine();process.BeginErrorReadLine();
   if(!process.WaitForExit(50000)){try{process.Kill();}catch{}throw new TimeoutException("启动检查超时，请查看后台状态及日志；不要连续重试。");}
   var drain=Stopwatch.StartNew();while(drain.ElapsedMilliseconds<2000){lock(output){if(stdoutDone&&stderrDone)break;}Thread.Sleep(10);}
   string log;lock(output)log=output.ToString();File.WriteAllText(Path.Combine(runtime,"workbench-control.log"),log);
   if(process.ExitCode!=0)throw new InvalidOperationException("启动未完成："+(log.Length>0?log.Substring(0,Math.Min(log.Length,400)):"请查看 runtime/workbench-control.log。"));
  }
 }
}
