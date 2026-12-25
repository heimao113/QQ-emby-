"""HEIMAO EMBY 轻量面板 — FastAPI 单文件后端"""
import json, os, re, sqlite3, time, hmac, hashlib, secrets, asyncio, threading, ipaddress, shutil
import urllib.parse as urlparse
from pathlib import Path
from typing import Optional
import httpx
import bcrypt
from fastapi import FastAPI, Request, Response, Query, HTTPException
from fastapi.responses import JSONResponse, FileResponse

BASE = Path(__file__).resolve().parent
DATA = os.environ.get("DATA_DIR", "/data")
CONF_PATH = Path(DATA) / "config.json"
DB_PATH = Path(DATA) / "panel.db"

DEFAULT_CONF = {
    "site_name": "Emby 面板",
    "secret": secrets.token_hex(32),
    "bind_secret": "",
    "admin_username": "admin",
    # 只是首次启动（没有 data/config.json）时的兜底值；
    # 真实配置放 data/config.json（不进版本库），管理页「站点设置」也能改。
    "emby_api_base": "http://emby:8096",
    "emby_public_base": "https://emby.example.com",
    "emby_api_key": "",
    "emby_template_user_id": "",
    "lines": [
        {"name": "直连", "url": "https://emby.example.com"},
    ],
    "moontv_url": "",
    "moontv_desc": "",
    "lines_notice": "💡 **请使用各设备支持的 Emby 客户端播放** · 服务器地址选上方线路，端口一律填 **443**",
    "coin_api_url": "",
    "coin_api_secret": "",
    "register_enabled": True,
    "demo": False,
}

def conf() -> dict:
    c = dict(DEFAULT_CONF)
    if CONF_PATH.exists():
        try: c.update(json.loads(CONF_PATH.read_text(encoding="utf-8")))
        except Exception: pass
    return c

def save_conf_partial(patch: dict):
    c = {}
    if CONF_PATH.exists():
        try: c = json.loads(CONF_PATH.read_text(encoding="utf-8"))
        except Exception: pass
    c.update(patch)
    CONF_PATH.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")

