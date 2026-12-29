from __future__ import annotations

import calendar
from datetime import date, timedelta
import re
from typing import Any

_TOD_RE = re.compile(
    r"^(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?"
    r"\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?$",
    re.IGNORECASE,
)
_JUST_NOW_RE = re.compile(r"^(?:just\s+now|刚刚|剛剛)$", re.IGNORECASE)
_REL_DAY_RE = re.compile(
    r"^(?P<day>today|yesterday|今天|昨天|前天)"
    r"(?:\s*(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?$",
    re.IGNORECASE,
)
_WEEKDAY_MAP: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "星期一": 0,
    "周一": 0,
    "週一": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "星期二": 1,
    "周二": 1,
    "週二": 1,
    "wednesday": 2,
    "wed": 2,
    "星期三": 2,
    "周三": 2,
    "週三": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "星期四": 3,
    "周四": 3,
    "週四": 3,
    "friday": 4,
    "fri": 4,
    "星期五": 4,
    "周五": 4,
    "週五": 4,
    "saturday": 5,
    "sat": 5,
    "星期六": 5,
    "周六": 5,
    "週六": 5,
    "sunday": 6,
    "sun": 6,
    "星期日": 6,
    "星期天": 6,
    "周日": 6,
    "周天": 6,
    "週日": 6,
    "週天": 6,
}
_WEEKDAY_RE = re.compile(
    r"^(?P<wd>Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
    r"|Mon|Tues?|Wed|Thur?s?|Fri|Sat|Sun"
    r"|(?:星期|周|週)[一二三四五六日天])"
    r"(?:\s*(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?$",
    re.IGNORECASE,
)
_FULL_YMD_RE = re.compile(
    r"^(?P<y>20\d{2}|19\d{2})\s*[-/.年]\s*(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})\s*日?"
    r"(?:\s+(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?$",
    re.IGNORECASE,
)
_BANNER_YMD_RE = re.compile(
    r"^(?P<y>20\d{2}|19\d{2})\s*[-/.年]\s*(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})\s*日?$"
)
_THREE_PART_SHORT_RE = re.compile(
    r"^(?P<a>\d{1,2})\s*[-/.]\s*(?P<b>\d{1,2})\s*[-/.]\s*(?P<c>\d{1,2})"
    r"(?:\s+(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?$",
    re.IGNORECASE,
)
_TWO_PART_MD_RE = re.compile(
    r"^(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})\s*日?"
    r"(?:\s*(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?$",
    re.IGNORECASE,
)
_EN_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_EN_MONTH_DATE_RE = re.compile(
    r"^(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+"
    r"(?P<d>\d{1,2})(?:,?\s*(?P<y>20\d{2}|19\d{2}))?"
    r"(?:\s+(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?$",
    re.IGNORECASE,
)
_DAY_FIRST_EN_MONTH_DATE_RE = re.compile(
    r"^(?P<d>\d{1,2})\s+"
    r"(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
    r"(?:,?\s*(?P<y>20\d{2}|19\d{2}))?"
    r"(?:\s+(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?$",
    re.IGNORECASE,
)
_CLOCK_EXTRACT_RE = re.compile(
    r"(?:(?P<cn_period>上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?"
    r"(?P<hh>\d{1,2}):(?P<mm>\d{2})(?::\d{2})?"
    r"(?:\s?(?P<ampm>[AP]M))?\s*$",
    re.IGNORECASE,
)
_TRAILING_TIME_SCROLLBAR_NOISE_RE = re.compile(r"(?:[\s/\\|｜丨¦]+|(?<!\.)\.)+$")
_SPACED_NUMERIC_SEP_RE = re.compile(
    r"(?<![A-HJ-NP-Za-km-np-z][OoIl])(?<![A-HJ-NP-Za-km-np-z])"
    r"(?<=[0-9OoIl|])\s*([:/\-.])\s*(?=[0-9OoIl|])"
)
_NUMERIC_DATE_TIME_TOKEN_RE = re.compile(
    r"^(?P<core>[0-9OoIl|:/\-.年月日]+)(?P<ampm>[AP]M)?$",
    re.IGNORECASE,
)
_NUMERIC_OCR_DIGIT_MAP = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"})

