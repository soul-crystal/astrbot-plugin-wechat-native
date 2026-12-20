# agent-wechat v4.8.0 与 v4.9.0 发布说明摘录

以下仅记录上游与适配器相关的变化，未验证本插件兼容性。

## [v4.8.0 官方发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.8.0)

- `media_batch` 可按顺序发送 2 至 99 张图片或视频，支持成组展示。单项失败后继续发送，批次任务 `send_batch` 可返回 `partial`，重试仅处理可重试项。
- 消息的 `mediaGroup` 提供组 ID、数量和类型。单会话历史按排序序号排列，分页截断媒体组时最多多返回 100 条以补齐该组。
- `PUT /v1/accounts/{a}/threads/{id}/typing` 可发送正在输入或录音的状态。

## [v4.9.0 官方发布说明](https://github.com/thisnick/agent-wechat/releases/tag/v4.9.0)

- 图片、视频、语音、媒体批次及表情发送支持 `quote`。媒体批次和拆分后的长语音仅首条携带引用。引用可提供 `messageId`、`serverId` 或两者，双 ID 仍交叉校验并保留原幂等请求哈希。
- 公众号文章可返回按正文顺序排列的 `media`。纯媒体文章可能成功返回空 `markdown`。HTTP 502 的 `article_unavailable` 可附带 `reason`，上游 HTTP 状态异常时另有 `upstreamStatus`。
- 守护进程默认每 24 小时续期已连接账号。可在 `config.toml` 设置 `sessionRenewalSeconds`，最短 300 秒，设为 0 关闭定时续期。
- 修复部分 CDN 分段下载中断问题。标准图片发送不再上传原图，静态 PNG 表情保留 PNG 格式和透明边缘。