def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE, pass_hash TEXT,
        qq INTEGER, emby_id TEXT DEFAULT '', emby_username TEXT DEFAULT '',
        active INTEGER DEFAULT 1, is_admin INTEGER DEFAULT 0, created_at INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS pending_binds(
        code TEXT PRIMARY KEY, qq INTEGER, username TEXT, password TEXT,
        status TEXT DEFAULT 'pending', created_at INTEGER, expires_at INTEGER)""")
    con.execute("""CREATE TABLE IF NOT EXISTS traffic(
        ymd TEXT, emby_id TEXT, bytes INTEGER DEFAULT 0,
        PRIMARY KEY(ymd, emby_id))""")
    con.execute("""CREATE TABLE IF NOT EXISTS requests(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT,
        title TEXT, year TEXT, kind TEXT, note TEXT,
        status TEXT DEFAULT 'pending', matched TEXT DEFAULT '',
        created_at INTEGER, updated_at INTEGER)""")
    # 求片事件流：QQ 机器人（NoneBot 插件）靠它做「已受理 / 已入库」通知。
    # request_id + type 不做唯一约束，管理员反复改状态本来就是多条通知。
    con.execute("""CREATE TABLE IF NOT EXISTS request_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, request_id INTEGER, type TEXT,
        qq INTEGER, data TEXT, created_at INTEGER, delivered_at INTEGER DEFAULT 0)""")
    # 迁移：求片记录带上 QQ 与来源，方便机器人在群里回消息
    rcols = {r[1] for r in con.execute("PRAGMA table_info(requests)")}
    for col, ddl in (("qq", "ALTER TABLE requests ADD COLUMN qq INTEGER"),
                     ("source", "ALTER TABLE requests ADD COLUMN source TEXT DEFAULT 'web'"),
                     ("admin_note", "ALTER TABLE requests ADD COLUMN admin_note TEXT DEFAULT ''")):
        if col not in rcols:
            try:
                con.execute(ddl)
            except sqlite3.OperationalError:
                pass
    # 迁移：标记「被群成员同步自动冻结」的用户。管理员手动禁用的账号
    # 不能被下一次同步悄悄解冻，所以两者必须区分开。
    cols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
    if "frozen_by_sync" not in cols:
        try:
            con.execute("ALTER TABLE users ADD COLUMN frozen_by_sync INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # 并发连接同时迁移，另一个已经加上了
    # 迁移：是否允许查看标记为隐藏的线路（管理员始终可以看）
    if "can_view_hidden_lines" not in cols:
        try:
            con.execute("ALTER TABLE users ADD COLUMN can_view_hidden_lines INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
    # 一个 QQ 只能绑一个面板账号，代码里的先查后插在并发下不可靠，交给唯一索引兜底
    try:
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_qq ON users(qq) WHERE qq IS NOT NULL")
    except sqlite3.IntegrityError:
        print("[db] 警告：users.qq 存在重复数据，唯一索引未创建", flush=True)
    except sqlite3.OperationalError:
        pass
    con.commit()   # DDL 不提交的话，连接关闭时会回滚
    return con

def now() -> int: return int(time.time())

def seed_admin():
    con = db()
    a = conf()["admin_username"]
    if not con.execute("SELECT 1 FROM users WHERE username=?", (a,)).fetchone():
        # 初始密码：环境变量 PANEL_ADMIN_PASSWORD 优先，否则随机生成并打印到容器日志
        pw = os.environ.get("PANEL_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        h = bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()
        con.execute("INSERT INTO users(username,pass_hash,qq,is_admin,active,created_at,emby_username) VALUES(?,?,?,?,1,?,?)",
                    (a, h, None, 1, now(), a))
        con.commit()
        print(f"[init] 管理员 {a} 初始密码: {pw}（请尽快登录修改）", flush=True)
    con.close()

seed_admin()

# ---------- 简易滑动窗口限流（进程内，够用） ----------
_rl: dict = {}
_rl_lock = threading.Lock()

def rate_limit(key: str, limit: int, window: int) -> bool:
    t = now()
    with _rl_lock:
        hits = [x for x in _rl.get(key, []) if t - x < window]
        hits.append(t)
        _rl[key] = hits
        return len(hits) <= limit

def _trusted_peer(host: str) -> bool:
    """只有内网/回环来的连接才可能是反向代理。
    8084 直接对公网开放，无条件信 XFF 等于把限流交给攻击者自定义。"""
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return False

def client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "?"
    if _trusted_peer(peer):
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
    return peer

# ---------- 会话 Cookie ----------
def verify_password(password: str, stored: str) -> bool:
    """兼容两种格式：bcrypt($2x$...) 与 Twilight 的 PBKDF2(salt$iter$hex)"""
    try:
        if stored.startswith(("$2a$", "$2b$", "$2y$")):
            return bcrypt.checkpw(password.encode(), stored.encode())
        m = re.fullmatch(r"([^$]+)\$(\d+)\$([0-9a-f]{64})", stored)
        if m:
            salt, iters, target = m.group(1).encode(), int(m.group(2)), m.group(3)
            dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iters, dklen=32)
            return hmac.compare_digest(dk.hex(), target)
    except Exception:
        return False
    return False

def sign(v: str) -> str:
    s = conf()["secret"].encode()
    return hmac.new(s, v.encode(), hashlib.sha256).hexdigest()[:32]

def make_cookie(uid: int) -> str:
    payload = f"{uid}.{now()}"
    return f"{payload}.{sign(payload)}"

def read_cookie(cookie: str) -> Optional[int]:
    if not cookie: return None
    parts = cookie.rsplit(".", 1)
    if len(parts) != 2 or sign(parts[0]) != parts[1]: return None
    try:
        uid, ts = parts[0].split(".")
        if now() - int(ts) > 86400 * 30: return None
        return int(uid)
    except Exception: return None

def current_user(request: Request):
    uid = read_cookie(request.cookies.get("panel_session", ""))
    if uid is None: return None
    con = db()
    u = con.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    con.close()
    return u

def can_view_all_lines(u) -> bool:
    """管理员和获得授权的用户可以看到标记为隐藏的线路"""
    if not u: return False
    try:
        extra = bool(u["can_view_hidden_lines"])
    except (KeyError, IndexError):
        extra = False
    return bool(u["is_admin"] or extra)

def visible_lines(lines, u):
    if can_view_all_lines(u): return lines
    return [l for l in lines if not l.get("hidden")]

# ---------- 放送表(anibt 数据源, 后台静默刷新 + 原子缓存防空) ----------
_sched = {"ts": 0, "data": None}
ANIBT_URL = "https://anibt.net/"
_ANIBT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://anibt.net/",
}
_RE_DAY_SPLIT = re.compile(r'(?=<section id="day-\d{4}-\d{2}-\d{2}")')
_RE_DAY_ID = re.compile(r'id="day-(\d{4}-\d{2}-\d{2})"')
_RE_STICKER = re.compile(r'class="anibt-poster-sticker"')
_RE_STICKER_VAL = re.compile(r'>\s*<span class="sticker[^"]*">([^<]{1,20})</span>')
_RE_TITLE = re.compile(r'<h3 class="anibt-poster-title[^"]*"[^>]*>\s*([^<]+?)\s*</h3>')
_RE_TITLE_ALT = re.compile(r'<h3[^>]*title="([^"]+)"')
_RE_HREF = re.compile(r'anibt-poster-title-link"\s+href="(/anime/\d+)"')
_RE_EP = re.compile(r'anibt-poster-episode-long">第(\d+)集')
_RE_SUB = re.compile(r'anibt-poster-subtitle"><span[^>]*>([^<]+)</span>')
_RE_IMG = re.compile(r'<img[^>]+(?:data-src|src)="([^"]+)"')

def scrape_schedule() -> dict:
    last_err = None
    for attempt in range(3):
        try:
            r = httpx.get(ANIBT_URL, timeout=20, headers=_ANIBT_HEADERS, follow_redirects=True)
            r.raise_for_status()
            if len(r.text) < 30000:
                raise RuntimeError(f"页面过短({len(r.text)}b)，疑似反爬拦截")
            parsed = parse_anibt_schedule(r.text)
            if not parsed.get("week"):
                raise RuntimeError("anibt 解析结果为空，保留旧缓存")
            return parsed
        except Exception as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"anibt 抓取失败(3次): {last_err}")

def parse_anibt_schedule(raw: str) -> dict:
    import html as _html
    week = []
    parts = _RE_DAY_SPLIT.split(raw)
    for part in parts[1:]:
        dm = _RE_DAY_ID.search(part)
        if not dm: continue
        shows = []
        for m in _RE_STICKER.finditer(part):
            sm = _RE_STICKER_VAL.match(part[m.end():m.end()+160])
            sticker = sm.group(1).strip() if sm else ""
            seg = part[m.end():m.end()+4000]
            mt = _RE_TITLE.search(seg) or _RE_TITLE_ALT.search(seg)
            if not mt: continue
            href = _RE_HREF.search(seg)
            ep = _RE_EP.search(seg)
            sub = _RE_SUB.search(seg)
            before = part[max(0, m.start()-1800):m.start()]
            imgs = _RE_IMG.findall(before)
            shows.append({"time": sticker if re.match(r'\d{2}:\d{2}$', sticker) else None,
                          "title": _html.unescape(mt.group(1)).strip(),
                          "subtitle": _html.unescape(sub.group(1)).strip() if sub else "",
                          "cover": imgs[-1] if imgs else "",
                          "url": "https://anibt.net" + href.group(1) if href else "",
                          "episode": int(ep.group(1)) if ep else None})
        if shows:
            seen, dedup = set(), []
            for s in sorted(shows, key=lambda x: (x["time"] or "99:99")):
                key = re.sub(r"\s+", "", s["title"])
                if key in seen: continue
                seen.add(key)
                dedup.append(s)
            week.append({"date": dm.group(1), "count": len(dedup), "shows": dedup})
    week.sort(key=lambda d: d["date"])
    return {"week": week, "fetched_at": now()}

SCHED_FILE = Path(DATA) / "schedule_cache_v2.json"
_sched_lock = threading.Lock()

def _refresh_schedule():
    with _sched_lock:
        try:
            fresh = scrape_schedule()
            if fresh and fresh.get("week"):
                _sched["data"] = fresh
                _sched["ts"] = now()
                try:
                    tmp = SCHED_FILE.with_suffix(".tmp")
                    tmp.write_text(json.dumps(fresh, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, SCHED_FILE)
                except Exception:
                    pass
        except Exception:
            pass  # 保留旧数据，下次到期再试

def get_schedule():
    has_cache = bool(_sched["data"]) or SCHED_FILE.exists()
    if now() - _sched["ts"] > 300 or not _sched["data"]:
        if has_cache:
            # 有旧数据：立即返回，后台静默刷新，请求零阻塞
            if not _sched_lock.locked():
                threading.Thread(target=_refresh_schedule, daemon=True).start()
            if not _sched["data"]:
                try: _sched["data"] = json.loads(SCHED_FILE.read_text(encoding="utf-8"))
                except Exception: pass
        else:
            _refresh_schedule()
            if not _sched["data"]: raise RuntimeError("anibt 首次抓取失败")
    return _sched["data"]

# ---------- 线路测速 ----------
_lat = {"ts": 0, "data": None}
LINES_FILE = Path(DATA) / "lines_cache.json"

def _load_lines_cache():
    if _lat["data"]: return
    try:
        d = json.loads(LINES_FILE.read_text(encoding="utf-8"))
        _lat["data"], _lat["ts"] = d.get("data"), d.get("ts", 0)
    except Exception:
        pass

def _save_lines_cache():
    try:
        LINES_FILE.write_text(json.dumps({"ts": _lat["ts"], "data": _lat["data"]}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass

async def probe_lines():
    c = conf()
    async with httpx.AsyncClient(timeout=6, verify=False) as cli:
        async def one(line):
            try:
                t = time.perf_counter()
                r = await cli.get(line["url"], follow_redirects=False)
                ms = int((time.perf_counter() - t) * 1000)
                return {**line, "ms": ms, "ok": True}
            except Exception:
                return {**line, "ms": None, "ok": False}
        return await asyncio.gather(*[one(l) for l in c["lines"]])

async def get_lines(force=False):
    """仅手动（force=True）探测；平时只读缓存，绝不自动测速"""
    if not force:
        return _lat["data"]
    _lat["data"] = await probe_lines()
    _lat["ts"] = now()
    _save_lines_cache()
    return _lat["data"]

# ---------- Emby ----------
async def emby_get(path: str):
    c = conf()
    sep = "&" if "?" in path else "?"
    async with httpx.AsyncClient(timeout=10) as cli:
        r = await cli.get(f"{c['emby_api_base'].rstrip('/')}{path}{sep}api_key={c['emby_api_key']}")
    r.raise_for_status()
    return r.json()

async def emby_set_password(emby_id: str, new_password: str):
    """管理员密钥直接改密（无需旧密码）"""
    c = conf()
    async with httpx.AsyncClient(timeout=10) as cli:
        r = await cli.post(f"{c['emby_api_base'].rstrip('/')}/emby/Users/{emby_id}/Password",
                           params={"api_key": c["emby_api_key"]},
                           json={"Id": emby_id, "NewPw": new_password})
    r.raise_for_status()

async def emby_create_user(username: str, password: str):
    c = conf()
    base = c["emby_api_base"].rstrip("/")
    key = c["emby_api_key"]
    async with httpx.AsyncClient(timeout=10) as cli:
        r = await cli.post(f"{base}/emby/Users/New", params={"api_key": key}, json={"Name": username})
        r.raise_for_status()
        uid = r.json()["Id"]
        try:
            tpl = await cli.get(f"{base}/emby/Users/{c['emby_template_user_id']}", params={"api_key": key})
            tpl.raise_for_status()
            policy = dict(tpl.json().get("Policy") or {})
            policy["IsDisabled"] = False
            await cli.post(f"{base}/emby/Users/{uid}/Policy", params={"api_key": key}, json=policy)
            await cli.post(f"{base}/emby/Users/{uid}/Password", params={"api_key": key},
                           json={"Id": uid, "NewPw": password})
        except Exception as e:
            # 不再静默：密码没设上的话用户根本登不进 Emby，但面板会显示注册成功
            print(f"[开户] {username} 模板策略/密码设置失败: {type(e).__name__}: {e}", flush=True)
    return uid

async def emby_find_user_by_name(username: str):
    """按用户名找 Emby 用户（Emby 的用户名唯一性只在服务端保证）"""
    try:
        users = await emby_get("/emby/Users")
    except Exception:
        return None
    for u in users:
        if (u.get("Name") or "").strip().lower() == username.strip().lower():
            return u
    return None

async def emby_set_disabled(emby_id: str, disabled: bool):
    """启用/禁用 Emby 账号。IsDisabled 是 Emby 自己的封禁位，面板的 active 管不到客户端。"""
    c = conf()
    base = c["emby_api_base"].rstrip("/")
    async with httpx.AsyncClient(timeout=10) as cli:
        r = await cli.get(f"{base}/emby/Users/{emby_id}", params={"api_key": c["emby_api_key"]})
        r.raise_for_status()
        policy = dict(r.json().get("Policy") or {})
        policy["IsDisabled"] = bool(disabled)
        r2 = await cli.post(f"{base}/emby/Users/{emby_id}/Policy",
                            params={"api_key": c["emby_api_key"]}, json=policy)
        r2.raise_for_status()

async def _emby_delete_user_quiet(emby_id: str):
    """开户失败回滚用：删掉刚建的 Emby 账号，失败不抛"""
    try:
        c = conf()
        async with httpx.AsyncClient(timeout=10) as cli:
            await cli.delete(f"{c['emby_api_base'].rstrip('/')}/emby/Users/{emby_id}",
                             params={"api_key": c["emby_api_key"]})
    except Exception:
        pass

async def emby_kick_user(emby_id: str) -> int:
    """把该用户正在播放的会话停掉（尽力而为，失败不影响主流程）"""
    c = conf()
    base = c["emby_api_base"].rstrip("/")
    try:
        sessions = await emby_get("/emby/Sessions")
    except Exception:
        return 0
    kicked = 0
    async with httpx.AsyncClient(timeout=8) as cli:
        for s in sessions:
            if s.get("UserId") != emby_id or not s.get("Id"):
                continue
            try:
                await cli.post(f"{base}/emby/Sessions/{s['Id']}/Playing/Stop",
                               params={"api_key": c["emby_api_key"]})
                kicked += 1
            except Exception:
                pass
    return kicked

# ---------- 流量统计（nginx access.log 真实字节） ----------
# 旧实现有两套，全都不准：
#   1) 面板内「码率 × 采样间隔」估算 —— 只是估算，暂停/跳播/多端都对不上；
#   2) 宿主机 nft 按 sport 8096 计字节 —— 反代之后 Emby 的出站目的地址是 127.0.0.1，
#      只能统计出一个桶，再按「猜 IP」归属，结果 78GB 全记到了管理员头上。
# 现在改成读 1Panel/openresty 的 access.log：一行就是一次真实请求，
# $body_bytes_sent 是实际发出的字节数，按下面的顺序归属到 Emby 用户：
#   query 里的 DeviceId → /emby/Devices 的 ReportedDeviceId
#   query 里的 api_key / X-Emby-Token → /emby/Auth/Keys 的 AccessToken
#   query 里的 PlaySessionId → /emby/Sessions（HLS 分片没有 DeviceId）
#   最后兜底用 XFF 首段真实客户端 IP 匹配会话。都认不出的进「未识别」桶。

TRAFFIC_LOG_DIRS = [p.strip() for p in os.environ.get(
    "TRAFFIC_LOG_DIRS", "/nginx-logs/emby,/nginx-logs/dm").split(",") if p.strip()]
TRAFFIC_LIVE_PATH = Path(DATA) / "traffic_live.json"
TRAFFIC_STATE_PATH = Path(DATA) / "traffic_log_state.json"
UNKNOWN_EID = "__unknown__"

_LINE_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<ts>[^\]]+)\] "(?P<req>[^"]*)" (?P<status>\d{3}) (?P<size>\d+|-)'
    r'(?: "[^"]*" "[^"]*"(?: "(?P<xff>[^"]*)")?)?')
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}


def _parse_access_line(line: str):
    """解析一行 nginx main 格式日志 → (ymd, uri, bytes, client_ip)，失败返回 None"""
    m = _LINE_RE.match(line)
    if not m:
        return None
    try:
        nbytes = int(m.group("size"))
    except (TypeError, ValueError):
        nbytes = 0
    ts = m.group("ts") or ""
    try:
        day, rest = ts.split("/", 1)
        mon, rest = rest.split("/", 1)
        year = rest.split(":", 1)[0]
        ymd = f"{int(year):04d}-{_MONTHS[mon]:02d}-{int(day):02d}"
    except Exception:
        ymd = time.strftime("%Y-%m-%d")
    uri = (m.group("req") or "").split(" ")[1:2]
    uri = uri[0] if uri else ""
    xff = (m.group("xff") or "").split(",")[0].strip()
    return ymd, uri, nbytes, (xff if xff and xff != "-" else m.group("ip"))


def _qs(uri: str) -> dict:
    if "?" not in uri:
        return {}
    out = {}
    for k, v in urlparse.parse_qsl(uri.partition("?")[2], keep_blank_values=False):
        if k not in out:
            out[k] = v
    return out


# 归属映射：每 60s 从 Emby 刷新一次，进程内复用
_tm = {"device": {}, "token": {}, "play": {}, "ip": {}, "updated": 0.0}
_traffic_err_ts = 0.0


async def _traffic_maps(force: bool = False):
    global _traffic_err_ts
    if not force and time.time() - _tm["updated"] < 60:
        return
    dev, tok, play, ipm = {}, {}, {}, {}

    async def safe(path):
        try:
            return await emby_get(path)
        except Exception as e:
            t = time.time()
            if t - _traffic_err_ts >= 120:
                _traffic_err_ts = t
                print(f"[流量] 刷新 Emby 映射失败 {path}: {type(e).__name__}: {e}", flush=True)
            return None

    sessions, devices, keys = await asyncio.gather(
        safe("/emby/Sessions"), safe("/emby/Devices"), safe("/emby/Auth/Keys"))
    ts = time.time()
    for s in (sessions or []):
        uid = s.get("UserId") or ""
        if not uid:
            continue
        if s.get("DeviceId"):
            dev[s["DeviceId"]] = uid
        if s.get("PlaySessionId"):
            play[s["PlaySessionId"]] = [uid, ts]
        ip = _session_ip(s)
        if ip:
            ipm[ip] = uid
    for d in ((devices or {}).get("Items") or []):
        uid = d.get("LastUserId") or ""
        if not uid:
            continue
        if d.get("ReportedDeviceId"):
            dev[d["ReportedDeviceId"]] = uid
        if d.get("IpAddress"):
            ipm[d["IpAddress"]] = uid
    for k in ((keys or {}).get("Items") or []):
        uid = k.get("UserId") or ""
        if not uid or uid == "0":
            continue
        if k.get("AccessToken"):
            tok[k["AccessToken"]] = uid
        if k.get("ReportedDeviceId"):
            dev[k["ReportedDeviceId"]] = uid
    # 播放会话映射只保留 7 天，避免无限增长
    for psid in [p for p, v in play.items() if ts - v[1] > 7 * 86400]:
        play.pop(psid, None)
    _tm.update({"device": dev, "token": tok, "play": play, "ip": ipm, "updated": ts})


_PANEL_KEY_CACHE = {"v": "", "ts": 0.0}


def _panel_api_key() -> str:
    """面板自己的 Emby API Key（缓存 60s：逐行解析时不能反复读 config.json）"""
    if time.time() - _PANEL_KEY_CACHE["ts"] > 60:
        _PANEL_KEY_CACHE["v"] = (conf().get("emby_api_key") or "")
        _PANEL_KEY_CACHE["ts"] = time.time()
    return _PANEL_KEY_CACHE["v"]


def _traffic_eid(uri: str, client_ip: str):
    """把一次请求归属到 Emby 用户 id，认不出来就返回 __unknown__；面板自己调 Emby 的请求返回 None 直接跳过"""
    q = _qs(uri)
    panel_key = _panel_api_key()
    if panel_key:
        for k in ("api_key", "X-Emby-Token", "X-MediaBrowser-Token", "ApiKey"):
            if q.get(k) == panel_key:
                return None
    if q.get("DeviceId"):
        eid = _tm["device"].get(q["DeviceId"])
        if eid:
            return eid
    for k in ("api_key", "X-Emby-Token", "X-MediaBrowser-Token", "ApiKey"):
        if q.get(k):
            eid = _tm["token"].get(q[k])
            if eid:
                return eid
    if q.get("PlaySessionId"):
        e = _tm["play"].get(q["PlaySessionId"])
        if e and time.time() - e[1] < 7 * 86400:
            return e[0]
    if client_ip:
        eid = _tm["ip"].get(client_ip)
        if eid:
            return eid
    return UNKNOWN_EID


def _traffic_sources():
    return [os.path.join(d, "access.log") for d in TRAFFIC_LOG_DIRS]


def _traffic_load_state() -> dict:
    try:
        return json.loads(TRAFFIC_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _traffic_save_state(st: dict):
    try:
        tmp = TRAFFIC_STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, TRAFFIC_STATE_PATH)
    except Exception as e:
        print(f"[流量] 保存读取位置失败: {type(e).__name__}: {e}", flush=True)


def _read_new_bytes(path: str, st: dict):
    """增量读取；inode 变化（轮转）或文件变短（截断）时从头读"""
    try:
        s = os.stat(path)
    except OSError:
        return b"", False
    ino = f"{s.st_dev}:{s.st_ino}"
    prev = st.get(path) or {}
    off = 0
    if prev.get("ino") == ino and 0 <= int(prev.get("off") or 0) <= s.st_size:
        off = int(prev.get("off") or 0)
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read()
    cut = data.rfind(b"\n")
    if cut < 0:
        return b"", True   # 只有半行，等下次
    st[path] = {"ino": ino, "off": off + cut + 1}
    return data[:cut + 1], True


def _traffic_flush(pairs: dict):
    if not pairs:
        return
    con = db()
    for (ymd, eid), b in pairs.items():
        con.execute("""INSERT INTO traffic(ymd,emby_id,bytes) VALUES(?,?,?)
                       ON CONFLICT(ymd,emby_id) DO UPDATE SET bytes=bytes+?""",
                    (ymd, eid, b, b))
    con.commit()
    con.close()


def _traffic_names() -> dict:
    try:
        con = db()
        rows = con.execute("SELECT emby_id, username FROM users WHERE emby_id!=''").fetchall()
        con.close()
        return {r["emby_id"]: r["username"] for r in rows}
    except Exception:
        return {}


_speed_win: dict = {}     # eid -> [(ts, bytes)]，5 秒滑动窗口
_last_seen: dict = {}     # eid -> 最近一次产生流量的 unix 时间


def traffic_live_read() -> dict:
    """读面板自己写的实时文件；调用方统一从这里取速度/最近活跃"""
    try:
        d = json.loads(TRAFFIC_LIVE_PATH.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            raise ValueError("bad live json")
        return d
    except Exception:
        return {}


async def traffic_log_loop():
    """常驻循环：增量读 nginx 日志 → 归属用户 → 累加每日流量 + 实时速度"""
    global _last_seen
    print(f"[流量] 数据源 {TRAFFIC_LOG_DIRS}（文件 {_traffic_sources()}）", flush=True)
    state = _traffic_load_state()
    first = not state.get("initialized")
    try:
        prev = traffic_live_read()
        _last_seen = {k: int(v) for k, v in (prev.get("last_seen") or {}).items()}
    except Exception:
        _last_seen = {}
    if first:
        # 旧口径的数字全是错的（nft 反代塌缩 + 码率估算），从零重建
        try:
            con = db()
            con.execute("DELETE FROM traffic")
            con.commit()
            con.close()
            print("[流量] 首次启动：清空旧的估算数据，按 access.log 全量重建", flush=True)
        except Exception as e:
            print(f"[流量] 清空旧数据失败: {type(e).__name__}: {e}", flush=True)
    err_ts = 0.0
    while True:
        try:
            await _traffic_maps()
            batch_ts = time.time()
            pairs: dict = {}
            found = []
            for path in _traffic_sources():
                chunk, ok = _read_new_bytes(path, state)
                if ok:
                    found.append(path)
                if not chunk:
                    continue
                for raw in chunk.split(b"\n"):
                    if not raw:
                        continue
                    parsed = _parse_access_line(raw.decode("utf-8", "replace"))
                    if not parsed:
                        continue
                    ymd, uri, nbytes, cip = parsed
                    if nbytes <= 0:
                        continue
                    eid = _traffic_eid(uri, cip)
                    if not eid:
                        continue
                    key = (ymd, eid)
                    pairs[key] = pairs.get(key, 0) + nbytes
                    # 首次全量回填不参与实时速度，否则历史流量会在界面上炸出一个尖峰
                    if not first and eid != UNKNOWN_EID:
                        _speed_win.setdefault(eid, []).append((batch_ts, nbytes))
                        _last_seen[eid] = int(batch_ts)
            if pairs:
                await asyncio.to_thread(_traffic_flush, pairs)
            cutoff = batch_ts - 5
            speeds = {}
            for eid in list(_speed_win):
                lst = [x for x in _speed_win[eid] if x[0] >= cutoff]
                if lst:
                    _speed_win[eid] = lst
                    speeds[eid] = int(sum(b for _, b in lst) / 5)
                else:
                    _speed_win.pop(eid, None)
            live = {
                "ts": int(batch_ts),
                "speed": speeds,
                "total_speed": sum(v for k, v in speeds.items() if k != UNKNOWN_EID),
                "names": _traffic_names(),
                "last_seen": dict(_last_seen),
                "source": "nginx-access-log",
                "logs": found,
            }
            tmp = TRAFFIC_LIVE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(live, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, TRAFFIC_LIVE_PATH)
            if not state.get("initialized"):
                state["initialized"] = True
            _traffic_save_state(state)
            first = False
        except Exception as e:
            t = time.time()
            if t - err_ts >= 60:
                err_ts = t
                print(f"[流量] 循环异常: {type(e).__name__}: {e}", flush=True)
        await asyncio.sleep(3)


def traffic_where(emby_id: str = None):
    ymd = time.strftime("%Y-%m-%d")
    wk = time.strftime("%Y-%m-%d", time.localtime(time.time() - 6 * 86400))
    return ymd, wk


def traffic_since(days: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - (days - 1) * 86400))

# ---------- FastAPI ----------
app = FastAPI(docs_url=None, redoc_url=None)

_bg_tasks: set = set()   # 持有强引用，避免后台任务被 GC 回收

def _spawn(coro):
    t = asyncio.create_task(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)

@app.on_event("startup")
async def _start_traffic_loop():
    # 流量统计：容器内读 nginx access.log（见 traffic_log_loop），不再依赖宿主机 nft
    pending = _dl_load()
    try:
        conc = int((conf().get("dl_concurrency") or 3))
    except Exception:
        conc = 3
    conc = max(1, min(conc, 6))
    for _ in range(conc):
        _spawn(remote_dl_worker())
    for tid in pending:
        await _dl_queue.put(tid)
    if pending:
        print(f"[下载器] 恢复 {len(pending)} 个排队任务，并发 {conc}", flush=True)
    _spawn(requests_loop())
    _spawn(traffic_log_loop())

def ok(data=None, message="OK"):
    return JSONResponse({"success": True, "code": 200, "message": message, "data": data})

def err(status, message, code="ERROR"):
    return JSONResponse({"success": False, "code": status, "error_code": code, "message": message}, status_code=status)

@app.get("/api/site")
def api_site(request: Request):
    c = conf()
    u = current_user(request)
    return ok({"site_name": c["site_name"], "lines": visible_lines(c["lines"], u), "moontv_url": c["moontv_url"],
               "moontv_desc": c["moontv_desc"], "register_enabled": c["register_enabled"]})

def _merge_lines_meta(probed, cfg_lines):
    """用当前配置里的 name/url/hidden 组装线路列表，延迟取测速缓存。
    这样管理员改了隐藏开关后立刻生效，不会因为测速缓存里还是旧配置而泄露隐藏线路。"""
    by_url = {}
    for d in (probed or []):
        if isinstance(d, dict) and d.get("url"):
            by_url[d["url"]] = d
    out = []
    for l in cfg_lines:
        d = by_url.get(l["url"]) or {}
        item = {"name": l["name"], "url": l["url"], "ms": d.get("ms"), "ok": d.get("ok")}
        if l.get("hidden"):
            item["hidden"] = True
        out.append(item)
    return out

@app.get("/api/lines")
async def api_lines(request: Request, force: bool = False):
    u = current_user(request)
    c = conf()
    if force:
        if not rate_limit(f"lines:{client_ip(request)}", 2, 60):
            return err(429, "测速太频繁，请一分钟后再试", "RATE_LIMITED")
        data = await get_lines(True)
        tested_at = _lat["ts"]
    else:
        _load_lines_cache()
        data, tested_at = _lat["data"], _lat["ts"]
    all_lines = _merge_lines_meta(data, c["lines"])
    can_unlock = can_view_all_lines(u)
    lines = []
    for i, l in enumerate(all_lines):
        if l.get("hidden"):
            if can_unlock:
                # 有权限：返回真实信息，前端默认模糊，点击后解锁
                lines.append({**l, "hidden": True, "locked": True})
            else:
                # 无权限：只返回占位信息，绝不把真实名称/地址发到前端
                lines.append({"id": f"hidden-{i}", "name": "隐藏线路", "url": "",
                              "ms": None, "ok": None, "hidden": True, "locked": True})
        else:
            lines.append(l)
    return ok({"lines": lines, "can_unlock": can_unlock, "tested_at": tested_at or None,
               "notice": c.get("lines_notice", "")})

@app.get("/api/net")
def api_net():
    """Emby 实时出流速度（由容器内 access.log 采集循环写入 traffic_live.json）"""
    d = traffic_live_read()
    total = int(d.get("total_speed") or 0)
    return ok({"up": 0, "down": total, "play": total,
               "ts": d.get("ts"), "source": d.get("source") or ""})

@app.get("/api/home")
async def api_home():
    c = conf()
    try: sched = get_schedule()
    except Exception as e:
        sched = {"week": [], "error": str(e)}
    emby = {"counts": None, "latest": [], "online": 0}
    try:
        emby["counts"] = await emby_get("/emby/Items/Counts")
        latest = await emby_get("/emby/Items?Recursive=true&IncludeItemTypes=Series,Movie&SortBy=DateCreated"
                                "&SortOrder=Descending&Limit=12&Fields=ProductionYear")
        pub = c["emby_public_base"].rstrip("/")
        emby["latest"] = [{"id": i["Id"], "name": i["Name"], "year": i.get("ProductionYear"),
                           "cover": f"{pub}/emby/Items/{i['Id']}/Images/Primary?maxWidth=300&quality=75"}
                          for i in latest.get("Items", [])]
        sessions = await emby_get("/emby/Sessions")
        emby["online"] = sum(1 for s in sessions if s.get("NowPlayingItem"))
        emby["users"] = len(await emby_get("/emby/Users"))
    except Exception as e:
        emby["error"] = str(e)
    # 媒体库所在磁盘的实际用量（容器内 /media 即宿主机 /data/media）
    try:
        du = shutil.disk_usage(str(MEDIA_ROOT))
        emby["disk"] = {"total": du.total, "used": du.used, "free": du.free,
                        "percent": round(du.used * 100 / du.total, 1) if du.total else 0}
    except Exception:
        emby["disk"] = None
    now_hm = time.strftime("%H:%M")
    return ok({"now": now_hm, "schedule": sched, "emby": emby,
               "moontv_url": c["moontv_url"], "moontv_desc": c["moontv_desc"]})

# ---------- 媒体库全量(5 分钟缓存,失败回退旧数据) ----------
_lib = {"ts": 0, "data": None}

@app.get("/api/library")
async def api_library():
    c = conf()
    if now() - _lib["ts"] > 300 or not _lib["data"]:
        try:
            pub = c["emby_public_base"].rstrip("/")
            items = await emby_get("/emby/Items?Recursive=true&IncludeItemTypes=Series,Movie"
                                   "&SortBy=SortName&SortOrder=Ascending&Limit=3000&Fields=ProductionYear")
            rows = [{"id": i["Id"], "name": i["Name"], "year": i.get("ProductionYear"),
                     "type": i["Type"],
                     "cover": f"{pub}/emby/Items/{i['Id']}/Images/Primary?maxWidth=220&quality=70&Format=webp"}
                    for i in items.get("Items", [])]
            counts = await emby_get("/emby/Items/Counts")
            online = 0
            try:
                sessions = await emby_get("/emby/Sessions")
                online = sum(1 for s in sessions if s.get("NowPlayingItem"))
            except Exception: pass
            _lib["data"] = {"items": rows, "counts": counts, "online": online}
            _lib["ts"] = now()
        except Exception:
            if not _lib["data"]: return err(502, "Emby 暂不可用", "EMBY_DOWN")
    return ok(_lib["data"])

# ---------- 注册(QQ 绑定码) ----------
BIND_TTL = 1800

def purge_pending():
    """清掉过期记录（含它带的明文密码）与一天前的已确认记录"""
    con = db()
    con.execute("DELETE FROM pending_binds WHERE expires_at < ?", (now(),))
    con.execute("DELETE FROM pending_binds WHERE status='confirmed' AND created_at < ?", (now() - 86400,))
    con.commit(); con.close()

@app.post("/api/register/init")
def api_register_init(request: Request, payload: dict = None):
    c = conf()
    if not c["register_enabled"]: return err(403, "注册未开启", "REGISTER_DISABLED")
    ip = client_ip(request)
    if not rate_limit(f"reg:{ip}", 5, 3600):
        return err(429, "注册尝试过于频繁，请一小时后再试", "RATE_LIMITED")
    p = payload or {}
    username = (p.get("username") or "").strip()
    password = p.get("password") or ""
    qq = p.get("qq")
    if not re.fullmatch(r"[1-9][0-9]{4,10}", str(qq) or ""):
        return err(400, "QQ 号格式不正确", "QQ_INVALID")
    if not (3 <= len(username) <= 32 and re.fullmatch(r"[A-Za-z0-9_\-一-龥]+", username)):
        return err(400, "用户名格式不正确", "USERNAME_INVALID")
    if len(password) < 8: return err(400, "密码至少 8 位", "PASSWORD_WEAK")
    purge_pending()   # 先清历史，避免新记录被旧的过期数据挡住
    con = db()
    if con.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        con.close(); return err(409, "用户名已被占用", "USERNAME_TAKEN")
    if con.execute("SELECT 1 FROM users WHERE qq=?", (int(qq),)).fetchone():
        con.close(); return err(409, "该 QQ 已绑定过账号", "QQ_TAKEN")
    if con.execute("SELECT 1 FROM pending_binds WHERE username=? OR qq=?", (username, int(qq))).fetchone():
        con.close(); return err(409, "该用户名或 QQ 已有待确认的绑定码", "PENDING_EXISTS")
    code = f"{secrets.randbelow(1000000):06d}"
    t = now()
    con.execute("INSERT INTO pending_binds(code,qq,username,password,status,created_at,expires_at) VALUES(?,?,?,?,'pending',?,?)",
                (code, int(qq), username, password, t, t + BIND_TTL))
    con.commit(); con.close()
    return ok({"bind_code": code, "expires_in": BIND_TTL, "qq": int(qq)}, "请在本群发送绑定码")

@app.get("/api/register/status")
def api_register_status(request: Request, code: str = Query("")):
    if not rate_limit(f"st:{client_ip(request)}", 40, 60):
        return err(429, "请求过于频繁", "RATE_LIMITED")
    con = db()
    row = con.execute("SELECT * FROM pending_binds WHERE code=?", (code,)).fetchone()
    con.close()
    if not row or now() > row["expires_at"]: return ok({"status": "expired"})
    # password 不外泄；确认后该字段已被清空
    return ok({"status": row["status"], "username": row["username"]})

def _internal_authed(request: Request) -> bool:
    c = conf()
    if not c.get("bind_secret"):
        return False
    got = request.headers.get("Authorization", "")
    return hmac.compare_digest(got, f"Bearer {c['bind_secret']}")

@app.post("/api/v1/internal/qq-bind/confirm")
async def api_internal_confirm(request: Request):
    if not _internal_authed(request):
        return err(401, "无效的内部密钥", "UNAUTHORIZED")
    try:
        payload = await request.json()
    except Exception:
        return err(400, "请求格式错误", "INVALID")
    code = (str(payload.get("code") or "")).strip()
    # 兼容几种常见的机器人字段命名，但值必须有
    sender = payload.get("sender_id") or payload.get("user_id") or payload.get("sender") or payload.get("qq")
    # sender_id 是「发码的人 = 填表的人」这条防线的唯一依据，不能再允许缺省
    if not re.fullmatch(r"[1-9][0-9]{4,10}", str(sender) or ""):
        print(f"[绑定] confirm 缺少 sender_id，payload 字段={sorted(payload)} code={code!r}", flush=True)
        return err(400, "缺少 sender_id", "SENDER_REQUIRED")
    if not rate_limit(f"bind:{sender}", 5, 60):
        return err(429, "绑定尝试过于频繁，请稍后再试", "RATE_LIMITED")

    con = db()
    row = con.execute("SELECT * FROM pending_binds WHERE code=?", (code,)).fetchone()
    if not row or now() > row["expires_at"]:
        con.close(); return err(404, "绑定码不存在或已过期", "NOT_FOUND")
    if row["status"] != "pending":
        con.close(); return err(409, "该绑定码已被使用", "ALREADY_USED")
    if int(sender) != row["qq"]:
        con.close(); return err(403, "发送者与绑定 QQ 不一致", "MISMATCH")
    if con.execute("SELECT 1 FROM users WHERE qq=?", (int(sender),)).fetchone():
        con.close(); return err(409, "该 QQ 已绑定过账号", "QQ_TAKEN")

    # 幂等开户：Emby 里可能已经有同名用户（手工建的、上次开户中断留下的）
    created_emby = False
    try:
        existing = await emby_find_user_by_name(row["username"])
        if existing:
            emby_id = existing["Id"]
            if con.execute("SELECT 1 FROM users WHERE emby_id=? AND emby_id!=''", (emby_id,)).fetchone():
                con.close(); return err(409, "该 Emby 账号已被其他用户绑定", "EMBY_TAKEN")
            await emby_set_password(emby_id, row["password"])
            await emby_set_disabled(emby_id, False)
        else:
            emby_id = await emby_create_user(row["username"], row["password"])
            created_emby = True
    except Exception as e:
        con.close(); return err(502, f"Emby 开通失败: {e}", "EMBY_FAIL")

    # 面板侧只存 bcrypt；明文仅在 pending_binds 里短暂存在（Emby 开户需要），确认后立即清空
    panel_hash = bcrypt.hashpw(row["password"].encode(), bcrypt.gensalt()).decode()
    try:
        con.execute("""INSERT INTO users(username,pass_hash,qq,emby_id,emby_username,active,is_admin,created_at)
                       VALUES(?,?,?,?,?,1,0,?)""",
                    (row["username"], panel_hash, row["qq"], emby_id, row["username"], now()))
        con.execute("UPDATE pending_binds SET status='confirmed', password='' WHERE code=?", (code,))
        con.commit()
    except sqlite3.IntegrityError as e:
        con.rollback(); con.close()
        # 面板入库失败（多半是并发下 QQ/用户名撞车），把刚建出来的 Emby 账号清掉，避免孤儿号
        if created_emby:
            await _emby_delete_user_quiet(emby_id)
        return err(409, "账号冲突，请重新注册", "CONFLICT")
    except Exception as e:
        con.rollback(); con.close()
        if created_emby:
            await _emby_delete_user_quiet(emby_id)
        print(f"[开户] {row['username']} 入库失败: {type(e).__name__}: {e}", flush=True)
        return err(500, "面板入库失败，请重试", "DB_FAIL")
    con.close()
    return JSONResponse({"success": True, "code": 200, "message": "绑定成功",
                         "data": {"username": row["username"], "qq": row["qq"], "emby_id": emby_id,
                                  "reused_emby_user": not created_emby}})

# ---------- 群成员同步（机器人 → 面板） ----------
@app.post("/api/v1/internal/qq-bind/sync-members")
async def api_internal_sync_members(request: Request):
    """机器人推送群成员 QQ 列表：不在群里的冻结，回群的解冻。
    只统计「面板账号 ↔ Emby 账号」都齐全的用户；管理员永远不动。"""
    if not _internal_authed(request):
        return err(401, "无效的内部密钥", "UNAUTHORIZED")
    try:
        payload = await request.json()
    except Exception:
        return err(400, "请求格式错误", "INVALID")
    raw = payload.get("members") if isinstance(payload, dict) else payload
    if raw is None and isinstance(payload, dict):
        raw = payload.get("member_list") or payload.get("member_ids") or payload.get("qqs")
    if not isinstance(raw, list):
        return err(400, "members 必须是数组", "INVALID")

    members = set()
    for m in raw:
        if isinstance(m, dict):
            m = m.get("qq") or m.get("user_id") or m.get("userId")
        try:
            members.add(int(m))
        except (TypeError, ValueError):
            continue
    # 空列表一律当机器人取成员失败处理。否则一次拉取失败就会把全站用户冻结。
    if not members:
        return err(400, "成员列表为空，已忽略本次同步", "EMPTY_LIST")
    group_id = payload.get("group_id") if isinstance(payload, dict) else None

    con = db()
    users = con.execute("SELECT * FROM users WHERE qq IS NOT NULL AND emby_id!=''").fetchall()
    frozen, unfrozen, failed = [], [], []
    for u in users:
        if u["is_admin"]:
            continue
        in_group = int(u["qq"]) in members
        try:
            if not in_group and u["active"]:
                await emby_set_disabled(u["emby_id"], True)
                await emby_kick_user(u["emby_id"])
                con.execute("UPDATE users SET active=0, frozen_by_sync=1 WHERE id=?", (u["id"],))
                frozen.append(u["username"])
            elif in_group and not u["active"] and u["frozen_by_sync"]:
                await emby_set_disabled(u["emby_id"], False)
                con.execute("UPDATE users SET active=1, frozen_by_sync=0 WHERE id=?", (u["id"],))
                unfrozen.append(u["username"])
        except Exception as e:
            failed.append({"username": u["username"], "error": f"{type(e).__name__}: {e}"})
    con.commit(); con.close()
    if frozen or unfrozen or failed:
        print(f"[成员同步] 群={group_id} 冻结={frozen} 解冻={unfrozen} 失败={failed}", flush=True)
    return ok({"group_id": group_id, "checked": len(users), "members": len(members),
               "frozen": frozen, "unfrozen": unfrozen, "failed": failed},
              f"冻结 {len(frozen)}，解冻 {len(unfrozen)}，失败 {len(failed)}")

# ---------- 登录/我 ----------
@app.post("/api/auth/login")
def api_login(request: Request, payload: dict = None):
    p = payload or {}
    username = (p.get("username") or "").strip()
    password = p.get("password") or ""
    ip = client_ip(request)
    if not rate_limit(f"login:{ip}", 15, 300) or not rate_limit(f"loginu:{username}", 8, 300):
        return err(429, "尝试过于频繁，请 5 分钟后再试", "RATE_LIMITED")
    con = db()
    u = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    con.close()
    if not u or not u["active"] or not verify_password(password, u["pass_hash"]):
        return err(401, "用户名或密码错误", "BAD_CREDENTIALS")
    resp = JSONResponse({"success": True, "code": 200, "message": "登录成功",
                         "data": {"username": u["username"], "is_admin": bool(u["is_admin"])}})
    resp.set_cookie("panel_session", make_cookie(u["id"]), max_age=86400 * 30, httponly=True, samesite="lax")
    return resp

@app.get("/api/me")
def api_me(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    return ok({"username": u["username"], "qq": u["qq"], "emby_bound": bool(u["emby_id"]),
               "emby_username": u["emby_username"], "is_admin": bool(u["is_admin"]),
               "can_view_hidden_lines": can_view_all_lines(u)})

@app.post("/api/auth/logout")
def api_logout():
    resp = JSONResponse({"success": True, "code": 200, "message": "已退出"})
    resp.delete_cookie("panel_session")
    return resp

@app.get("/api/me/watch-stats")
async def api_watch_stats(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    c = conf()
    if not u["emby_id"]:
        if c.get("demo"):
            return ok({"bound": True, "demo": True, "total_played": 42,
                "recent": [
                    {"id":"d1","name":"【虚拟演示】药屋少女的呢喃 第三季","ep":"S3E6","date":"10-28 21:30","cover":""},
                    {"id":"d2","name":"【虚拟演示】魔女之旅 第二季","ep":"S2E3","date":"10-27 20:10","cover":""}]})
        return ok({"bound": False})
    pub = c["emby_public_base"].rstrip("/")
    try:
        # 最近看过的记录：按时间倒序取历史，相同番剧只留最新一条，取 5 部
        played = (await emby_get(f"/emby/Users/{u['emby_id']}/Items?Filters=IsPlayed&IncludeItemTypes=Episode"
                          "&Recursive=true&SortBy=DatePlayed&SortOrder=Descending&Limit=40"
                          "&Fields=SeriesId,SeriesName,ParentIndexNumber,IndexNumber,DatePlayed")).get("Items", [])
        total = (await emby_get(f"/emby/Users/{u['emby_id']}/Items?Filters=IsPlayed&Recursive=true&IncludeItemTypes=Episode,Movie")).get("TotalRecordCount", 0)
    except Exception as e:
        return ok({"bound": True, "error": str(e), "total_played": None, "recent": []})

    seen, recent = set(), []
    for i in played:
        sid = i.get("SeriesId") or i["Id"]
        if sid in seen: continue
        seen.add(sid)
        s, e = i.get("ParentIndexNumber"), i.get("IndexNumber")
        ep = f"S{s}E{e}" if s and e else (f"E{e}" if e else "")
        recent.append({"id": sid, "name": i.get("SeriesName") or i["Name"], "ep": ep,
                       "date": (i.get("DatePlayed") or "")[:16].replace("T", " "),
                       "cover": f"{pub}/emby/Items/{sid}/Images/Primary?maxWidth=200&quality=75"})
        if len(recent) >= 5: break
    return ok({"bound": True, "total_played": total, "recent": recent})

@app.get("/api/coins")
def api_coins(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    c = conf()
    if c.get("demo") and (not u["qq"] or not c["coin_api_url"]):
        return ok({"bot_bound": bool(u["qq"]), "coins": 748520, "currency_name": "金币",
                   "demo": True, "moontv_url": c["moontv_url"]})
    if not u["qq"] or not c["coin_api_url"]:
        return ok({"bot_bound": bool(u["qq"]), "coins": None, "currency_name": "金币"})
    try:
        r = httpx.get(f"{c['coin_api_url'].rstrip('/')}/api/coins/query",
                      params={"user_id": u["qq"]},
                      headers={"Authorization": "Bearer " + c["coin_api_secret"]}, timeout=6)
        coins = r.json().get("coins")
        return ok({"bot_bound": True, "coins": coins, "currency_name": "金币"})
    except Exception as e:
        return ok({"bot_bound": True, "coins": None, "coins_error": True, "currency_name": "金币"})

@app.post("/api/me/bind-emby")
async def api_bind_emby(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    payload = await request.json()
    eu, ep = (payload.get("emby_username") or "").strip(), payload.get("emby_password") or ""
    c = conf()
    try:
        async with httpx.AsyncClient(timeout=10) as cli:
            r = await cli.post(f"{c['emby_api_base'].rstrip('/')}/emby/Users/AuthenticateByName",
                               json={"Username": eu, "Pw": ep})
        if r.status_code != 200: return err(401, "Emby 账号或密码错误", "EMBY_AUTH_FAIL")
        emby_id = r.json()["User"]["Id"]
    except Exception:
        return err(502, "Emby 连接失败", "EMBY_DOWN")
    con = db()
    if con.execute("SELECT 1 FROM users WHERE emby_id=? AND id!=?", (emby_id, u["id"])).fetchone():
        con.close(); return err(409, "该 Emby 账号已被其他用户绑定", "EMBY_TAKEN")
    con.execute("UPDATE users SET emby_id=?, emby_username=? WHERE id=?", (emby_id, eu, u["id"]))
    con.commit(); con.close()
    return ok({"emby_username": eu}, "绑定成功")

@app.post("/api/me/password")
async def api_me_password(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    p = await request.json()
    old, new = p.get("old_password") or "", p.get("new_password") or ""
    if len(new) < 8: return err(400, "新密码至少 8 位", "PASSWORD_WEAK")
    if not verify_password(old, u["pass_hash"]): return err(401, "当前密码不正确", "BAD_CREDENTIALS")
    # 面板与 Emby 密码保持一致：先改 Emby，失败则不动面板
    if u["emby_id"]:
        try:
            await emby_set_password(u["emby_id"], new)
        except Exception:
            return err(502, "Emby 侧修改失败，未做任何更改", "EMBY_FAIL")
    h = bcrypt.hashpw(new.encode(), bcrypt.gensalt()).decode()
    con = db()
    con.execute("UPDATE users SET pass_hash=? WHERE id=?", (h, u["id"]))
    con.commit(); con.close()
    return ok(None, "密码已修改")

@app.post("/api/me/unbind-emby")
def api_unbind_emby(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    if not u["emby_id"]: return err(400, "尚未绑定 Emby", "NOT_BOUND")
    con = db()
    con.execute("UPDATE users SET emby_id='', emby_username='' WHERE id=?", (u["id"],))
    con.commit(); con.close()
    return ok(None, "已解绑，可重新绑定")

@app.get("/api/me/traffic")
def api_me_traffic(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    if not u["emby_id"]: return ok({"bound": False, "today": 0, "week": 0, "month": 0})
    ymd, wk = traffic_where()
    mon = traffic_since(30)
    con = db()
    r = con.execute("""SELECT COALESCE(SUM(CASE WHEN ymd=? THEN bytes END),0) AS today,
                              COALESCE(SUM(CASE WHEN ymd>=? THEN bytes END),0) AS week,
                              COALESCE(SUM(CASE WHEN ymd>=? THEN bytes END),0) AS month
                       FROM traffic WHERE emby_id=?""",
                   (ymd, wk, mon, u["emby_id"])).fetchone()
    con.close()
    live = traffic_live_read()
    speed = 0
    if now() - int(live.get("ts") or 0) <= 60:
        speed = int((live.get("speed") or {}).get(u["emby_id"], 0))
    return ok({"bound": True, "today": r["today"], "week": r["week"],
               "month": r["month"], "speed": speed})

# ---------- 管理员 ----------
def require_admin(request: Request):
    u = current_user(request)
    return u if u and u["is_admin"] else None

@app.get("/api/admin/users")
def api_admin_users(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    con = db()
    rows = con.execute("SELECT id,username,qq,emby_username,active,is_admin,created_at,can_view_hidden_lines FROM users ORDER BY id").fetchall()
    con.close()
    return ok([dict(r) for r in rows])

@app.post("/api/admin/users/{uid}/admin")
async def api_admin_set_admin(uid: int, request: Request):
    admin = require_admin(request)
    if not admin: return err(403, "需要管理员权限", "FORBIDDEN")
    p = await request.json()
    flag = bool(p.get("is_admin"))
    if uid == admin["id"]:
        return err(400, "不能修改自己的管理权限", "SELF")
    con = db()
    u = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        con.close(); return err(404, "用户不存在", "NOT_FOUND")
    if u["is_admin"] and not flag:
        n = con.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND active=1").fetchone()[0]
        if n <= 1:
            con.close(); return err(400, "至少要保留一个启用的管理员", "LAST_ADMIN")
    con.execute("UPDATE users SET is_admin=? WHERE id=?", (1 if flag else 0, uid))
    con.commit(); con.close()
    return ok({"is_admin": flag}, f"已{'设为' if flag else '取消'}管理员")

@app.post("/api/admin/users/{uid}/toggle")
async def api_admin_toggle(uid: int, request: Request):
    admin = require_admin(request)
    if not admin: return err(403, "需要管理员权限", "FORBIDDEN")
    if uid == admin["id"]: return err(400, "不能禁用自己", "SELF_TOGGLE")
    con = db()
    u = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not u: con.close(); return err(404, "用户不存在", "NOT_FOUND")
    new_active = 0 if u["active"] else 1
    # 只改面板的 active 是自欺欺人：用户照样能用 Emby 客户端看片，
    # 所以必须同时改 Emby 的 IsDisabled，禁用时再把正在播的会话踢掉。
    if u["emby_id"]:
        try:
            await emby_set_disabled(u["emby_id"], disabled=not new_active)
            if not new_active:
                await emby_kick_user(u["emby_id"])
        except Exception as e:
            con.close()
            return err(502, f"Emby 侧同步失败，未做任何更改: {e}", "EMBY_FAIL")
    con.execute("UPDATE users SET active=?, frozen_by_sync=0 WHERE id=?", (new_active, uid))
    con.commit(); con.close()
    return ok({"active": bool(new_active)})

@app.post("/api/admin/users/{uid}/lines")
async def api_admin_user_lines(uid: int, request: Request):
    """授权/收回某个用户查看隐藏线路的权限"""
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    try:
        p = await request.json()
    except Exception:
        p = {}
    allow = bool(p.get("allow"))
    con = db()
    u = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not u:
        con.close(); return err(404, "用户不存在", "NOT_FOUND")
    con.execute("UPDATE users SET can_view_hidden_lines=? WHERE id=?", (1 if allow else 0, uid))
    con.commit(); con.close()
    return ok({"can_view_hidden_lines": allow}, f"已{'授权' if allow else '收回'}隐藏线路")

@app.get("/api/admin/traffic/live")
def api_traffic_live(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    d = traffic_live_read()
    stale = (now() - int(d.get("ts") or 0)) > 60
    return ok({"speed": d.get("speed") or {}, "names": d.get("names") or {},
               "total_speed": int(d.get("total_speed") or 0), "stale": stale,
               "ts": d.get("ts") or 0, "source": d.get("source") or "",
               "logs": d.get("logs") or [],
               "last_seen": d.get("last_seen") or {}})


_emby_name_cache = {"ts": 0.0, "map": {}}


async def _emby_user_names() -> dict:
    """Emby 用户 id → 用户名，缓存 5 分钟（只用于给未绑定面板账号的流量标名字）"""
    if time.time() - _emby_name_cache["ts"] < 300:
        return _emby_name_cache["map"]
    try:
        users = await emby_get("/emby/Users")
        _emby_name_cache["map"] = {u.get("Id"): u.get("Name") or "" for u in users if u.get("Id")}
        _emby_name_cache["ts"] = time.time()
    except Exception:
        pass
    return _emby_name_cache["map"]


@app.get("/api/admin/traffic")
async def api_admin_traffic(request: Request):
    """每个用户的今日/近7天/近30天流量 + 实时速度 + 最近活跃；含面板未绑定的 Emby 账号与未识别流量"""
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    ymd, wk = traffic_where()
    mon = traffic_since(30)
    live = traffic_live_read()
    fresh = now() - int(live.get("ts") or 0) <= 60
    speeds = (live.get("speed") or {}) if fresh else {}
    seen = (live.get("last_seen") or {}) if fresh else {}
    con = db()
    rows = con.execute("""SELECT u.username, u.emby_username, u.emby_id,
              COALESCE(SUM(CASE WHEN t.ymd=? THEN t.bytes END),0) AS today,
              COALESCE(SUM(CASE WHEN t.ymd>=? THEN t.bytes END),0) AS week,
              COALESCE(SUM(CASE WHEN t.ymd>=? THEN t.bytes END),0) AS month
            FROM users u LEFT JOIN traffic t ON t.emby_id=u.emby_id AND t.ymd>=?
            WHERE u.emby_id!=''
            GROUP BY u.id ORDER BY today DESC, week DESC""", (ymd, wk, mon, mon)).fetchall()
    known = {r["emby_id"] for r in rows}
    orphans = con.execute("""SELECT emby_id,
              COALESCE(SUM(CASE WHEN ymd=? THEN bytes END),0) AS today,
              COALESCE(SUM(CASE WHEN ymd>=? THEN bytes END),0) AS week,
              COALESCE(SUM(CASE WHEN ymd>=? THEN bytes END),0) AS month
            FROM traffic WHERE emby_id NOT IN (SELECT emby_id FROM users WHERE emby_id!='')
            GROUP BY emby_id""", (ymd, wk, mon)).fetchall()
    con.close()
    out = []
    for r in rows:
        eid = r["emby_id"]
        ts = int(seen.get(eid) or 0)
        out.append({"username": r["username"], "emby_username": r["emby_username"], "emby_id": eid,
                    "today": int(r["today"]), "week": int(r["week"]), "month": int(r["month"]),
                    "speed": int(speeds.get(eid) or 0), "last_seen": ts,
                    "online": bool(ts and now() - ts <= 300), "bound": True})
    names_emby = await _emby_user_names() if orphans else {}
    for r in orphans:
        eid = r["emby_id"]
        if eid == UNKNOWN_EID:
            continue
        ts = int(seen.get(eid) or 0)
        out.append({"username": "", "emby_username": names_emby.get(eid) or eid[:8], "emby_id": eid,
                    "today": int(r["today"]), "week": int(r["week"]), "month": int(r["month"]),
                    "speed": int(speeds.get(eid) or 0), "last_seen": ts,
                    "online": bool(ts and now() - ts <= 300), "bound": False})
    unknown = {"today": 0, "week": 0, "month": 0, "speed": int(speeds.get(UNKNOWN_EID) or 0)}
    for r in orphans:
        if r["emby_id"] == UNKNOWN_EID:
            unknown = {"today": int(r["today"]), "week": int(r["week"]),
                       "month": int(r["month"]), "speed": int(speeds.get(UNKNOWN_EID) or 0)}
    out.sort(key=lambda x: (-x["today"], -x["week"]))
    return ok({"rows": out, "unknown": unknown,
               "live": {"ts": live.get("ts") or 0, "stale": not fresh,
                        "source": live.get("source") or "", "logs": live.get("logs") or [],
                        "total_speed": int(live.get("total_speed") or 0)}})

@app.get("/api/admin/traffic/trend")
def api_admin_traffic_trend(request: Request, days: int = Query(7, ge=2, le=31)):
    """最近 N 天全站播放流量（traffic 表按天累计，采样器每 10 秒写入）"""
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    dates = [time.strftime("%Y-%m-%d", time.localtime(now() - i * 86400))
             for i in range(days - 1, -1, -1)]
    con = db()
    rows = con.execute("SELECT ymd, SUM(bytes) AS b FROM traffic WHERE ymd>=? GROUP BY ymd",
                       (dates[0],)).fetchall()
    con.close()
    got = {r["ymd"]: int(r["b"] or 0) for r in rows}
    data = [{"ymd": d, "bytes": got.get(d, 0)} for d in dates]
    return ok({"days": data, "total": sum(x["bytes"] for x in data)})

def _session_ip(s):
    """Emby 的 RemoteEndPoint：IPv4 是 1.2.3.4:port，IPv6 是 [::1]:port"""
    ep = (s.get("RemoteEndPoint") or "").strip()
    if ep.startswith("[") and "]" in ep:
        return ep[1:ep.index("]")]
    return ep.rsplit(":", 1)[0] if ep.count(":") == 1 else ep

@app.get("/api/admin/sessions")
async def api_admin_sessions(request: Request):
    """正在播放的会话明细：谁、看什么、设备、进度、直连/转码、实时速度"""
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    live = {}
    _d = traffic_live_read()
    if now() - int(_d.get("ts") or 0) <= 60:
        live = _d.get("speed") or {}
    try:
        sessions = await emby_get("/emby/Sessions")
    except Exception as e:
        return err(502, f"Emby 暂不可用: {e}", "EMBY_DOWN")
    rows = []
    for s in sessions:
        npi = s.get("NowPlayingItem") or {}
        if not npi:
            continue
        ps = s.get("PlayState") or {}
        ti = s.get("TranscodingInfo") or {}
        pos = int(ps.get("PositionTicks") or 0)
        dur = int(npi.get("RunTimeTicks") or 0)
        method = ps.get("PlayMethod") or ("Transcode" if ti else "")
        bitrate = int(ti.get("Bitrate") or 0)
        if not bitrate:
            ms = (npi.get("MediaSources") or [{}])[0]
            bitrate = int(ms.get("Bitrate") or 0)
        rows.append({
            "id": s.get("Id"), "user_id": s.get("UserId"), "user": s.get("UserName") or "",
            "title": npi.get("SeriesName") or npi.get("Name") or "",
            "episode": (npi.get("Name") or "") if npi.get("SeriesName") else "",
            "season": npi.get("ParentIndexNumber"), "number": npi.get("IndexNumber"),
            "client": s.get("Client") or "", "device": s.get("DeviceName") or "",
            "ip": _session_ip(s), "paused": bool(ps.get("IsPaused")),
            "position": pos, "duration": dur,
            "percent": round(pos * 100 / dur, 1) if dur else None,
            "method": method, "transcoding": method == "Transcode" or bool(ti),
            "bitrate": bitrate, "speed": int(live.get(s.get("UserId")) or 0),
        })
    rows.sort(key=lambda r: (r["paused"], r["user"]))
    return ok({"sessions": rows, "count": len(rows), "ts": now()})

SET_KEYS = {"site_name", "moontv_url", "moontv_desc", "coin_api_url", "coin_api_secret", "register_enabled",
            "emby_api_base", "emby_public_base", "emby_api_key", "emby_template_user_id",
            "lines", "lines_notice", "bind_secret", "demo",
            "onebot_http_url", "onebot_access_token", "qq_group_id"}

@app.get("/api/admin/settings")
def api_admin_get_settings(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    c = conf()
    return ok({k: c.get(k) for k in SET_KEYS})

@app.post("/api/admin/settings")
async def api_admin_settings(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    patch = await request.json()
    if "lines" in patch:
        lines = patch["lines"]
        if not isinstance(lines, list) or not all(
                isinstance(l, dict) and str(l.get("name") or "").strip()
                and str(l.get("url") or "").strip() for l in lines):
            return err(400, "线路格式不正确", "LINES_INVALID")
        clean = []
        for l in lines:
            item = {"name": str(l["name"]).strip(), "url": str(l["url"]).strip()}
            if l.get("hidden") is True or str(l.get("hidden")).lower() in ("1", "true", "on", "yes"):
                item["hidden"] = True
            clean.append(item)
        patch["lines"] = clean
    if "site_name" in patch and not (patch["site_name"] or "").strip():
        return err(400, "站点名不能为空", "SITE_NAME_INVALID")
    if "lines_notice" in patch:
        if not isinstance(patch["lines_notice"], str):
            return err(400, "提示内容格式不正确", "NOTICE_INVALID")
        notice_text = patch["lines_notice"].strip()
        if len(notice_text) > 2000:
            return err(400, "提示内容太长（最多 2000 字）", "NOTICE_TOO_LONG")
        patch["lines_notice"] = notice_text
    save_conf_partial({k: v for k, v in patch.items() if k in SET_KEYS})
    return ok(None, "设置已保存")

# HTML 页面禁用启发式缓存：无 Cache-Control 时浏览器会长期缓存旧页面，
# 导致前端更新后用户仍看到旧版本（本次登录按钮失效的根因）
HTML_PAGES = {"index.html", "media.html", "lines.html",
              "me.html", "requests.html", "admin.html", "admin-requests.html",
              "admin-traffic.html", "admin-media.html", "admin-settings.html", "admin-api.html",
              "register.html", "login.html"}

_ASSET_CACHE = {"Cache-Control": "public, max-age=3600"}

def serve_html(name: str):
    if name not in HTML_PAGES: raise HTTPException(status_code=404)
    # 页面外壳是静态的（数据都走接口），给几秒缓存：悬停预取的下一页点击时可直接复用
    return FileResponse(BASE / "static" / name,
                        headers={"Cache-Control": "private, max-age=8"})

@app.get("/")
def page_root(): return serve_html("index.html")

@app.get("/common.css")
def static_css():
    return FileResponse(BASE / "static" / "common.css", media_type="text/css",
                        headers=_ASSET_CACHE)

@app.get("/nav.js")
def static_navjs():
    return FileResponse(BASE / "static" / "nav.js", media_type="application/javascript",
                        headers=_ASSET_CACHE)

@app.get("/wallpaper.js")
def static_wallpaperjs():
    return FileResponse(BASE / "static" / "wallpaper.js", media_type="application/javascript",
                        headers=_ASSET_CACHE)

@app.get("/{page}")
def page_any(page: str):
    # /media 和 /media.html 都接受；其余带扩展名的未知文件一律 404，避免吞掉静态资源
    base = page[:-5] if page.endswith(".html") else page
    if "." in base: raise HTTPException(status_code=404)
    name = base if base in HTML_PAGES else base + ".html"
    return serve_html(name if name in HTML_PAGES else "index.html")

# ---------- 远程 Emby 资源下载器（管理页用） ----------
MEDIA_ROOT = Path(os.environ.get("MEDIA_DIR", "/data/media"))

DL_STATE_FILE = Path(DATA) / "dl_tasks.json"

def _dl_save():
    """把下载任务落盘，重启后仍能看到记录"""
    try:
        items = sorted(_dl_tasks.items(), key=lambda kv: (kv[1].get("added_at") or 0))[-300:]
        data = {k: {kk: vv for kk, vv in v.items() if not str(kk).startswith("_")} for k, v in items}
        tmp = str(DL_STATE_FILE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, DL_STATE_FILE)
    except Exception:
        pass

def _dl_remove(tid: str, clean_file: bool = False) -> bool:
    """删除一条任务记录；失败任务可顺带清理没下完的文件和空目录"""
    t = _dl_tasks.pop(tid, None)
    if not t:
        return False
    if clean_file and t.get("status") == "error":
        fp = t.get("file")
        if fp:
            try:
                p = Path(fp).resolve()
                root = MEDIA_ROOT.resolve()
                # 只清理媒体库目录内的残留文件，绝不碰库外路径
                if p.is_file() and root in p.parents:
                    p.unlink()
                    parent = p.parent
                    while parent != root and root in parent.parents:
                        try:
                            parent.rmdir()
                        except OSError:
                            break
                        parent = parent.parent
            except Exception:
                pass
    return True

def _dl_load():
    """启动时恢复任务：排队中的自动续传，下载中的标记中断"""
    resume = []
    try:
        data = json.loads(DL_STATE_FILE.read_text(encoding="utf-8"))
        for k, v in data.items():
            st = v.get("status")
            if st == "downloading":
                v["status"] = "error"
                v["error"] = "面板重启，该集中断（可重新提交）"
                v["speed"] = 0
            elif st == "queued":
                v["status"] = "queued"
                v["speed"] = 0
                v["done"] = 0
                resume.append(k)
            _dl_tasks[k] = v
    except Exception:
        pass
    return resume

REMOTE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

def _remote_timeout(timeout):
    """None → 连接 20s / 读 120s 的超时（避免永久挂起堵住队列）"""
    if timeout is None:
        return httpx.Timeout(connect=20.0, read=120.0, write=60.0, pool=60.0)
    return timeout

def _remote_client_kwargs(timeout=20):
    """远程 Emby 请求统一参数：浏览器 UA（对方反代会拦 python UA）+ 可选代理"""
    c = conf().get("remote_emby") or {}
    kw = {"timeout": _remote_timeout(timeout), "follow_redirects": True,
          "headers": {"User-Agent": REMOTE_UA, "Accept": "application/json,*/*"}}
    proxy = (c.get("proxy") or "").strip()
    if proxy:
        kw["proxy"] = proxy
    return kw

_remote = {"host": None, "token": None}   # 远程会话
_dl_tasks: dict = {}                      # task_id -> {name,total,done,status,error,file}
_dl_queue: asyncio.Queue = asyncio.Queue()

def _remote_headers():
    h = {}
    if _remote.get("token"):
        h["X-Emby-Token"] = _remote["token"]
    return h

def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]', " ", str(name or "")).strip()
    return name or "未命名"

async def _ensure_remote() -> bool:
    """确保远程 Emby 已登录（面板重启后自动重新认证）"""
    if _remote.get("token"):
        return True
    c = conf().get("remote_emby") or {}
    host = (c.get("host") or "").rstrip("/")
    if not host or not c.get("username"):
        return False
    try:
        kw = {"timeout": 20, "follow_redirects": True,
              "headers": {"User-Agent": REMOTE_UA, "Accept": "application/json"}}
        async with httpx.AsyncClient(**kw) as cli:
            r = await cli.post(f"{host}/emby/Users/AuthenticateByName",
                               headers={**kw["headers"],
                                        "X-Emby-Authorization": 'MediaBrowser Client="emby-lite", Device="dl", DeviceId="embylite-dl", Version="1.0"'},
                               json={"Username": c.get("username"), "Pw": c.get("password")})
        if r.status_code != 200:
            return False
        _remote["host"] = host
        _remote["token"] = r.json().get("AccessToken")
        return bool(_remote["token"])
    except Exception:
        return False

async def _rewrite_stream_url(cli, url: str) -> str:
    """把 302 跳转目标里的域名换成本地可达的反代域名（把远端域名换成本地可达的反代域名）"""
    rw = (conf().get("remote_emby") or {}).get("stream_host_rewrite") or {}
    if not rw:
        return url
    try:
        r = await cli.get(url, follow_redirects=False)
        if r.status_code in (301, 302, 303, 307, 308):
            loc = r.headers.get("location") or ""
            for src, dst in rw.items():
                if src and src in loc:
                    return loc.replace(src, dst)
    except Exception:
        pass
    return url

def _dl_tick(t: dict):
    """采样下载速度（每 0.5 秒更新一次，带平滑）"""
    now_ts = time.time()
    last = t.get("_spd_ts")
    if last is None:
        t["_spd_ts"] = now_ts
        t["_spd_done"] = t.get("done", 0)
        return
    dt = now_ts - last
    if dt < 0.5:
        return
    inst = max(0.0, (t.get("done", 0) - t.get("_spd_done", 0)) / dt)
    prev = t.get("speed") or inst
    t["speed"] = round(prev * 0.6 + inst * 0.4, 1)
    t["_spd_ts"] = now_ts
    t["_spd_done"] = t.get("done", 0)

async def remote_dl_worker():
    """串行下载队列：逐集拉取远程原文件到媒体库（Emby 远程 / WebDAV 直链双模式）"""
    while True:
        tid = await _dl_queue.get()
        t = _dl_tasks.get(tid)
        if not t:
            _dl_queue.task_done()
            continue
        t["status"] = "downloading"
        t["started_at"] = time.time()
        t["_spd_ts"] = None
        t["speed"] = 0.0
        _dl_save()
        try:
            if t.get("mode") == "url":
                # 直链模式（CD2 WebDAV：115 云盘导入）
                series = _safe_name(t["series"])
                sdir = MEDIA_ROOT / t.get("library", "recommend") / series / f"Season {t['season']}"
                sdir.mkdir(parents=True, exist_ok=True)
                fpath = sdir / t["file"]
                t["file"] = str(fpath)
                done = 0
                async with httpx.AsyncClient(timeout=None, follow_redirects=True) as cli:
                    async with cli.stream("GET", t["src_url"], headers=t.get("headers") or {}) as r:
                        if r.status_code != 200:
                            raise RuntimeError(f"源返回 HTTP {r.status_code}")
                        with open(fpath, "wb") as f:
                            async for chunk in r.aiter_bytes(256 * 1024):
                                f.write(chunk)
                                done += len(chunk)
                                t["done"] = done
                                _dl_tick(t)
            else:
                # Emby 远程模式
                if not await _ensure_remote():
                    raise RuntimeError("远程服务器未连接（自动重连失败）")
                host, token = _remote["host"], _remote["token"]
                raw_series = _safe_name(t["series"])
                year = int(t.get("year") or 0)
                series = f"{raw_series} ({year})" if year else raw_series
                ext = os.path.splitext(t["name"])[1] or ".mkv"
                if t.get("is_movie"):
                    # 电影按 Emby 电影库结构落盘：片名 (年份)/片名 (年份).mkv，不再套 Season 目录
                    mdir = MEDIA_ROOT / t.get("library", "recommend") / series
                    mdir.mkdir(parents=True, exist_ok=True)
                    fpath = mdir / f"{series}{ext}"
                else:
                    sdir = MEDIA_ROOT / t.get("library", "recommend") / series / f"Season {t['season']}"
                    sdir.mkdir(parents=True, exist_ok=True)
                    ep_label = _safe_name(t.get("ep_name") or "")
                    if t["season"] == 0 and ep_label and not ep_label.startswith("第"):
                        fname = f"{series} - S00E{t['episode']:02d} - {ep_label}{ext}"
                    else:
                        fname = f"{series} - S{t['season']:02d}E{t['episode']:02d}{ext}"
                    fpath = sdir / fname
                t["file"] = str(fpath)
                urls = [
                    f"{host}/emby/Videos/{t['item_id']}/stream?Static=true"
                    f"&MediaSourceId={t['media_source_id']}&api_key={token}",
                    f"{host}/emby/Items/{t['item_id']}/Download?api_key={token}",
                ]
                done = 0
                last_err = None
                hints = {"/stream": "播放权限", "/Download": "下载权限"}
                dl_kw = _remote_client_kwargs(None)
                dl_kw["headers"] = {"User-Agent": REMOTE_UA, "Accept": "*/*"}
                async with httpx.AsyncClient(**dl_kw) as cli:
                    for url in urls:
                        try:
                            done = 0
                            url = await _rewrite_stream_url(cli, url)
                            async with cli.stream("GET", url) as r:
                                ctype = r.headers.get("content-type", "")
                                if r.status_code != 200 or "text/html" in ctype:
                                    hint = next((v for k, v in hints.items() if k in url), "")
                                    last_err = f"HTTP {r.status_code}" + (f"（{hint}被拒）" if r.status_code == 403 else "")
                                    continue
                                with open(fpath, "wb") as f:
                                    async for chunk in r.aiter_bytes(256 * 1024):
                                        f.write(chunk)
                                        done += len(chunk)
                                        t["done"] = done
                                        _dl_tick(t)
                                if done > 0:
                                    break
                        except Exception as e:
                            last_err = str(e)
                if done == 0:
                    raise RuntimeError(f"远程返回失败（{last_err}）")
            if t.get("total") and t["done"] < t["total"] * 0.95:
                raise RuntimeError(f"下载不完整 {t['done']}/{t['total']}")
            t["status"] = "done"
            t["finished_at"] = time.time()
            t["speed"] = 0.0
            _dl_save()
            _dl_save()
            if t.get("is_movie"):
                print(f"[导入] {series} 完成", flush=True)
            else:
                print(f"[导入] {series} S{t['season']:02d}E{t['episode']:02d} 完成", flush=True)
        except Exception as e:
            t["status"] = "error"
            t["error"] = str(e)
            t["finished_at"] = time.time()
            t["speed"] = 0.0
        _dl_queue.task_done()
        busy = any(v.get("status") in ("downloading", "queued") for v in _dl_tasks.values())
        if _dl_queue.empty() and not busy:
            try:  # 队列清空后刷新本地 Emby
                c = conf()
                async with httpx.AsyncClient(timeout=10) as cli:
                    await cli.post(f"{c['emby_api_base'].rstrip('/')}/emby/Library/Refresh",
                                   params={"api_key": c["emby_api_key"]})
            except Exception:
                pass

@app.get("/api/admin/remote/config")
def api_remote_config_get(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    c = conf().get("remote_emby") or {}
    return ok({"host": c.get("host", ""), "username": c.get("username", ""),
               "password": c.get("password", ""), "target": c.get("target", "recommend")})

@app.post("/api/admin/remote/config")
async def api_remote_config(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    p = await request.json()
    cur = dict(conf().get("remote_emby") or {})   # 合并，避免冲掉 proxy 等字段
    cur.update({
        "host": (p.get("host") or "").strip().rstrip("/"),
        "username": (p.get("username") or "").strip(),
        "password": p.get("password") or "",
        "target": p.get("target") or "recommend"})
    if p.get("proxy") is not None:
        cur["proxy"] = (p.get("proxy") or "").strip()
    save_conf_partial({"remote_emby": cur})
    return ok(None, "远程服务器配置已保存")

@app.post("/api/admin/remote/connect")
async def api_remote_connect(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    c = conf().get("remote_emby") or {}
    host = (c.get("host") or "").rstrip("/")
    if not host: return err(400, "请先保存远程服务器地址", "NO_HOST")
    try:
        async with httpx.AsyncClient(**_remote_client_kwargs(15)) as cli:
            r = await cli.post(f"{host}/emby/Users/AuthenticateByName",
                headers={"X-Emby-Authorization": 'MediaBrowser Client="emby-lite", Device="downloader", DeviceId="embylite-dl", Version="1.0"'},
                json={"Username": c.get("username"), "Pw": c.get("password")})
        if r.status_code != 200:
            return err(401, f"远程登录失败：HTTP {r.status_code}（检查地址/账号/密码）", "AUTH_FAIL")
        d = r.json()
        _remote["host"] = host
        _remote["token"] = d.get("AccessToken")
        return ok({"user": d.get("User", {}).get("Name")}, "远程连接成功")
    except httpx.HTTPError as e:
        return err(502, f"连接失败: {e}", "CONNECT_FAIL")

@app.get("/api/admin/remote/search")
async def api_remote_search(request: Request, keyword: str = ""):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    if not _remote["token"]: return err(400, "请先连接远程服务器", "NOT_CONNECTED")
    from urllib.parse import quote
    url = (f"{_remote['host']}/emby/Items?Recursive=true&IncludeItemTypes=Series,Movie"
           f"&SearchTerm={quote(keyword)}&Limit=20&SortBy=SortName&api_key={_remote['token']}")
    try:
        async with httpx.AsyncClient(**_remote_client_kwargs(20)) as cli:
            r = await cli.get(url)
        r.raise_for_status()
        items = [{"id": i["Id"], "name": i["Name"], "year": i.get("ProductionYear"),
                  "type": i["Type"]} for i in r.json().get("Items", [])]
        return ok(items)
    except Exception as e:
        return err(502, f"搜索失败: {e}")

@app.get("/api/admin/remote/episodes")
async def api_remote_episodes(request: Request, itemId: str):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    if not _remote["token"]: return err(400, "请先连接远程服务器", "NOT_CONNECTED")
    try:
        async with httpx.AsyncClient(**_remote_client_kwargs(20)) as cli:
            # 电影：把电影本身当一条"分集"返回；剧集：列出全部分集
            r0 = await cli.get(f"{_remote['host']}/emby/Items?Ids={itemId}&Fields=MediaSources,ProductionYear&api_key={_remote['token']}")
            r0.raise_for_status()
            one = (r0.json().get("Items") or [{}])[0]
            series_year = one.get("ProductionYear") or 0
            if one.get("Type") == "Movie":
                ms = (one.get("MediaSources") or [{}])[0]
                return ok([{"id": one["Id"], "name": one["Name"], "series": one["Name"],
                            "year": series_year, "is_movie": True,
                            "season": 1, "episode": 1, "size": ms.get("Size") or 0,
                            "media_source_id": ms.get("Id") or "",
                            "container": (ms.get("Container") or "mkv").split(",")[0]}])
            r = await cli.get(f"{_remote['host']}/emby/Shows/{itemId}/Episodes"
                              f"?Limit=1000&Fields=MediaSources&api_key={_remote['token']}")
        r.raise_for_status()
        eps = []
        for i in r.json().get("Items", []):
            ms = (i.get("MediaSources") or [{}])[0]
            eps.append({"id": i["Id"], "name": i["Name"],
                        "series": i.get("SeriesName") or "",
                        "year": series_year, "is_movie": False,
                        "season": i.get("ParentIndexNumber") or 0,
                        "episode": i.get("IndexNumber") or 0,
                        "size": ms.get("Size") or 0,
                        "media_source_id": ms.get("Id") or "",
                        "container": (ms.get("Container") or "mkv").split(",")[0]})
        return ok(eps)
    except Exception as e:
        return err(502, f"获取分集失败: {e}")

@app.post("/api/admin/remote/download")
async def api_remote_download(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    if not _remote["token"]: return err(400, "请先连接远程服务器", "NOT_CONNECTED")
    p = await request.json()
    items = p.get("items") or []
    if not items: return err(400, "没有选择要下载的集", "EMPTY")
    if len(items) > 2000:
        return err(400, "一次最多提交 2000 个文件，请分批下载", "TOO_MANY")
    ids = []
    for it in items:
        # 同一秒内批量提交几十上百个任务时，旧的 3 位随机数会大量撞 ID（后写覆盖先写）
        tid = f"t{now()}{secrets.token_hex(5)}"
        _dl_tasks[tid] = {"item_id": it.get("id"), "media_source_id": it.get("media_source_id"),
                          "series": it.get("series"), "year": it.get("year") or 0,
                          "is_movie": bool(it.get("is_movie")),
                          "season": int(it.get("season") or 0),
                          "episode": int(it.get("episode") or 0), "ep_name": it.get("name"),
                          "name": it.get("name"), "total": int(it.get("size") or 0),
                          "done": 0, "status": "queued", "added_at": now(), "speed": 0.0,
                          "library": p.get("library") or "recommend"}
        await _dl_queue.put(tid)
        ids.append(tid)
    _dl_save()
    return ok({"tasks": ids}, f"已加入下载队列（{len(ids)} 个）")

@app.post("/api/admin/remote/retry")
async def api_remote_retry(request: Request):
    """重试失败任务：不传 ids 则重试全部失败任务"""
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    try:
        p = await request.json()
    except Exception:
        p = {}
    ids = p.get("ids") or []
    targets = [k for k, v in _dl_tasks.items()
               if v.get("status") == "error" and (not ids or k in ids)]
    if not targets:
        return ok({"retried": 0}, "没有需要重试的任务")
    for tid in targets:
        t = _dl_tasks[tid]
        t["status"] = "queued"
        t["done"] = 0
        t["error"] = ""
        t["speed"] = 0
        t["added_at"] = now()
        t.pop("finished_at", None)
        t.pop("started_at", None)
        t.pop("_spd_ts", None)
        await _dl_queue.put(tid)
    _dl_save()
    return ok({"retried": len(targets)}, f"已重新排队 {len(targets)} 个失败任务")

@app.post("/api/admin/remote/delete")
async def api_remote_delete(request: Request):
    """删除失败/已完成的任务记录；进行中的任务不允许删除"""
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    try:
        p = await request.json()
    except Exception:
        p = {}
    ids = p.get("ids") or []
    removed = 0
    if ids:
        for tid in ids[:500]:
            t = _dl_tasks.get(tid)
            if t and t.get("status") not in ("queued", "downloading"):
                if _dl_remove(tid, clean_file=True):
                    removed += 1
    elif p.get("failed"):
        for tid, t in list(_dl_tasks.items()):
            if t.get("status") == "error":
                if _dl_remove(tid, clean_file=True):
                    removed += 1
    if removed:
        _dl_save()
    return ok({"removed": removed}, f"已删除 {removed} 条记录")

@app.get("/api/admin/remote/progress")
def api_remote_progress(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    now_ts = time.time()
    tasks = []
    for k, v in _dl_tasks.items():
        total = int(v.get("total") or 0)
        done = int(v.get("done") or 0)
        st = v.get("status")
        pct = round(done / total * 100, 1) if total else (100.0 if st == "done" else 0.0)
        speed = float(v.get("speed") or 0)
        eta = int((total - done) / speed) if (speed > 1024 and total > done) else None
        started = v.get("started_at")
        finished = v.get("finished_at")
        elapsed = int((finished or now_ts) - started) if started else None
        tasks.append({
            "id": k,
            "name": f"{v['series']} S{v['season']:02d}E{v['episode']:02d}",
            "series": v.get("series"), "season": v.get("season"), "episode": v.get("episode"),
            "total": total, "done": done, "pct": pct,
            "speed": round(speed), "eta": eta, "elapsed": elapsed,
            "status": st, "error": v.get("error", ""),
            "added_at": v.get("added_at") or 0,
        })
    tasks.sort(key=lambda x: x["added_at"])
    queued = [x for x in tasks if x["status"] == "queued"]
    for i, x in enumerate(queued):
        x["queue_pos"] = i + 1
    summary = {
        "downloading": sum(1 for x in tasks if x["status"] == "downloading"),
        "queued": len(queued),
        "done": sum(1 for x in tasks if x["status"] == "done"),
        "error": sum(1 for x in tasks if x["status"] == "error"),
        "total_speed": round(sum(x["speed"] for x in tasks if x["status"] == "downloading")),
        "remaining_bytes": sum(max(0, x["total"] - x["done"]) for x in tasks if x["status"] in ("downloading", "queued")),
    }
    return ok({"tasks": tasks[-40:], "summary": summary})


# ---------- 115 云盘导入（经 CD2 WebDAV） ----------
import urllib.request, urllib.error, urllib.parse
quote = urllib.parse.quote
CD2_URL = os.environ.get("CD2_URL", "http://172.17.0.1:19798")
CD2_DAV_ROOT = "/dav/115open(6666141)"
VIDEO_EXT = (".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".wmv", ".flv", ".mov", ".rmvb")
SUB_EXT = (".srt", ".ass", ".ssa", ".sup")

def _cd2_auth(user, password):
    import base64
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}

def _cd2_headers():
    c = conf().get("cd2") or {}
    if not c.get("user"): return None
    return _cd2_auth(c["user"], c.get("password", ""))

DAV_BASE = "/dav/115open(6666141)"

def _cd2_propfind(path):
    """列目录，返回 [{name,path,size,isdir}]；path 为 115 根下的相对路径"""
    import xml.etree.ElementTree as ET
    h = _cd2_headers()
    if not h: raise RuntimeError("未配置 CD2 账号")
    rel = quote(path.strip("/"), safe="")
    url = CD2_URL + DAV_BASE + "/" + rel if rel else CD2_URL + DAV_BASE + "/"
    req = urllib.request.Request(url, method="PROPFIND",
                                 headers={**h, "Depth": "1", "Content-Type": "application/xml"})
    data = urllib.request.urlopen(req, timeout=30).read()
    root = ET.fromstring(data)
    out = []
    for node in root.iter():
        if node.tag.split("}")[-1] != "response": continue
        href = node.find(".//{*}href")
        full = urllib.parse.unquote(href.text or "") if href is not None else ""
        rel_name = full.split(DAV_BASE.strip("/"))[-1].strip("/") if DAV_BASE.strip("/") in full else ""
        if not rel_name or rel_name.rstrip("/") == path.strip("/"): continue
        out.append({"name": rel_name.split("/")[-1], "path": rel_name,
                    "isdir": node.find(".//{*}collection") is not None,
                    "size": int(node.find(".//{*}getcontentlength").text)
                            if node.find(".//{*}getcontentlength") is not None
                            and node.find(".//{*}getcontentlength").text else 0})
    return out

@app.get("/api/admin/cd2/config")
def api_cd2_config_get(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    c = conf().get("cd2") or {}
    return ok({"user": c.get("user", ""), "password": c.get("password", "")})

@app.post("/api/admin/cd2/config")
async def api_cd2_config(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    p = await request.json()
    save_conf_partial({"cd2": {"user": (p.get("user") or "").strip(),
                               "password": p.get("password") or ""}})
    return ok(None, "CD2 账号已保存")

@app.get("/api/admin/cd2/browse")
def api_cd2_browse(request: Request, path: str = ""):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    path = path.strip("/")
    try:
        entries = _cd2_propfind(path)
    except urllib.error.HTTPError as e:
        return err(e.code, f"CD2 返回 HTTP {e.code}（检查账号密码）", "CD2_ERR")
    except Exception as e:
        return err(502, f"浏览失败: {e}")
    entries.sort(key=lambda x: (not x["isdir"], x["name"]))
    return ok({"path": path, "entries": entries})

@app.post("/api/admin/cd2/import")
async def api_cd2_import(request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    if not _cd2_headers(): return err(400, "请先配置 CD2 账号", "NO_CONF")
    p = await request.json()
    folder = (p.get("folder") or "").strip("/")
    series = _safe_name(p.get("series") or os.path.basename(folder))
    season = int(p.get("season") or 1)
    target = p.get("target") or "recommend"
    try:
        entries = [e for e in _cd2_propfind(folder) if not e["isdir"]]
    except Exception as e:
        return err(502, f"读取远程目录失败: {e}")
    sel = p.get("files")
    if sel:
        bypath = {e["path"]: e for e in entries}
        files = []
        for f in sel:
            e = bypath.get(f.get("path") or "")
            if e: files.append(e)
        files = files or [{"name": (f.get("name") or ""), "path": f.get("path", ""),
                           "size": f.get("size") or 0} for f in sel]
    else:
        files = [e for e in entries if not e["isdir"]]
    vids = [f for f in files if f["name"].lower().endswith(VIDEO_EXT)]
    subs = [f for f in files if f["name"].lower().endswith(SUB_EXT)]
    if not vids and not subs: return err(400, "没有选择可导入的文件", "EMPTY")
    if not vids:
        vids, subs = subs, []
    queued = 0
    for v in vids:
        m = re.search(r"S(\d{1,2})E(\d{1,3})", v["name"], re.I)
        if m: vsn, ven = int(m.group(1)), int(m.group(2))
        else: vsn, ven = season, queued + 1
        sext = os.path.splitext(v["name"])[1]
        base = f"{series} - S{vsn:02d}E{ven:02d}"
        src_url = CD2_URL + DAV_BASE + "/" + quote(v["path"], safe="")
        tid = f"c{now()}{secrets.token_hex(5)}"
        _dl_tasks[tid] = {"mode": "url", "src_url": src_url, "headers": _cd2_headers(),
                          "series": series, "season": vsn, "episode": ven,
                          "ep_name": v["name"], "name": v["name"],
                          "total": v["size"], "done": 0, "status": "queued", "library": target}
        sdir = MEDIA_ROOT / target / _safe_name(series) / f"Season {vsn}"
        sdir.mkdir(parents=True, exist_ok=True)
        _dl_tasks[tid]["file"] = str(sdir / (base + sext))
        await _dl_queue.put(tid)
        queued += 1
        vlow = os.path.splitext(v["name"])[0][:10].lower()
        for s in subs:
            slow = s["name"].lower()
            if slow.startswith(vlow) and slow.endswith(SUB_EXT):
                stid = f"c{now()}{secrets.randbelow(1000):03d}"
                _dl_tasks[stid] = {"mode": "url", "src_url": CD2_URL + DAV_BASE + "/" + quote(s["path"], safe=""),
                                   "headers": _cd2_headers(), "series": series, "season": vsn,
                                   "episode": ven, "ep_name": s["name"], "name": s["name"],
                                   "total": s["size"], "done": 0, "status": "queued", "library": target}
                _dl_tasks[stid]["file"] = str(sdir / f"{series} - S{vsn:02d}E{ven:02d}.chi{os.path.splitext(s['name'])[1]}")
                await _dl_queue.put(stid)
    return ok({"queued": queued}, f"已加入导入队列（{queued} 个视频）")


# ---------- 求片 ----------
def _norm_title(s: str) -> str:
    s = (s or "").lower()
    return re.sub(r"[\s\-_·:：,，.。!！?？()（）\[\]【】'\"“”‘’/\\~～]+", "", s)

async def _emby_find(title: str):
    """在本地媒体库里找同名/近似的剧集或电影，找到返回库里名称"""
    import urllib.parse as _up
    q = _up.quote((title or "").strip())
    if not q: return None
    try:
        items = (await emby_get("/emby/Items?Recursive=true&IncludeItemTypes=Series,Movie"
                                f"&SearchTerm={q}&Limit=10")).get("Items", [])
    except Exception:
        return None
    nt = _norm_title(title)
    if not nt: return None
    for i in items:
        ni = _norm_title(i.get("Name"))
        if not ni: continue
        if ni == nt or ni in nt or nt in ni:
            return i.get("Name")
    return None

R_STATUSES = ("pending", "completed", "rejected")


def _request_dict(r) -> dict:
    d = dict(r)
    d["qq"] = d.get("qq") or None
    d["source"] = d.get("source") or "web"
    d["admin_note"] = d.get("admin_note") or ""
    return d


def _emit_event(con, r):
    """写一条求片事件，供 QQ 机器人增量拉取。r 需包含 id/title/year/kind/note/status/matched/qq/username/source/admin_note"""
    typ = "request." + (r["status"] if r["status"] in R_STATUSES else "pending")
    data = _request_dict(r)
    con.execute("INSERT INTO request_events(request_id,type,qq,data,created_at) VALUES(?,?,?,?,?)",
                (r["id"], typ, r["qq"] or 0, json.dumps(data, ensure_ascii=False), now()))
    return typ


async def _create_request(payload: dict, user=None, qq=None, source="web", nickname=""):
    """Web 与 QQ 共用的求片落库逻辑。返回 (data, err_tuple) 二选一"""
    p = payload or {}
    title = (p.get("title") or "").strip()
    if not (1 <= len(title) <= 80):
        return None, (400, "请填写片名（80 字以内）", "TITLE_INVALID")
    year = str(p.get("year") or "").strip()[:8]
    kind = p.get("kind") or "剧集"
    if kind not in ("剧集", "电影", "动画"): kind = "剧集"
    note = str(p.get("note") or "").strip()[:200]
    uid = user["id"] if user else None
    username = (user["username"] if user else "") or nickname or (f"QQ{qq}" if qq else "游客")
    con = db()
    if user:
        dup = con.execute("SELECT * FROM requests WHERE user_id=? AND title=? AND status='pending'",
                          (uid, title)).fetchone()
    else:
        dup = con.execute("SELECT * FROM requests WHERE qq=? AND title=? AND status='pending'",
                          (qq, title)).fetchone()
    if dup:
        con.close()
        return None, (409, "这部已经在求片列表里了，入库后会自动标记完成", "DUP", _request_dict(dup))
    matched = await _emby_find(title)
    status = "completed" if matched else "pending"
    t0 = now()
    cur = con.execute("""INSERT INTO requests(user_id,username,title,year,kind,note,status,matched,
                                             created_at,updated_at,qq,source)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (uid, username, title, year, kind, note, status, matched or "", t0, t0,
                       qq or None, source))
    con.commit()
    row = con.execute("SELECT * FROM requests WHERE id=?", (cur.lastrowid,)).fetchone()
    _emit_event(con, row)
    con.commit()
    con.close()
    return _request_dict(row), None


