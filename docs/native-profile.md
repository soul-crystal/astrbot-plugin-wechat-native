# agent-wechat v4.10.0 个人资料接口

以下记录上游接口，仅核对了版本化契约，未使用真实微信账号验证。根据[上游 HTTP 指南](https://github.com/thisnick/agent-wechat/blob/v4.10.0/docs/src/content/docs/api/overview.mdx)，请求使用 Bearer 令牌，路径中的账号 ID 取自 `GET /v1/accounts` 返回的 `id`。

## 读取与修改

依据 [OpenAPI 的 ownProfile 和 updateOwnProfile](https://github.com/thisnick/agent-wechat/blob/v4.10.0/interfaces/http/openapi.json)，两种请求都使用 `/v1/accounts/{a}/profile`，成功时返回 HTTP 200 和 `OwnProfileView`。

| 方法 | 权限 | 行为 |
| --- | --- | --- |
| GET | `read` | 首次读取或指定 `?refresh=true` 时从微信获取资料。 |
| PATCH | `admin` | 用 JSON 提交一个或多个字段。接口不接收幂等键，重复请求会再次设置相同的值。 |

[OwnProfilePatchInput 和 OwnProfileGender](https://github.com/thisnick/agent-wechat/blob/v4.10.0/interfaces/http/openapi.json) 允许修改昵称 `nickname`、性别 `gender`、地区 `region`、签名 `signature` 和拍一拍后缀 `patSuffix`。地区字段为 `country`、`province`、`city`，每项按 [Native 协议限制](https://github.com/thisnick/agent-wechat/blob/v4.10.0/packages/native-client-rust/crates/wechat-protocol/src/own_profile.rs) 最多 64 个 UTF-8 字节。性别取值为 `unspecified`、`male` 或 `female`，设置后微信会忽略恢复为 `unspecified` 的请求。

[OwnProfileView](https://github.com/thisnick/agent-wechat/blob/v4.10.0/interfaces/http/openapi.json) 还返回 `accountId`、`username`、`alias`、`patSuffixVersion`、`syncedAt`、`avatarAvailable`、`avatarRevision` 和 `cover`。头像和朋友圈封面图片分别从资料路径下的 `/avatar` 和 `/cover` 读取。未设置封面时返回 HTTP 404 和 `own_cover_not_set`。

同一份 OpenAPI 要求头像、封面 GET 使用 `media`，PUT 使用 `admin`，请求体为图片字节。个人二维码 GET `/qr-code` 和 POST `/qr-code/reset` 均需 `admin`，仅使用图片内容，不转发响应中的二维码链接。

[上游跨设备同步实现](https://github.com/thisnick/agent-wechat/pull/1313) 通过 `contact.updated`、`source=remote_sync` 和本账号的 `contactId` 触发资料刷新。
