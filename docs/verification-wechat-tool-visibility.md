# 微信工具可见性与上下文成本优化完成与验收记录

> 对应规格：[SPEC-wechat-tool-visibility.md](SPEC-wechat-tool-visibility.md)。
> 本文记录 **P0（方案 B：统一请求级过滤）** 与 **P1（高占比工具描述精简）** 的实现内容、静态体积对比与模拟验收结果。**P2 尚未实施**，在线模型实测与真实微信账号验收仍待执行。

## 2026-12-17 实施，2026-12-18 复核与修正

### 1. 实施范围与变更文件

| 文件 | 变更内容 |
| --- | --- |
| [tool_support.py](../tool_support.py) | `hide_tools` 升级为支持按工具对象 `id(tool)` 移除，不再按名称删除，不修改 AstrBot 共享工具列表，保留外部插件同名工具、对象身份及相对顺序。`context` 在好友和账号管理员入口拒绝 `@im.chatroom`，请求过滤与直接调用共用该限制 |
| [moments.py](../moments.py) | 朋友圈的聊天与定时任务入口通过 `is_tool_error` 识别热重载前后的业务异常。撤权时返回 `permission_denied`，未知异常继续抛出 |
| [tool_policy.py](../tool_policy.py)（新增） | 集中承载全部 38 个微信工具的只读请求级可见性规则（`ALL_WECHAT_TOOLS`、`is_plugin_tool`、`filter_request_tools`）；非微信事件在调用 `tool_support.context()` 前由 `is_native_event` 短路，除受信定时任务的 `wechat_publish_moment` 外全部隐藏且不产生 `logger.warning`；单次请求内复用上下文校验（`_Checks`）并通过 `is_tool_error` 兼容插件热重载后的 `ToolError` 代际变化；统一移除本插件 `active is False` 的停用工具且不激活；补齐原未过滤的 10 个工具。空集合统一为 `None`，名片和音乐共用 `has_plugin_tool` 检查归属 |
| [main.py](../main.py) | 将原有 11 个 `@filter.on_llm_request` 钩子收口为 4 个（`scope_wechat_tools`、`scope_contact_card_tools`、`scope_music_cards`、`attach_pdf_text`），保留名片/音乐直发与 `unsupported_version` 语义，移除无人调用的群管理、拍一拍、群接龙委托，保留已有测试使用的 5 个单域委托；P1 调整工具描述，明确撤回目标不清时先追问、接龙按未注明人数的报名条数统计、仅明确要求时附带引用内容，并区分 `wechat_search_contact` 与 `wechat_list_contacts`，保持工具名、参数签名、默认值及安全/防重试/可选参数说明不变 |
| [tests/test_tool_policy.py](../tests/test_tool_policy.py)（新增） | 按 SPEC 第 6 节补齐 38 项请求级可见性、归属隔离、零 warning 日志、定时任务、角色分离、功能开关、群回复模式、`@im.chatroom`、热重载、撤回/冷却/表情恢复态及命令与工具权限注册契约测试。覆盖过滤后撤权、停用与同名工具混合直发、空工具集及源码中无效权限参数检查 |

### 2. 未变更的边界与刻意保留项

