# HEIMAOのEMBY 用户面板

## 结构
app/main.py          后端（FastAPI，全部 API 在这一个文件里）
app/static/*.html    页面：
                     index 首页 / media 媒体库 / lines 线路 / me 我的 / requests 求片
                     admin 用户管理 / admin-requests 求片管理 / admin-traffic 播放与流量
                     admin-media 下载与云盘 / admin-settings 站点设置 / admin-api 接口说明
                     register 注册 / login 登录
app/static/nav.js    侧边栏（所有页面共用，按 浏览 / 服务 / 管理 分组）+ 主题切换
app/static/common.css 全站样式
app/static/wallpaper.js  动漫壁纸
config.example.json  配置模板（复制成 data/config.json 再填真实值）
data/config.json     配置（Emby地址/密钥/线路/MoonTV/注册开关…改完即时生效，不用重建；管理页可在线改）
data/panel.db        用户数据库（SQLite，密码 bcrypt 存储）
docs/群聊成员API.md   QQ 群成员接口的调研笔记（QQ 网关 OneBot v11 直连方式）
BOT_API.md           对外 /api/v1/* 接口契约（QQ 注册机器人 + 求片插件）
data/ 与 *.bak-* 已写进 .gitignore，**不会**进版本库（里面有密钥和用户数据）

## 主要接口
/api/home /api/library /api/lines(?force=true) /api/site
/api/auth/login /api/auth/logout /api/me /api/me/watch-stats
/api/me/password(改密,同步Emby) /api/me/unbind-emby /api/me/bind-emby
/api/register/init /api/register/status /api/v1/internal/qq-bind/confirm(机器人)
/api/me/requests(GET/POST) /api/admin/requests /api/admin/requests/{id}/status
/api/v1/bot/*（QQ 机器人求片 + 事件通知，契约见 BOT_API.md）
/api/v1/bot/group-members（实时 QQ 群成员：面板代调 OneBot get_group_member_list，可走 CF 访问）
/api/v1/internal/group-members（同上，内部路径）
/api/admin/users /api/admin/users/{id}/toggle
/api/admin/settings(GET/POST)
/api/me/traffic /api/admin/traffic /api/admin/traffic/trend /api/admin/traffic/live

## 流量统计怎么来的
宿主机 nft 那套（emby-traffic.service）已废弃：反代之后 Emby 的出口全是 127.0.0.1，
按 IP 归属只会把所有人的流量堆到一个桶里。现在改成面板直接读 nginx 访问日志：
- compose 里把两个站点的 access.log 目录只读挂进容器 → /nginx-logs/emby、/nginx-logs/dm
- 面板后台循环（app/main.py 的 traffic_log_loop）增量读日志，按 `$body_bytes_sent` 累加真实字节
- 归属顺序：query 的 DeviceId → Emby /Devices；api_key/Token → /Auth/Keys；
  PlaySessionId → /Sessions（HLS 分片没有 DeviceId）；兜底用 XFF 真实客户端 IP
- 认不出的记到「未识别」桶，不再伪造到某个用户名下
- 进度保存在 data/traffic_log_state.json（按 inode + offset 增量，重启不重复计数）
- 想换站点只改 compose 的挂载和 `TRAFFIC_LOG_DIRS`

## 快速开始
```bash
cp config.example.json data/config.json     # 填 Emby 地址 / api_key / 线路 / bind_secret 等
# frps/frps.toml 里的 auth.token 换成自己的随机串（不用金币隧道可整段删掉 compose 里的 frps 服务）
# 可选：在 .env 里写 EMBY_LOG_DIR / DM_LOG_DIR 指向自己 nginx 站点的 access.log 目录
# 可选：不用 SnowLuma 就删掉 docker-compose.override.yml（否则会因找不到 snowluma_default 网络报错）
docker compose up -d --build               # 首次启动会在日志里打印初始管理员密码（或设 PANEL_ADMIN_PASSWORD）
```
默认监听 `8084`（面板）和 `7100`（frps 控制端口）。

## 改完代码怎么生效
cd /root/emby-lite && docker compose up -d --build

## QQ 群成员接口（给 QQ 注册机器人 / 求片插件）
```
GET /api/v1/bot/group-members?group_id=100000000&refresh=1
Authorization: Bearer <bind_secret>
```
- 面板读 data/config.json 的 `onebot_http_url` / `onebot_access_token`，去调 QQ 网关（SnowLuma 等 OneBot v11 实现）
  的 `POST /get_group_member_list`，把结果整理成 `{group_id,count,qqs,members,fetched_at,cached}` 返回。
- `group_id` 可省略，默认 `qq_group_id`；`refresh=1` 绕过 30 秒缓存强制实时拉。
- 网关出错返回 `424 ONEBOT_FAIL`（用 4xx 而不是 502：Cloudflare 会把 5xx 替换成自己的错误页，JSON body 就看不见了）。
- 面板容器需要和 QQ 网关在同一个 docker 网络（`docker-compose.override.yml` 里把 emby-lite 挂到 external 网络 `snowluma_default`；
  换网关时改 `networks` 与 `onebot_http_url` 即可）。
- 管理页「接口说明」(/admin-api.html) 上有在线测试按钮；完整契约见 BOT_API.md 第 2.5 节。

## 只改配置（config.json）
不用重建，保存即生效。

## 金币数据链路（frp 反向隧道）
NAS(仅公网IPv6) --frpc--> VPS:7100(emby-lite-frps容器, token+TLS) --> compose内网 frps:9201 --> 面板 /api/coins
- frps 配置: frps/frps.toml（控制端口 7100 与系统里 7000 的 systemd frps 互不相干）
- NAS 侧 frpc: localPort 填金币插件端口, remotePort 9201
- 面板取数: data/config.json 的 coin_api_url=http://frps:9201，插件接口 GET /api/coins/query?user_id=QQ → {coins: n}

## 备注
- 手机端：侧边栏自动变底部导航（≤820px）
- 初始管理员密码不再硬编码：新库用环境变量 PANEL_ADMIN_PASSWORD，否则随机生成打印到容器日志
- 页壳缓存 8 秒、静态资源按版本号缓存 1 小时，登录/注册/管理接口有限流（登录 15次/5分钟/IP，注册 5次/小时/IP）
- 观看记录显示最近 5 条播放历史
- 流量为 nginx 日志里的真实发送字节（见上），暂停时几乎不产生流量
- 管理页仅管理员可进（非管理员跳转首页），后台按模块拆成 5 个独立页面
- 跳页体验：页壳 `private, max-age=8`，`common.css` / `nav.js` / `wallpaper.js` 走 `?v=N` 版本号 + 1 小时缓存；悬停菜单即预取下一页；侧栏先按 sessionStorage 缓存的第一帧画出来再后台刷新；同一标签页复用同一张壁纸；支持 View Transitions 的浏览器换页只有内容区淡入、侧栏保持不动

## 本地地址
http://127.0.0.1:8084  （面板）
http://172.17.0.1:8096 （Emby API，容器内走这个最快）
数据源：Emby 容器(host网络) + anibt.net 放送表（5分钟缓存，后台刷新）
