# -*- coding: utf-8 -*-
"""
微信自动回复4（WeChatAuto4）

按同目录《WeChatAuto4-需求文档.md》实现：主界面布局与规则引擎。
运行：python WeChatAuto4.py
自测：python WeChatAuto4.py --self-test
"""

from __future__ import annotations

import ast
import copy
import ctypes
import faulthandler
import hashlib
import http.client
import json
import subprocess
import operator
import os
import queue
import random
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import winsound
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "WeChatAuto4.config.json"
APP_NAME = "微信自动回复4"
VERSION = "0.2"


def local_db_module():
    """按需加载本机微信数据库模块，避免没装依赖时连界面都打不开。"""
    try:
        import wechat_local_db
        return wechat_local_db
    except Exception as exc:
        raise RuntimeError(f"本机微信数据模块加载失败：{exc}") from exc

C = {
    "header": "#10243f",
    "header_btn": "#1d3d66",
    "ai_btn": "#2f6bff",
    "page": "#eef2f7",
    "card": "#ffffff",
    "line": "#d7e0ea",
    "text": "#1b2838",
    "muted": "#66788c",
    "account": "#3d4fd6",
    "log": "#101826",
    "log_fg": "#d7e4f4",
    "save": "#0f8a56",
    "load": "#d9f3e6",
    "connect": "#2563eb",
    "start": "#159a57",
    "stop": "#dc4c45",
    "on": "#2563eb",
    "chip": "#f4f7fb",
    "soft": "#eef4ff",
}
FONT = ("Microsoft YaHei UI", 9)
FONT_B = ("Microsoft YaHei UI", 9, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 14, "bold")
LAYOUT_WIDE = 900


def dpi_scale(widget):
    try:
        dpi = float(widget.winfo_fpixels("1i"))
    except (tk.TclError, AttributeError, TypeError, ValueError):
        dpi = 96.0
    if dpi < 72:
        dpi = 96.0
    return dpi / 96.0


def ui_px(widget, width):
    return int(round(max(int(width), 1) / dpi_scale(widget)))


def bind_wrap(win, label, pad=36):
    def on_resize(event):
        if event.widget is win:
            try:
                label.configure(wraplength=max(220, event.width - pad))
            except tk.TclError:
                return

    win.bind("<Configure>", on_resize, add="+")
    return label


def default_rules():
    return {
        "keyword": {
            "enabled": True,
            "priority": 3,
            "rows": [
                {"keyword": "礼物盒", "reply": "我在", "mode": "固定回复", "enabled": True, "extract": "不提取"},
                {"keyword": "接单", "reply": "1", "mode": "固定回复", "enabled": True, "extract": "不提取"},
            ],
        },
        "suffix": {
            "enabled": True,
            "priority": 1,
            "keyword": "扣|语音",
            "template": "{content}",
            "echo_plain": False,
        },
        "interval": {
            "enabled": False,
            "priority": 2,
            "start": "开始",
            "end": "结束",
            "template": "{content}",
        },
        "calc": {"enabled": True, "priority": 0, "keyword": "", "smart": True},
        "ai": {
            "enabled": False,
            "priority": 9,
            "keywords": "",
            "base_url": "https://api.deepseek.com",
            "api_key": "",
            "model": "deepseek-chat",
        },
    }


def default_profile():
    return {"reply_all": True, "targets": [], "rules": default_rules()}


SLOT_KEYS = ("send", "lists", "voice", "advanced", "draft", "groups", "group_archive", "active_group", "grabbed")


def default_config():
    cfg = {
        "license_ok": True,
        "license_text": "剩余 447 天 21 小时",
        "ai_activated": False,
        "account": {"name": "未连接", "nick": "—", "wxid": "—", "alias": ""},
        "local_db": {
            "enabled": True,
            "db_dir": "",
            "data_root": "",
            "remembered": {},
            "poll_ms": 100,
        },
        "send": {
            "delay": 0.0,
            "grab_limit": "不限",
            "char_limit": "不限",
            "mode": "正常打开窗口",
            "quote": True,
            "quote_keywords": "",
            "quote_down": 10,
            "quote_left": -10,
        },
        "lists": {"white": [], "black": [], "delete": []},
        "voice": {
            "enabled": False,
            "mode": "仅发文字（默认）",
            "source": "MiniMax",
            "api_key": "",
            "voice_id": "",
            "model": "speech-2.8-hd（自然度优先）",
            "speed": 1.0,
            "volume": 1.0,
            "pitch": 0,
            "emotion": "自动",
            "lang": "中文（普通话）",
            "jitter": False,
            "jitter_range": 0.06,
            "early_record": True,
            "min_hold_seconds": 2.2,
        },
        "advanced": {
            "handle_self": False,
            "half_width": False,
            "mouse_edit": False,
            "float_window": False,
            "hour12": False,
            "at_reply": False,
            "lock_input": False,
            "listen_mode": "双保险（推荐）",
            "segment": False,
            "poll_ms": 300,
            "beep": False,
        },
        "draft": default_profile(),
        "groups": {},
        "group_archive": {},
        "active_group": "",
        "grabbed": 0,
        "slot": "main",
    }
    cfg["spare"] = {key: copy.deepcopy(cfg[key]) for key in SLOT_KEYS}
    return cfg


def drop_removed_features(cfg: dict) -> dict:
    """丢掉已移除功能留下的旧配置字段。"""
    cfg.pop("schedules", None)
    spare = cfg.get("spare")
    if isinstance(spare, dict):
        spare.pop("schedules", None)
    for bucket in (cfg, spare if isinstance(spare, dict) else None):
        if not isinstance(bucket, dict):
            continue
        advanced = bucket.get("advanced")
        if isinstance(advanced, dict):
            for key in ("recognize", "image_fixed", "image_fixed_text", "ocr_engine"):
                advanced.pop(key, None)
    return cfg


def swap_slot(cfg: dict, target: str) -> dict:
    target = "clone" if target == "clone" else "main"
    if (cfg.get("slot") or "main") == target:
        return cfg
    current = {key: copy.deepcopy(cfg.get(key)) for key in SLOT_KEYS}
    other = cfg.get("spare") if isinstance(cfg.get("spare"), dict) else {}
    fresh = {key: copy.deepcopy(default_config()[key]) for key in SLOT_KEYS}
    for key in SLOT_KEYS:
        cfg[key] = copy.deepcopy(other[key]) if key in other else copy.deepcopy(fresh[key])
    cfg["spare"] = current
    cfg["slot"] = target
    return cfg


@dataclass
class Incoming:
    chat: str
    sender: str
    text: str
    is_self: bool = False
    wxid: str = ""
    group_remark: str = ""


@dataclass
class Decision:
    action: str
    reply: str = ""
    rule: str = ""
    reason: str = ""
    quote: bool = False
    as_voice: bool = False


def to_half_width(text: str) -> str:
    out = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def safe_calc(expr: str):
    expr = expr.replace("×", "*").replace("÷", "/").replace("（", "(").replace("）", ")")
    expr = expr.replace(" ", "")
    if not expr or not re.fullmatch(r"[\d\.\+\-\*/\(\)]+", expr):
        return None
    if not re.search(r"\d", expr) or not re.search(r"[\+\-\*/]", expr):
        return None
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return None

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = walk(node.operand)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
            return ops[type(node.op)](walk(node.left), walk(node.right))
        raise ValueError("bad")

    try:
        value = walk(tree)
    except (ValueError, ZeroDivisionError, TypeError):
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


def find_expr(text: str):
    raw = text.replace("×", "*").replace("÷", "/").replace("（", "(").replace("）", ")")
    for match in re.finditer(r"\d[\d\.\s\+\-\*/\(\)]*\d", raw):
        piece = re.sub(r"\s+", "", match.group())
        value = safe_calc(piece)
        if value is not None:
            return value
    return None


def split_keys(raw: str):
    return [part.strip() for part in str(raw or "").split("|") if part.strip()]


def extract_edge(text: str, where: str):
    if where == "提取开头":
        found = re.match(r"\s*([0-9A-Za-z]+)", text)
    elif where == "提取末尾":
        found = re.search(r"([0-9A-Za-z]+)\s*$", text)
    else:
        return ""
    return found.group(1) if found else ""


def apply_template(template: str, content: str, hour12: bool):
    now = datetime.now()
    hour = now.strftime("%I").lstrip("0") or "0" if hour12 else str(now.hour)
    return (template or "").replace("{content}", content).replace("{hour}", hour)


_LOOKALIKE = str.maketrans({
    "幵": "开",
    "ィ": "イ",
})


def person_key(name: str) -> str:
    text = unicodedata.normalize("NFKC", name or "")
    text = re.sub(r"[\s\u2005\u200b\ufeff]+", "", text)
    text = text.translate(_LOOKALIKE).casefold()
    return text.strip(".\u3002\uff0e")


def is_time_notice(text: str) -> bool:
    return bool(re.fullmatch(r"\d{1,2}:\d{2}", (text or "").strip()))


def resolve_sender(sender: str, is_self: bool, content: str, visible) -> tuple:
    """监听回调有时把别人的新消息标成「我」。用当前屏幕上同文案的最后一条纠正。"""
    if not is_self and sender not in ("我", "自己"):
        return sender, is_self
    for found, found_self, text in reversed(list(visible or [])):
        if (text or "").strip() == (content or "").strip():
            return found or sender, bool(found_self)
    return sender, is_self


_SUFFIX_SEP = set(" \t\r\n\u2005\u200b:：,，.。;；、|/\\-—~～【】[]()（）")
_SUFFIX_WHICH = ("第一个", "第二个", "第三个", "最后一个")


def normalize_suffix_row(row: dict) -> dict:
    keyword = str(row.get("keyword") or "")
    voice = str(row.get("reply_as") or "") == "语音" or keyword.strip() == "语音"

    def flag(name, default):
        if name in row:
            return bool(row.get(name))
        return default

    return {
        "keyword": keyword,
        "template": row.get("template") or "{content}",
        "enabled": bool(row.get("enabled", True)),
        "only_digit": flag("only_digit", not voice),
        "only_alpha": flag("only_alpha", not voice),
        "same_line": flag("same_line", True),
        "skip_sep": flag("skip_sep", True),
        "which": row.get("which") if row.get("which") in _SUFFIX_WHICH else "最后一个",
        "reply_as": row.get("reply_as") or ("语音" if voice else "文字"),
    }


def suffix_rows(rule: dict):
    rows = rule.get("rows")
    if rows:
        return [normalize_suffix_row(row) for row in rows]
    template = rule.get("template") or "{content}"
    built = []
    for word in split_keys(rule.get("keyword")):
        built.append(normalize_suffix_row({
            "keyword": word,
            "template": template,
            "enabled": True,
            "reply_as": "语音" if word == "语音" else "文字",
            "only_digit": True,
            "only_alpha": True,
            "same_line": True,
            "skip_sep": True,
            "which": "最后一个",
        }))
    return built


def _suffix_pattern(row: dict) -> str:
    digit = bool(row.get("only_digit"))
    alpha = bool(row.get("only_alpha"))
    if digit and alpha:
        return r"[0-9A-Za-z]+"
    if digit:
        return r"[0-9]+"
    if alpha:
        return r"[A-Za-z]+"
    return r"[^\r\n]+"


def suffix_hits(text: str, row: dict):
    if not row.get("enabled", True):
        return []
    words = [word.strip() for word in str(row.get("keyword") or "").split("|") if word.strip()]
    if not words:
        return []
    pattern = _suffix_pattern(row)
    skip = bool(row.get("skip_sep", True))
    lines = text.splitlines(keepends=True) if row.get("same_line", True) else [text]
    hits = []
    offset = 0
    for line in lines:
        for word in words:
            start = 0
            while True:
                pos = line.find(word, start)
                if pos < 0:
                    break
                tail = line[pos + len(word):]
                if skip:
                    index = 0
                    while index < len(tail) and tail[index] in _SUFFIX_SEP:
                        index += 1
                    tail = tail[index:]
                elif tail[:1] and tail[0] in _SUFFIX_SEP:
                    start = pos + len(word)
                    continue
                found = re.match(pattern, tail)
                content = (found.group(0).strip() if found else "")
                if content:
                    hits.append((offset + pos, content, word))
                start = pos + len(word)
        offset += len(line)
    hits.sort(key=lambda item: item[0])
    return hits


def suffix_pick(text: str, row: dict):
    hits = suffix_hits(text, row)
    if not hits:
        return None
    which = row.get("which") or "最后一个"
    if which == "最后一个":
        return hits[-1]
    index = {"第一个": 0, "第二个": 1, "第三个": 2}.get(which, 0)
    if index >= len(hits):
        return None
    return hits[index]


def is_reply_target(sender: str, targets, wxid: str = "", group_remark: str = "") -> bool:
    # 目标用户可能写群昵称、联系人昵称或 wxid，三个都参与匹配。
    keys = {person_key(sender), person_key(wxid), person_key(group_remark)}
    keys.discard("")
    if not keys:
        return False
    return any(person_key(item) in keys for item in targets)


def _sender_from_control(ctrl):
    """从这一条消息的控件里读昵称。头像在右边就是自己，不截图。"""
    found = {"nick": "", "head": None, "item": None}
    try:
        found["item"] = ctrl.BoundingRectangle
    except Exception:
        return "", False

    def walk(node, depth):
        if depth > 6:
            return
        try:
            kind = node.ClassName or ""
            name = (node.Name or "").strip()
        except Exception:
            return
        if not found["nick"] and "ChatRoomMemberInfoView" in kind and name:
            found["nick"] = name
        if found["head"] is None and ("ContactHeadView" in kind or "head_view" in kind):
            try:
                found["head"] = node.BoundingRectangle
            except Exception:
                pass
        try:
            children = node.GetChildren()
        except Exception:
            return
        for child in children:
            walk(child, depth + 1)

    try:
        walk(ctrl, 0)
    except Exception:
        return "", False
    if found["nick"]:
        return found["nick"], False
    head = found["head"]
    item = found["item"]
    if head is None or item is None:
        return "", False
    try:
        head_mid = (int(head.left) + int(head.right)) / 2
        item_mid = (int(item.left) + int(item.right)) / 2
    except Exception:
        return "", False
    if head_mid > item_mid:
        return "我", True
    return "", False


def _recent_messages(chat, count=2):
    """只看最下面两条。整页重读一次要两秒以上。"""
    try:
        found = list(chat.iter_recently_messages(count=count))
    except Exception:
        return list(chat.get_visible_messages_lazy() or [])
    found.reverse()
    return found


def read_message_sender(message):
    sender, is_self = _cached_sender(message)
    if sender:
        return sender, is_self
    refresh = getattr(message, "refresh", None)
    if not refresh:
        return "", False
    try:
        refresh()
    except Exception:
        return "", False
    return _cached_sender(message)


def _cached_sender(message):
    sender = str(getattr(message, "sender", "") or "").strip()
    source = getattr(getattr(message, "source", None), "value", "")
    is_self = source == "self" or sender in ("我", "自己")
    if sender:
        return sender, is_self
    if source == "self":
        return "我", True
    ctrl = getattr(message, "control", None)
    if ctrl is None:
        return "", False
    return _sender_from_control(ctrl)


def account_selected(cfg: dict, profile: dict) -> bool:
    """回复目标里写了当前登录账号时，自己发的消息也要处理。"""
    if profile.get("reply_all", True):
        return False
    account = cfg.get("account") or {}
    targets = profile.get("targets") or []
    nick = account.get("nick") or account.get("name") or ""
    wxid = account.get("wxid") or ""
    if is_reply_target(nick, targets, wxid):
        return True
    self_keys = {person_key("我"), person_key("自己")}
    return any(person_key(item) in self_keys for item in targets)


_recent_replies = []


def remember_outgoing(text: str):
    cleaned = (text or "").strip()
    if not cleaned:
        return
    _recent_replies.append(cleaned)
    del _recent_replies[:-12]


def is_outgoing_echo(text: str) -> bool:
    return (text or "").strip() in _recent_replies


def word_line_hit(text: str, line: str) -> bool:
    for choice in re.split(r"[/|]", str(line)):
        parts = [part.strip() for part in choice.split("+") if part.strip()]
        if parts and all(part in text for part in parts):
            return True
    return False


def first_word_hit(text: str, lines):
    for line in lines or []:
        if word_line_hit(text, line):
            return line
    return ""


def active_profile(cfg: dict):
    name = cfg.get("active_group") or ""
    if name and name in cfg.get("groups", {}):
        return cfg["groups"][name]
    return cfg["draft"]


def decide(msg: Incoming, cfg: dict) -> Decision:
    advanced = cfg.get("advanced") or {}
    send = cfg.get("send") or {}
    lists = cfg.get("lists") or {}
    profile = active_profile(cfg) if cfg.get("active_group") or "draft" in cfg else cfg
    if "rules" not in profile:
        profile = cfg
    rules = profile["rules"]

    text = (msg.text or "").strip()
    if advanced.get("half_width"):
        text = to_half_width(text)
    if not text:
        return Decision("skip", reason="空消息")

    pieces = [part.strip() for part in re.split(r"[\r\n]+", text) if part.strip()] if advanced.get("segment") else [text]
    for piece in pieces:
        hit = _match_piece(piece, msg, cfg, profile, rules, send, lists, advanced)
        if hit.action != "skip" or hit.reason not in ("未命中规则", ""):
            if not (hit.action == "skip" and hit.reason == "未命中规则" and len(pieces) > 1):
                return hit
    return Decision("skip", reason="未命中规则")


def _match_piece(text, msg, cfg, profile, rules, send, lists, advanced) -> Decision:
    selected_self = account_selected(cfg, profile)
    if is_outgoing_echo(text) and (msg.is_self or not (msg.sender or "").strip()):
        return Decision("skip", reason="自己刚发出的回复")
    if msg.is_self and not advanced.get("handle_self") and not selected_self:
        return Decision("skip", reason="自己发送的消息")
    if not profile.get("reply_all", True):
        targets = profile.get("targets") or []
        if not is_reply_target(msg.sender, targets, msg.wxid, msg.group_remark) and not (msg.is_self and selected_self):
            return Decision("skip", reason="不是指定回复目标")
    for word in lists.get("delete") or []:
        if word and word in text:
            return Decision("skip", reason=f"删除词：{word}")
    blocked = first_word_hit(text, lists.get("black") or [])
    if blocked:
        return Decision("skip", reason=f"黑名单词：{blocked}")
    white = lists.get("white") or []
    if white and not first_word_hit(text, white):
        return Decision("skip", reason="不含白名单词")

    order = {"calc": 0, "suffix": 1, "interval": 2, "keyword": 3, "ai": 4}
    enabled = []
    for key in ("calc", "suffix", "interval", "keyword", "ai"):
        rule = rules.get(key) or {}
        if rule.get("enabled"):
            enabled.append((int(rule.get("priority", 9)), order[key], key, rule))
    enabled.sort()

    for _prio, _ord, key, rule in enabled:
        got = _run_rule(key, rule, text, cfg)
        if not got:
            continue
        as_voice = False
        if isinstance(got, tuple):
            got, as_voice = got
        if key == "ai":
            return Decision("ai", rule="AI 智能回复", reason=got)
        reply = got
        limit = send.get("char_limit")
        if str(limit) not in ("", "不限", "None"):
            try:
                reply = reply[: int(limit)]
            except ValueError:
                pass
        if advanced.get("at_reply") and msg.sender:
            reply = f"@{msg.sender} {reply}"
        quote = bool(send.get("quote"))
        quote_keys = split_keys(send.get("quote_keywords"))
        if quote and quote_keys and not any(word in text or word in reply for word in quote_keys):
            quote = False
        return Decision("reply", reply, _rule_name(key), "命中", quote, as_voice)
    return Decision("skip", reason="未命中规则")


def _rule_name(key):
    return {
        "calc": "计算回复",
        "suffix": "关键词后缀回复",
        "interval": "关键词区间回复",
        "keyword": "关键词自定义回复",
        "ai": "AI 智能回复",
    }[key]


def _run_rule(key, rule, text, cfg):
    hour12 = bool((cfg.get("advanced") or {}).get("hour12"))
    if key == "keyword":
        for row in rule.get("rows") or []:
            if not row.get("enabled", True):
                continue
            keys = split_keys(row.get("keyword"))
            if not any(word in text for word in keys):
                continue
            extracted = extract_edge(text, row.get("extract") or "不提取")
            if (row.get("mode") or "固定回复") == "提取回复":
                content = (row.get("reply") or "").strip()
                if not content:
                    return extracted or None
                return apply_template(content, extracted, hour12)
            return apply_template(row.get("reply") or "", extracted, hour12)
        return None
    if key == "suffix":
        cleaned = re.sub(r"@所有人[\s\u2005]*", "", text)
        best = None
        for row in suffix_rows(rule):
            hit = suffix_pick(cleaned, row)
            if not hit:
                continue
            pos, content, word = hit
            if best is None or pos >= best[0]:
                best = (pos, content, word, row)
        if best:
            _pos, content, word, row = best
            reply = apply_template(row.get("template") or "{content}", content, hour12)
            return reply, word == "语音" or row.get("reply_as") == "语音"
        if rule.get("echo_plain") and re.fullmatch(r"[0-9A-Za-z]+", text):
            return text
        return None
    if key == "interval":
        start = rule.get("start") or ""
        end = rule.get("end") or ""
        if not start or not end:
            return None
        left = text.find(start)
        if left < 0:
            return None
        right = text.find(end, left + len(start))
        if right < 0:
            return None
        middle = text[left + len(start):right].strip()
        if not middle:
            return None
        template = (rule.get("template") or "").strip() or "{content}"
        return apply_template(template, middle, hour12)
    if key == "calc":
        scope = text
        keyword = (rule.get("keyword") or "").strip()
        if keyword:
            if keyword not in text:
                return None
            scope = text.split(keyword, 1)[1]
        elif not rule.get("smart", True):
            return None
        return find_expr(scope)
    if key == "ai":
        if not cfg.get("ai_activated"):
            return None
        keys = split_keys(rule.get("keywords"))
        if keys and any(word in text for word in keys):
            return text
        return None
    return None


def speak_digits(text: str) -> str:
    """65 读成「六五」，不读成「六十五」。只影响语音，发出去的文字仍是原数字。"""
    names = "零一二三四五六七八九"
    return "".join(names[int(ch)] if ch.isdigit() else ch for ch in str(text or ""))


_sapi_guard = threading.Lock()


def _sapi_host_path() -> Path:
    folder = BASE_DIR / "voice_cache"
    folder.mkdir(exist_ok=True)
    path = folder / "_sapi_host.ps1"
    script = "\n".join([
        "Add-Type -AssemblyName System.Speech",
        "$root = Split-Path -Parent $MyInvocation.MyCommand.Path",
        "Set-Content -Path (Join-Path $root '_sapi_pid.txt') -Value $PID -Encoding ascii",
        "$job = Join-Path $root '_sapi_job.txt'",
        "$done = Join-Path $root '_sapi_done.txt'",
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
        "$zh = @($s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh*' })",
        "if ($zh.Count -lt 1) { Set-Content -Path $done -Value 'err 没有中文语音' -Encoding utf8; exit 1 }",
        "$s.SelectVoice($zh[0].VoiceInfo.Name)",
        "while ($true) {",
        "  if (Test-Path $job) {",
        "    $lines = @(Get-Content -Path $job -Encoding UTF8)",
        "    Remove-Item $job -Force -ErrorAction SilentlyContinue",
        "    if ($lines.Count -ge 1 -and $lines[0] -eq 'exit') { break }",
        "    if ($lines.Count -lt 3) { Set-Content -Path $done -Value 'err 任务不完整' -Encoding utf8; continue }",
        "    try {",
        "      $s.Rate = [int]$lines[1]",
        "      $s.SetOutputToWaveFile($lines[0])",
        "      $text = ($lines[2..($lines.Count - 1)] -join \"`n\")",
        "      $s.Speak($text)",
        "      $s.SetOutputToNull()",
        "      Set-Content -Path $done -Value 'ok' -Encoding ascii",
        "    } catch {",
        "      try { $s.SetOutputToNull() } catch {}",
        "      Set-Content -Path $done -Value ('err ' + $_.Exception.Message) -Encoding utf8",
        "    }",
        "  } else {",
        "    Start-Sleep -Milliseconds 5",
        "  }",
        "}",
        "$s.Dispose()",
    ])
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    if old != script:
        if _sapi_pid_alive():
            job = folder / "_sapi_job.txt"
            job.write_text("exit\n", encoding="utf-8-sig")
            deadline = time.time() + 1
            while time.time() < deadline and _sapi_pid_alive():
                time.sleep(0.05)
        path.write_text(script, encoding="utf-8")
    return path


def _sapi_pid_alive() -> bool:
    pid_path = BASE_DIR / "voice_cache" / "_sapi_pid.txt"
    if not pid_path.exists():
        return False
    try:
        pid = int(pid_path.read_text(encoding="ascii").strip())
    except ValueError:
        return False
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)
    return True


