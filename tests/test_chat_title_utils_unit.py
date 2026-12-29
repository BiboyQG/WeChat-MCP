from __future__ import annotations

import wechat_mcp.chat_title_utils as ct_utils


def test_middle_dot_folding_and_wecom_elision_parsing() -> None:
    # Middle-dot glyphs (`·`, `•`, `・`, `∙`, `⋅`) normalize identically across fold & title comparison
    variants = [
        "张三·产品研发",
        "张三•产品研发",
        "张三・产品研发",
        "张三∙产品研发",
        "张三⋅产品研发",
    ]
    folded = {ct_utils.fold_middle_dots(v) for v in variants}
    assert folded == {"张三·产品研发"}
    compact = {ct_utils._script_compact_fold(v) for v in variants}
    assert compact == {"张三·产品研发"}

    # Single-dot, multi-dot, and space-after-`@` WeCom elision vs ASCII abbreviation guards
    assert ct_utils.split_elided_chat_title("饭团福.@饭团外卖") == (
        "饭团福",
        True,
        "饭团外卖",
    )
    assert ct_utils.split_elided_chat_title("汉庭杭….＠华住会") == (
        "汉庭杭",
        True,
        "华住会",
    )
    assert ct_utils.split_elided_chat_title("饭团福…@ 饭团外卖") == (
        "饭团福",
        True,
        "饭团外卖",
    )
    for non_elided in (
        "Ph.D.@清华大学",
        "AppleInc.@阿里云",
        "AcmeLtd.@腾讯云",
        "user.name.@example.com",
    ):
        assert ct_utils.split_elided_chat_title(non_elided) == (
            non_elided,
            False,
            None,
        )


def test_wecom_header_org_blur_matching_and_canonicalization() -> None:
    # Post-click header verifier accepts `@1x` low-contrast WeCom `@Org` glyph blur
    assert ct_utils.matches_wecom_header_org_blur(
        "饭团福利官 @仮因外变", "饭团福…@饭团外卖"
    )
    assert ct_utils.matches_wecom_header_org_blur(
        "饭团福利官 @仮因外变", "饭团福.@饭団外卖"
    )
    assert ct_utils.matches_wecom_header_org_blur(
        "饭团福利官 @饭团外变", "饭团福利官@饭团外卖"
    )
    assert not ct_utils.matches_cjk_ocr_drift(
        "饭团福利官 @仮因外变", "饭团福…@饭团外卖", max_diffs=2
    )

    assert (
        ct_utils.canonicalize_wecom_header_title(
            "饭团福利官 @仮因外变 (185)",
            "饭团福…@饭団外卖",
            strip_group_count=True,
        )
        == "饭团福利官@饭团外卖"
    )
    assert (
        ct_utils.canonicalize_chat_title(
            "饭团福利官 @仮因外变 (185)",
            requested_name="饭团福…@饭団外卖",
            strip_group_count=True,
        )
        == "饭团福利官@饭团外卖"
    )

    # Cross-company and numbered sibling groups must never cross-match
    for wrong_hdr, req_t in (
        ("客服@阿里云", "客服@腾讯云"),
        ("福利群@美团外卖", "福利群@饭团外卖"),
        ("饭团福利一群 @仮因外变", "饭团福利二群@饭团外卖"),
        ("项目组@京东物流", "项目组@顺丰速运"),
    ):
        assert not ct_utils.matches_wecom_header_org_blur(wrong_hdr, req_t)


