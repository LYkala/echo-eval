"""Remember the visible operation queue and outcomes across screenshots."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from echo_eval.runner.agent_utterances import SWIPE_UTTERANCES


_SCROLL_DIRECTIONS = tuple(SWIPE_UTTERANCES)
_CLICK_PRIORITY = {"text": 1, "icon": 2, "position": 3}
_DEFERRED_MODULE_PRIORITY = 4
_MODULE_ENTRY = re.compile(
    r"(?:(?:打开|进入|点击|点一下|点|选择|顶部|底部|左上角|右上角|左下角|右下角|左侧|右侧|导航栏?|频道栏|菜单栏)(?:的)?)*"
    r"(?:我的(?:主页|页面|频道)?|个人中心|(?:系统|应用|账号|播放|播放器)?设置|"
    r"(?:请|立即|去|扫码|账号|手机号)?登录|登录账号|"
    r"(?:(?:立即)?开通|续费|购买)?(?:芒果tv|芒果|vip)?会员(?:中心|服务|服务协议|专区|权益|续费)?|(?:开通|续费)?vip)"
    r"(?:页签|频道|导航|标签|入口|按钮|图标|卡片|选项)*"
)


def _identity(value: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", value).casefold())


def _control_identity(value: str) -> str:
    # Visible punctuation is meaningful, such as the decimal in 1.5倍速.
    return "".join(unicodedata.normalize("NFKC", value).casefold().split())


@dataclass(frozen=True)
class Candidate:
    target: str
    action: str
    utterance: str
    expected: str
    direction: str = ""
    blockedReason: str = ""
    targetKind: str = ""
    anchor: str = ""
    label: str = ""
    opensVideo: bool = False
    searchQuery: str = ""
    goalRole: str = ""


@dataclass
class ActionView:
    page_id: str
    id: str
    page: str
    view: str


@dataclass(frozen=True)
class QueuedAction:
    id: str
    page_id: str
    candidate: Candidate

    @property
    def priority(self) -> tuple[int, int]:
        candidate = self.candidate
        if candidate.action == "reveal":
            return -1, 0
        if candidate.action == "scroll":
            return 0, _SCROLL_DIRECTIONS.index(candidate.direction)
        if candidate.action in ("media", "search"):
            return 1, 0
        priority = _CLICK_PRIORITY.get(candidate.targetKind, 3)
        if any(_MODULE_ENTRY.fullmatch(_identity(value)) for value in (candidate.target, candidate.label, candidate.utterance)):
            return _DEFERRED_MODULE_PRIORITY, priority
        return priority, 0


class ActionQueue:
    def __init__(self, max_scrolls_per_direction: int = 3) -> None:
        self._max_scrolls_per_direction = max_scrolls_per_direction
        self._page_aliases: dict[str, str] = {}
        self._page_ids: set[str] = set()
        self._view_aliases: dict[tuple[str, str], str] = {}
        self._views: dict[str, ActionView] = {}
        self._visible: dict[str, list[QueuedAction]] = {}
        self._action_ids: dict[tuple[str, str, str], str] = {}
        self._actions: dict[str, QueuedAction] = {}
        self._results: dict[str, str] = {}
        self._scrolls: Counter[tuple[str, str]] = Counter()

    def register(
        self,
        page: str,
        view: str,
        candidates: list[Candidate],
        *,
        page_id: str | None = None,
        view_id: str | None = None,
        fresh_view: bool = False,
    ) -> ActionView:
        previous = self._views.get(view_id or "")
        page_alias = _identity(page)
        page_id = page_id or (previous.page_id if previous else None) or self._page_aliases.get(page_alias)
        if page_id is None:
            page_id = f"page-{len(self._page_ids) + 1}"
        self._page_ids.add(page_id)
        self._page_aliases[page_alias] = page_id

        view_alias = (page_id, _identity(view))
        if view_id is None and not fresh_view:
            view_id = self._view_aliases.get(view_alias)
        if view_id is None:
            view_id = f"view-{len(self._views) + 1}"
        existing = self._views.get(view_id)
        if existing is None:
            existing = ActionView(page_id, view_id, page, view)
            self._views[view_id] = existing
        else:
            existing.page, existing.view = page, view
        self._view_aliases[view_alias] = view_id

        labels = Counter(
            _control_identity(item.label) for item in candidates if item.action == "click" and item.targetKind == "text"
        )
        visible: dict[str, QueuedAction] = {}
        for item in candidates:
            key = self._action_key(item, existing, labels)
            action_id = self._action_ids.get(key)
            if action_id is None:
                action_id = f"action-{len(self._action_ids) + 1}"
                self._action_ids[key] = action_id
            action = QueuedAction(action_id, page_id, item)
            # Resolving duplicate rows in a discovery result must not discard a
            # reason supplied for blocking one of the copies.
            if action_id not in visible or item.blockedReason:
                visible[action_id] = action
                self._actions[action_id] = action
        self._visible[view_id] = list(visible.values())
        return existing

    @staticmethod
    def _action_key(
        candidate: Candidate, view: ActionView, labels: Counter[str],
    ) -> tuple[str, str, str]:
        if candidate.action == "reveal":
            return view.page_id, "reveal", "player controls"
        if candidate.action == "media":
            return view.page_id, "media", _control_identity(candidate.utterance)
        if candidate.action == "search":
            return view.page_id, "search", "search"
        if candidate.action == "scroll":
            # A direction-only SDK instruction scrolls the principal region.
            return view.id, "scroll", candidate.direction
        if anchor := _control_identity(candidate.anchor):
            return view.page_id, "anchor", anchor
        target = _control_identity(candidate.target)
        if candidate.targetKind == "position":
            return view.id, "position", target
        label = _control_identity(candidate.label)
        if candidate.targetKind == "text" and label and labels[label] == 1:
            return view.page_id, "label", label
        return view.page_id, "target", target

    def status(self, action: QueuedAction) -> str:
        if action.id in self._results:
            return self._results[action.id]
        candidate = action.candidate
        if candidate.blockedReason or (
            candidate.action == "scroll"
            and self._scrolls[action.page_id, candidate.direction] >= self._max_scrolls_per_direction
        ):
            return "skipped"
        return "pending"

    def pending(self, view: ActionView) -> list[QueuedAction]:
        return [action for action in self.visible(view) if self.status(action) == "pending"]

    def visible(self, view: ActionView) -> list[QueuedAction]:
        return self._visible[view.id]

    def eligible(self, view: ActionView, *, prefer_clicks: bool = False) -> list[QueuedAction]:
        pending = self.pending(view)
        if any(
            action.candidate.action in ("click", "media", "search") and action.priority[0] < _DEFERRED_MODULE_PRIORITY
            for action in pending
        ):
            pending = [
                action for action in pending
                if action.candidate.action != "scroll" or (
                    not prefer_clicks and not self._scrolls[view.page_id, action.candidate.direction]
                )
            ]
        return sorted(pending, key=lambda action: action.priority)

    def mark_tried(self, view: ActionView, action: QueuedAction) -> None:
        if self.status(action) != "pending":
            return
        self._results[action.id] = "sent"
        if action.candidate.action == "scroll":
            self._scrolls[view.page_id, action.candidate.direction] += 1

    def finish(self, action: QueuedAction, outcome: str) -> None:
        if self._results.get(action.id) == "sent":
            self._results[action.id] = outcome

    @property
    def discovered(self) -> int:
        return len(self._actions)

    @property
    def tested(self) -> int:
        return len(self._results)

    @property
    def remaining(self) -> int:
        return sum(self.status(action) == "pending" for action in self._actions.values())

    @property
    def skipped(self) -> int:
        return sum(self.status(action) == "skipped" for action in self._actions.values())
