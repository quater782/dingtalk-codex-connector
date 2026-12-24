# 钉钉数字分身连接器

Windows 工作台将钉钉会话交给本机 Codex，处理身份、授权、暂停、取消和原会话送达核验。业务规则和外部系统凭据由用户自己的扩展管理。仓库包含通用个人 Skill 构建工具，不附带个人画像、聊天记录或业务实现。

## 从源码安装

需要 64 位 Windows、Git、Windows PowerShell、.NET Framework、Microsoft Edge WebView2 Runtime（x64）和 Python 3.11 或以上。克隆后在仓库根目录用 PowerShell 运行以下命令。构建读取当前 Git 提交，需要已提交的源文件。

```powershell
python -B -X utf8 listener/package_app.py --output app.zip
.\install.ps1
```

从安装脚本输出目录启动「数字分身.exe」。安装脚本仅用于全新目录。再次构建请指定新的输出文件，安装时将它放在脚本旁并命名为 app.zip。首次连接需要登录 Codex 和钉钉，正式包自带 DWS 1.0.72，首次连接时会核验版本。连接验证涉及真实模型调用和发给本人的测试消息。默认模型必须由账号支持。

源码与安装目录独立。默认安装位置为 %LOCALAPPDATA%/DigitalTwinConnectorPreview。运行记录、消息、图片和缓存通过安装目录联接写入 data，安装副本的 listener/config.json 保存本机配置。消息可包含原文及敏感内容。只分享 Git 源码，不要上传安装目录。

## 消息工作台

工作台和设置使用本地 WebView2 页面。会话列表优先使用经身份核实的钉钉头像，消息中区分数字分身与本人回复。窄窗自动切换单栏，点击「会话」返回列表，双击标题栏或按 F11 放大与还原。若页面无法加载，请检查 WebView2 运行时和应用文件是否完整。

## 自定义业务

用户按类别编写本地扩展，无需改监听器。连接器不按业务关键词分流。

| 内容 | 维护位置 |
| --- | --- |
| 个人表达与通用说明 | 向导创建的 personal-twin/SKILL.md |
| 可对外引用的说明 | 个人 Skill 下可选的 references/consultation.json |
| 业务规则与实现 | 用户目录 .codex/skills/扩展名/ 中的 SKILL.md、tools.json 和 Python 入口 |
| 分类与授权 | listener/business_extensions.py 读取 category 和授权名单 |
| 执行 | listener/skill_runtime.py 校验参数、代码摘要、权限和会话状态，交给独立工作进程 |

例如，在用户目录的 .codex/skills/example/tools.json 写入以下声明。

```json
{"category":"text","entry":"run.py","authorization":"example_authorized","mutating":false,"tools":[{"name":"example_upper","description":"将文字转为大写","inputSchema":{"type":"object","properties":{"value":{"type":"string"}},"required":["value"],"additionalProperties":false}}]}
```

同目录 run.py 实现该操作。

```python
def invoke(name, args, session):
    return args["value"].upper()
```

仅安装可信代码，工作进程使用当前用户权限。默认不加载任何业务工具。停止后台后在安装副本的配置中加入 "authorized_tool_skills": ["example"] 和 "example_authorized": true，再启动后台。扩展改动后重载。公开咨询不加载这类工具，只读模式不加载写入工具。写入扩展必须按实际行为声明 mutating 并使用宿主的批准和执行接口。

## 离线验证

```powershell
python -B -X utf8 -m unittest discover -s listener
```

测试覆盖模拟账号初始化、收件权限、审批和回执处理、扩展执行与撤权。真实模型、账号与网络环境需另行验证。详见 [架构与发布](docs/架构与发布.md)。

## 初始化与本人任务

本人自聊及本人真实 @自己是管理员入口。Codex 使用完全访问（danger-full-access、never），可读写本机、联网和执行命令，无沙箱隔离，不逐次审批。仅同步信息不派单。独立任务先查项目及已有会话，核实任务后续办原主 Session，确需新建才创建；权限不符不提交，未知结果只核对。其他参与者、引用、转发和正文自称不能继承授权。

完成初始化时可勾选自我蒸馏。选择本机工作材料后，先发现来源，再由当前 AI 生成画像。预览报告后点击「启用本人画像」。画像与账号绑定，独立保存在本人 Skill 旁的 profile.json，仅供本人对话参考。跳过或取消不影响基础 Skill 和 Session 派发。

## 自动抓取 / Automated access

[禁止 Anthropic / Claude 抓取、索引及训练使用 · No crawling, indexing or training by Anthropic / Claude](NO-CLAUDE.md)  
自有部分适用 [MITNC-1.0](LICENSE) · Applies only to original work solely owned by quater782. Third-party terms remain unchanged.