def test_latin_il_ocr_drift_and_query_variants() -> None:
    assert ct_utils.matches_latin_il_ocr_drift(
        "手写AI-海内外本硕博项目交流群",
        "手写Al-海内外本硕",
        is_prefix=True,
    )
    assert ct_utils.matches_elided_chat_prefix(
        "手写AI-海内外本硕博项目交流群",
        "手写Al-海内外本硕",
    )
    assert ct_utils.matches_latin_il_ocr_drift("AIGC交流群", "AlGC交流群")
    assert ct_utils.matches_latin_il_ocr_drift("Claude用户群", "CIaude用户群")

    # Reject isolated single-letter designators and numeric siblings
    assert not ct_utils.matches_latin_il_ocr_drift("Team I", "Team L")
    assert not ct_utils.matches_latin_il_ocr_drift("Group-I", "Group-l")
    assert not ct_utils.matches_latin_il_ocr_drift("Project 1", "Project l")

    qs = [
        q
        for q, _ev in ct_utils.build_search_queries_for_chat_name(
            "手写Al-海内外本硕..."
        )
    ]
    assert qs[0] == "手写Al-海内外本硕"
    assert "手写AI-海内外本硕" in qs
    assert "手写AI" in qs


def test_leading_wrapper_elision_wecom_multiword_org_interior_symbol_and_bracket_queries() -> None:
    # Leading CJK angle-bracket + 3 CJK chars elision
    assert ct_utils.has_meaningful_elided_prefix("《某某某")
    assert not ct_utils.has_meaningful_elided_prefix("【通知")
    qs_wrap = [
        q for q, _ev in ct_utils.build_search_queries_for_chat_name("《深度学习…")
    ]
    assert qs_wrap[0] == "《深度学习"
    assert "…" not in qs_wrap[0]
    assert "深度学习" in qs_wrap

    # Generalized WeCom `@Org` (including 2-char CJK stem, spaces, and middle dots) vs FinNLP@ACL & email
    assert ct_utils.split_wecom_org_suffix("张三@BC•Family x5") == (
        "张三",
        "BC•Family x5",
        False,
    )
    assert ct_utils.split_wecom_org_suffix("李四 ＠ 客户服务部") == (
        "李四",
        "客户服务部",
        False,
    )
    assert ct_utils.split_wecom_org_suffix("FinNLP@ACL") == (
        "FinNLP@ACL",
        None,
        False,
    )
    assert ct_utils.split_wecom_org_suffix("alice@gmail.com") == (
        "alice@gmail.com",
        None,
        False,
    )
    qs_wecom = [
        q for q, _ev in ct_utils.build_search_queries_for_chat_name("张三@BC•Family x5")
    ]
    assert "张三" in qs_wecom

    # Interior `®` emoji-OCR symbol matching & fallback query
    qs_reg = ct_utils.build_search_queries_for_chat_name("星辰大海 ® 专属顾问")
    assert ("星辰大海", True) in qs_reg
    assert ct_utils.matches_emoji_ocr_noise_stem("星辰大海 🔥 专属顾问", "星辰大海 ® 专属顾问")
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "星辰大海 专属顾问",
        "星辰大海 ® 专属顾问",
        cand_edges=ct_utils.EmojiEdgeFlags(interior_emoji=True),
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem("星辰大海 2 专属顾问", "星辰大海 ® 专属顾问")
    assert not ct_utils.matches_emoji_ocr_noise_stem("星辰大海 专属顾问", "星辰大海 ® 专属顾问")
    assert ct_utils.matches_elided_chat_prefix("星辰大海 © 专属顾问群", "星辰大海 ® 专属")
    assert ct_utils.matches_elided_chat_prefix(
        "星辰大海 专属顾问群交流",
        "星辰大海 ® 专属",
        full_edges=ct_utils.EmojiEdgeFlags(interior_emoji=True),
    )

    # Fullwidth `【】` <-> halfwidth `[]` equivalence across prefix & exact folding
    assert ct_utils.matches_elided_chat_prefix("招行客服经理[此号已停用]", "招行客服经理【此号")
    assert ct_utils._script_compact_fold("招行客服经理[此号]") == ct_utils._script_compact_fold(
        "招行客服经理【此号】"
    )

    # Elided candidate with unclosed fullwidth bracket preserves halfwidth variant + pre-bracket stem
    qs_br = [
        q
        for q, _ev in ct_utils.build_search_queries_for_chat_name(
            "招行客服经理（此号…"
        )
    ]
    assert qs_br[0] == "招行客服经理（此号"
    assert "招行客服经理(此号" in qs_br
    assert "招行客服经理" in qs_br

