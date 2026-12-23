# 机器人 ↔ 面板 对接契约

面板对外暴露的内部接口（`/api/v1/internal/*` 与 `/api/v1/bot/*`）都需要 `Authorization: Bearer <bind_secret>`。
`bind_secret` 存在 `data/config.json`，改完即时生效，无需重启。

上线前先在面板 `设置` 里确认 `bind_secret` 非空。

---

## 1. 用户注册确认

```
POST /api/v1/internal/qq-bind/confirm
```

机器人收到群里有人发 **6 位数字** 时调用。

**请求**

```json
{
  "code": "123456",
  "sender_id": 123456789
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `code` | 是 | 用户在注册页拿到的 6 位绑定码 |
| `sender_id` | **是** | 发消息那个人的 QQ 号。面板会拿它和注册时填的 QQ 比对 |

> `sender_id` 也接受 `user_id` / `sender` / `qq` 这几个别名，但值必须给。
> 旧版机器人不传 `sender_id` 会直接 400，这是故意的 —— 缺了它，任何人都能用别人的码。

**成功**

```json
{"success": true, "code": 200, "message": "绑定成功",
 "data": {"username": "xxx", "qq": 123456789, "emby_id": "...", "reused_emby_user": false}}
```

`reused_emby_user=true` 表示 Emby 里本来就有同名用户，这次是复用并重置了密码。

**失败码**

| http | error_code | 含义 | 机器人该怎么做 |
|---|---|---|---|
| 400 | `SENDER_REQUIRED` | 没传 sender_id | 修机器人 |
| 401 | `UNAUTHORIZED` | bind_secret 不对 | 检查配置 |
| 403 | `MISMATCH` | 发码的人 ≠ 注册时填的 QQ | 提示用户用注册时的 QQ 发 |
| 404 | `NOT_FOUND` | 码不存在或过期（30 分钟） | 提示回注册页重新获取 |
| 409 | `ALREADY_USED` | 这个码已经用过了 | 提示已注册成功 |
| 409 | `QQ_TAKEN` | 该 QQ 已经绑过账号 | 提示无需重复注册 |
| 409 | `EMBY_TAKEN` | Emby 账号已被其他面板用户绑定 | 联系管理员 |
| 429 | `RATE_LIMITED` | 同一个 QQ 每分钟最多 5 次 | 提示稍后再试 |
| 502 | `EMBY_FAIL` | Emby 侧建号/改密失败 | 提示稍后再试 |

**机器人侧要求**

- 只在目标群（`100000000`）里匹配
- 只匹配「整条消息就是 6 位数字」，不要匹配聊天里顺带出现的数字
- 每个码只调一次，失败不要自动重试刷接口

---

## 2. 群成员同步

```
POST /api/v1/internal/qq-bind/sync-members
```

机器人定时（建议 5–10 分钟）推送一次完整群成员列表。

**请求**

```json
{
  "group_id": 100000000,
  "members": [123456789, 100000001, 100000002]
}
```

`members` 也接受对象数组：`[{"user_id": 123}, {"qq": 456}]`。
数组元素可以是数字或数字字符串。

**行为**

- QQ 在列表里、且账号是「被同步冻结」的 → 解冻：面板 `active=1` + Emby `IsDisabled=false`
- QQ 不在列表里、且账号当前启用 → 冻结：面板 `active=0` + Emby `IsDisabled=true` + **踢掉正在播放的会话**
- 管理员账号永远不处理
- 管理员手动禁用的账号（`frozen_by_sync=0`）不会被自动解冻
- 面板里没有对应 QQ 的成员直接忽略

**空列表是硬错误**

```json
{"success": false, "code": 400, "error_code": "EMPTY_LIST"}
```

机器人拉群列表失败时**不要**发空数组，面板会拒绝。这是防止一次拉取失败把全站用户冻掉。

**成功**

```json
{"success": true, "code": 200,
 "message": "冻结 1，解冻 0，失败 0",
 "data": {"group_id": 100000000, "checked": 11, "members": 10,
          "frozen": ["username"], "unfrozen": [], "failed": []}}