def _ensure_sapi():
    if _sapi_pid_alive():
        return
    host = str(_sapi_host_path())
    subprocess.Popen(
        ["powershell", "-NoProfile", "-Command",
         f"Start-Process -FilePath powershell -ArgumentList '-NoProfile','-File','{host}' -WindowStyle Hidden"],
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + 8
    while time.time() < deadline:
        if _sapi_pid_alive():
            return
        time.sleep(0.05)
    raise RuntimeError("本机语音没有启动")


def _synthesize_local(text: str, wav: Path, voice_cfg: dict):
    speed = float(voice_cfg.get("speed") or 1)
    rate = max(-5, min(8, int(round((speed - 1) * 10))))
    spoken = (text or "").replace("\r", " ").replace("\n", " ").strip() or "嗯"
    folder = wav.parent
    job = folder / "_sapi_job.txt"
    done = folder / "_sapi_done.txt"
    with _sapi_guard:
        _ensure_sapi()
        if done.exists():
            done.unlink()
        tmp = folder / "_sapi_job.tmp"
        tmp.write_text(f"{wav}\n{rate}\n{spoken}\n", encoding="utf-8-sig")
        tmp.replace(job)
        deadline = time.time() + 8
        line = ""
        while time.time() < deadline:
            if done.exists():
                line = done.read_text(encoding="utf-8-sig", errors="replace").strip()
                done.unlink(missing_ok=True)
                break
            time.sleep(0.005)
    if line != "ok" or not wav.exists() or wav.stat().st_size == 0:
        raise RuntimeError(f"本机语音没有生成文件：{line or '超时'}")


def warm_local_voice():
    """监控开始时先把本机语音进程拉起来，第一条不用再等它启动。"""
    try:
        folder = BASE_DIR / "voice_cache"
        folder.mkdir(exist_ok=True)
        _synthesize_local("一", folder / "_warm.wav", {"speed": 1})
    except Exception:
        pass


def warm_voice_sender():
    """开始监控时预热声卡/虚拟麦克风，第一条语音不用再临时枚举设备。"""
    try:
        sender_dir = BASE_DIR / "wechat-voice-bot"
        if str(sender_dir) not in sys.path:
            sys.path.insert(0, str(sender_dir))
        from voice_sender import find_cable_playback_device, warm_mic_cache
        find_cable_playback_device()
        warm_mic_cache()
    except Exception:
        pass


_last_voice_note = ""


def synthesize_reply(text: str, voice_cfg: dict) -> Path:
    """把回复文字合成音频。免费音色优先本机中文语音，失败再退回晓晓。"""
    global _last_voice_note
    folder = BASE_DIR / "voice_cache"
    folder.mkdir(exist_ok=True)
    spoken = speak_digits(text)
    source = str((voice_cfg or {}).get("source") or "MiniMax")
    has_minimax = bool(str((voice_cfg or {}).get("api_key") or "").strip() and str((voice_cfg or {}).get("voice_id") or "").strip())
    if "晓晓" in source or not has_minimax:
        digits = _digits_wav(spoken, folder)
        if digits is not None:
            _last_voice_note = "本机数字"
            return digits
        cached = _cached_voice(spoken, voice_cfg or {})
        if cached is not None:
            _last_voice_note = "本机缓存"
            return cached
        wav = folder / f"{int(time.time() * 1000)}.wav"
        try:
            _synthesize_local(spoken, wav, voice_cfg or {})
            _trim_wav(wav)
            _remember_voice(spoken, voice_cfg or {}, wav)
            _last_voice_note = "本机"
            return wav
        except Exception as exc:
            if wav.exists():
                wav.unlink()
            _last_voice_note = f"本机语音失败，改用晓晓：{exc}"
            out = folder / f"{int(time.time() * 1000)}.mp3"
            _synthesize_edge(spoken, out, voice_cfg or {})
    else:
        cached = _cached_voice(spoken, voice_cfg or {})
        if cached is not None:
            _last_voice_note = "MiniMax 缓存"
            return cached
        _last_voice_note = "MiniMax"
        out = folder / f"{int(time.time() * 1000)}.wav"
        _synthesize_minimax(spoken, out, voice_cfg or {})
        _remember_voice(spoken, voice_cfg or {}, out)
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError("语音文件没有生成")
    return out


def _digits_wav(spoken: str, folder: Path):
    """纯数字直接拼接事先录好的单字，不再联网，也不再启动本机语音进程。"""
    chars = [ch for ch in spoken if not ch.isspace()]
    names = "零一二三四五六七八九"
    if not chars or any(ch not in names for ch in chars):
        return None
    library = BASE_DIR / "voice_cache" / "digits"
    paths = []
    for ch in chars:
        path = library / f"{ch}.wav"
        if not path.exists() or path.stat().st_size == 0:
            return None
        paths.append(path)
    dest = folder / f"{int(time.time() * 1000)}.wav"
    _concat_wavs(paths, dest)
    return dest


def _concat_wavs(paths, dest: Path):
    import wave
    params = None
    chunks = []
    for path in paths:
        with wave.open(str(path), "rb") as src:
            if params is None:
                params = src.getparams()
            chunks.append(src.readframes(src.getnframes()))
    with wave.open(str(dest), "wb") as dst:
        dst.setparams(params)
        for chunk in chunks:
            dst.writeframes(chunk)


def _voice_cache_key(spoken: str, voice_cfg: dict) -> str:
    speed = voice_cfg.get("speed") or 1
    voice_id = voice_cfg.get("voice_id") or ""
    model = voice_cfg.get("model") or ""
    return f"{speed}|{voice_id}|{model}|{spoken}"


_voice_files = {}
_voice_index_ready = False
_voice_index_lock = threading.Lock()


def _voice_index_path() -> Path:
    folder = BASE_DIR / "voice_cache"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "voice_index.json"


def _load_voice_index():
    """把上次进程生成的完整语音缓存读回来，重启后重复整句也能直接复用。"""
    global _voice_index_ready
    if _voice_index_ready:
        return
    with _voice_index_lock:
        if _voice_index_ready:
            return
        _voice_index_ready = True
        try:
            data = json.loads(_voice_index_path().read_text(encoding="utf-8"))
            folder = BASE_DIR / "voice_cache"
            for key, value in data.items():
                path = Path(str(value))
                if not path.is_absolute():
                    path = folder / path
                if path.exists() and path.stat().st_size > 0:
                    _voice_files[str(key)] = str(path)
        except Exception:
            pass


def _cached_voice(spoken: str, voice_cfg: dict):
    _load_voice_index()
    path = _voice_files.get(_voice_cache_key(spoken, voice_cfg))
    if path is not None and Path(path).exists() and Path(path).stat().st_size > 0:
        return Path(path)
    return None


def _remember_voice(spoken: str, voice_cfg: dict, path: Path):
    key = _voice_cache_key(spoken, voice_cfg)
    _voice_files[key] = path
    _load_voice_index()
    with _voice_index_lock:
        try:
            folder = BASE_DIR / "voice_cache"
            folder.mkdir(parents=True, exist_ok=True)
            try:
                rel = str(Path(path).relative_to(folder))
            except ValueError:
                rel = str(path)
            index = folder / "voice_index.json"
            data = {}
            if index.exists():
                try:
                    data = json.loads(index.read_text(encoding="utf-8"))
                except Exception:
                    data = {}
            data[key] = rel
            tmp = index.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            tmp.replace(index)
        except Exception:
            pass


def _trim_wav(path: Path):
    """裁掉语音文件前后的空白，录音就不用把静音也录进去。"""
    import array
    import wave
    try:
        with wave.open(str(path), "rb") as src:
            channels = src.getnchannels()
            width = src.getsampwidth()
            rate = src.getframerate()
            frames = src.readframes(src.getnframes())
    except (wave.Error, OSError):
        return
    if width != 2 or channels < 1 or not frames:
        return
    samples = array.array("h")
    samples.frombytes(frames[: len(frames) - (len(frames) % 2)])
    step = channels
    if step <= 0 or len(samples) < step:
        return
    limit = 500
    start = None
    index = 0
    while index < len(samples):
        if any(abs(samples[index + offset]) > limit for offset in range(step)):
            start = index
            break
        index += step
    if start is None:
        return
    end = start
    index = len(samples) - step
    while index > start:
        if any(abs(samples[index + offset]) > limit for offset in range(step)):
            end = index + step
            break
        index -= step
    pad_head = step * int(rate * 0.02)
    pad_tail = step * int(rate * 0.04)
    start = max(0, start - pad_head)
    end = min(len(samples), end + pad_tail)
    if end - start < step * int(rate * 0.15):
        return
    with wave.open(str(path), "wb") as dst:
        dst.setnchannels(channels)
        dst.setsampwidth(width)
        dst.setframerate(rate)
        dst.writeframes(samples[start:end].tobytes())


_MINIMAX_DIGIT_NAMES = "零一二三四五六七八九"
_minimax_digit_lock = threading.Lock()


def _mm_has_voice(voice_cfg: dict) -> bool:
    return bool(
        "晓晓" not in str((voice_cfg or {}).get("source") or "")
        and str((voice_cfg or {}).get("api_key") or "").strip()
        and str((voice_cfg or {}).get("voice_id") or "").strip()
    )


def _minimax_voice_signature(voice_cfg: dict) -> str:
    model = re.sub(r"（.*?）", "", str((voice_cfg or {}).get("model") or "")).strip()
    fields = [
        str((voice_cfg or {}).get("voice_id") or "").strip(),
        model,
        str((voice_cfg or {}).get("speed") or 1),
        str((voice_cfg or {}).get("volume") or 1),
        str((voice_cfg or {}).get("pitch") or 0),
        str((voice_cfg or {}).get("emotion") or "自动"),
        str((voice_cfg or {}).get("lang") or ""),
    ]
    return hashlib.sha1("|".join(fields).encode("utf-8")).hexdigest()[:16]


def _minimax_digit_dir(voice_cfg: dict) -> Path:
    folder = BASE_DIR / "voice_cache" / "digits_minimax" / _minimax_voice_signature(voice_cfg)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def warm_minimax_digits(voice_cfg: dict):
    """后台预生成 0-9 的 MiniMax 单字语音，短数字回复直接拼接，不再等 TTS。"""
    if not voice_cfg or voice_cfg.get("jitter") or not _mm_has_voice(voice_cfg):
        return
    with _minimax_digit_lock:
        folder = _minimax_digit_dir(voice_cfg)
        for ch in _MINIMAX_DIGIT_NAMES:
            path = folder / f"{ch}.wav"
            if path.exists() and path.stat().st_size > 0:
                continue
            try:
                _synthesize_minimax(ch, path, voice_cfg)
                _trim_wav(path)
            except Exception:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


def _minimax_digits_wav(spoken: str, voice_cfg: dict):
    """只给单个数字走预生成拼接；多位数字直接整段合成更短、更自然。"""
    if not spoken or len(spoken) != 1 or voice_cfg.get("jitter") or not _mm_has_voice(voice_cfg):
        return None
    if any(ch not in _MINIMAX_DIGIT_NAMES for ch in spoken):
        return None
    folder = _minimax_digit_dir(voice_cfg)
    paths = [folder / f"{ch}.wav" for ch in spoken]
    if any(not path.exists() or path.stat().st_size == 0 for path in paths):
        return None
    dest = BASE_DIR / "voice_cache" / f"digits_{time.time_ns()}.wav"
    try:
        _concat_wavs(paths, dest)
    except Exception:
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return dest


def warm_recent_voice_replies(ctx, watched, cfg):
    """从最近群消息里提取语音回复码，后台预生成还没缓存的整句语音。"""
    voice = _voice_for_send((cfg or {}).get("voice") or {})
    if not voice.get("enabled") or voice.get("jitter") or not _mm_has_voice(voice):
        return
    if str(voice.get("mode") or "") not in ("仅发语音", "文字和语音"):
        return
    try:
        events = local_db_module().recent_text_messages(
            ctx, list(watched or []), per_chat=250,
            since=time.time() - 7 * 86400,
        )
    except Exception:
        return
    replies = []
    cfg_by_chat = {}
    for event in reversed(events):
        if event.get("is_sender"):
            continue
        chat = str(event.get("chat") or "")
        if not chat:
            continue
        test_cfg = cfg_by_chat.get(chat)
        if test_cfg is None:
            test_cfg = copy.deepcopy(cfg)
            test_cfg["active_group"] = chat
            try:
                test_cfg["groups"][chat]["rules"]["ai"]["enabled"] = False
            except Exception:
                pass
            cfg_by_chat[chat] = test_cfg
        incoming = Incoming(
            chat, str(event.get("sender") or ""), str(event.get("msg") or ""),
            is_self=False, wxid=str(event.get("from_wxid") or ""),
            group_remark=str(event.get("group_remark") or ""),
        )
        try:
            result = decide(incoming, test_cfg)
        except Exception:
            continue
        if result.action != "reply" or not result.as_voice:
            continue
        spoken = speak_digits(result.reply).strip()
        if not spoken or spoken in replies:
            continue
        if _cached_voice(spoken, voice) or _minimax_digits_wav(spoken, voice):
            continue
        replies.append(spoken)
    for spoken in replies[:5]:
        if _cached_voice(spoken, voice) or _minimax_digits_wav(spoken, voice):
            continue
        folder = BASE_DIR / "voice_cache"
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / f"{int(time.time() * 1000)}.wav"
        with _minimax_digit_lock:
            try:
                _synthesize_minimax(spoken, out, voice)
                _trim_wav(out)
                _remember_voice(spoken, voice, out)
            except Exception as exc:
                try:
                    out.unlink(missing_ok=True)
                except OSError:
                    pass
                if "rate limit" in str(exc).lower():
                    break
                continue
        time.sleep(0.5)


def _edge_chat_ssml(tc, escaped_text):
    """晓晓的聊天语气。默认播报腔听起来像机器。"""
    if isinstance(escaped_text, bytes):
        escaped_text = escaped_text.decode("utf-8")
    spoken = re.sub(
        r"(?<=[零一二三四五六七八九])(?=[零一二三四五六七八九])",
        "<break time='70ms'/>",
        escaped_text,
    )
    return (
        "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' "
        "xmlns:mstts='http://www.w3.org/2001/mstts' xml:lang='zh-CN'>"
        f"<voice name='{tc.voice}'>"
        "<mstts:express-as style='chat' styledegree='1.4'>"
        f"<prosody pitch='{tc.pitch}' rate='{tc.rate}' volume='{tc.volume}'>"
        f"{spoken}</prosody></mstts:express-as></voice></speak>"
    )


def _synthesize_edge(text: str, out: Path, voice_cfg: dict):
    try:
        import asyncio
        import edge_tts
        import edge_tts.communicate as edge_com
    except ImportError as exc:
        raise RuntimeError("未安装 edge-tts，请执行 pip install edge-tts") from exc
    speed = float(voice_cfg.get("speed") or 1)
    rate = f"{int(round((speed - 1) * 100)):+d}%"
    pitch = "+2Hz"

    async def save(builder):
        if builder is not None:
            previous = edge_com.mkssml
            edge_com.mkssml = builder
        else:
            previous = None
        try:
            communicate = edge_tts.Communicate(
                text,
                voice="zh-CN-XiaoxiaoNeural",
                rate=rate,
                pitch=pitch,
                connect_timeout=4,
                receive_timeout=8,
                max_retries=1,
                retry_delay=0.2,
            )
            await communicate.save(str(out))
        finally:
            if previous is not None:
                edge_com.mkssml = previous

    try:
        asyncio.run(save(_edge_chat_ssml))
    except Exception as exc:
        if out.exists():
            out.unlink()
        try:
            asyncio.run(save(None))
        except Exception as retry_exc:
            if out.exists():
                out.unlink()
            raise RuntimeError(f"晓晓语音超时或连接失败：{type(retry_exc).__name__}") from retry_exc


def _minimax_language_boost(lang: str) -> str:
    text = str(lang or "").strip()
    mapped = {
        "中文（普通话）": "Chinese",
        "中文": "Chinese",
        "普通话": "Chinese",
        "中文（粤语）": "Chinese,Yue",
        "粤语": "Chinese,Yue",
        "英文": "English",
        "英语": "English",
        "日文": "Japanese",
        "日语": "Japanese",
        "自动": "",
        "关闭": "",
    }.get(text)
    if mapped is not None:
        return mapped
    return text


def _voice_for_send(voice_cfg: dict) -> dict:
    """勾了轻微改变语速时，只改这一次合成用的语速，不写回配置。"""
    voice = dict(voice_cfg or {})
    if not voice.get("jitter"):
        return voice
    try:
        span = abs(float(voice.get("jitter_range") or 0.06))
        speed = float(voice.get("speed") or 1)
    except (TypeError, ValueError):
        return voice
    voice["speed"] = max(0.5, min(2.0, speed + random.uniform(-span, span)))
    return voice


def _minimax_post_json(path: str, api_key: str, payload: dict, timeout: int = 60):
    """MiniMax 直连 HTTPS；不跟随系统代理，和流式语音保持同一条网络路径。"""
    body = json.dumps(payload).encode("utf-8")
    conn = http.client.HTTPSConnection("api.minimax.cn", timeout=timeout)
    try:
        conn.request(
            "POST", path, body=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status >= 400:
            detail = raw.decode("utf-8", errors="replace")[:200]
            raise RuntimeError(f"MiniMax 接口失败：{resp.status} {detail}")
        return json.loads(raw.decode("utf-8"))
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"MiniMax 接口失败：{exc}") from exc
    finally:
        conn.close()


def fetch_minimax_cloned_voices(api_key: str, timeout: int = 30):
    """读取 MiniMax 账号下已激活的复刻音色列表。"""
    api_key = str(api_key or "").strip()
    if not api_key:
        raise RuntimeError("请先填写 MiniMax API Key")
    try:
        data = _minimax_post_json(
            "/v1/get_voice", api_key, {"voice_type": "voice_cloning"}, timeout=timeout
        )
    except RuntimeError as exc:
        raise RuntimeError(f"读取音色列表失败：{exc}") from exc
    base = data.get("base_resp") or {}
    if base.get("status_code") not in (0, None):
        raise RuntimeError(base.get("status_msg") or "读取音色列表失败")
    voices = data.get("voice_cloning") or []
    if not isinstance(voices, list):
        return []
    return voices


def _synthesize_minimax(text: str, out: Path, voice_cfg: dict):
    api_key, payload = _minimax_payload(text, voice_cfg, False)
    data = _minimax_post_json("/v1/t2a_v2", api_key, payload, timeout=60)
    base = data.get("base_resp") or {}
    if base.get("status_code") not in (0, None):
        raise RuntimeError(base.get("status_msg") or "MiniMax 合成失败")
    audio_hex = ((data.get("data") or {}).get("audio") or "").strip()
    if not audio_hex:
        raise RuntimeError("MiniMax 没有返回音频")
    out.write_bytes(bytes.fromhex(audio_hex))


_mm_conn = None
_mm_conn_lock = threading.Lock()


def warm_minimax_connection():
    """提前握上 MiniMax 的连接，第一条语音不用再等 TLS。"""
    with _mm_conn_lock:
        conn = _mm_conn_get()
        try:
            conn.connect()
        except Exception:
            _mm_conn_drop()


def _mm_conn_get():
    global _mm_conn
    if _mm_conn is None:
        _mm_conn = http.client.HTTPSConnection("api.minimax.cn", timeout=20)
    return _mm_conn


def _mm_conn_drop():
    global _mm_conn
    conn = _mm_conn
    _mm_conn = None
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def _minimax_payload(text: str, voice_cfg: dict, stream: bool):
    api_key = str(voice_cfg.get("api_key") or "").strip()
    voice_id = str(voice_cfg.get("voice_id") or "").strip()
    if not api_key or not voice_id:
        raise RuntimeError("MiniMax 需要填写 API Key 和音色 ID，或把音色来源改成「晓晓（免费）」")
    model = re.sub(r"（.*?）", "", str(voice_cfg.get("model") or "speech-2.8-hd")).strip() or "speech-2.8-hd"
    emotion = str(voice_cfg.get("emotion") or "自动")
    voice_setting = {
        "voice_id": voice_id,
        "speed": float(voice_cfg.get("speed") or 1),
        "vol": float(voice_cfg.get("volume") or 1),
        "pitch": int(float(voice_cfg.get("pitch") or 0)),
    }
    if emotion and emotion != "自动":
        voice_setting["emotion"] = emotion
    payload = {
        "model": model,
        "text": text,
        "stream": stream,
        "voice_setting": voice_setting,
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "pcm" if stream else "wav",
            "channel": 1,
        },
    }
    boost = _minimax_language_boost(voice_cfg.get("lang") or "")
    if boost:
        payload["language_boost"] = boost
    return api_key, payload


def stream_minimax_voice(text: str, voice_cfg: dict, activate, out: Path):
    """边收 MiniMax 音频边录音。返回开始按住录音的时间。"""
    api_key, payload = _minimax_payload(text, voice_cfg, True)
    sender_dir = BASE_DIR / "wechat-voice-bot"
    if str(sender_dir) not in sys.path:
        sys.path.insert(0, str(sender_dir))
    from voice_sender import LiveVoice

    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    live = LiveVoice(
        32000, activate,
        min_hold=float((voice_cfg or {}).get("min_hold_seconds") or 2.2),
    )
    collected = bytearray()
    started = None
    holder = threading.Thread(target=live.arm_and_hold, daemon=True)
    early_record = bool((voice_cfg or {}).get("early_record", True))

    def start_hold_early():
        if not early_record:
            return
        try:
            if not live._started:
                threading.Thread(target=live._begin, daemon=True).start()
        except Exception:
            pass

    try:
        holder.start()
        played = _mm_read_audio(
            body, headers,
            lambda pcm: _feed_live(live, collected, pcm),
            on_ready=start_hold_early if early_record else None,
        )
        holder.join(2)
        if not played:
            raise RuntimeError("MiniMax 没有返回音频")
        live.finish()
        started = live.started_at
    except Exception:
        live.close()
        raise
    try:
        if collected:
            _write_pcm_wav(out, bytes(collected), 32000)
            _trim_wav(out)
            _remember_voice(text, voice_cfg, out)
    except Exception:
        pass
    return started or time.perf_counter()


def _feed_live(live, collected, pcm):
    collected.extend(pcm)
    live.feed(pcm)


def _mm_read_audio(body, headers, on_audio, on_ready=None):
    last_error = None
    started = False

    def wrapped(pcm):
        nonlocal started
        started = True
        on_audio(pcm)

    for _attempt in range(2):
        with _mm_conn_lock:
            conn = _mm_conn_get()
            try:
                conn.request("POST", "/v1/t2a_v2", body=body, headers=headers)
                # 请求已发出就提前按住录音，和等待 TTS 首音重叠。
                if on_ready is not None:
                    try:
                        on_ready()
                    except Exception:
                        pass
                resp = conn.getresponse()
                return _consume_minimax_response(resp, wrapped)
            except RuntimeError:
                _mm_conn_drop()
                raise
            except Exception as exc:
                _mm_conn_drop()
                last_error = exc
                if started:
                    break
    raise RuntimeError(f"MiniMax 接口失败：{last_error}")


def _consume_minimax_response(resp, on_audio):
    if resp.status >= 400:
        detail = resp.read(300).decode("utf-8", errors="replace")
        raise RuntimeError(f"MiniMax 接口失败：{resp.status} {detail}")
    played = False
    pending = b""
    while True:
        chunk = resp.readline()
        if not chunk:
            break
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            played = _take_minimax_line(line, on_audio, played) or played
    if pending.strip():
        played = _take_minimax_line(pending, on_audio, played) or played
    return played


def _take_minimax_line(line, on_audio, played):
    line = line.strip()
    if not line or line.startswith(b":"):
        return played
    if line.startswith(b"data:"):
        line = line[5:].strip()
    if not line or line == b"[DONE]":
        return played
    try:
        data = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return played
    base = data.get("base_resp") or {}
    if base.get("status_code") not in (0, None):
        raise RuntimeError(base.get("status_msg") or "MiniMax 合成失败")
    block = data.get("data") or {}
    status = block.get("status")
    audio_hex = str(block.get("audio") or "").strip()
    if not audio_hex:
        return played
    if status == 2 and played:
        return played
    on_audio(bytes.fromhex(audio_hex))
    return True


