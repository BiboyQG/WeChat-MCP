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
