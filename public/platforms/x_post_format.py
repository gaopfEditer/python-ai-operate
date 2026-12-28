# coding=utf-8
"""推特（X）专用正文格式。

只在发布到 X 时调用（public/index.py 的 x 分支），交易所平台仍使用原始正文。
- 开仓/信号类：整理成「$币种 方向 / 入场 / 止盈 / 止损」，去掉表头和原文造成的重复，
  去掉巨鲸来源的内部写法（「币种：#XAUUSDT」、价格后的「$」）。
- 平仓、结算、晒单类：不套开仓模板，保留原有分行，只做清理和长度控制。
- 按 X 加权长度（中文等宽字符算 2）限制在 280 以内；超长时先删补充说明，
  不删币种、方向、入场、止盈、止损。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional

X_MAX_WEIGHTED = 280

_HEADER_RE = re.compile(
    r"^【\s*(?P<coin>[^】\n]{1,40}?)\s*】\s*(?P<dir>做多|做空|多|空|long|short)?\s*(?:·\s*(?P<event>[^\n]*))?$",
    re.I,
)
_SETTLE_RE = re.compile(r"结算|結算|晒单|曬單|盈亏|盈虧|平仓|平倉|内部发车|內部發車|今日盈利|已止盈|已止损|已止損")
_INTERNAL_NOTE_RE = re.compile(r"kolvip-operate|发单序\s*=|日计\s*=", re.I)
_SIGNAL_HEAD_RE = re.compile(r"^【\s*(?P<coin>[^】\n]{1,40}?)\s*】\s*(?P<rest>[^\n]*)$")
_LABEL_LINE_RE = re.compile(
    r"^(?:币种|幣種|方向|杠杆|槓桿|入场|入場|进场|進場|建仓|建倉|止盈|止损|止損|目标|目標)\s*[:：]",
    re.I,
)
_PROMO_RE = re.compile(
    r"(?:会员|會員|专属策略|專屬策略|联系助理|聯繫助理|私信|入群|开户|開戶|带单|帶單|免费体验|免費體驗)",
    re.I,
)


def x_weighted_length(text: str) -> int:
    """X 加权长度：U+0000–U+10FF、U+2000–U+200D、U+2010–U+201F、U+2032–U+2037 算 1，其余算 2。"""
    n = 0
    for ch in text or "":
        o = ord(ch)
        if o <= 4351 or 8192 <= o <= 8205 or 8208 <= o <= 8223 or 8242 <= o <= 8247:
            n += 1
        else:
            n += 2
    return n


def _clean_price(s: str) -> str:
    s = str(s or "").strip()
    s = s.replace("＄", "$")
    # 价格后面的「$」（3598$ / 3598$ - 3600$）去掉；前面的 $ 也去掉，避免被识别成话题标签
    s = re.sub(r"(?<=\d)\s*\$", "", s)
    s = re.sub(r"\$(?=\d)", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" ·,，")


def _coin_tag(coin: str) -> str:
    c = str(coin or "").strip().lstrip("#$").upper()
    c = re.sub(r"(USDT|USDC|USD)$", "", c) if len(c) > 4 else c
    c = re.sub(r"[^A-Z0-9]", "", c)
    return f"${c}" if c else ""


def _dir_zh(d: str) -> str:
    s = str(d or "").strip().lower()
    if not s:
        return ""
    if "空" in s or s in ("short", "sell", "bear"):
        return "做空"
    if "多" in s or s in ("long", "buy", "bull"):
        return "做多"
    return ""


def _split_detail(line: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in re.split(r"\s+·\s+", line.strip()):
        m = re.match(r"^(入场|入場|止盈|止损|止損)\s*[:：]?\s*(.+)$", part.strip())
        if not m:
            continue
        key = m.group(1)
        val = m.group(2).strip()
        if key in ("入场", "入場"):
            out.setdefault("entry", val)
        elif key == "止盈":
            out.setdefault("tp", val)
        else:
            out.setdefault("sl", val)
    return out


def _norm_list(val: str) -> str:
    parts = [p.strip() for p in re.split(r"\s*(?:/|,|，|、)\s*", val or "") if p.strip()]
    return " / ".join(_clean_price(p) for p in parts)


def _is_noise_line(line: str, coin: str) -> bool:
    """原文里重复币种/方向/价位的行，或内部写法、引流、分隔线。"""
    s = line.strip()
    if not s:
        return True
    if _INTERNAL_NOTE_RE.search(s) or _PROMO_RE.search(s):
        return True
    if _LABEL_LINE_RE.match(s):
        return True
    if re.fullmatch(r"[\-—–_=·•▪◦*~#\s]{2,}", s):
        return True
    plain = re.sub(r"[^\w\u4e00-\u9fff]", "", s).upper()
    c = coin.lstrip("$").upper()
    if c and c in plain and len(plain) <= len(c) + 8:
        # 例如「💰 BTC ｜做多」「#INIT 輕倉市價多」「📉 XAU 做空」
        return True
    if re.fullmatch(r"[#$]?[A-Z0-9]{2,15}", plain):
        return True
    return False


def _truncate_weighted(text: str, limit: int) -> str:
    out: List[str] = []
    used = 0
    for ch in text:
        w = x_weighted_length(ch)
        if used + w > limit - 1:
            break
        out.append(ch)
        used += w
    return "".join(out).rstrip() + "…"


def _fit(core: List[str], extras: List[str], limit: int = X_MAX_WEIGHTED) -> str:
    extras = [e for e in extras if e.strip()]
    while True:
        body = "\n".join(core + extras).strip()
        if x_weighted_length(body) <= limit:
            return body
        if extras:
            extras.pop()
            continue
        # 核心字段本身超长：只能截断核心（极少见），保留开头的币种方向
        return _truncate_weighted(body, limit)


_EMBED_LABEL_RE = re.compile(r"(止盈|止损|止損|信心度|倍数|倍數|仓位|倉位|理由|注)\s*[:：]")


def _split_embedded_fields(entry: str) -> tuple:
    """入场字段里混进整段说明时，截出入场部分，并尽量取出其中的止盈/止损。"""
    s = str(entry or "").strip()
    m = _EMBED_LABEL_RE.search(s)
    if not m:
        return s, {}
    head = s[: m.start()].strip(" ，,。;；")
    tail = s[m.start():]
    out: Dict[str, str] = {}
    tp = re.search(r"止盈\s*[:：]\s*(.+?)(?=\s*(?:止损|止損|理由|注)\s*[:：]|$)", tail)
    sl = re.search(r"(?:止损|止損)\s*[:：]\s*(.+?)(?=\s*(?:理由|注)\s*[:：]|$)", tail)
    if tp:
        out["tp"] = tp.group(1).strip()
    if sl:
        out["sl"] = sl.group(1).strip()
    return head or s, out


def _format_signal(lines: List[str], meta: Dict[str, Any]) -> Optional[str]:
    first = lines[0].strip()
    m = _HEADER_RE.match(first)
    if m:
        coin = _coin_tag(m.group("coin") or str(meta.get("symbol") or ""))
        direction = _dir_zh(m.group("dir") or "") or _dir_zh(str(meta.get("direction") or ""))
        event = (m.group("event") or "").strip()
    else:
        # 方向字段本身是长句时（如「低倍做空、分批入场 …」），表头不符合标准格式
        m2 = _SIGNAL_HEAD_RE.match(first)
        if not m2:
            return None
        coin = _coin_tag(m2.group("coin") or str(meta.get("symbol") or ""))
        tail = m2.group("rest") or ""
        ev = re.search(r"·\s*([^·\n]*)$", tail)
        event = ev.group(1).strip() if ev else ""
        direction = _dir_zh(str(meta.get("direction") or "")) or _dir_zh(tail.split("·")[0])
    rest = lines[1:]
    fields: Dict[str, str] = {}
    if rest:
        fields = _split_detail(rest[0])
        if fields:
            rest = rest[1:]
    # 巨鲸四行写法 / 原文标签行里补齐缺失字段
    for ln in rest:
        lm = re.match(r"^\s*(方向|入场|入場|进场|進場|止盈|止损|止損)\s*[:：]\s*(.+)$", ln)
        if not lm:
            continue
        k, v = lm.group(1), lm.group(2).strip()
        if k == "方向":
            if not direction:
                direction = _dir_zh(v)
        elif k in ("入场", "入場", "进场", "進場"):
            fields.setdefault("entry", v)
        elif k == "止盈":
            fields.setdefault("tp", v)
        else:
            fields.setdefault("sl", v)
    head = " ".join(x for x in (coin, direction) if x).strip()
    core = [head] if head else []
    if event and event not in ("开仓/入场", "开仓", "入场"):
        core.append(event)
    if fields.get("entry"):
        entry_val, embedded = _split_embedded_fields(fields["entry"])
        for k, v in embedded.items():
            fields.setdefault(k, v)
        if entry_val:
            core.append(f"入场：{_clean_price(entry_val)}")
    if fields.get("tp"):
        core.append(f"止盈：{_norm_list(fields['tp'])}")
    if fields.get("sl"):
        core.append(f"止损：{_clean_price(fields['sl'])}")
    extras: List[str] = []
    for ln in rest:
        if _is_noise_line(ln, coin):
            continue
        extras.append(_clean_price_tokens(ln.strip()))
    if not core:
        return None
    return _fit(core, extras)


def _clean_price_tokens(s: str) -> str:
    s = s.replace("＄", "$")
    s = re.sub(r"(?<=\d)\s*\$(?!\w)", "", s)
    return s


def _format_generic(text: str, title: str) -> str:
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    t = (title or "").strip()
    if t and t not in text:
        lines = [t, ""] + lines
    cleaned: List[str] = []
    for ln in lines:
        if _INTERNAL_NOTE_RE.search(ln):
            continue
        ln = _clean_price_tokens(ln)
        if not ln.strip() and (not cleaned or not cleaned[-1].strip()):
            continue
        cleaned.append(ln)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    body = "\n".join(cleaned).strip()
    if x_weighted_length(body) <= X_MAX_WEIGHTED:
        return body
    # 结算/晒单超长：从末尾逐行删，保留开头标题与合计
    keep = list(cleaned)
    while len(keep) > 2 and x_weighted_length("\n".join(keep).strip() + "\n…") > X_MAX_WEIGHTED:
        # 优先删倒数第二行之前的明细行，保留最后的免责声明
        idx = len(keep) - 2 if len(keep) >= 3 else len(keep) - 1
        keep.pop(idx)
    body = "\n".join(keep).strip()
    if x_weighted_length(body) > X_MAX_WEIGHTED:
        body = _truncate_weighted(body, X_MAX_WEIGHTED)
    elif len(keep) < len(cleaned):
        body = body + "\n…"
        if x_weighted_length(body) > X_MAX_WEIGHTED:
            body = _truncate_weighted(body, X_MAX_WEIGHTED)
    return body


def format_x_post_text(text: str, title: str = "", meta: Optional[Dict[str, Any]] = None) -> str:
    """把将要发布的正文整理成推特格式。无法识别为信号时走通用清理。"""
    meta = meta or {}
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    t = str(title or "").strip()
    lines = [ln for ln in raw.split("\n")]
    is_settle = bool(_SETTLE_RE.search(t) or (lines and _SETTLE_RE.search(lines[0])))
    if raw and not is_settle and _SIGNAL_HEAD_RE.match(lines[0].strip()):
        out = _format_signal(lines, meta)
        if out:
            return out
    return _format_generic(raw, t)