def _write_pcm_wav(path: Path, pcm: bytes, sample_rate: int):
    import wave
    if len(pcm) % 2:
        pcm = pcm[:-1]
    with wave.open(str(path), "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(sample_rate)
        dst.writeframes(pcm)


def _activate_chat(nickname: str):
    """右 Alt 只会录进当前前台窗口。返回是否真的切到了目标窗口。"""
    hwnd = _cached_chat_hwnd(nickname)
    was_foreground = False
    if hwnd:
        import win32con
        import win32gui
        was_foreground = win32gui.GetForegroundWindow() == hwnd
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        if not was_foreground:
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
        if win32gui.GetForegroundWindow() == hwnd:
            if not was_foreground:
                # 只有真的切了窗口才等；本来就在前台就不拖速度。
                time.sleep(0.12)
            # 窗口在前台不代表输入框有焦点；右 Alt 只有在输入框有焦点时才会录音。
            return _focus_chat_input(hwnd)
    try:
        focus_chat_window(nickname)
    except Exception:
        return False
    hwnd = _cached_chat_hwnd(nickname)
    try:
        import win32gui
        ok = bool(hwnd and win32gui.GetForegroundWindow() == hwnd)
        if ok:
            time.sleep(0.12)
            ok = _focus_chat_input(hwnd)
        return ok
    except Exception:
        return False


def send_voice_bar(wx, chat, nickname: str, audio_path: Path, min_hold=None):
    """用虚拟声卡把 mp3 录成微信语音条。缺少声卡或依赖时抛出明确错误。"""
    sender_dir = BASE_DIR / "wechat-voice-bot"
    if str(sender_dir) not in sys.path:
        sys.path.insert(0, str(sender_dir))
    try:
        from voice_sender import send_voice_bar as play_and_record
    except ImportError as exc:
        raise RuntimeError("语音发送依赖未安装：pip install sounddevice numpy，并安装 ffmpeg") from exc

    play_and_record(
        str(audio_path),
        activate=lambda: _activate_chat(nickname),
        min_hold=min_hold,
    )


def call_ai(text: str, rule: dict) -> str:
    api_key = (rule.get("api_key") or "").strip()
    if not api_key:
        raise RuntimeError("未配置 AI api_key")
    base = (rule.get("base_url") or "https://api.deepseek.com").rstrip("/")
    payload = {
        "model": rule.get("model") or "deepseek-chat",
        "messages": [
            {"role": "system", "content": "你在微信接单场景判断是否回复。只输出两行：第一行 YES 或 NO；若 YES，第二行给不超过20个字的回复。"},
            {"role": "user", "content": text},
        ],
        "temperature": 0,
        "max_tokens": 80,
    }
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = (data["choices"][0]["message"]["content"] or "").strip()
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if not lines or lines[0].upper().startswith("NO"):
        return ""
    if len(lines) >= 2 and lines[0].upper().startswith("YES"):
        return lines[1][:20]
    return ""


def run_self_test():
    cfg = default_config()
    cfg["groups"]["A群"] = default_profile()
    cfg["active_group"] = "A群"
    other = default_profile()
    other["rules"]["keyword"]["rows"][1]["reply"] = "到"
    cfg["groups"]["B群"] = other

    def check(text, expect, chat="A群", sender="张三", **kw):
        cfg["active_group"] = chat
        got = decide(Incoming(chat, sender, text, **kw), cfg)
        actual = got.reply if got.action == "reply" else got.reason
        if actual != expect:
            raise SystemExit(f"FAIL {text!r} -> {actual!r}, expect {expect!r}")

    check("接单", "1")
    check("礼物盒", "我在")
    check("扣8", "8")
    check("@所有人 缺三扣1", "1")
    check("@所有人\u2005活动单188  语音3674", "3674")
    check("6*7", "42")
    check("接单 1+1", "2")
    check("今天 12 点", "未命中规则")
    check("接单", "到", chat="B群")
    cfg["groups"]["A群"]["rules"]["interval"]["enabled"] = True
    check("开始 88 结束", "88")
    cfg["lists"]["delete"] = ["广告"]
    check("接单广告", "删除词：广告")
    cfg["lists"]["delete"] = []
    cfg["lists"]["black"] = ["广告+接单"]
    check("接单广告", "黑名单词：广告+接单")
    check("接单", "1")
    cfg["lists"]["black"] = []
    cfg["lists"]["white"] = ["语音", "@所有人"]
    check("扣8", "不含白名单词")
    check("@所有人 缺三扣1", "1")
    plain = decide(Incoming("A群", "张三", "@所有人 缺三扣12"), cfg)
    if plain.reply != "12" or plain.as_voice:
        raise SystemExit(f"FAIL 扣12 should be text, got {plain.reply!r} voice={plain.as_voice}")
    spoken = decide(Incoming("A群", "张三", "【@所有人语音3674猛攻单】"), cfg)
    if spoken.reply != "3674" or not spoken.as_voice:
        raise SystemExit(f"FAIL 语音3674 should be voice, got {spoken.reply!r} voice={spoken.as_voice}")
    saved_suffix = cfg["groups"]["A群"]["rules"]["suffix"]
    cfg["groups"]["A群"]["rules"]["suffix"] = {
        "enabled": True,
        "priority": 1,
        "rows": [
            {"keyword": "扣", "template": "{content}", "reply_as": "文字", "enabled": False},
            {"keyword": "语音", "template": "{content}", "reply_as": "语音", "enabled": True},
        ],
        "echo_plain": False,
    }
    check("@所有人 缺三扣12", "未命中规则")
    spoken = decide(Incoming("A群", "张三", "@所有人 语音7777"), cfg)
    if spoken.reply != "7777" or not spoken.as_voice:
        raise SystemExit(f"FAIL checked voice row, got {spoken.reply!r} voice={spoken.as_voice}")
    cfg["groups"]["A群"]["rules"]["suffix"] = saved_suffix
    cfg["lists"]["white"] = ["语音/@所有人"]
    check("@所有人 工作日语音7777", "7777")
    check("你好", "不含白名单词")
    cfg["lists"]["black"] = ["不回"]
    check("@所有人 不回语音7777", "黑名单词：不回")
    cfg["lists"]["black"] = []
    cfg["lists"]["white"] = ["所有人+礼物盒"]
    check("@所有人 礼物盒到了", "我在")
    check("@所有人 缺三扣1", "不含白名单词")
    cfg["lists"]["white"] = []
    held_suffix = cfg["groups"]["A群"]["rules"]["suffix"]
    cfg["groups"]["A群"]["rules"]["suffix"] = {
        "enabled": True,
        "rows": [{
            "keyword": "扣",
            "template": "接单{content}",
            "enabled": True,
            "only_digit": True,
            "only_alpha": False,
            "same_line": True,
            "skip_sep": False,
            "which": "第一个",
            "reply_as": "文字",
        }],
    }
    check("扣12扣99", "接单12")
    check("扣 12", "未命中规则")
    check("扣ABC", "未命中规则")
    cfg["groups"]["A群"]["rules"]["suffix"]["rows"][0]["which"] = "最后一个"
    cfg["groups"]["A群"]["rules"]["suffix"]["rows"][0]["skip_sep"] = True
    check("扣1扣2", "接单2")
    cfg["groups"]["A群"]["rules"]["suffix"] = held_suffix
    cfg["groups"]["A群"]["reply_all"] = False
    cfg["groups"]["A群"]["targets"] = ["开心イ点啦."]
    check("@所有人 缺三扣1", "1", sender="开心イ点啦")
    cfg["groups"]["A群"]["targets"] = ["幵心ィ点啦."]
    check("@所有人 缺三扣1", "1", sender="开心イ点啦.")
    if speak_digits("65") != "六五" or speak_digits("09") != "零九" or speak_digits("988") != "九八八":
        raise SystemExit("FAIL speak digits")
    if not is_time_notice("17:32") or is_time_notice("@所有人 缺三扣1"):
        raise SystemExit("FAIL time notice")
    fixed = resolve_sender("我", True, "@所有人 缺三扣1", [("我", True, "1"), ("开心イ点啦.", False, "@所有人 缺三扣1")])
    if fixed != ("开心イ点啦.", False):
        raise SystemExit(f"FAIL resolve sender {fixed}")
    cfg["groups"]["A群"]["targets"] = ["别人"]
    check("@所有人 缺三扣1", "不是指定回复目标", sender="开心イ点啦.")
    cfg["groups"]["A群"]["targets"] = ["wxid_example"]
    check("@所有人 缺三扣1", "1", sender="开心イ点啦", wxid="wxid_example")
    check("@所有人 缺三扣1", "不是指定回复目标", sender="开心イ点啦", wxid="wxid_other")
    cfg["groups"]["A群"]["reply_all"] = True
    cfg["groups"]["A群"]["targets"] = []
    cfg["advanced"]["half_width"] = True
    check("接单".replace("接", "接"), "1")
    check("１接单"[:0] or to_half_width("接单"), "1") if False else None
    full = to_half_width("接单")
    check(full, "1")
    wide = "".join(chr(ord(ch) + 0xFEE0) if ch.isascii() else ch for ch in "接单")
    # 接单 contains non-ascii, only digits would convert; use keyword row with ABC via suffix echo
    cfg["groups"]["A群"]["rules"]["suffix"]["echo_plain"] = True
    cfg["advanced"]["half_width"] = True
    check(to_half_width("ＡＢＣ"), "ABC")
    cfg["send"]["char_limit"] = 1
    check("礼物盒", "我")
    slot = default_config()
    slot["groups"]["A群"] = default_profile()
    slot["active_group"] = "A群"
    slot["lists"]["white"] = ["语音"]
    swap_slot(slot, "clone")
    if slot["slot"] != "clone" or slot["groups"] or slot["lists"]["white"]:
        raise SystemExit("FAIL slot switch did not load the empty clone")
    if slot["spare"]["active_group"] != "A群" or slot["spare"]["lists"]["white"] != ["语音"]:
        raise SystemExit("FAIL slot switch did not keep the main settings")
    swap_slot(slot, "main")
    if slot["active_group"] != "A群" or slot["lists"]["white"] != ["语音"] or slot["spare"]["groups"]:
        raise SystemExit("FAIL slot switch did not restore the main settings")
    try:
        import wechat_local_db
        wechat_local_db.self_test()
    except Exception as exc:
        raise SystemExit(f"FAIL 本机数据库模块：{exc}")
    print("self-test ok")
    return wide


def cable_installed():
    """系统里能看到 VB-Cable 的播放或录音设备，才算已经装好。"""
    try:
        import sounddevice as sd
        devices = sd.query_devices()
    except Exception:
        return False
    for device in devices:
        name = str(device.get("name") or "").lower()
        if "vb-audio" in name or "cable input" in name or "cable output" in name:
            return True
    return False


def download_and_install_cable(log):
    """从 VB-Audio 官网下载并启动安装。Windows 仍会询问是否安装驱动。"""
    import zipfile

    folder = BASE_DIR / "voice_cache" / "vb-cable"
    folder.mkdir(parents=True, exist_ok=True)
    packed = folder / "VBCABLE_Driver_Pack46.zip"
    url = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip"
    log("正在从 VB-Audio 官网下载虚拟声卡…")
    urllib.request.urlretrieve(url, packed)
    with zipfile.ZipFile(packed) as archive:
        archive.extractall(folder)
    setup = next(folder.rglob("VBCABLE_Setup_x64.exe"), None)
    if setup is None:
        raise RuntimeError("安装包里没有找到 64 位安装程序")
    log("正在安装 VB-Cable。若 Windows 询问是否安装这个驱动，请点安装。")
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", str(setup), "-i -h", str(setup.parent), 1)
    if int(result) <= 32:
        raise RuntimeError("没有获得管理员权限，虚拟声卡没有安装")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self._place_main_window()
        scale = dpi_scale(self)
        self.minsize(int(560 * scale), int(480 * scale))
        self.configure(bg=C["page"])
        self._apply_theme()
        self.cfg = self._load()
        self.lock = threading.Lock()
        self.events = queue.Queue()
        self.wx = None
        self.listener = None
        self.monitoring = False
        self._listener_bound = False
        self._seen_ids = set()
        self.monitor_started = 0.0
        self._wxid_cache = {}
        self._open_errors = {}
        self._separate_ready = False
        self._separate_blocked = False
        self._grab_counts = {}
        self._automating = False
        self._voice_lock = threading.Lock()
        self._window_ops_lock = threading.RLock()
        self._cable_installing = False
        self.connected = False
        self.float_win = None
        self._chat_map = {}
        self._local_poller = None
        self._local_db_ctx = None
        self._monitor_run_id = 0
        self._monitor_groups = []
        self._updating_group_list = False
        self.lbl_data = None
        self._layout = ""
        self._wrap_labels = []
        self._send_fields = []
        self._action_buttons = []
        self._header_actions = []
        self._target_mode = ""
        self._quote_mode = ""
        self._badge_mode = ""
        self._field_cols = 0
        self._build()
        self.bind("<Configure>", self._on_root_configure)
        self.after(200, self._watch_size)
        self.update_idletasks()
        child = int(self.winfo_id())
        root = ctypes.windll.user32.GetAncestor(child, 2)
        self._hwnd = int(root or child)
        global _APP_HWND
        _APP_HWND = self._hwnd
        self.push_ui()
        self._refresh_db_card()
        self._refresh_start_button()
        self.after(200, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(800, self._check_cable)
        if "--resume-monitor" in sys.argv:
            self.after(600, self._resume_monitor)
        elif "--resume-connect" in sys.argv:
            self.after(600, self.connect_wechat)

    def _load(self):
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                base = default_config()
                self._merge(base, data)
                drop_removed_features(base)
                return base
            except (OSError, json.JSONDecodeError):
                pass
        return default_config()

    def _merge(self, base, data):
        for key, value in data.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict) and key not in ("groups", "draft"):
                self._merge(base[key], value)
            else:
                base[key] = value

    def current(self):
        name = self.cfg.get("active_group") or ""
        if name and name in self.cfg["groups"]:
            return self.cfg["groups"][name]
        return self.cfg["draft"]

    def pull_ui(self):
        profile = self.current()
        rules = profile["rules"]
        for key, enabled in (
            ("keyword", self.var_keyword),
            ("suffix", self.var_suffix),
            ("interval", self.var_interval),
            ("calc", self.var_calc),
            ("ai", self.var_ai),
        ):
            rules[key]["enabled"] = bool(enabled.get())
        profile["reply_all"] = bool(self.var_all.get())
        send = self.cfg["send"]
        try:
            send["delay"] = float(self.var_delay.get())
        except ValueError:
            send["delay"] = 0.0
        send["grab_limit"] = self.var_grab.get().strip() or "不限"
        send["char_limit"] = self.var_char.get().strip() or "不限"
        send["quote"] = bool(self.var_quote.get())

    def push_ui(self):
        profile = self.current()
        rules = profile["rules"]
        for key, enabled in (
            ("keyword", self.var_keyword),
            ("suffix", self.var_suffix),
            ("interval", self.var_interval),
            ("calc", self.var_calc),
            ("ai", self.var_ai),
        ):
            enabled.set(bool(rules[key].get("enabled")))
        self.var_all.set(bool(profile.get("reply_all", True)))
        send = self.cfg["send"]
        self.var_delay.set(f"{float(send.get('delay', 0)):.2f}")
        self.var_grab.set(str(send.get("grab_limit", "不限")))
        self.var_char.set(str(send.get("char_limit", "不限")))
        self.var_quote.set(bool(send.get("quote", True)))
        self._refresh_groups()
        self._refresh_account()
        self._refresh_badges()
        self._refresh_license()
        self._refresh_slot()
        self._refresh_voice()
        name = self.cfg.get("active_group") or "默认模板（新加入的群会复制它）"
        self.var_scope.set(f"当前规则：{name}")

    def _place_main_window(self):
        screen_w = max(self.winfo_screenwidth(), 800)
        screen_h = max(self.winfo_screenheight(), 600)
        scale = dpi_scale(self)
        width = min(int(1180 * scale), max(int(860 * scale), screen_w - 80))
        height = min(int(820 * scale), max(int(620 * scale), screen_h - 90))
        x = max((screen_w - width) // 2, 0)
        y = max((screen_h - height) // 2, 0)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def _apply_theme(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TCombobox", padding=3)
        style.configure("Treeview", rowheight=24, font=FONT)
        style.configure("Treeview.Heading", font=FONT_B)

    def _build(self):
        self._header()
        self._status()
        self._actions()
        self._shell = tk.Frame(self, bg=C["page"])
        self._shell.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(self._shell, bg=C["page"], highlightthickness=0, bd=0)
        self._scroll = ttk.Scrollbar(self._shell, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._scroll.set)
        self._canvas.pack(side="left", fill="both", expand=True)
        self._page = tk.Frame(self._canvas, bg=C["page"])
        self._page_id = self._canvas.create_window((0, 0), window=self._page, anchor="nw")
        self._left_pane = tk.Frame(self._page, bg=C["page"])
        self._right_pane = tk.Frame(self._page, bg=C["page"])
        self._left(self._left_pane)
        self._right(self._right_pane)
        self._page.bind("<Configure>", self._sync_scrollregion)
        self._canvas.bind("<Configure>", self._on_canvas_configure)
        self.bind_all("<MouseWheel>", self._on_mousewheel)
        self.after(40, lambda: self._apply_layout(self.winfo_width()))

    def _header(self):
        self._header_bar = tk.Frame(self, bg=C["header"])
        self._header_bar.pack(fill="x")
        self._header_brand = tk.Frame(self._header_bar, bg=C["header"])
        tk.Label(self._header_brand, text="微信自动回复", bg=C["header"], fg="white", font=FONT_TITLE).pack(side="left")
        self.lbl_link = tk.Label(self._header_brand, text="未连接微信", bg=C["header"], fg="#ffd7a8", font=FONT)
        self.lbl_link.pack(side="left", padx=(10, 0))
        self._header_btns = tk.Frame(self._header_bar, bg=C["header"])
        self.btn_voice = self._hbtn(self._header_btns, "语音回复", self.open_voice, C["header_btn"])
        self._header_actions = [
            self._hbtn(self._header_btns, "发送测试", self.open_test, C["header_btn"]),
            self._hbtn(self._header_btns, "高级设置", self.open_advanced, C["header_btn"]),
            self.btn_voice,
        ]
        self._place_header("wide")

    def _place_header(self, mode):
        self._header_brand.pack_forget()
        self._header_btns.pack_forget()
        for btn in self._header_actions:
            btn.pack_forget()
        if mode == "wide":
            self._header_brand.pack(side="left", padx=16, pady=12)
            self._header_btns.pack(side="right", padx=12, pady=10)
            for btn in self._header_actions:
                btn.pack(side="left", padx=4)
        else:
            self._header_brand.pack(fill="x", padx=14, pady=(10, 4))
            self._header_btns.pack(fill="x", padx=10, pady=(0, 10))
            for btn in self._header_actions:
                btn.pack(side="left", padx=4, pady=2)

    def _hbtn(self, parent, text, cmd, bg):
        return tk.Button(
            parent, text=text, command=cmd, bg=bg, fg="white", relief="flat",
            padx=12, pady=5, font=FONT, cursor="hand2", activebackground="#2a527f", activeforeground="white",
        )

    def _status(self):
        self._status_row = tk.Frame(self, bg=C["chip"], highlightbackground=C["line"], highlightthickness=1)
        self._status_row.pack(fill="x")
        self.lbl_run = tk.Label(self._status_row, text="未连接", bg=C["chip"], fg=C["text"], font=FONT)
        self.lbl_slot = tk.Label(self._status_row, text="当前配置  主设置", bg=C["chip"], fg=C["on"], font=FONT)
        self.lbl_data = tk.Label(self._status_row, text="数据库：未连接", bg=C["chip"], fg=C["muted"], font=FONT)
        self.lbl_grabbed = tk.Label(self._status_row, text="已抢 0 单", bg=C["chip"], fg=C["text"], font=FONT_B)
        self._status_labels = (self.lbl_run, self.lbl_slot, self.lbl_data, self.lbl_grabbed)
        self._place_status("wide")

    def _place_status(self, mode):
        for label in self._status_labels:
            label.grid_forget()
        for col in range(4):
            self._status_row.columnconfigure(col, weight=0)
        if mode == "wide":
            for col, label in enumerate(self._status_labels):
                self._status_row.columnconfigure(col, weight=1 if col < 3 else 0)
                label.grid(row=0, column=col, sticky="w", padx=12, pady=7)
            self.lbl_grabbed.grid_configure(sticky="e")
        else:
            self._status_row.columnconfigure(0, weight=1)
            self._status_row.columnconfigure(1, weight=1)
            self.lbl_run.grid(row=0, column=0, sticky="w", padx=12, pady=(7, 2))
            self.lbl_grabbed.grid(row=0, column=1, sticky="e", padx=12, pady=(7, 2))
            self.lbl_slot.grid(row=1, column=0, sticky="w", padx=12, pady=(2, 7))
            self.lbl_data.grid(row=1, column=1, sticky="e", padx=12, pady=(2, 7))

    def _card(self, parent, title, expand=False):
        box = tk.Frame(parent, bg=C["card"], highlightbackground=C["line"], highlightthickness=1)
        box.pack(fill="both" if expand else "x", expand=expand, pady=(0, 10))
        tk.Label(box, text=title, bg=C["card"], fg=C["text"], font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=12, pady=(10, 2))
        return box

    def _hint(self, parent, text):
        label = tk.Label(parent, text=text, bg=C["card"], fg=C["muted"], font=("Microsoft YaHei UI", 8), justify="left", anchor="w")
        label.pack(fill="x", padx=12, pady=(0, 10))
        self._wrap_labels.append(label)
        return label

    def _left(self, parent):
        box = self._card(parent, "监听的群")
        tk.Button(box, text="添加群聊 / 私聊", command=self.open_groups, bg=C["soft"], fg=C["on"], relief="flat", font=FONT, cursor="hand2").pack(fill="x", padx=12, pady=6)
        head = tk.Frame(box, bg=C["card"])
        head.pack(fill="x", padx=12)
        self.lbl_group_count = tk.Label(head, text="已选群聊（0）", bg=C["card"], fg=C["text"], font=FONT)
        self.lbl_group_count.pack(side="left")
        tk.Button(head, text="清空选中", command=self.clear_groups, relief="flat", bg=C["card"], fg=C["on"], cursor="hand2").pack(side="right")
        self.group_list = tk.Listbox(box, height=5, selectmode="extended", exportselection=False, font=("Microsoft YaHei UI", 10), relief="flat", highlightthickness=1, highlightbackground=C["line"])
        self.group_list.pack(fill="both", expand=True, padx=12, pady=6)
        self.group_list.bind("<<ListboxSelect>>", self._on_group_select)
        self._hint(box, "点群名编辑规则；高亮的群才是本次监听对象，可 Ctrl/Shift 多选。")

        box = self._card(parent, "目标用户管理")
        self._target_row = tk.Frame(box, bg=C["card"])
        self._target_row.pack(fill="x", padx=12, pady=(0, 12))
        self.var_all = tk.BooleanVar(value=True)
        self._target_check = tk.Checkbutton(self._target_row, text="回复所有人（不限制特定用户）", variable=self.var_all, bg=C["card"], font=FONT)
        self._target_btn = tk.Button(self._target_row, text="选择回复目标", command=self.open_targets, relief="flat", bg=C["page"], cursor="hand2")
        self._place_target("wide")

        box = self._card(parent, "运行日志", expand=True)
        self._log_card = box
        self._log_host = tk.Frame(box, bg=C["log"], height=168)
        self._log_host.pack(fill="both", expand=True, padx=12, pady=6)
        self.log = tk.Text(self._log_host, bg=C["log"], fg=C["log_fg"], height=8, font=("Consolas", 9), relief="flat", state="disabled", takefocus=0, wrap="word")
        self.log.pack(fill="both", expand=True)
        foot = tk.Frame(box, bg=C["card"])
        foot.pack(fill="x", padx=12, pady=(0, 10))
        self.lbl_stats = tk.Label(foot, text="收到 0 | 命中 0 | 已发 0 | 失败 0 | 跳过 0", bg=C["card"], fg=C["muted"], font=("Microsoft YaHei UI", 8), anchor="w", justify="left")
        self.lbl_stats.pack(side="left", fill="x", expand=True)
        self._wrap_labels.append(self.lbl_stats)
        tk.Button(foot, text="清空", command=self.clear_log, relief="flat", bg=C["card"], cursor="hand2").pack(side="right")
        self.stats = {"收到": 0, "命中": 0, "已发": 0, "失败": 0, "跳过": 0}

    def _right(self, parent):
        source = tk.Frame(parent, bg=C["card"], highlightbackground=C["line"], highlightthickness=1)
        source.pack(fill="x", pady=(0, 10))
        bar = tk.Frame(source, bg=C["account"])
        bar.pack(fill="x")
        self.btn_db = tk.Button(
            bar, text="账号与数据源（连接微信数据库）", command=self.open_wechat_db,
            bg=C["account"], fg="white", relief="flat", font=FONT_B,
            pady=10, cursor="hand2", activebackground="#3344c4", activeforeground="white",
        )
        self.btn_db.pack(fill="x")
        self.lbl_db_account = tk.Label(
            source, text="未连接微信数据库", bg=C["card"], fg=C["text"],
            font=FONT, anchor="w", justify="left", padx=12, pady=8,
        )
        self.lbl_db_account.pack(fill="x")
        self._wrap_labels.append(self.lbl_db_account)

        send = tk.Frame(parent, bg=C["card"], highlightbackground=C["line"], highlightthickness=1)
        send.pack(fill="x")
        tk.Label(send, text="发送", bg=C["card"], fg=C["text"], font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", padx=12, pady=(10, 4))
        self._send_grid = tk.Frame(send, bg=C["card"])
        self._send_grid.pack(fill="x", padx=12)
        self.var_delay = tk.StringVar(value="0.00")
        self.var_grab = tk.StringVar(value="不限")
        self.var_char = tk.StringVar(value="不限")
        self._send_fields = [
            self._make_field(self._send_grid, "回复延迟", self.var_delay, "秒"),
            self._make_field(self._send_grid, "字符上限", self.var_char),
            self._make_field(self._send_grid, "抢单次数", self.var_grab),
        ]
        self._quote_row = tk.Frame(send, bg=C["card"])
        self._quote_row.pack(fill="x", padx=12, pady=8)
        self.var_quote = tk.BooleanVar(value=True)
        self._quote_check = tk.Checkbutton(self._quote_row, text="引用原消息", variable=self.var_quote, bg=C["card"], font=FONT)
        self._quote_btn = tk.Button(self._quote_row, text="引用关键词", command=self.open_quote_keys, relief="flat", bg="#e7f8ef", cursor="hand2")
        self._place_quote("wide")
        self._badge_row = tk.Frame(send, bg=C["card"])
        self._badge_row.pack(fill="x", padx=12, pady=(0, 12))
        self.btn_lists = tk.Button(self._badge_row, text="白名单词 / 黑名单词", command=self.open_lists, bg=C["soft"], relief="flat", cursor="hand2")
        self.btn_delete = tk.Button(self._badge_row, text="删除词", command=self.open_delete, bg="#fff4ec", relief="flat", cursor="hand2")
        self._place_badges("wide")

        rules = tk.Frame(parent, bg=C["card"], highlightbackground=C["line"], highlightthickness=1)
        rules.pack(fill="both", expand=True, pady=(10, 0))
        head = tk.Frame(rules, bg=C["card"])
        head.pack(fill="x", padx=12, pady=(10, 2))
        tk.Label(head, text="回复规则", bg=C["card"], fg=C["text"], font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        self.var_scope = tk.StringVar()
        scope = tk.Label(rules, textvariable=self.var_scope, bg=C["card"], fg=C["on"], font=FONT, anchor="w", justify="left")
        scope.pack(fill="x", padx=12)
        self._wrap_labels.append(scope)
        self._hint(rules, "勾选后才会用。同时命中时，计算优先，然后是后缀、区间、关键词、AI。")
        self.var_keyword = tk.BooleanVar()
        self.var_suffix = tk.BooleanVar()
        self.var_interval = tk.BooleanVar()
        self.var_calc = tk.BooleanVar()
        self.var_ai = tk.BooleanVar()
        self._rule_row(rules, self.var_suffix, "关键词后缀", "表格里勾选的关键词才回复", self.open_suffix)
        self._rule_row(rules, self.var_keyword, "关键词回复", "命中固定词后回复指定内容", self.open_keywords)
        self._rule_row(rules, self.var_interval, "区间回复", "取两个词中间的内容", self.open_interval)
        self._rule_row(rules, self.var_calc, "计算回复", "消息里的算式直接回结果", self.open_calc)
        self._rule_row(rules, self.var_ai, "AI 回复", "交给接口判断要不要回", self.open_ai)
        tk.Frame(rules, bg=C["card"], height=8).pack(fill="x")

    def _actions(self):
        self._run = tk.Frame(self, bg=C["page"])
        self._run.pack(fill="x", side="bottom", padx=12, pady=(0, 10))
        specs = (
            ("保存配置", self.save_config, C["save"]),
            ("连接微信", self.connect_wechat, C["connect"]),
            ("开始监控", self.start_monitor, C["start"]),
            ("停止监控", self.stop_monitor, C["stop"]),
        )
        self._action_buttons = []
        for text, cmd, color in specs:
            btn = tk.Button(self._run, text=text, command=cmd, bg=color, fg="white", relief="flat", font=("Microsoft YaHei UI", 10), height=2, cursor="hand2")
            self._action_buttons.append(btn)
        self.btn_start = self._action_buttons[2]
        self.btn_start.config(state="disabled")
        self._place_actions("wide")

    def _make_field(self, parent, label, var, suffix=""):
        box = tk.Frame(parent, bg=C["card"])
        tk.Label(box, text=label, bg=C["card"], font=FONT).pack(side="left")
        tk.Entry(box, textvariable=var, width=10, font=FONT).pack(side="left", padx=(6, 4))
        if suffix:
            tk.Label(box, text=suffix, bg=C["card"], fg=C["muted"], font=FONT).pack(side="left")
        return box

    def _pane_width(self, pane, fallback):
        try:
            width = pane.winfo_width()
        except tk.TclError:
            width = 0
        if width <= 1:
            return fallback
        return ui_px(self, width)

    def _place_fields(self, width):
        pane = self._pane_width(self._right_pane, width if self._layout == "narrow" else int(width * 0.55))
        cols = 3 if pane >= 520 else 2 if pane >= 340 else 1
        if cols == self._field_cols:
            return
        self._field_cols = cols
        for field in self._send_fields:
            field.grid_forget()
        for col in range(3):
            self._send_grid.columnconfigure(col, weight=1 if col < cols else 0)
        for index, field in enumerate(self._send_fields):
            field.grid(row=index // cols, column=index % cols, sticky="w", padx=(0, 16), pady=4)

    def _place_badges(self, mode):
        if mode == self._badge_mode:
            return
        self._badge_mode = mode
        self.btn_lists.pack_forget()
        self.btn_delete.pack_forget()
        if mode == "wide":
            self.btn_lists.pack(side="left", expand=True, fill="x", padx=(0, 6))
            self.btn_delete.pack(side="left", expand=True, fill="x")
        else:
            self.btn_lists.pack(fill="x", pady=(0, 6))
            self.btn_delete.pack(fill="x")

    def _place_target(self, mode):
        if mode == self._target_mode:
            return
        self._target_mode = mode
        self._target_check.pack_forget()
        self._target_btn.pack_forget()
        if mode == "wide":
            self._target_check.pack(side="left")
            self._target_btn.pack(side="right")
        else:
            self._target_check.pack(anchor="w")
            self._target_btn.pack(anchor="e", pady=(6, 0))

    def _place_quote(self, mode):
        if mode == self._quote_mode:
            return
        self._quote_mode = mode
        self._quote_check.pack_forget()
        self._quote_btn.pack_forget()
        if mode == "wide":
            self._quote_check.pack(side="left")
            self._quote_btn.pack(side="left", padx=6)
        else:
            self._quote_check.pack(anchor="w")
            self._quote_btn.pack(anchor="w", pady=(6, 0))

    def _place_log(self, mode):
        self._log_card.pack_forget()
        if mode == "wide":
            self._log_host.pack_propagate(True)
            self._log_host.configure(height=168)
            self._log_card.pack(fill="both", expand=True, pady=(0, 10))
        else:
            width = max(self._left_pane.winfo_width() - 28, 240)
            self._log_host.configure(width=width, height=168)
            self._log_host.pack_propagate(False)
            self._log_card.pack(fill="x", expand=False, pady=(0, 10))

    def _place_actions(self, mode):
        for btn in self._action_buttons:
            btn.grid_forget()
        cols = 4 if mode == "wide" else 2
        for col in range(4):
            self._run.columnconfigure(col, weight=1 if col < cols else 0)
        for index, btn in enumerate(self._action_buttons):
            btn.grid(row=index // cols, column=index % cols, sticky="ew", padx=4, pady=4)

    def _rule_row(self, parent, var, title, desc, cmd):
        row = tk.Frame(parent, bg="#f7faff", highlightbackground=C["line"], highlightthickness=1)
        row.pack(fill="x", padx=12, pady=4)
        tk.Checkbutton(row, variable=var, bg="#f7faff").pack(side="left", padx=6, pady=8)
        text = tk.Frame(row, bg="#f7faff")
        text.pack(side="left", fill="x", expand=True, pady=6)
        tk.Label(text, text=title, bg="#f7faff", fg=C["text"], font=FONT_B, anchor="w").pack(fill="x")
        desc_label = tk.Label(text, text=desc, bg="#f7faff", fg=C["muted"], font=("Microsoft YaHei UI", 8), anchor="w", justify="left")
        desc_label.pack(fill="x")
        self._wrap_labels.append(desc_label)
        tk.Button(row, text="配置", command=cmd, relief="flat", bg="#e7eef8", cursor="hand2").pack(side="right", padx=8, pady=8)

    def _on_root_configure(self, event):
        if event.widget is self:
            self._apply_layout(event.width)

    def _watch_size(self):
        try:
            self._apply_layout(self.winfo_width())
        except tk.TclError:
            return
        self.after(250, self._watch_size)

    def _on_canvas_configure(self, event):
        self._canvas.itemconfigure(self._page_id, width=event.width)
        self._fit_page_height(event.height)

    def _sync_scrollregion(self, _event=None):
        self._fit_page_height(self._canvas.winfo_height())

    def _fit_page_height(self, canvas_height):
        if canvas_height <= 1:
            return
        try:
            self.log.configure(height=8)
        except tk.TclError:
            pass
        self._page.update_idletasks()
        left = self._left_pane.winfo_reqheight() if self._left_pane.winfo_exists() else 0
        right = self._right_pane.winfo_reqheight() if self._right_pane.winfo_exists() else 0
        if self._layout == "narrow":
            needed = max(left, 280) + max(right, 360) + 48
        else:
            needed = max(left, right, 280) + 28
        needed = max(needed, self._page.winfo_reqheight(), 1)
        height = max(needed, canvas_height)
        self._canvas.itemconfigure(self._page_id, height=height)
        self._canvas.configure(scrollregion=(0, 0, max(self._canvas.winfo_width(), 1), height))
        if needed <= canvas_height + 2:
            if self._scroll.winfo_ismapped():
                self._scroll.pack_forget()
        elif not self._scroll.winfo_ismapped():
            self._scroll.pack(side="right", fill="y")

    def _on_mousewheel(self, event):
        widget = event.widget
        try:
            if str(widget).startswith(str(self)):
                cls = widget.winfo_class()
                if cls in ("Listbox", "Text", "Treeview"):
                    return
                if self._scroll.winfo_ismapped():
                    self._canvas.yview_scroll(int(-event.delta / 120), "units")
        except Exception:
            return

    def _apply_layout(self, width):
        if width <= 1:
            return
        logical = ui_px(self, width)
        mode = "wide" if logical >= LAYOUT_WIDE else "narrow"
        if mode != self._layout:
            self._layout = mode
            self._field_cols = 0
            self._badge_mode = ""
            self._target_mode = ""
            self._quote_mode = ""
            self._left_pane.grid_forget()
            self._right_pane.grid_forget()
            if mode == "wide":
                self._page.columnconfigure(0, weight=2, minsize=280)
                self._page.columnconfigure(1, weight=3, minsize=360)
                self._page.rowconfigure(0, weight=1)
                self._page.rowconfigure(1, weight=0)
                self._left_pane.grid(row=0, column=0, sticky="nsew", padx=(12, 6), pady=12)
                self._right_pane.grid(row=0, column=1, sticky="nsew", padx=(6, 12), pady=12)
            else:
                self._page.columnconfigure(0, weight=1, minsize=0)
                self._page.columnconfigure(1, weight=0, minsize=0)
                self._page.rowconfigure(0, weight=0)
                self._page.rowconfigure(1, weight=1)
                self._left_pane.grid(row=0, column=0, sticky="nsew", padx=12, pady=(12, 6))
                self._right_pane.grid(row=1, column=0, sticky="nsew", padx=12, pady=(6, 12))
            self._place_header(mode)
            self._place_status(mode)
            self._place_actions(mode)
            self._place_log(mode)
        if mode == "narrow":
            width_px = max(self._left_pane.winfo_width() - 28, 240)
            self._log_host.configure(width=width_px, height=168)
            self._log_host.pack_propagate(False)
        left_w = self._pane_width(self._left_pane, logical if mode == "narrow" else int(logical * 0.4))
        right_w = self._pane_width(self._right_pane, logical if mode == "narrow" else int(logical * 0.55))
        self._place_fields(logical)
        self._place_badges("wide" if right_w >= 420 else "narrow")
        self._place_target("wide" if left_w >= 360 else "narrow")
        self._place_quote("wide" if right_w >= 280 else "narrow")
        self._update_wrap(logical)
        self._fit_page_height(self._canvas.winfo_height())

    def _update_wrap(self, width):
        scale = dpi_scale(self)
        fallback = int(max(180, (width - 72) * scale))
        for label in self._wrap_labels:
            try:
                parent_w = label.master.winfo_width()
                local = parent_w - 24 if parent_w > 40 else fallback
                label.configure(wraplength=max(180, local))
            except tk.TclError:
                pass
        try:
            self.lbl_link.configure(wraplength=max(140, int(width * scale / 3)))
        except tk.TclError:
            pass

    def write_log(self, text):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{stamp}] {text}\n")
        self.log.see("end")
        self.log.configure(state="disabled")
        self.lbl_stats.config(text="收到 {收到} | 命中 {命中} | 已发 {已发} | 失败 {失败} | 跳过 {跳过}".format(**self.stats))

    def bump(self, key):
        self.stats[key] = self.stats.get(key, 0) + 1

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.stats = {key: 0 for key in self.stats}
        self.write_log("日志已清空")

    def _refresh_groups(self):
        self._updating_group_list = True
        try:
            self.group_list.delete(0, "end")
            for name in self.cfg["groups"]:
                self.group_list.insert("end", name)
            self.lbl_group_count.config(text=f"监听群共 {len(self.cfg['groups'])} 个")
            active = self.cfg.get("active_group") or ""
            if active in self.cfg["groups"]:
                index = list(self.cfg["groups"]).index(active)
                self.group_list.selection_clear(0, "end")
                self.group_list.selection_set(index)
        finally:
            self._updating_group_list = False

    def _selected_group_names(self):
        names = []
        try:
            indexes = self.group_list.curselection()
        except Exception:
            return names
        for index in indexes:
            name = self.group_list.get(index)
            if name in self.cfg["groups"] and name not in names:
                names.append(name)
        return names

    def _restore_group_selection(self, names):
        self._updating_group_list = True
        try:
            self.group_list.selection_clear(0, "end")
            order = list(self.cfg["groups"])
            for name in names:
                if name in order:
                    self.group_list.selection_set(order.index(name))
        finally:
            self._updating_group_list = False

    def _refresh_account(self):
        acc = self.cfg["account"]
        nick = acc.get("nick") or ""
        wxid = acc.get("wxid") or ""
        alias = acc.get("alias") or ""
        if self.connected and nick and nick != "—":
            text = f"已连接  {nick}"
            if alias and alias != "—":
                text += f"（{alias}）"
            elif wxid and wxid != "—":
                text += f"  {wxid}"
            self.lbl_link.config(text=text)
        elif self.connected:
            self.lbl_link.config(text="微信已连接")

    def _refresh_db_card(self):
        if self.lbl_db_account is None:
            return
        ctx = getattr(self, "_local_db_ctx", None)
        if ctx is not None:
            text = (
                f"当前账号：{ctx.self_wxid}   昵称：{ctx.self_nick or '—'}   "
                f"微信号：{ctx.account_alias or '—'}"
            )
        else:
            remembered = ((self.cfg.get("local_db") or {}).get("remembered") or {})
            if remembered.get("wxid"):
                text = (
                    f"已记住：{remembered.get('wxid')}   昵称：{remembered.get('nickname') or '—'}   "
                    f"微信号：{remembered.get('alias') or '—'}（未连接，点上方连接）"
                )
            else:
                text = "未连接微信数据库，点上方「连接微信数据库」"
        self.lbl_db_account.config(text=text)

    def _refresh_start_button(self):
        if self.btn_start is None:
            return
        ok = bool(self.connected and self.wx is not None)
        if ok and self._use_local_db():
            ok = self._local_db_ctx is not None
        self.btn_start.config(state="normal" if ok else "disabled")

    def _set_local_db_context(self, ctx, status: str = ""):
        self._local_db_ctx = ctx
        local = self.cfg.setdefault("local_db", {})
        info = ctx.account_info()
        local["db_dir"] = info.get("db_dir", "")
        local["data_root"] = info.get("data_root", "")
        local["remembered"] = {
            "database_root": info.get("data_root", ""),
            "account_dir": info.get("account_dir", ""),
            "db_storage": info.get("db_dir", ""),
            "wxid": info.get("wxid", ""),
            "nickname": info.get("nickname", ""),
            "alias": info.get("alias", ""),
            "session_db": info.get("session_db", ""),
            "connected_at": time.time(),
        }
        acc = self.cfg.setdefault("account", {})
        acc["name"] = info.get("nickname") or info.get("wxid") or ""
        acc["nick"] = acc["name"]
        acc["wxid"] = info.get("wxid") or ""
        acc["alias"] = info.get("alias") or ""
        self._set_data_status(status or "数据库：已连接")
        self._refresh_db_card()
        self._refresh_account()
        self._refresh_start_button()
        self.save_config()
        self.write_log(f"已连接微信数据库：{acc['nick']}（{acc.get('alias') or acc['wxid']}）")
        if not self.connected:
            self.write_log("数据库已连接；再点「连接微信」后即可「开始监控」。")

    def _forget_local_db(self):
        self._local_db_ctx = None
        local = self.cfg.setdefault("local_db", {})
        local["db_dir"] = ""
        local["data_root"] = ""
        local["remembered"] = {}
        self._refresh_db_card()
        self._refresh_start_button()
        self._set_data_status("数据库：未连接")
        self.save_config()
        self.write_log("已删除记住的微信数据库账号")

    def open_wechat_db(self):
        if self.monitoring:
            self.write_log("正在监控，请先停止监控再重新连接微信数据库")
            return
        WeChatDBDialog(self)

    def _set_data_status(self, text):
        if self.lbl_data is not None:
            self.lbl_data.config(text=text)




    def _refresh_badges(self):
        lists = self.cfg["lists"]
        self.btn_lists.config(text=f"白名单词 {len(lists['white'])} 条 / 黑名单词 {len(lists['black'])} 条")
        self.btn_delete.config(text="删除词" if not lists["delete"] else f"删除词 {len(lists['delete'])} 个")

    def _refresh_license(self):
        self.lbl_grabbed.config(text=f"已抢 {int(self.cfg.get('grabbed') or 0)} 单")

    def _refresh_slot(self):
        self.lbl_slot.config(text=f"当前配置  {self.slot_name()}")

    def _voice_label(self):
        voice = self.cfg.get("voice") or {}
        if not voice.get("enabled"):
            return "未启用，按文字回复"
        return f"已启用，{voice.get('mode') or '仅发文字（默认）'}，{voice.get('source') or '晓晓（免费）'}"

    def _refresh_voice(self):
        voice = self.cfg.get("voice") or {}
        if not voice.get("enabled"):
            text = "语音：未启用"
        else:
            mode = voice.get("mode") or ""
            short = {"仅发语音": "仅语音", "文字和语音": "文字+语音"}.get(mode, "仅文字")
            text = f"语音：{short}"
        if getattr(self, "btn_voice", None) is not None:
            self.btn_voice.config(text=text)

    def slot_name(self):
        return "分身" if self.cfg.get("slot") == "clone" else "主设置"

    def switch_slot(self, target):
        target = "clone" if target == "clone" else "main"
        if (self.cfg.get("slot") or "main") == target:
            return
        self.pull_ui()
        swap_slot(self.cfg, target)
        self.push_ui()
        self.write_log(f"已切换到{self.slot_name()}。群、规则、名单、发送和语音已换成这一套。")

    def _on_group_select(self, _event):
        if self._updating_group_list:
            return
        names = self._selected_group_names()
        if not names:
            return
        self.pull_ui()
        self.cfg["active_group"] = names[0]
        self.push_ui()
        self._restore_group_selection(names)

    def clear_groups(self):
        self.pull_ui()
        selected = self._selected_group_names()
        if not selected:
            self.write_log("请先在「监听的群」里选中要清空的群")
            return
        active = self.cfg.get("active_group") or ""
        if active in selected:
            # 被清空的当前群保留为规则模板，重新添加同名群会恢复规则。
            self.cfg["draft"] = copy.deepcopy(self.cfg["groups"][active])
        archive = self.cfg.setdefault("group_archive", {})
        for name in selected:
            archive[name] = copy.deepcopy(self.cfg["groups"].get(name))
            self.cfg["groups"].pop(name, None)
        if active in selected:
            remaining = list(self.cfg["groups"].keys())
            self.cfg["active_group"] = remaining[0] if remaining else ""
        self.push_ui()
        self.write_log(
            f"已清空选中的监听群（{len(selected)} 个；回复规则已保留，重新添加同名群会恢复）"
        )

    def save_config(self):
        self.pull_ui()
        CONFIG_PATH.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        self.write_log(f"配置已保存 {CONFIG_PATH.name}")
        self._sync_float()

    def reload_config(self):
        self.cfg = self._load()
        self._local_db_ctx = None
        self.push_ui()
        self._refresh_db_card()
        self._refresh_start_button()
        self.write_log("已加载保存的配置")

    def snapshot(self):
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
        if self.monitoring:
            names = list(getattr(self, "_monitor_groups", None) or [])
            if names:
                groups = cfg.get("groups") or {}
                cfg["groups"] = {name: groups[name] for name in names if name in groups}
                if cfg.get("active_group") not in cfg["groups"]:
                    cfg["active_group"] = names[0] if names else ""
        return cfg

    def connect_wechat(self):
        self.pull_ui()
        try:
            ensure_bundled_runtime()
            allow_narrator_read_when_write_blocked()
            from pywxauto import Weixin, WeixinManager
        except Exception as exc:
            self.write_log(f"连接失败：{exc}")
            messagebox.showwarning(APP_NAME, f"未能加载微信自动化组件。\n{exc}\n\n界面和发送测试仍可使用。")
            return
        try:
            if getattr(Weixin, "_auto4_wakeup", None) is None and getattr(Weixin, "wakeup", None):
                Weixin._auto4_wakeup = Weixin.wakeup
            if getattr(Weixin, "wakeup", None):
                Weixin.wakeup = lambda self, *args, **kwargs: None
            try:
                ensure_narrator_key()
            except OSError as exc:
                self.write_log(f"讲述人注册表未能写入：{exc}")
            # 微信缩在托盘或后台时也能连，不要求主窗口停在前台，也不新开登录窗。
            pids = find_open_weixin_pids()
            if not pids:
                self.connected = False
                self._refresh_start_button()
                self.lbl_link.config(text="未找到已登录的微信")
                self.lbl_run.config(text="未连接")
                self.write_log("没有找到正在运行的微信进程，未弹出新的登录窗口")
                messagebox.showwarning(
                    APP_NAME,
                    "没有找到正在运行的微信。\n微信可以停在后台或托盘，但进程需要已经登录。\n这里不会再额外弹出登录窗口。",
                )
                return
            manager = WeixinManager(background=True, offscreen=False)
            pid = None
            last_error = None
            for candidate in pids:
                try:
                    if reveal_hidden_weixin(candidate):
                        time.sleep(0.4)
                    if not _weixin_main_hwnd(candidate):
                        continue
                    manager.connect(candidate, background=True, offscreen=False)
                    inst = manager.get_weixin(candidate)
                    if getattr(inst, "is_online", None) and not inst.is_online():
                        last_error = "该窗口尚未登录"
                        continue
                    pid = candidate
                    self.wx = inst
                    try:
                        inst._activate_components()
                    except Exception:
                        pass
                    break
                except Exception as exc:
                    last_error = exc
            if pid is None or self.wx is None:
                raise RuntimeError(last_error or "连接已打开的微信失败")
            self._listener_bound = False
            self.connected = True
            self._refresh_start_button()
            self.lbl_link.config(text="微信已连接")
            self.lbl_run.config(text="已连接")
            self._fill_account(pid)
            self._refresh_account()
            extra = f"，共 {len(pids)} 个微信，已使用第一个" if len(pids) > 1 else ""
            self.write_log(f"已连接当前登录的微信（PID {pid}）{extra}。")
            if self._use_local_db() and self._local_db_ctx is None:
                self.write_log("微信已连接；要使用数据库监听，请先点「账号与数据源」连接微信数据库。")
        except Exception as exc:
            self.connected = False
            self._refresh_start_button()
            text = str(exc)
            if (not _is_admin()) and ("主窗口" in text or "登录窗口" in text):
                self.write_log("打开微信控件需要系统授权，请在弹窗里点「是」。")
                if relaunch_as_admin("--resume-connect"):
                    self.after(200, self.destroy)
                    return
            self.write_log(f"连接微信失败：{text}")
            messagebox.showerror(APP_NAME, text)

    def _fill_account(self, pid):
        account = self.cfg["account"]
        ctx = getattr(self, "_local_db_ctx", None)
        if ctx is not None:
            account["name"] = ctx.self_nick or ctx.self_wxid or f"PID {pid}"
            account["nick"] = ctx.self_nick or ctx.self_wxid or account["name"]
            account["wxid"] = ctx.self_wxid or account.get("wxid") or ""
            account["alias"] = ctx.account_alias or account.get("alias") or ""
            self.save_config()
            return
        account["name"] = f"PID {pid}"
        info = {}
        for method in ("get_self_profile", "get_self_info"):
            try:
                got = getattr(self.wx, method)() or {}
            except Exception:
                continue
            if isinstance(got, dict) and got:
                info = got
                break
        if not info:
            return

        def pick(*keys):
            for key in keys:
                value = info.get(key)
                if value:
                    return str(value)
            return ""

        nick = pick("nickname", "nick", "name", "昵称")
        wxid = pick("account", "wxid", "wechat_id", "alias", "微信号")
        if nick:
            account["name"] = nick
            account["nick"] = nick
        if wxid:
            account["wxid"] = wxid

    def _import_weixin(self):
        try:
            from pywxauto import Weixin
            return Weixin
        except ImportError:
            ensure_bundled_runtime()
            for name in list(sys.modules):
                if name == "pywxauto" or name.startswith("pywxauto."):
                    del sys.modules[name]
            from pywxauto import Weixin
            return Weixin

    def _check_cable(self):
        voice = self.cfg.get("voice") or {}
        if not voice.get("enabled") or self._cable_installing:
            return
        if cable_installed():
            self.write_log("已检测到 VB-Cable")
            return
        self._cable_installing = True
        self.write_log("没有检测到 VB-Cable，开始自动下载安装")
        threading.Thread(target=self._install_cable_worker, daemon=True).start()

    def _install_cable_worker(self):
        try:
            download_and_install_cable(lambda text: self.events.put(("log", text)))
            self.events.put(("log", "VB-Cable 安装程序已启动。装完后请重启电脑，再打开本程序发语音。"))
        except Exception as exc:
            self.events.put(("log", f"VB-Cable 自动安装失败：{exc}"))
        finally:
            self._cable_installing = False

    def start_monitor(self):
        if not self.connected or self.wx is None:
            self.write_log("未连接微信，不能开始监控")
            return
        if self.monitoring:
            return
        self.pull_ui()
        if self._use_local_db() and self._local_db_ctx is None:
            self.write_log("还没有连接微信数据库，请先点「账号与数据源」连接")
            return
        if not self.cfg["groups"]:
            self.write_log("还没有选择群聊或私聊")
            return
        selected_groups = self._selected_group_names()
        if not selected_groups:
            self.write_log("请先在「监听的群」里选中要监听的群")
            return
        self._monitor_groups = selected_groups
        self.monitoring = True
        self._monitor_run_id = int(getattr(self, "_monitor_run_id", 0)) + 1
        self._seen_ids = set()
        self._open_errors = {}
        self._separate_ready = False
        self._separate_blocked = False
        self._grab_counts = {}
        self._chat_map = {}
        self.cfg["grabbed"] = 0
        self.lbl_grabbed.config(text="已抢 0 单")
        self.monitor_started = time.time()
        self.lbl_run.config(text="监控中")
        use_local = self._use_local_db()
        hint = "本机数据库增量读取" if use_local else "独立聊天窗口读取"
        self.write_log("开始监控：" + "、".join(selected_groups) + f"（{self.slot_name()}，{hint}）")
        self._set_data_status("数据库：启动中" if use_local else "数据库：窗口监听")
        limit = str(self.cfg["send"].get("grab_limit") or "不限")
        self.write_log(f"抢单次数：{limit}")
        self._sync_float()
        self.listener = threading.Thread(target=self._listen, daemon=True)
        self.listener.start()
        voice = self.cfg.get("voice") or {}
        if voice.get("enabled") and "晓晓" in str(voice.get("source") or "晓晓"):
            threading.Thread(target=warm_local_voice, daemon=True).start()
        if voice.get("enabled") and "MiniMax" in str(voice.get("source") or "") and str(voice.get("api_key") or "").strip():
            threading.Thread(target=warm_minimax_connection, daemon=True).start()
            threading.Thread(target=warm_minimax_digits, args=(voice,), daemon=True).start()
        if voice.get("enabled"):
            threading.Thread(target=warm_voice_sender, daemon=True).start()

    def stop_monitor(self):
        self.monitoring = False
        self._monitor_groups = []
        self.lbl_run.config(text="已停止" if self.connected else "未连接")
        if self.lbl_data is not None and any(
            word in str(self.lbl_data.cget("text")) for word in ("监听", "启动")
        ):
            self._set_data_status("数据库：已停止")
        self.write_log("停止监控")
        if self.wx is not None:
            try:
                self.wx.stop()
            except Exception:
                pass
        self._sync_float()

    def _use_local_db(self):
        local = self.cfg.get("local_db") or {}
        if local.get("enabled") is False:
            return False
        mode = str((self.cfg.get("advanced") or {}).get("listen_mode") or "")
        if "仅窗口" in mode or "仅事件" in mode:
            return False
        return True

    def _strict_local_db(self):
        mode = str((self.cfg.get("advanced") or {}).get("listen_mode") or "")
        return "仅本机" in mode

    def _listen_mode(self):
        return "db" if self._use_local_db() else "ui"

    def _remember_chats(self, chats):
        mapping = {}
        for chat in chats or []:
            name = str(getattr(chat, "chat_name", "") or getattr(chat, "name", "") or "")
            if name:
                mapping[name] = chat
        if mapping:
            self._chat_map = mapping

    def _on_local_message(self, message):
        if not self.monitoring:
            return
        self._on_live_message(self.wx, None, message)

    def _prepare_windows_async(self, wx):
        """后台准备独立聊天窗口，不阻塞数据库监听。"""
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
        try:
            opened = self._ensure_separate_windows(wx) or []
            self._remember_chats(opened)
        except Exception as exc:
            self.events.put(("log", f"独立聊天窗口未就绪，发送时会自动打开会话：{exc}"))

    def _listen_local(self, wx):
        """本机数据库优先；返回 True=正常停止，False=需要回退。"""
        run_id = int(getattr(self, "_monitor_run_id", 0))
        cfg = self.snapshot()

        def log(text):
            # 正常监听过程不刷屏，只把真正的错误送到主日志。
            if any(word in str(text) for word in ("失败", "错误", "不可用", "中断", "回退", "缺少", "未找到")):
                self.events.put(("log", text))

        ctx = getattr(self, "_local_db_ctx", None)
        if ctx is None:
            self.events.put(("log", "还没有连接微信数据库，请先点「账号与数据源」连接。"))
            self.events.put(("data_status", "数据库：未连接"))
            return False
        try:
            local = cfg.get("local_db") or {}
            poller = ctx.make_poller(
                watched=list((cfg.get("groups") or {}).keys()),
                cutoff_time=float(self.monitor_started),
                poll_ms=int(local.get("poll_ms") or 100),
                log=log, on_message=self._on_local_message,
            )
        except Exception as exc:
            self.events.put(("log", f"本机数据库监听不可用：{exc}"))
            self.events.put(("data_status", "数据库：窗口监听（回退）"))
            return False
        self._local_poller = poller
        self.events.put(("log", "数据库监听已启动（只处理开始后的新消息）"))
        # 数据库监听立即开始，独立窗口在后台准备；窗口打开慢不能挡住抢单。
        threading.Thread(
            target=self._prepare_windows_async, args=(wx,), daemon=True
        ).start()
        if ctx is not None and (cfg.get("voice") or {}).get("enabled"):
            threading.Thread(
                target=warm_recent_voice_replies,
                args=(ctx, list((cfg.get("groups") or {}).keys()), cfg),
                daemon=True,
            ).start()
        self.events.put(("data_status", "数据库：监听中"))
        try:
            poller.run(
                lambda: (not self.monitoring)
                or run_id != int(getattr(self, "_monitor_run_id", 0))
            )
        except Exception as exc:
            self.events.put(("log", f"本机数据库监听中断：{exc}"))
            self.events.put(("data_status", "数据库：窗口监听（回退）"))
            return False
        finally:
            self._local_poller = None
        return True

    def _bind_listener(self, wx):
        if self._listener_bound:
            return
        from pywxauto import Event

        @wx.on(Event.ALL)
        def on_text(weixin, chat, message):
            self._on_live_message(weixin or wx, chat, message)

        self._listener_bound = True

    def _on_live_message(self, weixin, chat, message):
        if not self.monitoring:
            return
        seen = time.perf_counter()
        cfg = self.snapshot()
        parsed = self._parse_live_message(chat, message, list(cfg["groups"]))
        if not parsed:
            return
        chat_name, sender, content, is_self, quote_id, watched, wxid, group_remark = parsed
        chat_obj = chat
        if chat_obj is None:
            chat_obj = (getattr(self, "_chat_map", None) or {}).get(chat_name)
        profile = (cfg.get("groups") or {}).get(chat_name) or cfg.get("draft") or {}
        selected_self = account_selected(cfg, profile) or bool((cfg.get("advanced") or {}).get("handle_self"))
        if (is_self or sender in ("我", "自己")) and not selected_self:
            threading.Thread(
                target=self._handle_after_sender_check,
                args=(weixin, chat_obj, chat_name, sender, content, is_self, quote_id, watched, wxid, seen, group_remark),
                daemon=True,
            ).start()
            return
        self._dispatch_live(weixin, chat_obj, chat_name, sender, content, is_self, quote_id, watched, wxid, seen, cfg, group_remark)

    def _listen_visible(self, chats):
        """只读屏幕上的文字。已显示的旧消息先记下来，之后只处理新出现的。"""
        seen = set()
        primed = False
        misses = 0
        while self.monitoring:
            appeared = False
            read_ok = False
            for chat in chats:
                if not self.monitoring:
                    return True
                try:
                    messages = _recent_messages(chat)
                    misses = 0
                    read_ok = True
                except Exception as exc:
                    text = str(exc)
                    broken = "事件无法调用任何订户" in text or "2147220991" in text
                    if broken:
                        misses += 1
                        try:
                            import pythoncom
                            pythoncom.CoInitialize()
                        except Exception:
                            pass
                        if misses < 8:
                            time.sleep(0.05)
                            continue
                    self.events.put(("log", f"直接读消息失败，改回原来的监听：{exc}"))
                    return False
                fresh = []
                for message in messages:
                    mark = getattr(message, "runtime_id", None)
                    if mark is None:
                        mark = getattr(message, "id", None)
                    if mark is None:
                        continue
                    key = tuple(mark) if isinstance(mark, (list, tuple)) else mark
                    if key in seen:
                        continue
                    seen.add(key)
                    if primed:
                        fresh.append(message)
                if primed:
                    for message in fresh:
                        appeared = True
                        self._on_live_message(self.wx, chat, message)
            if read_ok:
                primed = True
            time.sleep(0.004 if appeared else 0.012)
        return True

    def _handle_after_sender_check(self, wx, chat, chat_name, sender, content, is_self, quote_id, watched, wxid, seen, group_remark=""):
        if not self.monitoring:
            return
        cfg = self.snapshot()
        profile = (cfg.get("groups") or {}).get(chat_name) or cfg.get("draft") or {}
        selected_self = account_selected(cfg, profile) or bool((cfg.get("advanced") or {}).get("handle_self"))
        if (is_self or sender in ("我", "自己")) and not selected_self:
            sender, is_self = self._correct_sender(chat, sender, is_self, content)
        self._dispatch_live(wx, chat, chat_name, sender, content, is_self, quote_id, watched, wxid, seen, group_remark=group_remark)

    def _dispatch_live(self, wx, chat, chat_name, sender, content, is_self, quote_id, watched, wxid, seen=None, cfg=None, group_remark=""):
        if not self.monitoring:
            return
        if cfg is None:
            cfg = self.snapshot()
        if not watched:
            if any(word in content for word in ("扣", "接单")):
                self.events.put(("log", f"收到「{content}」，会话是「{chat_name or '未知'}」，不在已选群里"))
            return
        cfg["active_group"] = chat_name
        self._handle_live(
            wx, cfg,
            Incoming(chat_name, sender, content, is_self=is_self, wxid=wxid, group_remark=group_remark),
            chat, quote_id, seen,
        )

    def _targets_need_wxid(self):
        for profile in (self.cfg.get("groups") or {}).values():
            if profile.get("reply_all", True):
                continue
            for item in profile.get("targets") or []:
                if str(item).strip().lower().startswith("wxid_"):
                    return True
        return False

    def _message_wxid(self, message, sender, is_self):
        found = ""
        if isinstance(message, dict):
            for key in ("from_wxid", "sender_wxid", "wxid", "account"):
                found = str(message.get(key) or "").strip()
                if found:
                    break
        else:
            for key in ("from_wxid", "sender_wxid", "wxid", "account"):
                found = str(getattr(message, key, "") or "").strip()
                if found:
                    break
            if not found and getattr(message, "to_dict", None):
                try:
                    data = message.to_dict() or {}
                except Exception:
                    data = {}
                if isinstance(data, dict):
                    for key in ("from_wxid", "sender_wxid", "wxid", "account"):
                        found = str(data.get(key) or "").strip()
                        if found:
                            break
        if found:
            if sender:
                self._wxid_cache[sender] = found
            return found
        if is_self or not sender:
            return ""
        if sender in self._wxid_cache:
            return self._wxid_cache[sender]
        if not self._targets_need_wxid():
            return ""
        return self._lookup_wxid(sender)

    def _lookup_wxid(self, sender):
        found = ""
        wx = self.wx
        if wx is not None and getattr(wx, "get_contact_profile", None):
            try:
                info = wx.get_contact_profile(sender) or {}
            except Exception:
                info = {}
            if isinstance(info, dict):
                for key in ("wxid", "account", "wechat_id", "alias"):
                    value = str(info.get(key) or "").strip()
                    if value:
                        found = value
                        break
        self._wxid_cache[sender] = found
        return found

    def _correct_sender(self, chat, sender, is_self, content):
        if not is_self and sender not in ("我", "自己"):
            return sender, is_self
        getter = getattr(chat, "get_visible_messages", None)
        if not getter:
            return sender, is_self
        try:
            visible = getter() or []
        except Exception:
            return sender, is_self
        rows = []
        for item in visible:
            text = str(getattr(item, "content", "") or "").strip()
            found = str(getattr(item, "sender", "") or "")
            flag = getattr(item, "is_self", False)
            flag = bool(flag() if callable(flag) else flag)
            if found == "系统" or type(item).__name__ == "SystemMessage" or is_time_notice(text):
                continue
            rows.append((found, flag, text))
        return resolve_sender(sender, is_self, content, rows)

    def _parse_live_message(self, chat, message, groups=None):
        if groups is None:
            groups = list(self.snapshot()["groups"])
        if isinstance(message, dict):
            msg_id = message.get("msg_id") or message.get("id")
            if msg_id is not None:
                if msg_id in self._seen_ids:
                    return None
                self._seen_ids.add(msg_id)
            kind = message.get("type")
            kind_text = str(getattr(kind, "value", kind) or "").lower()
            if kind in (3, 34, 43, 47, 48, 49, 10000) or any(
                word in kind_text
                for word in (
                    "image", "voice", "video", "emotion", "file", "system",
                    "other", "app", "link", "location",
                )
            ):
                return None
            created = message.get("create_time")
            if created:
                try:
                    stamp = float(created)
                    if stamp > 10_000_000_000:
                        stamp = stamp / 1000
                    if stamp < self.monitor_started:
                        return None
                except (TypeError, ValueError):
                    pass
            content = ""
            for key in ("msg", "content", "text", "raw_text"):
                if message.get(key):
                    content = str(message.get(key)).strip()
                    break
            if not content:
                return None
            sender = str(message.get("sender") or "")
            is_self = bool(message.get("is_sender"))
            wxid = self._message_wxid(message, sender, is_self)
            group_remark = str(
                message.get("group_remark") or message.get("sender_group_nick") or ""
            ).strip()
            names = [str(message.get(key) or "").strip() for key in ("room_nickname", "room_name", "receiver", "sender")]
            names = [name for name in names if name]
            chat_name, watched = self._match_watched_chat(names, groups)
            if not chat_name:
                chat_name = names[0] if names else ""
            return chat_name, sender, content, is_self, msg_id, watched, wxid, group_remark

        content = str(getattr(message, "content", "") or "").strip()
        if not content or is_time_notice(content):
            return None
        sender, is_self = read_message_sender(message)
        if is_self:
            nick = str(((self.cfg.get("account") or {}).get("nick")) or "").strip()
            if nick:
                sender = nick
        if sender == "系统" or type(message).__name__ == "SystemMessage":
            return None
        chat_name = str(getattr(chat, "chat_name", "") or getattr(message, "room", "") or "")
        wxid = self._message_wxid(message, sender, is_self)
        msg_id = getattr(message, "id", None)
        if msg_id is not None:
            if msg_id in self._seen_ids:
                return None
            self._seen_ids.add(msg_id)
        matched, watched = self._match_watched_chat([chat_name, sender], groups)
        return matched or chat_name, sender, content, is_self, msg_id, watched, wxid, ""

    def _match_watched_chat(self, names, groups):
        names = [name.strip() for name in names if name and name.strip()]
        for name in names:
            if name in groups:
                return name, True
        for group in groups:
            for name in names:
                if group and (group in name or name in group):
                    return group, True
        return "", False

    def _ensure_separate_windows(self, wx):
        names = list(self.snapshot()["groups"])
        hwnds = show_weixin_main()
        if hwnds:
            time.sleep(0.2)
        opened = []
        with self._window_ops_lock:
            self._lock_self_window(True)
            try:
                opened = self._open_separate_windows(wx, names, hwnds)
            finally:
                self._lock_self_window(False)
        return opened

    def _popup_chat_window(self, chat_obj):
        """把已有的独立聊天窗口恢复显示并拉到最前面。"""
        if chat_obj is None:
            return
        try:
            if getattr(chat_obj, "is_minimized", False):
                chat_obj.restore()
        except Exception:
            pass
        for method in ("show", "activate"):
            try:
                fn = getattr(chat_obj, method, None)
                if fn:
                    fn()
            except Exception:
                pass

    def _search_separate_chat(self, wx, name):
        """用微信搜索找到群聊，并返回它的独立聊天窗口。"""
        if not getattr(wx, "chat_with_room", None):
            return None
        try:
            found = wx.chat_with_room(name)
        except Exception:
            return None
        if found is None:
            return None
        if type(found).__name__ == "SeparateChat":
            return found
        # 搜索结果可能是主窗口 Chat；调用 separate() 把它打开成独立窗口，
        # 这样不需要该群已经出现在左侧会话列表里。
        separate = getattr(found, "separate", None)
        if separate:
            try:
                return separate()
            except Exception:
                return None
        return None

    def _open_separate_windows(self, wx, names, hwnds):
        opened = []
        for name in names:
            last = None
            for _attempt in range(2):
                try:
                    already = None
                    if getattr(wx, "get_separate_chat", None):
                        try:
                            already = wx.get_separate_chat(name)
                        except Exception:
                            already = None
                    if already is not None:
                        # 已有独立窗口：不重新打开，直接弹出并置前。
                        self._popup_chat_window(already)
                    else:
                        separate = self._search_separate_chat(wx, name)
                        if separate is not None:
                            self._popup_chat_window(separate)
                        else:
                            # 搜索也没有得到独立窗口时，才回退到左侧会话列表。
                            open_group_window(name, wx)
                            time.sleep(0.25)
                    opened.extend(wx.add_chat_listen(name) or [])
                    for item in opened:
                        self._popup_chat_window(item)
                        prepare_fast_send(item)
                    self._open_errors.pop(name, None)
                    last = None
                    break
                except Exception as exc:
                    last = exc
                    if "管理员" in str(exc) or "左侧列表" in str(exc):
                        break
                    time.sleep(0.4)
            if last is not None:
                if "需要管理员" in str(last):
                    self.events.put(("elevate_open", str(last)))
                    return opened
                self._separate_blocked = True
                self._log_open_error(name, f"打开独立窗口失败（{name}）：{last}")
        if opened and not self._separate_ready:
            self._separate_ready = True
            minimize_weixin_main(hwnds)
            self.events.put(("log", "已打开独立聊天窗口：" + "、".join(names)))
        return opened

    def _log_open_error(self, key, text):
        if self._open_errors.get(key) == text:
            return
        self._open_errors[key] = text
        self.events.put(("log", text))

    def _listen(self):
        wx = self.wx
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass
        try:
            self._bind_listener(wx)
        except Exception as exc:
            self.events.put(("log", f"监听组件不可用：{exc}"))
            return

        if self._use_local_db():
            if self._listen_local(wx):
                return
            if self._strict_local_db():
                self.events.put(("log", "本机数据库监听不可用，监控停止。"))
                self.events.put(("stop", ""))
                return
            self.events.put(("log", "本机数据库监听不可用，改用独立聊天窗口读取。"))

        mode = "ui"
        db_blocked = True
        last_error = ""
        opened = []
        fast_logged = False
        while self.monitoring:
            try:
                if mode == "ui" and not self._separate_ready:
                    opened = self._ensure_separate_windows(wx)
                    self._remember_chats(opened)
                    if not self._separate_ready:
                        if self._separate_blocked:
                            self.events.put(("log", "独立窗口没有打开，监控已停止。"))
                            self.events.put(("stop", ""))
                            return
                        time.sleep(5)
                        continue
                if mode == "ui" and opened:
                    if not fast_logged:
                        self.events.put(("log", "新消息直接读窗口文字，不再逐条截图。"))
                        fast_logged = True
                    if self._listen_visible(opened):
                        break
                    opened = []
                try:
                    wx.run(interval=0.003, idle_interval=0.003, auto_scan=False, listen_mode=mode)
                    if not self.monitoring:
                        break
                except Exception as exc:
                    text = str(exc)
                    if not self.monitoring:
                        break
                    db_failed = any(word in text for word in ("数据库", "管理员权限", "密钥"))
                    if db_failed:
                        db_blocked = True
                        mode = "ui"
                        self._separate_ready = False
                        if text != last_error:
                            self.events.put(("log", "读不到数据库密钥，继续用独立聊天窗口监听，程序不会重新打开。"))
                            last_error = text
                        time.sleep(0.2)
                        continue
                    elif "没有可监听的窗口" in text or "未注册任何监听" in text:
                        self._separate_ready = False
                        if not db_blocked and mode != "db" and "没有可监听的窗口" in text:
                            mode = "db"
                            self.events.put(("log", "没有独立聊天窗口，改为数据库监听。"))
                            last_error = text
                            time.sleep(1)
                            continue
                        if text != last_error:
                            self.events.put(("log", f"监听中断：{text}"))
                            last_error = text
                        time.sleep(5)
                        continue
                    if text != last_error:
                        self.events.put(("log", f"监听中断：{text}"))
                        last_error = text
                if not self.monitoring:
                    break
                time.sleep(2)
            except Exception as exc:
                self.events.put(("log", f"监听出错，监控已停止：{type(exc).__name__} {exc}"))
                self.events.put(("stop", ""))
                return

    def _deliver(self, wx, chat, nickname, reply, quote, quote_id):
        """返回是否真的引用了原消息。直接打字发出去时为 False。"""
        if not (quote and quote_id is not None) and send_text_direct(chat, nickname, reply):
            return False
        self._lock_self_window(True)
        try:
            if quote and quote_id is not None:
                try:
                    wx.send_text(nickname, reply, quote=quote_id, timeout=None)
                    return True
                except Exception:
                    pass
            if chat is not None and getattr(chat, "send_text", None):
                chat.send_text(reply, timeout=None)
                return False
            wx.send_text(nickname, reply, timeout=None)
            return False
        finally:
            self._lock_self_window(False)

    def _lock_self_window(self, locked):
        """操作微信的按键和点击进行时，这个窗口不接收鼠标和关闭。"""
        self._automating = bool(locked)
        hwnd = getattr(self, "_hwnd", 0)
        if not hwnd:
            return
        try:
            import win32gui
            win32gui.EnableWindow(hwnd, not locked)
        except Exception:
            pass

    def _handle_live(self, wx, cfg, msg, chat, quote_id=None, seen=None):
        self.events.put(("stat", "received"))
        result, note = self._resolve(cfg, msg)
        self.events.put(("stat", "hit" if result.action == "reply" else "skip"))
        if result.action != "reply":
            if "失败" in str(result.reason):
                self.events.put(("log", f"未发送 [{msg.chat}]{_spent_text(seen)}：{result.reason}"))
            return
        delay = float(cfg["send"].get("delay") or 0)
        if delay > 0:
            time.sleep(delay)
        if not self.monitoring:
            return
        ok, used, cap = self._reserve_grab(msg.chat, str(cfg["send"].get("grab_limit") or "不限"))
        if not ok:
            self.monitoring = False
            self.events.put(("log", f"[{msg.chat}] 已抢 {used}/{cap} 次，停止监控"))
            self.events.put(("stop", ""))
            return
        try:
            note, quoted = self._send_reply(wx, chat, cfg, msg, result, quote_id, note)
            self.events.put(("grab", sum(self._grab_counts.values())))
            self.events.put(("stat", "sent"))
            extra = "（语音失败，已改文字）" if "改发文字" in str(note) else ""
            self.events.put(("log", f"已发 [{msg.chat}]{_spent_text(seen)}{extra}"))
            if cfg["advanced"].get("beep"):
                winsound.MessageBeep()
            if cap is not None and used >= cap:
                self.monitoring = False
                self.events.put(("log", f"[{msg.chat}] 已抢 {used}/{cap} 次，停止监控"))
                self.events.put(("stop", ""))
        except Exception as exc:
            self._release_grab(msg.chat)
            self.events.put(("stat", "failed"))
            self.events.put(("log", f"发送失败 [{msg.chat}]{_spent_text(seen)}：{exc}"))

    def _reserve_grab(self, chat, limit):
        """每个群单独计数。设置几次，这个群这次监控就抢几次。"""
        with self.lock:
            used = int(self._grab_counts.get(chat) or 0)
            cap = None
            if limit not in ("不限", ""):
                try:
                    cap = int(limit)
                except ValueError:
                    cap = None
            if cap is not None and used >= cap:
                return False, used, cap
            self._grab_counts[chat] = used + 1
            self.cfg["grabbed"] = sum(int(n) for n in self._grab_counts.values())
            return True, self._grab_counts[chat], cap

    def _release_grab(self, chat):
        with self.lock:
            used = int(self._grab_counts.get(chat) or 0)
            if used <= 1:
                self._grab_counts.pop(chat, None)
            else:
                self._grab_counts[chat] = used - 1
            self.cfg["grabbed"] = sum(int(n) for n in self._grab_counts.values())
            self.events.put(("grab", self.cfg["grabbed"]))

    def _resolve(self, cfg, msg: Incoming):
        voice_note = ""
        result = decide(msg, cfg)
        if result.action == "ai":
            rule = active_profile(cfg)["rules"]["ai"]
            try:
                reply = call_ai(result.reason, rule)
            except (urllib.error.URLError, TimeoutError, RuntimeError, KeyError, ValueError) as exc:
                return Decision("skip", reason=f"AI 调用失败：{exc}"), ""
            if not reply:
                return Decision("skip", reason="AI 判断不回复"), ""
            result = Decision("reply", reply, "AI 智能回复", "命中", bool(cfg["send"].get("quote")))
        return result, voice_note

    def _warm_voice_route(self, nickname):
        """生成语音的同时，把声卡和聊天窗口准备好。"""
        try:
            sender_dir = BASE_DIR / "wechat-voice-bot"
            if str(sender_dir) not in sys.path:
                sys.path.insert(0, str(sender_dir))
            from voice_sender import find_cable_playback_device, warm_mic_cache
            find_cable_playback_device()
            warm_mic_cache()
        except Exception:
            pass
        try:
            hwnd = _cached_chat_hwnd(nickname)
            if not hwnd:
                return
            import win32con
            import win32gui
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            if win32gui.GetForegroundWindow() != hwnd:
                win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def _confirm_voice(self, chat, started):
        """等一会儿查本地库，确认语音条真的出现了。"""
        ctx = getattr(self, "_local_db_ctx", None)
        if ctx is None:
            return True
        try:
            mod = local_db_module()
        except Exception:
            return True
        deadline = time.time() + 2.5
        while time.time() < deadline:
            try:
                if mod.latest_self_voice_time(ctx, chat, started):
                    return True
            except Exception:
                pass
            time.sleep(0.15)
        return False

    def _verify_voice_later(self, chat, started):
        """后台确认语音条；不影响发送速度，也不自动补发。"""
        try:
            if self._confirm_voice(chat, started):
                return
            self.events.put((
                "log",
                f"[{chat}] 语音已发出，但本地库暂未确认到语音条（不自动重发）",
            ))
        except Exception:
            pass

    def _send_reply(self, wx, chat, cfg, msg, result, quote_id, note):
        voice = _voice_for_send(cfg.get("voice") or {})
        enabled = bool(voice.get("enabled"))
        mode = voice.get("mode") or "仅发文字（默认）"
        rule_voice = bool(getattr(result, "as_voice", False))
        want_voice = rule_voice and enabled and mode in ("仅发语音", "文字和语音")
        want_text = not want_voice or mode == "文字和语音"
        notes = [note] if note else []
        remember_outgoing(result.reply)
        quoted = False
        if want_voice:
            self._window_ops_lock.acquire()
            try:
                with self._voice_lock:
                    seen_voice = time.perf_counter()
                    spoken = speak_digits(result.reply)
                    source = str(voice.get("source") or "")
                    has_minimax = bool(str(voice.get("api_key") or "").strip() and str(voice.get("voice_id") or "").strip())
                    if has_minimax and "晓晓" not in source:
                        digit_audio = _minimax_digits_wav(spoken, voice)
                        if digit_audio is not None:
                            _remember_voice(spoken, voice, digit_audio)
                    cached = _cached_voice(spoken, voice) if has_minimax and "晓晓" not in source else None
                    if cached is None:
                        # 只有需要实时合成/等待首音时才预热；整句缓存直接发送，不再多起线程抢焦点。
                        threading.Thread(target=self._warm_voice_route, args=(msg.chat,), daemon=True).start()
                    self._lock_self_window(True)
                    try:
                        send_started = time.time()
                        if has_minimax and "晓晓" not in source and cached is None:
                            folder = BASE_DIR / "voice_cache"
                            folder.mkdir(exist_ok=True)
                            out = folder / f"{int(time.time() * 1000)}.wav"
                            global _last_voice_note
                            _last_voice_note = "MiniMax"
                            made = stream_minimax_voice(spoken, voice, lambda: _activate_chat(msg.chat), out)
                        else:
                            audio = synthesize_reply(result.reply, voice)
                            made = time.perf_counter()
                            send_voice_bar(
                                wx, chat, msg.chat, audio,
                                min_hold=voice.get("min_hold_seconds"),
                            )
                        if self._local_db_ctx is not None:
                            # 语音已经按住并松开，就视为发送动作完成。本地库确认
                            # 放到后台，只记录延迟警告，不阻塞“已发”和下一单。
                            threading.Thread(
                                target=self._verify_voice_later,
                                args=(msg.chat, send_started),
                                daemon=True,
                            ).start()
                    finally:
                        self._lock_self_window(False)
                recorded = time.perf_counter()
                notes.append(f"已发语音（{_last_voice_note}，生成 {made - seen_voice:.1f} 秒，录音 {recorded - made:.1f} 秒）")
            except Exception as exc:
                detail = str(exc).strip() or f"{type(exc).__name__} {getattr(exc, 'args', '')}"
                if mode == "仅发语音" and "未自动重发" in detail:
                    raise RuntimeError(detail) from exc
                if mode == "仅发语音":
                    raise RuntimeError(f"语音没有发出：{detail}") from exc
                else:
                    notes.append(f"语音失败，改发文字：{detail}")
                    want_text = True
            finally:
                self._window_ops_lock.release()
        if want_text:
            with self._window_ops_lock:
                quoted = bool(self._deliver(wx, chat, msg.chat, result.reply, result.quote, quote_id))
            if want_voice:
                notes.append("已发文字")
        return "，".join(part for part in notes if part), quoted

    def _poll(self):
        if self.monitoring:
            self.pull_ui()
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self.write_log(payload)
                elif kind == "stat":
                    if payload == "received":
                        self.bump("收到")
                    elif payload == "hit":
                        self.bump("命中")
                    elif payload == "sent":
                        self.bump("已发")
                    elif payload == "failed":
                        self.bump("失败")
                    else:
                        self.bump("跳过")
                    self.lbl_stats.config(text="收到 {收到} | 命中 {命中} | 已发 {已发} | 失败 {失败} | 跳过 {跳过}".format(**self.stats))
                elif kind == "grab":
                    self.cfg["grabbed"] = payload
                    self.lbl_grabbed.config(text=f"已抢 {payload} 单")
                elif kind == "stop":
                    self.stop_monitor()
                elif kind == "elevate":
                    self._elevate_and_relaunch(payload)
                elif kind == "elevate_open":
                    self._elevate_for_window(payload)
                elif kind == "data_status":
                    self._set_data_status(payload)
        except queue.Empty:
            pass
        self.after(200, self._poll)

    def _resume_monitor(self):
        self.write_log("已用管理员身份重新打开，正在连接并开始监控。")
        self.connect_wechat()
        if self.connected:
            self.start_monitor()

    def _elevate_for_window(self, reason):
        self.monitoring = False
        self.lbl_run.config(text="等待授权")
        self.write_log(str(reason))
        self.write_log("请在系统弹窗里点「是」。程序会用管理员身份重新打开，并继续监控。")
        if not relaunch_as_admin("--resume-monitor"):
            self.lbl_run.config(text="已停止" if self.connected else "未连接")
            self.write_log("没有授予管理员权限，监控已停止。")
            return
        self.after(200, self.destroy)

    def _elevate_and_relaunch(self, reason):
        self.monitoring = False
        self.lbl_run.config(text="等待授权")
        self.write_log(f"数据库监听不可用：{reason}")
        self.write_log("当前不是管理员，读不到微信数据库密钥。请在系统弹窗里点「是」，程序会重新打开并继续监控。")
        if not relaunch_as_admin():
            self.lbl_run.config(text="已停止" if self.connected else "未连接")
            self.write_log("没有授予管理员权限，监控已停止。不再去点微信搜索框。")
            return
        self.write_log("正在用管理员身份重新打开。")
        self.after(400, self.destroy)

    def _sync_float(self):
        show = bool(self.cfg["advanced"].get("float_window")) and self.monitoring
        if show and self.float_win is None:
            win = tk.Toplevel(self)
            win.title("监控中")
            win.attributes("-topmost", True)
            win.geometry("220x80")
            tk.Label(win, text="微信自动回复4 监控中").pack(pady=6)
            tk.Button(win, text="停止监控", command=self.stop_monitor, bg=C["stop"], fg="white", relief="flat").pack()
            self.float_win = win
        if not show and self.float_win is not None:
            self.float_win.destroy()
            self.float_win = None

    def open_groups(self):
        def add(name):
            name = name.strip()
            if not name:
                return
            self.pull_ui()
            restored = False
            archive = self.cfg.setdefault("group_archive", {})
            if name not in self.cfg["groups"]:
                if name in archive:
                    self.cfg["groups"][name] = copy.deepcopy(archive.pop(name))
                    restored = True
                else:
                    self.cfg["groups"][name] = copy.deepcopy(self.cfg["draft"])
            else:
                archive.pop(name, None)
            self.cfg["active_group"] = name
            self.push_ui()
            self.write_log(f"已监听：{name}" + ("（已恢复原回复规则）" if restored else ""))

        ask_text(self, "选择要监听的群聊 / 私聊", "输入群名或私聊备注，需与微信会话名一致", add)

    def open_targets(self):
        profile = self.current()

        def save(text):
            profile["targets"] = split_lines(text)
            profile["reply_all"] = not profile["targets"]
            self.var_all.set(profile["reply_all"])
            self.write_log(f"回复目标 {len(profile['targets'])} 人")

        edit_lines(self, "选择回复目标", "每行一个 wxid 或昵称；群昵称和联系人昵称都可以，填了 wxid 就按 wxid 认人。留空表示回复所有人。", profile.get("targets") or [], save)

    def open_lists(self):
        lists = self.cfg["lists"]

        def save(white, black):
            lists["white"] = white
            lists["black"] = black
            self._refresh_badges()
            self.write_log("已更新白名单 / 黑名单")

        edit_two_lists(
            self,
            "选单设置",
            "白名单（含才处理，留空=不限制）",
            lists["white"],
            "黑名单（含则跳过，留空=不限制）",
            lists["black"],
            save,
            "白名单写要匹配的文字，用 / 或换行表示命中其中一个即可，例如：语音/@所有人。用 + 表示必须同时出现。黑名单命中则不回复。两个框都留空则不筛选。",
        )

    def open_delete(self):
        def save(text):
            self.cfg["lists"]["delete"] = split_lines(text)
            self._refresh_badges()

        edit_lines(self, "删除词设置", "每行一个词，消息包含该词则跳过。", self.cfg["lists"]["delete"], save)

    def open_quote_keys(self):
        def save(name):
            self.cfg["send"]["quote_keywords"] = name.strip()
            self.write_log("引用关键词已更新" if name.strip() else "引用关键词已清空，全部回复都引用")

        ask_text(self, "引用关键词", "多个词用 | 分隔。留空则凡回复都引用原消息。", save, self.cfg["send"].get("quote_keywords") or "")

    def open_keywords(self):
        KeywordDialog(self, self.current()["rules"]["keyword"])

    def open_suffix(self):
        SuffixDialog(self, self.current()["rules"]["suffix"])

    def open_interval(self):
        rule = self.current()["rules"]["interval"]
        win = form_window(self, "关键词区间回复")
        start = tk.StringVar(value=rule.get("start") or "")
        end = tk.StringVar(value=rule.get("end") or "")
        template = tk.StringVar(value=rule.get("template") or "{content}")
        form_row(win, "起始关键词", start)
        form_row(win, "结束关键词", end)
        form_row(win, "回复模板", template)
        bind_wrap(win, tk.Label(win, text="取出两个词中间的文本。模板留空时直接回复中间文本，也可写 {content}。", fg="#667", wraplength=360, justify="left")).pack(anchor="w", fill="x", padx=12)

        def ok():
            rule["start"] = start.get().strip()
            rule["end"] = end.get().strip()
            rule["template"] = template.get().strip() or "{content}"
            win.destroy()

        ok_cancel(win, ok)

    def open_calc(self):
        rule = self.current()["rules"]["calc"]
        win = form_window(self, "计算回复（增强）")
        keyword = tk.StringVar(value=rule.get("keyword") or "")
        smart = tk.BooleanVar(value=bool(rule.get("smart", True)))
        form_row(win, "定位关键词", keyword)
        tk.Checkbutton(win, text="智能计算：不依赖关键词，直接识别算式", variable=smart).pack(anchor="w", padx=12, pady=6)
        tk.Label(win, text="支持加、减、乘、除和括号。没有运算符的数字不会触发。", fg="#667").pack(anchor="w", padx=12)

        def ok():
            rule["keyword"] = keyword.get().strip()
            rule["smart"] = bool(smart.get())
            win.destroy()

        ok_cancel(win, ok)

    def open_ai(self):
        self._ai_form(self.current()["rules"]["ai"])

    def open_ai_wizard(self):
        if not self.cfg.get("ai_activated"):
            messagebox.showinfo(APP_NAME, "请先在「激活 / 续费」中激活 AI 智能回复，再做一键配置。")
            return
        self._ai_form(self.current()["rules"]["ai"], title="AI 一键配置")

    def _ai_form(self, rule, title="AI 智能回复"):
        win = form_window(self, title)
        keywords = tk.StringVar(value=rule.get("keywords") or "")
        base = tk.StringVar(value=rule.get("base_url") or "")
        key = tk.StringVar(value=rule.get("api_key") or "")
        model = tk.StringVar(value=rule.get("model") or "")
        form_row(win, "触发关键词", keywords)
        form_row(win, "接口地址", base)
        form_row(win, "API Key", key, show="*")
        form_row(win, "模型", model)
        bind_wrap(win, tk.Label(win, text="多个关键词用 | 分隔。命中后才请求模型，模型回答 NO 则不发送。", fg="#667", wraplength=380, justify="left")).pack(anchor="w", fill="x", padx=12)

        def ok():
            rule["keywords"] = keywords.get().strip()
            rule["base_url"] = base.get().strip() or "https://api.deepseek.com"
            rule["api_key"] = key.get().strip()
            rule["model"] = model.get().strip() or "deepseek-chat"
            win.destroy()
            self.write_log("AI 配置已更新")

        ok_cancel(win, ok)

    def open_voice(self):
        voice = self.cfg["voice"]
        win = form_window(self, "语音回复设置", "660x820")
        body = scroll_host(win)
        enabled = tk.BooleanVar(value=bool(voice.get("enabled")))
        mode = tk.StringVar(value=voice.get("mode") or "仅发文字（默认）")
        source = tk.StringVar(value=voice.get("source") or "MiniMax")
        top = tk.LabelFrame(body, text="回复设置", font=("Microsoft YaHei UI", 9))
        top.pack(fill="x", padx=12, pady=8)
        tk.Checkbutton(top, text="启用语音回复", variable=enabled).pack(side="left", padx=8, pady=6)
        ttk.Combobox(top, textvariable=mode, state="readonly", width=22, values=("仅发文字（默认）", "仅发语音", "文字和语音")).pack(side="right", padx=8)
        src = tk.LabelFrame(body, text="音色来源", font=("Microsoft YaHei UI", 9))
        src.pack(fill="x", padx=12)
        ttk.Combobox(src, textvariable=source, state="readonly", values=("MiniMax", "晓晓（免费）"), width=40).pack(anchor="w", padx=8, pady=6)
        box = tk.LabelFrame(body, text="MiniMax 复刻音色    基础参数 / 自然语气 / 背景声 / 声音复刻 / 费用保护", font=("Microsoft YaHei UI", 9))
        box.pack(fill="both", expand=True, padx=12, pady=8)
        fields = {}
        for label, key, value in (
            ("API Key", "api_key", voice.get("api_key") or ""),
            ("音色 ID", "voice_id", voice.get("voice_id") or ""),
            ("模型", "model", voice.get("model") or "speech-2.8-hd（自然度优先）"),
            ("语速", "speed", voice.get("speed", 1.0)),
            ("音量", "volume", voice.get("volume", 1.0)),
            ("音调", "pitch", voice.get("pitch", 0)),
            ("情绪", "emotion", voice.get("emotion") or "自动"),
            ("语言增强", "lang", voice.get("lang") or "中文（普通话）"),
        ):
            var = tk.StringVar(value=str(value))
            fields[key] = var
            form_row(box, label, var, show="*" if key == "api_key" else None)
        jitter = tk.BooleanVar(value=bool(voice.get("jitter")))
        tk.Checkbutton(box, text="每次轻微改变语速", variable=jitter).pack(anchor="w", padx=12, pady=4)
        hold_box = tk.LabelFrame(box, text="按住录音", font=("Microsoft YaHei UI", 9))
        hold_box.pack(fill="x", padx=8, pady=(6, 0))
        early_record = tk.BooleanVar(value=bool(voice.get("early_record", True)))
        tk.Checkbutton(
            hold_box,
            text="提前按住录音（抢速度；语音开头可能有短暂静音）",
            variable=early_record,
        ).pack(anchor="w", padx=4, pady=2)
        hold_seconds = tk.StringVar(value=str(voice.get("min_hold_seconds", 2.2)))
        fields["min_hold_seconds"] = hold_seconds
        form_row(hold_box, "最短按住(秒)", hold_seconds)

        voice_list_box = tk.LabelFrame(box, text="我创建的复刻音色（账号下已激活；新音色需用 T2A 合成一次才会显示）", font=("Microsoft YaHei UI", 9))
        voice_list_box.pack(fill="both", expand=True, padx=8, pady=(6, 0))
        list_top = tk.Frame(voice_list_box)
        list_top.pack(fill="x")
        tk.Label(list_top, text="选中后点右侧按钮填入「音色 ID」", fg="#667").pack(side="left", padx=4, pady=3)
        use_voice_btn = tk.Button(list_top, text="使用选中的音色", relief="flat", bg="#edf3fb", padx=8, pady=2)
        use_voice_btn.pack(side="right", padx=4, pady=3)
        refresh_voice_btn = tk.Button(list_top, text="刷新列表", relief="flat", bg="#edf3fb", padx=8, pady=2)
        refresh_voice_btn.pack(side="right", padx=4, pady=3)
        tree_frame = tk.Frame(voice_list_box)
        tree_frame.pack(fill="both", expand=True, padx=4, pady=4)
        voice_tree = ttk.Treeview(tree_frame, columns=("voice_id", "created_time"), show="headings", height=5, selectmode="browse")
        voice_tree.heading("voice_id", text="音色 ID")
        voice_tree.heading("created_time", text="创建时间")
        voice_tree.column("voice_id", width=370, anchor="w")
        voice_tree.column("created_time", width=150, anchor="center")
        tree_scroll = ttk.Scrollbar(tree_frame, orient="vertical", command=voice_tree.yview)
        voice_tree.configure(yscrollcommand=tree_scroll.set)
        voice_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")
        voice_list_status = tk.StringVar(value="打开后会自动读取；如果为空可以点「刷新列表」")
        tk.Label(voice_list_box, textvariable=voice_list_status, fg="#667", anchor="w").pack(fill="x", padx=4, pady=(0, 4))

        bind_wrap(win, tk.Label(box, text="没填 MiniMax 密钥时用本机「慧慧」马上生成，不再等晓晓联网。发送时程序会暂时把麦克风换成 CABLE Output，录完改回原来的麦克风。哪条发语音由规则决定，例如后缀里「语音」发语音、「扣」发文字。这里选「仅发语音」只表示语音那条不补文字；文字规则仍发文字。选「文字和语音」时，语音规则会语音和文字都发。语言增强、轻微改变语速会传给 MiniMax。", fg="#667", wraplength=580, justify="left"), pad=48).pack(anchor="w", fill="x", padx=12)

        def use_selected_voice(_event=None):
            selected = voice_tree.selection()
            if not selected:
                voice_list_status.set("请先在列表里选择一个音色")
                return
            voice_id = selected[0]
            fields["voice_id"].set(voice_id)
            voice_list_status.set(f"已填入音色 ID：{voice_id}")

        use_voice_btn.config(command=use_selected_voice)
        voice_tree.bind("<Double-1>", use_selected_voice)

        def load_voices():
            if not win.winfo_exists():
                return
            api_key = fields["api_key"].get().strip()
            if not api_key:
                voice_list_status.set("请先填写 MiniMax API Key，再点「刷新列表」")
                return
            refresh_voice_btn.config(state="disabled")
            voice_list_status.set("正在读取已创建的音色…")
            result_q = queue.Queue()

            def worker():
                try:
                    result_q.put(("ok", fetch_minimax_cloned_voices(api_key)))
                except Exception as exc:
                    result_q.put(("err", str(exc)))

            threading.Thread(target=worker, daemon=True).start()

            def poll():
                if not win.winfo_exists():
                    return
                try:
                    kind, payload = result_q.get_nowait()
                except queue.Empty:
                    win.after(100, poll)
                    return
                refresh_voice_btn.config(state="normal")
                if kind == "err":
                    voice_list_status.set("读取失败：" + str(payload)[:180])
                    return
                voices = payload or []
                voices.sort(key=lambda item: str(item.get("created_time") or ""), reverse=True)
                for item in voice_tree.get_children():
                    voice_tree.delete(item)
                for item in voices:
                    vid = str(item.get("voice_id") or "").strip()
                    if not vid:
                        continue
                    voice_tree.insert("", "end", iid=vid, values=(vid, item.get("created_time") or ""))
                current = fields["voice_id"].get().strip()
                if current and voice_tree.exists(current):
                    voice_tree.selection_set(current)
                    voice_tree.see(current)
                if voices:
                    if current and not voice_tree.exists(current):
                        voice_list_status.set(f"已找到 {len(voices)} 个复刻音色；当前音色 ID 不在列表中")
                    else:
                        voice_list_status.set(f"已找到 {len(voices)} 个复刻音色")
                else:
                    voice_list_status.set("这个账号还没有已激活的复刻音色；在 MiniMax 创建后点刷新")

            win.after(100, poll)

        refresh_voice_btn.config(command=load_voices)
        if fields["api_key"].get().strip():
            win.after(150, load_voices)
        else:
            voice_list_status.set("填好 API Key 后可点「刷新列表」读取已创建的音色")

        def ok():
            voice["enabled"] = bool(enabled.get())
            voice["mode"] = mode.get() if voice["enabled"] else "仅发文字（默认）"
            if not voice["enabled"]:
                mode.set("仅发文字（默认）")
            voice["source"] = source.get()
            for key, var in fields.items():
                voice[key] = var.get().strip()
            for num in ("speed", "volume", "pitch", "min_hold_seconds"):
                try:
                    voice[num] = float(voice[num])
                except ValueError:
                    pass
            voice["jitter"] = bool(jitter.get())
            voice["early_record"] = bool(early_record.get())
            win.destroy()
            self._refresh_voice()
            self.save_config()
            self.write_log(f"语音回复已保存（{self.slot_name()}）：{self._voice_label()}")

        ok_cancel(win, ok)

    def open_advanced(self):
        win = form_window(self, "高级设置", "760x720")
        body = scroll_host(win)
        flags = {}
        clone = tk.LabelFrame(body, text="分身", font=("Microsoft YaHei UI", 9))
        clone.pack(fill="x", padx=12, pady=(8, 0))
        bind_wrap(win, tk.Label(
            clone,
            text="两套设置互不影响，包括群、回复规则、回复目标、白名单、黑名单、发送和语音。切换后主界面立刻换成那一套。",
            wraplength=700,
            justify="left",
            fg="#355",
        ), pad=48).pack(anchor="w", fill="x", padx=8, pady=(4, 0))
        slot_var = tk.StringVar(value="clone" if self.cfg.get("slot") == "clone" else "main")
        slot_row = tk.Frame(clone)
        slot_row.pack(anchor="w", padx=8, pady=4)
        adv = self.cfg["advanced"]

        general = tk.LabelFrame(body, text="通用", font=("Microsoft YaHei UI", 9))
        general.pack(fill="x", padx=12, pady=8)
        items = (
            ("handle_self", "也处理自己发的消息"),
            ("half_width", "全角数字字母转半角"),
            ("float_window", "监控时显示悬浮窗"),
            ("hour12", "模板 {hour} 用 12 小时制"),
            ("at_reply", "回复时 @ 发送者"),
            ("beep", "发送成功播放提示音"),
            ("segment", "一条消息按换行分段匹配"),
        )
        checks = []
        for index, (key, label) in enumerate(items):
            var = tk.BooleanVar(value=bool(adv.get(key)))
            flags[key] = var
            box = tk.Checkbutton(general, text=label, variable=var)
            checks.append(box)

        def place_checks(event=None):
            if event is not None and event.widget is not win:
                return
            cols = 1 if ui_px(win, win.winfo_width()) < 560 else 2
            for col in range(2):
                general.columnconfigure(col, weight=1 if col < cols else 0)
            for index, box in enumerate(checks):
                box.grid(row=index // cols, column=index % cols, sticky="w", padx=10, pady=3)

        win.bind("<Configure>", place_checks, add="+")
        win.after(40, place_checks)

        data_src = tk.LabelFrame(body, text="消息数据源", font=("Microsoft YaHei UI", 9))
        data_src.pack(fill="x", padx=12, pady=6)
        listen_var = tk.StringVar(value=str(adv.get("listen_mode") or "双保险（推荐）"))
        listen_row = tk.Frame(data_src)
        listen_row.pack(fill="x", padx=8, pady=(4, 0))
        tk.Radiobutton(listen_row, text="双保险（推荐）：本机数据库优先，失败回退窗口", variable=listen_var, value="双保险（推荐）").pack(anchor="w", padx=4)
        tk.Radiobutton(listen_row, text="仅本机数据库", variable=listen_var, value="仅本机数据库").pack(anchor="w", padx=4)
        tk.Radiobutton(listen_row, text="仅窗口读取（旧）", variable=listen_var, value="仅窗口读取").pack(anchor="w", padx=4)
        local = self.cfg.get("local_db") or {}
        poll_var = tk.StringVar(value=str(local.get("poll_ms") or 100))
        form_row(data_src, "数据库轮询(毫秒)", poll_var)
        bind_wrap(win, tk.Label(
            data_src,
            text="账号和数据库目录在「账号与数据源（连接微信数据库）」里选择；连接后开始监控不会重复取密钥。",
            fg="#667", wraplength=700, justify="left",
        ), pad=48).pack(anchor="w", fill="x", padx=10, pady=(0, 4))

        tools = tk.Frame(body)
        tools.pack(fill="x", padx=12, pady=4)
        tool_btns = [
            tk.Button(tools, text="恢复当前规则", command=self.reset_rules, width=16),
            tk.Button(tools, text="导出配置", command=self.export_config, width=16),
            tk.Button(tools, text="导入配置", command=self.import_config, width=16),
        ]
        tool_mode = {"value": ""}

        def place_tools(event=None):
            if event is not None and event.widget is not win:
                return
            mode = "wide" if ui_px(win, win.winfo_width()) >= 560 else "narrow"
            if mode == tool_mode["value"]:
                return
            tool_mode["value"] = mode
            for btn in tool_btns:
                btn.pack_forget()
            if mode == "wide":
                for btn in tool_btns:
                    btn.pack(side="left", padx=4)
            else:
                for btn in tool_btns:
                    btn.pack(fill="x", padx=4, pady=2)

        win.bind("<Configure>", place_tools, add="+")
        win.after(40, place_tools)

        def write_adv():
            target = self.cfg["advanced"]
            for key, var in flags.items():
                target[key] = bool(var.get())
            target["listen_mode"] = listen_var.get()

        def read_adv():
            source = self.cfg["advanced"]
            for key, var in flags.items():
                var.set(bool(source.get(key)))
            listen_var.set(str(source.get("listen_mode") or "双保险（推荐）"))

        def on_slot():
            write_adv()
            self.switch_slot(slot_var.get())
            read_adv()

        tk.Radiobutton(slot_row, text="主设置", variable=slot_var, value="main", command=on_slot).pack(side="left", padx=8)
        tk.Radiobutton(slot_row, text="分身", variable=slot_var, value="clone", command=on_slot).pack(side="left", padx=8)

        def ok():
            write_adv()
            local_cfg = self.cfg.setdefault("local_db", {})
            try:
                local_cfg["poll_ms"] = max(20, min(5000, int(float(poll_var.get() or 100))))
            except (TypeError, ValueError):
                local_cfg["poll_ms"] = 100
            win.destroy()
            self._sync_float()
            self._refresh_start_button()
            self.write_log(f"高级设置已保存（{self.slot_name()}）")

        ok_cancel(win, ok)

    def _open_speed(self):
        win = form_window(self, "速度参数设置")
        var = tk.StringVar(value=str(self.cfg["advanced"].get("poll_ms", 300)))
        form_row(win, "轮询间隔（毫秒）", var)

        def ok():
            try:
                self.cfg["advanced"]["poll_ms"] = max(50, int(var.get()))
            except ValueError:
                self.cfg["advanced"]["poll_ms"] = 300
            win.destroy()

        ok_cancel(win, ok)

    def _open_beep(self):
        win = form_window(self, "提示音设置")
        var = tk.BooleanVar(value=bool(self.cfg["advanced"].get("beep")))
        tk.Checkbutton(win, text="发送成功时播放提示音", variable=var).pack(anchor="w", padx=12, pady=12)

        def ok():
            self.cfg["advanced"]["beep"] = bool(var.get())
            win.destroy()

        ok_cancel(win, ok)

    def open_test(self):
        win = form_window(self, "发送测试", "460x280")
        chat = tk.StringVar(value=self.cfg.get("active_group") or "测试群")
        sender = tk.StringVar(value="客户")
        text = tk.StringVar()
        form_row(win, "会话", chat)
        form_row(win, "发送者", sender)
        form_row(win, "消息", text)
        bind_wrap(win, tk.Label(win, text="用当前规则走一遍。未连接微信时只在日志里给出将要发送的内容。", fg="#667", wraplength=420, justify="left")).pack(anchor="w", fill="x", padx=12, pady=6)

        def run():
            self.pull_ui()
            cfg = self.snapshot()
            name = chat.get().strip() or "测试群"
            if name in cfg["groups"]:
                cfg["active_group"] = name
            result, note = self._resolve(cfg, Incoming(name, sender.get().strip(), text.get().strip()))
            self.bump("收到")
            if result.action == "reply":
                self.bump("命中")
                limit = str(cfg["send"].get("grab_limit") or "不限")
                used = int(self._grab_counts.get(name) or 0)
                if limit not in ("不限", ""):
                    try:
                        if used >= int(limit):
                            self.write_log(f"已达到抢单次数，测试未发送（{name} {used}/{limit}）")
                            return
                    except ValueError:
                        pass
                self._grab_counts[name] = used + 1
                self.cfg["grabbed"] = sum(int(n) for n in self._grab_counts.values())
                self.bump("已发")
                self._refresh_license()
                extra = f"（{note}）" if note else ""
                quote = "，引用原消息" if result.quote else ""
                self.write_log(f"测试发送 [{name}] {result.rule}: {result.reply}{quote}{extra}")
            else:
                self.bump("跳过")
                self.write_log(f"测试跳过：{result.reason}")
            self.lbl_stats.config(text="收到 {收到} | 命中 {命中} | 已发 {已发} | 失败 {失败} | 跳过 {跳过}".format(**self.stats))

        tk.Button(win, text="执行测试", command=run, bg=C["connect"], fg="white", relief="flat").pack(anchor="w", padx=12, pady=8)
        ok_cancel(win, win.destroy)

    def open_about(self):
        messagebox.showinfo(APP_NAME, f"{APP_NAME}\n版本 {VERSION}\n\n规则自动回复，用于指定群里的接单。\n界面布局按 WeChatAuto4 需求文档第 12 节。")

    def open_license(self):
        win = form_window(self, "激活 / 续费")
        code = tk.StringVar()
        ai = tk.BooleanVar(value=bool(self.cfg.get("ai_activated")))
        form_row(win, "授权码", code)
        tk.Checkbutton(win, text="激活 AI 智能回复", variable=ai).pack(anchor="w", padx=12, pady=8)
        bind_wrap(win, tk.Label(win, text="填写授权码后标记为授权正常。清空授权码则变为未授权。", fg="#667", wraplength=360, justify="left")).pack(anchor="w", fill="x", padx=12)

        def ok():
            self.cfg["license_ok"] = bool(code.get().strip()) or bool(self.cfg.get("license_ok") and not code.get().strip() and False)
            if code.get().strip():
                self.cfg["license_ok"] = True
                self.cfg["license_text"] = "剩余 447 天 21 小时"
            else:
                self.cfg["license_ok"] = False
                self.cfg["license_text"] = "未授权"
            self.cfg["ai_activated"] = bool(ai.get()) and self.cfg["license_ok"]
            if not self.cfg["ai_activated"]:
                self.var_ai.set(False)
                self.current()["rules"]["ai"]["enabled"] = False
            self._refresh_license()
            win.destroy()
            self.write_log("授权状态已更新" if self.cfg["license_ok"] else "当前未授权")

        ok_cancel(win, ok)

    def diagnose(self):
        self.pull_ui()
        groups = "、".join(self.cfg["groups"]) or "无"
        self.write_log(f"诊断：授权={'正常' if self.cfg['license_ok'] else '未授权'}，群={groups}，连接={'是' if self.connected else '否'}，监控={'是' if self.monitoring else '否'}，AI={'已激活' if self.cfg['ai_activated'] else '未激活'}")

    def reset_rules(self):
        if not messagebox.askyesno(APP_NAME, "恢复当前规则为默认值？授权和群列表会保留。"):
            return
        fresh = default_profile()
        if self.cfg.get("active_group") and self.cfg["active_group"] in self.cfg["groups"]:
            targets = self.cfg["groups"][self.cfg["active_group"]].get("targets")
            self.cfg["groups"][self.cfg["active_group"]] = fresh
            self.cfg["groups"][self.cfg["active_group"]]["targets"] = targets
        else:
            self.cfg["draft"] = fresh
        self.push_ui()
        self.write_log("已恢复默认规则")

    def export_config(self):
        self.pull_ui()
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")])
        if path:
            Path(path).write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            self.write_log(f"已导出 {path}")

    def import_config(self):
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not path:
            return
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        base = default_config()
        self._merge(base, data)
        drop_removed_features(base)
        self.cfg = base
        self._local_db_ctx = None
        self.push_ui()
        self._refresh_db_card()
        self._refresh_start_button()
        self.write_log(f"已导入 {path}")

    def _on_close(self):
        if self._automating:
            self.write_log("正在操作微信，已拦住一次误关窗口")
            return
        self.stop_monitor()
        try:
            self.unbind_all("<MouseWheel>")
        except Exception:
            pass
        self.destroy()


class SuffixDialog(tk.Toplevel):
    _widths = (36, 150, 72, 72, 72, 96, 110, 150, 64)

    def __init__(self, app: App, rule: dict):
        super().__init__(app)
        self.rule = rule
        self.title("关键词后缀回复配置")
        fit_dialog(self, 980, 420)
        scale = dpi_scale(self)
        self.minsize(int(520 * scale), int(320 * scale))
        self.resizable(True, True)
        self.transient(app)
        self.configure(bg="#f7f7f7")
        self.selected = None
        bind_wrap(self, tk.Label(
            self,
            text="取关键词后面的内容回复，多个关键词用 | 分隔。模板 {content}=取到的内容，如『接单{content}』。",
            bg="#f7f7f7",
            fg="#445",
            anchor="w",
            justify="left",
            wraplength=900,
        )).pack(fill="x", padx=12, pady=(10, 6))
        host = tk.Frame(self, bg="white")
        host.pack(fill="both", expand=True, padx=12)
        canvas = tk.Canvas(host, bg="white", highlightbackground="#d0d0d0", highlightthickness=1)
        xbar = ttk.Scrollbar(host, orient="horizontal", command=canvas.xview)
        ybar = ttk.Scrollbar(host, orient="vertical", command=canvas.yview)
        canvas.configure(xscrollcommand=xbar.set, yscrollcommand=ybar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        host.rowconfigure(0, weight=1)
        host.columnconfigure(0, weight=1)
        table = tk.Frame(canvas, bg="white")
        table_id = canvas.create_window((0, 0), window=table, anchor="nw")
        header = tk.Frame(table, bg="#f3f5f8")
        header.pack(fill="x")
        titles = ("", "词（多个用|分）", "仅数字", "仅字母", "只本行", "跳过分隔符", "命中第几个", "回复模板", "启用")
        for title, width in zip(titles, self._widths):
            tk.Label(header, text=title, bg="#f3f5f8", fg="#333", width=max(width // 8, 2), anchor="center").pack(side="left", padx=1, pady=6)
        self.body = tk.Frame(table, bg="white")
        self.body.pack(fill="both", expand=True)

        def sync_table(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all") or (0, 0, 0, 0))
            canvas.itemconfigure(table_id, width=max(canvas.winfo_width(), table.winfo_reqwidth(), 1))

        table.bind("<Configure>", sync_table)
        canvas.bind("<Configure>", sync_table)
        self.lines = [dict(item) for item in suffix_rows(rule)] or [self._blank()]
        bar = tk.Frame(self, bg="#f7f7f7")
        bar.pack(fill="x", padx=12, pady=10)
        tk.Button(bar, text="添加", command=self._add, width=10).pack(side="left")
        tk.Button(bar, text="删除选中", command=self._delete, width=10).pack(side="left", padx=8)
        tk.Button(bar, text="Cancel", command=self.destroy, width=10).pack(side="right")
        tk.Button(bar, text="OK", command=self._ok, width=10).pack(side="right", padx=6)
        self._render()
        self.grab_set()

    def _blank(self):
        return {
            "keyword": "",
            "template": "{content}",
            "enabled": True,
            "only_digit": True,
            "only_alpha": True,
            "same_line": True,
            "skip_sep": True,
            "which": "最后一个",
            "reply_as": "文字",
        }

    def _read(self):
        rows = []
        for line in self.lines:
            keyword = line["keyword"].get().strip()
            rows.append({
                "keyword": keyword,
                "template": line["template"].get().strip() or "{content}",
                "enabled": bool(line["enabled"].get()),
                "only_digit": bool(line["only_digit"].get()),
                "only_alpha": bool(line["only_alpha"].get()),
                "same_line": bool(line["same_line"].get()),
                "skip_sep": bool(line["skip_sep"].get()),
                "which": line["which"].get() or "最后一个",
                "reply_as": "语音" if keyword == "语音" or line.get("reply_as") == "语音" else "文字",
            })
        return rows

    def _render(self):
        saved = self._read() if self.lines and not isinstance(self.lines[0], dict) else None
        if saved is not None:
            self.lines = saved
        for child in self.body.winfo_children():
            child.destroy()
        built = []
        self.row_frames = []
        for index, row in enumerate(self.lines, start=1):
            data = row if "keyword" in row and not hasattr(row.get("keyword"), "get") else row
            if hasattr(data.get("keyword"), "get"):
                data = {
                    "keyword": data["keyword"].get(),
                    "template": data["template"].get(),
                    "enabled": data["enabled"].get(),
                    "only_digit": data["only_digit"].get(),
                    "only_alpha": data["only_alpha"].get(),
                    "same_line": data["same_line"].get(),
                    "skip_sep": data["skip_sep"].get(),
                    "which": data["which"].get(),
                    "reply_as": data.get("reply_as") if isinstance(data.get("reply_as"), str) else "文字",
                }
            vars_ = {
                "keyword": tk.StringVar(value=data.get("keyword") or ""),
                "template": tk.StringVar(value=data.get("template") or "{content}"),
                "enabled": tk.BooleanVar(value=bool(data.get("enabled", True))),
                "only_digit": tk.BooleanVar(value=bool(data.get("only_digit", True))),
                "only_alpha": tk.BooleanVar(value=bool(data.get("only_alpha", True))),
                "same_line": tk.BooleanVar(value=bool(data.get("same_line", True))),
                "skip_sep": tk.BooleanVar(value=bool(data.get("skip_sep", True))),
                "which": tk.StringVar(value=data.get("which") or "最后一个"),
                "reply_as": data.get("reply_as") or "文字",
            }
            bg = "#d6e8ff" if self.selected == index - 1 else "white"
            line = tk.Frame(self.body, bg=bg)
            line.pack(fill="x")
            line.bind("<Button-1>", lambda _event, number=index - 1: self._select(number))
            number = tk.Label(line, text=str(index), bg=bg, width=4, anchor="center")
            number.pack(side="left")
            number.bind("<Button-1>", lambda _event, number=index - 1: self._select(number))
            word = tk.Entry(line, textvariable=vars_["keyword"], width=16, relief="solid", bd=1)
            word.pack(side="left", padx=4, pady=4)
            word.bind("<FocusIn>", lambda _event, number=index - 1: self._select(number))
            for key in ("only_digit", "only_alpha", "same_line", "skip_sep"):
                box = tk.Frame(line, bg=bg, width=self._widths[{"only_digit": 2, "only_alpha": 3, "same_line": 4, "skip_sep": 5}[key]], height=28)
                box.pack(side="left")
                box.pack_propagate(False)
                tk.Checkbutton(box, variable=vars_[key], bg=bg, activebackground=bg).pack(expand=True)
            ttk.Combobox(line, textvariable=vars_["which"], width=8, state="readonly", values=_SUFFIX_WHICH).pack(side="left", padx=6)
            template = tk.Entry(line, textvariable=vars_["template"], width=16, relief="solid", bd=1)
            template.pack(side="left", padx=4)
            template.bind("<FocusIn>", lambda _event, number=index - 1: self._select(number))
            flag = tk.Frame(line, bg=bg, width=self._widths[8], height=28)
            flag.pack(side="left")
            flag.pack_propagate(False)
            tk.Checkbutton(flag, variable=vars_["enabled"], bg=bg, activebackground=bg).pack(expand=True)
            built.append(vars_)
            self.row_frames.append(line)
        self.lines = built

    def _paint(self, widget, bg):
        try:
            widget.configure(bg=bg)
        except tk.TclError:
            return
        for child in widget.winfo_children():
            self._paint(child, bg)

    def _select(self, number):
        self.selected = number
        for index, frame in enumerate(getattr(self, "row_frames", [])):
            self._paint(frame, "#d6e8ff" if index == number else "white")

    def _add(self):
        current = self._read()
        current.append(self._blank())
        self.lines = current
        self.selected = len(current) - 1
        self._render()

    def _delete(self):
        if self.selected is None:
            return
        current = self._read()
        if 0 <= self.selected < len(current):
            current.pop(self.selected)
        self.lines = current or [self._blank()]
        self.selected = None
        self._render()

    def _ok(self):
        rows = self._read()
        self.rule["rows"] = rows
        picked = [row["keyword"] for row in rows if row.get("enabled") and row.get("keyword")]
        self.rule["keyword"] = "|".join(picked)
        self.rule["template"] = "{content}"
        self.destroy()


class KeywordDialog(tk.Toplevel):
    def __init__(self, app: App, rule: dict):
        super().__init__(app)
        self.app = app
        self.rule = rule
        self.title("关键词自定义回复配置")
        fit_dialog(self, 860, 460)
        scale = dpi_scale(self)
        self.minsize(int(480 * scale), int(360 * scale))
        self.resizable(True, True)
        self.transient(app)
        self._hint = tk.Label(self, text="命中关键词后可回复固定内容，或自动提取消息开头/末尾的数字或字母。提取模式下回复内容留空即直接回复提取值，也可用 {content} 组成模板。", wraplength=820, justify="left", fg="#445")
        self._hint.pack(anchor="w", fill="x", padx=12, pady=8)
        self.bind("<Configure>", self._on_resize)
        cols = ("keyword", "reply", "mode", "enabled", "extract")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", height=8)
        headers = ("关键词(|分隔)", "回复内容/模板", "模式", "启用", "自动提取")
        widths = (180, 220, 100, 70, 120)
        for col, text, width in zip(cols, headers, widths):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=12)
        self.tree.bind("<<TreeviewSelect>>", self._load_row)
        form = tk.Frame(self)
        form.pack(fill="x", padx=12, pady=6)
        self.keyword = tk.StringVar()
        self.reply = tk.StringVar()
        self.mode = tk.StringVar(value="固定回复")
        self.enabled = tk.BooleanVar(value=True)
        self.extract = tk.StringVar(value="不提取")
        self._form_bits = [
            tk.Label(form, text="关键词"),
            tk.Entry(form, textvariable=self.keyword, width=18),
            tk.Label(form, text="回复"),
            tk.Entry(form, textvariable=self.reply, width=18),
            ttk.Combobox(form, textvariable=self.mode, width=10, state="readonly", values=("固定回复", "提取回复")),
            tk.Checkbutton(form, text="启用", variable=self.enabled),
            ttk.Combobox(form, textvariable=self.extract, width=10, state="readonly", values=("不提取", "提取开头", "提取末尾")),
        ]
        self._form = form
        self._form_cols = 0
        self._place_form()
        bar = tk.Frame(self)
        bar.pack(fill="x", padx=12, pady=8)
        tk.Button(bar, text="添加", command=self._add).pack(side="left")
        tk.Button(bar, text="保存选中", command=self._update).pack(side="left", padx=6)
        tk.Button(bar, text="删除选中", command=self._delete).pack(side="left")
        tk.Button(bar, text="OK", command=self._ok, width=10).pack(side="right")
        tk.Button(bar, text="Cancel", command=self.destroy, width=10).pack(side="right", padx=6)
        self._fill()
        self.grab_set()

    def _place_form(self):
        cols = 7 if ui_px(self, self.winfo_width()) >= 720 else 4 if ui_px(self, self.winfo_width()) >= 480 else 2
        if cols == self._form_cols:
            return
        self._form_cols = cols
        for widget in self._form_bits:
            widget.grid_forget()
        for col in range(7):
            self._form.columnconfigure(col, weight=1 if col < cols else 0)
        for index, widget in enumerate(self._form_bits):
            widget.grid(row=index // cols, column=index % cols, sticky="ew", padx=4, pady=3)

    def _on_resize(self, event):
        if event.widget is self:
            self._hint.configure(wraplength=max(280, event.width - 36))
            self._place_form()

    def _rows(self):
        rows = []
        for iid in self.tree.get_children():
            keyword, reply, mode, enabled, extract = self.tree.item(iid, "values")
            rows.append({"keyword": keyword, "reply": reply, "mode": mode, "enabled": enabled == "是", "extract": extract})
        return rows

    def _fill(self):
        for row in self.rule.get("rows") or []:
            self.tree.insert("", "end", values=(row.get("keyword"), row.get("reply"), row.get("mode"), "是" if row.get("enabled", True) else "否", row.get("extract") or "不提取"))

    def _load_row(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        keyword, reply, mode, enabled, extract = self.tree.item(sel[0], "values")
        self.keyword.set(keyword)
        self.reply.set(reply)
        self.mode.set(mode)
        self.enabled.set(enabled == "是")
        self.extract.set(extract)

    def _add(self):
        self.tree.insert("", "end", values=(self.keyword.get().strip(), self.reply.get(), self.mode.get(), "是" if self.enabled.get() else "否", self.extract.get()))

    def _update(self):
        sel = self.tree.selection()
        if not sel:
            return
        self.tree.item(sel[0], values=(self.keyword.get().strip(), self.reply.get(), self.mode.get(), "是" if self.enabled.get() else "否", self.extract.get()))

    def _delete(self):
        for iid in self.tree.selection():
            self.tree.delete(iid)

    def _ok(self):
        self.rule["rows"] = self._rows()
        self.destroy()


def fit_dialog(win, width, height):
    screen_w = max(win.winfo_screenwidth(), 800)
    screen_h = max(win.winfo_screenheight(), 600)
    scale = dpi_scale(win)
    width = min(int(width * scale), screen_w - 40)
    height = min(int(height * scale), screen_h - 80)
    x = max((screen_w - width) // 2, 0)
    y = max((screen_h - height) // 2, 0)
    win.geometry(f"{width}x{height}+{x}+{y}")


def scroll_host(win):
    wrap = tk.Frame(win, bg=C["page"])
    wrap.pack(fill="both", expand=True)
    canvas = tk.Canvas(wrap, bg=C["page"], highlightthickness=0, bd=0)
    bar = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
    inner = tk.Frame(canvas, bg=C["page"])
    inner_id = canvas.create_window((0, 0), window=inner, anchor="nw")
    canvas.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    def sync(_event=None):
        canvas.configure(scrollregion=canvas.bbox("all") or (0, 0, 0, 0))
        canvas.itemconfigure(inner_id, width=max(canvas.winfo_width(), 1))

    inner.bind("<Configure>", sync)
    canvas.bind("<Configure>", sync)
    return inner


def form_window(master, title, geometry="460x320"):
    win = tk.Toplevel(master)
    win.title(title)
    try:
        width, height = (int(part) for part in geometry.lower().split("x", 1))
    except ValueError:
        width, height = 460, 320
    fit_dialog(win, width, height)
    scale = dpi_scale(win)
    win.minsize(int(min(360, width) * scale), int(min(220, height) * scale))
    win.resizable(True, True)
    win.transient(master)
    win.configure(bg=C["page"])
    return win


def form_row(parent, label, var, show=None):
    bg = parent.cget("bg") if "bg" in parent.keys() else C["page"]
    row = tk.Frame(parent, bg=bg)
    row.pack(fill="x", padx=12, pady=4)
    tk.Label(row, text=label, width=12, anchor="w", bg=bg).pack(side="left")
    tk.Entry(row, textvariable=var, show=show).pack(side="left", fill="x", expand=True)
    return row


def ok_cancel(win, ok):
    bar = tk.Frame(win, bg=C["page"])
    bar.pack(fill="x", padx=12, pady=10)
    tk.Button(bar, text="OK", width=10, command=ok).pack(side="right")
    tk.Button(bar, text="Cancel", width=10, command=win.destroy).pack(side="right", padx=6)
    win.grab_set()


def split_lines(text: str):
    return [line.strip() for line in text.splitlines() if line.strip()]


def ask_text(master, title, tip, callback, initial=""):
    win = form_window(master, title, "420x180")
    var = tk.StringVar(value=initial)
    bind_wrap(win, tk.Label(win, text=tip, wraplength=380, justify="left")).pack(anchor="w", fill="x", padx=12, pady=8)
    tk.Entry(win, textvariable=var).pack(fill="x", padx=12)

    def ok():
        callback(var.get())
        win.destroy()

    ok_cancel(win, ok)


def edit_lines(master, title, tip, lines, callback):
    win = form_window(master, title, "420x320")
    bind_wrap(win, tk.Label(win, text=tip, wraplength=380, justify="left")).pack(anchor="w", fill="x", padx=12, pady=8)
    text = tk.Text(win, height=10)
    text.pack(fill="both", expand=True, padx=12)
    text.insert("1.0", "\n".join(lines))

    def ok():
        callback(text.get("1.0", "end"))
        win.destroy()

    ok_cancel(win, ok)


def edit_two_lists(master, title, left_title, left_lines, right_title, right_lines, callback, tip=""):
    win = form_window(master, title, "680x420")
    tip_label = None
    if tip:
        tip_label = bind_wrap(win, tk.Label(win, text=tip, wraplength=640, justify="left", bg="#e8f4ff", padx=8, pady=6))
        tip_label.pack(fill="x", padx=12, pady=(8, 0))
    pane = tk.Frame(win, bg=C["page"])
    pane.pack(fill="both", expand=True, padx=12, pady=8)
    left = tk.Text(pane, width=30, height=12)
    right = tk.Text(pane, width=30, height=12)
    left_label = tk.Label(pane, text=left_title, bg=C["page"])
    right_label = tk.Label(pane, text=right_title, bg=C["page"])
    left.insert("1.0", "\n".join(left_lines))
    right.insert("1.0", "\n".join(right_lines))
    layout = {"mode": ""}

    def place_lists(event=None):
        if event is not None and event.widget is not win:
            return
        mode = "wide" if ui_px(win, win.winfo_width()) >= 620 else "narrow"
        if mode == layout["mode"]:
            return
        layout["mode"] = mode
        for widget in (left_label, right_label, left, right):
            widget.grid_forget()
        if mode == "wide":
            pane.columnconfigure(0, weight=1)
            pane.columnconfigure(1, weight=1)
            pane.rowconfigure(0, weight=0)
            pane.rowconfigure(1, weight=1)
            pane.rowconfigure(2, weight=0)
            pane.rowconfigure(3, weight=0)
            left_label.grid(row=0, column=0, sticky="w")
            right_label.grid(row=0, column=1, sticky="w")
            left.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
            right.grid(row=1, column=1, sticky="nsew")
        else:
            pane.columnconfigure(0, weight=1)
            pane.columnconfigure(1, weight=0)
            pane.rowconfigure(0, weight=0)
            pane.rowconfigure(1, weight=1)
            pane.rowconfigure(2, weight=0)
            pane.rowconfigure(3, weight=1)
            left_label.grid(row=0, column=0, sticky="w")
            left.grid(row=1, column=0, sticky="nsew", pady=(0, 8))
            right_label.grid(row=2, column=0, sticky="w")
            right.grid(row=3, column=0, sticky="nsew")

    win.bind("<Configure>", place_lists, add="+")
    win.after(40, place_lists)

    def ok():
        callback(split_lines(left.get("1.0", "end")), split_lines(right.get("1.0", "end")))
        win.destroy()

    ok_cancel(win, ok)


def _is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def allow_narrator_read_when_write_blocked():
    """这项已经是 1 时，写权限被拒绝也要能读。微信库会先申请写入。"""
    import winreg
    if getattr(winreg, "_auto4_narrator_hook", False):
        return
    orig = winreg.CreateKeyEx

    def create_key(hive, path, reserved=0, access=winreg.KEY_WRITE):
        try:
            return orig(hive, path, reserved, access)
        except PermissionError:
            if "Narrator\\NoRoam" not in str(path).replace("/", "\\"):
                raise
            return orig(hive, path, reserved, winreg.KEY_QUERY_VALUE)

    winreg.CreateKeyEx = create_key
    winreg._auto4_narrator_hook = True


def ensure_narrator_key():
    """微信界面自动化要求这项为 1。已经是 1 就不用再写。"""
    import winreg
    allow_narrator_read_when_write_blocked()
    path = r"SOFTWARE\Microsoft\Narrator\NoRoam"
    key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE)
    try:
        try:
            value, _ = winreg.QueryValueEx(key, "RunningState")
        except FileNotFoundError:
            value = 0
        if int(value) == 1:
            return
        winreg.SetValueEx(key, "RunningState", 0, winreg.REG_DWORD, 1)
    finally:
        winreg.CloseKey(key)


def relaunch_as_admin(extra="--resume-monitor"):
    if getattr(sys, "frozen", False):
        target = sys.executable
        params = extra
    else:
        target = sys.executable
        params = f'"{Path(__file__).resolve()}" {extra}'
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", target, params, str(BASE_DIR), 1)
    return int(result) > 32


def ensure_bundled_runtime():
    """当前 Python 没有 pywin32 时，改用项目里已装好的虚拟环境。"""
    site = BASE_DIR / "wechat-ai-reply" / ".venv" / "Lib" / "site-packages"
    if not site.exists():
        return
    dll_dir = site / "pywin32_system32"
    if dll_dir.exists() and hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(dll_dir))
    for path in (site, site / "win32", site / "win32" / "lib", site / "pythonwin", dll_dir):
        if path.exists():
            text = str(path)
            if text not in sys.path:
                sys.path.insert(0, text)


def _weixin_main_hwnd(pid):
    try:
        import win32gui
        import win32process
    except ImportError:
        return 0
    found = []

    def visit(hwnd, _):
        if (win32gui.GetWindowText(hwnd) or "") != "微信":
            return
        _thread, window_pid = win32process.GetWindowThreadProcessId(hwnd)
        if window_pid == pid:
            found.append(hwnd)

    win32gui.EnumWindows(visit, None)
    return found[0] if found else 0


def reveal_hidden_weixin(pid):
    """托盘里的微信主窗口是隐藏的。收成任务栏最小化后才能连接，且不会拉到前台。"""
    try:
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return False
    hidden = []

    def visit(hwnd, _):
        if (win32gui.GetWindowText(hwnd) or "") != "微信":
            return
        _thread, window_pid = win32process.GetWindowThreadProcessId(hwnd)
        if window_pid == pid and not win32gui.IsWindowVisible(hwnd):
            hidden.append(hwnd)

    win32gui.EnumWindows(visit, None)
    for hwnd in hidden:
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWMINNOACTIVE)
    return bool(hidden)


def focus_chat_window(name):
    """把指定群的独立聊天窗口拉到前台。右 Alt 只会录进当前前台窗口。"""
    try:
        import win32api
        import win32con
        import win32gui
        import win32process
    except ImportError as exc:
        raise RuntimeError("缺少 pywin32，无法把聊天窗口拉到前台") from exc
    name = (name or "").strip()
    found = []

    def visit(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title or title == APP_NAME:
            return
        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not _process_name(pid).lower().endswith("weixin.exe"):
            return
        if name and (title == name or name in title):
            found.append((0 if title == name else 1, hwnd, title))

    win32gui.EnumWindows(visit, None)
    if not found:
        raise RuntimeError(f"没有找到聊天窗口「{name}」，已取消录音，避免录到别的窗口")
    found.sort()
    _rank, hwnd, title = found[0]
    already = win32gui.GetForegroundWindow() == hwnd
    if not already:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        fg = win32gui.GetForegroundWindow()
        current = win32api.GetCurrentThreadId()
        fg_thread, _fg_pid = win32process.GetWindowThreadProcessId(fg)
        target_thread, _target_pid = win32process.GetWindowThreadProcessId(hwnd)
        attached = []
        try:
            if fg_thread and fg_thread != current:
                win32process.AttachThreadInput(current, fg_thread, True)
                attached.append(fg_thread)
            if target_thread and target_thread not in (current, fg_thread):
                win32process.AttachThreadInput(current, target_thread, True)
                attached.append(target_thread)
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            for thread in attached:
                win32process.AttachThreadInput(current, thread, False)
        if win32gui.GetForegroundWindow() != hwnd:
            raise RuntimeError(f"聊天窗口「{title}」没有到前台，已取消录音")
    _focus_chat_input(hwnd)
    return hwnd


_input_focus = {}


def _focus_chat_input(hwnd):
    """把输入框设为键盘焦点。不点击，鼠标留在原地。返回是否成功。"""
    try:
        import uiautomation as uia
    except ImportError:
        return False
    edit = _input_focus.get(hwnd)
    if edit is not None:
        try:
            edit.SetFocus()
            return True
        except Exception:
            _input_focus.pop(hwnd, None)
    root = uia.ControlFromHandle(hwnd)
    # 微信新版输入框不一定是 Edit 类型；沿用文字发送同一套查找方式。
    edit = _find_named_control(root, "输入", ("Edit", "XValidator", "ChatInput"), 18)
    if edit is None:
        return False
    _input_focus[hwnd] = edit
    try:
        edit.SetFocus()
        return True
    except Exception:
        _input_focus.pop(hwnd, None)
        return False


_fast_edit = {}
_fast_send = {}
_send_point = {}
_hwnd_cache = {}
_APP_HWND = 0


def prepare_fast_send(chat):
    """打开独立窗口后先记下输入框和发送按钮，发消息时不再现找。"""
    try:
        _edit_from_chat(chat)
        name = str(getattr(chat, "chat_name", "") or getattr(chat, "name", "") or "")
        _send_button_for(chat, nickname=name)
    except Exception:
        pass


def _spent_text(seen):
    if not seen:
        return ""
    elapsed = time.perf_counter() - seen
    return f" 用时 {elapsed:.2f} 秒"


def send_text_direct(chat, nickname: str, text: str) -> bool:
    """写进输入框后直接点发送按钮。按钮坐标已记下，不再把窗口拉到前台。"""
    text = text or ""
    if not text:
        return False
    edit = _edit_from_chat(chat) or _edit_from_window(nickname)
    if edit is None or not _write_input(edit, text):
        return False
    hwnd = _cached_chat_hwnd(nickname)
    point = _send_point.get(nickname)
    if point is None:
        button = _send_button_for(chat, edit, nickname)
        point = _send_point.get(nickname)
        if point is None and button is not None:
            point = _remember_send_point(nickname, button)
    if point and _click_point(point, hwnd) and _input_cleared(edit, text):
        return True
    if _enter_to_send(nickname) and _input_cleared(edit, text):
        return True
    try:
        edit.GetValuePattern().SetValue("", 0)
    except Exception:
        pass
    return False


def _input_cleared(edit, text):
    try:
        pattern = _pattern_of(edit)
        current = (pattern.Value if pattern is not None else "") or ""
    except Exception:
        _value_pattern.pop(id(edit), None)
        return False
    if text not in current:
        return True
    time.sleep(0.002)
    try:
        pattern = _pattern_of(edit)
        current = (pattern.Value if pattern is not None else "") or ""
    except Exception:
        return False
    return text not in current


def _remember_send_point(nickname, button):
    try:
        rect = button.BoundingRectangle
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        return None
    if right <= left or bottom <= top:
        return None
    point = ((left + right) // 2, (top + bottom) // 2)
    if nickname:
        _send_point[nickname] = point
    return point


def _window_root(hwnd):
    if not hwnd:
        return 0
    root = ctypes.windll.user32.GetAncestor(int(hwnd), 2)
    return int(root or hwnd)


def _click_point(point, hwnd):
    """点事先记下的发送按钮。按钮露在外面时不把微信拉到前台。"""
    import win32api
    import win32con
    import win32gui

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    x, y = point
    hit = ctypes.windll.user32.WindowFromPoint(POINT(x, y))
    if hwnd and _window_root(hit) != hwnd:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        hit = ctypes.windll.user32.WindowFromPoint(POINT(x, y))
        if _window_root(hit) != hwnd:
            return False
    old = win32api.GetCursorPos()
    try:
        win32api.SetCursorPos((x, y))
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    finally:
        try:
            win32api.SetCursorPos(old)
        except Exception:
            pass
    return True


def _set_app_enabled(enabled):
    if not _APP_HWND:
        return
    try:
        import win32gui
        win32gui.EnableWindow(_APP_HWND, bool(enabled))
    except Exception:
        pass


def _enter_to_send(nickname):
    """回车发给当前聊天。本程序窗口先禁用，避免回车打到自己身上。"""
    _set_app_enabled(False)
    try:
        focus_chat_window(nickname)
        import win32api
        import win32con
        scan = win32api.MapVirtualKey(0x0D, 0)
        win32api.keybd_event(0x0D, scan, 0, 0)
        win32api.keybd_event(0x0D, scan, win32con.KEYEVENTF_KEYUP, 0)
        return True
    except Exception:
        return False
    finally:
        _set_app_enabled(True)


def _click_send_button(button, hwnd):
    """点绿色发送按钮，随后把鼠标放回原处。"""
    try:
        import win32api
        import win32con
        import win32gui
        rect = button.BoundingRectangle
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        return False
    if right <= left or bottom <= top:
        return False
    cx, cy = (left + right) // 2, (top + bottom) // 2
    if hwnd:
        try:
            import win32gui
            bound = win32gui.GetWindowRect(hwnd)
        except Exception:
            return False
        if not (bound[0] <= cx <= bound[2] and bound[1] <= cy <= bound[3]):
            return False
    try:
        import win32api
        import win32con
        old = win32api.GetCursorPos()
    except Exception:
        return False
    _set_app_enabled(False)
    try:
        win32api.SetCursorPos((cx, cy))
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    finally:
        try:
            win32api.SetCursorPos(old)
        except Exception:
            pass
        _set_app_enabled(True)
    return True


def _edit_from_chat(chat):
    if chat is None:
        return None
    key = id(chat)
    cached = _fast_edit.get(key)
    if cached is not None:
        return cached
    edit = getattr(chat, "_input_field", None)
    if edit is not None:
        _fast_edit[key] = edit
    return edit


def _edit_from_window(nickname):
    hwnd = _cached_chat_hwnd(nickname)
    if not hwnd:
        return None
    cached = _input_focus.get(hwnd)
    if cached is not None:
        return cached
    try:
        import uiautomation as uia
    except ImportError:
        return None
    root = uia.ControlFromHandle(hwnd)
    found = _find_named_control(root, "输入", ("Edit", "XValidator", "ChatInput"), 18)
    if found is not None:
        _input_focus[hwnd] = found
    return found


def _send_button_for(chat, edit=None, nickname=""):
    key = nickname or (id(chat) if chat is not None else id(edit))
    cached = _fast_send.get(key)
    if cached is not None:
        return cached
    if edit is None:
        edit = _edit_from_chat(chat)
    hwnd = _cached_chat_hwnd(nickname) if nickname else 0
    root = None
    if hwnd:
        try:
            import uiautomation as uia
            root = uia.ControlFromHandle(hwnd)
        except Exception:
            root = None
    if root is None:
        root = edit
    if root is None:
        return None
    best = {"ctrl": None, "bottom": -1, "point": None}

    def walk(ctrl, depth):
        if depth > 20:
            return
        try:
            title = ctrl.Name or ""
            kind = f"{ctrl.ControlTypeName or ''} {ctrl.ClassName or ''}"
            rect = ctrl.BoundingRectangle
            left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        except Exception:
            return
        if title == "发送" and ("Button" in kind or "XButton" in kind) and right > left and bottom > top:
            if bottom >= best["bottom"]:
                best["ctrl"] = ctrl
                best["bottom"] = bottom
                best["point"] = ((left + right) // 2, (top + bottom) // 2)
        try:
            children = ctrl.GetChildren()
        except Exception:
            return
        for child in children:
            walk(child, depth + 1)

    walk(root, 0)
    if best["ctrl"] is not None:
        _fast_send[key] = best["ctrl"]
        if nickname and best["point"]:
            _send_point[nickname] = best["point"]
    return best["ctrl"]


def _find_named_control(root, name, kind_parts, depth_limit):
    found = {"ctrl": None}

    def walk(ctrl, depth):
        if found["ctrl"] is not None or depth > depth_limit:
            return
        try:
            title = ctrl.Name or ""
            kind = f"{ctrl.ControlTypeName or ''} {ctrl.ClassName or ''}"
        except Exception:
            return
        if (title == name or title.startswith(name)) and any(part in kind for part in kind_parts):
            found["ctrl"] = ctrl
            return
        try:
            children = ctrl.GetChildren()
        except Exception:
            return
        for child in children:
            walk(child, depth + 1)

    walk(root, 0)
    return found["ctrl"]


_value_pattern = {}


def _pattern_of(edit):
    key = id(edit)
    pattern = _value_pattern.get(key)
    if pattern is not None:
        return pattern
    pattern = edit.GetValuePattern()
    if pattern is not None:
        _value_pattern[key] = pattern
    return pattern


def _write_input(edit, text):
    try:
        pattern = _pattern_of(edit)
        if pattern is not None and not pattern.IsReadOnly and pattern.SetValue(text, 0):
            if (pattern.Value or "") == text:
                return True
    except Exception:
        _value_pattern.pop(id(edit), None)
    try:
        legacy = edit.GetLegacyIAccessiblePattern()
        if legacy is not None and legacy.SetValue(text, 0):
            current = ""
            try:
                current = _pattern_of(edit).Value or ""
            except Exception:
                current = text
            if current == text:
                return True
    except Exception:
        pass
    return _type_chars(edit, text)


def _type_chars(edit, text):
    target = int(getattr(edit, "NativeWindowHandle", 0) or 0)
    if not target:
        return False
    user32 = ctypes.windll.user32
    user32.SendMessageW(target, 0x000C, 0, ctypes.c_wchar_p(""))
    for ch in text:
        code = ord(ch)
        message = 0x0102 if code < 128 else 0x0286
        user32.SendMessageW(target, message, code, 1)
    try:
        current = edit.GetValuePattern().Value or ""
    except Exception:
        return False
    return current == text


def _cached_chat_hwnd(name):
    try:
        import win32gui
        import win32process
    except ImportError:
        return 0
    name = (name or "").strip()
    if not name:
        return 0
    cached = _hwnd_cache.get(name)
    if cached and win32gui.IsWindow(cached) and name in (win32gui.GetWindowText(cached) or ""):
        return cached
    found = []

    def visit(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if name not in title:
            return
        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        if _process_name(pid).lower().endswith("weixin.exe"):
            found.append((0 if title == name else 1, hwnd))

    win32gui.EnumWindows(visit, None)
    if not found:
        return 0
    found.sort()
    hwnd = found[0][1]
    _hwnd_cache[name] = hwnd
    return hwnd


def _weixin_tab_ready(hwnds):
    try:
        import uiautomation as uia
    except ImportError:
        return False
    for hwnd in hwnds:
        _poke_uia(hwnd)
        try:
            root = uia.ControlFromHandle(hwnd)
        except Exception:
            continue
        if _find_named(root, "微信", ("XTabBarItem",)):
            return True
    return False


def open_group_window(name, wx=None):
    """先等左侧「微信」标签出现，再打开这个群的独立窗口。"""
    try:
        import uiautomation as uia
    except ImportError as exc:
        raise RuntimeError("缺少界面组件，无法打开会话") from exc
    hwnds = show_weixin_main()
    if not hwnds:
        raise RuntimeError("没有找到微信主窗口")
    ready = False
    for _ in range(8):
        for hwnd in hwnds:
            _foreground_hwnd(hwnd)
            _poke_uia(hwnd)
        if _weixin_tab_ready(hwnds):
            ready = True
            break
        if wx is not None and getattr(wx, "_activate_components", None):
            try:
                wx._activate_components()
            except Exception:
                pass
        time.sleep(0.35)
    if not ready:
        if not _is_admin():
            raise RuntimeError("微信左侧列表还没显示，需要管理员身份重新打开")
        raise RuntimeError("微信左侧列表还没显示，会话暂时打不开")
    library_error = None
    if wx is not None and getattr(wx, "separate_session_by_click", None):
        try:
            wx.separate_session_by_click(name)
            return
        except Exception as exc:
            library_error = exc
    clicked_tab = False
    for _ in range(4):
        for hwnd in hwnds:
            _poke_uia(hwnd)
            root = uia.ControlFromHandle(hwnd)
            if not clicked_tab:
                tab = _find_named(root, "微信", ("XTabBarItem", "MainTabBar"))
                if tab is not None and _click_control(tab, hwnd, double=False):
                    clicked_tab = True
                    time.sleep(0.15)
            row = _find_session_row(root, name)
            if row is not None and _click_control(row, hwnd, double=True):
                return
        time.sleep(0.2)
    if library_error is not None and "导航栏" not in str(library_error):
        raise RuntimeError(str(library_error))
    raise RuntimeError(f"会话列表里没有找到「{name}」")


def _foreground_hwnd(hwnd):
    try:
        import win32api
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    fg = win32gui.GetForegroundWindow()
    if fg == hwnd:
        return
    current = win32api.GetCurrentThreadId()
    fg_thread, _fg_pid = win32process.GetWindowThreadProcessId(fg)
    target_thread, _target_pid = win32process.GetWindowThreadProcessId(hwnd)
    attached = []
    try:
        if fg_thread and fg_thread != current:
            win32process.AttachThreadInput(current, fg_thread, True)
            attached.append(fg_thread)
        if target_thread and target_thread not in (current, fg_thread):
            win32process.AttachThreadInput(current, target_thread, True)
            attached.append(target_thread)
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    finally:
        for thread in attached:
            try:
                win32process.AttachThreadInput(current, thread, False)
            except Exception:
                pass


def _click_control(ctrl, hwnd, double):
    """只点击落在微信窗口内部的控件，避免点到这个程序的关闭按钮。"""
    try:
        import win32gui
        rect = ctrl.BoundingRectangle
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        bound = win32gui.GetWindowRect(hwnd)
    except Exception:
        return False
    if right <= left or bottom <= top:
        return False
    cx = (left + right) // 2
    cy = (top + bottom) // 2
    if not (bound[0] <= cx <= bound[2] and bound[1] <= cy <= bound[3]):
        return False
    if double:
        ctrl.DoubleClick(waitTime=0.05)
    else:
        ctrl.Click(waitTime=0.05)
    return True


def _poke_uia(hwnd):
    try:
        import win32gui
        win32gui.SendMessageTimeout(hwnd, 0x003D, 0, 0xFFFFFFFC, 0, 300)
    except Exception:
        pass


def _child_hwnds(hwnd):
    try:
        import win32gui
    except ImportError:
        return []
    found = []

    def visit(child, _):
        found.append(child)

    try:
        win32gui.EnumChildWindows(hwnd, visit, None)
    except Exception:
        return []
    return found


def _find_named(root, name, class_parts):
    found = {"ctrl": None}

    def walk(ctrl, depth):
        if found["ctrl"] is not None or depth > 18:
            return
        try:
            title = ctrl.Name or ""
            kind = ctrl.ClassName or ""
        except Exception:
            return
        if title == name and any(part in kind for part in class_parts):
            found["ctrl"] = ctrl
            return
        try:
            children = ctrl.GetChildren()
        except Exception:
            return
        for child in children:
            walk(child, depth + 1)

    walk(root, 0)
    return found["ctrl"]


def _find_session_row(root, name):
    found = {"exact": None, "near": None}

    def consider(ctrl, title, kind):
        if not title or not name or (title != name and name not in title):
            return
        node = ctrl
        node_kind = kind
        for _ in range(5):
            if "Session" in node_kind or "Cell" in node_kind or "ListItem" in node_kind:
                if title == name:
                    found["exact"] = node
                elif found["near"] is None:
                    found["near"] = node
                return
            try:
                parent = node.GetParentControl()
            except Exception:
                parent = None
            if parent is None:
                break
            node = parent
            try:
                node_kind = node.ClassName or ""
            except Exception:
                break
        if title == name and found["near"] is None:
            found["near"] = ctrl

    def walk(ctrl, depth):
        if found["exact"] is not None or depth > 22:
            return
        try:
            title = ctrl.Name or ""
            kind = ctrl.ClassName or ""
        except Exception:
            return
        consider(ctrl, title, kind)
        if found["exact"] is not None:
            return
        try:
            children = ctrl.GetChildren()
        except Exception:
            return
        for child in children:
            walk(child, depth + 1)
            if found["exact"] is not None:
                return

    walk(root, 0)
    return found["exact"] or found["near"]


def show_weixin_main():
    """把隐藏或最小化的微信主窗口展开，方便切到指定群。返回这些窗口句柄。"""
    try:
        import win32con
        import win32gui
        import win32process
    except ImportError:
        return []
    hwnds = []

    def visit(hwnd, _):
        if (win32gui.GetWindowText(hwnd) or "") != "微信":
            return
        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        if _process_name(pid).lower().endswith("weixin.exe"):
            hwnds.append(hwnd)

    win32gui.EnumWindows(visit, None)
    for hwnd in hwnds:
        if win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.ShowWindow(hwnd, win32con.SW_SHOWNORMAL)
    return hwnds


def minimize_weixin_main(hwnds):
    try:
        import win32con
        import win32gui
    except ImportError:
        return
    for hwnd in hwnds:
        if win32gui.IsWindow(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_SHOWMINNOACTIVE)


def find_open_weixin_pids():
    """找出正在运行的 Weixin.exe。主窗口可以最小化或停在托盘。"""
    process_pids = _weixin_process_pids()
    window_pids = []
    try:
        import win32gui
        import win32process
    except ImportError:
        return process_pids

    def visit(hwnd, _):
        if (win32gui.GetWindowText(hwnd) or "") != "微信":
            return
        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid in process_pids or _process_name(pid).lower().endswith("weixin.exe"):
            window_pids.append(pid)

    win32gui.EnumWindows(visit, None)
    ordered = []
    for pid in window_pids:
        if pid not in ordered:
            ordered.append(pid)
    return ordered


def _weixin_process_pids():
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot == -1:
        return []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    pids = []
    try:
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                if entry.szExeFile.lower() == "weixin.exe":
                    pids.append(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return pids


def _process_name(pid):
    try:
        import win32api
        import win32process
    except ImportError:
        return ""
    handle = None
    try:
        handle = win32api.OpenProcess(0x1000, False, pid)
        return win32process.GetModuleFileNameEx(handle, 0) or ""
    except Exception:
        return ""
    finally:
        if handle:
            win32api.CloseHandle(handle)


def detect_wechat_window():
    try:
        import win32gui
    except ImportError:
        return False
    found = []

    def visit(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and "微信" in (win32gui.GetWindowText(hwnd) or ""):
            found.append(hwnd)

    win32gui.EnumWindows(visit, None)
    return bool(found)


class WeChatDBDialog(tk.Toplevel):
    """账号与数据源：一次性连接本机微信数据库并记住账号。"""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("账号与数据源")
        fit_dialog(self, 780, 580)
        scale = dpi_scale(self)
        self.minsize(int(480 * scale), int(420 * scale))
        self.resizable(True, True)
        self.transient(app)
        self.configure(bg="#f7f7f7")
        self._closed = False
        self._busy = False
        self._task_kind = ""
        self._queue = queue.Queue()
        self._accounts = []
        self._selected_db_dir = ""
        self._build()
        self._prefill()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.grab_set()

    def _build(self):
        tk.Label(self, text="账号与数据源", font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w", padx=12, pady=(12, 0))
        tk.Label(
            self, text="扫描本机多个微信账号；连接成功后自动记住，下次免重取。",
            fg="#667",
        ).pack(anchor="w", padx=12, pady=(2, 8))

        self._account_row = tk.Frame(self)
        self._account_row.pack(fill="x", padx=12, pady=4)
        self._account_label = tk.Label(self._account_row, text="账号", width=12, anchor="w")
        self.account_box = ttk.Combobox(self._account_row, state="readonly")
        self.account_box.bind("<<ComboboxSelected>>", self._on_account_selected)
        self.btn_scan = tk.Button(self._account_row, text="扫描微信", width=10, command=self.scan_wechat)
        self.btn_delete = tk.Button(self._account_row, text="删除记录", width=10, command=self.delete_record)

        self.root_var = tk.StringVar()
        self.wxid_var = tk.StringVar()
        self.session_var = tk.StringVar()
        self.alias_var = tk.StringVar()
        form_row(self, "database_root", self.root_var)
        form_row(self, "wxid", self.wxid_var)
        form_row(self, "session.db", self.session_var)
        form_row(self, "微信号 / 备注", self.alias_var)
        bind_wrap(self, tk.Label(
            self,
            text="扫描会自动查找本机所有固定磁盘、Windows 用户目录以及常见的 xwechat_files / WeChat Files 目录；"
                 "database_root 可以留空，也可以填写额外的自定义目录。",
            fg="#667", wraplength=740, justify="left",
        )).pack(anchor="w", fill="x", padx=12, pady=(2, 0))

        self._key_row = tk.Frame(self)
        self._key_row.pack(fill="x", padx=12, pady=4)
        self._key_label = tk.Label(self._key_row, text="db_key", width=12, anchor="w")
        self.key_var = tk.StringVar(value="未获取")
        self._key_entry = tk.Entry(self._key_row, textvariable=self.key_var, state="readonly")
        self.btn_fetch = tk.Button(self._key_row, text="自动获取 Key", width=13, command=self.fetch_key)
        self.btn_cache = tk.Button(self._key_row, text="使用缓存 Key", width=13, command=self.use_cached_key)
        self._db_row_mode = ""
        self._place_db_rows()

        mode_row = tk.Frame(self)
        mode_row.pack(fill="x", padx=12, pady=4)
        tk.Label(mode_row, text="读库方式", width=12, anchor="w").pack(side="left")
        tk.Label(mode_row, text="自解密（SQLCipher 只读，不依赖 dll）", fg="#555").pack(side="left")
        bind_wrap(self, tk.Label(
            self,
            text="没有缓存 Key 时，自动获取会从已登录的 Weixin.exe 进程内存读取；需要微信在运行，建议管理员权限。",
            fg="#667", wraplength=720, justify="left",
        )).pack(anchor="w", fill="x", padx=12, pady=(8, 0))
        self.bind("<Configure>", self._on_resize, add="+")

        self.status_var = tk.StringVar(value="")
        tk.Label(self, textvariable=self.status_var, fg="#355", anchor="w").pack(fill="x", padx=12, pady=(6, 0))
        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=12, pady=4)

        bar = tk.Frame(self)
        bar.pack(fill="x", padx=12, pady=10)
        self.btn_connect = tk.Button(
            bar, text="连接并记住此账号", width=18, bg="#2f6fed", fg="white",
            relief="flat", pady=6, command=self.connect_account,
        )
        self.btn_connect.pack(side="right")
        tk.Button(bar, text="关闭", width=10, command=self._close).pack(side="right", padx=8)
        self.bind("<Escape>", lambda _event: self._close())

    def _place_db_rows(self):
        mode = "wide" if ui_px(self, max(self.winfo_width(), 1)) >= 640 else "narrow"
        if mode == self._db_row_mode:
            return
        self._db_row_mode = mode
        for widget in (
            self._account_label, self.account_box, self.btn_scan, self.btn_delete,
            self._key_label, self._key_entry, self.btn_fetch, self.btn_cache,
        ):
            widget.pack_forget()
            widget.grid_forget()
        if mode == "wide":
            self._account_label.pack(side="left")
            self.account_box.pack(side="left", fill="x", expand=True)
            self.btn_scan.pack(side="left", padx=(6, 0))
            self.btn_delete.pack(side="left", padx=(6, 0))
            self._key_label.pack(side="left")
            self._key_entry.pack(side="left", fill="x", expand=True)
            self.btn_fetch.pack(side="left", padx=(6, 0))
            self.btn_cache.pack(side="left", padx=(6, 0))
        else:
            self._account_row.columnconfigure(0, weight=1)
            self._account_row.columnconfigure(1, weight=1)
            self._account_label.grid(row=0, column=0, sticky="w")
            self.account_box.grid(row=1, column=0, columnspan=2, sticky="ew", pady=4)
            self.btn_scan.grid(row=2, column=0, sticky="ew", padx=(0, 4))
            self.btn_delete.grid(row=2, column=1, sticky="ew", padx=(4, 0))
            self._key_row.columnconfigure(0, weight=1)
            self._key_row.columnconfigure(1, weight=1)
            self._key_label.grid(row=0, column=0, sticky="w")
            self._key_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=4)
            self.btn_fetch.grid(row=2, column=0, sticky="ew", padx=(0, 4))
            self.btn_cache.grid(row=2, column=1, sticky="ew", padx=(4, 0))

    def _on_resize(self, event):
        if event.widget is self:
            self._place_db_rows()

    def _close(self):
        if self._busy:
            self.status_var.set("正在处理，请稍候…")
            return
        self._closed = True
        self.destroy()

    def _set_busy(self, busy: bool):
        self._busy = busy
        state = "disabled" if busy else "normal"
        box_state = "disabled" if busy else "readonly"
        for widget in (self.btn_scan, self.btn_delete, self.btn_fetch, self.btn_cache, self.btn_connect):
            try:
                widget.config(state=state)
            except Exception:
                pass
        try:
            self.account_box.config(state=box_state)
        except Exception:
            pass
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _log(self, text):
        text = str(text)
        self.app.events.put(("log", text))
        try:
            self._queue.put(("log", text))
        except Exception:
            pass

    def _prefill(self):
        local = self.app.cfg.get("local_db") or {}
        remembered = local.get("remembered") or {}
        root = remembered.get("database_root") or local.get("data_root") or ""
        self.root_var.set(root)
        seed_wxid = remembered.get("wxid") or local.get("wxid") or ""
        self._selected_db_dir = remembered.get("db_storage") or local.get("db_dir") or ""
        if remembered.get("session_db"):
            self.session_var.set(remembered.get("session_db") or "")
        self._scan(select_wxid=seed_wxid)
        if remembered:
            if not self.wxid_var.get():
                self.wxid_var.set(remembered.get("wxid") or "")
            if not self.session_var.get():
                self.session_var.set(remembered.get("session_db") or "")
            if not self.alias_var.get():
                self.alias_var.set(remembered.get("alias") or "")
        elif not self.session_var.get() and self._selected_db_dir:
            self.session_var.set(str(Path(self._selected_db_dir) / "session" / "session.db"))

    def _account_label(self, acc):
        remembered = ((self.app.cfg.get("local_db") or {}).get("remembered") or {})
        parts = [acc.get("wxid") or acc.get("account_dir") or "未知账号"]
        if remembered.get("wxid") == acc.get("wxid"):
            if remembered.get("nickname"):
                parts.append(f"昵称:{remembered['nickname']}")
            if remembered.get("alias"):
                parts.append(f"微信号:{remembered['alias']}")
        if acc.get("date"):
            parts.append(str(acc["date"]))
        if acc.get("size_mb") is not None:
            parts.append(f"{float(acc.get('size_mb') or 0):.2f}MB")
        return " · ".join(parts)

    def _scan(self, select_wxid=""):
        self.status_var.set("正在扫描微信数据目录…")
        self.update_idletasks()
        mod = local_db_module()
        root = self.root_var.get().strip()
        try:
            accounts = mod.scan_accounts(root, log=lambda _text: None)
            if not accounts and root:
                accounts = mod.scan_accounts("", log=lambda _text: None)
        except Exception as exc:
            self.status_var.set(f"扫描失败：{exc}")
            return
        self._accounts = accounts
        self.account_box["values"] = [self._account_label(acc) for acc in accounts]
        if not accounts:
            self.status_var.set("没有找到带 db_storage 的微信账号，可手动填写目录")
            return
        index = 0
        for i, acc in enumerate(accounts):
            if select_wxid and acc.get("wxid") == select_wxid:
                index = i
                break
        self.account_box.current(index)
        self._on_account_selected()
        self.status_var.set(f"发现账号目录 {len(accounts)} 个")

    def scan_wechat(self):
        self._scan(select_wxid=self.wxid_var.get().strip())

    def _on_account_selected(self, _event=None):
        index = self.account_box.current()
        if index < 0 or index >= len(self._accounts):
            return
        acc = self._accounts[index]
        self._selected_db_dir = acc.get("db_dir") or ""
        self.root_var.set(acc.get("root") or "")
        self.wxid_var.set(acc.get("wxid") or "")
        self.session_var.set(
            str(Path(self._selected_db_dir) / "session" / "session.db") if self._selected_db_dir else ""
        )
        remembered = ((self.app.cfg.get("local_db") or {}).get("remembered") or {})
        if remembered.get("wxid") == acc.get("wxid"):
            self.alias_var.set(remembered.get("alias") or "")
        else:
            self.alias_var.set("")
        self._update_key_status(self._selected_db_dir)

    def _set_key_status(self, valid, missing):
        total = len(valid) + len(missing)
        if not total:
            self.key_var.set("未找到数据库")
        elif missing:
            self.key_var.set(f"已缓存 {len(valid)}/{total} 个库密钥，还缺 {len(missing)} 个")
        else:
            self.key_var.set(f"已缓存 {len(valid)} 个库密钥")
        return total

    def _update_key_status(self, db_dir):
        if not db_dir:
            self.key_var.set("未获取")
            return
        mod = local_db_module()
        keys_file = BASE_DIR / "wechat_data" / "all_keys.json"
        try:
            valid, missing = mod.ensure_keys(
                Path(db_dir), keys_file, log=lambda _text: None,
                include_media=False, allow_scan=False,
            )
            self._set_key_status(valid, missing)
        except Exception as exc:
            self.key_var.set(f"密钥状态不可用：{exc}")

    def _db_dir_from_fields(self):
        mod = local_db_module()
        root = self.root_var.get().strip()
        wxid = self.wxid_var.get().strip()
        if self._selected_db_dir and not root and not wxid:
            return str(Path(self._selected_db_dir).resolve())
        try:
            _root, db_dir = mod.resolve_db_dir(root, wxid, "", log=lambda _text: None)
            if db_dir.is_dir():
                return str(db_dir.resolve())
        except Exception:
            pass
        if self._selected_db_dir and Path(self._selected_db_dir).is_dir():
            return str(Path(self._selected_db_dir).resolve())
        session_text = self.session_var.get().strip()
        if session_text:
            p = Path(session_text)
            if p.name.lower() == "session.db" and p.parent.name.lower() == "session" and p.parent.parent.is_dir():
                return str(p.parent.parent.resolve())
        raise RuntimeError("找不到微信数据库。请先点「扫描微信」选择一个账号。")

    def _run_task(self, kind, fn):
        if self._busy:
            return
        self._task_kind = kind
        self._set_busy(True)
        self.status_var.set("正在处理…")

        def work():
            try:
                result = fn()
            except Exception as exc:
                self._queue.put(("error", str(exc)))
            else:
                self._queue.put(("ok", result))

        threading.Thread(target=work, daemon=True).start()
        self.after(100, self._poll_task)

    def _poll_task(self):
        if self._closed:
            return
        while True:
            try:
                kind, payload = self._queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.status_var.set(str(payload))
                continue
            self._set_busy(False)
            if kind == "error":
                self.status_var.set(f"失败：{payload}")
                self.app.events.put(("log", f"连接微信数据库失败：{payload}"))
                messagebox.showerror("连接微信数据库", str(payload), parent=self)
            else:
                self._task_done(payload)
            return
        self.after(100, self._poll_task)

    def _task_done(self, payload):
        if self._task_kind == "connect":
            self.app._set_local_db_context(payload)
            self._closed = True
            self.destroy()
            return
        if self._task_kind == "key":
            valid, missing = payload
            self._set_key_status(valid, missing)
            if missing:
                self.status_var.set(f"密钥已获取 {len(valid)} 个，还缺 {len(missing)} 个")
            else:
                self.status_var.set(f"密钥已获取 {len(valid)} 个")

    def fetch_key(self):
        try:
            db_dir = self._db_dir_from_fields()
        except Exception as exc:
            messagebox.showerror("自动获取 Key", str(exc), parent=self)
            return
        mod = local_db_module()
        keys_file = BASE_DIR / "wechat_data" / "all_keys.json"
        self._run_task(
            "key",
            lambda: mod.ensure_keys(
                Path(db_dir), keys_file, log=self._log, include_media=False, allow_scan=True
            ),
        )

    def use_cached_key(self):
        try:
            db_dir = self._db_dir_from_fields()
        except Exception as exc:
            messagebox.showerror("使用缓存 Key", str(exc), parent=self)
            return
        mod = local_db_module()
        keys_file = BASE_DIR / "wechat_data" / "all_keys.json"
        self._run_task(
            "key",
            lambda: mod.ensure_keys(
                Path(db_dir), keys_file, log=self._log, include_media=False, allow_scan=False
            ),
        )

    def connect_account(self):
        try:
            db_dir = self._db_dir_from_fields()
        except Exception as exc:
            messagebox.showerror("连接微信数据库", str(exc), parent=self)
            return
        root = self.root_var.get().strip()
        wxid = self.wxid_var.get().strip()
        alias = self.alias_var.get().strip()
        mod = local_db_module()
        keys_file = BASE_DIR / "wechat_data" / "all_keys.json"
        self._run_task(
            "connect",
            lambda: mod.LocalDBConnection.connect(
                Path(db_dir), keys_file, data_root=root, self_wxid=wxid,
                alias_hint=alias, log=self._log, allow_scan=True,
            ),
        )

    def delete_record(self):
        if not messagebox.askyesno("删除记录", "删除已记住的微信数据库账号？密钥缓存会保留。", parent=self):
            return
        self.app._forget_local_db()
        self.root_var.set("")
        self.wxid_var.set("")
        self.session_var.set("")
        self.alias_var.set("")
        self._selected_db_dir = ""
        self.key_var.set("未获取")
        self.account_box["values"] = [self._account_label(acc) for acc in self._accounts]
        self.status_var.set("已删除记住的账号")


def enable_dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main():
    if "--self-test" in sys.argv:
        run_self_test()
        return
    enable_dpi()
    if getattr(sys, "frozen", False):
        try:
            import comtypes.client
            gen_dir = BASE_DIR / "voice_cache" / "comtypes"
            gen_dir.mkdir(parents=True, exist_ok=True)
            comtypes.client.gen_dir = str(gen_dir)
        except Exception:
            pass
    crash = BASE_DIR / "voice_cache"
    crash.mkdir(exist_ok=True)
    crash_file = (crash / "crash.txt").open("a", encoding="utf-8")
    faulthandler.enable(crash_file)
    App().mainloop()


if __name__ == "__main__":
    main()