```

`failed` 里是 Emby 侧操作失败的用户，下一轮同步会自动重试。

**建议触发时机**

- 定时：每 5–10 分钟
- 事件：有人进群 / 退群 / 被踢时立刻同步一次

---

## 2.5 群成员实时获取（面板代拉 OneBot）

面板通过 QQ 网关（SnowLuma / OneBot v11）的 `get_group_member_list` 拉群成员，
对机器人暴露成一个 **走 Cloudflare 的 HTTPS 接口**（面板域名）：

```
GET https://panel.example.com/api/v1/bot/group-members
Authorization: Bearer <bind_secret>
```

（等价路径 `/api/v1/internal/group-members`）

**查询参数**

| 参数 | 必填 | 说明 |
|---|---|---|
| `group_id` | 否 | 群号；留空则用 `config.json` 里的 `qq_group_id` |
| `refresh` | 否 | `1` = 强制绕过缓存，实时向 QQ 拉一次（`no_cache=true`） |

**成功**

```json
{"success": true, "code": 200, "message": "OK",
 "data": {
   "group_id": 100000000,
   "count": 10,
   "qqs": [123456789, 100000001],
   "members": [
     {"user_id": 123456789, "nickname": "昵称", "card": "群名片",
      "role": "owner", "join_time": 1700000000, "last_sent_time": 1700000000,
      "shut_up_timestamp": 0, "is_robot": false, "title": "", "level": "1"}
   ],
   "fetched_at": 1700000000,
   "cached": false,
   "source": "onebot:get_group_member_list"
 }}
```

- 默认缓存 30 秒；`refresh=1` 强制实时拉。
- 想拿纯 QQ 号列表直接用 `data.qqs`，可直接喂给 `POST /api/v1/internal/qq-bind/sync-members`。

**失败码**

| http | error_code | 含义 |
|---|---|---|
| 401 | `UNAUTHORIZED` | bind_secret 不对 |
| 400 | `GROUP_REQUIRED` | 没传 `group_id`，配置里也没有 `qq_group_id` |
| 424 | `ONEBOT_FAIL` | QQ 网关调不通（HTTP 地址错/网关没启动/QQ 未登录） |

**面板侧配置**（`data/config.json`，也可在 `站点设置` 页改）

| 键 | 说明 |
|---|---|
| `onebot_http_url` | QQ 网关 OneBot HTTP 地址，当前 `http://snowluma:3000` |
| `onebot_access_token` | OneBot HTTP 访问令牌（SnowLuma `onebot.json` 里的 `accessToken`） |
| `qq_group_id` | 默认群号，当前 `100000000` |

> 要求：面板容器与 SnowLuma 在同一 docker 网络（compose 已把 `snowluma_default` 挂给面板），
> 且 SnowLuma 的 OneBot HTTP 服务处于启用/监听状态。网关没起来时本接口返回 424 `ONEBOT_FAIL`（用 4xx 是为了让 Cloudflare 透传 JSON，5xx 会被换成 CF 自己的错误页）。

---

## 3. 求片与通知（NoneBot 插件用）

全部接口同样需要 `Authorization: Bearer <bind_secret>`。成功后统一返回 `{"success": true, "code": 200, "message": ..., "data": ...}`。

### 3.1 提交求片

```
POST /api/v1/bot/requests
```

**请求**

```json
{"qq": 123456789, "title": "葬送的芙莉莲", "year": "2023", "kind": "动画",
 "note": "第二季", "nickname": "群昵称", "group_id": 100000000}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `qq` | 是 | 发请求的 QQ 号（10000 ~ 10^12） |
| `title` | 是 | 片名，1–80 字 |
| `year` | 否 | 年份（≤8 字） |
| `kind` | 否 | `剧集` / `电影` / `动画`，默认 `剧集` |
| `note` | 否 | 备注，≤200 字 |
| `nickname` | 否 | 群昵称，长度 ≤40；未绑定面板账号时用它当用户名 |
| `group_id` | 否 | 群号，仅记录在事件里方便机器人区分 |

**行为**

- 不要求 QQ 已绑定面板账号；绑定时记录 `user_id`，未绑定则 `user_id=0`
- 面板会立刻在本地 Emby 搜索片名：命中则直接 `completed`（`matched` 为匹配到的 Emby 条目名），否则 `pending`
- 自动产生一条 `request.<status>` 事件（见 3.4）
- 同一 QQ 对同一片名已有一条 `pending` 时返回 `409 DUP`，`data.request` 里是已有记录
- 每个 QQ 每小时最多提交 10 次，超出 `429 RATE_LIMITED`

**成功响应**

```json
{"success": true, "code": 200, "message": "已提交，入库后会通知你",
 "data": {"request": {"id": 8, "user_id": 3, "username": "群昵称", "qq": 123456789,
   "title": "葬送的芙莉莲", "year": "2023", "kind": "动画", "note": "第二季",
   "status": "pending", "matched": "", "admin_note": "", "source": "qq",
   "created_at": 1766194800, "updated_at": 1766194800}}}
