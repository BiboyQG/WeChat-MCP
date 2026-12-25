from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

from PIL import Image

from .wechat_vision import Rect

EMOJI_ATOM_PATTERN = (
    r"(?:[0-9#*]\ufe0f?\u20e3"
    r"|[\U0001f1e6-\U0001f1ff]{2}"
    r"|[\u231a-\u23f3\u2600-\u27bf\u2b05-\u2b07\u2b50\u2b55\u3297\u3299\U0001f000-\U0001faff]"
    r"(?:[\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]|\u200d[\u231a-\u23f3\u2600-\u27bf\u2b05-\u2b07\u2b50\u2b55\u3297\u3299\U0001f000-\U0001faff\ufe0e\ufe0f\U0001f3fb-\U0001f3ff]+)*)"
)
EMOJI_CLUSTER_RE = re.compile(EMOJI_ATOM_PATTERN)
EMOJI_GROUP_RE = re.compile(rf"{EMOJI_ATOM_PATTERN}(?:\s*{EMOJI_ATOM_PATTERN})*")
_EMOJI_SUFFIX_SUB_RE = re.compile(
    r"(?:\.{2,}|…|[(\[（［]\s*\d+\s*[)\]）］]|[-_－]\s*\d)"
)
_TRAILING_OCR_ELLIPSIS_RE = re.compile(
    r"(?:[…⋯]+|(?:[.…•·⋯]\s*){2,})\s*$"
)
_TRAILING_GROUP_COUNT_RE = re.compile(r"\s*[（(]\d+[)）]$")

# Pure-text Tier-1 emoji-OCR artifacts (strictly excludes bare digits/letters/CJK,
# circled group numbers ①..⑳, trademark ™, English apostrophes, and ASCII trailing dots).
_TIER1_LEAD_NOISE_RE = re.compile(r"^[&•·。°©®℗℠※]+\s*")
_TIER1_TRAIL_BRIDGED_RE = re.compile(
    r"\s*(?:[。°®©℗℠]|(?<=[^\x00-\x7f])\.)\s*[^\s0-9０-９()（）\[\]［］【】{}<>《》.…⋯]$"
)
_TIER1_TRAIL_ISOLATED_RE = re.compile(
    r"\s*(?:[©®℗℠°•·。‘’'&※]{1,2}|(?<=[^\x00-\x7f])\.)\s*$"
)
_PIXEL_INBOX_SYMBOL_TRAIL_RE = re.compile(
    r"\s*(?:[\u2460-\u24ff\u3251-\u32bf©®℗℠°•·。‘’'&※《》<>]{1,2}|\.)\s*$"
)
_GROUP_SUFFIX_GUARD_CHARS = frozenset(
    "0123456789０１２３４５６７８９"
    "一二三四五六七八九十零百千甲乙丙丁戊己庚辛壬癸"
    "群组組队隊班部室会社團团站院系届期级級号號总總新老大小分主副"
)


@dataclass(frozen=True)
class EmojiEdgeFlags:
    """Color-emoji pixel presence inside vs immediately outside a title's OCR box."""

    lead_in_box: bool = False
    lead_outside: bool = False
    trail_in_box: bool = False
    trail_outside: bool = False

    @property
    def has_lead(self) -> bool:
        return self.lead_in_box or self.lead_outside

    @property
    def has_trail(self) -> bool:
        return self.trail_in_box or self.trail_outside

    @property
    def any_emoji(self) -> bool:
        return self.has_lead or self.has_trail


def normalize_chat_title(name: str) -> str:
    """Strip trailing group member counts such as `'My Group (23)'` or `'My Group（23）'`."""
    cleaned = name.strip()
    return _TRAILING_GROUP_COUNT_RE.sub("", cleaned).strip()


def split_elided_chat_prefix(title: str) -> tuple[str, bool]:
    """
    Split a WeChat sidebar / search row title into `(prefix_without_ellipsis, was_elided)`,
    recognizing Unicode ellipses (`…`, `⋯`) and Vision OCR dot/bullet clusters (`...`, `.••`).
    """
    cleaned = title.strip()
    if not cleaned:
        return ("", False)
    m = _TRAILING_OCR_ELLIPSIS_RE.search(cleaned)
    if m is None or m.start() == 0:
        return (cleaned, False)
    return (cleaned[: m.start()].rstrip(), True)


