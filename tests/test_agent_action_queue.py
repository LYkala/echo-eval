from echo_eval.runner.agent_action_queue import ActionQueue, Candidate


def click(target, *, label="", kind="text", anchor="", reason=""):
    return Candidate(
        target, "click", f"点击{label or target}", "出现对应变化",
        targetKind=kind, label=label, anchor=anchor, blockedReason=reason,
    )


def scroll(target, direction="up"):
    return Candidate(target, "scroll", "方向滑动", "列表移动", direction=direction)


def test_reuses_decisions_after_model_renames_the_same_page_and_controls():
    queue = ActionQueue()
    original = queue.register("芒果TV热播", "首屏", [
        scroll("热播节目列表"),
        click("顶部电影分类", label="电影"),
        click("进度条右边的按钮", kind="icon", anchor="播放器.播放暂停"),
    ])
    first_scroll, movie, play = queue.eligible(original)
    queue.mark_tried(original, first_scroll)
    queue.finish(first_scroll, "passed")
    queue.mark_tried(original, movie)
    queue.finish(movie, "failed")
    queue.mark_tried(original, play)
    queue.finish(play, "inconclusive")

    revealed = queue.register("芒果TV首页热播", "第二屏", [
        scroll("主内容区"),
        click("电影页签", label="电影"),
        click("圆形播放器按钮", kind="icon", anchor="播放器.播放暂停"),
        click("月隐传说卡片", label="月隐传说"),
    ], page_id=original.page_id)

    assert [action.candidate.target for action in queue.eligible(revealed)] == ["月隐传说卡片"]
    assert queue.status(movie) == "failed"
    assert queue.status(play) == "inconclusive"
    assert queue.discovered == 5
    assert queue.tested == 3
    assert queue.register("芒果TV首页热播", "第二屏", []).id == revealed.id


def test_scroll_priority_allows_initial_direction_and_defers_exploration_after_scroll():
    queue = ActionQueue(max_scrolls_per_direction=2)
    first = queue.register("热播", "第一屏", [scroll("网格"), click("搜索", label="搜索")])
    queue.mark_tried(first, queue.eligible(first)[0])
    second = queue.register("热播", "第二屏", [
        scroll("列表"), scroll("列表", "down"), click("电影", label="电影"),
    ], page_id=first.page_id)

    assert [action.candidate.action for action in queue.eligible(second)] == ["scroll", "click"]
    movie, = queue.eligible(second, prefer_clicks=True)
    queue.mark_tried(second, movie)
    further, previous = queue.eligible(second, prefer_clicks=True)
    assert (further.candidate.direction, previous.candidate.direction) == ("up", "down")
    queue.mark_tried(second, further)

    third = queue.register("热播", "第三屏", [scroll("内容")], page_id=first.page_id)
    assert not queue.eligible(third)
    assert queue.skipped == 1


def test_module_entries_are_deferred_without_demoting_media_titles():
    queue = ActionQueue()
    view = queue.register("热播", "推荐", [
        click("顶部导航-我的频道入口"),
        click("应用设置图标", kind="icon"),
        click("登录同步观看历史的按钮", label="请登录"),
        click("右上角的开通会员按钮"),
        click("会员专区"),
        click("立即开通VIP会员"),
        click("我的野蛮女友", label="我的野蛮女友"),
        click("七号会员", label="七号会员"),
        click("搜索", kind="icon"),
        scroll("节目列表"),
    ])

    ordered = [action.candidate.target for action in queue.eligible(view)]
    assert ordered[:4] == ["节目列表", "我的野蛮女友", "七号会员", "搜索"]
    assert set(ordered[4:]) == {
        "顶部导航-我的频道入口", "应用设置图标", "登录同步观看历史的按钮", "右上角的开通会员按钮",
        "会员专区", "立即开通VIP会员",
    }


def test_deferred_modules_do_not_keep_regular_scroll_pending():
    queue = ActionQueue()
    first = queue.register("热播", "第一屏", [scroll("节目列表")])
    queue.mark_tried(first, queue.eligible(first)[0])
    second = queue.register("热播", "第二屏", [click("我的"), scroll("节目列表")], page_id=first.page_id)
    assert [action.candidate.action for action in queue.eligible(second, prefer_clicks=True)] == ["scroll", "click"]


