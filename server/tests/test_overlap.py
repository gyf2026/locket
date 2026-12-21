"""重叠合并的判定(需求 27.3):纯函数。"""

import pytest

from locket_server.overlap import MIN_CHARS, MergeConfig, coverage, is_duplicate, normalize


def test_normalize_drops_punctuation_and_case() -> None:
    assert normalize("Hello, World! 你好,世界。") == "helloworld你好世界"
    assert normalize(" \n ") == ""


def test_identical_and_noisy_copies_are_duplicates() -> None:
    a = "明天下午三点和设计团队开会讨论吊坠的外壳"
    b = "明天下午三点,和设计团队开会,讨论掉坠的外壳。"  # 另一个麦克风把「吊」听成「掉」
    assert coverage(a, a) == 1.0
    assert is_duplicate(a, b, 0.6)


def test_shorter_piece_inside_longer_text_is_duplicate() -> None:
    """两个来源切段的位置不同:短的那一段整个在长的里面。"""
    long = "明天下午三点和设计团队开会讨论吊坠的外壳记得周五之前把演示视频剪好"
    assert is_duplicate("记得周五之前把演示视频剪好", long, 0.6)
    assert is_duplicate(long, "记得周五之前把演示视频剪好", 0.6)


def test_different_sentences_are_not_duplicates() -> None:
    assert not is_duplicate("明天下午三点和设计团队开会讨论吊坠的外壳", "预算方面老王说要控制在五十万以内", 0.6)


def test_english_duplicates() -> None:
    a = "Okay so for the pendant prototype let's lock the case design"
    b = "ok so for the pendant prototype lets lock the case design"
    assert is_duplicate(a, b, 0.6)
    assert not is_duplicate(a, "the quarterly budget needs approval by friday", 0.6)


def test_too_short_texts_are_never_merged() -> None:
    assert MIN_CHARS == 6
    assert not is_duplicate("好的好的", "好的好的", 0.6)  # 太短,容易误判
    assert not is_duplicate("嗯", "嗯,好的,我知道了知道了", 0.6)
    assert is_duplicate("好的我知道了", "好的我知道了", 0.6)


def test_threshold_matters() -> None:
    a, b = "我们明天上午十点在三号会议室开会", "我们明天下午两点在四号会议室开会"
    assert not is_duplicate(a, b, 0.95)
    assert is_duplicate(a, b, 0.6)


def test_merge_config_validation() -> None:
    assert MergeConfig() == MergeConfig(enabled=True, min_similarity=0.6)
    for bad in (0.1, 1.0):
        with pytest.raises(ValueError):
            MergeConfig(enabled=True, min_similarity=bad)


def test_short_unrelated_utterance_does_not_match_long_coalesced_clip() -> None:
    """Regression: 30s coalesced transcripts must not match unrelated short clips via scattered 1-char hits."""
    short = "这个不是这样子的"
    long_unrelated = "下午在家丰雅写日记把字写好后再看一小会儿让眼睛休息一下这个滑滑梯不是结冰了吗你这样子跑来跑去小心碰到柜子"
    assert not is_duplicate(short, long_unrelated, 0.6)
    assert coverage(short, long_unrelated) < 0.6
    # Contiguous real duplicate inside a long clip still matches.
    long_real = "下午在家丰雅写日记把字写好后再看一小会儿这个不是这样子的你这样跑来跑去小心碰到柜子"
    assert is_duplicate(short, long_real, 0.6)