async def requests_loop():
    """每 10 分钟复查待处理求片，库里有了就自动标记完成，并写事件通知 QQ"""
    while True:
        try:
            con = db()
            rows = con.execute("SELECT * FROM requests WHERE status='pending' ORDER BY id DESC LIMIT 40").fetchall()
            con.close()
            for r in rows:
                m = await _emby_find(r["title"])
                if m:
                    con = db()
                    con.execute("UPDATE requests SET status='completed', matched=?, updated_at=? WHERE id=?",
                                (m, now(), r["id"]))
                    row = con.execute("SELECT * FROM requests WHERE id=?", (r["id"],)).fetchone()
                    if row:
                        _emit_event(con, row)
                    con.commit(); con.close()
                    print(f"[求片] 自动完成：{r['title']} → {m}", flush=True)
                await asyncio.sleep(0.4)
        except Exception:
            pass
        await asyncio.sleep(600)


@app.post("/api/me/requests")
async def api_me_request_create(request: Request, payload: dict = None):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    if not rate_limit(f"req:{u['id']}", 10, 3600):
        return err(429, "提交太频繁，歇一会儿再试", "RATE_LIMITED")
    row, e = await _create_request(payload or {}, user=u, qq=u["qq"] if "qq" in u.keys() else None, source="web")
    if e:
        return err(e[0], e[1], e[2])
    if row["status"] == "completed":
        return ok({"id": row["id"], "status": row["status"], "matched": row["matched"]},
                  f"媒体库已有《{row['matched']}》，直接搜来看吧")
    return ok({"id": row["id"], "status": row["status"]}, "已提交，入库后会自动标记完成")


