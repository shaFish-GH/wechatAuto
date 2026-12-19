# -*- coding: utf-8 -*-
"""本机微信 4.x 数据库数据层。

这条链路只读本机微信落盘数据，不抓协议、不改微信：
  1. 找到 xwechat_files/<wxid>/db_storage
  2. 从已登录 Weixin.exe 进程内存里取每个库的 raw key
  3. 把 contact.db / session.db / message/message_N.db（以及 media）解密到 decrypted/
  4. 读明文 SQLite 导出 friends.json / messages.json
  5. 监控时直接以只读 SQLCipher 连接增量读取 Msg_<md5(session)>，不反复解密整库

消息表名规则：Msg_<md5(username)>；real_sender_id 对应同一消息库 Name2Id.rowid。
消息正文在 message_content，长消息可能是 zstd 压缩的 blob。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import hashlib
import hmac as hmac_mod
import json
import os
import re
import sqlite3
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    import zstandard as zstd
except Exception:  # pragma: no cover - 缺少依赖时给明确提示
    zstd = None

try:
    import sqlcipher3
except Exception:  # pragma: no cover - 缺少依赖时给明确提示
    sqlcipher3 = None


APP_NAME = "微信自动回复4"
PAGE_SIZE = 4096
KEY_SIZE = 32
SALT_SIZE = 16
RESERVE_SIZE = 80
HEX_KEY_RE = re.compile(rb"x'([0-9a-fA-F]{64,192})'")
MESSAGE_TABLE = "Msg_"
KEY_SCAN_LOCK = threading.Lock()

SYSTEM_USERNAMES = {
    "weixin", "qqmail", "filehelper", "fmessage", "medianote", "floatbottle",
    "newsapp", "notifymessage", "blogapp", "facebookapp", "feedsapp",
    "qmessage", "qqsafe", "tmessage", "brandsessionholder",
    "brandservicesessionholder", "officialaccounts", "mphelper",
}

# 消息类型 base（local_type 低 32 位）到可读类型
MSG_TYPE_MAP = {
    1: "text", 3: "image", 34: "voice", 43: "video", 47: "emoji",
    48: "location", 49: "app", 10000: "system",
}


class WeChatDBError(RuntimeError):
    """本地微信数据层错误。"""


class WeChatKeysUnavailable(WeChatDBError):
    """取不到数据库密钥（未登录、未运行、权限不足或版本不匹配）。"""


def _make_log(log: Optional[Callable[[str], None]]) -> Callable[[str], None]:
    if log is not None:
        return log
    return lambda text: print(text, flush=True)


def normalize_rel(rel: str) -> str:
    return str(rel).replace("\\", "/").lstrip("/")


def message_table(username: str) -> str:
    return MESSAGE_TABLE + hashlib.md5(username.encode("utf-8")).hexdigest()


def guess_wxid(account_dir: Path) -> str:
    """从 xwechat_files 下的账号目录名猜当前 wxid。"""
    name = Path(account_dir).name
    if "_" in name:
        base, suffix = name.rsplit("_", 1)
        if len(suffix) in (4, 8) and all(ch in "0123456789abcdefABCDEF" for ch in suffix):
            name = base
    return name if name.startswith("wxid_") else ""


# ---------------------------------------------------------------------------
# 找目录
# ---------------------------------------------------------------------------

def _candidate_roots(data_root: str = "") -> List[Path]:
    roots: List[Path] = []

    def add(value: Any) -> None:
        if not value:
            return
        p = Path(str(value)).expanduser()
        if p not in roots:
            roots.append(p)

    add(data_root)
    add(os.environ.get("WECHAT_DATA_DIR"))
    add(os.environ.get("WECHAT_FILES"))
    home = Path.home()
    add(home / "xwechat_files")
    add(home / "Documents" / "xwechat_files")
    add(home / "文档" / "xwechat_files")
    add(home / "Desktop" / "xwechat_files")
    add(home / "WeChat Files")
    add(home / "Documents" / "WeChat Files")
    if os.name == "nt":
        for drive in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            add(f"{drive}:\\xwechat_files")
            add(f"{drive}:\\WeChat Files")
            add(f"{drive}:\\Program Files\\Tencent\\WeChat\\WeChat Files")
    return roots


def find_wechat_roots(data_root: str = "") -> List[Path]:
    """返回所有存在 db_storage 的 xwechat_files 根目录。"""
    found: List[Path] = []
    for root in _candidate_roots(data_root):
        try:
            if not root.is_dir():
                continue
            if (root / "db_storage").is_dir() or any(
                child.is_dir() and (child / "db_storage").is_dir()
                for child in root.iterdir()
            ):
                if root not in found:
                    found.append(root)
        except OSError:
            continue
    return found


def find_account_dir(data_root: str = "", wxid: str = "", log: Optional[Callable[[str], None]] = None) -> Tuple[Path, Path]:
    """定位当前登录账号的目录，返回 (xwechat_files 根, 账号目录)。"""
    logger = _make_log(log)
    roots = find_wechat_roots(data_root)
    if not roots:
        raise WeChatDBError(
            "没有找到 xwechat_files 目录。请确认微信已登录，或在 config.json 的 local_db.db_dir 里填写 db_storage 路径。"
        )

    wanted = (wxid or "").strip()
    if wanted in ("—", "-", "未连接", "未获取"):
        wanted = ""

    accounts: List[Tuple[Path, Path, float]] = []
    for root in roots:
        try:
            children = [root] if (root / "db_storage").is_dir() else [
                child for child in root.iterdir()
                if child.is_dir() and (child / "db_storage").is_dir()
            ]
        except OSError:
            continue
        for child in children:
            db_dir = child / "db_storage"
            latest = 0.0
            try:
                for p in (db_dir / "message").glob("message_*.db"):
                    latest = max(latest, p.stat().st_mtime)
                for p in (db_dir / "contact").glob("contact.db"):
                    latest = max(latest, p.stat().st_mtime)
            except OSError:
                pass
            accounts.append((root, child, latest))

    if not accounts:
        raise WeChatDBError("xwechat_files 下没有找到带 db_storage 的微信账号目录。")

    matched: List[Tuple[Path, Path, float]] = []
    if wanted:
        for item in accounts:
            name = item[1].name
            if name == wanted or name.startswith(wanted + "_") or wanted in name:
                matched.append(item)
    if not matched:
        matched = accounts[:]
        if wanted:
            logger(f"[本地库] 没有按 wxid={wanted} 找到账号目录，改用最近活动的账号。")
    matched.sort(key=lambda item: item[2], reverse=True)
    root, account, _ = matched[0]
    return root, account


def resolve_db_dir(data_root: str = "", wxid: str = "", db_dir: str = "",
                   log: Optional[Callable[[str], None]] = None) -> Tuple[Path, Path]:
    """返回 (xwechat_files 根, db_storage 目录)。db_dir 优先。"""
    logger = _make_log(log)
    if db_dir:
        p = Path(db_dir).expanduser()
        if p.name.lower() != "db_storage" and (p / "db_storage").is_dir():
            p = p / "db_storage"
        if not p.is_dir():
            raise WeChatDBError(f"配置的数据库目录不存在：{p}")
        account = p.parent if p.name.lower() == "db_storage" else p
        return account.parent, p
    root, account = find_account_dir(data_root, wxid, logger)
    return root, account / "db_storage"


def scan_accounts(data_root: str = "", log: Optional[Callable[[str], None]] = None) -> List[Dict[str, Any]]:
    """扫描本机 xwechat_files 下所有带 db_storage 的账号，供“连接微信数据库”选择。"""
    logger = _make_log(log)
    rows: List[Dict[str, Any]] = []
    for root in find_wechat_roots(data_root):
        try:
            children = [root] if (root / "db_storage").is_dir() else [
                child for child in root.iterdir()
                if child.is_dir() and (child / "db_storage").is_dir()
            ]
        except OSError:
            continue
        for account in children:
            db_dir = account / "db_storage"
            if not db_dir.is_dir():
                continue
            latest = 0.0
            contact_size = 0
            total_size = 0
            for rel in relevant_db_files(db_dir, include_media=False):
                p = db_dir / rel
                try:
                    stat = p.stat()
                except OSError:
                    continue
                total_size += stat.st_size
                if rel == "contact/contact.db":
                    contact_size = stat.st_size
                latest = max(latest, stat.st_mtime)
            try:
                for p in (db_dir / "message").glob("media_*.db"):
                    latest = max(latest, p.stat().st_mtime)
            except OSError:
                pass
            rows.append({
                "root": str(root),
                "account_dir": str(account),
                "db_dir": str(db_dir),
                "wxid": guess_wxid(account),
                "latest": latest,
                "date": datetime.fromtimestamp(latest).strftime("%Y-%m-%d %H:%M:%S") if latest else "",
                "size_mb": round(contact_size / 1024 / 1024, 2),
                "total_size_mb": round(total_size / 1024 / 1024, 1),
            })
    rows.sort(key=lambda item: float(item.get("latest") or 0), reverse=True)
    if not rows:
        logger("[本地库] 没有扫描到带 db_storage 的微信账号")
    return rows


def relevant_db_files(db_dir: Path, include_media: bool = True) -> List[str]:
    """本数据层关心的库，返回相对 db_storage 的 POSIX 路径。"""
    db_dir = Path(db_dir)
    out: List[str] = []

    def add(rel: str) -> None:
        if (db_dir / rel).is_file() and rel not in out:
            out.append(rel)

    add("contact/contact.db")
    add("contact/contact_fts.db")
    add("session/session.db")
    msg_dir = db_dir / "message"
    if msg_dir.is_dir():
        shards: List[Tuple[int, str]] = []
        for pattern, prefix, enabled in (
            ("message_*.db", "message_", True),
            ("media_*.db", "media_", include_media),
        ):
            if not enabled:
                continue
            for p in msg_dir.glob(pattern):
                tail = p.stem[len(prefix):]
                if tail.isdigit() and p.is_file():
                    shards.append((int(tail), f"message/{p.name}"))
        for _, rel in sorted(shards):
            add(rel)
    return out


# ---------------------------------------------------------------------------
# 密钥：内存扫描 / 缓存 / 校验
# ---------------------------------------------------------------------------

def read_page1(path: Path) -> Optional[bytes]:
    try:
        if Path(path).stat().st_size < PAGE_SIZE:
            return None
        with open(path, "rb") as handle:
            return handle.read(PAGE_SIZE)
    except OSError:
        return None


def verify_enc_key(enc_key: bytes, page1: bytes) -> bool:
    if len(enc_key) != KEY_SIZE or len(page1) < PAGE_SIZE:
        return False
    salt = page1[:SALT_SIZE]
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SIZE)
    hmac_data = page1[SALT_SIZE: PAGE_SIZE - RESERVE_SIZE + 16]
    stored = page1[PAGE_SIZE - 64: PAGE_SIZE]
    digest = hmac_mod.new(mac_key, hmac_data, hashlib.sha512)
    digest.update(struct.pack("<I", 1))
    return digest.digest() == stored


def read_keys_file(path: Path) -> Dict[str, str]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    keys: Dict[str, str] = {}
    if not isinstance(raw, dict):
        return keys
    for rel, value in raw.items():
        if str(rel).startswith("_"):
            continue
        if isinstance(value, dict):
            key = str(value.get("enc_key") or "").strip()
        elif isinstance(value, str):
            key = value.strip()
        else:
            continue
        if len(key) == 64:
            keys[normalize_rel(rel)] = key.lower()
    return keys


def write_keys_file(path: Path, keys: Dict[str, str], db_dir: Path, log: Optional[Callable[[str], None]] = None) -> None:
    logger = _make_log(log)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: Dict[str, Any] = {"_db_dir": str(db_dir), "_updated_at": int(time.time())}
    for rel, key in sorted(keys.items()):
        entry: Dict[str, Any] = {"enc_key": key}
        page1 = read_page1(Path(db_dir) / rel)
        if page1:
            entry["salt"] = page1[:SALT_SIZE].hex()
            try:
                entry["size_mb"] = round((Path(db_dir) / rel).stat().st_size / 1024 / 1024, 1)
            except OSError:
                pass
        data[rel] = entry
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger(f"[本地库] 写密钥缓存失败：{exc}")
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def find_weixin_pids() -> List[Tuple[int, int]]:
    """返回正在运行的 Weixin.exe [(pid, 内存 KB)]，按内存从大到小。"""
    rows: List[Tuple[int, int]] = []
    try:
        import psutil  # type: ignore
        for proc in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                if str(proc.info.get("name") or "").lower() != "weixin.exe":
                    continue
                mem = proc.info.get("memory_info")
                rss = int(getattr(mem, "rss", 0) or 0) // 1024
                rows.append((int(proc.info["pid"]), rss))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
    except Exception:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        try:
            result = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, creationflags=flags, timeout=20,
            )
            for line in result.stdout.strip().splitlines():
                parts = line.strip().strip('"').split('","')
                if len(parts) >= 5:
                    pid = int(parts[1])
                    mem = int(parts[4].replace(",", "").replace(" K", "").strip() or "0")
                    rows.append((pid, mem))
        except Exception:
            pass
    rows.sort(key=lambda item: item[1], reverse=True)
    return rows


class _MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_uint64),
        ("AllocationBase", ctypes.c_uint64),
        ("AllocationProtect", wt.DWORD),
        ("_pad1", wt.DWORD),
        ("RegionSize", ctypes.c_uint64),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
        ("_pad2", wt.DWORD),
    ]


_READABLE_PROTECT = {0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80}
_MEM_COMMIT = 0x1000
_PROCESS_VM_READ = 0x0010
_PROCESS_QUERY_INFORMATION = 0x0400
_KERNEL32 = None


def _kernel32():
    global _KERNEL32
    if _KERNEL32 is None:
        if os.name != "nt":
            raise WeChatKeysUnavailable("从进程内存取微信密钥只支持 Windows。")
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.OpenProcess.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle.restype = wt.BOOL
        k.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
        k.ReadProcessMemory.restype = wt.BOOL
        k.VirtualQueryEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        k.VirtualQueryEx.restype = ctypes.c_size_t
        _KERNEL32 = k
    return _KERNEL32


def _read_mem(handle: int, address: int, size: int) -> Optional[bytes]:
    if size <= 0:
        return b""
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t(0)
    ok = _kernel32().ReadProcessMemory(ctypes.c_void_p(handle), ctypes.c_void_p(address), buf, size, ctypes.byref(got))
    if not ok:
        return None
    return buf.raw[:got.value]


def _iter_regions(handle: int):
    k = _kernel32()
    addr = 0
    mbi = _MBI()
    max_addr = 0x7FFFFFFFFFFF
    while addr < max_addr:
        got = k.VirtualQueryEx(ctypes.c_void_p(handle), ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
        if not got:
            break
        try:
            base = int(mbi.BaseAddress)
            size = int(mbi.RegionSize)
            state = int(mbi.State)
            protect = int(mbi.Protect)
        except Exception:
            break
        if state == _MEM_COMMIT and protect in _READABLE_PROTECT and 0 < size < 500 * 1024 * 1024:
            yield base, size
        nxt = base + size
        if nxt <= addr:
            break
        addr = nxt


def _scan_memory_for_keys(
    data: bytes,
    page1_by_salt: Dict[str, bytes],
    remaining: Set[str],
    found: Dict[str, str],
    logger: Callable[[str], None],
    label: str,
) -> int:
    matches = 0
    for match in HEX_KEY_RE.finditer(data):
        matches += 1
        full = match.group(1).decode("ascii", "ignore")
        key_hex = full[:64]
        salt_hex = None
        if len(full) == 96:
            salt_hex = full[64:]
        elif len(full) == 64:
            salt_hex = None
        elif len(full) > 96 and len(full) % 2 == 0:
            salt_hex = full[-32:]

        candidates: List[str] = []
        if salt_hex is not None:
            if salt_hex not in remaining:
                continue
            candidates = [salt_hex]
        else:
            if not remaining:
                continue
            candidates = list(remaining)

        try:
            key_bytes = bytes.fromhex(key_hex)
        except ValueError:
            continue
        if len(key_bytes) != KEY_SIZE:
            continue

        for candidate in candidates:
            if candidate not in remaining:
                continue
            page1 = page1_by_salt.get(candidate)
            if page1 and verify_enc_key(key_bytes, page1):
                found[candidate] = key_hex.lower()
                remaining.discard(candidate)
                logger(f"[本地库] 找到密钥 {label} salt={candidate[:8]}…，剩余 {len(remaining)} 个")
        if not remaining:
            break
    return matches


def scan_memory_keys(
    db_dir: Path,
    rels: Sequence[str],
    page1_by_rel: Optional[Dict[str, bytes]] = None,
    log: Optional[Callable[[str], None]] = None,
) -> Dict[str, str]:
    """从 Weixin.exe 内存扫描缺失的密钥，返回 {rel: enc_key_hex}。"""
    logger = _make_log(log)
    db_dir = Path(db_dir)
    page1_by_rel = dict(page1_by_rel or {})
    salt_to_rels: Dict[str, List[str]] = {}
    page1_by_salt: Dict[str, bytes] = {}
    for rel in rels:
        page1 = page1_by_rel.get(rel) or read_page1(db_dir / rel)
        if not page1:
            continue
        page1_by_rel[rel] = page1
        salt = page1[:SALT_SIZE].hex()
        page1_by_salt.setdefault(salt, page1)
        salt_to_rels.setdefault(salt, []).append(rel)
    if not salt_to_rels:
        raise WeChatKeysUnavailable("没有可校验的微信数据库，无法扫描密钥。")

    with KEY_SCAN_LOCK:
        pids = find_weixin_pids()
        if not pids:
            raise WeChatKeysUnavailable("没有找到正在运行的 Weixin.exe。请先登录 PC 微信再刷新。")

        remaining = set(salt_to_rels)
        found: Dict[str, str] = {}
        t0 = time.time()
        opened_any = False
        permission_denied = False
        logger(f"[本地库] 扫描 {len(pids)} 个微信进程，目标 {len(remaining)} 个数据库密钥…")
        for pid, mem_kb in pids:
            handle = _kernel32().OpenProcess(_PROCESS_VM_READ | _PROCESS_QUERY_INFORMATION, False, pid)
            if not handle:
                permission_denied = True
                logger(f"[本地库] 无法打开微信进程 PID={pid}（可能权限不足），跳过")
                continue
            opened_any = True
            try:
                scanned = 0
                regions = 0
                for base, size in _iter_regions(handle):
                    regions += 1
                    offset = 0
                    chunk = 8 * 1024 * 1024
                    while offset < size:
                        size_now = min(chunk + 256, size - offset)
                        data = _read_mem(handle, base + offset, size_now)
                        if not data:
                            break
                        scanned += len(data)
                        _scan_memory_for_keys(
                            data, page1_by_salt, remaining, found, logger,
                            f"PID={pid}",
                        )
                        if not remaining:
                            break
                        if len(data) < size_now:
                            break
                        offset += chunk
                    if not remaining:
                        break
                    if regions % 300 == 0:
                        logger(
                            f"[本地库] 扫描 PID={pid} {scanned / 1024 / 1024:.0f}MB，"
                            f"已用 {time.time() - t0:.0f}s，剩余 {len(remaining)} 个密钥"
                        )
                if not remaining:
                    break
            finally:
                _kernel32().CloseHandle(ctypes.c_void_p(handle))

        if not found:
            if permission_denied and not opened_any:
                raise WeChatKeysUnavailable("读取微信进程内存被拒绝，请用管理员身份运行本程序后再刷新。")
            raise WeChatKeysUnavailable(
                "没有在微信进程内存里找到数据库密钥。请确认微信已登录、程序有管理员权限；"
                "如果当前是微信 4.2 及以上，内存取钥格式可能已变化，可先使用已有的 all_keys.json 密钥缓存，"
                "或切回 4.1.9 后再取钥。"
            )

        result: Dict[str, str] = {}
        for salt, key_hex in found.items():
            for rel in salt_to_rels.get(salt, []):
                result[rel] = key_hex
        logger(f"[本地库] 取钥完成：{len(result)} 个数据库，用时 {time.time() - t0:.1f}s")
        return result


def shared_keys_paths() -> List[Path]:
    """全机共享的密钥缓存位置；用于不同程序目录之间复用同一份可用 Key。"""
    paths: List[Path] = []
    for env_name in ("LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(env_name)
        if not base:
            continue
        path = Path(base) / "WeChatAuto4" / "wechat_data" / "all_keys.json"
        if path not in paths:
            paths.append(path)
    return paths


def sync_shared_keys(
    keys: Dict[str, str],
    db_dir: Path,
    keys_file: Optional[Path] = None,
    log: Optional[Callable[[str], None]] = None,
) -> None:
    """把已验证的密钥合并到全机共享缓存，供其他程序目录/新版本直接复用。"""
    if not keys:
        return
    logger = _make_log(log)
    primary = None
    if keys_file is not None:
        try:
            primary = Path(keys_file).resolve()
        except OSError:
            primary = None
    for path in shared_keys_paths():
        try:
            if primary is not None and path.resolve() == primary:
                continue
            existing = read_keys_file(path)
            merged = dict(existing)
            merged.update(keys)
            if merged == existing:
                continue
            write_keys_file(path, merged, db_dir, logger)
        except Exception:
            continue


def ensure_keys(
    db_dir: Path,
    keys_file: Path,
    log: Optional[Callable[[str], None]] = None,
    include_media: bool = False,
    allow_scan: bool = True,
    only_rels: Optional[Sequence[str]] = None,
) -> Tuple[Dict[str, str], List[str]]:
    """读取并校验密钥缓存；缺失时扫微信内存。返回 (可用密钥, 缺失库)。"""
    logger = _make_log(log)
    db_dir = Path(db_dir)
    rels = [normalize_rel(r) for r in (only_rels if only_rels is not None else relevant_db_files(db_dir, include_media))]
    rels = [rel for rel in rels if (db_dir / rel).is_file()]
    keys = read_keys_file(keys_file)
    fallback_keys: Dict[str, str] = {}
    try:
        primary_resolved = Path(keys_file).resolve()
    except OSError:
        primary_resolved = None
    for fallback in shared_keys_paths():
        try:
            if primary_resolved is not None and fallback.resolve() == primary_resolved:
                continue
        except OSError:
            pass
        for rel, key_hex in read_keys_file(fallback).items():
            if rel not in keys:
                keys[rel] = key_hex
                fallback_keys[rel] = key_hex
    valid: Dict[str, str] = {}
    page1_by_rel: Dict[str, bytes] = {}
    missing: List[str] = []
    for rel in rels:
        page1 = read_page1(db_dir / rel)
        if not page1:
            continue
        page1_by_rel[rel] = page1
        key_hex = keys.get(rel)
        if key_hex:
            try:
                if verify_enc_key(bytes.fromhex(key_hex), page1):
                    valid[rel] = key_hex
                    continue
            except ValueError:
                pass
        missing.append(rel)

    fallback_used = [rel for rel in valid if rel in fallback_keys]
    if fallback_used:
        logger(f"[本地库] 从共享密钥缓存复用 {len(fallback_used)} 个数据库密钥")
        write_keys_file(keys_file, keys, db_dir, logger)
    if valid:
        sync_shared_keys(valid, db_dir, keys_file, logger)

    if missing and allow_scan:
        try:
            found = scan_memory_keys(db_dir, missing, page1_by_rel, logger)
        except WeChatKeysUnavailable as exc:
            if valid:
                logger(f"[本地库] 部分数据库缺少密钥（{len(missing)} 个）：{exc}")
                return valid, missing
            raise
        if found:
            keys.update(found)
            valid.update(found)
            write_keys_file(keys_file, keys, db_dir, logger)
            missing = [rel for rel in rels if rel not in valid]
    elif missing:
        logger(f"[本地库] {len(missing)} 个数据库缺少密钥，已跳过扫描")
    return valid, missing


# ---------------------------------------------------------------------------
# SQLCipher 读取 / 解密导出
# ---------------------------------------------------------------------------

def _require_sqlcipher() -> None:
    if sqlcipher3 is None:
        raise WeChatDBError("缺少 sqlcipher3 依赖，无法读取微信加密数据库。请安装 requirements / 重新安装本程序。")


def open_encrypted(db_path: Path, key_hex: str):
    """以只读 SQLCipher 连接打开加密库（会看到 WAL 里的最新提交）。"""
    _require_sqlcipher()
    if not key_hex:
        raise WeChatDBError(f"数据库缺少密钥：{db_path}")
    uri = Path(db_path).as_uri() + "?mode=ro"
    con = sqlcipher3.connect(uri, uri=True)
    try:
        con.execute(f"PRAGMA key = \"x'{key_hex}'\";")
        con.execute("PRAGMA cipher_compatibility = 4;")
        con.execute("PRAGMA cipher_page_size = 4096;")
        con.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA512;")
        con.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512;")
        con.execute("PRAGMA busy_timeout = 3000;")
        con.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except Exception:
        con.close()
        raise
    return con


def decrypt_database(src: Path, key_hex: str, out: Path, log: Optional[Callable[[str], None]] = None) -> None:
    """把 SQLCipher 4 加密库导出成标准明文 SQLite。"""
    logger = _make_log(log)
    _require_sqlcipher()
    src = Path(src)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm", "-journal"):
        target = Path(str(out) + suffix)
        try:
            if target.exists():
                target.unlink()
        except OSError:
            pass
    last: Optional[Exception] = None
    for attempt in range(2):
        con = None
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                Path(str(out) + suffix).unlink(missing_ok=True)
            except OSError:
                pass
        try:
            con = sqlcipher3.connect(src.as_uri() + "?mode=ro", uri=True)
            con.execute(f"PRAGMA key = \"x'{key_hex}'\";")
            con.execute("PRAGMA cipher_compatibility = 4;")
            con.execute("PRAGMA cipher_page_size = 4096;")
            con.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA512;")
            con.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512;")
            con.execute("PRAGMA busy_timeout = 5000;")
            target = out.as_posix().replace("'", "''")
            con.execute(f"ATTACH DATABASE '{target}' AS plaintext KEY ''")
            con.execute("SELECT sqlcipher_export('plaintext')")
            con.execute("DETACH DATABASE plaintext")
            con.close()
            con = None
            check = sqlite3.connect(str(out))
            try:
                result = check.execute("PRAGMA quick_check").fetchone()
                if result and str(result[0]).lower() != "ok":
                    raise WeChatDBError(f"明文库校验失败：{result[0]}")
            finally:
                check.close()
            return
        except Exception as exc:
            last = exc
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
            if attempt == 0:
                time.sleep(0.3)
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            Path(str(out) + suffix).unlink(missing_ok=True)
        except OSError:
            pass
    raise WeChatDBError(f"解密失败 {src.name}：{last}")


def decode_message_text(raw: Any, compress: Any, *, is_group: bool = False,
                         sender_wxid: str = "") -> str:
    """解出消息正文；群聊去掉 'wxid:\\n' 前缀。"""
    text = ""
    if isinstance(compress, str) and compress.strip():
        text = compress
    elif isinstance(compress, (bytes, bytearray)) and compress:
        text = _decode_blob(bytes(compress))
    elif isinstance(raw, (bytes, bytearray)):
        text = _decode_blob(bytes(raw))
    elif isinstance(raw, str):
        text = raw
    if not isinstance(text, str):
        text = str(text or "")
    if is_group:
        prefix = _extract_group_prefix(text, sender_wxid)
        if prefix:
            text = text[len(prefix):]
    return text.strip()


def _decode_blob(data: bytes) -> str:
    if zstd is not None and data[:4] == b"\x28\xb5\x2f\xfd":
        try:
            return zstd.ZstdDecompressor().decompress(data).decode("utf-8", "replace")
        except Exception:
            try:
                reader = zstd.ZstdDecompressor().stream_reader(data)
                with reader:
                    return reader.read().decode("utf-8", "replace")
            except Exception:
                pass
    try:
        return data.decode("utf-8", "replace")
    except Exception:
        return ""


def _extract_group_prefix(text: str, sender_wxid: str = "") -> str:
    if sender_wxid:
        # 已知发送者时只认这一条前缀，避免把「标题:\n内容」这种正常文本误删。
        prefix = sender_wxid + ":\n"
        return prefix if text.startswith(prefix) else ""
    match = re.match(r"^([A-Za-z0-9_@.\-]{3,80}):\n", text)
    if match:
        return match.group(0)
    return ""


def message_type(local_type: Any) -> str:
    try:
        base = int(local_type or 0) % (1 << 32)
    except (TypeError, ValueError):
        return "unknown"
    return MSG_TYPE_MAP.get(base, "unknown")


def base_message_type(local_type: Any) -> int:
    try:
        return int(local_type or 0) % (1 << 32)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# 联系人 / 会话元数据
# ---------------------------------------------------------------------------

def load_contacts(conn) -> Dict[str, Dict[str, Any]]:
    meta: Dict[str, Dict[str, Any]] = {}
    try:
        rows = conn.execute(
            "SELECT id, username, local_type, alias, remark, nick_name, delete_flag, "
            "big_head_url, small_head_url FROM contact"
        ).fetchall()
    except Exception:
        return meta
    for row in rows:
        try:
            cid, username, local_type, alias, remark, nick, deleted, big, small = row
        except (TypeError, ValueError):
            continue
        username = str(username or "").strip()
        if not username:
            continue
        nick = str(nick or "").strip()
        remark = str(remark or "").strip()
        meta[username] = {
            "id": cid,
            "username": username,
            "local_type": int(local_type or 0),
            "alias": str(alias or "").strip(),
            "remark": remark,
            "nick": nick,
            "display": remark or nick or username,
            "deleted": bool(deleted),
            "big_head_url": str(big or "").strip(),
            "small_head_url": str(small or "").strip(),
        }
    return meta


def load_session_titles(conn) -> Dict[str, str]:
    titles: Dict[str, str] = {}
    try:
        rows = conn.execute("SELECT username, session_title FROM SessionNoContactInfoTable").fetchall()
    except Exception:
        return titles
    for username, title in rows:
        if username and title:
            titles[str(username)] = str(title).strip()
    return titles


def load_group_remarks(conn) -> Dict[str, Dict[str, str]]:
    """读取每个群里成员使用的群昵称：{群username: {成员wxid: 群昵称}}。

    WeChat 4 把群昵称放在 contact_fts.db 的 chatroom_member_fts_v3 里，
    room_id/member_id 指向该库 name2id 的 rowid，并不在 contact.db 的 contact 表里。
    """
    result: Dict[str, Dict[str, str]] = {}
    try:
        id2name = {
            int(rowid): str(name or "").strip()
            for rowid, name in conn.execute("SELECT rowid, username FROM name2id")
        }
    except Exception:
        return result
    try:
        rows = conn.execute(
            "SELECT a_group_remark, room_id, member_id FROM chatroom_member_fts_v3"
        ).fetchall()
    except Exception:
        return result
    for remark, room_id, member_id in rows:
        remark = str(remark or "").strip()
        if not remark:
            continue
        try:
            room = id2name.get(int(room_id or 0), "")
            member = id2name.get(int(member_id or 0), "")
        except (TypeError, ValueError):
            continue
        if not room or not member:
            continue
        result.setdefault(room, {})[member] = remark
    return result


def display_names(username: str, meta: Dict[str, Dict[str, Any]], titles: Optional[Dict[str, str]] = None) -> List[str]:
    item = meta.get(username) or {}
    names = [
        item.get("remark") or "", item.get("nick") or "",
        (titles or {}).get(username) or "", username,
    ]
    out: List[str] = []
    for name in names:
        name = str(name or "").strip()
        if name and name not in out:
            out.append(name)
    return out


def is_exportable_user(username: str) -> bool:
    u = (username or "").strip()
    if not u or u in SYSTEM_USERNAMES:
        return False
    if u.startswith(("gh_", "fake_")) or "@openim" in u:
        return False
    return True


def resolve_conversations(names: Sequence[str], meta: Dict[str, Dict[str, Any]],
                          titles: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """把界面里选的群名/私聊名解析为 username。返回 {选择名: username}。"""
    resolved: Dict[str, str] = {}
    all_usernames = set(meta) | set((titles or {}).keys())
    for raw in names or []:
        wanted = str(raw or "").strip()
        if not wanted:
            continue
        if wanted in meta or wanted in (titles or {}) or wanted.startswith(("wxid_", "gh_")):
            if wanted.startswith("wxid_") or wanted.startswith("gh_") or wanted in meta or wanted in (titles or {}):
                resolved[wanted] = wanted
                continue
        exact: List[str] = []
        partial: List[str] = []
        for username in all_usernames:
            candidates = display_names(username, meta, titles)
            if wanted in candidates:
                exact.append(username)
                continue
            if any(wanted in name or name in wanted for name in candidates):
                partial.append(username)
        match = exact[0] if exact else (partial[0] if partial else "")
        if match:
            resolved[wanted] = match
    return resolved


# ---------------------------------------------------------------------------
# 导出 JSON
# ---------------------------------------------------------------------------

def _friend_rows(connections: Dict[str, Any], self_wxid: str) -> List[Dict[str, Any]]:
    conn = connections.get("contact")
    if conn is None:
        return []
    meta = load_contacts(conn)
    out: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for username, item in meta.items():
        if username in seen or username == self_wxid:
            continue
        if item.get("deleted"):
            continue
        is_group = "@chatroom" in username
        if is_group:
            if not is_exportable_user(username):
                continue
        else:
            if item.get("local_type") != 1 or not is_exportable_user(username):
                continue
        seen.add(username)
        out.append({
            "wxId": username,
            "wxAlias": item.get("alias") or None,
            "nickname": item.get("nick") or username,
            "remarkName": item.get("remark") or None,
            "phoneNorm": None,
            "avatarUrl": item.get("big_head_url") or item.get("small_head_url") or None,
            "friendStatus": "passed",
            "addChannel": "pc_sync",
            "isGroup": is_group,
        })
    return out


def _open_plain(path: Path):
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _connect_decrypted(dec_root: Path, rel: str):
    path = dec_root / rel
    if not path.is_file():
        return None
    conn = sqlite3.connect(str(path))
    return conn


def _collect_export_targets(connections: Dict[str, Any], shard_conns: List[Any],
                            meta: Dict[str, Dict[str, Any]], titles: Dict[str, str],
                            watched: Sequence[str], watched_only: bool,
                            self_wxid: str) -> Set[str]:
    if watched_only:
        resolved = resolve_conversations(watched, meta, titles)
        return set(resolved.values())
    targets: Set[str] = set()
    for username in meta:
        if username == self_wxid:
            continue
        if is_exportable_user(username):
            targets.add(username)
    for username in titles:
        if username != self_wxid and is_exportable_user(username):
            targets.add(username)
    for conn in shard_conns:
        try:
            for (username,) in conn.execute("SELECT user_name FROM Name2Id").fetchall():
                username = str(username or "").strip()
                if username and username != self_wxid and is_exportable_user(username):
                    targets.add(username)
        except Exception:
            continue
    return targets


def export_messages_from_decrypted(
    dec_root: Path,
    self_wxid: str,
    watched: Sequence[str] = (),
    watched_only: bool = False,
    max_messages: int = 0,
    log: Optional[Callable[[str], None]] = None,
) -> List[Dict[str, Any]]:
    logger = _make_log(log)
    connections: Dict[str, Any] = {}
    try:
        contact_conn = _connect_decrypted(dec_root, "contact/contact.db")
        session_conn = _connect_decrypted(dec_root, "session/session.db")
        connections["contact"] = contact_conn
        connections["session"] = session_conn
        meta = load_contacts(contact_conn) if contact_conn is not None else {}
        titles = load_session_titles(session_conn) if session_conn is not None else {}

        shard_paths: List[Tuple[int, Path]] = []
        msg_dir = dec_root / "message"
        if msg_dir.is_dir():
            for path in msg_dir.glob("message_*.db"):
                tail = path.stem[len("message_"):]
                if tail.isdigit():
                    shard_paths.append((int(tail), path))
        shard_paths.sort()
        shard_conns: List[Tuple[int, Path, Any]] = []
        for index, path in shard_paths:
            try:
                shard_conns.append((index, path, sqlite3.connect(str(path))))
            except Exception as exc:
                logger(f"[本地库] 打开明文消息库失败 {path.name}：{exc}")

        targets = _collect_export_targets(
            connections, [conn for _, _, conn in shard_conns], meta, titles,
            watched, watched_only, self_wxid,
        )
        if watched_only:
            logger(f"[本地库] 导出选中会话消息：{len(targets)} 个会话")
        else:
            logger(f"[本地库] 导出全部会话消息：{len(targets)} 个会话")

        messages: List[Dict[str, Any]] = []
        seen_ids: Set[str] = set()
        for shard_idx, path, conn in shard_conns:
            try:
                id2name = {
                    int(rowid): str(name or "")
                    for rowid, name in conn.execute("SELECT rowid, user_name FROM Name2Id")
                }
            except Exception:
                id2name = {}
            for username in sorted(targets):
                table = message_table(username)
                try:
                    exists = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                    ).fetchone()
                except Exception:
                    continue
                if not exists:
                    continue
                meta_item = meta.get(username) or {}
                title = (
                    meta_item.get("display")
                    or titles.get(username)
                    or meta_item.get("nick")
                    or username
                )
                is_group = "@chatroom" in username
                try:
                    sql = (
                        f'SELECT local_id, server_id, local_type, create_time, real_sender_id, '
                        f'message_content, compress_content FROM "{table}" ORDER BY local_id ASC'
                    )
                    rows = conn.execute(sql).fetchall()
                except Exception as exc:
                    logger(f"[本地库] 读取 {path.name} {table} 失败：{exc}")
                    continue
                for local_id, server_id, local_type, create_time, real_sender_id, content, compress in rows:
                    try:
                        rid = int(real_sender_id or 0)
                    except (TypeError, ValueError):
                        rid = 0
                    sender_wxid = id2name.get(rid, "") if rid else ""
                    raw_text = decode_message_text(
                        content, compress, is_group=is_group, sender_wxid=sender_wxid
                    )
                    direction = "out" if sender_wxid and sender_wxid == self_wxid else "in"
                    sender_meta = meta.get(sender_wxid) or {}
                    sender_nick = (
                        sender_meta.get("display")
                        or (meta.get(self_wxid) or {}).get("display")
                        or sender_wxid
                        or None
                    )
                    if direction == "out":
                        sender_nick = (meta.get(self_wxid) or {}).get("display") or "我"
                    body = raw_text[:8000]
                    fingerprint = "0" if not body else hashlib.md5(body.encode("utf-8")).hexdigest()[:8]
                    local_msg_id = f"{username}:{int(create_time or 0)}:{fingerprint}"
                    if local_msg_id in seen_ids:
                        continue
                    seen_ids.add(local_msg_id)
                    item = {
                        "sessionKey": username,
                        "localMsgId": local_msg_id,
                        "title": title,
                        "direction": direction,
                        "msgType": message_type(local_type),
                        "content": body,
                        "msgTime": datetime.fromtimestamp(int(create_time or 0)).strftime("%Y-%m-%dT%H:%M:%S")
                        if create_time else None,
                        "_createTime": int(create_time or 0),
                        "_localId": int(local_id or 0),
                    }
                    if sender_wxid:
                        item["senderWxId"] = sender_wxid
                    if sender_nick:
                        item["senderNick"] = sender_nick
                    messages.append(item)
                if max_messages and len(messages) > max_messages * 2:
                    messages.sort(key=lambda m: (int(m.get("_createTime") or 0), int(m.get("_localId") or 0)))
                    messages = messages[-max_messages:]
                    seen_ids = {m["localMsgId"] for m in messages}
        messages.sort(key=lambda m: (int(m.get("_createTime") or 0), int(m.get("_localId") or 0)))
        if max_messages and len(messages) > max_messages:
            messages = messages[-max_messages:]
        for item in messages:
            item.pop("_createTime", None)
            item.pop("_localId", None)
        logger(f"[本地库] 消息导出完成：{len(messages)} 条")
        return messages
    finally:
        for conn in connections.values():
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
        for entry in (shard_conns if 'shard_conns' in locals() else []):
            try:
                entry[2].close()
            except Exception:
                pass


def export_friends_from_decrypted(dec_root: Path, self_wxid: str,
                                  log: Optional[Callable[[str], None]] = None) -> List[Dict[str, Any]]:
    logger = _make_log(log)
    contact_conn = _connect_decrypted(dec_root, "contact/contact.db")
    if contact_conn is None:
        logger("[本地库] 没有解密的 contact.db，跳过好友导出")
        return []
    try:
        return _friend_rows({"contact": contact_conn}, self_wxid)
    finally:
        contact_conn.close()


# ---------------------------------------------------------------------------
# 刷新：取钥 -> 解密 -> 导出
# ---------------------------------------------------------------------------

def refresh_wechat_data(
    *,
    data_dir: Optional[Path] = None,
    db_dir: str = "",
    data_root: str = "",
    wxid: str = "",
    watched: Sequence[str] = (),
    export_scope: str = "all",
    max_messages: int = 0,
    include_media: bool = True,
    log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """刷新本机微信数据：取钥、解密到 decrypted/、导出 friends/messages。"""
    logger = _make_log(log)
    t0 = time.time()
    data_dir = Path(data_dir) if data_dir else (Path.cwd() / "wechat_data")
    data_dir.mkdir(parents=True, exist_ok=True)
    db_dir_path, resolved_db_dir = resolve_db_dir(data_root, wxid, db_dir, logger)
    logger(f"[本地库] 微信数据库：{resolved_db_dir}")
    account_dir = resolved_db_dir.parent
    folder_wxid = guess_wxid(account_dir)
    configured_wxid = (wxid or "").strip()
    if configured_wxid in ("—", "-", "未连接") or not configured_wxid.startswith("wxid_"):
        configured_wxid = ""
    self_wxid = folder_wxid or configured_wxid
    if folder_wxid and configured_wxid and folder_wxid != configured_wxid:
        logger(f"[本地库] 控件返回账号 {configured_wxid} 与数据库目录 {folder_wxid} 不一致，以数据库目录为准")
    logger(f"[本地库] 当前账号 wxid={self_wxid or '未知'}")

    keys_file = data_dir / "all_keys.json"
    dec_root = data_dir / "decrypted"
    export_dir = data_dir / "export"
    dec_root.mkdir(parents=True, exist_ok=True)
    export_dir.mkdir(parents=True, exist_ok=True)

    keys, missing = ensure_keys(
        resolved_db_dir, keys_file, logger, include_media=include_media, allow_scan=True
    )
    rels = relevant_db_files(resolved_db_dir, include_media=include_media)
    core_ok = any(rel.startswith("contact/") for rel in keys) and any(
        rel.startswith("message/message_") for rel in keys
    )
    if not core_ok:
        raise WeChatKeysUnavailable(
            "没有取到 contact/message 数据库密钥。请先登录 PC 微信，并用管理员身份运行后重试。"
        )
    logger(f"[本地库] 密钥就绪：{len(keys)}/{len(rels)} 个数据库")

    decrypted: List[str] = []
    failed: List[Dict[str, str]] = []
    for rel in rels:
        key_hex = keys.get(rel)
        if not key_hex:
            failed.append({"rel": rel, "reason": "缺少密钥"})
            continue
        try:
            decrypt_database(resolved_db_dir / rel, key_hex, dec_root / rel, logger)
            decrypted.append(rel)
        except Exception as exc:
            failed.append({"rel": rel, "reason": str(exc)})
            logger(f"[本地库] 解密失败 {rel}：{exc}")
    logger(f"[本地库] 解密完成：成功 {len(decrypted)} 个，失败 {len(failed)} 个")
    if not decrypted:
        raise WeChatDBError("没有成功解密任何数据库，无法导出。")

    friends = export_friends_from_decrypted(dec_root, self_wxid, logger)
    (export_dir / "friends.json").write_text(
        json.dumps(friends, ensure_ascii=False), encoding="utf-8"
    )
    logger(f"[本地库] friends.json：{len(friends)} 条")

    watched_only = str(export_scope or "").lower() == "watched"
    messages = export_messages_from_decrypted(
        dec_root, self_wxid, watched=watched, watched_only=watched_only,
        max_messages=int(max_messages or 0), log=logger,
    )
    (export_dir / "messages.json").write_text(
        json.dumps(messages, ensure_ascii=False), encoding="utf-8"
    )
    logger(f"[本地库] messages.json：{len(messages)} 条")

    elapsed = time.time() - t0
    logger(
        f"[本地库] 刷新完成：{len(decrypted)} 个库，好友 {len(friends)}，消息 {len(messages)}，"
        f"用时 {elapsed:.1f}s -> {data_dir}"
    )
    return {
        "db_dir": str(resolved_db_dir),
        "data_root": str(db_dir_path),
        "account_dir": str(account_dir),
        "self_wxid": self_wxid,
        "data_dir": str(data_dir),
        "export_dir": str(export_dir),
        "decrypted": decrypted,
        "failed": failed,
        "keys": len(keys),
        "missing_keys": missing,
        "friends": len(friends),
        "messages": len(messages),
        "elapsed": elapsed,
    }


# ---------------------------------------------------------------------------
# 增量监听
# ---------------------------------------------------------------------------

class DBMessagePoller:
    """只读轮询微信加密消息库，增量产出 pywxauto DB 事件形状的 dict。"""

    def __init__(
        self,
        db_dir: Path,
        keys_file: Path,
        watched: Sequence[str],
        self_wxid: str = "",
        cutoff_time: float = 0.0,
        poll_ms: int = 100,
        skip_existing: bool = True,
        keys: Optional[Dict[str, str]] = None,
        log: Optional[Callable[[str], None]] = None,
        on_message: Optional[Callable[[Dict[str, Any]], None]] = None,
        contacts: Optional[Dict[str, Dict[str, Any]]] = None,
        titles: Optional[Dict[str, str]] = None,
        self_nick: Optional[str] = None,
        group_remarks: Optional[Dict[str, Dict[str, str]]] = None,
    ):
        self.db_dir = Path(db_dir).resolve()
        self.keys_file = Path(keys_file).resolve()
        self.watched = list(watched or [])
        self.self_wxid = str(self_wxid or "")
        self.cutoff_time = float(cutoff_time or time.time())
        self.skip_existing = bool(skip_existing)
        self._prepared = False
        self.poll_interval = max(0.02, float(poll_ms or 100) / 1000.0)
        self.keys: Dict[str, str] = dict(keys or {})
        self.log = _make_log(log)
        self.on_message = on_message
        self.contacts: Dict[str, Dict[str, Any]] = {}
        self.titles: Dict[str, str] = {}
        self._preloaded_contacts = contacts
        self._preloaded_titles = titles
        self._preloaded_self_nick = self_nick
        self.group_remarks: Dict[str, Dict[str, str]] = dict(group_remarks or {})
        self.targets: Set[str] = set()
        self.shards: Dict[str, Dict[str, Any]] = {}
        self.states: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._last_scan = 0.0
        self._last_discover = 0.0
        self._self_nick = ""

    # -- 初始化 ---------------------------------------------------------
    def _open(self, rel: str):
        key_hex = self.keys.get(rel)
        if not key_hex:
            raise WeChatDBError(f"缺少密钥：{rel}")
        return open_encrypted(self.db_dir / rel, key_hex)

    def _refresh_metadata(self) -> None:
        if self._preloaded_contacts is not None:
            # 复用「连接微信数据库」时读好的联系人和会话标题，不再重新打开 contact/session。
            self.contacts = self._preloaded_contacts
            self.titles = dict(self._preloaded_titles or {})
            if not self.self_wxid or self.self_wxid not in self.contacts:
                guessed = guess_wxid(self.db_dir.parent)
                if guessed:
                    self.self_wxid = guessed
            self._self_nick = (
                self._preloaded_self_nick
                or (self.contacts.get(self.self_wxid) or {}).get("display")
                or self.self_wxid
            )
            return
        contact_conn = self._open("contact/contact.db")
        try:
            self.contacts = load_contacts(contact_conn)
        finally:
            contact_conn.close()
        try:
            session_conn = self._open("session/session.db")
            try:
                self.titles = load_session_titles(session_conn)
            finally:
                session_conn.close()
        except Exception:
            self.titles = {}
        try:
            if "contact/contact_fts.db" in self.keys:
                fts_conn = self._open("contact/contact_fts.db")
                try:
                    self.group_remarks = load_group_remarks(fts_conn)
                finally:
                    fts_conn.close()
        except Exception as exc:
            self.log(f"[本地库] 群昵称读取失败，目标用户先按联系人昵称匹配：{exc}")
        if not self.self_wxid or self.self_wxid not in self.contacts:
            guessed = guess_wxid(self.db_dir.parent)
            if guessed:
                self.self_wxid = guessed
        self._self_nick = (
            (self.contacts.get(self.self_wxid) or {}).get("display")
            or self.self_wxid
        )

    def _open_shard(self, rel: str) -> Optional[Dict[str, Any]]:
        if rel in self.shards:
            return self.shards[rel]
        if rel not in self.keys:
            self._try_key_for(rel)
        if rel not in self.keys:
            return None
        conn = self._open(rel)
        id2name: Dict[int, str] = {}
        try:
            id2name = {
                int(rowid): str(name or "")
                for rowid, name in conn.execute("SELECT rowid, user_name FROM Name2Id")
            }
        except Exception:
            pass
        info = {"conn": conn, "rel": rel, "id2name": id2name, "tables": set()}
        self.shards[rel] = info
        return info

    def _try_key_for(self, rel: str) -> None:
        now = time.time()
        if now - self._last_scan < 20:
            return
        self._last_scan = now
        try:
            valid, _ = ensure_keys(
                self.db_dir, self.keys_file, self.log, include_media=False,
                allow_scan=True, only_rels=[rel],
            )
            self.keys.update(valid)
        except Exception as exc:
            self.log(f"[本地库] 新消息库 {rel} 取钥失败：{exc}")

    def _discover_tables(self) -> None:
        initial_discovery = self.skip_existing and not self._prepared
        for rel, info in list(self.shards.items()):
            conn = info["conn"]
            for username in self.targets:
                table = message_table(username)
                key = (rel, username)
                if key in self.states:
                    continue
                try:
                    exists = conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                    ).fetchone()
                except Exception:
                    exists = None
                if not exists:
                    continue
                try:
                    if initial_discovery:
                        # 开始监控那一刻已有的消息全部跳过，不能用 create_time 近似：
                        # 停止期间刚发来的消息也属于旧消息，绝不能在重新开始后补发。
                        cursor = conn.execute(
                            f'SELECT COALESCE(MAX(local_id), 0) FROM "{table}"'
                        ).fetchone()[0]
                        start_label = "当前最新消息之后（不补发停止期间消息）"
                    else:
                        cursor = conn.execute(
                            f'SELECT COALESCE(MAX(local_id), 0) FROM "{table}" WHERE create_time < ?',
                            (self.cutoff_time,),
                        ).fetchone()[0]
                        start_label = (
                            f"{datetime.fromtimestamp(self.cutoff_time).strftime('%H:%M:%S')} 之后"
                        )
                except Exception:
                    cursor = 0
                    start_label = "当前位置（已有消息可能被重新读取）"
                self.states[key] = {
                    "cursor": int(cursor or 0),
                    "table": table,
                    "username": username,
                    "shard": rel,
                }
                self.log(
                    f"[本地库] 开始监听会话 {self._title(username)}（{rel}，从 {start_label}）"
                )

    def _title(self, username: str) -> str:
        meta = self.contacts.get(username) or {}
        return meta.get("display") or self.titles.get(username) or username

    def _targets(self) -> None:
        resolved = resolve_conversations(self.watched, self.contacts, self.titles)
        self.targets = set(resolved.values())
        if not self.targets:
            raise WeChatDBError(f"没有找到监听的会话：{self.watched}")
        for name, username in resolved.items():
            self.log(f"[本地库] 监听「{name}」-> {username}")

    def _scan_shards(self) -> None:
        msg_dir = self.db_dir / "message"
        if not msg_dir.is_dir():
            return
        for path in sorted(msg_dir.glob("message_*.db")):
            tail = path.stem[len("message_"):]
            if not tail.isdigit():
                continue
            rel = f"message/{path.name}"
            try:
                self._open_shard(rel)
            except Exception as exc:
                self.log(f"[本地库] 打开消息库 {rel} 失败：{exc}")

    def _prepare(self) -> None:
        self._refresh_metadata()
        self._targets()
        self._scan_shards()
        self._discover_tables()
        self._prepared = True
        if not self.states:
            raise WeChatDBError(
                "监听会话在消息库里还没有 Msg_ 表。请先让群里产生一条消息，或刷新页面。"
            )
        self.log(
            f"[本地库] 数据库监听已就绪：{len(self.states)} 张会话表，"
            f"{len(self.shards)} 个消息库，轮询 {int(self.poll_interval * 1000)}ms"
        )

    # -- 事件构造 -------------------------------------------------------
    def _build_event(self, shard: Dict[str, Any], state: Dict[str, Any], row: tuple) -> Optional[Dict[str, Any]]:
        local_id, server_id, local_type, create_time, real_sender_id, content, compress = row
        if base_message_type(local_type) != 1:
            return None
        username = state["username"]
        is_group = "@chatroom" in username
        try:
            rid = int(real_sender_id or 0)
        except (TypeError, ValueError):
            rid = 0
        id2name = shard["id2name"]
        sender_wxid = id2name.get(rid, "") if rid else ""
        if not sender_wxid:
            # 群消息正文里有时能用前缀反推出 wxid
            raw = content if isinstance(content, str) else ""
            match = re.match(r"^([A-Za-z0-9_@.\-]{3,80}):\n", raw)
            if match:
                sender_wxid = match.group(1)
        text = decode_message_text(
            content, compress, is_group=is_group, sender_wxid=sender_wxid
        )
        if not text:
            return None
        title = self._title(username)
        group_remark = (
            (self.group_remarks.get(username) or {}).get(sender_wxid, "")
            if is_group and sender_wxid else ""
        )
        is_self = bool(sender_wxid and sender_wxid == self.self_wxid)
        if is_self:
            sender = self._self_nick or sender_wxid
        else:
            sender = (
                (self.contacts.get(sender_wxid) or {}).get("display")
                or sender_wxid
                or title
            )
        fallback_id = f"db:{shard['rel']}:{state['table']}:{local_id}"
        try:
            msg_id: Any = int(server_id) if server_id else fallback_id
        except (TypeError, ValueError):
            msg_id = fallback_id
        try:
            created_at = int(create_time or 0)
        except (TypeError, ValueError):
            created_at = 0
        return {
            "id": msg_id,
            "msg_id": msg_id,
            "type": "text",
            "is_sender": is_self,
            "msg": text,
            "source": "",
            "at_user_list": [],
            "from_wxid": sender_wxid,
            "sender": sender,
            "group_remark": group_remark,
            "to_wxid": self.self_wxid if not is_self else username,
            "receiver": title,
            "room_wxid": username,
            "room_nickname": title,
            "room_name": title,
            "create_time": created_at,
            "database": shard["rel"],
            "table": state["table"],
        }

    # -- 轮询 -----------------------------------------------------------
    def _poll_once(self) -> None:
        for (rel, username), state in list(self.states.items()):
            info = self.shards.get(rel)
            if not info:
                continue
            conn = info["conn"]
            table = state["table"]
            cursor = state["cursor"]
            try:
                rows = conn.execute(
                    f'SELECT local_id, server_id, local_type, create_time, real_sender_id, '
                    f'message_content, compress_content FROM "{table}" '
                    f'WHERE local_id > ? ORDER BY local_id ASC LIMIT 200',
                    (cursor,),
                ).fetchall()
            except Exception as exc:
                self.log(f"[本地库] 读取 {rel} {table} 出错：{exc}")
                try:
                    conn.close()
                except Exception:
                    pass
                self.shards.pop(rel, None)
                continue
            if not rows:
                continue
            for row in rows:
                state["cursor"] = int(row[0] or state["cursor"])
                try:
                    event = self._build_event(info, state, row)
                except Exception as exc:
                    self.log(f"[本地库] 解析消息出错（{state['table']} local_id={state['cursor']}）：{exc}")
                    event = None
                if event and self.on_message:
                    try:
                        self.on_message(event)
                    except Exception as exc:
                        self.log(f"[本地库] 处理消息回调出错：{exc}")
    def run(self, should_stop: Callable[[], bool]) -> None:
        try:
            self._prepare()
            while not should_stop():
                now = time.time()
                if now - self._last_scan >= 2.0:
                    self._last_scan = now
                    self._scan_shards()
                if now - self._last_discover >= 0.5:
                    self._last_discover = now
                    self._discover_tables()
                self._poll_once()
                time.sleep(self.poll_interval)
        finally:
            for info in list(self.shards.values()):
                try:
                    info["conn"].close()
                except Exception:
                    pass
            self.shards.clear()


class LocalDBConnection:
    """“连接微信数据库”之后的持久上下文。

    连接时一次性保存目录、密钥、当前账号和联系人/会话标题；开始监控只复用这些，
    不再重新定位目录、扫描内存密钥或打开 contact/session。
    """

    def __init__(
        self,
        db_dir: Path,
        keys: Dict[str, str],
        keys_file: Path,
        *,
        data_root: str = "",
        self_wxid: str = "",
        alias_hint: str = "",
        log: Optional[Callable[[str], None]] = None,
    ):
        self.db_dir = Path(db_dir).resolve()
        self.account_dir = self.db_dir.parent
        self.data_root = str(Path(data_root).resolve()) if data_root else str(self.account_dir.parent)
        self.keys_file = Path(keys_file).resolve()
        self.keys: Dict[str, str] = dict(keys or {})
        self.self_wxid = str(self_wxid or "").strip()
        self.alias_hint = str(alias_hint or "").strip()
        self.log = _make_log(log)
        self.contacts: Dict[str, Dict[str, Any]] = {}
        self.titles: Dict[str, str] = {}
        self.group_remarks: Dict[str, Dict[str, str]] = {}
        self.self_nick = ""
        self.account_alias = ""
        self.account_meta: Dict[str, Any] = {}
        self.connected_at = time.time()

    @classmethod
    def connect(
        cls,
        db_dir: Path,
        keys_file: Path,
        *,
        data_root: str = "",
        self_wxid: str = "",
        alias_hint: str = "",
        log: Optional[Callable[[str], None]] = None,
        allow_scan: bool = True,
    ):
        logger = _make_log(log)
        db_dir = Path(db_dir).resolve()
        keys_file = Path(keys_file).resolve()
        keys, missing = ensure_keys(
            db_dir, keys_file, log=logger, include_media=False, allow_scan=allow_scan
        )
        if not keys:
            raise WeChatDBError("没有可用的微信数据库密钥")
        need = [rel for rel in ("contact/contact.db", "session/session.db") if rel not in keys]
        if need:
            raise WeChatKeysUnavailable(
                "缺少 contact/session 数据库密钥：" + "、".join(need)
                + "。请确认微信已登录，并尝试自动获取 Key。"
            )
        ctx = cls(
            db_dir, keys, keys_file, data_root=data_root,
            self_wxid=self_wxid, alias_hint=alias_hint, log=logger,
        )
        ctx.load_metadata()
        ctx.connected_at = time.time()
        missing_text = f"，缺少 {len(missing)} 个消息库密钥" if missing else ""
        logger(f"[本地库] 已连接微信数据库：{ctx.self_nick or ctx.self_wxid}{missing_text}")
        return ctx

    def _open(self, rel: str):
        key_hex = self.keys.get(rel)
        if not key_hex:
            raise WeChatDBError(f"缺少密钥：{rel}")
        return open_encrypted(self.db_dir / rel, key_hex)

    def load_metadata(self) -> None:
        contact_conn = self._open("contact/contact.db")
        try:
            self.contacts = load_contacts(contact_conn)
        finally:
            contact_conn.close()
        try:
            session_conn = self._open("session/session.db")
            try:
                self.titles = load_session_titles(session_conn)
            finally:
                session_conn.close()
        except Exception:
            self.titles = {}
        try:
            if "contact/contact_fts.db" in self.keys:
                fts_conn = self._open("contact/contact_fts.db")
                try:
                    self.group_remarks = load_group_remarks(fts_conn)
                finally:
                    fts_conn.close()
        except Exception as exc:
            self.log(f"[本地库] 群昵称读取失败，目标用户先按联系人昵称匹配：{exc}")

        guessed = guess_wxid(self.account_dir)
        if (not self.self_wxid or self.self_wxid not in self.contacts) and guessed:
            self.self_wxid = guessed
        if not self.self_wxid:
            self.self_wxid = guessed
        info = self.contacts.get(self.self_wxid) or {}
        self.account_meta = dict(info)
        self.self_nick = str(info.get("display") or self.self_wxid or "")
        self.account_alias = str(info.get("alias") or self.alias_hint or "")

    def account_info(self) -> Dict[str, str]:
        return {
            "wxid": self.self_wxid,
            "nickname": self.self_nick,
            "alias": self.account_alias,
            "db_dir": str(self.db_dir),
            "data_root": self.data_root,
            "account_dir": str(self.account_dir),
            "session_db": str(self.db_dir / "session" / "session.db"),
        }

    def make_poller(
        self,
        watched: Sequence[str],
        *,
        cutoff_time: float = 0.0,
        poll_ms: int = 100,
        skip_existing: bool = True,
        log: Optional[Callable[[str], None]] = None,
        on_message: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> "DBMessagePoller":
        return DBMessagePoller(
            self.db_dir, self.keys_file, watched=watched,
            self_wxid=self.self_wxid, cutoff_time=cutoff_time, poll_ms=poll_ms,
            skip_existing=skip_existing,
            keys=self.keys, log=log, on_message=on_message,
            contacts=self.contacts, titles=self.titles, self_nick=self.self_nick,
            group_remarks=self.group_remarks,
        )


def recent_text_messages(ctx, watched: Sequence[str], per_chat: int = 300, since: float = 0.0) -> List[Dict[str, Any]]:
    """读取最近历史文本消息，用于启动时预生成常用语音回复。"""
    poller = ctx.make_poller(
        watched=watched, cutoff_time=1.0, poll_ms=100,
        log=None, on_message=None,
    )
    events: List[Dict[str, Any]] = []
    try:
        poller._prepare()
        for (rel, username), state in poller.states.items():
            shard = poller.shards.get(rel)
            if not shard:
                continue
            sql = (
                f'SELECT local_id, server_id, local_type, create_time, real_sender_id, '
                f'message_content, compress_content FROM "{state["table"]}"'
            )
            params: List[Any] = []
            if since:
                sql += " WHERE create_time >= ?"
                params.append(float(since))
            sql += " ORDER BY local_id DESC LIMIT ?"
            params.append(max(1, int(per_chat)))
            try:
                rows = shard["conn"].execute(sql, params).fetchall()
            except Exception:
                continue
            for row in reversed(rows):
                try:
                    event = poller._build_event(shard, state, row)
                except Exception:
                    event = None
                if event:
                    event["chat"] = poller._title(username)
                    events.append(event)
    except Exception:
        pass
    finally:
        for info in poller.shards.values():
            try:
                info["conn"].close()
            except Exception:
                pass
    seen = set()
    result: List[Dict[str, Any]] = []
    for event in sorted(events, key=lambda item: item.get("create_time") or 0):
        key = (
            event.get("chat"), event.get("create_time"),
            event.get("sender"), event.get("msg"),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(event)
    return result


def latest_self_voice_time(ctx, chat_name: str, since: float) -> float:
    """查指定会话在 since 之后有没有自己发出的语音，返回最新时间。"""
    poller = ctx.make_poller(
        watched=[chat_name], cutoff_time=float(since), poll_ms=100,
        log=None, on_message=None,
    )
    latest = 0.0
    try:
        poller._prepare()
        for (rel, _username), state in poller.states.items():
            shard = poller.shards.get(rel)
            if not shard:
                continue
            table = state["table"]
            try:
                id2name = {
                    int(a): str(b or "")
                    for a, b in shard["conn"].execute("SELECT rowid,user_name FROM Name2Id")
                }
            except Exception:
                continue
            self_ids = [rid for rid, name in id2name.items() if name == ctx.self_wxid]
            for rid in self_ids:
                try:
                    rows = shard["conn"].execute(
                        f'SELECT local_type, create_time FROM "{table}" '
                        f"WHERE real_sender_id=? AND create_time>=? "
                        f"ORDER BY create_time DESC LIMIT 10",
                        (rid, float(since) - 2),
                    ).fetchall()
                except Exception:
                    continue
                for local_type, create_time in rows:
                    if base_message_type(local_type) == 34 and float(create_time) > latest:
                        latest = float(create_time)
    except Exception:
        pass
    finally:
        for info in poller.shards.values():
            try:
                info["conn"].close()
            except Exception:
                pass
    return latest


def self_test() -> None:
    """不依赖微信运行时的快速自检。"""
    if message_table("abc") != "Msg_" + hashlib.md5(b"abc").hexdigest():
        raise AssertionError("消息表名规则不对")
    if base_message_type(141733920817) != 49 or base_message_type(1) != 1:
        raise AssertionError("消息类型低 32 位解析不对")
    if decode_message_text("wxid_a:\n接单", "", is_group=True, sender_wxid="wxid_a") != "接单":
        raise AssertionError("群消息前缀没有去掉")
    if decode_message_text("标题:\n内容", "", is_group=False) != "标题:\n内容":
        raise AssertionError("私聊正文被误删前缀")
    if zstd is not None:
        packed = zstd.ZstdCompressor().compress("接单".encode("utf-8"))
        if decode_message_text(packed, None) != "接单":
            raise AssertionError("zstd 正文解压失败")
    page = bytearray(os.urandom(PAGE_SIZE))
    key = os.urandom(KEY_SIZE)
    salt = bytes(page[:SALT_SIZE])
    mac_key = hashlib.pbkdf2_hmac("sha512", key, bytes(b ^ 0x3A for b in salt), 2, dklen=KEY_SIZE)
    hm = hmac_mod.new(mac_key, bytes(page[SALT_SIZE: PAGE_SIZE - RESERVE_SIZE + 16]), hashlib.sha512)
    hm.update(struct.pack("<I", 1))
    page[PAGE_SIZE - 64: PAGE_SIZE] = hm.digest()
    if not verify_enc_key(key, bytes(page)):
        raise AssertionError("密钥 HMAC 校验失败")
    if verify_enc_key(os.urandom(KEY_SIZE), bytes(page)):
        raise AssertionError("错误密钥被校验通过")
    meta = {
        "460@chatroom": {
            "username": "460@chatroom", "local_type": 2, "alias": "",
            "remark": "", "nick": "测试群", "display": "测试群", "deleted": False,
        }
    }
    if resolve_conversations(["测试群"], meta) != {"测试群": "460@chatroom"}:
        raise AssertionError("监听群名解析失败")
    me = {
        "username": "wxid_me", "local_type": 1, "alias": "", "remark": "",
        "nick": "我", "display": "我", "deleted": False,
    }
    probe = DBMessagePoller(
        Path("."), Path("all_keys.json"), ["测试群"], self_wxid="wxid_me",
        contacts={"wxid_me": me}, titles={}, self_nick="我",
    )
    probe._refresh_metadata()
    if probe._self_nick != "我" or probe.self_wxid != "wxid_me":
        raise AssertionError("预加载联系人/昵称没有复用")
    # 开始监控时初始游标必须取当前 MAX(local_id)，不能把停止期间已有消息补出来。
    con = sqlite3.connect(":memory:")
    test_table = message_table("460@chatroom")
    con.execute(f'CREATE TABLE "{test_table}" (local_id INTEGER PRIMARY KEY, create_time INTEGER)')
    con.executemany(
        f'INSERT INTO "{test_table}" (local_id, create_time) VALUES (?, ?)',
        [(1, 100), (2, 200)],
    )
    probe.targets = {"460@chatroom"}
    probe.shards = {
        "message/message_0.db": {
            "conn": con, "rel": "message/message_0.db", "id2name": {}, "tables": set(),
        }
    }
    probe.skip_existing = True
    probe._prepared = False
    probe.cutoff_time = 150
    probe._discover_tables()
    if probe.states[("message/message_0.db", "460@chatroom")]["cursor"] != 2:
        raise AssertionError("初始游标没有跳过已有消息")
    con.close()
    fts = sqlite3.connect(":memory:")
    fts.execute("CREATE TABLE name2id(username TEXT PRIMARY KEY)")
    fts.executemany(
        "INSERT INTO name2id(rowid, username) VALUES (?, ?)",
        [(1, "460@chatroom"), (2, "wxid_a")],
    )
    fts.execute(
        "CREATE TABLE chatroom_member_fts_v3("
        "a_group_remark TEXT, room_id INTEGER, member_id INTEGER)"
    )
    fts.execute(
        "INSERT INTO chatroom_member_fts_v3(a_group_remark, room_id, member_id) "
        "VALUES (?, ?, ?)",
        ("测试客服", 1, 2),
    )
    remarks = load_group_remarks(fts)
    if remarks.get("460@chatroom", {}).get("wxid_a") != "测试客服":
        raise AssertionError("群昵称读取失败")
    fts.close()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=f"{APP_NAME} 本机微信数据库刷新")
    parser.add_argument("--wxid", default="")
    parser.add_argument("--db-dir", default="")
    parser.add_argument("--data-root", default="")
    parser.add_argument("--data-dir", default="")
    parser.add_argument("--watched", default="", help="逗号分隔的监听会话名")
    parser.add_argument("--scope", default="all", choices=["all", "watched"])
    parser.add_argument("--max-messages", type=int, default=0)
    args = parser.parse_args()
    summary = refresh_wechat_data(
        data_dir=Path(args.data_dir) if args.data_dir else None,
        db_dir=args.db_dir,
        data_root=args.data_root,
        wxid=args.wxid,
        watched=[x.strip() for x in args.watched.split(",") if x.strip()],
        export_scope=args.scope,
        max_messages=args.max_messages,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
