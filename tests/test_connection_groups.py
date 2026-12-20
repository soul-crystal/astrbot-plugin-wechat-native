from aiohttp import web
from test_connection_recovery import robot
from test_connection_view import plugin
from test_own_profile import profile_api

ROOM = "room@chatroom"
GROUP = dict(
    id=ROOM,
    roomId=ROOM,
    name="开发群",
    ownerId="owner",
    administratorIds=["me"],
    isInGroup=True,
    savedToContacts=False,
)


async def test_admin_directory(serve):
    calls = []

    async def native(req):
        calls.append(req.path)
        assert req.method == "GET"
        if req.path.endswith("/groups"):
            return web.json_response(dict(items=[dict(GROUP, extra="private")]))
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        return web.json_response(dict(id="a", ownUsername="me", authenticated=True))

    _, ctx = plugin([robot(await serve(native), allowed_groups=["other@chatroom"])])
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "groups")
    assert (await call("list", username="visitor"))[0] == 403
    assert (await call("list", account_id="other"))[0] == 400
    assert not calls
    status, data = await call("list")
    assert status == 200
    (item,) = data["items"]
    assert item["role"] == "管理员" and item["rule"] == "白名单外"
    assert "private" not in str(data) and not data["editable"]
    ctx._config["platform"][0]["enable"] = False
    assert (await call("list"))[0] == 404


async def test_panel_edits_recheck_role_and_do_not_resubmit(serve, tmp_path, monkeypatch):
    from test_connection_recovery import MemoryKV

    group = dict(GROUP)
    writes = []
    kv = MemoryKV()

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        if req.path.endswith("/a"):
            return web.json_response(dict(id="a", ownUsername="me", authenticated=True))
        if req.path.endswith("/groups"):
            return web.json_response(dict(items=[group]))
        if req.method == "GET":
            if req.path.endswith("/members"):
                return web.json_response(dict(items=[dict(id="u", username="u", groupId="bad")]))
            return web.json_response(group)
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        writes.append(await req.json())
        assert req.headers["Idempotency-Key"] in str(kv.data)
        return web.Response(status=503)

    token = tmp_path / "admin"
    token.write_text("synthetic-admin")
    instance, ctx = plugin([robot(await serve(native), admin_token_file=str(token))])
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "groups")
    scope = (await call("list"))[1]["scope"]
    params = dict(scope=scope, room=ROOM)
    status, data = await call("detail", **params)
    assert status == 200 and data["group"]["name"] == "开发群"
    assert (await call("members", **params))[0] == 409
    edit = dict(**params, revision=data["revision"], value="新群名")
    group["administratorIds"] = []
    assert (await call("name", **edit))[0] in (403, 409)
    assert not writes
    group["administratorIds"] = ["me"]
    for _ in range(2):
        assert (await call("name", **edit))[1]["status"] == "needs_review"
    assert writes == [{"name": "新群名"}]
    assert "新群名" not in str(kv.data)


async def test_group_operation_receipts(serve, tmp_path, monkeypatch):
    from test_connection_recovery import MemoryKV

    kv = MemoryKV()
    writes = []
    account = dict(id="a", ownUsername="me", authenticated=True)
    member_outcome = "accepted"

    async def native(req):
        if req.path.endswith("/status"):
            return web.json_response(dict(serverId="server"))
        if req.path.endswith("/a"):
            return web.json_response(account)
        if req.path.endswith("/groups"):
            return web.json_response(dict(items=[GROUP], nextCursor="p2"))
        if req.path.endswith("/contacts/u") or req.path.endswith("/members/u"):
            return web.json_response(dict(id="u", username="u", relation="friend"))
        if req.path.endswith("/operations/op"):
            return web.json_response(
                dict(
                    id="op",
                    accountId="a",
                    kind="group_mutation",
                    state="succeeded",
                    result=dict(
                        action=writes[-1],
                        groupId=ROOM,
                        targetId=ROOM,
                        remoteOutcome="accepted",
                        members=[{"username": "u"}],
                        unconfirmedMembers=[],
                        memberOutcome=member_outcome,
                    ),
                )
            )
        if req.method == "GET":
            return web.json_response(GROUP)
        assert req.headers["Authorization"] == "Bearer synthetic-admin"
        if req.path.endswith("/members"):
            assert await req.json() == {"members": ["u"]}
            writes.append("add_members" if req.method == "POST" else "remove_members")
        elif req.path.endswith("/pin"):
            assert await req.json() == {"pinned": True}
            writes.append("pin")
        else:
            writes.append("rename")
        return web.json_response(
            dict(id="op", accountId="a", kind="group_mutation", state="queued"), status=202
        )

    token = tmp_path / "admin"
    token.write_text("synthetic-admin")
    instance, ctx = plugin([robot(await serve(native), admin_token_file=str(token))])
    monkeypatch.setattr(instance, "get_kv_data", kv.get_kv_data)
    monkeypatch.setattr(instance, "put_kv_data", kv.put_kv_data)
    ctx._config["dashboard"] = {"username": "admin"}
    call = profile_api(ctx, "groups")
    page = (await call("list"))[1]
    assert (await call("list", search="different", cursor=page["cursor"]))[0] == 400
    params = dict(scope=page["scope"], room=ROOM)
    params["revision"] = (await call("detail", **params))[1]["revision"]
    for uid in ("me", "owner"):
        assert (await call("remove", value=uid, **params))[0] in (400, 403)
    for action, value in [("name", "新群名"), ("pin", True), ("add", "u"), ("remove", "u")]:
        assert await call(action, value=value, **params) == (200, {"status": "accepted"})
    member_outcome = "partial"
    for _ in range(2):
        assert (await call("add", value="u", **params))[1]["status"] == "partial"
    account["ownUsername"] = "other"
    assert (await call("name", value="错误账号", **params))[0] == 409
    assert writes == ["rename", "pin", "add_members", "remove_members", "add_members"]
