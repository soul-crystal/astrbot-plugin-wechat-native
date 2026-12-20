"""Dashboard group directory and account-scoped group operations."""

import asyncio
import secrets
from dataclasses import replace

from .config import NativeConfig
from .connection_probe import identity_hash
from .login_session import LoginError
from .native_client import NativeAPIError, NativeClient
from .own_profile import digest, image_result
from .tool_support import ToolError
from .wechat_actions import GROUP_SETTINGS, LEGACY_GROUP_ACTIONS, group_value, submit_group_change

CHANGES = {
    "name": "rename_group",
    "nick": "set_my_group_nickname",
    "remark": "set_group_remark",
    "saved": "save_group_to_contacts",
    "notice": "publish_group_announcement",
    "clear": "clear_group_announcement",
}
WRITES = set(CHANGES) | {"pin", "add", "remove"}
MANAGERS = {"name", "notice", "clear", "add", "remove", "friends"}
UNKNOWN = {"status": "needs_review", "reason": "操作结果待核对，请刷新查看，勿重复提交。"}


def role(group, username):
    if username == group.get("ownerId"):
        return "群主"
    admins = group.get("administratorIds")
    if not isinstance(admins, list) or not group.get("ownerId"):
        return "身份未知"
    return "管理员" if username in admins else "普通成员"


def summary(group, cfg, username):
    room = group.get("roomId")
    if (
        not isinstance(room, str)
        or not room.endswith("@chatroom")
        or len(room) > 512
        or group.get("id") != room
        or group.get("accountId", cfg.account_id) != cfg.account_id
    ):
        raise LoginError("群资料身份不匹配", 409)
    mode = cfg.group_reply_mode
    rule = {
        "disabled": "群回复已关闭",
        "mention": "仅 @ 回复",
        "all": "全部回复",
        "probability": "概率回复",
    }[mode]
    if mode != "disabled" and cfg.allowed_groups and room not in cfg.allowed_groups:
        rule = "白名单外"
    return dict(
        room=room,
        name=group.get("name") or group.get("displayName") or room,
        role=role(group, username),
        rule=rule,
        joined=group.get("isInGroup") is True,
        remark=group.get("remark"),
    )


