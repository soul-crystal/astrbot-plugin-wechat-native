import base64
import json

import pytest
from aiohttp import web
from conftest import module
from test_native_client import VALID_PNG


def profile(**fields):
    return (
        dict(
            accountId="a",
            username="wxid_1",
            alias=None,
            nickname="小橘",
            gender="male",
            signature="",
            patSuffix="",
            avatarAvailable=True,
            avatarRevision="1",
            cover={"available": False},
            syncedAt=None,
            region={"country": "CN", "province": "", "city": ""},
        )
        | fields
    )


async def test_native_profile(serve):
    seen = []

    async def handler(req):
        seen.append((req.method, req.path_qs))
        if req.path.endswith("/avatar"):
            if req.method == "GET":
                return web.Response(body=VALID_PNG, content_type="image/png")
            assert req.content_type == "image/png" and await req.read() == VALID_PNG
        if req.path.endswith("/reset"):
            return web.Response(body=b"invalid", content_type="image/png")
        if req.method == "PATCH":
            assert await req.json() == {"signature": ""}
            return web.json_response(profile(accountId="other"))
        return web.json_response(profile())

    native = module("native_client")
    async with native.NativeClient(await serve(handler), "a", "token") as client:
        assert (await client.own_profile(refresh=True))["nickname"] == "小橘"
        assert await client.profile_image("avatar") == VALID_PNG
        assert (await client.upload_profile_image("avatar", VALID_PNG))["accountId"] == "a"
        with pytest.raises(native.NativeAPIError):
            await client.update_profile({"signature": ""})
        with pytest.raises(native.MediaError):
            await client.profile_image("qr-code", reset=True)
    root = "/accounts/a/profile"
    assert seen == [
        ("GET", root + "?refresh=true"),
        ("GET", root + "/avatar"),
        ("PUT", root + "/avatar"),
        ("PATCH", root),
        ("POST", root + "/qr-code/reset"),
    ]


def profile_api(ctx, endpoint="profile"):
    from astrbot.api.web import PluginRequest, bind_request_context
    from starlette.requests import Request

    path = "/astrbot_plugin_wechat_native/connection/" + endpoint
    (handler,) = [
        h for p, h, methods, _ in ctx.registered_web_apis if p == path and methods == ["POST"]
    ]

    async def call(action="read", username="admin", **fields):
        async def receive():
            body = dict(bot_id="native-1", action=action, **fields)
            return {"type": "http.request", "body": json.dumps(body).encode()}

        req = Request(
            dict(type="http", method="POST", path=path, headers=[], query_string=b""), receive
        )
        with bind_request_context(PluginRequest(req, username=username)):
            response = await handler()
        assert response.headers["cache-control"] == "no-store"
        return response.status_code, json.loads(response.body)

    return call


async def test_generate_signature_is_admin_only_and_does_not_write(serve, monkeypatch):
    from types import SimpleNamespace

    from test_connection_recovery import robot
    from test_connection_view import plugin

    calls = []

    async def native(req):
        calls.append(req.method)
        return web.Response(status=500)

    bot = robot(await serve(native))
    _, ctx = plugin([bot])
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx)
    responses = iter(["  山风替我翻了一页。  ", "长" * 31, "第一条\n第二条"])

    async def provider(umo):
        return "default"

    async def generate(**kwargs):
        calls.append(kwargs)
        text = next(responses, None)
        if text is None:
            raise TimeoutError
        return SimpleNamespace(completion_text=text)

    monkeypatch.setattr(ctx, "get_current_chat_provider_id", provider)
    monkeypatch.setattr(ctx, "llm_generate", generate)
    assert (await call("signature", username="viewer"))[0] == 403
    assert (await call("signature", prompt="自定义指令"))[0] == 400
    assert calls == []
    assert await call("signature") == (200, {"signature": "山风替我翻了一页。"})
    assert len(calls) == 1 and calls[0]["chat_provider_id"] == "default"
    assert set(calls[0]) == {"chat_provider_id", "prompt"}
    assert "synthetic-read-token" not in str(calls)
    for _ in range(3):
        _, failure = await call("signature")
        assert failure.get("reason") and "signature" not in failure


