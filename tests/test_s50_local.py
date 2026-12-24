"""Offline S50 development tests. Only simulated devices and temporary folders."""
import zipfile
from contextlib import nullcontext
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from echo_eval.device.logs import PACKAGE
from echo_eval.s50_local import privacy, environment as env
from echo_eval.s50_local.catalog import (
    Stop, TEST, assets, catalog, compatible, component, identify, validate_locale,
)
from echo_eval.s50_local.device import Bridge, Device, State


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(privacy.time, "sleep", lambda _: None)


# Unit tests use synthetic message text. Release verification also exercises
# all three localized message hashes with the resources from the actual APKs.
@pytest.fixture
def notice(monkeypatch):
    import hashlib
    monkeypatch.setattr(privacy, "MESSAGES",
                        {lang: hashlib.sha256((lang + " notice").encode()).hexdigest()
                         for lang in privacy.COPY})
    return Screen


class Screen:
    def __init__(self, language, checked=(False, False)):
        self.language = language
        self.checked = list(checked) if language == "zh" else []
        self.taps = []
        self.dismissed = False
        self.message = language + " notice"

    def installed(self):
        return "CN-B" if self.language == "zh" else "EG"

    def ui(self):
        if self.dismissed:
            return '<hierarchy><node package="launcher"/></hierarchy>'
        title, yes, no = privacy.COPY[self.language]
        root = ET.Element("hierarchy")
        for text, key in [(title, "android:id/alertTitle"), (self.message, "android:id/message")]:
            ET.SubElement(root, "node", {"package": PACKAGE, "resource-id": key, "text": text})
        labels = [(privacy.AGREE, yes), (privacy.DECLINE, no)]
        if self.checked:
            labels.extend(privacy.CHECKS.items())
        for i, (key, text) in enumerate(labels):
            x = 100 * (1-i if self.language == "ar" else i)
            ET.SubElement(root, "node", {
                "package": PACKAGE, "text": text, "resource-id": key, "clickable": "true",
                "enabled": str(i != 0 or all(self.checked)).lower(),
                "checked": str(i >= 2 and self.checked[i-2]).lower(),
                "class": "android.widget." + ("CheckBox" if i >= 2 else "Button"),
                "bounds": f"[{x},10][{x+80},50]"})
        return ET.tostring(root, encoding="unicode")

    def tap(self, x, y):
        self.taps.append((x, y))
        if x >= 200:
            self.checked[x // 100 - 2] = True
        else:
            assert all(self.checked)
            self.dismissed = True


@pytest.mark.parametrize("lang,expected", [
    ("zh", [240, 340, 40]), ("ar", [140]), ("en", [40])
])
def test_localized_auto_click(notice, lang, expected):
    screen = notice(lang)
    assert privacy.handle(screen, lang, print)
    assert screen.taps == [(x, 30) for x in expected]
    assert not privacy.handle(screen, lang, print)


def test_checked_items_are_not_toggled(notice):
    screen = notice("zh", [True, False])
    assert privacy.handle(screen, None, print)
    assert screen.taps == [(340, 30), (40, 30)]


@pytest.mark.parametrize("old,new", [
    ("en notice", "updated notice"), ("Decline", "Cancel"), ("button1", "button5"),
    ("[0,10]", "[120,10]"), ("[0,10][80,50]", "[100,10][180,50]"),
    ('enabled="true"', 'enabled="false"'), ('clickable="true"', 'clickable="false"'),
    ("Agree and continue", "Continue"), ("<hierarchy>", "<hierarchy><node package='other'/>"),
    ("android:id/message", "custom"), ("android.widget.Button", "other"),
])
def test_mismatched_ui_never_tapped(notice, old, new):
    screen = notice("en")
    xml = screen.ui().replace(old, new)
    screen.ui = lambda: xml
    with pytest.raises(Stop):
        privacy.handle(screen, "en", print)
    assert not screen.taps


def test_wrong_language_or_other_package(notice):
    screen = notice("ar")
    with pytest.raises(Stop):
        privacy.parse(screen.ui(), "en")
    assert privacy.parse(screen.ui().replace(PACKAGE, "other"), "ar") is None


def test_late_ui_change_blocks_click(notice):
    screen = notice("en")
    frames = iter([screen.ui(), "<hierarchy><node/></hierarchy>"])
    screen.ui = lambda: next(frames)
    with pytest.raises(Stop):
        privacy.handle(screen, "en", print)
    assert not screen.taps


def test_stuck_prompt_no_repeat(notice):
    screen = notice("en")
    screen.tap = lambda *args: screen.taps.append(args)
    with pytest.raises(Stop):
        privacy.handle(screen, "en", print)
    assert len(screen.taps) == 1


def test_watch_deduplicates_event(notice):
    screen = notice("ar")
    screen.assistant_focused = lambda: True
    events = iter([b"new", b"new", None, b"new"])
    screen.notice_event = lambda: next(events)
    with pytest.raises(StopIteration):
        privacy.watch(screen, print)
    assert screen.taps == [(140, 30)]


def test_watch_no_notice_no_taps(notice):
    screen = notice("en")
    events = iter([None, None, None])
    screen.notice_event = lambda: next(events)
    screen.assistant_focused = lambda: False
    with pytest.raises(StopIteration):
        privacy.watch(screen, print)
    assert not screen.taps


def digests(name):
    return [catalog()[name][role]["sha256"] for role in ("app", "test")]


def test_reject_foreign_mixed_and_other_signature():
    assert identify(digests("CN-A")) == "CN-A"
    for pair in [("CN-A", "EG"), ("EG", "CN-A"), ("unknown", "EG")]:
        with pytest.raises(Stop):
            compatible(*pair)
    for bad in [["abc", "123"], [digests("CN-B")[0], digests("EG")[1]]]:
        with pytest.raises(Stop):
            identify(bad)
    for site in ("CN-B", "EG"):
        assert identify(digests(site)) == site
        assert component(site).startswith(TEST + "/")


def test_missing_or_tampered_files(tmp_path):
    with pytest.raises(Stop):
        assets(tmp_path, "CN-B")
    (tmp_path / catalog()["EG"]["app"]["name"]).write_bytes(b"broken")
    with pytest.raises(Stop):
        assets(tmp_path, "EG")


@pytest.mark.parametrize("locale", ["", "null,", "en-US;id", "ar_EG", "zh-CN\n", "zh-CN,,en-US"])
def test_bad_locale(locale):
    with pytest.raises(Stop):
        validate_locale(locale)


@pytest.mark.parametrize("langs,code", [("en-US\nen", "en"), ("ar-EG", "ar"), ("zh_CN", "zh"),
                                        ("", None), ("ar\nen", None), ("fr", None)])
def test_read_dataset_language(tmp_path, langs, code):
    csv = tmp_path / "cases.csv"
    csv.write_text("language\n" + langs, encoding="utf-8-sig")
    archive = tmp_path / "dialogs.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.write(csv, "cases.csv")
    for path in (csv, archive):
        if code:
            assert env.dataset_language(path) == code
        else:
            with pytest.raises(Stop):
                env.dataset_language(path)


class Sim:
    serial = "s50-test-serial"
    identity = "12345"
    bridge = SimpleNamespace(run=lambda *_: "install-multi-package")
    pair = "CN-B"
    tags = "zh-CN,en-US,ar-EG"
    busy = False
    fail = False
    wake = "OPENED"
    closed = "CLOSED"

    def __init__(self):
        self.history = []

    def inspect(self, log):
        return self.pair

    def pid(self):
        return "701"

    def state(self):
        return State(self.pair, self.tags)

    def locale(self):
        return self.tags

    def locale_tool(self):
        return nullcontext()

    def installed(self):
        return self.pair

    def assistant_focused(self):
        return True

    def before_change(self, pair):
        if self.busy:
            raise Stop("busy")

    def ui(self):
        return "<hierarchy><node/></hierarchy>"

    def set_locale(self, tags):
        self.history.append(("language", tags))
        self.tags = tags

    def install(self, files):
        self.history.append(("install", files))
        self.pair = files
        if self.fail:
            raise Stop("lost ack")

    def start(self, pair):
        self.history.append(("start", pair))
        return self.pid()

    def command(self, pair, pid, op):
        assert pair == self.pair and pid == self.pid()
        self.history.append((op, pid))
        if op == "wake":
            return dict(outcome=self.wake, connected="true")
        return dict(outcome=self.closed, stopSuccess="true", remoteClosed="true")

    def await_idle(self, pair):
        return self.pid()


@pytest.fixture
def sim(tmp_path, monkeypatch):
    device = Sim()
    monkeypatch.setattr(env, "assets", lambda folder, pair: pair)
    journal = env.Journal(tmp_path, device.identity)
    return device, journal, lambda code: env.switch(device, tmp_path, journal, code, print)


def test_roundtrip_keeps_original_locales(sim):
    device, journal, go = sim
    original = device.state()
    go("en")
    assert device.state() == State("EG", "en-US")
    go("ar")
    assert device.state() == State("EG", "ar-EG")
    go("ar")
    assert journal.load()["origin"] == original
    go("restore")
    assert device.state() == original and journal.load() is None
    assert [v for k, v in device.history if k == "install"] == ["EG", "CN-B"]
    assert [v for k, v in device.history if k == "language"] == ["en-US", "ar-EG", original.locales]


def test_no_overwrite_if_busy_or_no_recovery(sim):
    device, journal, go = sim
    device.busy = True
    for action in ("en", "restore"):
        with pytest.raises(Stop):
            go(action)
    assert not device.history and journal.load() is None


def test_lost_ack_never_reinstalls(sim):
    device, journal, go = sim
    device.fail = True
    with pytest.raises(Stop, match="lost ack"):
        go("en")
    with pytest.raises(Stop):
        go("ar")
    go("en")
    assert device.history.count(("install", "EG")) == 1
    device.fail = False
    go("restore")
    assert not journal.path.exists()


def test_changed_device_or_corrupt_journal(sim):
    device, journal, go = sim
    go("en")
    count = len(device.history)
    device.tags = "de-DE"
    with pytest.raises(Stop):
        go("ar")
    journal.path.write_text("{}", encoding="utf8")
    with pytest.raises(Stop):
        go("restore")
    assert len(device.history) == count


@pytest.mark.parametrize("failure", ["wake", "closed"])
def test_bad_receipt_preserves_checkpoint(sim, failure):
    device, journal, go = sim
    setattr(device, failure, "FAILED")
    with pytest.raises(Stop):
        go("en")
    assert journal.load()["stage"] == "switching"


def test_unsupported_install_is_never_split(sim):
    device, journal, go = sim
    device.bridge = SimpleNamespace(run=lambda *_: "install-multiple")
    with pytest.raises(Stop):
        go("ar")
    assert not device.history and journal.load() is None


def test_late_real_prompt_retry(sim, notice):
    device, journal, go = sim
    screen = notice("en")
    device.ui = screen.ui
    def tap(x, y):
        screen.tap(x, y)
        device.wake = "OPENED"
    device.tap = tap
    device.wake = "OPEN_PENDING"
    go("en")
    assert screen.taps == [(40, 30)] and device.history.count(("wake", "701")) == 2


def test_parallel_prompt_during_wake(sim, notice, monkeypatch):
    import threading
    device, _, go = sim
    screen = notice("ar")
    tap_done = threading.Event()
    device.ui = screen.ui
    def tap(x, y):
        screen.tap(x, y)
        tap_done.set()
    device.tap = tap
    original = device.command
    def command(pair, pid, op):
        if op == "wake":
            assert tap_done.wait(4)
        return original(pair, pid, op)
    device.command = command
    monkeypatch.setattr(env, "wait", lambda *_a, **_k: SimpleNamespace(done=set()))
    go("ar")
    assert screen.taps == [(140, 30)]


def test_atomic_adb_arguments(tmp_path):
    device = Device.__new__(Device)
    device.guard = lambda: None
    calls = []
    device.adb = lambda *args, **kw: calls.append((args, kw)) or "Success"
    device.install([tmp_path / "app(3).apk", tmp_path / "test(2).apk"])
    assert calls == [(("install-multi-package", "-r", "-t", "app(3).apk", "test(2).apk"),
                      dict(cwd=tmp_path, timeout=180))]


def test_focus_is_not_just_a_package_prefix():
    device = Device.__new__(Device)
    device.guard = lambda: None
    for bad in [PACKAGE + ".test", "different", "other." + PACKAGE]:
        device.shell = lambda _: "mCurrentFocus=Window{abc u0 " + bad + "}"
        with pytest.raises(Stop):
            device.tap(10, 40)


def test_transport_and_pid():
    bridge = Bridge.__new__(Bridge)
    bridge.devices = lambda: [("one", "device", "5"), ("two", "device", "7")]
    with pytest.raises(Stop):
        bridge.select()
    def reply(*cmd, **kwargs):
        assert cmd[:3] == ("-t", "7", "shell")
        if cmd[3] == "getprop ro.serialno":
            return "test"
        if cmd[3] == "am get-current-user":
            return "0"
        if cmd[3].startswith("pidof"):
            return "344"
        return "INSTRUMENTATION_RESULT: pid=345\nINSTRUMENTATION_RESULT: command=probe\nINSTRUMENTATION_CODE: -1"
    bridge.run = reply
    with pytest.raises(Stop, match="回执"):
        bridge.select("two").command("EG", "344", "probe")


def test_watch_finds_late_focused_window(notice):
    screen = notice("zh")
    events = iter([None, b"popup", b"popup", b"popup"])
    focus = iter([False, False, True])
    screen.notice_event = lambda: next(events)
    screen.assistant_focused = lambda: next(focus)
    with pytest.raises(StopIteration):
        privacy.watch(screen, print)
    assert screen.taps == [(240, 30), (340, 30), (40, 30)]


def test_watch_fails_if_window_remains_unknown(notice):
    screen = notice("en")
    events = iter([None, b"popup", b"popup", b"popup"])
    screen.notice_event = lambda: next(events)
    screen.assistant_focused = lambda: False
    with pytest.raises(Stop, match="窗口"):
        privacy.watch(screen, print)
    assert not screen.taps


def test_wrong_pair_never_clicked(notice):
    screen = notice("en")
    screen.installed = lambda: "CN-B"
    with pytest.raises(Stop, match="站点"):
        privacy.handle(screen, None, print)
    assert not screen.taps


def test_failure_while_switching_restores_origin(sim, tmp_path, monkeypatch):
    from echo_eval.s50_local import __main__ as cli
    device, _, _ = sim
    initial = device.state()
    former = device.set_locale
    def fail_ar(tags):
        if tags == "ar-EG":
            raise Stop("blocked locale")
        former(tags)
    device.set_locale = fail_ar
    monkeypatch.setattr(cli, "check", lambda *args: None)
    args = SimpleNamespace(action="roundtrip", file=None, apks=tmp_path, data=tmp_path, serial=None)
    with pytest.raises(Stop, match="blocked locale"):
        cli.run(args, print, SimpleNamespace(select=lambda serial: device))
    assert device.state() == initial
    assert list((tmp_path / "state").glob("*.restored"))


def test_readonly_has_no_install_or_wake(sim, tmp_path):
    from echo_eval.s50_local import __main__ as cli
    device, _, _ = sim
    args = SimpleNamespace(action="inspect", apks=tmp_path, data=tmp_path, serial=None)
    cli.run(args, print, SimpleNamespace(select=lambda serial: device))
    assert not device.history


def test_permission_report_is_scoped_to_user_zero():
    device = Device.__new__(Device)
    device.shell = lambda cmd: ("User 0: installed=true\nUser 10: installed=true\n"
                                " android.permission.RECORD_AUDIO: granted=true"
                                if cmd.startswith("dumpsys") else "SYSTEM_ALERT_WINDOW: ignore")
    assert device.permissions() == (False, False)
