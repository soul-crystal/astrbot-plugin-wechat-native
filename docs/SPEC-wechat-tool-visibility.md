# 微信工具可见性与上下文成本优化

**状态：P0（方案 B）与 P1（描述精简）已完成实施与模拟验收，P2 尚未实施；在线模型与实机验收待执行。** 实施与验收记录见 [verification-wechat-tool-visibility.md](verification-wechat-tool-visibility.md)。本文包含基于源码与锁定版 AstrBot SDK 的静态核查及字节对比，但尚无在线模型实测 Token 数据，后续阶段可独立决定是否推进。

## 1. 用户体验与目标

用户仍可用日常语言操作微信，无需命令、固定关键词或额外一轮意图识别。例如在同一有效会话里，“今天他过生日，帮我表示一下”和“发个生日表情包”应得到相同的候选工具集合。是否调用、调用哪个工具仍由模型决定。

目标是在保留合法调用路径和任务成功率的前提下，减少每次请求的上下文占用及完成一次用户任务所需的累计输入 Token。优先隐藏当前会话明确不可用的工具。P0 除上下文节省外，还具备独立的隔离与正确性收益：消除非微信平台工具泄露、修复按名称删除导致的跨插件冲突，以及消除非微信请求的误报日志噪声。无权限时，模型可能不再收到工具返回的拒绝原因，回复措辞可能变化。不得把工具不可见解释为操作已成功。

第一阶段保持工具名称、参数、描述和返回值不变。各阶段均保留执行授权、消息收发、确认流程和配置，不裁剪用户对话历史、引用或附件，不新增 MCP、子代理、关键词路由、生产日志或持久化数据。

## 2. 当前实现与 AstrBot 权限机制约束

### 2.1 实施前基线（36dae28）

[main.py](../main.py) 实际声明了 **38 个** `@filter.llm_tool` 工具（对应 [test_tool_contract.py](../tests/test_tool_contract.py) 的契约集合）和 **15 个** `@filter.command` 命令；共有 **11 个** `@filter.on_llm_request` 钩子，其中 **10 个**用于工具可见性筛选（覆盖 28 个工具，剩余 10 个尚未纳入请求级过滤），`attach_pdf_text` 独立负责 PDF 文本注入。名片和音乐钩子还会直接处理部分明确请求。

经源码核查，现有工具钩子存在两类待修问题：

1. **按名称删除无法保证归属隔离**：[tool_support.py](../tool_support.py) 的 `hide_tools` 仅按 `tool.name` 过滤列表；10 个已有钩子中 9 个在隐藏路径直接传名称集合删除（连 `scope_contact_card_tools` 也只在直发分支检查 `handler_module_path == __name__`），只有 `scope_music_cards` 按具体工具对象过滤。遇到其他插件注册同名工具时，仅按名称删除会误删外部工具。
2. **非微信事件触发 `logger.warning` 噪声**：`tool_support.context()` 在收到非 `WeChatNativeEvent` 时会记录 `logger.warning`。目前 `scope_group_management_tools`（在循环内逐工具调用）与 `scope_music_cards` 未在调用 `context()` 前用 `is_native_event(event)` 短路，导致每次非微信平台 LLM 请求都会输出多条多余警告日志。

### 2.2 AstrBot 权限机制边界（按锁定版 v4.30.0 及最新 v4.30.5 核实）

经核对当前锁定依赖（[requirements-dev.txt](../requirements-dev.txt) 中的 AstrBot v4.30.0）及最新 `AstrBotDevs/AstrBot` v4.30.5 源码：