async def test_profile_panel_permissions_and_reset_replay(serve, tmp_path, monkeypatch):
    from test_connection_recovery import MemoryKV, robot
    from test_connection_view import plugin

    calls = []
    version = "4.7.1"
    current = profile()
    timed_out = []

    async def native(req):
        calls.append(req.path)
        if req.path == "/v1/status":
            return web.json_response({"version": version, "serverId": "server"})
        if req.path.endswith("/reset"):
            assert req.headers["Authorization"] == "Bearer test-admin"
            return web.Response(status=504)
        if req.path.endswith("/qr-code"):
            assert req.headers["Authorization"] == "Bearer test-admin"
            return web.Response(
                body=VALID_PNG, content_type="image/png", headers={"x-qr-code-url": "SECRET"}
            )
        if req.method == "PUT":
            assert req.path.endswith("/cover") and await req.read() == VALID_PNG
            assert req.headers["Authorization"] == "Bearer test-admin"
            return web.json_response(profile())
        if req.method == "PATCH":
            assert req.headers["Authorization"] == "Bearer test-admin"
            fields = await req.json()
            if "nickname" in fields:
                timed_out.append(fields)
                return web.Response(status=504)
            assert fields == {"signature": "新签名"}
            return web.json_response(profile(signature="新签名"))
        assert req.path == "/v1/accounts/a/profile"
        assert req.headers["Authorization"] == "Bearer synthetic-read-token"
        return web.json_response(current)

    token = tmp_path / "admin"
    bot = robot(await serve(native), admin_token_file=str(token))
    plugin_obj, ctx = plugin([bot])
    kv = MemoryKV()
    monkeypatch.setattr(plugin_obj, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(plugin_obj, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx)
    assert (await call(username=None))[0] == 401
    assert (await call(username="viewer"))[0] == 403
    bot["enable"] = False
    assert (await call())[0] == 404
    bot["enable"] = True
    assert (await call(account_id="other"))[0] == 400
    assert not calls
    assert "v4.10.0" in (await call())[1]["reason"]
    assert calls == ["/v1/status"]
    version = "4.10.0"
    info = (await call())[1]
    assert not info["editable"]
    assert (await call("qr-code", revision=info["revision"]))[0] == 403
    token.write_text("test-admin")
    info = (await call())[1]
    assert info["profile"]["nickname"] == "小橘" and info["editable"]
    _, qr = await call("qr-code", revision=info["revision"])
    assert qr["image"].startswith("data:image/png;") and "SECRET" not in str(qr)
    _, invalid = await call("patch", revision=info["revision"], fields={"username": "another"})
    assert "reason" in invalid
    current["syncedAt"] = "2026-12-17T13:00:00Z"
    assert (await call())[1]["revision"] == info["revision"]
    original = info["editRevision"]
    assert "region" not in info["profile"]
    region = dict(country="CN", province="广东", city="深圳")
    _, rejected = await call("patch", revision=original, fields={"region": region})
    assert "reason" in rejected and not kv.data
    current["region"] = region
    assert (await call())[1]["editRevision"] == original
    for name, value in (("avatarRevision", "2"), ("cover", {"available": True, "revision": "3"})):
        current[name] = value
        refreshed = (await call())[1]
        assert refreshed["revision"] != info["revision"]
        assert refreshed["editRevision"] == original
        info = refreshed
    current["signature"] = "其他设备修改"
    _, conflict = await call("patch", revision=original, fields={"signature": "新签名"})
    assert "reason" in conflict
    current["signature"] = ""
    # Existing installations may have an unconfirmed write with no parameter digest.
    assert (await call("patch", revision=original, fields={"signature": "新签名"}))[1]["ok"]
    key = next(iter(kv.data))
    kv.data[key] = {"status": "needs_review", "action": "patch", "id": "legacy"}
    for _ in range(2):
        _, uncertain = await call("patch", revision=original, fields={"nickname": "新昵称"})
        assert "reason" in uncertain and "核对" not in uncertain["reason"]
    assert timed_out == [{"nickname": "新昵称"}]
    assert "新昵称" not in str(kv.data)
    _, result = await call("patch", revision=original, fields={"signature": "新签名"})
    assert result == {"ok": True}
    info = (await call())[1]
    _, result = await call(
        "upload",
        revision=info["revision"],
        kind="cover",
        image=base64.b64encode(VALID_PNG).decode(),
    )
    assert result == {"ok": True}
    info = (await call())[1]
    for _ in range(2):
        _, data = await call("reset", revision=info["revision"])
        assert data.get("reason")
    assert calls.count("/v1/accounts/a/profile/qr-code/reset") == 1
    assert "needs_review" in str(kv.data) and "小橘" not in str(kv.data)
    info = (await call())[1]
    _, saved = await call("patch", revision=info["editRevision"], fields={"signature": "新签名"})
    assert saved == {"ok": True}
    info = (await call())[1]
    assert (await call("reset", revision=info["revision"]))[1].get("reason")
    assert calls.count("/v1/accounts/a/profile/qr-code/reset") == 1


@pytest.mark.parametrize(
    "mode,role,thread,count",
    [
        ("disabled", "admin", "peer", 0),
        ("read", "admin", "peer", 1),
        ("edit", "member", "peer", 0),
        ("edit", "admin", "group@chatroom", 0),
        ("edit", "admin", "peer", 2),
    ],
)
async def test_private_profile_tools(serve, tmp_path, mode, role, thread, count):
    from astrbot.api.provider import ProviderRequest
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.provider.register import llm_tools
    from test_adapter import message
    from test_history_tools import tool_event

    token = tmp_path / "admin"
    token.write_text("test-admin")
    raw = message(threadId=thread, body="把你的昵称改成小北")
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        msg=raw,
        group_reply_mode="all",
        profile_management_mode=mode,
        admin_token_file=str(token),
    )
    event.role = role
    patches = []

    async def handler(req):
        if req.path.endswith("/messages/m1"):
            return web.json_response(raw)
        if req.method == "PATCH":
            assert req.headers["Authorization"] == "Bearer test-admin"
            patches.append(await req.json())
            return web.json_response(profile(nickname="小北"))
        return web.json_response(profile())

    try:
        adapter.client.api_url = await serve(handler)
        if adapter.admin_client:
            adapter.admin_client.api_url = adapter.client.api_url
        plugin = object.__new__(module("main").WeChatNativePlugin)
        tools = [
            llm_tools.get_func("wechat_" + verb + "_own_profile") for verb in ("get", "update")
        ]
        req = ProviderRequest(func_tool=ToolSet(tools))
        await plugin.scope_profile_tools(event, req)
        assert len(req.func_tool.tools if req.func_tool else []) == count
        read = json.loads(await plugin.wechat_get_own_profile(event))
        assert read["ok"] == bool(count)
        assert "region" not in read.get("profile", {})
        for _ in range(2):
            write = json.loads(await plugin.wechat_update_own_profile(event, nickname="小北"))
            assert write["ok"] == (count == 2)
        assert patches == ([{"nickname": "小北"}] if count == 2 else [])
    finally:
        await adapter.terminate()