WECHAT_TIME_LIKE_RE = re.compile(
    r"^(?:"
    r"(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)?\s*\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?"
    r"|(?:Just\s+now|刚刚|剛剛)"
    r"|(?:Today|Yesterday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
    r"|Mon|Tues?|Wed|Thur?s?|Fri|Sat|Sun"
    r"|今天|昨天|前天|(?:星期|周|週)[一二三四五六日天])"
    r"(?:\s*(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?"
    r"|\d{1,2}\s*[./-]\s*\d{1,2}(?:\s*[./-]\s*\d{2,4})?"
    r"(?:\s+(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?"
    r"|\d{2,4}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{1,2}"
    r"(?:\s+(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,?\s*\d{4})?"
    r"(?:\s+\d{1,2}[:：]\d{2}(?:\s?[AP]M)?)?"
    r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?(?:,?\s*\d{4})?"
    r"(?:\s+\d{1,2}[:：]\d{2}(?:\s?[AP]M)?)?"
    r"|(?:\d{2,4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*日?"
    r"(?:\s*(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?)?"
    r")$",
    re.IGNORECASE,
)


def clean_time_ocr_noise(raw: str | None) -> str:
    """
    Normalize a raw Vision OCR timestamp candidate by stripping right-edge scrollbar
    hairline noise (`'/'`, `'|'`, `'丨'`, trailing single `'.'`) while preserving
    narrow-sidebar elisions (`'...'`, `'…'`), and repairing `O/0` & `I/l/1` digit
    confusions strictly inside numeric date/time tokens.
    """
    if not raw:
        return ""
    s = " ".join(raw.replace("：", ":").strip().split())
    if not s:
        return ""
    if s.endswith(("...", "…", "..", "⋯")):
        return s
    s = _TRAILING_TIME_SCROLLBAR_NOISE_RE.sub("", s).strip()
    if not s:
        return ""
    s = _SPACED_NUMERIC_SEP_RE.sub(r"\1", s)
    tokens: list[str] = []
    for tok in s.split(" "):
        m_num = _NUMERIC_DATE_TIME_TOKEN_RE.match(tok)
        if m_num is not None:
            core = m_num.group("core")
            ampm = m_num.group("ampm") or ""
            has_sep = any(ch in core for ch in ":/-.年月日")
            digit_cnt = sum(1 for ch in core if ch.isascii() and ch.isdigit())
            if has_sep and digit_cnt >= 2:
                core = core.translate(_NUMERIC_OCR_DIGIT_MAP)
            tokens.append(f"{core}{ampm}")
        else:
            tokens.append(tok)
    return " ".join(tokens)


def is_wechat_timestamp_like(raw: str | None) -> bool:
    """Return True if `raw` (after right-edge OCR noise cleanup) matches a WeChat timestamp."""
    cleaned = clean_time_ocr_noise(raw)
    return bool(cleaned and WECHAT_TIME_LIKE_RE.match(cleaned))
_BUCKET_YM_RE = re.compile(
    r"^(?:(?P<y>20\d{2}|19\d{2})\s*[-/.年]\s*(?P<m>\d{1,2})\s*月?"
    r"|(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+(?P<y2>20\d{2}|19\d{2}))$",
    re.IGNORECASE,
)


def parse_iso_date_arg(value: Any, param_name: str) -> date | None:
    """Parse an optional strict `YYYY-MM-DD` date argument, raising `ValueError` on invalid input."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{param_name} must be a 'YYYY-MM-DD' string or None")
    cleaned = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cleaned):
        raise ValueError(
            f"{param_name} must be formatted as 'YYYY-MM-DD' (got {value!r})"
        )
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"{param_name} is not a valid calendar date: {value!r}") from exc


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _resolve_yearless_month_day(
    m: int,
    d: int,
    *,
    today: date,
    explicit_year_ceiling: int | None = None,
) -> date | None:
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None
    start_year = (
        min(today.year, explicit_year_ceiling)
        if explicit_year_ceiling is not None
        else today.year
    )
    for offset in range(8):
        cand = _safe_date(start_year - offset, m, d)
        if cand is not None and cand <= today:
            return cand
    return None


def parse_history_date_banner(text: str) -> date | None:
    """Parse a sticky or inline `YYYY-MM-DD` / `YYYY年M月D日` banner in `Date` jump mode."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return None
    m = _BANNER_YMD_RE.match(cleaned)
    if m is None:
        return None
    return _safe_date(int(m.group("y")), int(m.group("m")), int(m.group("d")))


