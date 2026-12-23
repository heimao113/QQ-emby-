# QQ 群聊成员 API（OneBot v11 / SnowLuma）

给「QQ 注册机器人」用的群成员实时获取接口。

## 0. 数据源现状（2026-12-23 实测）

QQ 网关是 `snowluma` 容器（镜像 `motricseven7/snowluma:latest`，网络 `snowluma_default`，容器 IP `172.21.0.3`），
OneBot v11 配置在 `/app/data/config/onebot.json`：

| 项 | 值 |
|---|---|
| HTTP server | `0.0.0.0:3000`，path `/`，token `<ONEBOT_HTTP_TOKEN>` |
| WS server | `0.0.0.0:3001`，path `/`，token `<ONEBOT_WS_TOKEN>` |
| WS client（在用的） | `ws://172.17.0.1:8081/onebot/v11/ws`，token `<ONEBOT_WS_CLIENT_TOKEN>` |
| 容器已映射端口 | 只有 `5099`（WebUI）和 `6081`（noVNC），**3000/3001 没发布到宿主机** |

⚠️ 当前 `ss -ltn` 里只有 5099 / 6081 / 9210，**3000 和 3001 没有监听**；
同时 NoneBot 日志里在报 `ValueError: There are no bots to get.`，说明 OneBot 适配器现在没起来 / 连接断了
（SnowLuma 日志里能看到 `[Hook] load failed: PID=89 err=component loading failed`）。
用之前先把网关恢复：打开 WebUI `http://<服务器>:5099` 确认 QQ 已登录、OneBot 服务是启用状态。

---

## 1. 接口：`get_group_member_list`

这是 OneBot v11 标准 action，SnowLuma 已实现（`/app/runtime/index.mjs` 里 `name: "get_group_member_list"`）。

### 1.1 HTTP 调用

```
POST http://127.0.0.1:3000/get_group_member_list
Authorization: Bearer <ONEBOT_HTTP_TOKEN>
Content-Type: application/json

{"group_id": 100000000, "no_cache": true}
```

- 参数 `group_id`：群号（整数，必填）
- 参数 `no_cache`：布尔，默认 `false`。**传 `true` 强制绕过 SnowLuma 缓存、实时从 QQ 拉**。
- 要先能连到 3000：在 SnowLuma WebUI 里启用 OneBot HTTP 服务，并给容器加端口映射（如 `127.0.0.1:3000:3000`）。
- 在同一 docker 网络里调用则直接用容器名/IP：`http://snowluma:3000/...` 或 `http://172.21.0.3:3000/...`。

响应（OneBot v11 统一格式）：

```json
{
  "status": "ok",
  "retcode": 0,
  "data": [
    {
      "group_id": 100000000,
      "user_id": 123456789,
      "nickname": "昵称",
      "card": "群名片",
      "is_robot": false,
      "sex": "unknown",
      "age": 0,
      "join_time": 1700000000,
      "last_sent_time": 1700000000,
      "shut_up_timestamp": 0,
      "level": "1",
      "qq_level": 20,
      "qage": 5,
      "role": "owner",
      "title": "",
      "area": "",
      "unfriendly": false,
      "title_expire_time": 0,
      "card_changeable": true
    }
  ],
  "message": "",
  "wording": ""
}
```

`data` 里的关键字段：`user_id`（QQ 号）、`nickname`、`card`（群名片）、`role`（`owner` / `admin` / `member`）、
`join_time`、`last_sent_time`、`shut_up_timestamp`、`is_robot`。必填字段是 `group_id`、`user_id`、`nickname`、`role`。

### 1.2 WebSocket 调用

```json
{"action": "get_group_member_list", "params": {"group_id": 100000000, "no_cache": true}, "echo": "req-1"}
```

回包里的 `echo` 会原样带回，用来对请求。

### 1.3 在 NoneBot 里调用（推荐，走已连的 WS）

NoneBot 的 OneBot v11 `Bot` 没有单独的 `get_group_member_list` 方法，直接用 `call_api`：

```python
from nonebot.adapters.onebot.v11 import Bot

GROUP_ID = 100000000

async def fetch_members(bot: Bot) -> list[int]:
    members = await bot.call_api(
        "get_group_member_list",
        group_id=GROUP_ID,
        no_cache=True,           # 需要实时就带上
    )
    return [int(m["user_id"]) for m in members]
```

在事件处理里拿 `bot`：

```python
from nonebot import on_notice
from nonebot.adapters.onebot.v11 import Bot, GroupDecreaseNoticeEvent, GroupIncreaseNoticeEvent

join = on_notice()

@join.handle()
async def _(bot: Bot, event: GroupIncreaseNoticeEvent):
    ...
    members = await bot.call_api("get_group_member_list", group_id=event.group_id, no_cache=True)
```

---

## 2. 怎么做到「实时」

OneBot 不会把成员名单变化整份推过来，所以用「**事件失效 + 定时兜底 + 短缓存**」：

1. **事件驱动（真正实时）**：SnowLuma 支持 `group_increase` / `group_decrease` / `group_admin` / `group_card` / `group_ban` 这些 notice。
   收到任一个就让成员缓存失效，下次用到时再拉。
2. **定时兜底**：每 60 秒拉一次就行，别太频繁（`no_cache=true` 是直连 QQ 拉，频次高容易被限流）。
3. **缓存 TTL**：内存里缓存 30–60 秒，注册校验这种按需场景直接读缓存，过期再拉。

---

## 3. 上报给面板（已有接口）

面板侧对接接口见 `BOT_API.md` 第 2 章：

```
POST /api/v1/internal/qq-bind/sync-members
Authorization: Bearer <bind_secret>        # data/config.json 里的 bind_secret
Content-Type: application/json

{"group_id": 100000000, "members": [123456789, 100000001]}
```

- 面板按名单冻结 / 解冻账号（不在名单就冻结、踢会话）。空数组会被拒绝（`EMPTY_LIST`），拉取失败时**不要**上报空数组。
- 面板现在**不保存**成员名单，所以没有「从面板查群成员」的接口。如果需要，我可以加一个
  `GET /api/v1/internal/group-members?group_id=...`（返回最近一次 sync 上报的快照），说一声就做。
