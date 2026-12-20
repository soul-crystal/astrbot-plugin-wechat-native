"""Collect admitted Native albums and consecutive private photos."""

import asyncio

# 调整相册接收策略只需修改这两个常量，不需要改平台配置。
# 单位为秒。原生相册从首张开始等待，私聊散图从最后一张重新计时。
ALBUM_WAIT_SECONDS = 2
# 单次交给视觉模型的最大图片数。达到上限立即处理，后续图片另起一批。
ALBUM_MAX_IMAGES = 9


class PhotoAlbum:
    def __init__(self, key, count):
        self.key = key
        self.limit = min(count or ALBUM_MAX_IMAGES, ALBUM_MAX_IMAGES)
        self.members = []
        self.ready = asyncio.Event()
        self.deadline = asyncio.get_running_loop().time() + ALBUM_WAIT_SECONDS

    async def wait(self):
        while not self.ready.is_set():
            try:
                async with asyncio.timeout_at(self.deadline):
                    await self.ready.wait()
            except TimeoutError:
                # 等待期间可能又收到私聊图片，此时沿用更新后的截止时间。
                if asyncio.get_running_loop().time() >= self.deadline:
                    return

    def add(self, raw):
        if self.key[2] is None:
            self.deadline = asyncio.get_running_loop().time() + ALBUM_WAIT_SECONDS
        self.members.append((raw["id"], raw["serverId"]))
        if len(self.members) >= self.limit:
            self.ready.set()

    async def check(self, client):
        thread, sender, group_id = self.key
        for mid, server_id in self.members:
            row = await client.message(mid)
            group = row.get("mediaGroup")
            if (
                row.get("accountId") != client.account_id
                or row.get("threadId") != thread
                or row.get("senderId") != sender
                or row.get("id") != mid
                or row.get("serverId") != server_id
                or row.get("type") != 3
                or row.get("recall") is not None
                or row.get("deleted") is True
                or (group_id is None and group is not None)
                or (
                    group_id is not None
                    and (not isinstance(group, dict) or group.get("id") != group_id)
                )
            ):
                raise ValueError("album_source_invalid")


def collect_photo(pending, raw, config):
    group = raw.get("mediaGroup")
    if (
        not config.receive_albums
        or raw.get("type") != 3
        or not isinstance(raw.get("serverId"), str)
        or not raw["serverId"]
        or raw.get("quote")
        or raw.get("body")
    ):
        return None
    if group is None and not raw["threadId"].endswith(("@chatroom", "@im.chatroom")):
        # 仅私聊允许按时间合并，群聊必须有微信原生相册标识。
        gid, count = None, 0
    elif isinstance(group, dict):
        gid, count = group.get("id"), group.get("count")
        if (
            not isinstance(gid, str)
            or not gid
            or len(gid) > 512
            or type(count) is not int
            or count < 0
            or count == 1
        ):
            return None
    else:
        return None
    key = (raw["threadId"], raw["senderId"], gid)
    album = pending.get(key)
    if album is None or asyncio.get_running_loop().time() >= album.deadline:
        album = pending[key] = PhotoAlbum(key, count)
    album.add(raw)
    if album.ready.is_set():
        pending.pop(key)
    return album