def test_reveal_and_media_controls_keep_player_queue_priority_and_identity():
    queue = ActionQueue()
    view = queue.register("播放页", "未展开", [
        click("设置"),
        Candidate("调整播放进度", "media", "快进10秒", "进度向前"),
        scroll("播放器"),
        Candidate("屏幕中央", "reveal", "点击坐标960,600", "显示控制栏"),
    ])
    ordered = queue.eligible(view)
    assert [action.candidate.action for action in ordered] == ["reveal", "scroll", "media", "click"]
    reveal, _, media, _ = ordered
    queue.mark_tried(view, reveal)
    queue.mark_tried(view, media)

    revealed = queue.register("播放页", "展开", [
        Candidate("打开控件", "reveal", "点击坐标950,595", "显示播放器控件"),
        Candidate("快进按钮", "media", "快进10秒", "进度增加十秒"),
        Candidate("快退按钮", "media", "快退10秒", "进度减少十秒"),
        scroll("播放器"),
    ], page_id=view.page_id)
    assert [action.id for action in queue.visible(revealed)[:2]] == [reveal.id, media.id]
    assert [action.candidate.utterance for action in queue.eligible(revealed, prefer_clicks=True)] == ["快退10秒"]


def test_same_visible_label_does_not_merge_distinct_controls_or_pages():
    queue = ActionQueue()
    view = queue.register("热播", "第一屏", [
        click("搜索框", label="搜索", anchor="顶部.搜索"),
        click("相关推荐的搜索", label="搜索", anchor="推荐区.搜索"),
        click("第一项卡片", kind="position"),
    ])
    a, b, position = queue.pending(view)
    assert len({a.id, b.id, position.id}) == 3

    revealed = queue.register("热播", "第二屏", [click("第一项卡片", kind="position")], page_id=view.page_id)
    assert queue.pending(revealed)[0].id != position.id
    other = queue.register("电影", "第一屏", [click("搜索框", label="搜索", anchor="顶部.搜索")])
    assert queue.pending(other)[0].id != a.id


def test_preserves_meaningful_punctuation_in_control_identity():
    queue = ActionQueue()
    view = queue.register("播放页", "倍速菜单", [click("1.5倍速", label="1.5倍速"), click("15倍速", label="15倍速")])
    fractional, integer = queue.pending(view)
    assert fractional.id != integer.id
    updated = queue.register("播放页", "倍速菜单", [click("１．５倍速", label="１．５倍速")])
    assert queue.pending(updated)[0].id == fractional.id


def test_fresh_view_keeps_queued_targets_when_model_reuses_the_view_label():
    queue = ActionQueue()
    first = queue.register("热播", "推荐列表", [click("节目甲", label="节目甲")])
    second = queue.register("热播", "推荐列表", [click("节目乙", label="节目乙")], page_id=first.page_id, fresh_view=True)
    assert first.id != second.id
    assert queue.remaining == 2
    assert queue.pending(first)[0].candidate.target == "节目甲"
    assert queue.pending(second)[0].candidate.target == "节目乙"

    revisited = queue.register(
        "热播", "推荐列表", [click("节目甲", label="节目甲")], view_id=first.id, fresh_view=True,
    )
    assert revisited.id == first.id
    queue.mark_tried(revisited, queue.pending(revisited)[0])
    assert queue.remaining == 1


def test_refreshing_the_same_view_keeps_id_while_updating_block_reason():
    queue = ActionQueue()
    original = queue.register("热播", "推荐", [click("搜索", label="搜索", reason="有弹窗遮挡")])
    assert not queue.pending(original)
    assert queue.skipped == 1

    updated = queue.register("热播页", "热播推荐", [click("搜索", label="搜索")], view_id=original.id)
    action, = queue.pending(updated)
    assert updated.page_id == original.page_id
    assert queue.discovered == 1
    assert queue.skipped == 0
    queue.mark_tried(updated, action)
    queue.finish(action, "passed")
    assert not queue.pending(updated)
    assert queue.status(action) == "passed"
