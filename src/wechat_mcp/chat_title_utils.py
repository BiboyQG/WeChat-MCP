from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import math
import re
from typing import Literal
import unicodedata

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .wechat_vision import Rect

try:
    import Foundation as _Foundation
except Exception:  # noqa: BLE001
    _Foundation = None  # type: ignore[assignment]

EMOJI_ATOM_PATTERN = (
    r"(?:[0-9#*]\ufe0f?\u20e3"
    r"|[\U0001f1e6-\U0001f1ff]{2}"
    r"|[\u231a-\u23f3\u2600-\u27bf\u2b05-\u2b07\u2b50\u2b55\u3297\u3299\U0001f000-\U0001faff]"
    r"(?:[\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]|\u200d[\u231a-\u23f3\u2600-\u27bf\u2b05-\u2b07\u2b50\u2b55\u3297\u3299\U0001f000-\U0001faff\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]+)*)"
)
EMOJI_CLUSTER_RE = re.compile(EMOJI_ATOM_PATTERN)
EMOJI_GROUP_RE = re.compile(rf"{EMOJI_ATOM_PATTERN}(?:\s*{EMOJI_ATOM_PATTERN})*")
_EMOJI_SUFFIX_SUB_RE = re.compile(
    r"(?:[…⋯]|(?:[.…•·・∙‧･⋯]\s*){2,}|[(\[（［]\s*\d+\s*[)\]）］]|[-_－]\s*\d)"
)
_TRAILING_OCR_ELLIPSIS_RE = re.compile(
    r"(?:[…⋯]+|(?:[.…•·・∙‧･⋯]\s*){2,})\s*$"
)
_WECOM_ORG_CHAR_CLASS = r"[A-Za-z0-9·•・∙‧･\-_\u2e80-\u9fff\uf900-\ufaff]"
_WECOM_ORG_PATTERN = (
    rf"{_WECOM_ORG_CHAR_CLASS}(?:{_WECOM_ORG_CHAR_CLASS}|\s(?!\s)){{0,30}}{_WECOM_ORG_CHAR_CLASS}"
)
_EMAIL_LIKE_AT_SUFFIX_RE = re.compile(
    r"^[A-Za-z0-9._+-]+(?:\.[A-Za-z0-9_-]+)*\.(?:com|cn|net|org|edu|gov|io|ai|co|me|hk|tw|jp|uk|de|fr)(?:\.[a-z]{2})?$",
    re.IGNORECASE,
)
_SINGLE_ASCII_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_INTERNAL_WECOM_ELLIPSIS_RE = re.compile(
    rf"(?:"
    rf"(?:[…⋯]+[.…•·・∙‧･⋯]*|(?:[.…•·・∙‧･⋯]\s*){{2,}})\s*[@＠]\s*({_WECOM_ORG_PATTERN})"
    rf"|(?<=[^\x00-\x7f\s.…•·・∙‧･⋯])[.·•・∙‧･]\s*[@＠]\s*({_WECOM_ORG_PATTERN})"
    rf"|(?<=[A-Za-z0-9]{{5}})(?<![Ii][Nn][Cc])(?<![Ll][Tt][Dd])(?<![Ll][Ll][Cc])(?<![Cc][Oo][Rr][Pp])[.·•・∙‧･]\s*[@＠]\s*({_WECOM_ORG_PATTERN})"
    rf")\s*$"
)
_NON_ELIDED_WECOM_ORG_RE = re.compile(
    rf"^(.+?)(\s*)([@＠])(\s*)({_WECOM_ORG_PATTERN})\s*$"
)
_ANY_TRAILING_AT_ORG_RE = re.compile(
    r"^(.+?)\s*[@＠]\s*([^\s@＠](?:[^@＠]{0,30}[^\s@＠])?)\s*$"
)
_CJK_OPEN_WRAPPER_CHARS = frozenset("《〈【「『（〔〖［([<")
_INTERIOR_EMOJI_OCR_SYM_RE = re.compile(
    r"^(.+?)(?:\s+[®©℗℠※°\u25a0-\u25ff∙]{1,2}\s+"
    r"|(?<=[\u4e00-\u9fff])[®©℗℠※°\u25a0-\u25ff∙]{1,2}(?=[\u4e00-\u9fffA-Za-z0-9]))(.+)$"
)
_BRACKET_COLON_HALFWIDTH_MAP = str.maketrans(
    {"（": "(", "）": ")", "【": "[", "】": "]", "：": ":"}
)
_BRACKET_COLON_FULLWIDTH_MAP = str.maketrans(
    {"(": "（", ")": "）", "[": "【", "]": "】", ":": "："}
)
_OPEN_TO_CLOSE_BRACKETS: dict[str, str] = {
    "（": "）",
    "(": ")",
    "【": "】",
    "[": "]",
    "「": "」",
    "『": "』",
    "《": "》",
}
_INLINE_OCR_EMOJI_BRIDGE_RE = re.compile(
    r"^([A-Za-z0-9]{1,4})([^\x00-\x7f])([A-Za-z0-9]{5,}.*)$"
)
_TRAILING_GROUP_COUNT_RE = re.compile(r"\s*[（(]\d+[)）]$")

# Pure-text Tier-1 emoji-OCR artifacts (strictly excludes bare digits/letters/CJK,
# circled group numbers ①..⑳ in \u2460-\u24ff, trademark ™, English apostrophes, and ASCII trailing dots).
_TIER1_LEAD_NOISE_RE = re.compile(r"^[&•·。°©®℗℠※\u25a0-\u25ff∙]+\s*")
_TIER1_TRAIL_BRIDGED_RE = re.compile(
    r"\s*(?:[。°®©℗℠\u25a0-\u25ff∙]|(?<=[^\x00-\x7f])\.)\s*[^\s0-9０-９()（）\[\]［］【】{}<>《》.…⋯]$"
)
_TIER1_TRAIL_ISOLATED_RE = re.compile(
    r"\s*(?:[©®℗℠°•·。‘’'&※\u25a0-\u25ff∙]{1,2}|＠|(?<=[^\x00-\x7f])\.)\s*$"
)
_PIXEL_INBOX_SYMBOL_TRAIL_RE = re.compile(
    r"\s*(?:[\u2460-\u24ff\u3251-\u32bf\u25a0-\u25ff∙©®℗℠°•·。‘’'&※《》<>＠@$¥€£]{1,2}\.?|(?<!\.)\.)\s*$"
)
_GROUP_SUFFIX_GUARD_CHARS = frozenset(
    "0123456789０１２３４５６７８９"
    "一二三四五六七八九十零百千甲乙丙丁戊己庚辛壬癸"
    "群组組队隊班部室会社團团站院系届期级級号號总總新老大小分主副"
)
_HARD_SIBLING_DISCRIMINATOR_CHARS = frozenset(
    "0123456789０１２３４５６７８９"
    "零一二三四五六七八九十百千万亿两壹贰叁肆伍陆柒捌玖拾"
    "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥"
)
_PAIRED_DISCRIMINATOR_GROUPS: tuple[frozenset[str], ...] = (
    frozenset("春夏秋冬"),
    frozenset("东西南北中"),
    frozenset("上下左右前后内外"),
    frozenset("大小新老旧高低"),
    frozenset("主副总分正反"),
    frozenset("初本研硕博"),
    frozenset("早晚"),
    frozenset("男女"),
    frozenset("买卖租售借贷收付"),
    frozenset("群组組队隊班部室会社團团站院系届期级級号號"),
)
_CJK_SIBLING_DISCRIMINATOR_CHARS = _GROUP_SUFFIX_GUARD_CHARS | _HARD_SIBLING_DISCRIMINATOR_CHARS | frozenset(
    "".join("".join(g) for g in _PAIRED_DISCRIMINATOR_GROUPS)
)

# 1:1 length-preserving fullwidth ASCII (`U+FF01..U+FF5E`, `U+3000`) and Japanese shinjitai
# folding table (pairs omitted by ICU `"Traditional-Simplified"` such as `団 -> 团`).
_SHINJITAI_TO_SIMPLIFIED: dict[str, str] = {
    "団": "团", "広": "广", "辺": "边", "図": "图", "発": "发", "気": "气", "楽": "乐", "実": "实",
    "関": "关", "鉄": "铁", "読": "读", "訳": "译", "観": "观", "険": "险", "験": "验", "黒": "黑",
    "円": "圆", "対": "对", "伝": "传", "転": "转", "芸": "艺", "沢": "泽", "浜": "滨", "竜": "龙",
    "畳": "叠", "県": "县", "経": "经", "続": "续", "総": "总", "緑": "绿", "練": "练", "縁": "缘",
    "聴": "听", "脳": "脑", "舗": "铺", "薬": "药", "蔵": "藏", "衛": "卫", "覚": "觉", "覧": "览",
    "証": "证", "評": "评", "試": "试", "話": "话", "詳": "详", "諸": "诸", "講": "讲", "謝": "谢",
    "譲": "让", "売": "卖", "購": "购", "軽": "轻", "遅": "迟", "銭": "钱", "録": "录", "顕": "显",
    "駅": "驿", "鶏": "鸡", "麺": "面", "黙": "默", "様": "样", "応": "应", "労": "劳", "営": "营",
    "厳": "严", "壊": "坏", "嬢": "娘", "専": "专", "戻": "戾", "払": "拂", "抜": "拔", "択": "择",
    "拠": "据", "拡": "扩", "捜": "搜", "掲": "揭", "揺": "摇", "摂": "摄", "撃": "击", "斎": "斋",
    "暁": "晓", "桜": "樱", "検": "检", "権": "权", "歓": "欢", "歩": "步", "歯": "齿", "毎": "每",
    "渋": "涩", "満": "满", "滝": "泷", "瀬": "濑", "焼": "烧", "犠": "牺", "猟": "猎", "獣": "兽",
    "砕": "碎", "稲": "稻", "穂": "穗", "粋": "粹", "粛": "肃", "糸": "丝", "絵": "绘", "継": "继",
    "繊": "纤", "縦": "纵", "績": "绩", "織": "织", "縄": "绳", "職": "职", "膚": "肤", "臓": "脏",
    "荘": "庄", "薫": "薰", "虜": "虏", "覇": "霸", "豊": "丰", "賛": "赞", "躍": "跃", "逓": "递",
    "郷": "乡", "酔": "醉", "醸": "酿", "釈": "释", "鉱": "矿", "銃": "铳", "鋭": "锐", "鋳": "铸",
    "錬": "炼", "鎌": "镰", "鎮": "镇", "闘": "斗", "陥": "陷", "隠": "隐", "隣": "邻", "隷": "隶",
    "雑": "杂", "霊": "灵", "響": "响", "頚": "颈", "頬": "颊", "頼": "赖", "顔": "颜", "駆": "驱",
    "騒": "骚", "髄": "髓", "髪": "发", "鮎": "鲇", "鰐": "鳄", "鳩": "鸠", "斉": "齐", "齢": "龄",
}
_CJK_CHAR_TRANSLATION_MAP = str.maketrans(
    {
        **{chr(0xFF01 + i): chr(0x0021 + i) for i in range(94)},
        "\u3000": " ",
        "【": "[",
        "】": "]",
        **{k: v for k, v in _SHINJITAI_TO_SIMPLIFIED.items() if k != v},
    }
)

