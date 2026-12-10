from echo_eval.runner.agent_utterances import (
    clean_spoken_text,
    recognized_player_utterance,
    recognized_sdk_utterance,
    sdk_search_utterance,
    spoken_utterance,
)


def test_video_standard_commands_are_single_utterances():
    commands = (
        "快进", "快退10秒", "快进三十秒", "1.5倍速", "二倍速播放", "原速",
        "半倍速", "上一集", "下一集", "跳到1分30秒",
    )
    for utterance in commands:
        assert recognized_player_utterance(utterance, "video")


def test_music_supports_play_pause_tracks_and_relative_seek():
    for utterance in ("播放", "继续播放", "暂停", "暂停播放", "上一首", "下一首", "快进", "快退", "快进10秒", "快退半分钟"):
        assert recognized_player_utterance(utterance, "music")


def test_player_commands_reject_combined_actions_and_cross_player_operations():
    for utterance in ("点击下一集", "下一集然后暂停", "快进10秒，切换倍速", "下一首"):
        assert not recognized_player_utterance(utterance, "video")
    for utterance in ("上一集", "1.5倍速", "播放暂停切换", "快退10秒然后上一首"):
        assert not recognized_player_utterance(utterance, "music")
    assert not recognized_player_utterance("暂停", None)


def test_generic_sdk_click_path_preserves_existing_commands():
    assert recognized_sdk_utterance("下一首", "芒果TV")
    assert recognized_sdk_utterance("1.5倍速", "网易云音乐")
    assert recognized_sdk_utterance("每日推荐", "网易云音乐")
    assert recognized_sdk_utterance("亮度调低50%", "S50 设置")


def test_search_requires_a_single_term_and_favorite_alias_is_app_specific():
    assert sdk_search_utterance("简.爱") == "搜索简爱"
    assert sdk_search_utterance("再见爱人") == "搜索再见爱人"
    assert sdk_search_utterance("周杰伦然后点击播放") is None
    assert sdk_search_utterance("***") is None
    assert recognized_sdk_utterance("收藏", "网易云音乐")
    assert not recognized_sdk_utterance("收藏", "芒果TV")


def test_spoken_utterance_removes_symbols_from_visible_names():
    assert spoken_utterance("点击《简.爱》") == "点击简爱"
    assert spoken_utterance(" 点击『ABC*01'』♪！ ") == "点击ABC01"
    assert spoken_utterance("点击A+B，播放。") == "点击AB，播放。"
    assert spoken_utterance("*♪!") == ""
    assert clean_spoken_text("50% off") == "50 off"


def test_spoken_utterance_retains_numeric_command_meaning():
    speed = spoken_utterance("1.5倍速")
    assert speed == "倍速调到一点五"
    assert recognized_player_utterance(speed, "video")
    assert spoken_utterance("一点五倍速") == speed
    assert spoken_utterance("调到1.5倍速") == speed
    assert spoken_utterance("倍速调到1.5") == speed
    assert spoken_utterance(speed) == speed
    assert spoken_utterance("0.5倍速播放") == "半倍速"

    level = spoken_utterance("亮度调到50％")
    assert level == "亮度调到百分之50"
    assert recognized_sdk_utterance(level, "S50 设置")
    assert spoken_utterance("音量调高20%") == "音量调高百分之20"
    assert spoken_utterance("点击坐标960,600") == "点击坐标960，600"
    assert spoken_utterance("点击坐标960×600") == "点击坐标960，600"