- **`@filter.command` 支持 `@filter.permission_type`**：命令处理器通过 `@filter.permission_type(filter.PermissionType.ADMIN)` 限制仅 AstrBot 管理员触发，应继续用于本插件的管理/运维命令。
- **`@filter.llm_tool` 权限注册能力目前尚未实现**：截至 `v4.30.5`，`register_llm_tool` 尚未实现 `permission_type` 解析（仍只读取 `registering_agent`），传入 `permission_type=...` 会被**静默忽略**；上游 Issue [AstrBotDevs/AstrBot#8947](https://github.com/AstrBotDevs/AstrBot/issues/8947) 仍处于 open 未合入状态。在 AstrBot 正式实现并升级锁定版本前，不得按装饰器权限注册的方式编写或规划 LLM 工具权限；即便未来上游实现，也只能表达 AstrBot 管理员身份，仍不能替代本插件的 `wechat_action_admins` 白名单、会话边界与请求前隐藏。
- **禁止把 `@filter.permission_type` 叠在 `@filter.llm_tool` 上**：`register_permission_type` 注册的是 `EventType.AdapterMessageEvent` 过滤器。若写在 `@filter.llm_tool` 下方，会把工具方法误注册成无命令匹配的全局消息处理器，拦截普通用户的正常对话；若写在上方，AstrBot 的 `filter_tools` 与 `call_local_llm_tool` 均不会检查 LLM 工具上的 `event_filters`。
- **WebUI 工具权限面板无法替代插件鉴权与隐藏**：v4.30.5 的 `FuncToolManager`（`_PermissionGuardedTool`）所有插件工具默认权限为 `"member"`，只能在 WebUI 手动配置，且仅在**模型调用工具后**拒绝执行，**不会在请求前隐藏工具定义**，也无法表达 `wechat_action_admins` 白名单和群/私聊会话隔离。

因此：**管理员命令继续使用 `@filter.permission_type(filter.PermissionType.ADMIN)`；所有 `@filter.llm_tool` 工具均不得使用 `permission_type` 参数或装饰器，仍由 `on_llm_request` 请求级过滤控制可见性，并由工具执行入口进行强制鉴权。**

## 3. 权限清单与拟补齐的 10 个工具

### 3.1 `@filter.command` 命令权限清单（15 个）

仓库当前没有 `wechat_status` 命令（现有状态命令为 `通知状态` 与 `好友订阅状态`）。后续若新增全局状态查询或运维管理命令（如 `wechat_status`），必须同样加上 `@filter.permission_type(filter.PermissionType.ADMIN)`。

| 类别 | 命令与方法（[main.py](../main.py)） | 权限配置与说明 |
| --- | --- | --- |
| **管理/运维命令（9 个，均已加 ADMIN）** | `表情包同步` (`sticker_library`)、`群邀请二维码` (`group_invite_qr`)、`绑定通知`/`bind_alert` (`bind_alert`)、`解绑通知`/`unbind_alert` (`unbind_alert`)、`通知状态`/`alert_status` (`alert_status`)、`测试通知`/`test_alert` (`test_alert`)、`订阅好友`/`friend_subscribe` (`friend_subscribe`)、`取消订阅好友`/`friend_unsubscribe` (`friend_unsubscribe`)、`好友订阅状态`/`friend_status` (`friend_status`) | 全部已装饰 `@filter.permission_type(filter.PermissionType.ADMIN)`。其中 `group_invite_qr` 在执行入口还额外校验当前群与 `wechat_action_admins` 名单；其余绑定/同步命令在私聊检查管理员边界 |
| **群成员交互命令（6 个，不加 ADMIN）** | `读取附件` (`read_attachment`)、`读取图片` (`read_image`)、`读取语音` (`read_voice`)、`读取文档`/`读取PDF` (`read_document`)、`谁最能聊` (`rank_group`)、`总结群聊`/`群聊摘要` (`summarize_group`) | 面向允许交互的群成员开放，均要求在当前微信群内真正 @ 机器人触发，不加 `ADMIN` 限制 |

### 3.2 `@filter.llm_tool` 全量工具权限归类（38 个）

本插件严格区分 **AstrBot 管理员**（`event.is_admin()`）与 **微信操作管理员名单**（`wechat_action_admins`），两者在配置上可以不重合。因 AstrBot 尚未实现 LLM 工具的权限注册（详见第 2.2 节），以下全部 38 个工具均不写 `permission_type`，而是由 `on_llm_request` 与执行入口共同保障权限与可见性（下表省略 `wechat_` 前缀）：

| 权限级别 | 数量 | 工具列表 | 附加前提与实现位置 |
| --- | --- | --- | --- |
| **AstrBot 管理员私聊** | 17 | 好友与标签（9）：`search_contact`、`list_contacts`、`get_contact_details`、`list_contact_labels`、`manage_contact_label`、`set_contact_labels`、`send_friend_request`、`list_friend_requests`、`accept_friend_request`<br>名片加好友（1）：`add_friend_from_card`<br>搜群（1）：`search_groups`<br>个人资料（2）：`get_own_profile`、`update_own_profile`<br>收藏笔记（2）：`save_favorite_note`、`get_favorite_note`<br>朋友圈（2）：`publish_moment`、`delete_moment` | 须 `event.is_admin() is True` 且为私聊（排除 `@im.chatroom`），并受各自功能开关、`admin_client`（写操作）及 Native 版本门槛约束；`publish_moment` 另支持 `moments_cron_job_ids` 授权的管理员私聊定时任务（见 [moments.py](../moments.py)、[profile_tools.py](../profile_tools.py)、[favorite_notes.py](../favorite_notes.py)、[friend_requests.py](../friend_requests.py)） |
| **微信操作管理员名单**（`wechat_action_admins`） | 6 | 私聊与群聊（1）：`recall_own_message`<br>仅群聊（5）：`rename_group`、`set_group_remark`、`save_group_to_contacts`、`publish_group_announcement`、`clear_group_announcement` | 保持与 AstrBot 管理员身份独立，仅校验 `ctx.sender in wechat_action_admins` 与 `enable_wechat_actions`；5 个群写操作还需 `admin_client`（见 [wechat_actions.py](../wechat_actions.py)） |
| **条件 AstrBot 管理员** | 1 | `send_contact_card` | `contact_id="self"` 对普通允许会话开放；传他人 `wxid_`/`gh_` 时在执行入口校验 `event.is_admin() is True`（见 [contact_card_tools.py](../contact_card_tools.py)） |
| **普通允许会话可用** | 14 | 历史（4）：`search_messages`、`get_recent_messages`、`list_group_members`（群）、`get_group_info`（群）<br>文章（1）：`read_article`<br>表情（2）：`find_stickers`、`send_sticker`<br>群交互（3）：`mention_member`、`start_group_note`（真 @）、`group_note_stats`（真 @）<br>其他（4）：`send_pat`、`read_contact_card`、`send_music_card`、`set_my_group_nickname`（群，免 `wechat_action_admins` 例外） | 受私聊/群白名单、群回复模式、真实 @ 及各自功能开关约束（见 [history_tools.py](../history_tools.py)、[article_tools.py](../article_tools.py)、[sticker_tools.py](../sticker_tools.py)、[mention_tools.py](../mention_tools.py)、[group_note_tools.py](../group_note_tools.py)、[music_tools.py](../music_tools.py)） |

### 3.3 P0 拟补齐请求级过滤的 10 个工具

下表省略工具名的 `wechat_` 前缀。每行均要求通过现有可信事件校验，附加条件按执行入口确定。可见只代表可供模型选择，参数、目标、凭据和操作状态仍由执行入口检查。

| 工具 | 可见条件 | 执行依据 |
| --- | --- | --- |
| `search_messages`、`get_recent_messages` | 当前会话允许历史读取 | [history_tools.py](../history_tools.py) 的 `run_read` |
| `list_group_members`、`get_group_info` | 允许历史读取且为群聊 | 同上，`group=True` |
| `mention_member` | 允许在当前群发送，独立于历史读取开关 | [mention_tools.py](../mention_tools.py) |
| `find_stickers`、`send_sticker` | 表情功能开启且事件归属有效。仅发送工具保留已有操作的恢复条件 | [sticker_tools.py](../sticker_tools.py) |
| `recall_own_message` | 写操作开启且发送者在 `wechat_action_admins` 中，支持私聊和群聊 | [wechat_actions.py](../wechat_actions.py) 的 `recall` |
| `rename_group` | 允许群写操作且发送者在 `wechat_action_admins` 中 | 同上，`change_group` |
| `set_my_group_nickname` | 允许群写操作，沿用现有免管理员名单检查的例外 | 同上，`change_group` |

### 3.4 工具命名稳定性与新增规范

- **现有 38 个工具保持名称不变**：不因风格微调（例如 `wechat_group_note_stats` 缺少动词、`wechat_find_stickers` 与 `search_*` 动词差异）重命名存量工具。原因包括：AstrBot WebUI 单工具停用、`tool_permissions` 及用户人设提示词均按 `tool.name` 索引；[favorite_notes.py](../favorite_notes.py) 与 [profile_tools.py](../profile_tools.py) 已将工具名持久化进 SQLite `action_intents.action`（前者用于取回归属校验）；[tool_support.py](../tool_support.py) 的 `next_action`、工具描述互引及 [工具契约测试](../tests/test_tool_contract.py) 均绑定现名；且缩短名称仅能节省极少 Token。对于 `wechat_search_contact` 与 `wechat_list_contacts` 等易混工具，优先在 P1 通过描述首句区分“远程精确查微信号 vs 本地通讯录检索”，不通过改名处理。
- **后续新增工具命名约定**：
  - 统一采用 `wechat_<verb>_<object>` 动宾结构，保留 `own_`、`my_` 等权限与范围限定词，避免纯名词形式；
  - 固定动词分工：`list_`（分页枚举）、`search_`（关键词检索）、`get_`（读取状态/资料）、`read_`（解析外部富内容/卡片）、`send_`（向当前会话外发）、`set_`/`update_`（修改状态）、`delete_`/`clear_`/`recall_`（删除或撤回）；
  - 工具名与 SQLite 持久化 `action` 键解耦（参考 [moments.py](../moments.py) 分离 `POST_MOMENT` 与 `PUBLISH_MOMENT_TOOL` 的做法），避免持久化数据锁死工具名。

## 4. 请求处理约束

1. **工具归属与对象级过滤**：从当前请求已有的工具集合开始，只移除确定属于本插件且不适用的工具（以工具对象身份及 `handler_module_path == __name__` 等绑定信息判定归属，同时兼容单测未绑定对象与插件重载后类代际识别，禁止仅按工具名删除）。保留其他插件的同名工具、对象和相对顺序；`hide_tools` 须改为按工具对象或明确归属过滤。不得补回上游已移除的工具、激活已停用工具（`tool.active is False` 统一保留为不可用/移除，不予激活）或修改共享注册表。空集合沿用 AstrBot 现有表示（`None`）。
2. **非微信事件短路与零 warning 日志**：先确认工具归属，并在调用 `tool_support.context()` 前显式使用 `is_native_event(event)` 短路，**禁止非微信事件进入 `context()` 产生 `logger.warning` 噪声**（覆盖群管理和音乐工具）。复用插件重载后的事件归属判定。普通非微信事件隐藏本插件全部工具。受信定时任务按 [moments.py](../moments.py) 的 `available_moment_tools` 判定，仅可保留发布朋友圈，不能删除或开放其他微信工具。
3. **准入边界（`probability` 与 `@im.chatroom`）**：沿用私聊开关、用户和群白名单、群回复模式、真实 @、会话隔离、撤回和循环冷却规则。注意 `tool_support.context()` 本身校验 `disabled`、`allowed_groups` 和 `mention`，不单独拦截 `probability`——`probability` 模式下不扩大准入依赖上游未唤醒群消息不进入 `on_llm_request`（[article_tools.py](../article_tools.py) 保留其 `is_wake or has_real_mention` 校验）。按第 3.2 节，所有管理员私聊工具均须在请求过滤和执行入口排除企微群 `@im.chatroom`，包括好友、标签与搜群。`context()` 在 `friends` 或 `account_admin` 校验时拒绝企微群，群专用工具仍只认 `@chatroom`。保留名片、文章、音乐等模块已有的企微群限制。过滤不唤醒会话，不得扫描对话关键词、引用内容或历史消息来决定工具集合。
4. **现有筛选语义、`admin_client` 与版本门槛**：保持好友、群设置、搜群、个人资料（[profile_tools.py](../profile_tools.py)）、接龙、拍一拍、收藏、文章、名片、音乐和朋友圈现有筛选语义。尤其区分 AstrBot 管理员私聊与 `wechat_action_admins`。在缺少 `admin_client` 或 `native_version` 不足时保持各模块现有口径一致，避免静默偏离：
   - `save_favorite_note` 与 `update_own_profile` 在缺少或账号不匹配 `admin_client` 时继续隐藏；
   - 名片（`CARD_TOOLS`）和音乐（`SEND_MUSIC`）在 `unsupported_version` 时继续保留工具以返回升级提示；
   - 群写工具与好友标签写工具保持现有提示路径（`rename_group` 与 `GROUP_SETTINGS_TOOLS` 口径对齐，如缺少 `admin_client` 时需在实施前确认是否统一保留提示或隐藏）。
5. **只读、异常隔离与复用**：过滤只读，不请求 Native、不发消息、不写操作记录。预期的 `ToolError` 仅影响对应工具组，保留已有例外。相同校验（如 `context()` 基础校验）可在单次请求内复用，不能跨事件缓存授权。名片和音乐直发仍由原入口执行，保持原有停事件和防重复发送行为。
6. **执行期二次鉴权**：执行时重新检查权限和消息状态。即使绕开过滤直接调用，也必须沿用原有拒绝结果、发送锁、幂等及回执处理。不得把过滤结果当作授权。

## 5. 分阶段方案

### P0 基线测量与请求级过滤

先按第 7 节测量当前版本，保留已有钩子的过滤效果。不要假设每次请求都携带全部 38 个工具。再比较以下方案：

| 方案 | 改动 | 取舍 |
| --- | --- | --- |
| 维持现状 | 不改代码 | 保留当前执行保护，模型仍可能选择不可用工具，且非微信请求持续暴露 10 个工具并产生误报日志 |
| A 补齐过滤 | 补第 3.3 节规则，保留原分散钩子结构 | 只有不触动存量钩子时改动才小；一旦同步修 9 个钩子的归属隔离、2 个钩子的非微信日志和单次请求校验复用，分散改动面反而不小于 B，且易遗漏 |
| B 统一管理 | 将纯可见性判定集中到拟新增的 `tool_policy.py`，由 `main.py` 接入；直发逻辑（名片/音乐）与 PDF 注入留在原处 | 天然支持一次请求内复用上下文校验、统一归属判定与短路日志抑制，便于核对 38 个工具全覆盖；需额外验证钩子顺序、直发与已有测试 |

**方案评估修正**：对相同输入，A 和 B 应产生完全一致的工具集合。鉴于第 4.1 与 4.2 节要求一并修复存量钩子的按名称删除问题与非微信 warning 日志，直接比较 **现状 vs B（集中可见性策略 + 保留原直发入口）** 往往比在 10 多个分散钩子里逐一补修更稳妥。

**Prompt Cache 稳定性原则**：AstrBot 的 `ToolSet.openai_schema()` 按工具名排序以保护提供商 Prompt Cache 前缀。请求级过滤应优先依据**会话级稳定条件**（平台归属、私聊/群聊、配置开关、管理员身份等在同会话多轮内恒定的条件），避免因单条消息瞬态状态频繁增减工具列表导致同会话多轮对话缓存前缀失效；第 3.3 节 10 个工具的过滤条件以会话级稳定条件为主（仅 `wechat_send_sticker` 的恢复态属于已有特例）。

### P1 精简工具描述和返回结果

根据基线分别选择定义占用大、结果占用大的工具。分两次对比，便于判断收益来源。

- **静态基线参考**：在当前锁定 SDK 生成的 OpenAI 格式下，38 个微信工具定义共约 **22,579 UTF-8 字节**，其中尚未过滤的 10 个工具占 **7,365 字节（32.6%）**，单个定义体积前 4 位中有 3 个属于未过滤集合（`wechat_publish_moment` 1,356 B、`wechat_find_stickers` 1,269 B、`wechat_mention_member` 1,206 B、`wechat_send_sticker` 1,167 B）。该数值仅用于排定 P1 审视优先级，不可替代第 7 节的模型分词实测。
- **描述（含 SDK Schema 约束警示）**：合并重复说明和示例，保留工具区别、参数含义、当前聊天范围、明确请求要求、歧义追问和禁止自动重试等行为约束。**重要限制：经核实，当前锁定版 AstrBot 的 `FuncToolManager.spec_to_func` 生成的 JSON Schema 既不输出 `required`，也不输出 `default`，且将 `int` 映射为 `number`。因此精简描述时不得误以为 Schema 已包含必填项或默认值而删除参数说明中的可选性、留空语义、整数范围和默认值。**
- **结果**：先检查聊天搜索等列表返回中的重复文本。沿用 `tool_support.encode` 的安全 JSON 契约、16 KiB 上限和截断标记。保留后续调用所需的消息 ID、选择凭据、操作状态和下一步提示。区分 Native 受理与最终送达，保留 `needs_review`、`partial` 等状态。
- 仅在已有机制能继续获取遗漏内容时评估缩小默认返回量，并计入追问或追加查询的成本。涉及字段删除、默认值变化或新接口时，另行评审兼容性。

### P2 评估 AstrBot 原生渐进加载与按需发现能力

经核实当前锁定版 AstrBot SDK（`core/agent/runners/tool_loop_agent_runner.py` 与 `core/astr_agent_runtime/main_agent/builder.py`）的运行时约束：

1. **SDK 原生已具备轻量工具模式**：`ToolLoopAgentRunner` 内置 `tool_schema_mode = "skills_like"`（首轮只下发仅含名称和描述的轻量 Schema，模型选定工具后再以 param-only Schema 重查参数）。同时注意 `main_agent/builder.py` 是在调用 `on_llm_request` **之前**根据 `req.func_tool` 非空追加 `skills_like` 提示词；若请求级过滤清空了微信工具且无其他工具，应核验该提示词残留对闲聊的影响。
2. **插件侧无法在单任务内动态加载新工具**：`on_llm_request` 仅在一次 Agent 运行前触发一次，不会在内部工具调用循环的后续轮次再次触发；`@filter.llm_tool` 处理器也没有公开接口修改 `run_context.tools`。在当前锁定 SDK 下，插件不能安全实现自定义“先发现、同任务下一轮再动态挂载”的 Tool Search（也不得依赖修改运行时私有字段绕过）。

因此 P2 调整为：仅当 P0 + P1 后低频工具定义仍占明显成本时，**先对比测试 AstrBot 原生 `tool_schema_mode = "skills_like"` 与 P0/P1 组合的实际累计输入、额外重查轮次和延迟**；若需插件级动态发现，须待上游 AstrBot SDK 提供正式的轮次级工具注册接口后再单独立项评估，否则维持 P0/P1 的工具集合。

## 6. 功能验收

使用固定版本 AstrBot SDK 和模拟事件，对比过滤前后工具名称、对象身份及归属。按下列场景断言具体集合，不能只看数量。

| 用例 | 预期 |
| --- | --- |
| 非微信事件、合法与伪造的定时任务 | 普通非微信事件和伪造任务无微信工具，**且不产生 `tool_support.context()` 的 `logger.warning` 日志**；合法任务最多保留发布朋友圈 |
| 普通私聊、管理员私聊、群成员、微信操作管理员 | 逐项满足第 3 节全量矩阵，分别覆盖 `event.is_admin()` 与 `wechat_action_admins` 不重合的情况 |
| 功能开关与管理模式关闭 | 历史、写操作、表情、好友、名片（`enable_contact_cards`）、音乐（`enable_music_cards`）、个人资料（`profile_management_mode` 的 `disabled`/`read`/`edit`）分别关闭或降级时仅对应能力消失或按约定保留提示。关闭历史不影响合法的 @ 和表情发送 |
| 群白名单、回复模式与 `@im.chatroom` | 不扩大原有准入。假 @ 不能通过 `mention`，`probability` 不额外唤醒，`disabled` 无群回复；`@im.chatroom` 排除全部管理员私聊工具及原有限制的工具，直接调用同样受限 |
| 同一上下文换措辞、跨平台连续请求、同名外部工具、停用工具、空工具集、重复过滤 | 措辞不改变可见性，请求互不污染，过滤幂等，保留外部同名工具和 `tool.active is False` 状态不被激活 |
| 重载、撤回、冷却、过滤后权限变化、表情操作结果不确定 | 保留归属与恢复规则，执行阶段拒绝失效请求，不产生新提交 |
| 名片及音乐直发、版本不支持、普通模型调用 | 保留原有结果和回退，直发最多一次，无额外回复 |
| 命令与工具权限声明契约 | 9 个管理命令均带 `PermissionType.ADMIN`、6 个群成员命令不带；38 个 `@filter.llm_tool` 均不使用无效的 `permission_type` 参数或叠加装饰器 |

实施时以 [工具契约测试](../tests/test_tool_contract.py) 为基线，补充请求级测试并运行受影响的功能测试和 Ruff。验证全部 38 个已注册工具有明确归类。仅使用合成数据，报告只保留场景编号、工具名称、测量配置及汇总指标，不记录真实消息、工具参数、原始结果或凭据。

## 7. 测量与实施决策

固定 [AstrBot SDK 版本](../requirements-dev.txt)、提供商、模型版本、采样参数、系统提示、历史、其他插件工具和模拟 Native 响应。每组使用相同输入，分别测量当前版本和候选版本。离线回放用于隔离工具定义和结果的变化，模型调用用于评估实际选用工具的效果。两类结果分开报告。

测试场景需覆盖：普通闲聊、调用其他插件、单次微信查询、长列表搜索、查找再发送表情、含糊的生日祝福、无权管理群聊、管理员低频操作，以及**同一会话多轮连续对话（用于评估 Prompt Cache 命中率与稳定性）**。每个场景预先定义允许的调用路径和成功条件，允许合理追问。每个场景建议至少重复运行 5–10 次以平滑采样波动，报告样本数及失败情况。

| 指标 | 统计口径 |
| --- | --- |
| 微信工具定义 Token | 对提供商格式的同一请求，比较包含与移除微信工具定义后的输入差值。只在离线副本上移除，保留其他插件工具 |
| 单次请求输入与峰值 | 按轮记录提供商报告的输入 Token，取任务内最大值衡量上下文峰值。缓存命中量与缓存命中率单列 |
| 工具结果上下文增量 | 对下一轮输入的离线副本，仅将对应结果正文替换为空串，保留工具调用关联和消息结构，计算差值 |
| 每个任务累计输入 | 从用户发起到最终答复或失败，累加所有模型请求的输入 Token，含发现/重查、重试及重复携带的历史。定义和结果已包含在内，不重复相加 |
| 工具选择准确率与任务成功率 | 分别计算符合预期调用路径、完成预期任务的样本占比。单列闲聊误调用、漏调用、越权执行及**无权/功能关闭时的虚假宣称成功（幻觉成功）**次数 |
| 响应时间 | 从接收请求至最终答复或结束，报告平均耗时、P95 和模型调用轮数，失败与超时单列 |

离线差值使用匹配目标模型的分词器并标注为估算。没有适配分词器时仅报告 UTF-8 字节数。缺少提供商用量时标记实测值不可用。不得把字节数、工具数量或缓存折扣换算成实际上下文节省。

按场景列出基线、候选值、绝对差和节省率。节省率为 `(基线 − 候选值) / 基线`，基线为零时只列绝对差。没有可信流量分布时不推算线上总体收益。

**分层决策条件**：

- **通用底线（P0/P1/P2 均须满足）**：第 6 节功能用例全部通过；越权执行、重复提交与**无权/功能关闭下的幻觉成功**次数均为零；未出现可归因于改动的质量、准确率或显著延迟退化。
- **P0 准入**：因其同时解决非微信平台工具泄露、跨插件名称冲突与非微信 warning 日志噪声等隔离/正确性问题，在满足通用底线、且同会话多轮 Prompt Cache 命中率无显著恶化及目标场景工具定义/累计输入呈正向下降时即可独立推进。
- **P1 / P2 准入**：属于纯上下文与成本优化。目标场景须有可复现的累计输入下降（并关注峰值、成功率、缓存命中和总耗时）；若仅首轮变短而追加调用或缓存失效抵消收益，或质量与延迟退化，暂缓推广并列明取舍。缺少模型实测时仅给出离线结论，未发现净收益时止步于 P0 或维持现状。