class GroupPanel:
    def __init__(self, kv):
        self.kv = kv
        self.locks = {}
        self.secret = secrets.token_hex(32)

    async def handle(self, bot, args):
        action = args.get("action")
        allowed = {"bot_id", "action", "scope", "room"}
        if not isinstance(action, str):
            raise LoginError("群聊请求参数无效", 400)
        if action in ("list", "members", "friends"):
            allowed.update({"search", "cursor"})
            if action == "list":
                allowed.remove("room")
        elif action in WRITES:
            allowed.update({"value", "revision"})
        elif action not in ("detail", "qr", "sync", "sync_members", "settings"):
            raise LoginError("未知群操作", 400)
        if args.keys() - allowed:
            raise LoginError("群聊请求参数无效", 400)
        cfg = NativeConfig.from_dict(bot)
        token = await asyncio.to_thread(cfg.load_token)
        admin = None
        if cfg.admin_token_file:
            try:
                admin = await asyncio.to_thread(
                    replace(cfg, token="", token_file=cfg.admin_token_file).load_token
                )
            except ValueError:
                pass
        try:
            async with NativeClient(cfg.api_url, cfg.account_id, token) as client:
                async with self.locks.setdefault(bot["id"], asyncio.Lock()):
                    server = (await client.status()).get("serverId")
                    account = await client.account()
                    username = account.get("ownUsername")
                    if (
                        not isinstance(server, str)
                        or not server
                        or not isinstance(username, str)
                        or not username
                        or account.get("authenticated") is not True
                        or account.get("id") != cfg.account_id
                    ):
                        raise LoginError("请确认当前微信登录身份", 409)
                    scope = digest([bot["id"], identity_hash(cfg), server, username])
                    if args.get("scope", scope if action == "list" else None) != scope:
                        raise LoginError("账号已变化，请刷新群列表", 409)
                    if action != "list":
                        return await self.room(client, cfg, admin, scope, username, args)
                    search, cursor = self.page_args(args, scope)
                    page = await client.search_groups(search, limit=30, cursor=cursor)
                    items = [
                        summary(g, cfg, username)
                        for g in page["items"]
                        if not g.get("deleted") and g.get("isInGroup") is not False
                    ]
                    return dict(
                        items=items,
                        scope=scope,
                        editable=bool(admin),
                        cursor=self.cursor(args, scope, page.get("nextCursor")),
                    )
        except ToolError:
            raise LoginError("请检查输入内容和长度", 400) from None
        except NativeAPIError as error:
            if error.status in (401, 403):
                return {"reason": "Native 权限不足，请检查凭据。"}
            if error.status in (404, 405):
                return {"reason": "资料不存在或当前 Native 版本不支持此操作。"}
            return {"reason": "群聊请求失败，请检查连接后刷新。"}

    async def room(self, client, cfg, admin, scope, username, args):
        room, action = args.get("room"), args["action"]
        if (
            not isinstance(room, str)
            or not room.endswith("@chatroom")
            or len(room) > 512
            or "/" in room
            or "\\" in room
        ):
            raise LoginError("群 ID 无效", 400)
        group = await client.group(room)
        item = summary(group, cfg, username)
        if item["room"] != room or group.get("deleted") or group.get("isInGroup") is False:
            raise LoginError("群身份或成员状态已变化", 409)
        item.update(
            nick=group.get("myDisplayName"),
            notice=group.get("announcement"),
            saved=group.get("savedToContacts"),
            owner=group.get("ownerId"),
        )
        # A new detail view allows a later intentional repeat, e.g. after a member rejoins.
        supplied = args.get("revision")
        nonce = supplied[:32] if isinstance(supplied, str) else secrets.token_hex(16)
        revision = nonce + digest([self.secret, nonce, scope, item, group.get("administratorIds")])
        if action == "detail":
            return dict(group=item, revision=revision, editable=bool(admin and item["joined"]))
        if action == "settings":
            return {"pin": await client.thread_pin(room)}
        if action in MANAGERS and item["role"] not in ("群主", "管理员"):
            raise LoginError("当前账号没有群管理权限", 403)
        if action in ("sync", "sync_members"):
            op = await client.refresh_group(room, members=action == "sync_members")
            op = await poll(client, op, "metadata")
            return (
                {"ok": True}
                if op.get("state") == "succeeded"
                else {"reason": "同步尚未完成，请稍后刷新。"}
            )
        if action == "members":
            return await self.directory(client, group, username, args, scope)
        if not admin or not item["joined"]:
            raise LoginError("需要管理凭据并确认仍在群内", 403)
        if action == "friends":
            return await self.directory(client, group, username, args, scope)
        async with NativeClient(cfg.api_url, cfg.account_id, admin) as writer:
            if action == "qr":
                return image_result(await writer.group_qr(room))
            if args.get("revision") != revision:
                raise LoginError("群资料已变化，请刷新后核对", 409)
            value = args.get("value")
            if action in CHANGES:
                value = group_value(CHANGES[action], value)
            elif action == "pin":
                if type(value) is not bool:
                    raise LoginError("置顶参数无效", 400)
            else:
                if (
                    not isinstance(value, str)
                    or not value
                    or len(value) > 256
                    or value in (username, ".", "..")
                    or "/" in value
                ):
                    raise LoginError("成员标识无效", 400)
                if action == "remove" and role(group, value) != "普通成员":
                    raise LoginError("不能移除此成员", 403)
                person = (
                    await client.contact(value)
                    if action == "add"
                    else await client.group_member(room, value)
                )
                if (
                    validate_person(person, cfg.account_id, room) != value
                    or person.get("deleted")
                    or (action == "add" and person.get("relation") != "friend")
                ):
                    raise LoginError("成员身份已变化", 409)
            return await self.change(writer, scope, room, action, value, revision)

    async def directory(self, client, group, username, args, scope):
        search, cursor = self.page_args(args, scope)
        friends = args["action"] == "friends"
        room = args["room"]
        if friends:
            page = await client.contacts(limit=30, search=search, cursor=cursor, relation="friend")
        else:
            page = await client.group_members(room, search=search, cursor=cursor, limit=30)
        items = []
        for row in page["items"]:
            if row.get("deleted"):
                continue
            uid = validate_person(row, client.account_id, room)
            if friends and (uid == username or row.get("relation") != "friend"):
                continue
            items.append(
                dict(
                    uid=uid,
                    name=row.get("roomDisplayName")
                    or row.get("displayName")
                    or row.get("nickname")
                    or uid,
                    me=uid == username,
                    role="" if friends else role(group, uid),
                )
            )
        return dict(items=items, cursor=self.cursor(args, scope, page.get("nextCursor")))

    def cursor(self, args, scope, value):
        if not value:
            return ""
        binding = [
            self.secret,
            scope,
            args["action"],
            args.get("room"),
            args.get("search", ""),
            value,
        ]
        return digest(binding) + value

    def page_args(self, args, scope):
        search, cursor = args.get("search", ""), args.get("cursor", "")
        if (
            not isinstance(search, str)
            or len(search.encode()) > 256
            or not isinstance(cursor, str)
            or len(cursor) > 4160
            or self.cursor(args, scope, cursor[64:]) != cursor
        ):
            raise LoginError("搜索或分页参数无效", 400)
        return search, cursor[64:]

    async def change(self, writer, scope, room, action, value, revision):
        # Keep only digests and operation identifiers, never group text or member names.
        field = {"clear": "notice", "remove": "add"}.get(action, action)
        key = "group:" + digest([scope, room, field, value if field == "add" else None])
        previous = await self.kv.get_kv_data(key, {})
        signature = digest([revision, action, value])
        if previous.get("status") == "accepted" and previous.get("signature") == signature:
            return {"status": "accepted"}
        if previous.get("status") in ("needs_review", "partial"):
            intent = previous
            if not intent.get("operation"):
                return UNKNOWN
            try:
                op = await writer.operation(intent["operation"])
            except NativeAPIError:
                return UNKNOWN
            if op.get("id") != intent["operation"]:
                return UNKNOWN
        else:
            token = secrets.token_hex(16)
            intent = dict(key=token, signature=signature, action=action, status="needs_review")
            await self.kv.put_kv_data(key, intent)
            try:
                if action in CHANGES:
                    op = await submit_group_change(writer, room, CHANGES[action], value, token)
                elif action == "pin":
                    op = await writer.thread_pin(room, value)
                else:
                    op = await writer.change_group_member(
                        room, value, token, remove=action == "remove"
                    )
            except NativeAPIError as error:
                if error.status in (400, 401, 403, 404, 405, 413, 422):
                    await self.kv.put_kv_data(key, dict(intent, status="failed"))
                    raise
                return UNKNOWN
            if not valid_operation(op, writer.account_id):
                return UNKNOWN
            intent["operation"] = op["id"]
            await self.kv.put_kv_data(key, intent)
        try:
            op = await poll(writer, op, "group_mutation")
        except NativeAPIError:
            return UNKNOWN
        result = op.get("result") or {}
        original = intent["action"]
        actions = {
            **LEGACY_GROUP_ACTIONS,
            **GROUP_SETTINGS,
            "add": "add_members",
            "remove": "remove_members",
            "pin": "pin",
        }
        expected = actions[CHANGES.get(original, original)]
        if (
            not isinstance(result, dict)
            or result.get("groupId", room) != room
            or result.get("targetId") != room
            or result.get("action") != expected
        ):
            return UNKNOWN
        if op.get("state") == "failed" and result.get("remoteOutcome") in (
            "rejected",
            "not_attempted",
        ):
            await self.kv.put_kv_data(key, dict(intent, status="failed"))
            return {"reason": "操作未成功，请检查微信权限和输入内容。"}
        if original in ("add", "remove"):
            if result.get("memberOutcome") == "partial":
                await self.kv.put_kv_data(key, dict(intent, status="partial"))
                return {**UNKNOWN, "status": "partial"}
            members = result.get("members")
            if (
                result.get("memberOutcome") != "accepted"
                or result.get("unconfirmedMembers")
                or not isinstance(members, list)
                or len(members) != 1
                or not isinstance(members[0], dict)
                or members[0].get("username") != value
            ):
                return UNKNOWN
        if op.get("state") != "succeeded" or result.get("remoteOutcome") != "accepted":
            return UNKNOWN
        await self.kv.put_kv_data(key, dict(intent, status="accepted"))
        if intent["signature"] != signature:
            return {"reason": "上次操作已受理，请刷新后重新核对。"}
        return {"status": "accepted"}


def validate_person(row, account, room):
    uid = row.get("username")
    if (
        not isinstance(uid, str)
        or not uid
        or row.get("id") != uid
        or row.get("accountId", account) != account
        or row.get("groupId", room) != room
        or row.get("threadId", room) != room
    ):
        raise LoginError("成员身份不匹配", 409)
    return uid


def valid_operation(op, account):
    return (
        op.get("accountId") == account
        and isinstance(op.get("id"), str)
        and 0 < len(op["id"]) <= 512
        and op["id"] not in (".", "..")
    )


async def poll(client, op, kind):
    op_id = op.get("id")
    for attempt in range(9):
        if (
            not valid_operation(op, client.account_id)
            or op.get("id") != op_id
            or op.get("kind") != kind
        ):
            raise NativeAPIError(502)
        if op.get("state") not in ("queued", "running") or attempt == 8:
            return op
        await asyncio.sleep(client.poll_interval)
        op = await client.operation(op_id)