SIDEBAR_SUBVIEW_FOLDER_NAMES = frozenset(
    {
        "minimized groups",
        "collapsed groups",
        "collapsed group chats",
        "folded groups",
        "folded group chats",
        "折叠的群聊",
        "折叠群聊",
        "收纳的群聊",
        "收纳的群组",
    }
)
SIDEBAR_OFFICIAL_ACCOUNT_FOLDER_NAMES = frozenset(
    {
        "official accounts",
        "公众号",
        "官方账号",
        "官方帐号",
    }
)
SIDEBAR_SERVICE_ACCOUNT_FOLDER_NAMES = frozenset(
    {
        "service accounts",
        "服务号",
        "服务账号",
        "服务帐号",
        "服务号消息",
    }
)
SIDEBAR_AGGREGATOR_ROW_NAMES = (
    SIDEBAR_SUBVIEW_FOLDER_NAMES
    | SIDEBAR_OFFICIAL_ACCOUNT_FOLDER_NAMES
    | SIDEBAR_SERVICE_ACCOUNT_FOLDER_NAMES
)


@lru_cache(maxsize=4096)
def normalize_cjk_script(text: str) -> str:
    """
    Fold Traditional/variant CJK ideographs, Japanese shinjitai (`団 -> 团`), and
    fullwidth ASCII (`＠ -> @`) into canonical 1:1 Simplified/halfwidth forms without
    changing string length or collapsing circled group numbers (`①..⑳`) or ellipses (`…`).
    """
    if not text or text.isascii():
        return text
    out = text
    if _Foundation is not None:
        try:
            ns = _Foundation.NSString.stringWithString_(out)
            transformed = ns.stringByApplyingTransform_reverse_(
                "Traditional-Simplified", False
            )
            if transformed is not None:
                cand = str(transformed)
                if len(cand) == len(out):
                    out = cand
        except Exception:  # noqa: BLE001
            pass
    return out.translate(_CJK_CHAR_TRANSLATION_MAP)


_MIDDLE_DOT_FOLD_MAP = str.maketrans(
    {
        "・": "·",
        "•": "·",
        "∙": "·",
        "‧": "·",
        "･": "·",
        "⋅": "·",
    }
)


def fold_middle_dots(text: str) -> str:
    """Unify middle-dot / interpunct OCR glyph variants (`・`, `•`, `∙`, `‧`, `･`) to `'·'`."""
    return text.translate(_MIDDLE_DOT_FOLD_MAP) if text else text


def _script_compact_fold(text: str) -> str:
    return re.sub(
        r"\s+", "", fold_middle_dots(normalize_cjk_script(text)).strip()
    ).casefold()


def classify_non_chat_folder_name(
    name: str | None,
) -> Literal["minimized_groups", "official_accounts", "service_accounts"] | None:
    """
    Classify WeChat 4.x left-sidebar folder/aggregator rows that are not chat
    conversations, including narrow-column / long-timestamp elided variants such as
    `'Official Ac...'`, `'Service Ac...'`, `'Minimized G...'`, and `'折叠的群…'`.
    """
    if not name or not name.strip():
        return None
    folded = " ".join(normalize_cjk_script(name).strip().split()).casefold()
    if folded in SIDEBAR_SUBVIEW_FOLDER_NAMES:
        return "minimized_groups"
    if folded in SIDEBAR_OFFICIAL_ACCOUNT_FOLDER_NAMES:
        return "official_accounts"
    if folded in SIDEBAR_SERVICE_ACCOUNT_FOLDER_NAMES:
        return "service_accounts"
    pref, is_el, el_org = split_elided_chat_title(name)
    if is_el and el_org is None and pref:
        p_compact = _script_compact_fold(pref)
        cjk_n = sum(1 for ch in p_compact if _is_cjk_ideograph(ch))
        if len(p_compact) >= 9 or (cjk_n >= 3 and len(p_compact) == cjk_n):
            for fn in SIDEBAR_SUBVIEW_FOLDER_NAMES:
                if _script_compact_fold(fn).startswith(p_compact):
                    return "minimized_groups"
            for fn in SIDEBAR_OFFICIAL_ACCOUNT_FOLDER_NAMES:
                if _script_compact_fold(fn).startswith(p_compact):
                    return "official_accounts"
            for fn in SIDEBAR_SERVICE_ACCOUNT_FOLDER_NAMES:
                if _script_compact_fold(fn).startswith(p_compact):
                    return "service_accounts"
    return None


def is_sidebar_subview_folder_name(name: str | None) -> bool:
    return classify_non_chat_folder_name(name) == "minimized_groups"


def is_sidebar_aggregator_name(name: str | None) -> bool:
    return classify_non_chat_folder_name(name) is not None


def format_non_chat_folder_error(name: str) -> tuple[str, str]:
    """Return `(error_code, message)` for non-conversation sidebar folder/aggregator targets."""
    cleaned = name.strip()
    kind = classify_non_chat_folder_name(cleaned)
    if kind == "minimized_groups":
        return (
            "not_a_chat_session",
            (
                f"{cleaned!r} is WeChat's folded-groups sidebar folder, not a single chat "
                "conversation. Pass the target group's own name directly to open or search it."
            ),
        )
    return (
        "not_a_chat_session",
        (
            f"{cleaned!r} is a WeChat sidebar account-feed aggregator row, not a chat "
            "conversation."
        ),
    )


@dataclass(frozen=True)
class EmojiEdgeFlags:
    """Color-emoji pixel presence inside vs immediately outside a title's OCR box."""

    lead_in_box: bool = False
    lead_outside: bool = False
    trail_in_box: bool = False
    trail_outside: bool = False
    interior_emoji: bool = False

    @property
    def has_lead(self) -> bool:
        return self.lead_in_box or self.lead_outside

    @property
    def has_trail(self) -> bool:
        return self.trail_in_box or self.trail_outside

    @property
    def any_emoji(self) -> bool:
        return self.has_lead or self.has_trail

    @property
    def any_box_emoji(self) -> bool:
        return self.any_emoji or self.interior_emoji


def normalize_chat_title(name: str) -> str:
    """Strip trailing group member counts such as `'My Group (23)'` or `'My Group（23）'`."""
    cleaned = name.strip()
    return _TRAILING_GROUP_COUNT_RE.sub("", cleaned).strip()


def _has_valid_wecom_stem_length(stem: str) -> bool:
    folded = _script_compact_fold(stem)
    if len(folded) >= 3:
        return True
    return sum(1 for ch in folded if "\u4e00" <= ch <= "\u9fff") >= 2


def _is_valid_non_elided_wecom_org(
    stem: str,
    left_ws: str,
    at_char: str,
    right_ws: str,
    cand_org: str,
) -> bool:
    if not cand_org or not _has_valid_wecom_stem_length(stem):
        return False
    if _EMAIL_LIKE_AT_SUFFIX_RE.match(cand_org):
        return False
    # Preserve unspaced single-token pure-ASCII group names like "FinNLP@ACL".
    if (
        at_char == "@"
        and not left_ws
        and not right_ws
        and _SINGLE_ASCII_TOKEN_RE.match(cand_org)
    ):
        return False
    return True


def split_elided_chat_title(title: str) -> tuple[str, bool, str | None]:
    """
    Split a WeChat sidebar / search row title into `(prefix_without_ellipsis, was_elided, wecom_org)`,
    recognizing both trailing ellipses (`…`, `⋯`, `...`, `.••`) and internal ellipses
    immediately preceding a WeCom external-group `@OrgName` suffix (`'饭团福…@饭団外卖'`).
    """
    cleaned = title.strip()
    if not cleaned:
        return ("", False, None)
    m_wecom = _INTERNAL_WECOM_ELLIPSIS_RE.search(cleaned)
    if m_wecom is not None and m_wecom.start() > 0:
        pref = cleaned[: m_wecom.start()].rstrip()
        raw_org = m_wecom.group(1) or m_wecom.group(2) or m_wecom.group(3) or ""
        org = " ".join(raw_org.strip().split()) or None
        if pref and org and not _EMAIL_LIKE_AT_SUFFIX_RE.match(org):
            return (pref, True, org)
    m = _TRAILING_OCR_ELLIPSIS_RE.search(cleaned)
    if m is None or m.start() == 0:
        return (cleaned, False, None)
    return (cleaned[: m.start()].rstrip(), True, None)


def split_elided_chat_prefix(title: str) -> tuple[str, bool]:
    """
    Split a WeChat sidebar / search row title into `(prefix_without_ellipsis, was_elided)`,
    recognizing Unicode ellipses (`…`, `⋯`), Vision OCR dot/bullet clusters (`...`, `.••`),
    and WeCom elided titles (`'饭团福…@饭団外卖'`).
    """
    pref, is_el, _ = split_elided_chat_title(title)
    return (pref, is_el)


def split_wecom_org_suffix(title: str) -> tuple[str, str | None, bool]:
    """
    Extract an optional WeCom `@OrgName` suffix from `title`, returning
    `(base_title, org_name_or_none, was_elided_before_at)` while preserving
    unspaced single-token ASCII `@ACL` titles and email addresses.
    """
    cleaned = title.strip()
    if not cleaned:
        return ("", None, False)
    pref, is_el, org = split_elided_chat_title(cleaned)
    if is_el and org is not None:
        return (pref, org, True)
    noise_stripped = split_emoji_ocr_noise(cleaned)[0] or cleaned
    for probe in dict.fromkeys((cleaned, noise_stripped)):
        m = _NON_ELIDED_WECOM_ORG_RE.match(probe)
        if m is not None:
            stem = m.group(1).rstrip()
            left_ws, at_char, right_ws = m.group(2), m.group(3), m.group(4)
            cand_org = " ".join(m.group(5).strip().split())
            if _is_valid_non_elided_wecom_org(
                stem, left_ws, at_char, right_ws, cand_org
            ):
                return (stem, cand_org, False)
    return (cleaned, None, False)


def has_meaningful_elided_prefix(
    prefix: str, *, wecom_org: str | None = None
) -> bool:
    """Require >=4 non-ASCII/CJK characters, >=6 non-space chars, or leading CJK bracket + >=3 CJK chars."""
    compact = re.sub(r"\s+", "", prefix.strip())
    if len(compact) >= 6:
        return True
    non_ascii_alnum = sum(1 for ch in compact if ord(ch) > 127 and ch.isalnum())
    if non_ascii_alnum >= 4:
        return True
    if (
        non_ascii_alnum >= 3
        and len(compact) >= 4
        and compact[0] in _CJK_OPEN_WRAPPER_CHARS
    ):
        return True
    if wecom_org and wecom_org.strip():
        org_compact = re.sub(r"\s+", "", wecom_org.strip())
        if (non_ascii_alnum >= 2 or len(compact) >= 3) and has_meaningful_elided_prefix(
            f"{compact}{org_compact}"
        ):
            return True
    return False


def is_meaningful_elided_title(title: str) -> bool:
    """Return True when `title` is elided and carries a meaningful prefix (including WeCom `…@Org`)."""
    pref, is_el, org = split_elided_chat_title(title)
    return is_el and has_meaningful_elided_prefix(pref, wecom_org=org)


def _compact_fold(text: str) -> str:
    return _script_compact_fold(text)