def has_meaningful_elided_prefix(prefix: str) -> bool:
    """Require >=4 non-ASCII/CJK characters or >=6 non-space characters for safe prefix/stem matching."""
    compact = re.sub(r"\s+", "", prefix.strip())
    if len(compact) >= 6:
        return True
    non_ascii_alnum = sum(1 for ch in compact if ord(ch) > 127 and ch.isalnum())
    return non_ascii_alnum >= 4


def _compact_fold(text: str) -> str:
    return re.sub(r"\s+", "", text.strip()).casefold()


def _is_emoji_word_char(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat.startswith("L") or cat == "Nd"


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
    if any(
        _is_emoji_word_char(a) and _is_emoji_word_char(b)
        for a, b in zip(compact_sub, compact_sub[1:])
    ):
        return False
    wd_count = sum(1 for ch in compact_sub if _is_emoji_word_char(ch))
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


def matches_emoji_ocr_chat_title(ocr_title: str, requested_name: str) -> bool:
    """
    Match a Vision-OCR chat title against an emoji-bearing `requested_name`.

    Apple Vision (`VNRecognizeTextRequest`) cannot emit color emoji codepoints and
    substitutes each emoji cluster with `0..2` visual lookalike glyphs (e.g.
    `'♿FinNLP@ACL♿'` -> `'③FinNLP@ACL&'` or `'3 FinNLP@ACL&'`).
    Strictly rejects unrequested ellipsis truncations, bracketed/hyphenated group
    numbers, mismatched emoji, and multi-character word/number substitutions in O(N).
    """
    req = requested_name.strip()
    cand = ocr_title.strip()
    if not req or not cand or not EMOJI_CLUSTER_RE.search(req):
        return False
    if cand.endswith(("..", "…")) and not req.endswith(("..", "…")):
        return False
    literal_core = re.sub(r"\s+", "", EMOJI_GROUP_RE.sub("", req))
    if len(literal_core) < 3:
        return False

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
        return False

    failed: set[tuple[int, int]] = set()

    def _match_from(idx: int, cpos: int) -> bool:
        if idx == len(group_specs):
            return cpos == len(cand)
        if (idx, cpos) in failed:
            return False
        n_cl, allowed_em, left_sp, right_sp, is_lead, is_trail = group_specs[idx]
        max_end = min(len(cand), cpos + min(8, 2 * n_cl + 2))
        next_lit = lit_res[idx + 1]
        is_last = idx + 1 == len(group_specs)
        for end_pos in range(cpos, max_end + 1):
            if not _is_valid_emoji_ocr_sub(
                cand[cpos:end_pos],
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
            if is_last:
                if m_next.end() == len(cand):
                    return True
            elif _match_from(idx + 1, m_next.end()):
                return True
        failed.add((idx, cpos))
        return False

    return _match_from(0, m0.end())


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
    _, is_elided = split_elided_chat_prefix(norm)

    lead_noise = ""
    stem = norm
    m_lead = _TIER1_LEAD_NOISE_RE.match(stem)
    if m_lead is not None and has_meaningful_elided_prefix(
        split_elided_chat_prefix(stem[m_lead.end() :])[0]
    ):
        lead_noise = m_lead.group(0)
        stem = stem[m_lead.end() :]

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


def matches_elided_chat_prefix(full_title: str, elided_prefix: str) -> bool:
    """
    Return True when `full_title` starts with `elided_prefix` (case- and space-insensitively,
    tolerating leading Tier-1 symbol noise like `'& FinNLP...'` and emoji lookalike prefixes).
    """
    clean_pref = split_emoji_ocr_noise(elided_prefix)[0] or normalize_chat_title(elided_prefix)
    if not has_meaningful_elided_prefix(clean_pref):
        return False
    norm_full = normalize_chat_title(full_title)
    clean_full = split_emoji_ocr_noise(norm_full)[0] or norm_full
    for f_cand in (norm_full, clean_full):
        f_compact = _compact_fold(f_cand)
        p_compact = _compact_fold(clean_pref)
        if f_compact and p_compact and f_compact.startswith(p_compact):
            return True
    if EMOJI_CLUSTER_RE.search(norm_full):
        for p_cand in (normalize_chat_title(elided_prefix), clean_pref):
            max_len = min(len(norm_full), len(p_cand) + 8)
            min_len = max(3, len(p_cand) - 4)
            for cut in range(min_len, max_len + 1):
                if matches_emoji_ocr_chat_title(p_cand, norm_full[:cut]):
                    return True
    return False


def _is_wechat_keyword_highlight_green(r: int, g: int, b: int) -> bool:
    """Match WeChat `#07C160` search-keyword highlight strokes while sparing yellow-green emojis."""
    dg_r = g - r
    dg_b = g - b
    if dg_r < 22 or dg_b < 14 or g < 85:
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
    outside the left and right edges of `title_rect` within `[col_min_x, col_max_x]`.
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
    return EmojiEdgeFlags(
        lead_in_box=lead_in,
        lead_outside=lead_out,
        trail_in_box=trail_in,
        trail_outside=trail_out,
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


def _can_strip_in_box_tail_token(rem: str, token: str) -> bool:
    """
    Allow stripping a single pixel-verified (`trail_in_box=True`) Vision emoji lookalike
    token (`'3'`, `'A'`, `'黑'`) only when `rem` is meaningful and does not end with a
    group-numbering prefix (`群`, `组`, `班`, `-`, `#`, etc.).
    """
    tok = token.strip()
    if not tok or len(tok) != 1 or not rem or not has_meaningful_elided_prefix(rem):
        return False
    if rem[-1] in _GROUP_TRAILING_SPACE_ALNUM_GUARD:
        return False
    if not tok.isascii() and tok in _GROUP_SUFFIX_GUARD_CHARS:
        return False
    return True


def _plausible_cand_stems(cand_norm: str, edges: EmojiEdgeFlags) -> set[str]:
    stem0, c_lead, c_trail = split_emoji_ocr_noise(cand_norm)
    base_list: list[tuple[str, bool, bool]] = [(cand_norm, False, False)]
    if stem0 and stem0 != cand_norm:
        base_list.append((stem0, bool(c_lead), bool(c_trail)))

    lead_variants: list[tuple[str, bool, bool]] = list(base_list)
    if edges.lead_in_box:
        for s, lead_stripped, trail_stripped in list(base_list):
            if lead_stripped:
                continue
            m1 = re.match(r"^(?:[^\w\s]{1,2}|[\u2460-\u24ff]|[0-9A-Za-z])\s+", s)
            if m1 and has_meaningful_elided_prefix(s[m1.end() :]):
                lead_variants.append((s[m1.end() :].strip(), True, trail_stripped))
            elif (
                len(s) > 1
                and (not s[0].isascii() or s[0].isdigit())
                and has_meaningful_elided_prefix(s[1:])
            ):
                lead_variants.append((s[1:].strip(), True, trail_stripped))

    final_stems: set[str] = set()
    for s, _lead_stripped, trail_stripped in lead_variants:
        if has_meaningful_elided_prefix(s):
            final_stems.add(_compact_fold(s))
        if edges.trail_in_box and not trail_stripped:
            # Strip at most one in-box emoji substitution without touching numbered siblings.
            m_sym = _PIXEL_INBOX_SYMBOL_TRAIL_RE.search(s)
            if m_sym and has_meaningful_elided_prefix(s[: m_sym.start()]):
                final_stems.add(_compact_fold(s[: m_sym.start()]))
                continue
            m_sp_al = re.search(r"\s+([0-9A-Za-z])$", s)
            if m_sp_al and _can_strip_in_box_tail_token(
                s[: m_sp_al.start()].rstrip(), m_sp_al.group(1)
            ):
                final_stems.add(_compact_fold(s[: m_sp_al.start()]))
                continue
            s_ns = s.rstrip()
            if len(s_ns) >= 5 and _can_strip_in_box_tail_token(
                s_ns[:-1].rstrip(), s_ns[-1]
            ):
                final_stems.add(_compact_fold(s_ns[:-1]))
    return {st for st in final_stems if st}


def _plausible_req_stems_against_emoji_cand(req_norm: str, cand_edges: EmojiEdgeFlags) -> set[str]:
    req_stem, r_lead, r_trail = split_emoji_ocr_noise(req_norm)
    variants: list[tuple[str, bool, bool]] = [(req_norm, False, False)]
    if req_stem and req_stem != req_norm:
        variants.append((req_stem, bool(r_lead), bool(r_trail)))
    stripped_emoji = EMOJI_GROUP_RE.sub("", req_norm).strip()
    if stripped_emoji and stripped_emoji != req_norm and has_meaningful_elided_prefix(stripped_emoji):
        had_lead_em = bool(re.match(rf"^\s*{EMOJI_ATOM_PATTERN}", req_norm))
        had_trail_em = bool(re.search(rf"{EMOJI_ATOM_PATTERN}\s*$", req_norm))
        variants.append((stripped_emoji, had_lead_em, had_trail_em))

    if cand_edges.has_lead:
        for s, lead_stripped, trail_stripped in list(variants):
            if lead_stripped:
                continue
            m_l = re.match(r"^(?:[\u2460-\u24ff]|[0-9A-Za-z])\s+", s)
            if m_l and has_meaningful_elided_prefix(s[m_l.end() :]):
                variants.append((s[m_l.end() :].strip(), True, trail_stripped))

    out: set[str] = set()
    for s, _lead_stripped, trail_stripped in variants:
        if has_meaningful_elided_prefix(s):
            out.add(_compact_fold(s))
        if cand_edges.has_trail and not trail_stripped:
            m_sym = _PIXEL_INBOX_SYMBOL_TRAIL_RE.search(s)
            if m_sym and has_meaningful_elided_prefix(s[: m_sym.start()]):
                out.add(_compact_fold(s[: m_sym.start()]))
            elif len(s) >= 5 and _is_safe_single_hallucination_tail(s[:-1].rstrip(), s[-1]):
                out.add(_compact_fold(s[:-1]))
    return {st for st in out if st}


def matches_emoji_ocr_noise_stem(
    cand: str,
    req: str,
    *,
    cand_edges: EmojiEdgeFlags | None = None,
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

    c_stem, c_lead, c_trail = split_emoji_ocr_noise(cand_norm)
    r_stem, r_lead, r_trail = split_emoji_ocr_noise(req_norm)
    if (
        (c_lead or c_trail or r_lead or r_trail)
        and has_meaningful_elided_prefix(c_stem)
        and _compact_fold(c_stem) == _compact_fold(r_stem)
    ):
        return True

    if cand_edges is not None and cand_edges.any_emoji:
        c_stems = _plausible_cand_stems(cand_norm, cand_edges)
        r_stems = _plausible_req_stems_against_emoji_cand(req_norm, cand_edges)
        if c_stems & r_stems:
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
        m_lsym = re.match(r"^(?:[\u2460-\u24ff©®℗℠°•·。&※]+|[0-9A-Za-z])\s+", cleaned)
        if m_lsym and has_meaningful_elided_prefix(cleaned[m_lsym.end() :]):
            cleaned = cleaned[m_lsym.end() :].strip()
    return cleaned or norm_raw


def build_search_queries_for_chat_name(
    chat_name: str,
    *,
    zero_candidates_on_first: bool = False,
) -> list[tuple[str, bool]]:
    """
    Build ordered `(query_text, require_emoji_evidence)` candidates for `Cmd+F` search.

    Entry 0 is always the standard ellipsis-stripped query (`require_emoji_evidence=False`).
    Subsequent fallback queries strip Tier-1 noise, real Unicode emoji runs, circled
    lookalikes, or (only when Attempt 1 yielded 0 candidates) a single trailing/leading
    Vision hallucination token while requiring `require_emoji_evidence=True`.
    """
    cleaned = chat_name.strip()
    if not cleaned:
        return []
    pref, is_el = split_elided_chat_prefix(cleaned)
    q1 = pref if (is_el and has_meaningful_elided_prefix(pref)) else cleaned

    results: list[tuple[str, bool]] = [(q1, False)]
    seen: set[str] = {_compact_fold(q1)}

    def _add(cand_q: str, req_ev: bool) -> None:
        cq = cand_q.strip()
        key = _compact_fold(cq)
        if cq and key not in seen and (has_meaningful_elided_prefix(cq) or len(key) >= 3):
            seen.add(key)
            results.append((cq, req_ev))

    norm = normalize_chat_title(q1) or q1
    if EMOJI_CLUSTER_RE.search(norm):
        no_em = " ".join(EMOJI_GROUP_RE.sub(" ", norm).split()).strip()
        if no_em:
            _add(no_em, False)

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

    return results
