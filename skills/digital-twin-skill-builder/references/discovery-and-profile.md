# 从现有工作发现个人分身

本流程适用于 WorkBuddy、Claude Code、Codex 或已有 personal-twin 工程；是当前 AI 执行的流程，不是给用户的填表任务。

全面建立或重梳时，以 [三模块规范](three-module-profile.md) 确定完整交付范围。本文件说明证据采集和基础能力生成器，不把画像缩减为生成器已有字段或几个案例。

## 1. 收集真实可用来源

`discover.py` 仅使用标准库，默认 25 秒总预算、单文件 8 MB、总读取 24 MB、8,000 记录上限。输出新目录，已存在就换新目录。失败、空来源、截断分别保留。

- WorkBuddy：`.workbuddy/.skill-list-cache.json`、技能目录、MCP 工具目录缓存；`workbuddy.db` 的未删除会话索引，以 SQLite `mode=ro` 读取，再定位有限深度 JSONL 原文。当前格式不支持时记录缺口；空会话库不能读成“此人没有工作能力”。
- Claude Code：用户技能目录；显式选择 `--provider claudecode` 时读取有限深度的会话文件，保留 user / assistant 区分。
- Codex：用户技能目录；这只是技能目录盘点，当前版本不读取 Codex 原始 sessions。运行时额外插件/工具以宿主实际目录为补充，不声称磁盘扫描穷尽全部能力。
- 已有分身：`--twin-root` 读取 personal-twin 格式的文档索引、正文、本人提炼集原话、既有画像和验证报告。旧画像是既有推断，不作为新能力的独立证据；留出集不读取。

```text
python <技能>/scripts/discover.py --provider auto --twin-root <旧分身工程> --output <新的发现目录>
python <技能>/scripts/discover.py --pack <发现目录>/discovery.json --query "需求 采购申请" --limit 6
```

发现器不会访问登录凭证、切换模型、执行发现到的技能、发送消息或把原材料上传给另一个软件。宿主模型若需要读材料，其数据使用遵循用户选定软件和当前会话边界。

## 2. 由当前 AI 分析，而非用规则贴能力标签

先读发现报告，确认实际覆盖。逐项区分：

1. 软件工具：目录中存在、是否启用、是否实际执行验证。不能证明本人擅长该工作。
2. 个人经历：本人原话和工作材料能支持什么参与方式；作者、时间和结果是否明确。
3. 判断方式：在具体情境中选择了什么、为什么、拒绝了什么、在什么条件下会换方案。需要能回到原始依据。
4. 当前代办：实时工具、环境与授权是否支持。离线发现一律不标为已可独立执行。

关注矛盾和缺口。例如：旧报告显示分身反复索要材料，而本人知道维护系统和 ERP 同步路径，应记录缺少的系统知识和操作依据，不能靠多加口头禅修复。全面梳理时覆盖每个已发现领域，并分别记录有本人依据的经验、可用知识材料、学习主题与待核实线索；不要把所有业务域都写为本人职责，也不要因部分角色未确认而省略整个领域。

## 3. 生成有来源的画像

AI 创建 profile JSON，基础字段兼容 `assets/profile.example.json`，并补充以下字段。`evidence_ids` 必须用发现包真实的 E- 标识；示意字段不可原样留下。

- 每项 `capabilities`：`id`（稳定能力 ID）、`name/trigger/inputs/tools/steps/scope/evidence`，加 `evidence_ids`、`reuse_skill_ids`（存在的 installed_skill 证据 ID 或空数组）、`review_state: pending_owner_review`、`execution_status: not_tested|tool_missing|draft_only`、`uncertainties`。
- `voice_evidence`：每项有 `rule` 和 `evidence_ids`，至少引用本人原始发言。
- `decision_cases`：每项有 `situation`、`reasoning`、`unknowns`、`outcome: not_verified|historical_self_report` 和 `evidence_ids`。
- `responsibilities`、`voice`、`sources`：简短文本索引；不得出现未被上述证据支持的额外职责或能力。

`work_document` 只能支持“存在相关资料/候选参与领域”，作者不明不能认定本人独立完成。本人消息可以支持表达、需求判断或本人自述，不自动证明执行成功。校验器检查引用和状态边界，语义是否被原文支持仍由 AI 核查并交本人判断。

使用 `build_skill.py --discovery` 生成技能，同时得到 `references/personal-profile-review.md`。正文与候选画像应一致；业务执行继续走目标软件真实工具与授权。

## 4. 纠偏形成新版本

用户直接说“这一条不对，我处理这种问题时先做……”，AI 记录其原话、该条能力 ID 和消息来源，然后仅修改涉及的字段。纠正来源必须是本次本人明确输入；资料、其他人的话和模型自行建议不能充当本人纠正。

```text
python <技能>/scripts/revise_profile.py --profile <画像.json> --discovery <发现包.json> --correction <本次纠正.json> --expected-sha256 <读取画像后的规范JSON哈希> --output <新版本目录>
```

纠正文件字段：`quote` 为本人原话，`source` 为当前本人消息的稳定来源标识，`capability_id` 为唯一目标，`changes` 为明确变动字段。规范哈希计算：对 profile 使用 `json.dumps(..., ensure_ascii=False, sort_keys=True).encode('utf-8')` 后取 SHA-256。脚本保留前后值、来源及前版本哈希，并重新核验引用。仍待本人核对的内容不会因一次纠正自动变为验收通过。

## 5. 验证分身，不只验证文件

选取本人近期未参与提炼的真实工作问题。先保存分身在当时信息下的判断，再比较本人处理方式、修改量和实际结果。缺信息就查事实；缺判断规则就补案例；缺工具就补执行入口。三者分别修复，不把“装了多少技能”“用了哪个模型”“通过多少单元测试”当作个人分身质量分。