def _is_cjk_ideograph(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


_CJK_GLYPH_FONT_PATHS = (
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
)


@lru_cache(maxsize=1)
def _load_cjk_glyph_font() -> ImageFont.FreeTypeFont | None:
    for fp in _CJK_GLYPH_FONT_PATHS:
        try:
            return ImageFont.truetype(fp, 36)
        except Exception:  # noqa: BLE001
            continue
    return None


@lru_cache(maxsize=2048)
def _cjk_glyph_vector(ch: str) -> tuple[float, ...] | None:
    font = _load_cjk_glyph_font()
    if font is None or len(ch) != 1:
        return None
    im = Image.new("L", (44, 44), 0)
    dr = ImageDraw.Draw(im)
    bb = dr.textbbox((0, 0), ch, font=font)
    gw = max(1, bb[2] - bb[0])
    gh = max(1, bb[3] - bb[1])
    dr.text(((44 - gw) / 2.0 - bb[0], (44 - gh) / 2.0 - bb[1]), ch, fill=255, font=font)
    im = im.filter(ImageFilter.GaussianBlur(1.2))
    raw = [float(v) for v in im.tobytes()]
    mean = sum(raw) / len(raw)
    centered = [v - mean for v in raw]
    norm = math.sqrt(sum(v * v for v in centered))
    if norm <= 1e-6:
        return None
    return tuple(v / norm for v in centered)


@lru_cache(maxsize=4096)
def _cjk_glyph_similarity(ch_a: str, ch_b: str) -> float:
    if ch_a == ch_b:
        return 1.0
    va = _cjk_glyph_vector(ch_a)
    vb = _cjk_glyph_vector(ch_b)
    if va is None or vb is None:
        return 0.0
    return sum(xa * xb for xa, xb in zip(va, vb))


def matches_cjk_ocr_drift(
    a: str,
    b: str,
    *,
    is_prefix: bool = False,
    max_diffs: int = 1,
) -> bool:
    """
    Match two long CJK titles (`>= 6` chars, `>= 5` CJK ideographs) that differ by
    at most `max_diffs` (`1` for elided-prefix lookup, `2` for post-click header verification
    when `>= 6` CJK chars and `>= 4` positional matches remain) visually confusable
    (`>= 0.75` blurred glyph cosine similarity), non-leading, non-discriminator CJK glyphs.

    Strictly forbids index-0 (surname/head-character) mismatches, final-character
    mismatches on full titles, semantically distinct characters (`深/广`, `医/法`, `王/李`),
    and any numeral/ordinal/directional discriminator char.
    """
    norm_a = normalize_chat_title(a) or a.strip()
    norm_b = normalize_chat_title(b) or b.strip()
    if not norm_a or not norm_b or max_diffs < 1:
        return False
    clean_a = split_emoji_ocr_noise(norm_a)[0] or norm_a
    clean_b = split_emoji_ocr_noise(norm_b)[0] or norm_b
    raw_ca_full = re.sub(r"\s+", "", clean_a).casefold()
    raw_cb_full = re.sub(r"\s+", "", clean_b).casefold()
    fa = _script_compact_fold(clean_a)
    fb = _script_compact_fold(clean_b)
    if is_prefix:
        if len(fa) < len(fb):
            return False
        ca = fa[: len(fb)]
        cb = fb
    else:
        if len(fa) != len(fb):
            return False
        ca, cb = fa, fb

    if len(cb) < 6 or ca == cb:
        return False
    cjk_cnt = sum(1 for ch in cb if _is_cjk_ideograph(ch))
    eff_max = min(max_diffs, 2 if (cjk_cnt >= 6 and len(cb) >= 6) else 1)
    if cjk_cnt < 5:
        return False

    diffs = [idx for idx, (xa, xb) in enumerate(zip(ca, cb)) if xa != xb]
    if not (1 <= len(diffs) <= eff_max):
        return False
    if len(cb) - len(diffs) < 4:
        return False
    aligned_raw = len(raw_ca_full) == len(fa) and len(raw_cb_full) == len(fb)
    for diff_i in diffs:
        if diff_i == 0:
            return False
        if not is_prefix and diff_i == len(cb) - 1:
            return False
        ca_ch, cb_ch = ca[diff_i], cb[diff_i]
        if not (_is_cjk_ideograph(ca_ch) and _is_cjk_ideograph(cb_ch)):
            return False
        if (
            ca_ch in _HARD_SIBLING_DISCRIMINATOR_CHARS
            or cb_ch in _HARD_SIBLING_DISCRIMINATOR_CHARS
        ):
            return False
        if any(
            ca_ch in grp and cb_ch in grp for grp in _PAIRED_DISCRIMINATOR_GROUPS
        ):
            return False
        best_sim = _cjk_glyph_similarity(ca_ch, cb_ch)
        if aligned_raw:
            best_sim = max(
                best_sim,
                _cjk_glyph_similarity(raw_ca_full[diff_i], raw_cb_full[diff_i]),
            )
        if best_sim < 0.75:
            return False
    return True


_WECOM_ORG_INSERT_DELETE_GUARD = _CJK_SIBLING_DISCRIMINATOR_CHARS | frozenset(
    "云网银集团科技国际控股中国"
)


_IL_ISOLATED_BOUNDARY_CHARS = frozenset(" \t-_/(（【[《〈「『)）】]》〉」』:：·•.")


def _compact_with_token_isolation(raw: str) -> tuple[str, list[bool], list[str]]:
    """
    Fold `raw` to compact script-normalized characters while tracking each compacted
    character's original pre-lowered character and whether it was an isolated 1-char token.
    """
    script_norm = normalize_cjk_script(raw)
    chars: list[str] = []
    raw_chars: list[str] = []
    isolated_flags: list[bool] = []
    n = len(script_norm)
    for i, ch in enumerate(script_norm):
        if ch.isspace():
            continue
        prev_b = i == 0 or script_norm[i - 1] in _IL_ISOLATED_BOUNDARY_CHARS
        next_b = i == n - 1 or script_norm[i + 1] in _IL_ISOLATED_BOUNDARY_CHARS
        chars.append(ch.casefold())
        raw_chars.append(ch)
        isolated_flags.append(prev_b and next_b)
    return ("".join(chars), isolated_flags, raw_chars)


def matches_latin_il_ocr_drift(
    a: str,
    b: str,
    *,
    is_prefix: bool = False,
    max_diffs: int = 2,
) -> bool:
    """
    Match two titles (`>= 5` compact chars, `>= 4` exact matches) that differ strictly
    by sans-serif Latin `'I'` <-> `'l'` OCR confusions (e.g. `'手写AI-...'` vs `'手写Al-...'`,
    `'AIGC'` vs `'AlGC'`, `'CIaude'` vs `'Claude'`), while rejecting isolated single-letter
    designators (`'Team I'` vs `'Team L'`, `'Group-I'` vs `'Group-l'`).
    """
    norm_a = normalize_chat_title(a) or a.strip()
    norm_b = normalize_chat_title(b) or b.strip()
    if not norm_a or not norm_b or max_diffs < 1:
        return False
    clean_a = split_emoji_ocr_noise(norm_a)[0] or norm_a
    clean_b = split_emoji_ocr_noise(norm_b)[0] or norm_b
    fa, iso_a, raw_a = _compact_with_token_isolation(clean_a)
    fb, iso_b, raw_b = _compact_with_token_isolation(clean_b)
    if is_prefix:
        if len(fa) < len(fb):
            return False
        ca = fa[: len(fb)]
        iso_a = iso_a[: len(fb)]
        raw_a = raw_a[: len(fb)]
        cb = fb
    else:
        if len(fa) != len(fb):
            return False
        ca, cb = fa, fb

    if len(cb) < 5 or ca == cb:
        return False
    diffs = [idx for idx, (xa, xb) in enumerate(zip(ca, cb)) if xa != xb]
    if not (1 <= len(diffs) <= max_diffs):
        return False
    if len(cb) - len(diffs) < 4:
        return False

    for idx in diffs:
        if iso_a[idx] or iso_b[idx]:
            return False
        ra, rb = raw_a[idx], raw_b[idx]
        # Require uppercase 'I' vs lowercase 'l' (never uppercase 'L' or digit '1').
        if {ra, rb} != {"I", "l"}:
            return False
    return True


def matches_interior_symbol_emoji_ocr(
    candidate: str,
    requested: str,
    *,
    candidate_edges: EmojiEdgeFlags | None = None,
    is_prefix: bool = False,
) -> bool:
    """
    Match when `requested` contains an interior Vision emoji-substitute symbol
    (`®`, `©`, `℗`, `℠`, `※`, `°`, geometric block) separating `left` and `right`
    stems (`'<name> ® <suffix>'`), and `candidate` has identical `left` and `right`
    stems around either a real Unicode emoji / `<=2` non-alphanumeric symbol span or
    (when pixel evidence confirms an in-box emoji) an omitted inline glyph.
    """
    norm_req = normalize_chat_title(requested) or requested.strip()
    norm_cand = normalize_chat_title(candidate) or candidate.strip()
    if not norm_req or not norm_cand:
        return False
    m = _INTERIOR_EMOJI_OCR_SYM_RE.match(norm_req)
    if m is None:
        return False
    left_raw = m.group(1).strip()
    right_raw = m.group(2).strip()
    left_fold = _script_compact_fold(left_raw)
    right_fold = _script_compact_fold(right_raw)
    if not left_fold or not right_fold or (len(left_fold) + len(right_fold)) < 4:
        return False

    cand_fold_raw = normalize_cjk_script(norm_cand.strip())
    cand_compact = _script_compact_fold(cand_fold_raw)
    if len(cand_compact) < len(left_fold) + len(right_fold):
        return False
    if not cand_compact.startswith(left_fold):
        return False

    has_pixel_or_unicode_emoji = bool(
        (candidate_edges is not None and candidate_edges.any_box_emoji)
        or EMOJI_CLUSTER_RE.search(norm_cand)
    )

    if not is_prefix:
        if not cand_compact.endswith(right_fold):
            return False
        mid_compact = cand_compact[len(left_fold) : len(cand_compact) - len(right_fold)]
        if not mid_compact:
            return has_pixel_or_unicode_emoji
        mid_no_emoji = EMOJI_GROUP_RE.sub("", mid_compact)
        if any(ch.isalnum() or _is_cjk_ideograph(ch) for ch in mid_no_emoji):
            return False
        return len(mid_no_emoji) <= 2

    rest = cand_compact[len(left_fold) :]
    rest_no_lead_emoji = EMOJI_GROUP_RE.sub("", rest, count=1) if re.match(
        rf"^{EMOJI_ATOM_PATTERN}", rest
    ) else rest
    had_lead_emoji = len(rest_no_lead_emoji) < len(rest)
    max_sym = min(2, len(rest_no_lead_emoji))
    for sym_len in range(0, max_sym + 1):
        mid_sym = rest_no_lead_emoji[:sym_len]
        if any(ch.isalnum() or _is_cjk_ideograph(ch) for ch in mid_sym):
            break
        if rest_no_lead_emoji[sym_len:].startswith(right_fold):
            if sym_len == 0 and not had_lead_emoji:
                if has_pixel_or_unicode_emoji:
                    return True
                continue
            return True
    return False


def _extract_wecom_parts_for_header(title: str) -> tuple[str, str | None, bool]:
    norm = normalize_chat_title(title) or title.strip()
    if not norm:
        return ("", None, False)
    base, org, is_el = split_wecom_org_suffix(norm)
    if org is None:
        clean = split_emoji_ocr_noise(norm)[0] or norm
        m_any = _ANY_TRAILING_AT_ORG_RE.match(clean)
        if m_any is not None:
            cand_base = m_any.group(1).rstrip()
            cand_org = " ".join(m_any.group(2).strip().split())
            pref_b, el_b, _ = split_elided_chat_title(cand_base)
            if el_b and pref_b:
                cand_base, is_el = pref_b, True
            if (
                _has_valid_wecom_stem_length(cand_base)
                and cand_org
                and not _EMAIL_LIKE_AT_SUFFIX_RE.match(cand_org)
                and (
                    sum(
                        1
                        for ch in normalize_cjk_script(cand_org)
                        if _is_cjk_ideograph(ch)
                    )
                    >= 2
                    or not _SINGLE_ASCII_TOKEN_RE.match(cand_org)
                )
            ):
                base, org = cand_base, cand_org
    return (base, org, is_el)


def _matches_aligned_wecom_org_blur(
    ho: str,
    eo: str,
    *,
    ho_raw: str = "",
    eo_raw: str = "",
    min_exact_cjk: int = 1,
) -> bool:
    if len(ho) != len(eo) or not ho:
        return False
    if ho == eo:
        return True
    exact_cjk = 0
    exact_total = 0
    sims: list[float] = []
    aligned_raw = len(ho_raw) == len(ho) and len(eo_raw) == len(eo)
    for idx, (xa, xb) in enumerate(zip(ho, eo)):
        if xa == xb:
            exact_total += 1
            if _is_cjk_ideograph(xa):
                exact_cjk += 1
            continue
        if not (_is_cjk_ideograph(xa) and _is_cjk_ideograph(xb)):
            return False
        if (
            xa in _HARD_SIBLING_DISCRIMINATOR_CHARS
            or xb in _HARD_SIBLING_DISCRIMINATOR_CHARS
        ):
            return False
        if any(xa in grp and xb in grp for grp in _PAIRED_DISCRIMINATOR_GROUPS):
            return False
        best_sim = _cjk_glyph_similarity(xa, xb)
        if aligned_raw:
            best_sim = max(best_sim, _cjk_glyph_similarity(ho_raw[idx], eo_raw[idx]))
        if best_sim < 0.70:
            return False
        sims.append(best_sim)
    if exact_cjk < min_exact_cjk or exact_total < 1:
        return False
    whole_sim = (float(exact_total) + sum(sims)) / float(len(eo))
    return whole_sim >= 0.78


def matches_wecom_header_org_blur(header_title: str, expected_title: str) -> bool:
    """
    Post-click / open-header verifier for WeCom external-group headers whose main black
    title stem matches with 0 errors (`'饭团福利官'` vs `'饭团福…'`) while the smaller
    low-contrast colored `@Org` badge suffered `@1x` CJK glyph blur (`'@仮因外变'` vs `'@饭团外卖'`).

    Must NEVER be used during pre-click sidebar or global-search candidate selection.
    """
    hdr_base, hdr_org, hdr_elided = _extract_wecom_parts_for_header(header_title)
    exp_base, exp_org, exp_elided = _extract_wecom_parts_for_header(expected_title)
    if hdr_org is None or exp_org is None or hdr_elided:
        return False

    clean_hdr_base = split_emoji_ocr_noise(hdr_base)[0] or hdr_base
    clean_exp_base = split_emoji_ocr_noise(exp_base)[0] or exp_base
    fh = _script_compact_fold(clean_hdr_base)
    fe = _script_compact_fold(clean_exp_base)
    if not _has_valid_wecom_stem_length(clean_exp_base) or len(fh) < len(fe):
        return False
    if exp_elided:
        if not (
            fh.startswith(fe)
            or matches_latin_il_ocr_drift(clean_hdr_base, clean_exp_base, is_prefix=True)
        ):
            return False
        if not has_meaningful_elided_prefix(clean_exp_base, wecom_org=exp_org):
            return False
    elif fh != fe and not matches_latin_il_ocr_drift(
        clean_hdr_base, clean_exp_base, is_prefix=False
    ):
        return False

    ho = _script_compact_fold(hdr_org)
    eo = _script_compact_fold(exp_org)
    if not ho or not eo:
        return False
    if ho == eo:
        return True
    if (
        sum(1 for ch in ho if _is_cjk_ideograph(ch)) < 2
        or sum(1 for ch in eo if _is_cjk_ideograph(ch)) < 2
    ):
        return False
    if abs(len(ho) - len(eo)) > 1:
        return False

    ho_raw = re.sub(r"\s+", "", fold_middle_dots(hdr_org.strip())).casefold()
    eo_raw = re.sub(r"\s+", "", fold_middle_dots(exp_org.strip())).casefold()
    if len(ho) == len(eo):
        return _matches_aligned_wecom_org_blur(
            ho, eo, ho_raw=ho_raw, eo_raw=eo_raw, min_exact_cjk=1
        )

    if min(len(ho), len(eo)) < 4:
        return False
    long_s, short_s = (ho, eo) if len(ho) > len(eo) else (eo, ho)
    sm_exact_cjk = sum(
        sum(1 for ch in ho[i1:i2] if _is_cjk_ideograph(ch))
        for tag, i1, i2, _j1, _j2 in SequenceMatcher(None, ho, eo).get_opcodes()
        if tag == "equal"
    )
    if sm_exact_cjk < 3:
        return False
    for drop_idx in range(1, len(long_s)):
        dropped = long_s[drop_idx]
        if (dropped.isascii() and dropped.isalnum()) or (
            dropped in _WECOM_ORG_INSERT_DELETE_GUARD
        ):
            continue
        trimmed = long_s[:drop_idx] + long_s[drop_idx + 1 :]
        cand_ho, cand_eo = (trimmed, short_s) if len(ho) > len(eo) else (short_s, trimmed)
        if _matches_aligned_wecom_org_blur(cand_ho, cand_eo, min_exact_cjk=3):
            return True
    return False


def canonicalize_wecom_header_title(
    header_title: str,
    requested_title: str,
    *,
    strip_group_count: bool = False,
) -> str:
    """
    Combine the full non-elided primary stem from `header_title` (`'饭团福利官'`) with
    the clean normalized `@Org` suffix from `requested_title` (`'饭团外卖'`) when
    `matches_wecom_header_org_blur(header_title, requested_title)` holds.
    """
    raw_s = header_title.strip()
    if not raw_s:
        return ""
    m_cnt = _TRAILING_GROUP_COUNT_RE.search(raw_s)
    core_hdr = normalize_chat_title(raw_s) or raw_s
    if not matches_wecom_header_org_blur(core_hdr, requested_title):
        return core_hdr if strip_group_count else raw_s
    hdr_base, _hdr_org, _ = _extract_wecom_parts_for_header(core_hdr)
    _exp_base, exp_org, _ = _extract_wecom_parts_for_header(requested_title)
    clean_hdr_base = (split_emoji_ocr_noise(hdr_base)[0] or hdr_base).strip()
    clean_exp_org = re.sub(
        r"\s+", "", normalize_cjk_script((exp_org or "").strip())
    )
    if not clean_hdr_base or not clean_exp_org:
        return core_hdr if strip_group_count else raw_s
    rebuilt = f"{clean_hdr_base}@{clean_exp_org}"
    if not strip_group_count and m_cnt is not None:
        rebuilt = f"{rebuilt}{m_cnt.group(0)}"
    return rebuilt


def _is_emoji_word_char(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat.startswith("L") or cat == "Nd"


def _is_latin_alpha(ch: str) -> bool:
    return ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("\uff21" <= ch <= "\uff3a") or ("\uff41" <= ch <= "\uff5a")


def _normalize_emoji_cluster(cluster: str) -> str:
    return cluster.replace("\ufe0f", "").replace("\ufe0e", "")


def _compile_emoji_literal_seg(seg: str, *, is_tail: bool) -> re.Pattern[str]:
    if not seg:
        return re.compile(r"")
    tokens = [re.escape(tok) for tok in seg.split() if tok]
    if not tokens:
        return re.compile(r"\s*")
    prefix_ws = r"\s*" if seg[0].isspace() else ""
    suffix_ws = "" if is_tail else (r"\s*" if seg[-1].isspace() else "")
    return re.compile(prefix_ws + r"\s+".join(tokens) + suffix_ws, re.IGNORECASE)


def _is_valid_emoji_ocr_sub(
    raw_sub: str,
    n_clusters: int,
    allowed_emojis: frozenset[str],
    has_left_sp: bool,
    has_right_sp: bool,
    *,
    is_leading: bool = False,
    is_trailing: bool = False,
) -> bool:
    compact_sub = "".join(raw_sub.split())
    if len(compact_sub) > min(6, 2 * n_clusters):
        return False
    if (len(raw_sub) - len(compact_sub)) > (n_clusters + 1):
        return False
    if _EMOJI_SUFFIX_SUB_RE.search(raw_sub):
        return False
    for em in EMOJI_CLUSTER_RE.findall(raw_sub):
        if _normalize_emoji_cluster(em) not in allowed_emojis:
            return False
    for a, b in zip(compact_sub, compact_sub[1:]):
        if not (_is_emoji_word_char(a) and _is_emoji_word_char(b)):
            continue
        if n_clusters < 2:
            return False
        if unicodedata.category(a) == "Nd" and unicodedata.category(b) == "Nd":
            return False
        if _is_latin_alpha(a) and _is_latin_alpha(b):
            return False
        if (
            a in _CJK_SIBLING_DISCRIMINATOR_CHARS
            or b in _CJK_SIBLING_DISCRIMINATOR_CHARS
        ):
            return False
    wd_count = 0
    cur_wd_run = 0
    for ch in compact_sub:
        if _is_emoji_word_char(ch):
            wd_count += 1
            cur_wd_run += 1
            if cur_wd_run > min(2, n_clusters):
                return False
        else:
            cur_wd_run = 0
    if wd_count > n_clusters:
        return False
    if wd_count > 0:
        if not has_left_sp and raw_sub[:1].isspace():
            # Trailing emoji can OCR as `' 。Y'` / `' 。黑'`, but never bare `' 2'` / `' A'` / `' 新'`.
            if not (
                is_trailing
                and bool(compact_sub)
                and not _is_emoji_word_char(compact_sub[0])
            ):
                return False
        if not has_right_sp and raw_sub[-1:].isspace():
            # Leading emoji at offset 0 can OCR with 1 optical trailing space (`'3 FinNLP...'`).
            if not (is_leading and not raw_sub[:1].isspace() and not raw_sub[:-1].endswith(" ")):
                return False
    return True


def matches_emoji_ocr_chat_title_detail(
    ocr_title: str, requested_name: str
) -> tuple[bool, bool]:
    """
    Match a Vision-OCR chat title against an emoji-bearing `requested_name`, returning
    `(matched, used_nonempty_lookalike)`.

    `used_nonempty_lookalike` is True when at least one emoji group matched a non-empty
    OCR glyph substitution rather than `""` across all emoji runs.
    """
    req_raw = requested_name.strip()
    cand_raw = ocr_title.strip()
    if not req_raw or not cand_raw or not EMOJI_CLUSTER_RE.search(req_raw):
        return (False, False)
    if split_elided_chat_title(cand_raw)[1] and not split_elided_chat_title(req_raw)[1]:
        return (False, False)
    req = normalize_cjk_script(req_raw)
    cand = normalize_cjk_script(cand_raw)
    literal_core = re.sub(r"\s+", "", EMOJI_GROUP_RE.sub("", req))
    if len(literal_core) < 3:
        return (False, False)

    lit_res: list[re.Pattern[str]] = []
    group_specs: list[tuple[int, frozenset[str], bool, bool, bool, bool]] = []
    pos = 0
    for m in EMOJI_GROUP_RE.finditer(req):
        lit_res.append(_compile_emoji_literal_seg(req[pos : m.start()], is_tail=False))
        clusters = EMOJI_CLUSTER_RE.findall(m.group(0))
        n_clusters = max(1, len(clusters))
        allowed = frozenset(_normalize_emoji_cluster(c) for c in clusters)
        has_left_space = (m.start() > 0 and req[m.start() - 1].isspace()) or (
            " " in m.group(0)
        )
        has_right_space = (m.end() < len(req) and req[m.end()].isspace()) or (
            " " in m.group(0)
        )
        is_leading = m.start() == 0
        is_trailing = m.end() == len(req)
        group_specs.append(
            (n_clusters, allowed, has_left_space, has_right_space, is_leading, is_trailing)
        )
        pos = m.end()
    lit_res.append(_compile_emoji_literal_seg(req[pos:], is_tail=True))

    m0 = lit_res[0].match(cand, 0)
    if m0 is None:
        return (False, False)

    memo: dict[tuple[int, int], tuple[bool, bool]] = {}

    def _match_from(idx: int, cpos: int) -> tuple[bool, bool]:
        if idx == len(group_specs):
            return (cpos == len(cand), False)
        state = (idx, cpos)
        if state in memo:
            return memo[state]
        n_cl, allowed_em, left_sp, right_sp, is_lead, is_trail = group_specs[idx]
        max_end = min(len(cand), cpos + min(8, 2 * n_cl + 2))
        next_lit = lit_res[idx + 1]
        is_last = idx + 1 == len(group_specs)
        found_empty_match = False
        # Try non-empty OCR substitutions first so `used_nonempty_lookalike=True` wins when possible.
        ordered_ends = [e for e in range(cpos + 1, max_end + 1)] + [cpos]
        for end_pos in ordered_ends:
            sub = cand[cpos:end_pos]
            if not _is_valid_emoji_ocr_sub(
                sub,
                n_cl,
                allowed_em,
                left_sp,
                right_sp,
                is_leading=is_lead,
                is_trailing=is_trail,
            ):
                continue
            m_next = next_lit.match(cand, end_pos)
            if m_next is None:
                continue
            this_nonempty = bool(sub.strip())
            if is_last:
                if m_next.end() == len(cand):
                    if this_nonempty:
                        memo[state] = (True, True)
                        return (True, True)
                    found_empty_match = True
            else:
                ok_rest, rest_nonempty = _match_from(idx + 1, m_next.end())
                if ok_rest:
                    if this_nonempty or rest_nonempty:
                        memo[state] = (True, True)
                        return (True, True)
                    found_empty_match = True
        res = (True, False) if found_empty_match else (False, False)
        memo[state] = res
        return res

    return _match_from(0, m0.end())


def matches_emoji_ocr_chat_title(ocr_title: str, requested_name: str) -> bool:
    """
    Match a Vision-OCR chat title against an emoji-bearing `requested_name`.

    Apple Vision (`VNRecognizeTextRequest`) cannot emit color emoji codepoints and
    substitutes each emoji cluster with `0..2` visual lookalike glyphs (e.g.
    `'♿FinNLP@ACL♿'` -> `'③FinNLP@ACL&'` or `'3 FinNLP@ACL&'`).
    Strictly rejects unrequested ellipsis truncations, bracketed/hyphenated group
    numbers, mismatched emoji, and multi-character word/number substitutions in O(N).
    """
    return matches_emoji_ocr_chat_title_detail(ocr_title, requested_name)[0]


def split_emoji_ocr_noise(title: str) -> tuple[str, str, str]:
    """
    Strip unambiguous pure-text Tier-1 emoji-OCR noise from `title`, returning
    `(clean_stem, stripped_leading, stripped_trailing)` without stripping `(N)` suffixes.

    Never strips bare digits, bare letters, bare CJK, circled numbers `①..⑳`, `™`,
    apostrophes (`McDonald's`), or trailing dots after ASCII (`Ph.D.`, `Node.js`).
    """
    norm = title.strip()
    if not norm:
        return ("", "", "")
    _, is_elided, _ = split_elided_chat_title(norm)

    lead_noise = ""
    stem = norm
    m_lead = _TIER1_LEAD_NOISE_RE.match(stem)
    if m_lead is not None:
        rem = stem[m_lead.end() :]
        rem_pref, rem_el, rem_org = split_elided_chat_title(rem)
        if has_meaningful_elided_prefix(
            rem_pref if rem_el else rem, wecom_org=rem_org
        ):
            lead_noise = m_lead.group(0)
            stem = rem

    trail_noise = ""
    if not is_elided:
        m_br = _TIER1_TRAIL_BRIDGED_RE.search(stem)
        if m_br is not None and has_meaningful_elided_prefix(stem[: m_br.start()]):
            trail_noise = m_br.group(0)
            stem = stem[: m_br.start()].rstrip()
        else:
            m_iso = _TIER1_TRAIL_ISOLATED_RE.search(stem)
            if m_iso is not None and has_meaningful_elided_prefix(stem[: m_iso.start()]):
                trail_noise = m_iso.group(0)
                stem = stem[: m_iso.start()].rstrip()

    return (stem, lead_noise, trail_noise)


def _matches_inline_ocr_emoji_prefix(
    full_cand: str,
    pref_cand: str,
    *,
    full_edges: EmojiEdgeFlags | None = None,
) -> bool:
    """
    Match an elided prefix where an inline color emoji between ASCII spans was OCR'd
    as a single non-ASCII glyph (e.g. `'25回UIUCmaster'` vs `'25🎓UIUCmaster...'` or `'25 UIUCmaster...'`).
    """
    m = _INLINE_OCR_EMOJI_BRIDGE_RE.match(pref_cand.strip())
    if m is None:
        return False
    left_seg, _mid_ch, right_seg = m.group(1), m.group(2), m.group(3)
    if not has_meaningful_elided_prefix(right_seg):
        return False
    fc = normalize_cjk_script(full_cand.strip())
    pat_emoji_or_sym = re.compile(
        rf"^\s*{re.escape(left_seg)}\s*(?:{EMOJI_ATOM_PATTERN}|[^\w\s]){{0,2}}\s*{re.escape(right_seg)}",
        re.IGNORECASE,
    )
    if pat_emoji_or_sym.match(fc):
        return True
    if full_edges is not None and full_edges.any_box_emoji:
        pat_box = re.compile(
            rf"^\s*{re.escape(left_seg)}\s*.{{0,2}}\s*{re.escape(right_seg)}",
            re.IGNORECASE,
        )
        if pat_box.match(fc):
            return True
    return False


_INTERIOR_EMOJI_UNIT_NOUNS = frozenset("群组組队隊班部室届期级級号號")


def _matches_interior_pixel_emoji_prefix(
    full_cand: str,
    pref_cand: str,
    *,
    full_edges: EmojiEdgeFlags | None = None,
) -> bool:
    """
    When `full_edges.interior_emoji` is True (a color emoji bitmap is physically present
    inside the rendered title), allow 1 interior 1-char OCR substitution between two
    surfaces (`'灰猫钱庄6美金$RMB'` vs `'灰猫钱庄百美金$'`, where `💯` OCR'd as `'6'` vs `'百'`).
    """
    if full_edges is None or not full_edges.interior_emoji:
        return False
    fa = _script_compact_fold(full_cand)
    fb = _script_compact_fold(pref_cand)
    if len(fb) < 6 or len(fa) < len(fb):
        return False
    if sum(1 for ch in fb if _is_cjk_ideograph(ch)) < 4:
        return False
    ca = fa[: len(fb)]
    if ca == fb:
        return True
    diffs = [idx for idx, (xa, xb) in enumerate(zip(ca, fb)) if xa != xb]
    if len(diffs) != 1:
        return False
    diff_i = diffs[0]
    if diff_i == 0 or diff_i >= len(fb) - 1:
        return False
    if fb[diff_i + 1] in _INTERIOR_EMOJI_UNIT_NOUNS:
        return False
    ca_ch, cb_ch = ca[diff_i], fb[diff_i]
    if ca_ch.isdigit() and cb_ch.isdigit():
        return False
    if (
        ca_ch in _HARD_SIBLING_DISCRIMINATOR_CHARS
        and cb_ch in _HARD_SIBLING_DISCRIMINATOR_CHARS
        and not (
            (ca_ch.isascii() and ca_ch.isdigit() and cb_ch in "百千")
            or (cb_ch.isascii() and cb_ch.isdigit() and ca_ch in "百千")
        )
    ):
        return False
    if any(ca_ch in grp and cb_ch in grp for grp in _PAIRED_DISCRIMINATOR_GROUPS):
        return False
    return True


def matches_corrupted_elided_interior_emoji(
    full_cand: str,
    req_title: str,
    *,
    full_edges: EmojiEdgeFlags | None = None,
) -> bool:
    """
    Match a candidate bearing an interior color emoji bitmap (`full_edges.interior_emoji`)
    against a previously cached sidebar title whose trailing emoji + ellipsis OCR'd as
    `<symbol>.` (e.g. `'灰猫钱庄s美金→RMB'` / `'灰猫钱庄6美金$RMB'` vs `'灰猫钱庄百美金$.'`).
    """
    if full_edges is None or not full_edges.interior_emoji:
        return False
    req_clean = normalize_chat_title(req_title) or req_title.strip()
    full_clean = normalize_chat_title(full_cand) or full_cand.strip()
    if len(req_clean) < 7 or not full_clean:
        return False
    if split_elided_chat_title(req_clean)[1] or split_elided_chat_title(full_clean)[1]:
        return False
    if req_clean[-1] != "." or req_clean[-2].isalnum():
        return False
    without_dot = req_clean[:-1].rstrip()
    m_sym = _PIXEL_INBOX_SYMBOL_TRAIL_RE.search(req_clean)
    stripped_sym = req_clean[: m_sym.start()].rstrip() if m_sym is not None else ""
    probes = [p for p in dict.fromkeys((without_dot, stripped_sym)) if p]
    return any(
        _matches_interior_pixel_emoji_prefix(
            full_clean, p, full_edges=full_edges
        )
        for p in probes
    )


def matches_elided_chat_prefix(
    full_title: str,
    elided_prefix: str,
    *,
    full_edges: EmojiEdgeFlags | None = None,
    elided_org: str | None = None,
    max_cjk_diffs: int = 1,
) -> bool:
    """
    Return True when `full_title` starts with `elided_prefix` (case-, space-, and
    CJK-script-insensitively, tolerating Tier-1 symbol noise, pixel-verified leading
    glued lookalikes, WeCom `@Org` suffixes, 1-char CJK OCR drift, and emoji prefixes).
    """
    raw_pref = normalize_chat_title(elided_prefix) or elided_prefix.strip()
    clean_pref = split_emoji_ocr_noise(raw_pref)[0] or raw_pref
    norm_full = normalize_chat_title(full_title) or full_title.strip()
    if not clean_pref or not norm_full:
        return False

    if elided_org:
        full_base, full_org, _ = split_wecom_org_suffix(norm_full)
        if full_org is None:
            clean_for_at = split_emoji_ocr_noise(norm_full)[0] or norm_full
            m_any_at = _ANY_TRAILING_AT_ORG_RE.match(clean_for_at)
            if m_any_at is not None and len(_script_compact_fold(m_any_at.group(1))) >= 3:
                full_base = m_any_at.group(1).rstrip()
                full_org = m_any_at.group(2).strip()
        if full_org is not None:
            org_ok = (
                _script_compact_fold(full_org) == _script_compact_fold(elided_org)
                or matches_cjk_ocr_drift(full_org, elided_org, is_prefix=False)
            )
            if not org_ok:
                return False
            if not has_meaningful_elided_prefix(clean_pref, wecom_org=elided_org):
                return False
            norm_full = full_base
        elif not has_meaningful_elided_prefix(clean_pref):
            return False
    elif not has_meaningful_elided_prefix(clean_pref):
        return False

    clean_full = split_emoji_ocr_noise(norm_full)[0] or norm_full
    p_compact = _script_compact_fold(clean_pref)
    full_cands: list[str] = [norm_full]
    if clean_full != norm_full:
        full_cands.append(clean_full)

    for f_cand in full_cands:
        f_compact = _script_compact_fold(f_cand)
        if f_compact and p_compact and f_compact.startswith(p_compact):
            return True
        if matches_cjk_ocr_drift(
            f_cand, clean_pref, is_prefix=True, max_diffs=max_cjk_diffs
        ):
            return True
        if matches_latin_il_ocr_drift(f_cand, clean_pref, is_prefix=True):
            return True
        if _matches_inline_ocr_emoji_prefix(
            f_cand, clean_pref, full_edges=full_edges
        ) or _matches_inline_ocr_emoji_prefix(
            clean_pref, f_cand, full_edges=full_edges
        ):
            return True
        if matches_interior_symbol_emoji_ocr(
            f_cand, clean_pref, candidate_edges=full_edges, is_prefix=True
        ):
            return True
        if _matches_interior_pixel_emoji_prefix(
            f_cand, raw_pref, full_edges=full_edges
        ) or _matches_interior_pixel_emoji_prefix(
            f_cand, clean_pref, full_edges=full_edges
        ):
            return True

    if full_edges is not None and full_edges.lead_in_box and p_compact:
        for c_stem in _plausible_cand_stems(norm_full, full_edges):
            if c_stem.startswith(p_compact):
                return True

    if EMOJI_CLUSTER_RE.search(norm_full):
        for p_cand in dict.fromkeys((raw_pref, clean_pref)):
            max_len = min(len(norm_full), len(p_cand) + 8)
            min_len = max(3, len(p_cand) - 4)
            for cut in range(min_len, max_len + 1):
                if matches_emoji_ocr_chat_title(p_cand, norm_full[:cut]):
                    return True

    if EMOJI_CLUSTER_RE.search(raw_pref):
        em_stripped = " ".join(EMOJI_GROUP_RE.sub(" ", raw_pref).split()).strip()
        em_compact = _script_compact_fold(em_stripped)
        for f_cand in full_cands:
            max_len = min(len(f_cand), len(raw_pref) + 8)
            min_len = max(3, len(em_stripped))
            for cut in range(min_len, max_len + 1):
                if matches_emoji_ocr_chat_title(f_cand[:cut], raw_pref):
                    return True
        if (
            full_edges is not None
            and full_edges.has_lead
            and re.match(rf"^\s*{EMOJI_ATOM_PATTERN}", raw_pref)
            and has_meaningful_elided_prefix(em_stripped)
            and em_compact
        ):
            for c_stem in _plausible_cand_stems(norm_full, full_edges):
                if c_stem.startswith(em_compact):
                    return True

    return False


def _is_wechat_keyword_highlight_green(r: int, g: int, b: int) -> bool:
    """Match WeChat `#07C160` search-keyword highlight strokes while sparing yellow-green emojis."""
    dg_r = g - r
    dg_b = g - b
    if dg_r < 22 or dg_b < 14 or g < 60:
        return False
    db_r = b - r
    return (0.18 * dg_r) <= db_r <= (0.82 * dg_r)


def detect_title_edge_emoji_pixels(
    image_1x: Image.Image | None,
    title_rect: Rect,
    *,
    col_min_x: float,
    col_max_x: float,
) -> EmojiEdgeFlags:
    """
    Detect non-WeChat-green high-chroma color-emoji bitmaps inside vs immediately
    outside the left and right edges (plus interior inline emojis) of `title_rect`
    within `[col_min_x, col_max_x]`.
    """
    if image_1x is None or title_rect.width < 8.0 or title_rect.height < 6.0:
        return EmojiEdgeFlags()
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return EmojiEdgeFlags()

    y0 = max(0, int(round(title_rect.y)) - 2)
    y1 = min(h, int(round(title_rect.bottom)) + 2)
    if y1 - y0 < 4:
        return EmojiEdgeFlags()

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return EmojiEdgeFlags()

    c_min = max(0.0, float(col_min_x))
    c_max = min(float(w), float(col_max_x))
    if c_max - c_min < 8.0:
        return EmojiEdgeFlags()

    in_w = min(34.0, max(16.0, title_rect.width * 0.35))
    mid_x = title_rect.center[0]

    def _has_color_cluster(xf0: float, xf1: float) -> bool:
        x0 = max(0, int(round(max(c_min, xf0))))
        x1 = min(w, int(round(min(c_max, xf1))))
        if x1 - x0 < 4:
            return False
        total_px = 0
        active_cols = 0
        for x in range(x0, x1):
            col_hits = 0
            for y in range(y0, y1):
                r, g, b = px[x, y]
                if (max(r, g, b) - min(r, g, b)) >= 40 and not _is_wechat_keyword_highlight_green(
                    r, g, b
                ):
                    col_hits += 1
            if col_hits >= 2:
                active_cols += 1
                total_px += col_hits
        return total_px >= 8 and active_cols >= 4

    lead_out = _has_color_cluster(title_rect.x - 24.0, title_rect.x)
    lead_in = _has_color_cluster(title_rect.x, min(mid_x, title_rect.x + in_w))
    trail_in = _has_color_cluster(max(mid_x, title_rect.right - in_w), title_rect.right)
    trail_out = _has_color_cluster(title_rect.right, title_rect.right + 24.0)
    interior_in = (
        False
        if (lead_in or trail_in)
        else _has_color_cluster(title_rect.x, title_rect.right)
    )
    return EmojiEdgeFlags(
        lead_in_box=lead_in,
        lead_outside=lead_out,
        trail_in_box=trail_in,
        trail_outside=trail_out,
        interior_emoji=interior_in,
    )


def _is_safe_single_hallucination_tail(stem: str, tail_ch: str) -> bool:
    if not tail_ch or len(tail_ch) != 1:
        return False
    if tail_ch in _GROUP_SUFFIX_GUARD_CHARS:
        return False
    if tail_ch.isascii() and tail_ch.isalnum():
        return False
    if stem and stem[-1] in "-_#－—·.":
        return False
    return has_meaningful_elided_prefix(stem)


_GROUP_TRAILING_SPACE_ALNUM_GUARD = frozenset(
    "群组組队隊班部室届期级級号號-—_#."
)
_LEAD_SIBLING_UNIT_GUARD = frozenset(
    "班期组組群队隊部室号號届级級-—_#."
)


def _is_safe_glued_ascii_emoji_lead(lead_ch: str, rest: str) -> bool:
    """
    Allow stripping an unspaced leading ASCII digit or uppercase letter (`'BFinNLP@ACL'`,
    `'3FinNLP@ACL'`) only when `rest` is meaningful and not a normal TitleCase word (`'Project'`),
    numbered/lettered unit (`'1班...'`, `'A组...'`, `'1-Project'`), or course code (`'CS225'`).
    """
    if len(lead_ch) != 1 or not lead_ch.isascii() or not rest or rest[0].isspace():
        return False
    if not (lead_ch.isdigit() or lead_ch.isupper()):
        return False
    if rest[0] in _LEAD_SIBLING_UNIT_GUARD:
        return False
    if lead_ch.isdigit() and rest[0].isdigit():
        return False
    if lead_ch.isupper() and rest[0].isascii() and rest[0].islower():
        return False
    if (
        lead_ch.isupper()
        and len(rest) >= 2
        and rest[0].isascii()
        and rest[0].isupper()
        and (rest[1].isdigit() or rest[1] in "-_#")
    ):
        return False
    return has_meaningful_elided_prefix(rest)


def _is_safe_glued_ascii_emoji_tail(raw_stem: str, tail_ch: str) -> bool:
    """
    Allow stripping an unspaced trailing uppercase ASCII emoji lookalike (`'DIY ILLINIA'`)
    without touching digits (`'项目群2'`), spaced suffixes (`'Project A'`), digit-letter
    codes (`'LAB-1A'`), hyphenated letter codes (`'TEAM-USA'`), camelCase (`'GroupA'`),
    or group-suffix guards (`'研发组A'`).
    """
    if (
        len(tail_ch) != 1
        or not tail_ch.isascii()
        or not tail_ch.isupper()
        or not raw_stem
        or raw_stem[-1].isspace()
    ):
        return False
    prev_ch = raw_stem[-1]
    if (
        prev_ch.isdigit()
        or prev_ch in _GROUP_TRAILING_SPACE_ALNUM_GUARD
        or (prev_ch.isascii() and prev_ch.islower())
    ):
        return False
    m_code = re.search(r"[-_][A-Z]{1,3}$", raw_stem)
    if m_code is not None:
        return False
    return has_meaningful_elided_prefix(raw_stem)


def _can_strip_in_box_tail_token(rem: str, token: str) -> bool:
    """
    Allow stripping a single pixel-verified (`trail_in_box=True`) Vision emoji lookalike
    token (`'3'`, `'A'`, `'黑'`, or horizontal-stroke `'一'`/`'二'`/`'三'` glued directly
    onto a non-hyphen-coded uppercase word as in `'DIY ILLINIX二'`) only when `rem` is
    meaningful and does not end with a group-numbering prefix (`群`, `组`, `班`, `-`, `#`, digit).
    """
    tok = token.strip()
    if not tok or len(tok) != 1 or not rem or not has_meaningful_elided_prefix(rem):
        return False
    if rem[-1] in _GROUP_TRAILING_SPACE_ALNUM_GUARD or rem[-1].isdigit():
        return False
    if not tok.isascii() and tok in _CJK_SIBLING_DISCRIMINATOR_CHARS:
        if not (
            tok in "一二三"
            and rem[-1].isascii()
            and rem[-1].isupper()
            and re.search(r"[-_][A-Z]{1,4}$", rem) is None
        ):
            return False
    return True


def _is_non_symbol_peel_tag(sub: str) -> str | None:
    """Return normalized tag when `sub` contains word/alphanumeric chars, else None for pure symbols."""
    cleaned = "".join(sub.split())
    if not cleaned:
        return None
    if any(
        ch.isalnum() and not ("\u2460" <= ch <= "\u24ff" or "\u3251" <= ch <= "\u32bf")
        for ch in cleaned
    ):
        return _script_compact_fold(cleaned)
    return None


def _plausible_cand_stems_tagged(
    cand_norm: str, edges: EmojiEdgeFlags
) -> dict[str, set[tuple[str | None, str | None]]]:
    """
    Return `stem_key -> set_of_(lead_word_tag, trail_word_tag)` so two sibling titles
    with DIFFERENT word/alphanumeric prefixes or suffixes (`'1班...'` vs `'2班...'`,
    `'北美华人买房'` vs `'北美华人买车'`, `'TEAM-USA'` vs `'TEAM-USB'`) never cross-match
    by mutually stripping different word characters.
    """
    stem0, c_lead, c_trail = split_emoji_ocr_noise(cand_norm)
    base_list: list[tuple[str, bool, bool, str | None]] = [(cand_norm, False, False, None)]
    if stem0 and stem0 != cand_norm:
        base_list.append((stem0, bool(c_lead), bool(c_trail), None))

    lead_variants: list[tuple[str, bool, bool, str | None]] = list(base_list)
    if edges.lead_in_box:
        for s, lead_stripped, trail_stripped, prev_ltag in list(base_list):
            if lead_stripped:
                continue
            m1 = re.match(r"^(?:[^\w\s]{1,2}|[\u2460-\u24ff]|[0-9A-Za-z])\s+", s)
            if m1 and has_meaningful_elided_prefix(s[m1.end() :]):
                lead_variants.append(
                    (
                        s[m1.end() :].strip(),
                        True,
                        trail_stripped,
                        _is_non_symbol_peel_tag(m1.group(0)),
                    )
                )
            elif len(s) > 1 and (
                (
                    (not s[0].isascii() or s[0].isdigit())
                    and not (s[0].isdigit() and s[1].isdigit())
                    and s[1] not in _LEAD_SIBLING_UNIT_GUARD
                    and has_meaningful_elided_prefix(s[1:])
                )
                or _is_safe_glued_ascii_emoji_lead(s[0], s[1:])
            ):
                lead_variants.append(
                    (
                        s[1:].strip(),
                        True,
                        trail_stripped,
                        _is_non_symbol_peel_tag(s[0]) or prev_ltag,
                    )
                )

    final_stems: dict[str, set[tuple[str | None, str | None]]] = {}

    def _record(val: str, lead_tag: str | None, trail_tag: str | None) -> None:
        key = _compact_fold(val)
        if key:
            final_stems.setdefault(key, set()).add((lead_tag, trail_tag))

    for s, _lead_stripped, trail_stripped, ltag in lead_variants:
        if has_meaningful_elided_prefix(s):
            _record(s, ltag, None)
        if edges.trail_in_box and not trail_stripped:
            m_sym = _PIXEL_INBOX_SYMBOL_TRAIL_RE.search(s)
            if m_sym and has_meaningful_elided_prefix(s[: m_sym.start()]):
                _record(s[: m_sym.start()], ltag, None)
                continue
            m_sp_al = re.search(r"\s+([0-9A-Za-z])$", s)
            if m_sp_al and _can_strip_in_box_tail_token(
                s[: m_sp_al.start()].rstrip(), m_sp_al.group(1)
            ):
                _record(
                    s[: m_sp_al.start()],
                    ltag,
                    _is_non_symbol_peel_tag(m_sp_al.group(1)),
                )
                continue
            s_ns = s.rstrip()
            if len(s_ns) >= 5 and (
                (
                    not s_ns[-1].isascii()
                    and _can_strip_in_box_tail_token(s_ns[:-1].rstrip(), s_ns[-1])
                )
                or (
                    s_ns[-1].isdigit()
                    and not s_ns[-2].isascii()
                    and _can_strip_in_box_tail_token(s_ns[:-1].rstrip(), s_ns[-1])
                )
                or _is_safe_glued_ascii_emoji_tail(s_ns[:-1], s_ns[-1])
            ):
                rem1 = s_ns[:-1]
                _record(rem1, ltag, _is_non_symbol_peel_tag(s_ns[-1]))
                rem1_ns = rem1.rstrip()
                if len(rem1_ns) >= 7 and (
                    _is_safe_glued_ascii_emoji_tail(rem1_ns[:-1], rem1_ns[-1])
                    or (
                        not rem1_ns[-1].isascii()
                        and _can_strip_in_box_tail_token(
                            rem1_ns[:-1].rstrip(), rem1_ns[-1]
                        )
                    )
                ):
                    peeled2 = s_ns[len(rem1_ns) - 1 :]
                    _record(rem1_ns[:-1], ltag, _is_non_symbol_peel_tag(peeled2))
    return final_stems


def _plausible_cand_stems(cand_norm: str, edges: EmojiEdgeFlags) -> set[str]:
    return set(_plausible_cand_stems_tagged(cand_norm, edges).keys())


def _plausible_req_stems_tagged(
    req_norm: str, cand_edges: EmojiEdgeFlags
) -> dict[str, set[tuple[str | None, str | None]]]:
    req_stem, r_lead, r_trail = split_emoji_ocr_noise(req_norm)
    variants: list[tuple[str, bool, bool, str | None]] = [(req_norm, False, False, None)]
    if req_stem and req_stem != req_norm:
        variants.append((req_stem, bool(r_lead), bool(r_trail), None))
    stripped_emoji = EMOJI_GROUP_RE.sub("", req_norm).strip()
    if stripped_emoji and stripped_emoji != req_norm and has_meaningful_elided_prefix(stripped_emoji):
        had_lead_em = bool(re.match(rf"^\s*{EMOJI_ATOM_PATTERN}", req_norm))
        had_trail_em = bool(re.search(rf"{EMOJI_ATOM_PATTERN}\s*$", req_norm))
        variants.append((stripped_emoji, had_lead_em, had_trail_em, None))

    if cand_edges.has_lead:
        for s, lead_stripped, trail_stripped, prev_ltag in list(variants):
            if lead_stripped:
                continue
            m_l = re.match(r"^(?:[\u2460-\u24ff]|[0-9A-Za-z])\s+", s)
            if m_l and has_meaningful_elided_prefix(s[m_l.end() :]):
                variants.append(
                    (
                        s[m_l.end() :].strip(),
                        True,
                        trail_stripped,
                        _is_non_symbol_peel_tag(m_l.group(0)),
                    )
                )
            elif len(s) > 1 and _is_safe_glued_ascii_emoji_lead(s[0], s[1:]):
                variants.append(
                    (
                        s[1:].strip(),
                        True,
                        trail_stripped,
                        _is_non_symbol_peel_tag(s[0]) or prev_ltag,
                    )
                )

    out: dict[str, set[tuple[str | None, str | None]]] = {}

    def _record(val: str, lead_tag: str | None, trail_tag: str | None) -> None:
        key = _compact_fold(val)
        if key:
            out.setdefault(key, set()).add((lead_tag, trail_tag))

    for s, _lead_stripped, trail_stripped, ltag in variants:
        if has_meaningful_elided_prefix(s):
            _record(s, ltag, None)
        if cand_edges.has_trail and not trail_stripped:
            m_sym = _PIXEL_INBOX_SYMBOL_TRAIL_RE.search(s)
            if m_sym and has_meaningful_elided_prefix(s[: m_sym.start()]):
                _record(s[: m_sym.start()], ltag, None)
            elif len(s) >= 5 and _is_safe_single_hallucination_tail(
                s[:-1].rstrip(), s[-1]
            ):
                _record(s[:-1], ltag, _is_non_symbol_peel_tag(s[-1]))
            elif len(s) >= 6 and _is_safe_glued_ascii_emoji_tail(s[:-1], s[-1]):
                _record(s[:-1], ltag, _is_non_symbol_peel_tag(s[-1]))
    return out


def _plausible_req_stems_against_emoji_cand(
    req_norm: str, cand_edges: EmojiEdgeFlags
) -> set[str]:
    return set(_plausible_req_stems_tagged(req_norm, cand_edges).keys())


def matches_emoji_ocr_noise_stem(
    cand: str,
    req: str,
    *,
    cand_edges: EmojiEdgeFlags | None = None,
    allow_cross_lookalike_peel: bool = False,
) -> bool:
    """
    Symmetric P3 stem match between an OCR candidate `cand` and requested `req`
    using Tier-1 unambiguous punctuation/symbol stripping plus optional `cand_edges`
    color-emoji pixel evidence, while strictly protecting numbered/lettered sibling groups.
    """
    cand_norm = cand.strip()
    req_norm = req.strip()
    if not cand_norm or not req_norm:
        return False
    if split_elided_chat_prefix(cand_norm)[1] or split_elided_chat_prefix(req_norm)[1]:
        return False

    if matches_interior_symbol_emoji_ocr(
        cand_norm, req_norm, candidate_edges=cand_edges
    ) or matches_interior_symbol_emoji_ocr(
        req_norm, cand_norm, candidate_edges=cand_edges
    ):
        return True

    c_stem, c_lead, c_trail = split_emoji_ocr_noise(cand_norm)
    r_stem, r_lead, r_trail = split_emoji_ocr_noise(req_norm)
    if (
        (c_lead or c_trail or r_lead or r_trail)
        and has_meaningful_elided_prefix(c_stem)
        and _compact_fold(c_stem) == _compact_fold(r_stem)
    ):
        return True

    if cand_edges is not None and cand_edges.any_emoji:
        c_tagged = _plausible_cand_stems_tagged(cand_norm, cand_edges)
        r_tagged = _plausible_req_stems_tagged(req_norm, cand_edges)
        for key in c_tagged.keys() & r_tagged.keys():
            for c_l, c_t in c_tagged[key]:
                for r_l, r_t in r_tagged[key]:
                    lead_ok = c_l is None or r_l is None or c_l == r_l
                    trail_ok = c_t is None or r_t is None or c_t == r_t
                    if allow_cross_lookalike_peel:
                        if not lead_ok and cand_edges.lead_in_box and not (
                            any(ch.isdigit() for ch in (c_l or ""))
                            and any(ch.isdigit() for ch in (r_l or ""))
                        ):
                            lead_ok = True
                        if not trail_ok and cand_edges.trail_in_box and not (
                            any(ch.isdigit() for ch in (c_t or ""))
                            or any(ch.isdigit() for ch in (r_t or ""))
                        ):
                            trail_ok = True
                    if lead_ok and trail_ok:
                        return True

    return False


def emoji_stem_collision_key(
    title: str,
    *,
    edges: EmojiEdgeFlags | None = None,
) -> str | None:
    """Return a canonical P3 stem key for sibling-collision counting in a list."""
    norm = normalize_chat_title(title)
    if not norm or split_elided_chat_prefix(norm)[1]:
        return None
    canon = canonicalize_chat_title(norm, edges=edges)
    if (canon != norm or (edges is not None and edges.any_emoji)) and has_meaningful_elided_prefix(
        canon
    ):
        return _compact_fold(canon)
    return None


def canonicalize_chat_title(
    raw_title: str,
    *,
    requested_name: str | None = None,
    edges: EmojiEdgeFlags | None = None,
    window_true_title: str | None = None,
    strip_group_count: bool = False,
) -> str:
    """
    Canonicalize a resolved WeChat chat/group title without stripping legitimate
    word characters, parenthesized years `(2026)`, or circled sibling numbers unless
    backed by `in_box` color pixels.
    """
    if window_true_title and window_true_title.strip():
        wt = window_true_title.strip()
        return (normalize_chat_title(wt) or wt) if strip_group_count else wt

    norm_raw = (
        (normalize_chat_title(raw_title) or raw_title.strip())
        if strip_group_count
        else raw_title.strip()
    )
    if not norm_raw:
        return ""

    if requested_name and requested_name.strip():
        norm_req = (
            (normalize_chat_title(requested_name) or requested_name.strip())
            if strip_group_count
            else requested_name.strip()
        )
        if EMOJI_CLUSTER_RE.search(norm_req) and (
            matches_emoji_ocr_chat_title(norm_raw, norm_req)
            or (
                edges is not None
                and edges.any_emoji
                and matches_emoji_ocr_noise_stem(norm_raw, norm_req, cand_edges=edges)
            )
        ):
            return norm_req
        if not split_elided_chat_prefix(norm_raw)[1] and matches_wecom_header_org_blur(
            norm_raw, norm_req
        ):
            return canonicalize_wecom_header_title(
                raw_title,
                requested_name,
                strip_group_count=strip_group_count,
            )

    if split_elided_chat_prefix(norm_raw)[1]:
        return norm_raw

    stem, lead, trail = split_emoji_ocr_noise(norm_raw)
    cleaned = stem if (lead or trail) and has_meaningful_elided_prefix(stem) else norm_raw
    if edges is not None and edges.trail_in_box and not trail:
        m_sym = _PIXEL_INBOX_SYMBOL_TRAIL_RE.search(cleaned)
        if m_sym and has_meaningful_elided_prefix(cleaned[: m_sym.start()]):
            cleaned = cleaned[: m_sym.start()].rstrip()
        else:
            m_talnum = re.search(r"\s+([0-9A-Za-z])$", cleaned)
            if m_talnum and _can_strip_in_box_tail_token(
                cleaned[: m_talnum.start()].rstrip(), m_talnum.group(1)
            ):
                cleaned = cleaned[: m_talnum.start()].rstrip()
    if edges is not None and edges.lead_in_box and not lead:
        m_lsym = re.match(r"^(?:[\u2460-\u24ff©®℗℠°•·。&※\u25a0-\u25ff∙]+|[0-9A-Za-z])\s+", cleaned)
        if m_lsym and has_meaningful_elided_prefix(cleaned[m_lsym.end() :]):
            cleaned = cleaned[m_lsym.end() :].strip()
    return cleaned or norm_raw


def _unclosed_open_bracket_stem(text: str) -> str | None:
    """
    If `text` contains an unclosed opening bracket (`'（'`, `'('`, `'【'`, `'['`, `'「'`, `'『'`, `'《'`),
    return the stripped prefix before the first unclosed opening bracket.
    """
    stack: list[tuple[str, int]] = []
    close_to_open = {v: k for k, v in _OPEN_TO_CLOSE_BRACKETS.items()}
    for idx, ch in enumerate(text):
        if ch in _OPEN_TO_CLOSE_BRACKETS:
            stack.append((ch, idx))
        elif ch in close_to_open:
            if stack:
                stack.pop()
    if not stack:
        return None
    first_idx = stack[0][1]
    stem = text[:first_idx].rstrip()
    return stem or None


def _latin_il_query_variants(query: str, *, include_short_stem: bool) -> list[str]:
    """
    Generate `I` <-> `l` swapped search query variants for suspicious sans-serif
    Vision OCR sites (`Al` -> `AI`, `VlP` -> `VIP`, `lOS` -> `IOS`, `CIaude` -> `Claude`).
    """
    chars = list(query)
    changed = False
    n = len(chars)
    for i, ch in enumerate(chars):
        prev_ch = chars[i - 1] if i > 0 else ""
        next_ch = chars[i + 1] if i + 1 < n else ""
        if ch == "l":
            prev_hi = bool(
                prev_ch
                and (
                    (prev_ch.isascii() and (prev_ch.isupper() or prev_ch.isdigit()))
                    or _is_cjk_ideograph(prev_ch)
                )
            )
            next_hi = bool(
                next_ch and next_ch.isascii() and (next_ch.isupper() or next_ch.isdigit())
            )
            next_lo = bool(next_ch and next_ch.isascii() and next_ch.islower())
            prev_alpha = bool(prev_ch and prev_ch.isascii() and prev_ch.isalpha())
            if (prev_hi and not next_lo) or (not prev_alpha and next_hi):
                chars[i] = "I"
                changed = True
        elif ch == "I":
            prev_alpha = bool(prev_ch and prev_ch.isascii() and prev_ch.isalpha())
            next_lo = bool(next_ch and next_ch.isascii() and next_ch.islower())
            if prev_alpha and next_lo:
                chars[i] = "l"
                changed = True
    if not changed:
        return []
    swapped = "".join(chars)
    out = [swapped]
    if include_short_stem:
        m_delim = re.match(r"^([^\s\-—_（(【\[/|]{3,})[\s\-—_（(【\[/|]", swapped)
        if m_delim is not None:
            short_stem = m_delim.group(1).strip()
            if short_stem and short_stem != swapped:
                cjk_n = sum(1 for c in short_stem if _is_cjk_ideograph(c))
                if len(_compact_fold(short_stem)) >= 4 or (
                    cjk_n >= 2 and len(_compact_fold(short_stem)) >= 3
                ):
                    out.append(short_stem)
    return out


def build_search_queries_for_chat_name(
    chat_name: str,
    *,
    zero_candidates_on_first: bool = False,
) -> list[tuple[str, bool]]:
    """
    Build ordered `(query_text, require_emoji_evidence)` candidates for `Cmd+F` search.

    Entry 0 is always the ellipsis-stripped query (`require_emoji_evidence=False`).
    Subsequent fallback queries handle WeCom `@Org` suffixes, Latin `I`/`l` OCR drift,
    leading CJK brackets, fullwidth/halfwidth bracket mismatches, unclosed elided
    brackets, interior emoji-OCR symbols (`®`), and guarded Vision edge noise.
    """
    cleaned = chat_name.strip()
    if not cleaned:
        return []
    pref, is_el, _el_org = split_elided_chat_title(cleaned)
    pref_compact = re.sub(r"\s+", "", pref)
    q1 = pref if (is_el and len(pref_compact) >= 2) else cleaned

    def _dedup_key(s: str) -> str:
        return " ".join(s.split()).casefold()

    results: list[tuple[str, bool]] = [(q1, False)]
    seen: set[str] = {_dedup_key(q1)}

    def _add(cand_q: str, req_ev: bool, *, allow_2cjk: bool = False) -> None:
        if len(results) >= 7:
            return
        cq = cand_q.strip()
        if not cq:
            return
        d_key = _dedup_key(cq)
        if d_key in seen:
            return
        fold_len = len(_compact_fold(cq))
        cjk_n = sum(1 for c in cq if _is_cjk_ideograph(c))
        if (
            has_meaningful_elided_prefix(cq)
            or fold_len >= 3
            or (allow_2cjk and cjk_n >= 2)
        ):
            seen.add(d_key)
            results.append((cq, req_ev))

    norm = normalize_chat_title(q1) or q1
    wecom_stem, wecom_org, _ = split_wecom_org_suffix(norm)
    if wecom_org is not None and wecom_stem:
        _add(wecom_stem, False, allow_2cjk=True)

    # Fullwidth <-> halfwidth bracket/colon variants (`（` vs `(`, `【` vs `[`, `：` vs `:`)
    if any(ch in norm for ch in "（）()【】[]：:"):
        _add(norm.translate(_BRACKET_COLON_HALFWIDTH_MAP), False)
        _add(norm.translate(_BRACKET_COLON_FULLWIDTH_MAP), False)

    # Unclosed opening bracket before elision (e.g. `<name>客服经理（此号…` -> `<name>客服经理`)
    if is_el or zero_candidates_on_first:
        unclosed_stem = _unclosed_open_bracket_stem(norm)
        if unclosed_stem and (
            has_meaningful_elided_prefix(unclosed_stem)
            or sum(1 for c in unclosed_stem if _is_cjk_ideograph(c)) >= 3
        ):
            _add(unclosed_stem, False)

    # Leading CJK angle-bracket / wrapper fallback (`《某某某…` -> `某某某`)
    m_lead_wrap = re.match(r"^[《〈【「『（〔〖［(\[<]+\s*(.+)$", norm)
    if m_lead_wrap is not None:
        inner_stem = re.sub(r"\s*[》〉】」』）〕〗］)\]>]+$", "", m_lead_wrap.group(1)).strip()
        if inner_stem and (
            has_meaningful_elided_prefix(inner_stem)
            or sum(1 for c in inner_stem if _is_cjk_ideograph(c)) >= 3
        ):
            _add(inner_stem, False)

    # Sans-serif Latin `I` <-> `l` OCR confusion variants (`手写Al-海内外...` -> `手写AI-...`, `手写AI`)
    for il_q in _latin_il_query_variants(
        norm, include_short_stem=(is_el or zero_candidates_on_first)
    ):
        _add(il_q, False)

    # Interior emoji-OCR symbol split (`<name> ® <suffix>`)
    m_int_sym = _INTERIOR_EMOJI_OCR_SYM_RE.match(norm)
    if m_int_sym is not None:
        l_part = m_int_sym.group(1).strip()
        r_part = m_int_sym.group(2).strip()
        parts = sorted(
            [l_part, r_part],
            key=lambda s: len(_compact_fold(s)),
            reverse=True,
        )
        for pt in parts:
            if pt:
                _add(pt, True, allow_2cjk=True)

    if EMOJI_CLUSTER_RE.search(norm):
        no_em = " ".join(EMOJI_GROUP_RE.sub(" ", norm).split()).strip()
        if no_em:
            _add(no_em, True)

    t1_stem, t1_lead, t1_trail = split_emoji_ocr_noise(norm)
    if (t1_lead or t1_trail) and has_meaningful_elided_prefix(t1_stem):
        _add(t1_stem, False)
        m_lead_alnum = re.match(r"^[0-9A-Za-z]\s+", t1_stem)
        if m_lead_alnum and has_meaningful_elided_prefix(t1_stem[m_lead_alnum.end() :]):
            _add(t1_stem[m_lead_alnum.end() :], True)

    m_sym = _PIXEL_INBOX_SYMBOL_TRAIL_RE.search(norm)
    if m_sym and has_meaningful_elided_prefix(norm[: m_sym.start()]):
        _add(norm[: m_sym.start()], True)

    if zero_candidates_on_first:
        base = t1_stem if (t1_lead or t1_trail) else norm
        if len(base) >= 5 and _is_safe_single_hallucination_tail(base[:-1].rstrip(), base[-1]):
            _add(base[:-1].rstrip(), True)
        m_la = re.match(r"^[0-9A-Za-z]\s+", base)
        if m_la and has_meaningful_elided_prefix(base[m_la.end() :]):
            _add(base[m_la.end() :], True)
        if len(base) >= 6 and _is_safe_glued_ascii_emoji_tail(base[:-1], base[-1]):
            _add(base[:-1], True)
        if len(base) >= 5 and _is_safe_glued_ascii_emoji_lead(base[0], base[1:]):
            _add(base[1:], True)
        m_inline = _INLINE_OCR_EMOJI_BRIDGE_RE.match(base)
        if m_inline is not None and has_meaningful_elided_prefix(m_inline.group(3)):
            _add(m_inline.group(3), True)
        if (
            not is_el
            and len(cleaned) >= 7
            and cleaned[-1] == "."
            and not cleaned[-2].isalnum()
        ):
            m_cjk_head = re.match(r"^([\u4e00-\u9fff]{4}).{2,}$", base)
            if m_cjk_head is not None:
                _add(m_cjk_head.group(1), True)

    return results