@pytest.mark.parametrize("recalled", [False, True])
async def test_private_avatar_send_rechecks_source(serve, tmp_path, recalled):
    from test_history_tools import tool_event
    from test_native_client import VALID_JPEG
    from test_send_images import image_adapter

    async def with_profile(media_handler):
        async def handler(req):
            if req.path.endswith("/profile"):
                return web.json_response(profile())
            if req.path.endswith("/avatar"):
                return web.Response(body=VALID_JPEG, content_type="image/jpeg")
            if "/messages/" in req.path:
                return web.json_response(dict(raw, recall={} if recalled else None))
            return await media_handler(req)

        return await serve(handler)

    adapter, event, raw = await tool_event(serve, tmp_path, profile_management_mode="read")
    other, _, _, uploads, posts, _ = await image_adapter(with_profile, tmp_path / "media")
    try:
        event.role = "admin"
        adapter.client.api_url = other.client.api_url
        plugin = object.__new__(module("main").WeChatNativePlugin)
        result = json.loads(await plugin.wechat_get_own_profile(event, include_avatar=True))
        assert result["status"] == ("permission_denied" if recalled else "accepted")
        assert len(uploads) == len(posts) == int(not recalled)
        assert "base64" not in str(result)
    finally:
        await other.terminate()
        await adapter.terminate()