- **工具契约与结果结构不变**：全部 38 个工具名、参数名/类型/默认值及既有 JSON 返回字段（含 `tool_support.encode` 的 16 KiB 截断契约、`history_tools` 既定 `None` 字段与 `sticker_service` 诊断字段）保持不变，避免破坏兼容性与既有契约测试。
- **AstrBot 权限声明边界**：截至 AstrBot `v4.30.5`，`@filter.llm_tool` 权限注册能力尚未实现（[AstrBotDevs/AstrBot#8947](https://github.com/AstrBotDevs/AstrBot/issues/8947) 仍为 open）。9 个管理员/运维 `@filter.command` 保持 `@filter.permission_type(filter.PermissionType.ADMIN)`，38 个 `@filter.llm_tool` 不使用 `permission_type` 参数或叠加装饰器，仍由 `on_llm_request` 与执行入口共同保障。
- **P2 暂未实施**：待完成在线模型实测后，再决定是否对比 AstrBot 原生 `tool_schema_mode = "skills_like"`。

### 3. 静态 OpenAI Schema 体积对比（UTF-8 字节）

复核使用锁定版 AstrBot SDK 和合成文本事件。将 38 个工具的 `handler_module_path` 绑定到插件主模块，按注册顺序运行可见性钩子。基线使用 `36dae28` 的工具描述和原过滤逻辑，P0 将相同的旧描述与新策略组合，P0+P1 使用当前描述和新策略。统计 `len(json.dumps(toolset.openai_schema(), ensure_ascii=False).encode("utf-8"))`，空集合按 0 B 计。字节数不能直接换算成实测 Token。

- 默认场景沿用插件默认配置。非 @ 群聊单独设置 `group_reply_mode="all"`。默认的 `mention` 模式不会为此类消息发起模型请求。
- 表中“全开”启用历史、微信操作、表情、好友、音乐、名片，个人资料模式设为 `edit`。普通成员不在微信操作管理员名单，未配置管理凭据。真 @ 群聊使用 `mention` 模式。
- 管理员场景在全开配置上同时设置 AstrBot 管理员、微信操作管理员，并提供同账号模拟管理凭据。

| 场景 | 工具数（基线 → 现） | 基线 → P0 → P0+P1 | 累计降幅（其中 P1） |
| --- | --- | --- | --- |
| 全部 38 个工具 | 38 → 38 | 22,579 → 22,579 → **19,992 B** | -2,587 B / **-11.5%**（P1 -2,587 B） |
| 非微信平台（合成事件） | 10 → **0** | 7,365 → 0 → **0 B** | -7,365 B / **-100.0%** |
| 普通私聊（默认配置） | 13 → **3** | 8,980 → 1,615 → **1,428 B** | -7,552 B / **-84.1%**（P1 -187 B） |
| 普通群成员（`all` 模式，非 @） | 13 → **4** | 8,980 → 2,823 → **2,265 B** | -6,715 B / **-74.8%**（P1 -558 B） |
| 普通私聊（全开配置） | 15 → **9** | 10,074 → 6,230 → **4,999 B** | -5,075 B / **-50.4%**（P1 -1,231 B） |
| 普通群成员（全开配置，真 @） | 17 → **15** | 11,511 → 10,248 → **8,441 B** | -3,070 B / **-26.7%**（P1 -1,807 B） |
| 管理员私聊（全开 + 操作管理员） | 32 → **27** | 19,864 → 16,836 → **14,825 B** | -5,039 B / **-25.4%**（P1 -2,011 B） |

### 4. 自动化验收结果

- **2026-12-18 全量回归**：`python -m pytest --cov=. --cov-report=term-missing --cov-fail-under=90 -q` 通过 1,486 项，覆盖率 95.02%，耗时 278.98 秒，1 条依赖弃用警告。使用模拟 Native 服务，未连接真实微信账号。
- **代码规范与编译**：`python -m ruff check .` 与 CI 使用的 `python -m compileall -q -x '(\.venv|dist|build|\.git)' .` 均通过。
- **专项与热重载验证**：`tests/test_tool_contract.py` + `tests/test_tool_diagnostics.py`（含 `importlib.reload(tool_support)`）+ `tests/test_tool_policy.py` 共 **86 passed**；执行期间定位并修复了 `tool_policy.py` 在 `tool_support` 热重载后直接捕获 `ToolError` 类身份失配的问题，改为统一使用 `is_tool_error`。
- **2026-12-17 初版回归**：覆盖 20 个工具、适配器、引用、循环冷却与 PDF 测试模块（`test_tool_policy.py`、`test_tool_contract.py`、`test_history_tools.py`、`test_mentions.py`、`test_stickers.py`、`test_wechat_actions.py`、`test_article_tools.py`、`test_contact_cards.py`、`test_favorite_notes.py`、`test_friend_requests.py`、`test_group_notes.py`、`test_moments.py`、`test_music_cards.py`、`test_own_profile.py`、`test_pats.py`、`test_pdf.py`、`test_tool_diagnostics.py`、`test_adapter.py`、`test_loop_guard.py`、`test_quotes.py`），共 **836 passed**（107.91s；唯一 warning 为既有依赖 `audioop` 弃用提示）。

### 5. 待完成项（尚未验收）

- **真实 LLM 提供商实测**：尚未在目标模型提供商上运行 SPEC 第 7 节的在线对比实验（累计输入 Token、同会话多轮 Prompt Cache 命中率、工具选择准确率、任务成功率、无权场景“幻觉成功”计数及 P95 延迟）。
- **真实微信账号与宿主实机验收**：尚未在真实 AstrBot 实例与 Native 服务下验证跨平台（微信 + 非微信）并行会话、重载与直发行为。部署后建议完整重启 AstrBot 使新的 `on_llm_request` 钩子注册生效。