@app.get("/api/me/requests")
def api_me_requests(request: Request):
    u = current_user(request)
    if not u: return err(401, "未登录", "UNAUTHORIZED")
    con = db()
    rows = con.execute("""SELECT id,title,year,kind,note,status,matched,admin_note,created_at,updated_at
                          FROM requests WHERE user_id=? ORDER BY id DESC LIMIT 50""", (u["id"],)).fetchall()
    con.close()
    return ok([dict(r) for r in rows])


@app.get("/api/admin/requests")
def api_admin_requests(request: Request, status: str = ""):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    con = db()
    if status in R_STATUSES:
        rows = con.execute("SELECT * FROM requests WHERE status=? ORDER BY id DESC LIMIT 200", (status,)).fetchall()
    else:
        rows = con.execute("""SELECT * FROM requests
                              ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'completed' THEN 1 ELSE 2 END, id DESC
                              LIMIT 200""").fetchall()
    con.close()
    return ok([_request_dict(r) for r in rows])


@app.post("/api/admin/requests/{rid}/status")
async def api_admin_request_status(rid: int, request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    p = await request.json()
    st = p.get("status")
    if st not in R_STATUSES:
        return err(400, "状态不合法", "BAD_STATUS")
    note = p.get("note") if isinstance(p.get("note"), str) else None
    con = db()
    row = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    if not row:
        con.close(); return err(404, "求片记录不存在", "NOT_FOUND")
    matched = (p.get("matched") or "").strip()[:200] or (row["matched"] or "")
    if st == "completed" and not matched:
        matched = await _emby_find(row["title"]) or ""
    admin_note = note[:200] if note is not None else (row["admin_note"] or "")
    con.execute("UPDATE requests SET status=?, matched=?, admin_note=?, updated_at=? WHERE id=?",
                (st, matched, admin_note, now(), rid))
    new_row = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    if st != row["status"]:
        _emit_event(con, new_row)
    con.commit(); con.close()
    return ok({"status": st, "id": rid}, "已更新")


@app.delete("/api/admin/requests/{rid}")
def api_admin_request_delete(rid: int, request: Request):
    if not require_admin(request): return err(403, "需要管理员权限", "FORBIDDEN")
    con = db()
    con.execute("DELETE FROM requests WHERE id=?", (rid,))
    con.commit(); con.close()
    return ok(None, "已删除")


# ---------- QQ 机器人 API（/api/v1/bot/*） ----------
# 给 NoneBot 插件用：群里求片、查状态、审核、增量拉取事件做通知。
# 鉴权沿用内部接口的 Authorization: Bearer <config.bind_secret>。
# 说明见 BOT_API.md。

def _bot_qq(v):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 10000 <= n <= 10 ** 12 else None


def _bot_admin(operator_qq) -> bool:
    """申请人是管理员 QQ 时才允许代为审核；不带 operator_qq 视为 bot 自身（受 bind_secret 保护）"""
    if operator_qq in (None, ""):
        return True
    q = _bot_qq(operator_qq)
    if not q:
        return False
    con = db()
    row = con.execute("SELECT 1 FROM users WHERE qq=? AND is_admin=1 AND active=1", (q,)).fetchone()
    con.close()
    return bool(row)


@app.post("/api/v1/bot/requests")
async def api_bot_request_create(request: Request):
    """QQ 群求片：{qq, title, year?, kind?, note?, nickname?, group_id?}"""
    if not _internal_authed(request): return err(401, "未授权", "UNAUTHORIZED")
    try:
        p = await request.json()
    except Exception:
        p = {}
    qq = _bot_qq(p.get("qq"))
    if not qq: return err(400, "缺少有效的 QQ 号", "QQ_INVALID")
    if not rate_limit(f"botreq:{qq}", 10, 3600):
        return err(429, "提交太频繁，歇一会儿再试", "RATE_LIMITED")
    con = db()
    user = con.execute("SELECT * FROM users WHERE qq=?", (qq,)).fetchone()
    con.close()
    nickname = str(p.get("nickname") or "").strip()[:40]
    row, e = await _create_request(p, user=user, qq=qq, source="qq", nickname=nickname)
    if e:
        data = {"request": e[3]} if len(e) > 3 else None
        return JSONResponse({"success": False, "code": e[0], "error_code": e[2],
                             "message": e[1], "data": data}, status_code=e[0])
    msg = (f"媒体库已有《{row['matched']}》" if row["status"] == "completed"
           else "已提交，入库后会通知你")
    return ok({"request": row}, msg)


@app.get("/api/v1/bot/requests")
def api_bot_requests(request: Request, qq: str = "", status: str = "",
                     since: str = "", limit: int = Query(50, ge=1, le=200)):
    """查询求片：?qq= &status= &since=(updated_at 大于该 unix 时间)"""
    if not _internal_authed(request): return err(401, "未授权", "UNAUTHORIZED")
    sql = "SELECT * FROM requests WHERE 1=1"
    args = []
    if qq:
        q = _bot_qq(qq)
        if not q: return err(400, "QQ 号不合法", "QQ_INVALID")
        sql += " AND qq=?"; args.append(q)
    if status in R_STATUSES:
        sql += " AND status=?"; args.append(status)
    if since:
        try:
            args.append(int(since)); sql += " AND updated_at>?"
        except ValueError:
            return err(400, "since 不合法", "BAD_SINCE")
    sql += " ORDER BY id DESC LIMIT ?"; args.append(limit)
    con = db()
    rows = con.execute(sql, args).fetchall()
    con.close()
    return ok({"items": [_request_dict(r) for r in rows], "count": len(rows)})


@app.get("/api/v1/bot/requests/{rid}")
def api_bot_request_get(rid: int, request: Request):
    if not _internal_authed(request): return err(401, "未授权", "UNAUTHORIZED")
    con = db()
    row = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    con.close()
    if not row: return err(404, "求片记录不存在", "NOT_FOUND")
    return ok({"request": _request_dict(row)})


@app.post("/api/v1/bot/requests/{rid}/status")
async def api_bot_request_status(rid: int, request: Request):
    """由 QQ 侧更新求片状态：{status, operator_qq?, matched?, note?}；有变化才产生事件"""
    if not _internal_authed(request): return err(401, "未授权", "UNAUTHORIZED")
    try:
        p = await request.json()
    except Exception:
        p = {}
    if not _bot_admin(p.get("operator_qq")):
        return err(403, "只有管理员 QQ 才能审核求片", "NOT_ADMIN")
    st = p.get("status")
    if st not in R_STATUSES:
        return err(400, "状态不合法", "BAD_STATUS")
    con = db()
    row = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    if not row:
        con.close(); return err(404, "求片记录不存在", "NOT_FOUND")
    matched = str(p.get("matched") or "").strip()[:200] or (row["matched"] or "")
    if st == "completed" and not matched:
        matched = await _emby_find(row["title"]) or ""
    note = p.get("note") if isinstance(p.get("note"), str) else None
    admin_note = note[:200] if note is not None else (row["admin_note"] or "")
    con.execute("UPDATE requests SET status=?, matched=?, admin_note=?, updated_at=? WHERE id=?",
                (st, matched, admin_note, now(), rid))
    new_row = con.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
    if st != row["status"]:
        _emit_event(con, new_row)
    con.commit(); con.close()
    return ok({"request": _request_dict(new_row)}, "已更新")


@app.get("/api/v1/bot/events")
def api_bot_events(request: Request, since: int = Query(0, ge=0),
                   limit: int = Query(100, ge=1, le=500), unacked: int = 0):
    """增量拉取求片事件。推荐两种用法：
    1) 记住上次的 last_id，下次传 since=last_id；
    2) unacked=1 拉未 ack 的，处理完调 POST /api/v1/bot/events/ack。"""
    if not _internal_authed(request): return err(401, "未授权", "UNAUTHORIZED")
    con = db()
    if unacked:
        rows = con.execute("SELECT * FROM request_events WHERE delivered_at=0 ORDER BY id ASC LIMIT ?",
                           (limit,)).fetchall()
    else:
        rows = con.execute("SELECT * FROM request_events WHERE id>? ORDER BY id ASC LIMIT ?",
                           (since, limit)).fetchall()
    con.close()
    out = []
    for r in rows:
        try:
            data = json.loads(r["data"] or "{}")
        except Exception:
            data = {}
        out.append({"id": r["id"], "type": r["type"], "request_id": r["request_id"],
                    "qq": r["qq"] or None, "created_at": r["created_at"],
                    "delivered": bool(r["delivered_at"]), "data": data})
    return ok({"events": out, "count": len(out),
               "last_id": out[-1]["id"] if out else since})


@app.post("/api/v1/bot/events/ack")
async def api_bot_events_ack(request: Request):
    """确认事件已投递：{ids:[...]} 或 {up_to: last_id}"""
    if not _internal_authed(request): return err(401, "未授权", "UNAUTHORIZED")
    try:
        p = await request.json()
    except Exception:
        p = {}
    con = db()
    n = 0
    ids = p.get("ids")
    if isinstance(ids, list):
        for i in ids:
            try:
                cur = con.execute("UPDATE request_events SET delivered_at=? WHERE id=? AND delivered_at=0",
                                  (now(), int(i)))
                n += cur.rowcount
            except (TypeError, ValueError):
                pass
    elif p.get("up_to") is not None:
        try:
            cur = con.execute("UPDATE request_events SET delivered_at=? WHERE id<=? AND delivered_at=0",
                              (now(), int(p["up_to"])))
            n = cur.rowcount
        except (TypeError, ValueError):
            con.close(); return err(400, "up_to 不合法", "BAD_UP_TO")
    else:
        con.close(); return err(400, "请传 ids 或 up_to", "BAD_ACK")
    con.commit(); con.close()
    return ok({"acked": n})


# ---------- QQ 群成员（/api/v1/bot/group-members） ----------
# 数据源是 QQ 网关（SnowLuma / OneBot v11）的 get_group_member_list。
# 配置在 data/config.json：onebot_http_url / onebot_access_token / qq_group_id
# 面板本身不存成员名单，每次按需去 QQ 拉（默认 30 秒缓存，refresh=1 强制实时）。

_GM_CACHE = {"gid": 0, "ts": 0, "members": []}
_GM_FIELDS = ("user_id", "nickname", "card", "role", "join_time", "last_sent_time",
              "shut_up_timestamp", "is_robot", "title", "level")


def _onebot_base():
    c = conf()
    return (str(c.get("onebot_http_url") or "")).strip().rstrip("/"), str(c.get("onebot_access_token") or "").strip()


async def _onebot_call(action: str, params: dict, timeout: float = 20.0):
    base, token = _onebot_base()
    if not base:
        raise RuntimeError("onebot_http_url 未配置")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(timeout=timeout) as cli:
        r = await cli.post(f"{base}/{action}", json=params, headers=headers)
    if r.status_code != 200:
        raise RuntimeError(f"OneBot HTTP {r.status_code}: {r.text[:200]}")
    j = r.json()
    if j.get("status") == "failed" or j.get("retcode") not in (0, None):
        raise RuntimeError(f"OneBot retcode={j.get('retcode')} {j.get('message') or j.get('wording') or ''}")
    return j.get("data")


@app.get("/api/v1/bot/group-members")
@app.get("/api/v1/internal/group-members")
async def api_bot_group_members(request: Request, group_id: str = "", refresh: int = 0):
    """实时（或 30 秒缓存）获取 QQ 群成员列表。
    GET ?group_id=100000000&refresh=1  —— group_id 留空用配置里的 qq_group_id"""
    if not _internal_authed(request): return err(401, "未授权", "UNAUTHORIZED")
    c = conf()
    raw = (group_id or "").strip() or str(c.get("qq_group_id") or "")
    try:
        gid = int(raw)
    except (TypeError, ValueError):
        gid = 0
    if gid <= 0:
        return err(400, "缺少 group_id", "GROUP_REQUIRED")
    ts = now()
    cached = (not refresh) and _GM_CACHE["gid"] == gid and (ts - _GM_CACHE["ts"] < 30)
    members = _GM_CACHE["members"] if cached else []
    if not cached:
        try:
            data = await _onebot_call("get_group_member_list", {"group_id": gid, "no_cache": True})
        except Exception as e:
            # 用 424 而不是 502：Cloudflare 会把 5xx 换成自己的错误页，机器人就看不到 error_code 了
            return err(424, f"QQ 网关调用失败：{e}", "ONEBOT_FAIL")
        members = []
        for m in (data or []):
            if not isinstance(m, dict):
                continue
            row = {k: m.get(k) for k in _GM_FIELDS}
            try:
                row["user_id"] = int(row.get("user_id"))
            except (TypeError, ValueError):
                continue
            members.append(row)
        _GM_CACHE.update({"gid": gid, "ts": ts, "members": members})
    qqs = [m["user_id"] for m in members]
    return ok({"group_id": gid, "count": len(members), "qqs": qqs, "members": members,
               "fetched_at": ts, "cached": cached, "source": "onebot:get_group_member_list"})