async def test_profile_uncertain_write_is_not_resubmitted_or_recovered_as_group_action(
    serve, tmp_path
):
    from test_adapter import message
    from test_history_tools import tool_event

    admin = tmp_path / "admin"
    admin.write_text("test-admin")
    raw = message(body="把你的签名改成明天见")
    adapter, event, _ = await tool_event(
        serve, tmp_path, msg=raw, profile_management_mode="edit", admin_token_file=str(admin)
    )
    event.role = "admin"
    writes = []

    async def handler(req):
        if req.path.endswith("/messages/m1"):
            return web.json_response(raw)
        if req.method == "PATCH":
            writes.append(await req.json())
            return web.Response(status=504)
        assert req.query["refresh"] == "true"
        return web.json_response(profile())

    try:
        adapter.client.api_url = adapter.admin_client.api_url = await serve(handler)
        plugin = object.__new__(module("main").WeChatNativePlugin)
        for _ in range(2):
            result = json.loads(await plugin.wechat_update_own_profile(event, signature="明天见"))
            assert result["status"] == "needs_review"
        assert writes == [{"signature": "明天见"}]
        assert adapter.state.pending_actions("a") == []
    finally:
        await adapter.terminate()


async def test_profile_signal_follows_only_own_remote_contacts(serve, tmp_path, monkeypatch):
    from astrbot.api.web import PluginRequest, bind_request_context
    from starlette.requests import Request
    from test_adapter import make_adapter
    from test_connection_view import plugin, saved_robot

    adapter, _, _, _ = await make_adapter(serve, tmp_path)
    _, ctx = plugin(
        [saved_robot(adapter.client.api_url.removesuffix("/v1"), id="native-a", enable=True)]
    )
    ctx._config["dashboard"] = {"username": "admin"}
    monkeypatch.setattr(ctx, "get_platform_inst", lambda bot_id: adapter)
    route = next(
        h for path, h, _, _ in ctx.registered_web_apis if path.endswith("/connection/profile")
    )

    async def signal():
        async def receive():
            return {"type": "http.request", "body": b'{"bot_id":"native-a","action":"signal"}'}

        req = Request(
            dict(type="http", method="POST", path="/", headers=[], query_string=b""), receive
        )
        with bind_request_context(PluginRequest(req, username="admin")):
            return json.loads((await route()).body)["signal"]

    try:
        initial = await signal()
        for cursor, contact in [("1", "other"), ("2", "bot")]:
            await adapter.process_native_event(
                dict(
                    kind="contact.updated",
                    cursor=cursor,
                    data={"contactId": contact, "source": "remote_sync"},
                )
            )
            assert ((await signal()) != initial) == (contact == "bot")
            assert adapter.state.cursor == cursor
    finally:
        await adapter.terminate()


@pytest.mark.parametrize(
    "body,fields",
    [
        ("帮我改一下明天的计划", {"nickname": "小北"}),
        ("把你的昵称改成小北", {"nickname": "小北", "signature": "额外修改"}),
        ("不要修改签名", {"signature": ""}),
        ("把你的昵称改成小北", {"nickname": "小" * 22}),
        ("把签名改成你好", {"signature": "好" * 31}),
        ("拍一拍设置成新后缀", {"pat_suffix": "新" * 6}),
    ],
)
async def test_private_profile_rejects_unrequested_or_invalid_changes(
    serve, tmp_path, body, fields
):
    from test_adapter import message
    from test_history_tools import tool_event

    admin = tmp_path / "admin"
    admin.write_text("test-admin")
    adapter, event, _ = await tool_event(
        serve,
        tmp_path,
        msg=message(body=body),
        profile_management_mode="edit",
        admin_token_file=str(admin),
    )
    event.role = "admin"
    try:
        plugin = object.__new__(module("main").WeChatNativePlugin)
        value = json.loads(await plugin.wechat_update_own_profile(event, **fields))
        assert value["status"] in ("permission_denied", "invalid_request")
        assert adapter.state.action_intent("a", "peer", "m1") is None
    finally:
        await adapter.terminate()