def resolve_wechat_date_with_year_flag(
    raw_time: str | None,
    *,
    today: date,
    banner_date: date | None = None,
    explicit_year_ceiling: int | None = None,
) -> tuple[date | None, bool]:
    """
    Resolve a WeChat timestamp label into `(resolved_date, had_explicit_year)`.

    `banner_date` (from `Date` timeline mode's `YYYY-MM-DD` section header) always
    takes precedence over relative row timestamps like `'Yesterday 21:31'`.
    """
    if banner_date is not None:
        return (banner_date, True)
    if not raw_time:
        return (None, False)
    cleaned = clean_time_ocr_noise(raw_time)
    if not cleaned:
        return (None, False)

    m_full = _FULL_YMD_RE.match(cleaned)
    if m_full is not None:
        dt = _safe_date(
            int(m_full.group("y")), int(m_full.group("m")), int(m_full.group("d"))
        )
        return (dt, dt is not None)

    m_3 = _THREE_PART_SHORT_RE.match(cleaned)
    if m_3 is not None:
        a, b, c = int(m_3.group("a")), int(m_3.group("b")), int(m_3.group("c"))
        # WeChat Mac uses Qt `yy/M/d` (e.g. `'24/11/13'`, `'25/10/5'`); support `M/d/yy` when `b > 12`.
        if 1 <= b <= 12 and 1 <= c <= 31:
            cand_ymd = _safe_date(2000 + a, b, c)
            if cand_ymd is not None and cand_ymd <= today + timedelta(days=1):
                return (cand_ymd, True)
        if 1 <= a <= 12 and 1 <= b <= 31:
            cand_mdy = _safe_date(2000 + c, a, b)
            if cand_mdy is not None and cand_mdy <= today + timedelta(days=1):
                return (cand_mdy, True)
        return (None, False)

    m_en = _EN_MONTH_DATE_RE.match(cleaned) or _DAY_FIRST_EN_MONTH_DATE_RE.match(cleaned)
    if m_en is not None:
        mon = _EN_MONTH_MAP.get(m_en.group("mon")[:3].lower())
        d_val = int(m_en.group("d"))
        if mon is not None:
            if m_en.group("y"):
                dt = _safe_date(int(m_en.group("y")), mon, d_val)
                return (dt, dt is not None)
            dt = _resolve_yearless_month_day(
                mon, d_val, today=today, explicit_year_ceiling=explicit_year_ceiling
            )
            return (dt, False)

    if _TOD_RE.match(cleaned) or _JUST_NOW_RE.match(cleaned):
        return (today, False)

    m_rel = _REL_DAY_RE.match(cleaned)
    if m_rel is not None:
        tok = m_rel.group("day").lower()
        if tok in ("today", "今天"):
            return (today, False)
        if tok in ("yesterday", "昨天"):
            return (today - timedelta(days=1), False)
        if tok == "前天":
            return (today - timedelta(days=2), False)

    m_wd = _WEEKDAY_RE.match(cleaned)
    if m_wd is not None:
        wd = _WEEKDAY_MAP.get(m_wd.group("wd").lower())
        if wd is not None:
            days_back = (today.weekday() - wd) % 7 or 7
            return (today - timedelta(days=days_back), False)

    m_2 = _TWO_PART_MD_RE.match(cleaned)
    if m_2 is not None:
        dt = _resolve_yearless_month_day(
            int(m_2.group("m")),
            int(m_2.group("d")),
            today=today,
            explicit_year_ceiling=explicit_year_ceiling,
        )
        return (dt, False)

    return (None, False)


def _extract_24h_clock(cleaned: str) -> tuple[int, int] | None:
    m = _CLOCK_EXTRACT_RE.search(cleaned)
    if m is None:
        return None
    hh = int(m.group("hh"))
    mm = int(m.group("mm"))
    if not (0 <= mm <= 59):
        return None
    ampm = (m.group("ampm") or "").upper()
    cn = m.group("cn_period") or ""
    if ampm == "PM" or cn in ("下午", "傍晚", "晚上"):
        if 1 <= hh <= 11:
            hh += 12
    elif ampm == "AM" or cn == "凌晨":
        if hh == 12:
            hh = 0
    if not (0 <= hh <= 23):
        return None
    return (hh, mm)