```

**失败码**

| http | error_code | 含义 |
|---|---|---|
| 400 | `BAD_TITLE` / `BAD_KIND` | 片名或类型不合法 |
| 400 | `QQ_INVALID` | QQ 号缺失或不合法 |
| 401 | `UNAUTHORIZED` | bind_secret 不对 |
| 409 | `DUP` | 这个 QQ 已有同名待处理求片 |
| 429 | `RATE_LIMITED` | 提交太频繁 |

### 3.2 查询求片

```
GET /api/v1/bot/requests?qq=&status=&since=&limit=
```

- `qq`：只看某个人的求片
- `status`：`pending` / `completed` / `rejected`
- `since`：只看 `updated_at > since` 的记录（unix 秒），用于增量同步
- `limit`：1–200，默认 50

返回 `data = {"items": [request...], "count": n}`，按 `id` 倒序。

单条查询：`GET /api/v1/bot/requests/{id}` → `data = {"request": {...}}`；不存在返回 `404 NOT_FOUND`。

### 3.3 更新求片状态

```
POST /api/v1/bot/requests/{id}/status
```

```json
{"status": "completed", "matched": "葬送的芙莉莲", "note": "已入库", "operator_qq": 123456789}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `status` | 是 | `pending` / `completed` / `rejected` |
| `matched` | 否 | 完成时对应的 Emby 条目名；省略且未填过时会自动去 Emby 搜 |
| `note` | 否 | 管理员备注（显示在用户求片页和 QQ 通知里），≤200 字 |
| `operator_qq` | 否 | 操作人 QQ。**传了就必须是面板管理员 QQ**，否则 `403 NOT_ADMIN`；不传视为受密钥保护的机器人自身操作 |

只有在状态真的发生变化时才会产生新事件（重复提交同状态不会刷通知）。

### 3.4 事件（用于 QQ 通知）

```
GET /api/v1/bot/events?since=<last_id>&limit=100
GET /api/v1/bot/events?unacked=1
```

```json
{"success": true, "code": 200, "message": "ok",
 "data": {"events": [
   {"id": 12, "type": "request.completed", "request_id": 8, "qq": 123456789,
    "created_at": 1766195000, "delivered": false,
    "data": {"id": 8, "qq": 123456789, "title": "葬送的芙莉莲", "status": "completed", ...}}
 ], "count": 1, "last_id": 12}}
```

- `type` 为 `request.pending` / `request.completed` / `request.rejected`
- `data` 是事件发生时的求片完整快照（同 3.1 的 request 结构）
- 两种消费方式二选一：
  - **游标方式**：记住上次返回的 `last_id`，下次传 `since=last_id`（`last_id` 没有新事件时回显当前游标）
  - **确认方式**：`unacked=1` 拉未确认事件，发完 QQ 消息后调用下面接口确认，避免重复推送
- 事件不会自动过期，建议机器人定期用游标追赶

**确认已投递**

```
POST /api/v1/bot/events/ack
```

```json
{"ids": [12, 13]}
```

或 `{"up_to": 13}`（把所有 id ≤ 13 的未确认事件标为已确认）。

`data = {"acked": n}`。

**NoneBot 插件最小流程**

1. 群消息触发求片命令 → `POST /api/v1/bot/requests`，按返回的 `message` 回复群
2. 定时（比如每 10–30 秒）`GET /api/v1/bot/events?since=last_id` → 对每条事件按 `qq` 私聊或回原群通知，成功后 `POST /api/v1/bot/events/ack {"ids":[...]}` 并更新 `last_id`
3. 管理员在群里审核 → `POST /api/v1/bot/requests/{id}/status`，带 `operator_qq` 校验管理员身份

---

## 4. 管理员侧变化

- 后台「禁用/启用」现在会同步改 Emby 的 `IsDisabled`，禁用时还会踢掉正在播的会话
- 只改面板 `active` 不再出现「面板进不去但 Emby 照样能看」的情况
- Emby 不可达时接口返回 502，且**不做任何更改**（不会出现两边状态不一致）

---

## 5. 已知未做

- `pending_binds` 里的密码仍是明文（确认后立刻清空，过期记录每小时清理一次）。后续可改成加密存储。
- 面板没有「忘记密码」，目前只能管理员重置。
