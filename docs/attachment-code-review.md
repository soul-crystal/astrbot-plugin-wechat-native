# 微信聊天附件管理与发送 · 代码评审与修复清单

2026-12-20 · [Issue #42](https://github.com/neozhu/astrbot-plugin-wechat-native/issues/42) · [功能规格](SPEC-wechat-attachments.md) · [前期评审](attachment-review.md)

## 修复进展

R1–R16 已修复。下方勾选项表示已通过本地模拟或浏览器验证。评审原文和基线数据保留，代码行号对应修复前的版本。

- 全量测试 1531 项通过，总覆盖率 94.59%。Ruff 静态检查、Python 编译和面板 JavaScript 语法检查均通过。
- 附件、工具契约、权限和面板专项测试共 145 项通过。发送测试区分了上传后复核失败与提交后响应丢失，后者只查询原幂等键。
- 关闭自动识别可避免为附件生成元数据时调用模型。引用可读 PDF 仍沿用已有正文提取流程，正文会进入当前对话上下文。
- 真实微信收发、收件端文件完整性和 Docker 卷重启恢复仍待单独验收。

## 原始评审

**评审结论**　当前未提交代码的主体架构、`library.sqlite3` 表结构、CAS 内容寻址落盘与权限分层基本符合 [SPEC-wechat-attachments.md](SPEC-wechat-attachments.md)，但存在 5 项 P1 阻塞级问题、6 项 P2 中等规格偏差与边界隐患、5 项 P3 轻微规范一致性问题，以及若干第 9 节自动化验收测试缺口。建议按优先级修复并补齐测试后再提交。

**当前基线验证**（在未提交工作区执行）：

- `.venv/Scripts/python.exe -m pytest tests/test_attachments.py tests/test_tool_contract.py tests/test_tool_policy.py -q`：86 passed
- `.venv/Scripts/python.exe -m pytest tests/test_connection_ui.py -k attachment -q`：2 passed
- `ruff check`（涉及的新增与修改 Python 文件）：passed

> 注：本次评审时环境未安装 `mattpocock-skills:code-review` 技能且 `codebase-memory-mcp` 不可用，已按 [AGENTS.md](../AGENTS.md) 回退规则直接基于源码与测试完成静态与模拟验证。

## 一、P1 阻塞级修复（提交前必须解决）

### R1 · P1　面板授权选择器未打开 `NativeClient`（运行时必现失败）

定位：[attachment_panel.py](../attachment_panel.py#L107-L121)、[native_client.py](../native_client.py#L1042-L1043)（参考 [group_panel.py](../group_panel.py#L98)）· 对应规格：[§6.1](SPEC-wechat-attachments.md#L320-L330)、[§7.1](SPEC-wechat-attachments.md#L345-L353)

**问题**　`targets()` 实例化 `NativeClient(...)` 后未调用 `await client.open()` 也未使用 `async with`。请求时 `self.closed` 为 `True`，必然抛出 `NativeAPIError(0)`，面板「查找群聊 / 查找好友」完全不可用。此外 `cfg.load_token()` 在事件循环内同步读盘，好友分支也未校验 `username` 与过滤 `@im.chatroom`。

**修复要求**　使用 `token = await asyncio.to_thread(cfg.load_token)` 读取凭据，并通过 `async with NativeClient(cfg.api_url, cfg.account_id, token) as client:` 管理生命周期；好友分支校验 `username` 为非空字符串且不以 `@im.chatroom` 结尾；确认微信离线时返回明确的降级错误提示。

- [x] 面板 `action="targets"` 可正常拉取群聊与好友列表，且不泄露或纳入 `@im.chatroom`。
- [x] 微信离线或 Native 不可达时返回清晰错误提示，前端保留已保存 ID 并允许手动输入。

### R2 · P1　群聊 `group_reply_mode == "probability"` 缺失唤醒态检查

定位：[attachment_tools.py](../attachment_tools.py#L42-L59)、[tool_policy.py](../tool_policy.py#L121-L123)、[tests/test_attachments.py](../tests/test_attachments.py#L332-L354)（参考 [article_tools.py](../article_tools.py#L36-L40)）· 对应规格：[§5.3](SPEC-wechat-attachments.md#L292-L310)、[§9](SPEC-wechat-attachments.md#L394)

**问题**　`tool_support.context(event, send=True)` 只检查 `disabled`、`allowed_groups` 和 `mention`，未检查 `probability` 模式的唤醒态；`attachment_tools.allowed()` 也未补充 `event.is_wake or has_real_mention(raw)` 校验。现有 `test_group_tool_gate` 先以 `mode="all"` 创建事件（已置 `is_wake=True`）再切配置为 `probability`，掩盖了未唤醒放行的缺陷。

**修复要求**　在 `attachment_tools.allowed(ctx, name)` 中，当会话为群聊（`@chatroom`）且 `cfg.group_reply_mode == "probability"` 时，要求 `ctx.event.is_wake or has_real_mention(ctx.event.message_obj.raw_message)`。更新 `test_group_tool_gate` 分别构造未唤醒、已唤醒及真实 `@` 事件验证。

- [x] `probability` 模式下 `is_wake=False` 且无真实 `@` 时，附件工具被隐藏且直接调用返回 `permission_denied`。
- [x] `probability` 模式下 `is_wake=True` 或真实 `@` 时，仅开放检索与发送工具，写工具仍拒绝。

### R3 · P1　附件发送的异常分类、消息状态与 `stop_event()` 副作用

定位：[attachment_tools.py](../attachment_tools.py#L168-L212)、[adapter.py](../adapter.py#L1813-L1819)、[adapter.py](../adapter.py#L1981-L1995)、[adapter.py](../adapter.py#L2019-L2051) · 对应规格：[§1](SPEC-wechat-attachments.md#L29-L30)、[§5.3](SPEC-wechat-attachments.md#L305-L310)

**问题**　存在三处联动副作用：

1. `before_file()` 调用 `check()` → `authorize()`，权限或状态变化时抛出 `ToolError("permission_denied")`。但 `adapter.py` 仅将 `ValueError` 和 4xx `NativeAPIError` 归为 `"failed"`，`ToolError` 会落入 `"needs_review"`，即便 `POST /sends` 从未提交，也会把 `sends`、`messages` 和 `action_intents` 误标为 `needs_review`。
2. 提交前复核失败时，`_send_chain` 将 `message_id` 标记为 `"failed"`（未像贴纸在 [adapter.py](../adapter.py#L2037-L2041) 那样保留 `"queued"`），阻断模型随后向用户解释“文件已更新/撤销，请重新确认”。
3. 发送成功后调用 `ctx.event.stop_event()` 会吞掉模型本轮配套的文字回答，与“给出排查步骤并发送手册原件”等场景冲突（对比 [music_tools.py](../music_tools.py#L161-L168)）。

**修复要求**　将 `before_file` 内的提交前拒绝统一转为 `ValueError`（或显式按提交前 `"failed"` 分类，绝不落入 `"needs_review"`）；当 `library_file` 在提交前确认失败时保留 `message_status == "queued"` 以允许文字说明；移除发送成功后的 `ctx.event.stop_event()`（单条消息最多发送 1 份仍由 `action_intents` 的 `claim()` 保证）。

- [x] `POST /uploads` 期间授权被撤销、停用、删除、替换或来源变更时，`POST /sends` 未提交且状态为 `failed`（非 `needs_review`），后续文字解释可正常发送。
- [x] 发送成功后，`action_intents` 为 `accepted`，模型本轮文字回答仍可正常发出，且同消息并发二次发送仍被拦下。

### R4 · P1　面板下载失败返回 HTTP 200 JSON

定位：[attachment_panel.py](../attachment_panel.py#L219-L237)、[views/connection/attachments.js](../views/connection/attachments.js#L188-L191) · 对应规格：[§7.1](SPEC-wechat-attachments.md#L353)、[§9](SPEC-wechat-attachments.md#L397)

**问题**　`endpoint()` 兜底 `except Exception:` 返回 `json_response(..., headers=HEADERS)` 时未传 `status_code`（默认 `200`）。当 `kind == "download"` 遇到附件不存在、原件缺失或 SHA-256 损坏时，浏览器会收到 HTTP 200 的 JSON 错误体，`bridge.download` 不会进入 `catch`，反而会把 `{"reason":"..."}` 当作文件保存。

**修复要求**　对 `download` 的已知查找/完整性错误抛出带 `404`/`409` 的 `LoginError`，并在 `download` 兜底分支返回非 2xx 状态码（如 `status_code=400`），保留 `Cache-Control: no-store` 与 `X-Content-Type-Options: nosniff`。

- [x] 下载不存在的附件或损坏/缺失的 blob 时返回非 2xx 状态码与错误 JSON，前端显示失败提示。

### R5 · P1　`StateStore.pending_actions()` 未排除 `attachment_*` 动作

定位：[state.py](../state.py#L644-L655)、[wechat_actions.py](../wechat_actions.py#L252-L267) · 对应规格：[§5.1](SPEC-wechat-attachments.md#L266)、[§6.1](SPEC-wechat-attachments.md#L322)

**问题**　`pending_actions()` 的 `NOT IN` 列表未排除 `attachment_send`、`attachment_save`、`attachment_update`、`attachment_delete`。重启后 `wechat_actions.recover()` 会把停留在 `needs_review` 的附件意图交给 `inspect()`，尝试使用 `admin_client` 恢复，违背“附件功能不依赖 `admin_token_file`”与操作边界。

**修复要求**　在 `StateStore.pending_actions()` 的排除列表中添加 `'attachment_send'`、`'attachment_save'`、`'attachment_update'`、`'attachment_delete'`。

- [x] `state.pending_actions(account)` 不返回任何 `attachment_*` 记录，适配器启动恢复不会用 `admin_client` 处理附件意图。

## 二、P2 中等规格偏差与边界缺陷

### R6 · P2　群聊冷却 `recent_action` 未过滤 `status`

定位：[attachment_tools.py](../attachment_tools.py#L184-L190)、[state.py](../state.py#L618-L625) · 对应规格：[§5.3](SPEC-wechat-attachments.md#L295-L308)

**问题**　`recent_action()` 返回最新记录且不过滤 `status`，导致一次提前失败（`status='failed'`）的发送也会触发 300 秒群聊冷却。

**修复要求**　为 `recent_action()` 增加可选 `statuses` 过滤参数，附件群聊冷却仅计算 `status IN ('accepted', 'needs_review', 'pending')`。

- [x] 失败发送不触发后续群聊冷却；`accepted` 或 `needs_review` 在冷却窗口内拦截同群同附件重发。

### R7 · P2　引用扫描 / 加密 / 超大 PDF 降级丢失文件名且未校验 `attachment_max_mb`

定位：[adapter.py](../adapter.py#L981-L991) · 对应规格：[§6.2](SPEC-wechat-attachments.md#L336)

**问题**　降级分支直接将 `pdf_name` 覆盖为固定字符串 `"暂无法提取文字，可尝试保存原件"`，丢失了真实文件名；且遇到 `error.reason == "too_large"` 时未校核文件大小是否在 `attachment_max_mb` 范围内。

**修复要求**　优先保留 `pdf_name` 或清洗后的 `raw["quote"]["embeddedText"]`，格式化为 `<filename>（暂无法提取文字，可按原件保存）`；对 `too_large` 仅在已知文件大小不超过 `attachment_max_mb * 1 MiB`（或确属文本提取阈值限制）时降级放行。

- [x] 引用扫描版/加密 PDF 时事件保留原文件名并提示可按原件保存；超 `attachment_max_mb` 的 PDF 仍按超限拒绝。

### R8 · P2　16 KiB UTF-8 检索预算未按 §5.2 分级裁剪

定位：[attachment_tools.py](../attachment_tools.py#L78-L93) · 对应规格：[§5.2](SPEC-wechat-attachments.md#L283-L290)

**问题**　超限时直接执行 `dirs.pop()`，既不先缩短 `directories[].description`，也会在无关键词浏览大库时先把用于导航的目录列表全部弹空。

**修复要求**　按完整 UTF-8 JSON 字节数实施分级裁剪：先缩短 `directories[].description`，关键词检索时再省略无命中或多余目录；仍超限时从尾部截断 `items` 并置 `truncated: true` 与 `next_offset`。

- [x] 大量中文目录与长描述下完整 UTF-8 JSON ≤ 16 KiB；关键词检索优先保留命中 `items`，无关键词浏览优先保留精简目录地图。

### R9 · P2　`wechat_save_attachment` 空 `dir_id` 崩溃与近期文件上传占位（74/131）漏判

定位：[attachment_tools.py](../attachment_tools.py#L129-L144)、[attachment_tools.py](../attachment_tools.py#L278) · 对应规格：[§5.3](SPEC-wechat-attachments.md#L312)

**问题**　`v.get("dir_id", "inbox")` 在模型显式传 `dir_id=""` 时返回空串，导致 `describe()` 内 `next(...)` 抛 `StopIteration`；`original()` 近期文件兜底仅筛选 `appMessageType == 6`，若大文件仍处于上传占位状态（`74`/`131`）未引用，无法返回 `"upload_pending"` 提示，且 `0 <= now - stamp <= 300` 未容忍轻微时钟偏移（对比 [adapter.py](../adapter.py#L484) 的 `-60`）。

**修复要求**　将 `dir_id` 规范化为 `v.get("dir_id") or "inbox"` 并校验目录存在（不存在返回 `invalid_request`）；在 `original()` 近期文件回退中校验响应页归属、容忍 `-60 <= now - stamp <= 300` 的时钟偏移，并检测近期本人 `type==49, appMessageType in (74, 131)` 返回 `upload_pending`。

- [x] 显式传 `dir_id=""` 时正常落入 `inbox`；传入不存在目录返回 `invalid_request`；近期文件处于上传中（74/131）返回等待上传提示。

### R10 · P2　去重入库直接 `os.replace(p, dest)` 覆盖已有 blob

定位：[attachment_store.py](../attachment_store.py#L430-L433) · 对应规格：[§3.3](SPEC-wechat-attachments.md#L114-L115)

**问题**　同 `sha256` 去重入库时 `dest` 已存在，仍执行 `os.replace(p, dest)`。若并发下载/发送已打开该文件句柄（尤其在 Windows 上），可能抛出 `PermissionError`，也会无意义刷新 `mtime`。

**修复要求**　提交前检查若 `dest.exists()` 且字节大小一致，则直接 `p.unlink(missing_ok=True)` 并移除 `_pending[p]`；否则再执行 `os.replace(p, dest)`。

- [x] 同内容重复上传或并发入库不覆盖已有 blob，不破坏并发读取句柄。

### R11 · P2　面板前端上传/替换校验与切机器人清理细节偏差

定位：[views/connection/attachments.js](../views/connection/attachments.js#L263-L286) · 对应规格：[§4.2](SPEC-wechat-attachments.md#L151)、[§7.2](SPEC-wechat-attachments.md#L358-L361)

**问题**　存在三处细节偏差：

1. 替换弹窗中 `version_note`（第 278 行）未传 `max=60`，使用了 `field()` 默认的 `120`，与后端限制 `<= 60` 不一致。
2. 切换机器人后迟到上传响应（第 268–271 行）调用 `call("discard", ...)`，但 `call()` 首行 `if (!valid()) return;` 会直接短路，导致旧机器人的暂存文件未被释放。
3. 上传/替换选择文件（第 263 行）仅拦截 `f.size > data.stats.max`，未预检剩余配额（`quota - used - reserved`）和高危后缀。

**修复要求**　替换弹窗 `version_note` 显式传 `max=60`；迟到响应分支直接调用 `bridge.apiPost(endpoint, {bot_id, action: "discard", upload_id: res.upload_id})` 绕过 `valid()` 短路；`pick()` 中补齐剩余配额与高危后缀前端预检（后端仍保持权威复核）。

- [x] 替换弹窗 `version_note` 最大长度为 60。
- [x] 切换机器人后迟到上传会实际发出针对原 `bot_id` 的 `discard` 请求。
- [x] 前端选择超配额或高危后缀文件时立即清空旧候选并阻止上传请求发出。

## 三、P3 轻微规范一致性与体验优化

- **R12 · `instance.json` 补齐字段**（[attachment_store.py](../attachment_store.py#L203-L205)）：按 [§3.2](SPEC-wechat-attachments.md#L103) 补齐 `account_id` 和 `library_id`。
- **R13 · Office XML 与模型 JSON 解析鲁棒性**（[attachment_panel.py](../attachment_panel.py#L47)、[attachment_panel.py](../attachment_panel.py#L89)）：将 `b"<!"` 收窄为大小写不敏感的 `b"<!doctype"` / `b"<!entity"`，避免误拒合法 XML 注释与 `CDATA`；`describe()` 中剥离可选的 ```` ```json ... ``` ```` 围栏后再执行 `json.loads`。
- **R14 · `dir_update` 拒绝静默新建目录**（[attachment_panel.py](../attachment_panel.py#L174-L177)、[attachment_store.py](../attachment_store.py#L332-L338)）：更新不存在的 `dir_id` 时返回错误，而不是用 `ON CONFLICT(id) DO UPDATE` 静默创建自定义 ID 目录。
- **R15 · 工具 docstring 与保存回执摘要**（[main.py](../main.py#L428)、[main.py](../main.py#L475-L478)、[attachment_tools.py](../attachment_tools.py#L305-L310)）：清理跨工具复制残留的参数说明；`wechat_save_attachment` 返回摘要补齐 `dir_id`、`version_note` 与 `when_to_send`。
- **R16 · 黑名单同步与异常提示文案**（[attachment_store.py](../attachment_store.py#L82-L85)、[views/connection/attachments.js](../views/connection/attachments.js#L96)、[views/connection/attachments.js](../views/connection/attachments.js#L222-L223)）：在 [§6.2](SPEC-wechat-attachments.md#L339) 同步补充代码已拦截的 `py`/`jar`/`cpl`/`chm`；提示条按 `missing` 和 `orphans` 分别显示文案与清理按钮；`<details>` 统计区补充「来源方式」。

## 四、自动化验收测试补齐清单（对照 SPEC 第 9 节）

### 后端单测与集成测试（[tests/test_attachments.py](../tests/test_attachments.py)）

- [x] `probability` 群回复模式：`is_wake=False`（拒绝）、`is_wake=True`（放行）、真实 `@`（放行）。
- [x] 面板 `action="targets"`：群聊/好友拉取、过滤 `@im.chatroom` 与离线降级。
- [x] 面板 `download`：不存在、缺失或损坏 blob 时返回非 2xx 状态码。
- [x] `StateStore.pending_actions()` 排除 `attachment_*` 动作。
- [x] 群聊冷却 `attachment_group_cooldown_seconds`（失败不触发，`accepted`/`needs_review` 触发）。
- [x] 提交响应丢失：仅查原幂等键并保留 `needs_review`，不产生第二次 `POST /sends`。
- [x] `FILE_UPLOAD_NOTICE_APP_TYPES (74, 131)`：引用与近期文件回退均提示等待上传。
- [x] `capabilities` 不足或超限时拒绝发送与保存。
- [x] `preview()` 覆盖 `PDF`/`TXT`/`MD`/`CSV`/`DOCX`/`PPTX`/`XLSX`/`ZIP` 抽样，以及 ZIP 炸弹、XXE 与损坏包拒绝。
- [x] `attachment_auto_describe=False` 时面板上传、聊天保存、替换三条路径元数据服务零 LLM 调用；模型超时/异常静默回退 Stage 1 及 Prompt 注入隔离。
- [x] 单独验证引用 PDF 时既有 `extract_pdf_text` 路径边界（是否仍向主对话模型注入正文）。
- [x] `event.py` 非 PDF 文件引用名透传（保留 `[文件] <文件名>`）。
- [x] 存储只读、`library_id` 不匹配与 10 分钟孤立 blob GC 宽限期。

### Playwright 浏览器测试（[tests/test_connection_ui.py](../tests/test_connection_ui.py)）

- [x] U2：展示文件名扩展名只读，不允许改成危险后缀。
- [x] U3 / U4：上传与替换共用大小/配额/后缀校验；非法重选清空旧候选并禁用提交。
- [x] U6：自动识别默认关闭；已调用模型草稿后取消勾选给出诚实提示。
- [x] U8：别名限制 8 项 × 30 字，并保留用户主动清空结果。
- [x] 窄屏从详情返回列表后保留原筛选位置。

## 五、建议修复顺序与验证命令

建议顺序：**P1（R1–R5） → P2（R6–R11） → P3（R12–R16） → 第四节验收测试**。

修复完成后运行：

```powershell
.venv\Scripts\python.exe -m pytest tests/test_attachments.py tests/test_tool_contract.py tests/test_tool_policy.py tests/test_connection_ui.py -q
.venv\Scripts\python.exe -m ruff check .
```

> 自动化测试仅覆盖模拟 Native 与固定 AstrBot SDK；真实账号投递、收件端文件完整性与 Docker 重启卷恢复仍需按 [SPEC 第 9 节](SPEC-wechat-attachments.md#L399-L402) 单独验收并记录。