def resolve_wechat_sidebar_timestamp(
    raw_time: str | None,
    *,
    today: date,
) -> tuple[str | None, str | None]:
    """
    Resolve a WeChat left-sidebar row timestamp into `(last_message_date, last_message_at)`.

    Never propagates a downward `explicit_year_ceiling` because WeChat 4.2+ always
    prints explicit `YYYY/MM/DD` for prior-year rows and `MM/DD` for current-year rows,
    even when pinned or synced/draft rows appear out of chronological order.
    """
    cleaned = clean_time_ocr_noise(raw_time)
    if not cleaned:
        return (None, None)
    dt, _ = resolve_wechat_date_with_year_flag(
        cleaned, today=today, explicit_year_ceiling=None
    )
    if dt is None:
        return (None, None)
    iso_d = dt.isoformat()
    clock = _extract_24h_clock(cleaned)
    if clock is None:
        return (iso_d, iso_d)
    return (iso_d, f"{iso_d}T{clock[0]:02d}:{clock[1]:02d}")


def resolve_wechat_date(
    raw_time: str | None,
    *,
    today: date,
    banner_date: date | None = None,
    explicit_year_ceiling: int | None = None,
) -> date | None:
    """Convenience wrapper returning only the normalized `datetime.date` or `None`."""
    dt, _ = resolve_wechat_date_with_year_flag(
        raw_time,
        today=today,
        banner_date=banner_date,
        explicit_year_ceiling=explicit_year_ceiling,
    )
    return dt


def resolve_date_timeline_entry_date(
    raw_time: str | None,
    *,
    today: date,
    banner_date: date,
    saw_dated_row: bool = False,
) -> tuple[date, bool]:
    """
    Resolve an individual message row's `(date, had_explicit_day_signal)` inside WeChat's
    chronological `Date` jump timeline, where WeChat renders only one sticky `YYYY-MM-DD`
    header at the top of `list_area` while lower rows in the same viewport carry their own
    date/weekday/relative-day timestamps (e.g. `'Tuesday 06:33'` -> `'Thursday 15:12'`).
    """
    if not raw_time:
        return (banner_date, False)
    cleaned = " ".join(raw_time.replace("：", ":").strip().split())
    if not cleaned:
        return (banner_date, False)

    if _TOD_RE.match(cleaned) or _JUST_NOW_RE.match(cleaned):
        if saw_dated_row and today >= banner_date:
            return (today, True)
        return (banner_date, False)

    row_dt, _ = resolve_wechat_date_with_year_flag(cleaned, today=today)
    if row_dt is not None and row_dt >= banner_date:
        return (row_dt, True)
    return (banner_date, False)


def resolve_media_bucket_range(
    label: str,
    *,
    today: date,
) -> tuple[date, date] | None:
    """Resolve a WeChat `Media` grid section header into an inclusive `(start_date, end_date)`."""
    cleaned = " ".join(label.strip().split())
    if not cleaned:
        return None
    low = cleaned.casefold()
    if low in ("today", "今天"):
        return (today, today)
    if low in ("yesterday", "昨天"):
        yd = today - timedelta(days=1)
        return (yd, yd)
    if low in ("this week", "本周", "本週"):
        monday = today - timedelta(days=today.weekday())
        return (monday, today)
    if low in ("this month", "本月"):
        return (date(today.year, today.month, 1), today)
    m_ym = _BUCKET_YM_RE.match(cleaned)
    if m_ym is not None:
        if m_ym.group("y") and m_ym.group("m"):
            y_val, m_val = int(m_ym.group("y")), int(m_ym.group("m"))
        else:
            y_val = int(m_ym.group("y2"))
            m_val = _EN_MONTH_MAP.get((m_ym.group("mon") or "")[:3].lower(), 0)
        if 1 <= m_val <= 12:
            last_day = calendar.monthrange(y_val, m_val)[1]
            start = _safe_date(y_val, m_val, 1)
            end = _safe_date(y_val, m_val, last_day)
            if start is not None and end is not None:
                return (start, min(end, today) if (y_val, m_val) == (today.year, today.month) else end)
    return None
