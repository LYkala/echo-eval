"""Recognize only the audited first-wake notices. No system permission clicks."""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from echo_eval.device.logs import PACKAGE
from .catalog import site_of, Stop, require

AGREE = "android:id/button1"
DECLINE = "android:id/button2"
COLLECT = PACKAGE + ":id/wake_collection_check"
POLICY = PACKAGE + ":id/wake_policy_check"
COPY = {
    "zh": ("语音助手信息收集说明", "同意并继续", "不同意"),
    "en": ("Voice assistant privacy (test only)", "Agree and continue", "Decline"),
    "ar": ("خصوصية المساعد الصوتي (للاختبار فقط)", "الموافقة والمتابعة", "رفض"),
}
# SHA-256 of the visible wake_privacy_message resource with whitespace normalized.
MESSAGES = {
    "zh": "f8c645e771a6733b0afa3615c748141c6b17e2c66c93a1e17b8b1262dbb0bf57",
    "en": "9bfc20aea755d9c5416137fc1a30fb30064356a14d2d75996c02f7a309ef16e8",
    "ar": "2aba617003a93f96a696fded5cd4560ed4a5ca72885737e339c4765a6bf58d9e",
}
CHECKS = {COLLECT: "我同意按说明收集和使用语音及必要的设备与会话信息",
          POLICY: "我已阅读并同意《语音助手隐私协议》"}


@dataclass(frozen=True)
class Dialog:
    language: str
    checked: tuple
    # IDs and live bounds of the two buttons and any checkboxes.
    controls: tuple

    @property
    def next_action(self):
        if self.language == "zh":
            for key, state in zip(CHECKS, self.checked):
                if not state:
                    return key
        return AGREE


def parse(xml, language):
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise Stop("界面树无效，暂停点击") from exc
    require(root.tag == "hierarchy" and root.find(".//node") is not None, "无法读取当前界面")
    nodes = [n.attrib for n in root.iter("node")]
    app = [n for n in nodes if n.get("package") == PACKAGE]
    titles = {values[0] for values in COPY.values()}
    candidates = [n for n in app if n.get("text") in titles]
    if language is None:
        if not candidates:
            require(not any(n.get("resource-id") in (COLLECT, POLICY) for n in app),
                    "发现未知版本的提示，未点击")
            return None
        language = next(lang for lang, labels in COPY.items() if labels[0] == candidates[0]["text"])
    title, yes, no = COPY[language]
    if not candidates and not any(n.get("resource-id") in (AGREE, DECLINE, COLLECT, POLICY)
                                  for n in app):
        return None
    require(len(candidates) == 1 and candidates[0]["text"] == title
            and len(app) == len(nodes), "不是当前语种的独立首次唤醒提示，禁止点击")
    messages = [n.get("text", "") for n in app if n.get("resource-id") == "android:id/message"]
    require(len(messages) == 1 and
            hashlib.sha256(" ".join(messages[0].split()).encode()).hexdigest() == MESSAGES[language],
            "协议正文无法读取或已变化，已停止自动操作")
    required = {AGREE: yes, DECLINE: no}
    if language == "zh":
        required.update(CHECKS)
    else:
        require(not any(n.get("class") == "android.widget.CheckBox" for n in app),
                "埃及提示出现未知勾选项")
    require(all(n.get("resource-id") in required for n in app
                if n.get("class") == "android.widget.CheckBox"), "发现额外的勾选项，未点击")
    controls, checked = [], []
    for key, label in required.items():
        matches = [n for n in app if n.get("resource-id") == key]
        require(len(matches) == 1, "提示控件缺失或重复")
        item = matches[0]
        kind = "CheckBox" if key in CHECKS else "Button"
        require(item.get("class") == "android.widget." + kind and item.get("text") == label
                and item.get("clickable") == "true" and item.get("visible-to-user", "true") == "true",
                "提示文字或按钮状态不符合已核验版本")
        if key in CHECKS:
            require(item.get("checked") in ("true", "false"), "无法确定勾选状态")
            checked.append(item["checked"] == "true")
        if key != AGREE:
            require(item.get("enabled") == "true", "提示控件未就绪")
        bounds = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", item.get("bounds", ""))
        require(bounds, "无法定位提示控件")
        x, y, right, bottom = map(int, bounds.groups())
        require(0 <= x < right <= 16384 and 0 <= y < bottom <= 16384, "提示控件范围异常")
        for _, (a, b, c, d) in controls:
            require(right <= a or bottom <= b or x >= c or y >= d, "提示控件位置重叠")
        controls.append((key, (x, y, right, bottom)))
    button = next(n for n in app if n.get("resource-id") == AGREE)
    require(button.get("enabled") == ("true" if all(checked) else "false"),
            "确认按钮与勾选状态不一致，暂停点击")
    return Dialog(language, tuple(checked), tuple(controls))


def handle(device, language, report):
    """Handle the pinned test builds only. Never act on an unknown notice."""
    dialog = parse(device.ui(), language)
    if dialog is None:
        return False
    language = dialog.language
    report("识别到已核验的测试提示 " + COPY[language][0])
    for _ in range(3):
        action = dialog.next_action
        require(site_of(device.installed()) == ("CN-B" if language == "zh" else "EG"), "操作前检测到站点变更")
        require(parse(device.ui(), language) == dialog, "点击前界面已变化，请在设备上核对")
        x, y, right, bottom = dict(dialog.controls)[action]
        device.tap((x + right) // 2, (y + bottom) // 2)
        time.sleep(0.35)
        after = parse(device.ui(), language)
        if action == AGREE:
            require(after is None, "提示仍然存在，未重复点击")
            report("已自动确认测试提示，提示已离开前台。仍需复核试唤醒")
            return True
        expected = list(dialog.checked)
        expected[list(CHECKS).index(action)] = True
        require(after and after.checked == tuple(expected) and after.controls == dialog.controls,
                "勾选结果或控件位置改变，已停止后续点击")
        dialog = after
    raise Stop("未完成提示处理")


def watch(device, report):
    """Observe an already prepared test device, without starting or stopping sessions."""
    report("在前台监看首次唤醒提示。Ctrl+C 结束，不换包、不改语言、不发送唤醒")
    seen = None
    last_click = None
    first = True
    misses = 0
    while True:
        event = device.notice_event()
        if first or (event and event != seen):
            # Allow for a log event arriving before WindowManager publishes focus.
            if device.assistant_focused():
                require(last_click is None or time.monotonic() - last_click > 60,
                        "一分钟内重复出现提示，请核对协议保存状态")
                if handle(device, None, report):
                    last_click = time.monotonic()
                    report("继续监看。实际会话状态由原测试流程核对")
                    seen = event
                elif first:
                    seen = event
            elif first:
                seen = event
            first = False
            misses = misses + 1 if event and seen != event else 0
            require(misses < 3, "检测到首次唤醒提示事件，但无法核实窗口，未点击")
        time.sleep(2)
