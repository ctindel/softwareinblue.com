"""YouTube Studio driver, tested against a scripted page. No browser, no network.

The fake page defines ONLY the Playwright methods the driver may use. A stray
`keyboard`, `type` or `press` call is an AttributeError, and a `fill` on the
login path is an assertion, so "the script never types credentials" is checked
by construction, not by reading the code.
"""
from __future__ import annotations

import os
import re
import stat
import time
import dataclasses
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scripts.podcast_lib import youtube_studio as ys
from urllib.parse import urlsplit

from scripts.podcast_lib.youtube_studio import SELECTORS, StudioError, UploadSpec
from tests.thumbs import jpg_bytes, png_bytes

# Captured at import, before any fixture patches the module: the real launcher, so its kwargs can be checked.
REAL_CLOAK_LAUNCH = ys._cloak_launch

EDIT_BODY = "Visibility\n{vis}\n"


# ---------------------------------------------------------------------------
# Scripted page
# ---------------------------------------------------------------------------

def _key_for(role: str, pattern: str) -> str:
    """Map a Playwright role lookup back to its SELECTORS key, so a test fails if the driver invents a selector."""
    for key, (r, pat) in SELECTORS.items():
        if r == role and pat == pattern:
            return key
    raise AssertionError(f"driver looked up {role!r} {pattern!r}, which is not in SELECTORS")


class FakeLocator:
    def __init__(self, page: "FakePage", key: str, scope: str | None = None) -> None:
        self.page = page
        self.key = key
        self.scope = scope  # the key of the element this lookup was made inside, if any

    @property
    def first(self) -> "FakeLocator":
        return self

    def get_by_role(self, role: str, name) -> "FakeLocator":
        if self.key != "upload_dialog":
            raise AssertionError(f"{role} lookups are only allowed inside the upload dialog (got {self.key})")
        return FakeLocator(self.page, _key_for(role, name.pattern), scope=self.key)

    def count(self) -> int:
        if self.key in self.page.counts:  # a test can say how many elements match (duplicate names)
            return self.page.counts[self.key]
        return 1 if self.key in self.page.present else 0

    def is_visible(self) -> bool:
        return self.key in self.page.visible

    def is_enabled(self) -> bool:
        return self.key in self.page.enabled

    def is_checked(self) -> bool:
        return self.key in self.page.checked

    def click(self) -> None:
        self.page.clicks.append(self.key)
        self.page.schedule_click(self.key)
        self.page.on_click(self.key)
        if self.key == "edit_save":  # Save: a pending thumbnail becomes the saved one; Save is disabled again
            if not self.page.save_stays_enabled:
                self.page.enabled.discard("edit_save")
            if self.page.thumb_pending and self.page.save_commits:
                self.page.present.add("thumbnail_uploaded")
                vid = re.search(r"/vi/([^/]+)/", self.page.thumb_src).group(1)  # the same video, now a custom image
                self.page.thumb_src = f"https://i9.ytimg.com/vi/{vid}/mqdefault.jpg?v=6b180d60"
                self.page.thumb_pending = False
        if self.key == "show_more":  # Show more reveals the advanced fields, the language box among them
            self.page.visible.add("language_box")
        if self.key.startswith("visibility_") or self.key == "not_made_for_kids":
            self.page.checked = {k for k in self.page.checked if not k.startswith("visibility_")}
            self.page.checked.add(self.key)

    def fill(self, value: str) -> None:
        self.page.fills.append((self.key, value))
        self.page.values[self.key] = value
        self.page.focus = self.key

    def input_value(self) -> str:
        return self.page.schedule_text(self.key)

    def evaluate(self, _js: str):
        if "activeElement" in _js:  # is this the element the keyboard would type into?
            lost = self.page.focus_lost_after_keys is not None and len(self.page.keys) >= self.page.focus_lost_after_keys
            return self.page.focus == self.key and not lost
        return self.page.readback.get(self.key, self.page.values.get(self.key, ""))

    def get_attribute(self, name: str):
        if self.key == "schedule_zone" and name == "aria-label":  # the note is an icon's label (live), with trailing space
            return self.page.schedule_text(self.key) + " "
        return self.page.attrs.get((self.key, name))

    def inner_text(self) -> str:
        if self.key == "schedule_zone":
            return ""  # live: the note is a yt-icon with an aria-label and no text
        if self.key in SCHEDULE_FIELDS:
            return self.page.schedule_text(self.key)
        if self.key == "language_box":  # the real trigger's text: its heading, then the shown value ("Select" if unset)
            return f"Title and description language\n{self.page.values.get(self.key) or 'Select'}"
        return self.page.values.get(self.key, "")

    def set_input_files(self, path: str) -> None:
        self.page.uploads.append((self.key, path))
        n = len(self.page.uploads)
        if n in self.page.accept_on:  # this selection is accepted: the details form appears
            self.page.visible.add("title_box")
        self.page.on_file_set(self.page, n)

    def wait_for(self, state: str, timeout: int) -> None:
        if self.key not in self.page.visible:
            raise TimeoutError(f"{self.key} never became {state} within {timeout} ms")


class FakeComboLocator(FakeLocator):
    """A combobox lookup. count() is how many comboboxes on the page have an accessible name the pattern matches."""

    def __init__(self, page: "FakePage", key: str, name) -> None:
        super().__init__(page, key)
        self.name = name

    def count(self) -> int:
        if self.key in self.page.counts:
            return self.page.counts[self.key]
        if self.key not in self.page.present:
            return 0
        return sum(1 for k, n in self.page.combobox_names.items()
                   if self.name.search(n) and (k in self.page.present or k not in SELECTORS and k.endswith("_box")))


class FakeTriggers:
    """page.locator('ytcp-dropdown-trigger'): Studio's dropdown triggers; .filter(has_text=...) narrows by their text."""

    def __init__(self, page: "FakePage") -> None:
        self.page = page

    def filter(self, has_text) -> "FakeComboLocator":
        return FakeComboLocator(self.page, _key_for("dropdown_trigger", has_text.pattern), has_text)


class FakeOption:
    """The language list's options, looked up by role and exact label. Clicking one shows its label in the box."""

    def __init__(self, page: "FakePage", name) -> None:
        self.page = page
        self.name = name

    @property
    def first(self) -> "FakeOption":
        return self

    def _matches(self) -> list[str]:
        return [o for o in self.page.language_options if self.name.search(o)]

    def count(self) -> int:
        return len(self._matches())

    def click(self) -> None:
        self.page.clicks.append("language_option")
        label = self._matches()[0]
        self.page.language_choices.append(label)
        if self.page.language_sticks:
            self.page.values["language_box"] = label


class _FileChooser:
    def __init__(self, page: "FakePage") -> None:
        self.value = self
        self.page = page

    def set_files(self, path: str) -> None:
        self.page.thumb_uploads.append(path)
        self.page.on_thumbnail_set(self.page)

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


SCHEDULE_FIELDS = ("schedule_date_trigger", "schedule_date_input", "schedule_time_input")
SCHEDULE_DATE_RE = re.compile(r"^([A-Z][a-z]{2}) (\d{1,2}), (\d{4})$")
SCHEDULE_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2}) ?(AM|PM)$")


class FakeKeyboard:
    """What the driver may use: type and insert_text at the end of the description, and the schedule fields' keys
    (select all, Backspace, typed text, Enter) as the live Date and Time inputs behave (Studio dialog, 2026-12-23)."""

    def __init__(self, page: "FakePage") -> None:
        self.page = page

    def press(self, key: str) -> None:
        pg = self.page
        assert pg.focus in ("schedule_date_input", "schedule_time_input"), f"key {key} sent with focus {pg.focus}"
        pg.keys.append(("press", key))
        if key == "ControlOrMeta+A":
            pg.sched["selected"] = True
        elif key == "Backspace":
            pg.sched["buf"] = "" if pg.sched["selected"] else pg.sched["buf"][:-1]
            pg.sched["selected"] = False
        elif key == "Enter":
            pg.schedule_commit()
        else:
            raise AssertionError(f"unexpected key {key}")

    def _append(self, kind: str, text: str) -> None:
        pg = self.page
        if pg.focus in ("schedule_date_input", "schedule_time_input"):
            pg.keys.append((kind, text))
            pg.sched["buf"] = text if pg.sched["selected"] else pg.sched["buf"] + text
            pg.sched["selected"] = False
            return
        assert self.page.focus == "description_box", f"keyboard used outside the description (focus {self.page.focus})"
        self.page.keys.append((kind, text))
        self.page.values["description_box"] += text

    def type(self, text: str, delay: float = 0) -> None:
        self._append("type", text)

    def insert_text(self, text: str) -> None:
        self._append("insert_text", text)


def _show_thumbnail_preview(page: "FakePage") -> None:
    """What Studio shows once the file is accepted (live 2026-12-23 snapshot): the new image in the thumbnail slot,
    no `Upload file` control, `Undo changes` and `Save` enabled. NOT yet 'Uploaded thumbnail': that is the label of a
    saved custom thumbnail (seen only on wF10RDKVTRw and 6cW_rZWX1xM, whose thumbnails were already saved)."""
    page.present.discard("thumbnail_button")
    page.enabled.add("edit_save")
    page.thumb_pending = True


class FakePage:
    """Only the methods the driver may call. Sets say which elements exist, show, are enabled or are selected."""

    def __init__(self, url: str = "https://studio.youtube.com/") -> None:
        self.url = url
        self.present: set[str] = set()
        self.visible: set[str] = set()
        self.enabled: set[str] = set()
        self.checked: set[str] = set()
        self.values: dict[str, str] = {}
        self.readback: dict[str, str] = {}  # what a read returns when it differs from what was typed
        self.attrs: dict[tuple[str, str], str] = {}
        self.clicks: list[str] = []
        self.fills: list[tuple[str, str]] = []
        self.focus: str | None = None  # the key of the field last filled
        self.keys: list[tuple[str, str]] = []  # (type | insert_text, text) sent to the keyboard
        self.keyboard = FakeKeyboard(self)
        self.focus_lost_after_keys: int | None = None  # after this many key calls the field no longer has focus
        self.uploads: list[tuple[str, str]] = []
        self.thumb_uploads: list[str] = []
        self.body = "YouTube Studio"
        self.gotos: list[str] = []
        self.on_goto = lambda url: None
        self.dialogs: list["FakeDialog"] = []  # every role=dialog element, in DOM order
        self.dialog_clicks: list[tuple[str, str]] = []  # (heading, button name) for each click on a dialog
        self.accept_on: set[int] = set()  # file selections (1-based) after which the details form appears
        self.form_on_dismiss = False  # closing any dialog makes the details form appear
        self.on_file_set = lambda page, n: None  # hook: runs after each file selection
        self.on_click = lambda key: None  # hook: runs after each click on a SELECTORS element
        # hook: runs after a thumbnail file is given to the chooser; by default the section then shows
        # (the 'Uploaded thumbnail' label appears only after Save)
        self.on_thumbnail_set = _show_thumbnail_preview
        self.thumb_src = "https://i9.ytimg.com/vi/AAAAAAAAAAA/mq2.jpg?sqp=auto"  # the header image's src (no v= = auto)
        self.thumb_pending = False  # a chosen file shown as a preview, not saved yet
        self.save_commits = True  # False: Save is clicked but the thumbnail is not stored
        self.save_stays_enabled = False  # True: Save is still enabled after the click (the save never finished)
        self.on_dialog_click = lambda dialog, name: None  # hook: runs after a click on a dialog's button
        self.counts: dict[str, int] = {}  # how many elements a SELECTORS key matches (default: 1 if present)
        self.hrefs: list[str] = []  # the page's links (a[href]), for the channel check
        self.rows: list[FakeRow] = []  # the Content list's rows
        self.language_options = ["English (United Kingdom)", "English (United States)", "English", "Spanish"]
        # accessible names of the page's comboboxes: "Video language" is a different field from the one to set
        self.combobox_names = {"language_box": "Title and description language",
                               "video_language_box": "Video language", "schedule_time": "Time"}
        self.values["video_language_box"] = "English (United States)"
        self.language_choices: list[str] = []  # the labels of the options that were clicked
        self.language_sticks = True  # False: a click on an option does not change what the box shows
        # The Visibility step's Schedule section (live 2026-12-23): default tomorrow 12:00 AM, the browser's zone.
        self.sched = {"date": "Dec 24, 2026", "time": "12:00\u202fAM", "zone": "(GMT-0500)", "buf": "",
                      "selected": False}
        # what Studio shows after Schedule: "live" = 'Video scheduled' with the Visibility dialog still present (live
        # 2026-12-23); "none" = nothing; a FakeDialog = that dialog instead of 'Video scheduled'
        self.after_schedule: object = "live"
        self.sched_rejects: object = False  # True, "date" or "time": that input ignores Enter (nothing is committed)

    def schedule_text(self, key: str) -> str:
        sc = self.sched
        return {"schedule_date_trigger": sc["date"], "schedule_time_input": sc["time"],
                "schedule_date_input": sc["buf"],
                "schedule_zone": f"Default set to local time zone {sc['zone']}"}[key]

    def schedule_click(self, key: str) -> None:
        sc = self.sched
        if key == "schedule_expander":  # the Schedule section opens: its fields and the Schedule button appear
            for k in ("schedule_date_trigger", "schedule_time_input", "schedule_zone", "schedule_button"):
                self.present.add(k)
                self.visible.add(k)
                self.enabled.add(k)
        elif key == "schedule_date_trigger":  # the nested 'Select date' dialog with its Enter date box
            self.present.add("schedule_date_input")
            self.visible.add("schedule_date_input")
        elif key == "schedule_button" and self.after_schedule != "none":
            if isinstance(self.after_schedule, FakeDialog):
                self.dialogs.append(self.after_schedule)
            else:
                when = datetime.strptime(f"{sc['date']} {sc['time'].replace(chr(8239), ' ')}", "%b %d, %Y %I:%M %p")
                self.dialogs.append(FakeDialog("Video scheduled", f"Your video will be set to public on "
                                               f"{when:%B} {when.day}, {when.year} at "
                                               f"{when.hour % 12 or 12}:{when:%M} {when:%p}",
                                               buttons=("Close", "Close")))
        elif key in ("schedule_date_input", "schedule_time_input"):
            self.focus = key
            sc["buf"] = sc["date"] if key == "schedule_date_input" else sc["time"]
            sc["selected"] = False

    def schedule_commit(self) -> None:
        sc = self.sched
        if self.sched_rejects is True or self.sched_rejects == ("date" if self.focus == "schedule_date_input" else "time"):
            return
        if self.focus == "schedule_date_input" and SCHEDULE_DATE_RE.match(sc["buf"]):
            if self.sched_rejects != "date-kept-old":  # the picker closes but keeps the old date
                sc["date"] = sc["buf"]
            self.present.discard("schedule_date_input")
            self.visible.discard("schedule_date_input")
        elif self.focus == "schedule_time_input" and (m := SCHEDULE_TIME_RE.match(sc["buf"])):
            sc["time"] = f"{int(m.group(1))}:{m.group(2)}\u202f{m.group(3)}"

    def get_by_role(self, role: str, name=None) -> FakeLocator:
        if role in ("dialog", "alertdialog") and name is None:  # the driver lists every dialog and reads each one
            return FakeDialogList(self, role)
        if role == "row" and name is None:  # the Content list's rows
            return FakeRowList(self)
        if role == "link":
            raise AssertionError("the video link must be looked up inside the upload dialog, never on the page")
        if role == "combobox":  # matched by accessible name like Playwright, so a too-wide pattern finds several
            return FakeComboLocator(self, _key_for(role, name.pattern), name)
        if role == "option":  # the language list's entries: the label is chosen by the driver, not a SELECTORS key
            return FakeOption(self, name)
        return FakeLocator(self, _key_for(role, name.pattern))

    def locator(self, css: str):
        if css == "a[href]":
            return FakeHrefs(self)
        if css == "ytcp-dropdown-trigger":
            return FakeTriggers(self)
        for key, (kind, pattern) in SELECTORS.items():
            if kind == "css" and pattern == css:
                return FakeLocator(self, key)
        raise AssertionError(f"unexpected CSS selector {css!r}")

    def goto(self, url: str, wait_until=None) -> None:
        self.gotos.append(url)
        self.url = url
        self.on_goto(url)

    def inner_text(self, _selector: str) -> str:
        return self.body

    def evaluate(self, js: str):
        if "Video thumbnail" in js:  # the src of the header image `Video thumbnail: <title>`
            return self.thumb_src
        raise AttributeError("'FakePage' object has no evaluate for this script")  # the language-DOM dump says so

    def screenshot(self, path: str, full_page: bool = False) -> None:
        Path(path).write_bytes(b"\x89PNG fake")

    def expect_file_chooser(self) -> _FileChooser:
        return _FileChooser(self)


class FakeContext:
    def __init__(self, page: FakePage) -> None:
        self.pages = [page]
        self.closed = False

    def new_page(self) -> FakePage:  # pragma: no cover - a page exists in every test
        raise AssertionError("the driver opened a second page")

    def close(self) -> None:
        self.closed = True

    @property
    def cookies(self):  # reading cookies out of the profile is forbidden
        raise AssertionError("the driver read cookies")

    @property
    def storage_state(self):
        raise AssertionError("the driver read storage state")


class FakeDialog:
    """A role=dialog element. Its first line is the heading, as the driver reads it."""

    def __init__(self, heading: str, body: str = "", buttons: tuple[str, ...] = ("Got it",),
                 textboxes: tuple[str, ...] = (), role: str = "dialog") -> None:
        self.role = role
        self.heading = heading
        self.body = body
        self.buttons = list(buttons)
        self.textboxes = list(textboxes)
        self.visible = True

    def text(self) -> str:
        return f"{self.heading}\n\n{self.body}"


def _modal(heading: str = "You're all set", buttons: tuple[str, ...] = ("Got it",)) -> FakeDialog:
    """The announcement in the 2026-12-06 Episode 46 snapshot."""
    return FakeDialog(heading, "You already have access to this feature.\n\nTry refreshing the page.", buttons)


def _upload_dialog() -> FakeDialog:
    """The Upload dialog before a file is chosen (snapshot text), with an allowlisted button to tempt a click."""
    return FakeDialog("Upload videos",
                      "Drag and drop video files to upload\n\nSelect files\n\n"
                      "By submitting your videos to YouTube, you acknowledge that you agree to YouTube's "
                      "Terms of Service and Community Guidelines.",
                      buttons=("Select files", "Got it"))


class FakeDialogList:
    def __init__(self, page: FakePage, role: str = "dialog") -> None:
        self.page = page
        self.role = role

    def _matching(self) -> list:
        return [d for d in self.page.dialogs if d.role == self.role]

    def count(self) -> int:
        return len(self._matching())

    def nth(self, i: int) -> "FakeDialogNode":
        return FakeDialogNode(self.page, self._matching()[i])


class FakeDialogNode:
    def __init__(self, page: FakePage, dialog: FakeDialog) -> None:
        self.page = page
        self.dialog = dialog

    def is_visible(self) -> bool:
        return self.dialog.visible

    def inner_text(self) -> str:
        return self.dialog.text()

    def get_by_role(self, role: str, name=None):
        if role == "textbox":
            assert name is not None, "a dialog's textboxes are looked up by name"
            return FakeTextboxList([t for t in self.dialog.textboxes if re.search(name.pattern, t, re.IGNORECASE)])
        assert role == "button" and name is None, "a dialog's buttons are read by role only"
        return FakeButtonList(self.page, self.dialog)


class FakeHrefs:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    def evaluate_all(self, _js: str) -> list[str]:
        return list(self.page.hrefs)


class FakeRow:
    """A table row on the Content list: its anchors' href attributes and its cells' text."""

    def __init__(self, hrefs=(), cells=()) -> None:
        self.hrefs = list(hrefs)
        self.cells = list(cells)


class FakeRowList:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    def count(self) -> int:
        return len(self.page.rows)

    def nth(self, i: int) -> "FakeRowNode":
        return FakeRowNode(self.page.rows[i])


class _FakeAttrList:
    def __init__(self, values: list[str]) -> None:
        self.values = values

    def evaluate_all(self, _js: str) -> list[str]:
        return list(self.values)


class FakeRowNode:
    def __init__(self, row: FakeRow) -> None:
        self.row = row

    def locator(self, css: str) -> _FakeAttrList:
        assert css == "a[href]", css  # the driver reads anchors' hrefs, never a row's text
        return _FakeAttrList(self.row.hrefs)

    def get_by_role(self, role: str, name=None) -> "FakeCellList":
        assert role == "cell" and name is None, "a row's cells are read by role only"
        return FakeCellList(self.row.cells)


class FakeCellList:
    def __init__(self, cells: list[str]) -> None:
        self.cells = cells

    def count(self) -> int:
        return len(self.cells)

    def nth(self, i: int) -> "FakeCellNode":
        return FakeCellNode(self.cells[i])


class FakeCellNode:
    def __init__(self, text: str) -> None:
        self.text = text

    def inner_text(self) -> str:
        return self.text


class FakeTextboxList:
    def __init__(self, names: list[str]) -> None:
        self.names = names

    def count(self) -> int:
        return len(self.names)


class FakeButtonList:
    def __init__(self, page: FakePage, dialog: FakeDialog) -> None:
        self.page = page
        self.dialog = dialog

    def count(self) -> int:
        return len(self.dialog.buttons)

    def nth(self, i: int) -> "FakeButtonNode":
        return FakeButtonNode(self.page, self.dialog, self.dialog.buttons[i])


class FakeButtonNode:
    def __init__(self, page: FakePage, dialog: FakeDialog, name: str) -> None:
        self.page = page
        self.dialog = dialog
        self.name = name

    def is_visible(self) -> bool:
        return True

    def inner_text(self) -> str:
        return self.name

    def click(self) -> None:
        self.page.dialog_clicks.append((self.dialog.heading, self.name))
        self.page.dialogs.remove(self.dialog)  # a click on a button closes its dialog
        if self.page.form_on_dismiss:
            self.page.visible.add("title_box")
        self.page.on_dialog_click(self.dialog, self.name)


UPLOAD_DIALOG_PRESENT = {"upload_dialog", "video_link"}


def _signed_in_studio(url: str = "https://studio.youtube.com/") -> FakePage:
    p = FakePage(url)
    p.present |= {"create_button", "file_input", "title_box", "description_box", "thumbnail_button",
                  "not_made_for_kids", "next_button", "visibility_private", "visibility_unlisted",
                  "visibility_public", "visibility_schedule", "schedule_date", "schedule_time",
                  "final_button", "upload_menu_item", "upload_dialog", "video_link", "edit_save",
                  "show_more", "language_box", "schedule_expander"}
    p.visible |= {"create_button", "upload_menu_item", "title_box", "upload_dialog", "video_link", "show_more",
                  "schedule_expander"}
    p.enabled |= {"next_button", "final_button", "create_button", "edit_save"}
    p.attrs[("video_link", "href")] = "https://youtu.be/AAAAAAAAAAA"
    return p


def _signed_out_page() -> FakePage:
    """Signed out: navigating to Studio is redirected to Google's sign-in, as the real site does."""
    p = FakePage("https://accounts.google.com/signin")
    p.on_goto = lambda url: setattr(p, "url", "https://accounts.google.com/signin")
    return p


def _edit_page_shows(page: FakePage, *, visibility: str = "Public", schedule: str | None = None,
                     thumbnail: bool = True, title: str | None = None, description: str | None = None,
                     language: str | None = None) -> None:
    """What the saved video's edit page shows, once the driver navigates to it."""
    def on_goto(url: str) -> None:
        if "/edit" not in url:
            return
        page.body = (f"Scheduled for {schedule}" if schedule else EDIT_BODY.format(vis=visibility))
        if title is not None:
            page.readback["title_box"] = title
        if description is not None:
            page.readback["description_box"] = description
        if not thumbnail:
            page.present.discard("thumbnail_uploaded")
        if language is not None:  # what the language box stores on a fresh load ("Select" when unset)
            page.values["language_box"] = language
            page.visible.discard("language_box")  # the advanced section is collapsed on a fresh load
    page.on_goto = on_goto


@pytest.fixture
def paths(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    monkeypatch.setattr(ys, "REPO_ROOT", repo)
    monkeypatch.setattr(ys, "PROFILE_DIR", tmp_path / "cfg" / "sib-youtube" / "profile")
    monkeypatch.setattr(ys, "SNAPSHOT_ROOT", tmp_path / "cfg" / "sib-youtube" / "snapshots")
    clock = {"t": 0.0}
    monkeypatch.setattr(ys, "_now", lambda: clock["t"])

    def tick(seconds: float) -> None:  # the fake clock advances when the driver sleeps
        clock["t"] += seconds
    monkeypatch.setattr(ys, "_sleep", tick)
    ep = repo / "episodes" / "Episode46"
    ep.mkdir(parents=True)
    video = ep / "Episode46_Final.mp4"
    video.write_bytes(b"x" * 10)
    thumb = tmp_path / "thumb.png"
    thumb.write_bytes(png_bytes(1080, 1920, 100))
    return {"video": video, "thumb": thumb, "tmp": tmp_path, "repo": repo}


def _spec(paths, **kw) -> UploadSpec:
    base = dict(episode=46, video=paths["video"], thumbnail=paths["thumb"],
                title="Episode 46 | Jenny White", description="Line one.\n\nLine two.",
                visibility="public", publish_at=None, channel=None)
    base.update(kw)
    return UploadSpec(**base)


def _launch_with(page: FakePage, calls: list | None = None):
    def launch(profile, *, headless):
        if calls is not None:
            calls.append({"profile": Path(profile), "headless": headless})
        return FakeContext(page)
    return launch


# ---------------------------------------------------------------------------
# Upload flow and read-back on the saved video's edit page
# ---------------------------------------------------------------------------

def test_public_upload_fills_the_form_then_reads_the_saved_video_back(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    calls: list = []
    res = ys.upload_video(_spec(paths), launch=_launch_with(page, calls))
    assert res == ys.UploadResult(video_id="AAAAAAAAAAA")
    assert calls == [{"profile": ys.PROFILE_DIR, "headless": True}]
    assert ("title_box", "Episode 46 | Jenny White") in page.fills
    assert ("description_box", "Line one.\n\nLine two.") in page.fills
    assert page.uploads == [("file_input", str(paths["video"]))]
    assert page.thumb_uploads == [str(paths["thumb"])]
    assert "not_made_for_kids" in page.checked and "visibility_public" in page.checked
    # the id is accepted only after the saved video was read back: public uploads are verified too
    assert "https://studio.youtube.com/video/AAAAAAAAAAA/edit" in page.gotos


def test_a_public_upload_whose_title_reads_back_differently_is_not_accepted(paths):
    """Why: the id is written to the YAML; a public video with the wrong title must not be recorded as ours."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", title="Something else")
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "verify-in-studio" and "title differs" in exc.value.detail


def test_private_upload_checks_visibility_text_on_the_edit_page(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Private")
    assert ys.upload_video(_spec(paths, visibility="private"), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert "visibility_private" in page.checked


def test_a_visibility_that_does_not_match_the_plan_is_a_failure(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")  # saved as public, planned as unlisted
    with pytest.raises(StudioError, match="visibility text is missing or is not unlisted"):
        ys.upload_video(_spec(paths, visibility="unlisted"), launch=_launch_with(page))


def test_a_saved_video_without_a_thumbnail_fails_loud(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", thumbnail=False)
    with pytest.raises(StudioError, match="does not show 'Uploaded thumbnail'"):
        ys.upload_video(_spec(paths), launch=_launch_with(page))


def test_the_description_is_read_back_too(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", description="Line one.")
    with pytest.raises(StudioError, match="description differs"):
        ys.upload_video(_spec(paths), launch=_launch_with(page))


def _winter(paths, **kw):
    return _spec(paths, publish_at=datetime(2031, 1, 2, 15, 30, tzinfo=ZoneInfo("America/New_York")), **kw)


def test_a_scheduled_upload_opens_the_schedule_section_types_the_date_and_time_and_presses_schedule(paths):
    """Why: the live Visibility step has no Schedule radio (live 2026-12-23: the run died at 'Element not found').
    The Schedule section is collapsed behind 'Click to expand'; its date is a picker with a typed 'Enter date' box and
    its time a text input. The final button is 'Schedule', never Publish, and no visibility radio is ever clicked
    (Public is the dialog's default and must stay untouched)."""
    page = _signed_in_studio()
    page.sched["zone"] = "(GMT-0500)"
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    assert ys.upload_video(_winter(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    clicks = page.clicks
    assert clicks.index("schedule_expander") < clicks.index("schedule_date_trigger") < clicks.index("schedule_button")
    assert page.sched["date"] == "Jan 2, 2031" and page.sched["time"] == "3:30\u202fPM"
    assert [k for k in page.keys if k[0] == "type"][-2:] == [("type", "Jan 2, 2031"), ("type", "3:30 PM")]
    assert not {"visibility_schedule", "visibility_public", "visibility_unlisted", "visibility_private",
                "final_button"} & set(clicks)
    assert ("schedule_date", "Jan 2, 2031") not in page.fills  # typed, not filled


def test_the_old_date_and_time_are_cleared_before_the_new_ones_are_typed(paths):
    """Why: typing into the field without clearing APPENDS ('Dec 24, 202Dec 28, 20266', live): select all and Backspace
    first, then type, then Enter."""
    page = _signed_in_studio()
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    ys.upload_video(_winter(paths), launch=_launch_with(page))
    keys = page.keys
    first = keys.index(("press", "ControlOrMeta+A"))
    assert keys[first:first + 4] == [("press", "ControlOrMeta+A"), ("press", "Backspace"), ("type", "Jan 2, 2031"),
                                     ("press", "Enter")]
    assert keys.count(("press", "ControlOrMeta+A")) == 2 and keys.count(("press", "Enter")) == 2


@pytest.mark.parametrize("field", ["date", "time"])
def test_a_date_or_time_that_does_not_show_what_was_typed_stops_before_schedule_is_pressed(paths, field):
    """Why: a video that goes public at the wrong hour is the failure to avoid; the dialog is read back BEFORE the
    final button, and a mismatch is fatal."""
    page = _signed_in_studio()
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    page.sched_rejects = field
    with pytest.raises(StudioError, match=f"schedule {field}"):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert "schedule_button" not in page.clicks and "final_button" not in page.clicks


def test_a_picker_that_closes_on_the_old_date_is_caught_by_reading_the_date_back(paths):
    page = _signed_in_studio()
    page.sched_rejects = "date-kept-old"
    with pytest.raises(StudioError, match="schedule date reads 'Dec 24, 2026'"):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert "schedule_button" not in page.clicks


@pytest.mark.parametrize("when,zone,ok", [
    (datetime(2031, 1, 2, 15, 30), "(GMT-0500)", True), (datetime(2031, 1, 2, 15, 30), "(GMT-0400)", False),
    (datetime(2031, 7, 2, 15, 30), "(GMT-0400)", True), (datetime(2031, 7, 2, 15, 30), "(GMT-0500)", False),
    (datetime(2031, 7, 2, 15, 30), "(GMT+0000)", False)])
def test_the_time_zone_note_must_be_the_easterns_offset_on_that_day(paths, when, zone, ok):
    """Why: Studio schedules in the browser's zone; the offset on the requested day proves it is Eastern then."""
    page = _signed_in_studio()
    page.sched["zone"] = zone
    shown = f"{when:%b} {when.day}, {when.year} at 3:30 PM"
    _edit_page_shows(page, schedule=shown)
    spec = _spec(paths, publish_at=when.replace(tzinfo=ZoneInfo("America/New_York")))
    if ok:
        ys.upload_video(spec, launch=_launch_with(page))
        assert "schedule_button" in page.clicks
    else:
        with pytest.raises(StudioError, match="time zone"):
            ys.upload_video(spec, launch=_launch_with(page))
        assert "schedule_button" not in page.clicks


def test_without_a_schedule_button_nothing_final_is_pressed(paths):
    """Why: if the section did not open, the dialog's button is still Publish, which goes public at once."""
    page = _signed_in_studio()
    page.on_click = lambda key: page.present.discard("schedule_button") if key == "schedule_expander" else None
    with pytest.raises(StudioError, match="Schedule button"):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert "final_button" not in page.clicks and "schedule_button" not in page.clicks


def test_the_schedule_button_pattern_matches_only_the_exact_name_schedule():
    """Why: Publish goes live at once. The pattern that picks the final button must never match it, nor a longer name."""
    pat = re.compile(SELECTORS["schedule_button"][1], re.IGNORECASE)
    assert pat.fullmatch("Schedule") and pat.fullmatch("schedule")
    for name in ("Publish", "Save", "Done", "Schedule as public", "Scheduled", "Reschedule", " Schedule"):
        assert not pat.search(name), name


@pytest.mark.parametrize("how", ["two buttons", "no button", "disabled"])
def test_the_schedule_button_is_pressed_only_when_it_is_exactly_one_and_enabled(paths, how):
    page = _signed_in_studio()
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    if how == "two buttons":
        page.counts["schedule_button"] = 2
    elif how == "no button":
        page.on_click = lambda key: page.present.discard("schedule_button") if key == "schedule_expander" else None
    else:
        page.on_click = lambda key: page.enabled.discard("schedule_button") if key == "schedule_expander" else None
    with pytest.raises(StudioError):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert "schedule_button" not in page.clicks and "final_button" not in page.clicks


def test_two_date_buttons_are_refused_not_guessed(paths):
    page = _signed_in_studio()
    page.counts["schedule_date_trigger"] = 2
    with pytest.raises(StudioError, match="not exactly one"):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert "schedule_button" not in page.clicks and page.keys == []


def test_no_key_is_sent_when_the_schedule_input_does_not_have_focus(paths):
    """Why: the keyboard writes wherever focus is; a lost focus must stop the run, not type into another field."""
    page = _signed_in_studio()
    page.focus_lost_after_keys = 0
    with pytest.raises(StudioError, match="does not have focus"):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert page.keys == [] and "schedule_button" not in page.clicks


def test_two_expanders_are_refused_not_guessed(paths):
    page = _signed_in_studio()
    page.counts["schedule_expander"] = 2
    with pytest.raises(StudioError, match="not exactly one"):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert "schedule_expander" not in page.clicks


def test_a_schedule_that_reads_back_at_another_time_is_a_failure(paths):
    """Why: a video that goes public at the wrong hour is the failure this check exists to catch."""
    page = _signed_in_studio()
    _edit_page_shows(page, schedule="Jan 2, 2031 at 4:30 PM")
    spec = _spec(paths, publish_at=datetime(2031, 1, 2, 15, 30, tzinfo=ZoneInfo("America/New_York")))
    with pytest.raises(StudioError, match="scheduled for 'Scheduled for Jan 2, 2031 at 4:30 PM'"):
        ys.upload_video(spec, launch=_launch_with(page))


def test_the_schedule_is_written_in_the_show_zone_by_the_browser_and_the_text_is_english_only(paths):
    """Why: Studio reads the date from text; a locale that prints 'janv.' must not pass as January."""
    assert ys._studio_date(datetime(2031, 1, 2)) == "Jan 2, 2031"
    assert ys._studio_time(datetime(2031, 1, 2, 15, 5)) == "3:05 PM"
    assert ys._studio_time(datetime(2031, 1, 2, 0, 0)) == "12:00 AM"
    assert ys._parse_schedule_text(re.search(ys.SCHEDULE_RE, "Scheduled for Jan 2, 2031 at 3:30 PM")) == \
        datetime(2031, 1, 2, 15, 30)
    assert re.search(ys.SCHEDULE_RE, "Scheduled for 2 janv. 2031 à 15:30") is None


def test_a_missing_element_fails_at_its_step_with_a_screenshot_and_no_id(paths):
    page = _signed_in_studio()
    page.present.discard("title_box")  # the details form never appears
    page.visible.discard("title_box")
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    err = exc.value
    assert err.step == "details-form"
    assert "details-form" in str(err) and str(err.snapshot) in str(err)
    folder = err.snapshot
    assert folder == ys.SNAPSHOT_ROOT / "Episode46"
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700
    png = next(folder.glob("*-details-form.png"))
    txt = next(folder.glob("*-details-form.txt"))
    assert png.read_bytes().startswith(b"\x89PNG")
    assert "step: details-form" in txt.read_text() and "url: https://studio.youtube.com" in txt.read_text()
    assert stat.S_IMODE(os.stat(txt).st_mode) == 0o600
    assert page.uploads  # the file was already sent before this failed: a side effect happened
    assert "AAAAAAAAAAA" not in str(err)


def test_a_snapshot_is_redacted_before_it_is_written(paths):
    page = _signed_in_studio()
    page.present.discard("title_box")
    page.visible.discard("title_box")
    page.body = "error page: POSTIZ_TOKEN=abc123secretvalue visible"
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    text = next(exc.value.snapshot.glob("*-details-form.txt")).read_text()
    assert "abc123secretvalue" not in text and "<redacted>" in text


class _AriaDialogPage(FakePage):
    """A page whose dialog has an accessibility tree and whose DOM has language elements, the way a live one does."""

    def evaluate(self, js: str):
        assert "language" in js
        return ['ytcp-dropdown-trigger role=button label="" text="Title and description language" visible=true '
                'in=div<ytcp-form-language-input<div']


class _AriaNode:
    def __init__(self, tree: str, visible: bool = True) -> None:
        self.tree, self.shown = tree, visible

    def is_visible(self) -> bool:
        return self.shown

    def aria_snapshot(self) -> str:
        return self.tree


def test_a_failure_snapshot_also_holds_the_dialogs_accessibility_tree_and_the_language_elements(paths):
    """Why: live 2026-12-23 the language box matched 0 elements in the wizard and the body text (cut at 20000
    characters, and without the dialog's contents) could not say why. The next failure must show the dialog's tree."""
    page = _signed_in_studio()
    page.__class__ = _AriaDialogPage
    page.present.discard("title_box")
    page.visible.discard("title_box")
    page.dialogs = [FakeDialog("Upload")]

    def with_trees(role, name=None):
        found = FakePage.get_by_role(page, role, name)
        if role == "dialog" and name is None:
            found.nth = lambda i: _AriaNode("- dialog:\n  - heading \"Details\"\n  - button \"Show less\"")
        return found
    page.get_by_role = with_trees
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    aria = next(exc.value.snapshot.glob("*.aria.txt"))
    text = aria.read_text()
    assert stat.S_IMODE(os.stat(aria).st_mode) == 0o600
    assert '- button "Show less"' in text and "dialogs on the page: 1" in text
    assert "Title and description language" in text and "ytcp-form-language-input" in text


def test_a_snapshot_without_aria_support_still_saves_and_names_what_it_could_not_read(paths):
    page = _signed_in_studio()
    page.present.discard("title_box")
    page.visible.discard("title_box")
    page.dialogs = [FakeDialog("Upload")]  # FakeDialogNode has no aria_snapshot, FakePage no evaluate
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    text = next(exc.value.snapshot.glob("*.aria.txt")).read_text()
    assert "no accessibility tree" in text and "language elements not read" in text
    assert next(exc.value.snapshot.glob("*.png")).exists()


def test_a_failing_create_menu_click_stops_the_upload(paths):
    page = _signed_in_studio()
    real_click = FakeLocator.click

    def click(self) -> None:
        if self.key == "upload_menu_item":
            raise RuntimeError("Element not found while scrolling into view")
        real_click(self)
    FakeLocator.click = click
    try:
        with pytest.raises(StudioError):
            ys.upload_video(_spec(paths), launch=_launch_with(page))
    finally:
        FakeLocator.click = real_click
    assert page.uploads == []


def test_a_large_dialog_tree_keeps_the_language_elements_and_an_email_is_redacted(paths):
    """Why: redact() cuts at 4096 characters; the language elements, the reason for the file, come last and an
    account email must not be written in clear."""
    page = _signed_in_studio()
    page.__class__ = _AriaDialogPage
    page.present.discard("title_box")
    page.visible.discard("title_box")
    page.dialogs = [FakeDialog("Upload")]
    big = "- dialog:\n" + "".join(f"  - button \"item {i}\"\n" for i in range(600)) + "  - text: chad@example.com\n"
    assert 8000 < len(big) < ys.MAX_TREE_CHARS
    real = FakePage.get_by_role

    def with_trees(role, name=None):
        found = real(page, role, name)
        if role == "dialog" and name is None:
            found.nth = lambda i: _AriaNode(big)
        return found
    page.get_by_role = with_trees
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    text = next(exc.value.snapshot.glob("*.aria.txt")).read_text()
    assert "ytcp-form-language-input" in text and "chad@example.com" not in text and "<redacted>" in text
    assert "[tree truncated" not in text  # under the cap: nothing is cut


def test_a_tree_over_the_cap_is_cut_and_marked(paths):
    assert "...[tree truncated]" in ys._redacted_part("x\n" * ys.MAX_TREE_CHARS)


def test_a_clip_upload_without_a_language_says_unset_is_intentional(paths, capsys):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, language=None, clip_roots=(paths["video"].parent,)), launch=_launch_with(page))
    err = capsys.readouterr().err
    assert "left as Studio's default" in err and "by hand" not in err




def test_a_field_that_does_not_stick_is_a_failure_not_a_silent_mismatch(paths):
    page = _signed_in_studio()
    page.readback["description_box"] = "Line one."  # Studio dropped the second paragraph
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "description" and "expected" in exc.value.detail


def test_an_older_video_link_elsewhere_on_the_page_is_never_used(paths):
    """Why: an old link that comes first must not become the id of the new upload.

    The fake page refuses any link lookup made outside the upload dialog, so the only link read is the
    dialog's own. The older link is a page-level element and is simply never looked up.
    """
    page = _signed_in_studio()
    page.attrs[("video_link", "href")] = "https://youtu.be/NEWNEWNEWNE"
    _edit_page_shows(page, visibility="Public")
    res = ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert res.video_id == "NEWNEWNEWNE"


def test_a_share_link_without_a_video_id_fails_and_records_nothing(paths):
    page = _signed_in_studio()
    page.attrs[("video_link", "href")] = "https://studio.youtube.com/channel/UC/"
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "read-video-id"


def test_the_not_made_for_kids_answer_must_stick(paths, monkeypatch):
    page = _signed_in_studio()
    original_click = FakeLocator.click

    def click_that_does_not_select(self):
        if self.key == "not_made_for_kids":
            self.page.clicks.append(self.key)  # clicked, but the radio never becomes selected
            return
        original_click(self)
    monkeypatch.setattr(FakeLocator, "click", click_that_does_not_select)
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "audience" and "not made for kids" in exc.value.detail


# ---------------------------------------------------------------------------
# The browser: zone, locale, profile, and the guard
# ---------------------------------------------------------------------------

def test_the_browser_runs_in_the_show_zone_and_locale(paths, monkeypatch, tmp_path):
    """Why: the schedule is typed in the show's zone, so the browser must be in that zone too."""
    import cloakbrowser
    seen: dict = {}
    monkeypatch.setattr(cloakbrowser, "launch_persistent_context",
                        lambda profile, **kw: seen.update(kw, profile=profile) or object())
    REAL_CLOAK_LAUNCH(tmp_path / "p", headless=True)
    assert seen["timezone"] == "America/New_York" and seen["locale"] == "en-US"
    assert seen["humanize"] is True and seen["headless"] is True


def test_the_guard_fires_when_a_test_reaches_the_real_launcher(paths):
    """Why: the guard must not be swallowed by the driver's own error handling (it is a BaseException)."""
    with pytest.raises(BaseException) as exc:
        ys._open_context(headless=True)
    assert type(exc.value).__name__ == "YouTubeBrowserRefused"  # the conftest guard, not a StudioError
    assert not isinstance(exc.value, Exception)


def test_a_launch_failure_is_a_studio_error_with_the_profile_named(paths):
    def busy(profile, *, headless):
        raise RuntimeError("ProcessSingleton: profile locked")
    with pytest.raises(StudioError, match="could not open the browser profile"):
        ys._open_context(headless=True, launch=busy)


# ---------------------------------------------------------------------------
# Login: a human does it; the script only watches
# ---------------------------------------------------------------------------

def test_login_opens_headed_waits_for_the_human_and_never_types_or_reads_cookies(paths, monkeypatch, capsys):
    page = _signed_out_page()  # the signed-out state
    calls: list = []
    ticks = {"n": 0}

    def human_signs_in(seconds):
        ticks["n"] += 1
        if ticks["n"] == 2:  # the human finishes signing in after two polls
            page.url = "https://studio.youtube.com/"
            page.present.add("create_button")
            page.visible.add("create_button")
    monkeypatch.setattr(ys, "_sleep", human_signs_in)
    rc = ys.login(launch=_launch_with(page, calls))
    assert rc == 0
    assert calls == [{"profile": ys.PROFILE_DIR, "headless": False}]
    assert page.fills == [] and page.uploads == [] and page.clicks == []  # nothing typed, nothing clicked
    assert "signed in" in capsys.readouterr().out


def test_login_gives_up_at_the_timeout_and_says_so(paths, capsys):
    page = _signed_out_page()
    rc = ys.login(timeout_s=10, launch=_launch_with(page))
    assert rc == 1
    assert "not signed in before the timeout" in capsys.readouterr().err


def test_login_treats_a_channel_chooser_as_signed_in(paths):
    page = FakePage("https://studio.youtube.com/")
    page.present.add("channel_chooser")
    page.visible.add("channel_chooser")
    assert ys.login(launch=_launch_with(page)) == 0


# ---------------------------------------------------------------------------
# check-login exit codes
# ---------------------------------------------------------------------------

def test_check_login_is_0_when_signed_in_and_headless(paths):
    page = _signed_in_studio()
    calls: list = []
    assert ys.check_login(None, launch=_launch_with(page, calls)) == 0
    assert calls[0]["headless"] is True


def test_check_login_is_75_when_redirected_to_sign_in(paths, capsys):
    page = _signed_out_page()
    assert ys.check_login(None, launch=_launch_with(page)) == 75
    assert "python3 -m scripts.podcast_lib.youtube_studio login" in capsys.readouterr().err


def test_check_login_is_76_when_studio_asks_for_a_channel_and_none_is_set(paths, capsys):
    page = FakePage("https://studio.youtube.com/")
    page.present.add("channel_chooser")
    page.visible.add("channel_chooser")
    assert ys.check_login(None, launch=_launch_with(page)) == 76
    assert "SIB_YOUTUBE_CHANNEL" in capsys.readouterr().err


def test_check_login_opens_the_configured_channel_and_is_76_if_studio_lands_elsewhere(paths):
    cid = "UC" + "a" * 22
    page = _signed_in_studio()
    # Studio ignores the channel URL and opens the account's default channel instead.
    page.on_goto = lambda url: setattr(page, "url", "https://studio.youtube.com/")
    assert ys.check_login(cid, launch=_launch_with(page)) == 76
    assert page.gotos[0] == f"https://studio.youtube.com/channel/{cid}"


def test_check_login_is_0_when_the_configured_channel_is_the_one_open(paths):
    cid = "UC" + "a" * 22
    page = _signed_in_studio()
    page.on_goto = lambda url: setattr(page, "url", url)  # the channel URL is kept
    assert ys.check_login(cid, launch=_launch_with(page)) == 0


def test_check_login_is_1_when_the_profile_cannot_be_opened(paths, capsys):
    def busy(profile, *, headless):
        raise RuntimeError("ProcessSingleton: profile locked")
    assert ys.check_login(None, launch=busy) == 1
    assert "could not open the browser profile" in capsys.readouterr().err


def test_check_login_main_returns_the_exit_code(paths, monkeypatch):
    page = _signed_out_page()
    monkeypatch.setattr(ys, "_launch", _launch_with(page))
    assert ys.main(["check-login"]) == 75


def test_a_stuck_page_is_a_failure_with_a_snapshot_not_a_guess(paths):
    page = FakePage("https://www.youtube.com/somewhere-else")  # not Studio and not a sign-in page
    with pytest.raises(StudioError) as exc:
        ys.StudioPage(page, "check-login").open(None)
    assert exc.value.step == "open-studio" and exc.value.snapshot is not None


# ---------------------------------------------------------------------------
# Time: a typed publish time is America/New_York, whatever the machine's zone is
# ---------------------------------------------------------------------------

def test_a_naive_publish_time_is_eastern_even_when_the_machine_is_not(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        when = ys.parse_publish_at("2026-12-08T07:00")
        assert when == datetime(2026, 12, 8, 7, 0, tzinfo=ZoneInfo("America/New_York"))
        assert when.astimezone(timezone.utc) == datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)  # EST is UTC-5
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()


def test_an_offset_publish_time_is_converted_to_eastern(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        when = ys.parse_publish_at("2026-12-08T12:00+00:00")
        assert when.hour == 7 and str(when.tzinfo) == "America/New_York"
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()


def test_a_publish_time_in_the_past_is_refused_in_eastern_time(paths):
    soon_past = datetime.now(ZoneInfo("America/New_York")) - timedelta(minutes=5)
    with pytest.raises(ys.SpecError, match="in the past"):
        ys.validate(_spec(paths, visibility="public", publish_at=soon_past.replace(second=0, microsecond=0)))


def test_a_publish_time_with_seconds_is_refused(paths):
    future = datetime(2031, 1, 1, 10, 0, 30, tzinfo=ZoneInfo("America/New_York"))
    with pytest.raises(ys.SpecError, match="to the minute"):
        ys.validate(_spec(paths, visibility="public", publish_at=future))


# ---------------------------------------------------------------------------
# Pure helpers and validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url,ready,chooser,expect", [
    ("https://accounts.google.com/ServiceLogin", False, False, "signed_out"),
    ("https://studio.youtube.com/", True, False, "ready"),
    ("https://studio.youtube.com/", False, True, "chooser"),
    ("https://studio.youtube.com/", False, False, "loading"),
    ("https://www.youtube.com/", True, True, "loading"),
    ("about:blank", False, False, "loading"),
])
def test_classify(url, ready, chooser, expect):
    assert ys.classify(url, ready=ready, chooser=chooser) == expect


@pytest.mark.parametrize("link,expect", [
    ("https://youtu.be/AAAAAAAAAAA", "AAAAAAAAAAA"),
    ("https://www.youtube.com/watch?v=BBBBBBBBBBB&feature=share", "BBBBBBBBBBB"),
    ("https://studio.youtube.com/video/CCCCCCCCCCC/edit", "CCCCCCCCCCC"),
    ("https://www.youtube.com/shorts/DDDDDDDDDDD", "DDDDDDDDDDD"),
    ("https://studio.youtube.com/channel/UC" + "a" * 22, None),
    ("", None),
])
def test_video_id_from_link(link, expect):
    assert ys.video_id_from_link(link) == expect


def test_validate_refuses_what_would_fail_later(paths):
    ys.validate(_spec(paths))  # the good case passes
    cases = {
        "title too long": dict(title="x" * 101),
        "empty title": dict(title="  "),
        "description too long": dict(description="x" * 5001),
        "bad visibility": dict(visibility="friends"),
        "schedule not public": dict(visibility="private", publish_at=datetime(2031, 1, 1, 10, tzinfo=ZoneInfo("America/New_York"))),
        "schedule in the past": dict(publish_at=datetime(2001, 1, 1, 10, tzinfo=ZoneInfo("America/New_York"))),
        "bad channel": dict(channel="@softwareinblue"),
    }
    for name, kw in cases.items():
        with pytest.raises(ys.SpecError):
            ys.validate(_spec(paths, **kw))
    big = paths["tmp"] / "big.png"
    with open(big, "wb") as fh:
        fh.write(png_bytes(1080, 1920))
        fh.truncate(50 * 1024 * 1024 + 1)
    with pytest.raises(ys.SpecError, match="50 MB"):
        ys.validate(_spec(paths, thumbnail=big))
    with pytest.raises(ys.SpecError, match="not a file"):
        ys.validate(_spec(paths, video=paths["repo"] / "episodes" / "missing.mp4"))


def test_the_thumbnail_must_be_png_or_jpg(paths):
    gif = paths["tmp"] / "thumb.gif"
    gif.write_bytes(b"g")
    with pytest.raises(ys.SpecError, match=r"\.png or \.jpg"):
        ys.validate(_spec(paths, thumbnail=gif))
    jpg = paths["tmp"] / "thumb.jpg"
    jpg.write_bytes(jpg_bytes(1080, 1920))
    ys.validate(_spec(paths, thumbnail=jpg))


def test_the_video_must_be_an_mp4_under_episodes(paths):
    outside = paths["tmp"] / "Episode46_Final.mp4"
    outside.write_bytes(b"x")
    with pytest.raises(ys.SpecError, match="must be under"):
        ys.validate(_spec(paths, video=outside))
    audio = paths["video"].with_suffix(".m4a")
    audio.write_bytes(b"x")
    with pytest.raises(ys.SpecError, match=r"\.mp4"):
        ys.validate(_spec(paths, video=audio))


def test_a_video_reached_through_a_symlink_is_refused(paths):
    link = paths["repo"] / "episodes" / "Episode46" / "link.mp4"
    link.symlink_to(paths["video"])
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.validate(_spec(paths, video=link))


def test_a_symlinked_thumbnail_is_refused(paths):
    link = paths["tmp"] / "link.png"
    link.symlink_to(paths["thumb"])
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.validate(_spec(paths, thumbnail=link))


def test_a_private_dir_that_is_a_symlink_is_refused(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(OSError, match="symlink"):
        ys._private_dir(link)


def test_snapshots_older_than_14_days_are_deleted_and_recent_ones_kept(tmp_path):
    root = tmp_path / "snapshots"
    old_dir = root / "Episode01"
    old_dir.mkdir(parents=True)
    old = old_dir / "old.txt"
    old.write_text("x")
    new = old_dir / "new.txt"
    new.write_text("y")
    now = time.time()
    os.utime(old, (now - 15 * 86400, now - 15 * 86400))
    os.utime(new, (now - 1 * 86400, now - 1 * 86400))
    assert ys.prune_snapshots(root, now=now) == 1
    assert not old.exists() and new.exists()


def test_channel_is_read_from_the_environment_and_must_be_a_channel_id(monkeypatch):
    monkeypatch.delenv("SIB_YOUTUBE_CHANNEL", raising=False)
    assert ys.channel_from_env() is None
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", "  UC" + "b" * 22 + " ")
    assert ys.channel_from_env() == "UC" + "b" * 22


@pytest.mark.parametrize("value", ["@softwareinblue", "https://youtube.com/channel/UCxxxxxxxxxxxxxxxxxxxxxx", "UC123"])
def test_a_channel_that_is_not_an_id_is_refused_when_read(monkeypatch, value):
    monkeypatch.setenv("SIB_YOUTUBE_CHANNEL", value)
    with pytest.raises(ys.SpecError, match="channel id"):
        ys.channel_from_env()


def test_the_selectors_are_one_lookup_each_by_role_or_a_single_file_input():
    roles = {"button", "menuitem", "textbox", "radio", "combobox", "link", "heading", "img", "dialog", "css",
             "dropdown_trigger", "tab"}  # the language fields: role lookups find two elements each (live 2026-12-23)
    for key, (kind, pattern) in SELECTORS.items():
        assert kind in roles, key
        if kind != "css":
            re.compile(pattern)  # every role pattern is a valid regex
    assert SELECTORS["file_input"][0] == "css"
    assert SELECTORS["video_link"][0] == "link" and SELECTORS["upload_dialog"][0] == "dialog"


def test_an_error_message_is_redacted_before_it_is_printed():
    """S-G: exception text that carries a secret is scrubbed where the error is built, not only in files."""
    err = StudioError("upload", "failed with POSTIZ_TOKEN=abc123secretvalue in the page")
    assert "abc123secretvalue" not in str(err) and "<redacted>" in str(err)


# ---------------------------------------------------------------------------
# --video-root: one extra root for the master video (the real one lives outside the repo)
# ---------------------------------------------------------------------------

@pytest.fixture
def masters(tmp_path, monkeypatch):
    """A folder outside the repo holding a Final video, the way ~/Documents/... holds the real master."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    d = tmp_path / "Business" / "Software_in_Blue" / "Episode46"
    d.mkdir(parents=True)
    video = d / "SIB_E46_Final.mp4"
    video.write_bytes(b"v" * 10)
    return d


@pytest.mark.parametrize("name", ["relative/dir", "Documents", "./masters"])
def test_a_video_root_must_be_an_absolute_path(name):
    """Why: a relative root depends on the working directory, so what is allowed would change with the shell."""
    with pytest.raises(ys.SpecError, match="absolute"):
        ys.check_video_root(name)


def test_a_video_root_must_be_an_existing_directory(tmp_path):
    f = tmp_path / "afile.txt"
    f.write_text("x")
    with pytest.raises(ys.SpecError, match="existing directory"):
        ys.check_video_root(str(tmp_path / "missing"))
    with pytest.raises(ys.SpecError, match="existing directory"):
        ys.check_video_root(str(f))


def test_a_video_root_that_is_a_symlink_is_refused(masters, tmp_path):
    """Why: a symlink root can be re-pointed after the operator approved it."""
    link = tmp_path / "masters-link"
    link.symlink_to(masters)
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.check_video_root(str(link))


def test_a_video_root_owned_by_another_user_is_refused(masters, monkeypatch):
    monkeypatch.setattr(ys, "_current_uid", lambda: os.getuid() + 1)
    with pytest.raises(ys.SpecError, match="owned by"):
        ys.check_video_root(str(masters))


@pytest.mark.parametrize("name", ["/", "/Users", "/tmp", "/private/tmp", "/usr", "/usr/bin"])
def test_system_roots_and_shallow_paths_are_refused(name):
    """Why: a root like / or /Users would let any file under it be uploaded. The list and the three-component
    depth rule both stop these; /usr/bin is shallow but not on the list, so only the depth rule refuses it."""
    with pytest.raises(ys.SpecError):
        ys.check_video_root(name)


def test_the_home_directory_itself_is_refused_but_a_folder_in_it_is_not(masters, tmp_path):
    """Why: the home directory holds everything; a folder under it is an ordinary, narrower root."""
    home = tmp_path / "home"
    with pytest.raises(ys.SpecError, match="home directory"):
        ys.check_video_root(str(home))
    assert ys.check_video_root(str(masters)) == masters.resolve()


def test_a_final_mp4_in_the_video_root_is_accepted(paths, masters):
    ys.validate(_spec(paths, video=masters / "SIB_E46_Final.mp4", video_root=masters))


def test_a_final_mov_in_the_video_root_is_accepted(paths, masters):
    mov = masters / "SIB_E46_final.MOV"
    mov.write_bytes(b"x")
    ys.validate(_spec(paths, video=mov, video_root=masters))


def test_the_video_root_needs_final_in_the_name(paths, masters):
    """Why: the root admits only the master video, the same rule discovery uses for the repo folder."""
    cut = masters / "SIB_E46_cut.mp4"
    cut.write_bytes(b"x")
    with pytest.raises(ys.SpecError, match="Final"):
        ys.validate(_spec(paths, video=cut, video_root=masters))


@pytest.mark.parametrize("suffix", [".m4a", ".webm", ".avi"])
def test_the_video_root_admits_only_mp4_and_mov(paths, masters, suffix):
    f = masters / f"SIB_E46_Final{suffix}"
    f.write_bytes(b"x")
    with pytest.raises(ys.SpecError, match=r"\.mp4 or \.mov"):
        ys.validate(_spec(paths, video=f, video_root=masters))


def test_a_symlinked_video_is_refused_even_inside_the_root(paths, masters):
    """Why: a link can be swapped for other bytes between the approval and the upload."""
    link = masters / "SIB_E46_link_Final.mp4"
    link.symlink_to(masters / "SIB_E46_Final.mp4")
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.validate(_spec(paths, video=link, video_root=masters))


def test_a_symlinked_folder_inside_the_root_cannot_lead_outside_it(paths, masters, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "SIB_E46_Final.mp4").write_bytes(b"x")
    (masters / "sub").symlink_to(elsewhere)
    with pytest.raises(ys.SpecError, match="symlink"):  # F-3: refused at the symlinked component, nothing followed
        ys.validate(_spec(paths, video=masters / "sub" / "SIB_E46_Final.mp4", video_root=masters))


def test_dot_dot_cannot_lead_out_of_the_root(paths, masters):
    other = masters.parent / "Other"
    other.mkdir()
    (other / "SIB_E46_Final.mp4").write_bytes(b"x")
    with pytest.raises(ys.SpecError, match="must be under"):
        ys.validate(_spec(paths, video=masters / ".." / "Other" / "SIB_E46_Final.mp4", video_root=masters))


def test_a_video_outside_the_root_is_refused(paths, masters, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "SIB_E46_Final.mp4").write_bytes(b"x")
    with pytest.raises(ys.SpecError, match="must be under"):
        ys.validate(_spec(paths, video=elsewhere / "SIB_E46_Final.mp4", video_root=masters))


def test_a_folder_named_like_a_video_is_not_a_video(paths, masters):
    (masters / "SIB_E46_Final.mp4").unlink()
    (masters / "SIB_E46_Final.mp4").mkdir()
    with pytest.raises(ys.SpecError, match="not a file"):
        ys.validate(_spec(paths, video=masters / "SIB_E46_Final.mp4", video_root=masters))


def test_the_repo_episodes_folder_stays_allowed_when_a_video_root_is_also_given(paths, masters):
    """Why: --video-root adds a root; it must not take away the repo's episodes/ folder."""
    ys.validate(_spec(paths, video_root=masters))  # the fixture's video is under repo/episodes/


def test_validate_refuses_a_bad_video_root_before_anything_else(paths, masters, tmp_path):
    link = tmp_path / "masters-link"
    link.symlink_to(masters)
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.validate(_spec(paths, video=masters / "SIB_E46_Final.mp4", video_root=link))


def test_the_env_root_is_read_only_when_set(monkeypatch):
    monkeypatch.delenv("SIB_VIDEO_ROOT", raising=False)
    assert ys.video_root_from_env() is None
    monkeypatch.setenv("SIB_VIDEO_ROOT", "  /Users/ctindel/Documents/x  ")
    assert ys.video_root_from_env() == "/Users/ctindel/Documents/x"


def test_a_shallow_folder_is_refused_even_when_the_user_owns_it(monkeypatch):
    """Why: the depth rule must hold on its own. On a normal machine /usr/bin is also refused by the owner rule,
    so this makes the user the owner and checks that depth still refuses it."""
    shallow = Path("/usr/bin")
    assert shallow.is_dir()  # fail loud rather than pass on a missing folder
    monkeypatch.setattr(ys, "_current_uid", lambda: shallow.stat().st_uid)
    with pytest.raises(ys.SpecError, match="too shallow"):
        ys.check_video_root(str(shallow))


# ---- --video-root: a root may not contain the repo, may not sit inside it (except episodes/), and may not be
# writable by group or others. Each rule has its own test and its own mutation check.

def test_a_video_root_that_is_the_repo_root_is_refused(paths):
    """Why: the repo root would make every file in the repo, including unpublished drafts, an upload candidate."""
    with pytest.raises(ys.SpecError, match="contains the repo"):
        ys.check_video_root(str(paths["repo"]))


@pytest.mark.parametrize("which", ["parent", "grandparent"])
def test_a_video_root_that_contains_the_repo_is_refused(paths, which):
    """Why: an ancestor such as ~/src contains the repo, so it is refused like the repo root itself."""
    ancestor = paths["repo"].parent if which == "parent" else paths["repo"].parent.parent
    assert ancestor.is_dir()
    with pytest.raises(ys.SpecError, match="contains the repo"):
        ys.check_video_root(str(ancestor))


def test_a_subfolder_of_the_repo_other_than_episodes_is_refused(paths):
    """Why: inside the repo the only folder that is allowed is episodes/, which needs no option at all."""
    hugo = paths["repo"] / "hugosite"
    hugo.mkdir()
    with pytest.raises(ys.SpecError, match="inside the repo"):
        ys.check_video_root(str(hugo))
    deep = paths["repo"] / "episodes" / "Episode46"
    with pytest.raises(ys.SpecError, match="inside the repo"):
        ys.check_video_root(str(deep))


def test_the_repo_episodes_folder_is_accepted_as_a_root_without_widening_anything(paths):
    """Why: episodes/ is already allowed; naming it as the root must not be refused and must not admit more."""
    ep = paths["repo"] / "episodes"
    assert ys.check_video_root(str(ep)) == ep.resolve()
    ys.validate(_spec(paths, video=paths["video"]))  # and a video there needs no option at all


def test_the_explicit_repo_argument_is_the_one_checked(paths, tmp_path):
    """Why: the engine checks against the repo it was started for, not whatever the module constant says."""
    folder = tmp_path / "folder"
    folder.mkdir()
    with pytest.raises(ys.SpecError, match="contains the repo"):
        ys.check_video_root(str(folder), repo=folder)
    assert ys.check_video_root(str(folder), repo=paths["repo"]) == folder.resolve()


@pytest.mark.parametrize("mode", [0o777, 0o775, 0o757, 0o770])
def test_a_group_or_world_writable_video_root_is_refused(tmp_path, mode):
    """Why: anyone else who can write the folder can swap the master video after it was approved."""
    d = tmp_path / f"masters-{mode:o}"
    d.mkdir()
    d.chmod(mode)
    with pytest.raises(ys.SpecError, match="writable"):
        ys.check_video_root(str(d))


@pytest.mark.parametrize("mode", [0o755, 0o700])
def test_a_video_root_writable_only_by_its_owner_is_accepted(tmp_path, mode):
    d = tmp_path / f"masters-{mode:o}"
    d.mkdir()
    d.chmod(mode)
    assert ys.check_video_root(str(d)) == d.resolve()


# ---- F-1 / F-5: the repo, its folders and home are compared by identity (device and inode), not by strings.
# APFS is case-insensitive and /System/Volumes/Data spells the same folders again (firmlinks). Where the alias
# cannot be built, the test skips with a loud reason.

DATA_VOLUME = Path("/System/Volumes/Data")


def _case_alias(p: Path) -> Path:
    alias = Path(str(p).swapcase())
    if not alias.exists():
        pytest.skip(f"LOUD: this filesystem is case-sensitive, so no case alias of {p} exists; the identity rule "
                    "is then exercised by the firmlink and symlink tests only")
    return alias


def _firmlink(p: Path) -> Path:
    if not DATA_VOLUME.is_dir():
        pytest.skip("LOUD: /System/Volumes/Data does not exist on this machine (not macOS); no firmlink alias "
                    "can be built")
    alias = DATA_VOLUME / str(p).lstrip("/")
    assert alias.is_dir(), f"firmlink spelling {alias} of {p} does not exist; the test cannot prove identity"
    return alias


def test_a_case_alias_of_the_repo_is_refused(paths):
    """Why (F-1): the string 'SOFTWAREINBLUE' differs from 'softwareinblue' but both name the same folder on APFS."""
    with pytest.raises(ys.SpecError, match="contains the repo"):
        ys.check_video_root(str(_case_alias(paths["repo"])))


def test_a_case_alias_of_a_folder_inside_the_repo_is_refused(paths):
    hugo = paths["repo"] / "hugosite"
    hugo.mkdir()
    with pytest.raises(ys.SpecError, match="inside the repo"):
        ys.check_video_root(str(_case_alias(hugo)))


def test_a_case_alias_of_the_episodes_folder_is_accepted_by_identity(paths):
    """Why: the episodes/ exception is the same folder, so it must be recognised by identity too."""
    ep = paths["repo"] / "episodes"
    assert os.path.samefile(ys.check_video_root(str(_case_alias(ep))), ep)


def test_a_case_alias_of_the_home_directory_is_refused(masters):
    home = Path(os.environ["HOME"])
    with pytest.raises(ys.SpecError, match="home directory"):
        ys.check_video_root(str(_case_alias(home)))


def test_a_firmlink_spelling_of_the_repo_is_refused(paths):
    with pytest.raises(ys.SpecError, match="contains the repo"):
        ys.check_video_root(str(_firmlink(paths["repo"])))


def test_a_firmlink_spelling_of_a_folder_inside_the_repo_is_refused(paths):
    hugo = paths["repo"] / "hugosite"
    hugo.mkdir()
    with pytest.raises(ys.SpecError, match="inside the repo"):
        ys.check_video_root(str(_firmlink(hugo)))


def test_a_firmlink_spelling_of_the_home_directory_is_refused(masters):
    """Why: /System/Volumes/Data/Users/<me> is the home directory; the string check of resolved paths missed it."""
    with pytest.raises(ys.SpecError, match="home directory"):
        ys.check_video_root(str(_firmlink(Path(os.environ["HOME"]))))


def test_a_symlink_to_the_repo_parent_cannot_reach_the_repo_as_a_root(paths, tmp_path):
    link = tmp_path / "to-parent"
    link.symlink_to(paths["repo"].parent)
    with pytest.raises(ys.SpecError, match="contains the repo"):
        ys.check_video_root(str(link / paths["repo"].name))


def test_a_symlink_root_that_points_at_the_repo_parent_is_refused_as_a_symlink(paths, tmp_path):
    link = tmp_path / "to-parent"
    link.symlink_to(paths["repo"].parent)
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.check_video_root(str(link))


def test_a_video_root_with_dot_dot_is_refused(masters):
    """Why: the root is compared as spelled; '..' in it would make the spelling and the identity disagree."""
    with pytest.raises(ys.SpecError, match=r"'\.\.'"):
        ys.check_video_root(str(masters / ".." / masters.name))


# ---- F-2 / F-6: the checked, resolved path is what the upload uses, and a swap after the check is refused.

def test_the_driver_is_given_the_resolved_path_not_the_original(paths, monkeypatch):
    """Why (F-2): the original spelling re-resolves at use time; the driver must get the path that was checked."""
    original = paths["repo"] / "episodes" / "Episode46" / ".." / "Episode46" / "Episode46_Final.mp4"
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, video=original), launch=_launch_with(page))
    assert page.uploads == [("file_input", str(paths["video"].resolve()))]
    assert ".." not in page.uploads[0][1]


def test_a_swap_between_validate_and_the_upload_is_refused(paths, monkeypatch):
    """Why (F-6): the file is replaced after validation and before the driver is given the path. Nothing uploads."""
    real_validate = ys.validate

    def validate_then_swap(spec):
        checked = real_validate(spec)
        paths["video"].write_bytes(b"a different file, not the one that was checked")
        return checked
    monkeypatch.setattr(ys, "validate", validate_then_swap)
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    with pytest.raises(StudioError, match="changed after it was checked"):
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_a_video_replaced_by_a_symlink_after_validation_is_refused(paths, monkeypatch, tmp_path):
    real_validate = ys.validate
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"x" * 10)

    def validate_then_link(spec):
        checked = real_validate(spec)
        paths["video"].unlink()
        paths["video"].symlink_to(outside)
        return checked
    monkeypatch.setattr(ys, "validate", validate_then_link)
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    with pytest.raises(StudioError):
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert page.uploads == []


def test_validate_returns_the_resolved_path_and_the_identity_it_checked(paths):
    checked = ys.validate(_spec(paths, video=paths["repo"] / "episodes" / "Episode46" / ".." / "Episode46"
                                / "Episode46_Final.mp4"))
    st = paths["video"].stat()
    assert checked.path == paths["video"].resolve()
    assert (checked.dev, checked.ino, checked.size) == (st.st_dev, st.st_ino, st.st_size)


# ---- F-3: a symlink at ANY component between the root and the video is refused, not only the last one.

def test_a_symlinked_folder_inside_the_root_is_refused_even_though_it_stays_inside(paths, masters):
    real = masters / "in"
    real.mkdir()
    (real / "SIB_E46_Final.mp4").write_bytes(b"x")
    (masters / "lnk2").symlink_to(real)
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.validate(_spec(paths, video=masters / "lnk2" / "SIB_E46_Final.mp4", video_root=masters))


def test_a_symlink_at_a_deeper_component_under_the_root_is_refused(paths, masters):
    deep = masters / "real" / "deep"
    deep.mkdir(parents=True)
    (deep / "SIB_E46_Final.mp4").write_bytes(b"x")
    (masters / "lnk").symlink_to(masters / "real")
    with pytest.raises(ys.SpecError, match="symlink"):
        ys.validate(_spec(paths, video=masters / "lnk" / "deep" / "SIB_E46_Final.mp4", video_root=masters))


# ---- F-4: an escape error names the argument the user gave, not the absolute resolved or episodes paths.

def test_an_escape_error_names_only_the_argument(paths, masters, tmp_path):
    other = masters.parent / "Other"
    other.mkdir()
    (other / "SIB_E46_Final.mp4").write_bytes(b"x")
    with pytest.raises(ys.SpecError, match="must be under") as e:
        ys.validate(_spec(paths, video=masters / ".." / "Other" / "SIB_E46_Final.mp4", video_root=masters))
    assert str(other.resolve()) not in str(e.value)


def test_an_episodes_escape_error_does_not_print_the_episodes_path(paths, tmp_path):
    outside = tmp_path / "Episode46_Final.mp4"
    outside.write_bytes(b"x")
    with pytest.raises(ys.SpecError, match="must be under") as e:
        ys.validate(_spec(paths, video=outside))
    assert str((paths["repo"] / "episodes").resolve()) not in str(e.value)


def test_an_escape_from_a_relative_argument_prints_no_absolute_path(paths, masters, monkeypatch):
    """Why (F-4): with a relative argument, every absolute path in the message was added by the code, not typed by
    the user. The message must name the argument only."""
    other = masters.parent / "Other"
    other.mkdir()
    (other / "SIB_E46_Final.mp4").write_bytes(b"x")
    monkeypatch.chdir(masters)
    with pytest.raises(ys.SpecError, match="must be under") as e:
        ys.validate(_spec(paths, video=Path("../Other/SIB_E46_Final.mp4"), video_root=masters))
    assert str(masters.resolve()) not in str(e.value) and str(paths["repo"]) not in str(e.value)


# ---------------------------------------------------------------------------
# Announcement dialogs over the upload (the Episode 46 live failure, 2026-12-06).
# "You're all set / Got it" sat over the Upload dialog; the file was never accepted and the
# details form never appeared. The driver closes ONLY allowlisted announcements and never
# clicks anything else.
# ---------------------------------------------------------------------------

def _studio_at_upload(*, dialogs=(), accept_on=(1,), form_on_dismiss: bool = False, on_file_set=None) -> FakePage:
    """Signed-in Studio before any file is chosen: the details form is hidden until a selection is accepted."""
    p = _signed_in_studio()
    p.visible.discard("title_box")
    p.dialogs = list(dialogs)
    p.accept_on = set(accept_on)
    p.form_on_dismiss = form_on_dismiss
    if on_file_set is not None:
        p.on_file_set = on_file_set
    _edit_page_shows(p, visibility="Public")
    return p


def _record_sleeps(monkeypatch, paths_clock_tick, on_sleep=None) -> list[float]:
    """Wrap the fake clock's sleep so each slice is recorded; `on_sleep(n)` runs after the n-th slice."""
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        paths_clock_tick(seconds)
        if on_sleep is not None:
            on_sleep(len(sleeps))
    monkeypatch.setattr(ys, "_sleep", sleep)
    return sleeps


def test_an_announcement_over_studio_is_closed_before_the_upload_starts(paths, capsys):
    """Why: the live run stalled behind 'You're all set' before any file was chosen. Closing it is what lets the
    upload begin, and the closing is logged so a run that needed it says so."""
    page = _studio_at_upload(dialogs=[_modal()])
    res = ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert res.video_id == "AAAAAAAAAAA"
    assert page.dialog_clicks == [("You're all set", "Got it")]
    assert page.uploads == [("file_input", str(paths["video"]))]
    assert "[youtube] dismissed-interstitial: You're all set" in capsys.readouterr().err


def test_a_modal_that_appears_after_the_file_is_chosen_is_closed_and_the_form_then_appears_without_a_second_choice(paths):
    """Why: when the modal is what hid the form, closing it is enough; choosing the file again would risk a second upload."""
    page = _studio_at_upload(accept_on=(), form_on_dismiss=True,
                             on_file_set=lambda p, n: p.dialogs.append(_modal()))
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert page.dialog_clicks == [("You're all set", "Got it")]
    assert len(page.uploads) == 1


@pytest.mark.parametrize("buttons", [("Next",), ("Dismiss all",), ("Got it", "Learn more"), ()])
def test_a_dialog_with_any_button_off_the_allowlist_is_never_clicked_and_stops_the_run(paths, buttons):
    """Why: an unknown dialog may be asking something (a publish or a discard); a guess could commit the upload."""
    page = _studio_at_upload(dialogs=[_modal(heading="Heads up", buttons=buttons)])
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    err = exc.value
    assert err.step == "open-studio"
    assert "Heads up" in str(err) and str(err.snapshot) in str(err)
    assert page.dialog_clicks == [] and page.uploads == []


@pytest.mark.parametrize("word", ["Publish", "Schedule", "Save", "Done", "Delete", "Confirm", "Visibility",
                                  "Public", "Private", "Unlisted", "Copyright", "Terms"])
def test_a_dialog_that_mentions_a_forbidden_word_is_never_clicked_even_with_a_close_button(paths, word):
    """Why: a Close on a dialog about publishing or deleting is not an announcement; it must not be pressed."""
    page = _studio_at_upload(dialogs=[FakeDialog("Notice", f"Choose {word} to continue.", buttons=("Close",))])
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "open-studio"
    assert page.dialog_clicks == []


def test_the_upload_dialog_is_never_closed_even_with_an_allowlisted_button(paths):
    """Why: closing the Upload dialog would cancel the upload the driver is in the middle of."""
    page = _studio_at_upload(dialogs=[_upload_dialog()], accept_on=())
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form"  # the form never came; the dialog was left alone
    assert page.dialog_clicks == []


def test_the_upload_dialog_is_exempt_by_its_heading_alone(paths):
    """Why: the heading exemption must hold even when the dialog text has no forbidden word."""
    page = FakePage()
    page.dialogs = [FakeDialog("Upload videos", "Select files", buttons=("Got it",))]
    assert ys.dismiss_interstitials(page, lambda m: None) == 0
    assert page.dialog_clicks == []


def test_at_most_three_dialogs_are_closed_per_check():
    """Why: a loop of announcements must not turn one check into an unbounded run of clicks."""
    page = FakePage()
    page.dialogs = [_modal(heading=f"News {i}") for i in range(5)]
    log: list[str] = []
    assert ys.dismiss_interstitials(page, log.append) == 3
    assert len(page.dialog_clicks) == 3 and len(page.dialogs) == 2
    assert sum(m.startswith("[youtube] dismissed-interstitial: ") for m in log) == 3


def test_a_hidden_dialog_is_ignored_even_when_its_text_would_stop_the_run():
    page = FakePage()
    hidden = FakeDialog("Delete this video?", "This cannot be undone.", buttons=("Next",))
    hidden.visible = False
    page.dialogs = [hidden]
    assert ys.dismiss_interstitials(page, lambda m: None) == 0


def test_an_unknown_dialog_that_appears_while_the_form_is_awaited_stops_the_run_without_a_click(paths, monkeypatch):
    """Why: the unknown dialog can appear at any point in the wait; the wait must not carry on past it."""
    page = _studio_at_upload(accept_on=())
    _record_sleeps(monkeypatch, ys._sleep, on_sleep=lambda n: page.dialogs.append(
        FakeDialog("Confirm your changes", "Save the edits now.", buttons=("Got it",))) if n == 2 else None)
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form" and "Confirm your changes" in str(exc.value)
    assert page.dialog_clicks == []


def test_the_file_is_chosen_again_once_after_a_dialog_is_closed_and_the_form_still_has_not_appeared(paths):
    """Why: the modal may have swallowed the first selection; the second, 10 s later, is the one the form answers."""
    times: list[float] = []

    def on_file_set(p, n):
        times.append(ys._now())
        if n == 1:
            p.dialogs.append(_modal())
    page = _studio_at_upload(accept_on=(2,), on_file_set=on_file_set)
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert len(page.uploads) == 2 and page.uploads[1] == ("file_input", str(paths["video"]))
    assert times == [0.0, 10.0]  # not before the 10 s bound
    assert page.dialog_clicks == [("You're all set", "Got it")]


def test_the_file_is_chosen_at_most_once_more_even_when_more_dialogs_keep_coming(paths):
    """Why: a second upload must never start because a dialog keeps reappearing."""
    page = _studio_at_upload(accept_on=(), on_file_set=lambda p, n: p.dialogs.append(_modal()))
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form"
    assert len(page.uploads) == 2
    assert len(page.dialog_clicks) == 2


def test_the_file_is_not_chosen_again_while_the_upload_is_running(paths):
    """Why: a second selection during a running upload would start a second upload of the same video."""
    page = _studio_at_upload(accept_on=(), on_file_set=lambda p, n: p.dialogs.append(_modal()))
    page.body = "Uploading Episode46_Final.mp4 12%"
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form"
    assert len(page.uploads) == 1


def test_the_file_is_not_chosen_again_when_no_dialog_was_closed(paths):
    """Why: without an interstitial there is no known cause, so the driver waits rather than guessing."""
    page = _studio_at_upload(accept_on=())
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form"
    assert len(page.uploads) == 1


def test_the_details_form_is_polled_in_five_second_slices_and_dialogs_are_checked_between_them(paths, monkeypatch):
    """Why: a modal that appears mid-wait must be closed by the next slice, not after the whole 120 s."""
    page = _studio_at_upload(accept_on=(), form_on_dismiss=True)
    sleeps = _record_sleeps(monkeypatch, ys._sleep,
                            on_sleep=lambda n: page.dialogs.append(_modal()) if n == 2 else None)
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert sleeps[:2] == [5, 5]  # the details-form slices; the rest are the autosave pauses
    assert page.dialog_clicks == [("You're all set", "Got it")]


def test_the_details_form_wait_is_still_120_seconds_in_total(paths, monkeypatch):
    """Why: polling in slices must not lengthen or shorten the wait a stuck upload gets."""
    assert ys.UI_TIMEOUT_S == 120
    page = _studio_at_upload(accept_on=())
    sleeps = _record_sleeps(monkeypatch, ys._sleep)
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form"
    assert sleeps == [5] * 24 and sum(sleeps) == 120


# ---------------------------------------------------------------------------
# The upload wizard (live trial, 2026-12-06 14:39:33, Episode 46). After the first file selection was accepted,
# the dialog was titled with the FILE NAME, not "Upload videos". The old classifier raised UnknownDialog on it,
# which aborted the run mid-transfer. The wizard is recognised by its contents, is never clicked, never raises,
# and a file is never chosen again while any wizard indicator is present.
# ---------------------------------------------------------------------------

# Dialog text copied from the snapshot 20261206T143933-details-form.txt (lines 109-146); the heading is line 108.
LIVE_WIZARD_HEADING = "SIB E46 Final"
LIVE_WIZARD_BODY = """Saving...
Details
Video elements
Checks
Visibility
Details
Reuse details
Title (required)
SIB E46 Final
A/B Testing
13/100
Description
Thumbnail
Set a thumbnail that stands out and draws viewers' attention. Learn more
Upload file
Select from video
A/B Testing
Playlists
Add your video to one or more playlists to organize your content for viewers. Learn more
Select
Audience
This video is set to not made for kids
Set by you
Age restriction
Show more
Paid promotion, collaboration, and more
Uploading video...
Video link
https://youtu.be/JlMeidrCi0s
Filename
SIB_E46_Final.mp4
Uploading 3% ... 4 minutes left
Next"""
# The dialog's buttons and textboxes are read from the snapshot's roles as far as the text shows them; the
# exact button list is an assumption (the snapshot is text, not a DOM dump).
LIVE_WIZARD_BUTTONS = ("Reuse details", "Upload file", "Select from video", "A/B Testing", "Select", "Next")
LIVE_WIZARD_LINK = "https://youtu.be/JlMeidrCi0s"
# What the page shows earliest after the first selection: the badge and the stepper, before any progress text.
EARLY_WIZARD_BODY = "SIB E46 Final\nSaving...\nDetails\nVideo elements\nChecks\nVisibility\nTitle (required)"
WARNING = ("an upload may be in progress or half-created in Studio (video link {link}); "
           "check Studio drafts before retrying")


def _live_wizard() -> FakeDialog:
    return FakeDialog(LIVE_WIZARD_HEADING, LIVE_WIZARD_BODY, buttons=LIVE_WIZARD_BUTTONS,
                      textboxes=("Title (required)", "Description"))


def test_the_live_wizard_is_never_dismissed_and_never_raises():
    """Why: the live run aborted on this dialog, mid-transfer. Recognised by its contents, it is left alone."""
    page = FakePage()
    page.dialogs = [_live_wizard()]
    assert ys.dismiss_interstitials(page, lambda m: None) == 0
    assert page.dialog_clicks == []


@pytest.mark.parametrize("body, textboxes, buttons", [
    ("Upload complete", (), ("Got it",)),
    ("Checks complete", (), ("Got it",)),
    ("Processing your video", (), ("Got it",)),
    ("Uploading video...", (), ("Got it",)),
    ("Video elements\nChecks", (), ("Got it",)),
    ("Hello", ("Title (required)",), ("Got it",)),
    ("Select from video", (), ("Next",)),
    ("Upload file", (), ("Next",)),
], ids=["upload-complete", "checks-complete", "processing", "uploading", "stepper", "title-textbox",
        "next-with-select-from-video", "next-with-upload-file"])
def test_each_wizard_indicator_marks_a_dialog_as_the_upload_and_it_is_left_alone(body, textboxes, buttons):
    page = FakePage()
    page.dialogs = [FakeDialog("Notice", body, buttons=buttons, textboxes=textboxes)]
    assert ys.dismiss_interstitials(page, lambda m: None) == 0
    assert page.dialog_clicks == []


def test_one_stepper_word_alone_is_not_the_wizard_so_an_unknown_dialog_still_stops_the_run():
    """Why: a single word such as 'Checks' in an unrelated dialog must not hide it from the guard."""
    page = FakePage()
    page.dialogs = [FakeDialog("Notice", "Visibility settings changed.", buttons=("Close",))]
    with pytest.raises(ys.UnknownDialog):
        ys.dismiss_interstitials(page, lambda m: None)
    assert page.dialog_clicks == []


def test_the_file_is_not_chosen_again_once_the_wizard_is_up(paths, monkeypatch):
    """Why: the wizard arrives 10 s after the first selection. A second selection then starts a second upload."""
    page = _studio_at_upload(accept_on=(), on_file_set=lambda p, n: p.dialogs.append(_modal()) if n == 1 else None)

    def on_sleep(n: int) -> None:
        if n == 2:  # t = 10 s: the modal was closed at t = 0; the wizard has arrived with only its badge and stepper
            page.dialogs.append(_live_wizard())
            page.body = EARLY_WIZARD_BODY
        if n == 3:  # the progress text and the form arrive later
            page.body = LIVE_WIZARD_BODY
            page.visible.add("title_box")
        if n == 4:  # the autosave of the typed text finishes
            page.body = LIVE_WIZARD_BODY.replace("Saving...", "Saved as private")
    _record_sleeps(monkeypatch, ys._sleep, on_sleep=on_sleep)
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert len(page.uploads) == 1
    assert page.dialog_clicks == [("You're all set", "Got it")]


@pytest.mark.parametrize("body, link_text", [(EARLY_WIZARD_BODY, "not visible"),
                                             (LIVE_WIZARD_BODY, LIVE_WIZARD_LINK)],
                         ids=["early-badge-and-stepper", "live-link"])
def test_a_wizard_that_never_shows_its_form_fails_loud_with_the_video_link_and_no_second_selection(paths, body, link_text):
    """Why: an upload may already be running. The failure must say so and name the link, so no one retries blind."""
    page = _studio_at_upload(accept_on=(), on_file_set=lambda p, n: (p.dialogs.append(_live_wizard()),
                                                                    setattr(p, "body", body)) if n == 1 else None)
    if link_text == "not visible":  # the dialog's Video link control is not on the page yet
        page.visible.discard("video_link")
    else:  # it is: the warning names the id in that control (not text found elsewhere on the page)
        page.attrs[("video_link", "href")] = link_text
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form"
    assert WARNING.format(link=link_text) in str(exc.value)
    assert len(page.uploads) == 1


def test_a_failure_before_any_upload_says_nothing_about_a_half_created_video(paths):
    page = _studio_at_upload(dialogs=[FakeDialog("Are you sure?", "Your draft will be lost.", buttons=("Next",))])
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert "half-created" not in str(exc.value)


def test_an_interrupt_during_the_upload_prints_the_warning_before_the_browser_closes(paths, monkeypatch, capsys):
    """Why: Ctrl-C closes the browser and cuts the transfer. The operator must be told before that happens."""
    page = _studio_at_upload(accept_on=(), on_file_set=lambda p, n: (p.dialogs.append(_live_wizard()),
                                                                    setattr(p, "body", LIVE_WIZARD_BODY)) if n == 1 else None)
    page.attrs[("video_link", "href")] = LIVE_WIZARD_LINK

    def on_sleep(n: int) -> None:
        if n == 3:
            raise KeyboardInterrupt
    _record_sleeps(monkeypatch, ys._sleep, on_sleep=on_sleep)
    with pytest.raises(KeyboardInterrupt):
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert WARNING.format(link=LIVE_WIZARD_LINK) in capsys.readouterr().err


# ---------------------------------------------------------------------------
# --headed: a visible browser window for the owner to watch. It changes the LAUNCH MODE only.
# ---------------------------------------------------------------------------

HEADED_LOG = "[youtube] headed mode: the browser window is visible; do not click in it while the upload runs"


def _recording_launch(page: FakePage, calls: list):
    """Like _launch_with, but also keeps the FakeContext so a test can see when it is closed."""
    contexts: list[FakeContext] = []

    def launch(profile, *, headless):
        calls.append({"headless": headless})
        ctx = FakeContext(page)
        contexts.append(ctx)
        return ctx
    launch.contexts = contexts  # type: ignore[attr-defined]
    return launch


def test_the_upload_is_headless_by_default(paths):
    """Why: the unattended engine and every existing run stay headless; --headed is opt-in only."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    calls: list = []
    ys.upload_video(_spec(paths), launch=_recording_launch(page, calls))
    assert calls == [{"headless": True}]


def test_headed_opens_the_visible_window_and_clicks_exactly_what_headless_clicks(paths):
    """Why: the owner watches the same upload. A different click sequence would mean a different upload."""
    results = []
    for headed in (False, True):
        page = _signed_in_studio()
        _edit_page_shows(page, visibility="Public")
        calls: list = []
        ys.upload_video(_spec(paths), launch=_recording_launch(page, calls), headed=headed)
        results.append((calls, page.clicks, page.fills, page.uploads, page.gotos))
    (hl_calls, *hl_actions), (hd_calls, *hd_actions) = results
    assert hl_calls == [{"headless": True}] and hd_calls == [{"headless": False}]
    assert hl_actions == hd_actions


def test_headed_prints_the_loud_line_before_the_window_is_used(paths, capsys):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_recording_launch(page, []), headed=True)
    assert HEADED_LOG in capsys.readouterr().err  # on stderr, where an operator looks; printed before the browser opens


def test_headless_prints_no_headed_line(paths, capsys):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_recording_launch(page, []))
    assert "headed mode" not in capsys.readouterr().err


def test_a_headed_window_stays_open_until_the_upload_returns(paths, monkeypatch):
    """Why: the owner is watching. Closing the window early would cut a transfer that is still running."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    launch = _recording_launch(page, [])
    seen_open: list[bool] = []
    real_upload = ys.StudioPage.upload

    def watched(self, spec, checked):
        seen_open.append(not launch.contexts[0].closed)  # the window is still open when the upload starts
        result = real_upload(self, spec, checked)
        seen_open.append(not launch.contexts[0].closed)  # and still open when the upload returns
        return result
    monkeypatch.setattr(ys.StudioPage, "upload", watched)
    ys.upload_video(_spec(paths), launch=launch, headed=True)
    assert seen_open == [True, True]
    assert launch.contexts[0].closed  # closed once, after the upload returned


@pytest.mark.parametrize("option, env, expected", [
    (False, None, False),
    (False, "", False),
    (False, "0", False),
    (False, "1", True),
    (False, "true", False),  # only "1" turns the window on: nothing guessed
    (True, None, True),
    (True, "0", True),  # the option wins over the environment
    (True, "1", True),
])
def test_resolve_headed_option_wins_and_only_1_in_the_environment_turns_the_window_on(option, env, expected):
    environ = {} if env is None else {ys.HEADED_ENV: env}
    assert ys.resolve_headed(option, environ) is expected


def test_the_environment_switch_has_the_name_the_docs_and_the_engine_scrub_use():
    assert ys.HEADED_ENV == "SIB_YOUTUBE_HEADED"
    from scripts.podcast_lib import secrets_env
    assert ys.HEADED_ENV in secrets_env.NOT_INHERITED
# PR 14 round 1 (F-2, F-3, F-4, F-5, F-6, F-7, F-8, F-9) and the live description read-back failure.
# A dialog is closed only if it is a STRICT announcement; the upload itself is never closed and never an error.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("heading, body, outcome", [
    ("Uploading", "", "skip"),  # wizard cue: never closed
    ("Upload complete", "Your video is ready.", "skip"),
    ("Processing", "", "skip"),
    ("Discard upload?", "Your video will not be saved.", "raise"),
    ("Checks", "All checks passed.", "raise"),
    ("Video published", "", "raise"),
    ("Notice", "Your changes were saved.", "raise"),
    ("Notice", "Cancel and discard the draft.", "raise"),
    ("Notice", "Pub\u200blic video", "raise"),  # a zero-width space does not hide 'Public'
    ("Notice", "PUBLISHED", "raise"),
    ("Episode46_Final.mp4", "Please wait.", "raise"),  # a file-named heading is never an announcement
], ids=["uploading", "upload-complete", "processing", "discard-upload", "checks", "video-published", "saved",
        "cancel-discard", "zero-width-public", "published-caps", "file-named"])
def test_a_dialog_that_is_not_a_strict_announcement_is_never_clicked(heading, body, outcome):
    """Why (F-2, F-4): a Close on an upload, progress, discard or publish dialog cancels the upload."""
    page = FakePage()
    page.dialogs = [FakeDialog(heading, body, buttons=("Close",))]
    if outcome == "skip":
        assert ys.dismiss_interstitials(page, lambda m: None) == 0
    else:
        with pytest.raises(ys.UnknownDialog):
            ys.dismiss_interstitials(page, lambda m: None)
    assert page.dialog_clicks == []


@pytest.mark.parametrize("buttons", [("Got it", "Dismiss", "Close", "Not now")], ids=["four-buttons"])
def test_an_announcement_has_at_most_three_buttons(buttons):
    page = FakePage()
    page.dialogs = [FakeDialog("You're all set", "Thanks.", buttons=buttons)]
    with pytest.raises(ys.UnknownDialog):
        ys.dismiss_interstitials(page, lambda m: None)
    assert page.dialog_clicks == []


@pytest.mark.parametrize("buttons", [("  Got it ",), ("Got\u00a0it",), ("Got it!",), ("GOT IT",)],
                         ids=["padded", "nbsp", "trailing-punctuation", "caps"])
def test_button_names_are_normalised_before_the_allowlist_check(buttons):
    """Why (F-4, F-5): padded, nbsp, punctuated and cased labels are the same announcement button."""
    page = FakePage()
    page.dialogs = [FakeDialog("You're all set", "Try refreshing the page.", buttons=buttons)]
    assert ys.dismiss_interstitials(page, lambda m: None) == 1
    assert len(page.dialog_clicks) == 1


def test_the_first_allowlisted_button_is_the_one_clicked():
    page = FakePage()
    page.dialogs = [FakeDialog("You're all set", "Try refreshing the page.", buttons=("Dismiss", "Close"))]
    ys.dismiss_interstitials(page, lambda m: None)
    assert page.dialog_clicks == [("You're all set", "Dismiss")]


def test_an_alertdialog_is_closed_only_under_the_same_strict_rule():
    """Why (F-6, F-9): an alertdialog is no safer than a dialog; it is closed only when it is an announcement."""
    page = FakePage()
    page.dialogs = [FakeDialog("You're all set", "Try refreshing the page.", buttons=("Got it",), role="alertdialog")]
    assert ys.dismiss_interstitials(page, lambda m: None) == 1


def test_an_alertdialog_that_is_not_an_announcement_raises_and_is_not_clicked():
    page = FakePage()
    page.dialogs = [FakeDialog("Discard upload?", "Your video will not be saved.", buttons=("Close",), role="alertdialog")]
    with pytest.raises(ys.UnknownDialog):
        ys.dismiss_interstitials(page, lambda m: None)
    assert page.dialog_clicks == []


def test_a_dialog_that_appears_after_the_create_menu_is_closed_before_the_file_is_chosen(paths):
    """Why (F-5): the Create menu can bring up an announcement. It must be gone before the file goes in."""
    seen_at_selection: list[int] = []
    page = _studio_at_upload(accept_on=(1,), on_file_set=lambda p, n: seen_at_selection.append(len(p.dialogs)))
    page.on_click = lambda key: page.dialogs.append(_modal()) if key == "upload_menu_item" else None
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert seen_at_selection == [0]
    assert page.dialog_clicks == [("You're all set", "Got it")]


def test_a_wizard_that_appears_once_the_form_is_up_does_not_abort_the_upload(paths):
    """Why (F-7, F-8): the wizard is titled with the file name and shows Next, Close and Visibility text.
    Once the details form is up, a dialog cannot be allowed to stop the run."""
    wizard = FakeDialog("Episode46_Final.mp4", "Visibility\nPublic\nTerms of Service",
                        buttons=("Next", "Close", "Save"))
    page = _studio_at_upload(accept_on=(1,), on_file_set=lambda p, n: p.dialogs.append(wizard))
    _edit_page_shows(page, visibility="Public")
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert page.dialog_clicks == []


def test_a_wizard_with_no_progress_words_still_blocks_a_second_selection(paths, monkeypatch):
    """Why (F-3): the second-upload guard is structural. This wizard has no 'Uploading' anywhere on the page."""
    wizard = FakeDialog("Episode46_Final.mp4", "Checks\nVideo elements", buttons=("Next", "Close"))
    page = _studio_at_upload(accept_on=(), on_file_set=lambda p, n: (p.dialogs.append(_modal()),
                                                                    p.dialogs.append(wizard)) if n == 1 else None)
    page.body = "YouTube Studio"
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "details-form" and len(page.uploads) == 1


@pytest.mark.parametrize("setup", ["title", "dialog-percent", "body-progress"])
def test_each_structural_cue_counts_as_a_started_upload(paths, setup):
    """Why (F-5): each half of the guard must matter; a guard that depends on one cue is one cue away from a duplicate."""
    page = _studio_at_upload(accept_on=())
    if setup == "title":
        page.visible.add("title_box")
    elif setup == "dialog-percent":
        page.dialogs = [FakeDialog("Episode46_Final.mp4", "Working 3%", buttons=("Close",))]
    else:
        page.body = "Uploading 3% ... 4 minutes left"
    studio = ys.StudioPage(page, "t")
    assert studio._wizard_present() is True


def test_no_cue_means_no_started_upload(paths):
    page = _studio_at_upload(accept_on=())
    assert ys.StudioPage(page, "t")._wizard_present() is False


def test_the_title_lookup_is_case_insensitive():
    """Why (F-5): the selectors are matched case-insensitively; a case-sensitive lookup misses 'Title (required)'."""
    import re as _re

    class Recorder:
        flags = None

        def get_by_role(self, role, name):
            self.flags = name.flags
            return self
        first = property(lambda self: self)

    rec = Recorder()
    ys._loc(rec, "title_box")
    assert rec.flags & _re.IGNORECASE


def test_the_details_form_wait_ends_at_exactly_120_seconds_of_the_fake_clock(paths, monkeypatch):
    """Why (F-5): the total stays 120 s, not merely 'the slices add up to 120'."""
    page = _studio_at_upload(accept_on=())
    _record_sleeps(monkeypatch, ys._sleep)
    with pytest.raises(StudioError):
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert ys._now() == 120


# ---- the live read-back failure: whitespace and invisible characters are not a difference -----------------

MULTI = "Line one.\n\nLine two with a trailing space.  \n\nLine three."


@pytest.mark.parametrize("read_back", [
    "Line one.\r\n\r\nLine two with a trailing space.\r\n\r\nLine three.",
    "Line one.\n\u00a0\nLine two with a trailing space.\u00a0\n\nLine three.",
    "Line one.\u200b\n\nLine two with a trailing space.\n\nLine three.",
    "Line one.\n\nLine two with a trailing space.\n\nLine three.   ",
], ids=["crlf", "nbsp-lines", "zero-width", "trailing-spaces"])
def test_a_description_that_reads_back_with_only_whitespace_or_invisible_differences_is_accepted(paths, read_back):
    """Why: the live run failed on a description Studio had filled correctly. Only real text differences count."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.readback["description_box"] = read_back
    spec = _spec(paths, description=MULTI)
    assert ys.upload_video(spec, launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def test_a_genuinely_different_description_still_fails_and_names_the_first_difference(paths):
    page = _signed_in_studio()
    page.readback["description_box"] = MULTI.replace("Line two", "Line 2")
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths, description=MULTI), launch=_launch_with(page))
    assert exc.value.step == "description"
    assert "at character" in exc.value.detail and "expected" in exc.value.detail and "read" in exc.value.detail
    assert len(exc.value.detail.split("; an upload may")[0]) < 300  # context from each side, not the whole text twice


def test_a_title_that_differs_only_by_whitespace_is_accepted(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", title="Episode 46 |\u00a0Jenny  White")
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


@pytest.mark.parametrize("word", ["Discard", "Cancel", "Remove", "Leave", "Delete", "Replace", "Abort", "Save",
                                  "Publish", "Schedule", "Terms", "Copyright", "Confirm", "Done", "Visibility"])
def test_each_blocking_word_alone_stops_an_otherwise_announcement_dialog(word):
    """Why (F-4): each word is a reason to stop, not only the upload words. Tested alone, so no other word can mask it."""
    page = FakePage()
    page.dialogs = [FakeDialog("Notice", f"Choose {word.lower()} to continue.", buttons=("Close",))]
    with pytest.raises(ys.UnknownDialog):
        ys.dismiss_interstitials(page, lambda m: None)
    assert page.dialog_clicks == []


# ---------------------------------------------------------------------------
# --resume-video-id: finish an EXISTING Studio draft. No file is chosen, nothing is uploaded, and a published
# (Public, Unlisted or Scheduled) video is never touched.
# ---------------------------------------------------------------------------

RESUME_ID = "AAAAAAAAAAA"
RESUME_CHANNEL = "UC" + "d" * 22
RESUME_CLICKS = {"edit_save", "thumbnail_button", "not_made_for_kids", "visibility_private", "visibility_unlisted",
                 "visibility_public", "visibility_schedule", "visibility_done", "show_more", "language_box",
                 "language_option"}
RESUME_PRESENT = {"title_box", "description_box", "thumbnail_button", "not_made_for_kids",
                  "visibility_private", "visibility_unlisted", "visibility_public", "visibility_schedule",
                  "schedule_date", "schedule_time", "edit_save", "show_more", "language_box"}


def _resume_spec(paths, **kw) -> ys.ResumeSpec:
    base = dict(video_id=RESUME_ID, episode=46, thumbnail=paths["thumb"], title="Episode 46 | Jenny White",
                description="Line one.\n\nLine two.", visibility="private", publish_at=None, channel=RESUME_CHANNEL)
    base.update(kw)
    return ys.ResumeSpec(**base)


def _draft_row(video_id: str = RESUME_ID, status: str = "Draft") -> FakeRow:
    """A Content-list row for an existing draft: an anchor to its edit page and a status cell."""
    return FakeRow(hrefs=[f"/video/{video_id}/edit"], cells=["Episode 46 | Jenny White", status])


def _draft_page(*, list_channel=RESUME_CHANNEL, rows=None, edit_path=None, first_body=EDIT_BODY.format(vis="Private"),
                after_save_body=None) -> FakePage:
    """An existing draft's pages: the channel dashboard (open() reads it first), the Content list, and the edit page.
    The list's rows are `rows` (default: one Draft row for RESUME_ID). The first edit load shows `first_body`;
    loads after Save show `after_save_body`."""
    p = FakePage()
    p.present |= RESUME_PRESENT | {"create_button"}
    p.visible |= {"title_box", "description_box", "create_button", "show_more"}
    p.enabled |= {"edit_save"}
    p.rows = list(rows) if rows is not None else [_draft_row()]
    edit_loads = {"n": 0}

    def on_goto(url: str) -> None:
        path = urlsplit(url).path
        if path.endswith("/videos/upload"):  # the Content list
            p.url = (f"{ys.STUDIO_URL}/channel/{list_channel}/videos/upload" if list_channel
                     else f"{ys.STUDIO_URL}/")
            return
        if path.endswith("/edit"):  # the edit page
            edit_loads["n"] += 1
            p.url = f"{ys.STUDIO_URL}{edit_path or f'/video/{RESUME_ID}/edit'}"
            p.body = first_body if edit_loads["n"] == 1 or after_save_body is None else after_save_body
            return
        p.url = f"{ys.STUDIO_URL}/channel/{RESUME_CHANNEL}"  # the dashboard
    p.on_goto = on_goto
    return p


def test_a_resume_id_is_checked_before_any_browser_or_url_is_built(paths):
    """Why: the URL is built from the id, so only a real 11-character id may reach it."""
    for bad in ["short", "x" * 12, "../../evil1", "abc def ghi", "", "AAAAAAAAAA/"]:
        with pytest.raises(ys.SpecError):
            ys.resume_draft(_resume_spec(paths, video_id=bad), launch=_no_launch)


def _no_launch(profile, *, headless):
    raise AssertionError("the browser must not be launched for this refusal")


def test_resume_opens_only_the_edit_page_and_never_touches_the_file_input(paths):
    """Why: the whole point is that the video is not uploaded again (6 GB on a slow link)."""
    page = _draft_page()
    ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert f"https://studio.youtube.com/video/{RESUME_ID}/edit" in page.gotos
    assert page.uploads == [] and page.thumb_uploads == [str(paths["thumb"])]
    assert "create_button" not in page.clicks and "upload_menu_item" not in page.clicks


def test_resume_fills_the_fields_sets_the_thumbnail_answers_audience_and_saves_only(paths):
    page = _draft_page()
    ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert ("title_box", "Episode 46 | Jenny White") in page.fills
    assert ("description_box", "Line one.\n\nLine two.") in page.fills
    assert "not_made_for_kids" in page.checked and "visibility_private" in page.checked
    assert "edit_save" in page.clicks
    assert set(page.clicks) <= RESUME_CLICKS  # never Delete, Discard, Publish, Done of the wizard, or anything else


def test_resume_refuses_a_page_on_another_channel(paths):
    """Why: the URL must name the channel the operator configured, or the edit could be on the wrong channel."""
    page = _draft_page(list_channel="UC" + "e" * 22)
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and "channel" in exc.value.detail and page.fills == []


def test_resume_scheduled_sets_the_date_and_time_and_checks_the_schedule_after_save(paths):
    page = _draft_page(after_save_body="Visibility\nScheduled\n")  # live: the sidebar names no date or time
    page.present.add("next_page")
    loaded = page.on_goto

    def scheduled_list(url: str) -> None:  # after Save the Content list row reads Scheduled with the date
        loaded(url)
        if url.endswith("/videos/short"):
            page.url = f"{ys.STUDIO_URL}/channel/{RESUME_CHANNEL}/videos/short"
            page.rows = [FakeRow(hrefs=["/video/OTHEROTHER1/edit"], cells=["Another short", "Public"])]
        elif url.endswith("/videos/upload") and len(page.gotos) > 3:
            page.rows = [FakeRow(hrefs=[f"/video/{RESUME_ID}/edit"],
                                 cells=["Episode 46 | Jenny White", "\u2014", "Scheduled", "Jan 2, 2031"])]
    page.on_goto = scheduled_list
    spec = _resume_spec(paths, visibility="public",
                        publish_at=datetime(2031, 1, 2, 15, 30, tzinfo=ZoneInfo("America/New_York")))
    assert ys.resume_draft(spec, launch=_launch_with(page)) == RESUME_ID
    assert ("schedule_date", "Jan 2, 2031") in page.fills and ("schedule_time", "3:30 PM") in page.fills
    assert "visibility_schedule" in page.checked


def test_resume_prints_one_ok_or_fail_line_per_field_after_the_fresh_load(paths, capsys):
    page = _draft_page()
    ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    out = capsys.readouterr().out
    for field in ("title", "description", "thumbnail", "visibility"):
        assert f"OK {field}" in out


def test_a_readback_mismatch_is_a_fail_line_and_a_studio_error_at_resume_readback(paths, capsys):
    page = _draft_page()
    loaded = page.on_goto

    def fresh_load_differs(url: str) -> None:  # only the reload after Save shows the wrong title
        loaded(url)
        if len(page.gotos) >= 4:  # dashboard, Content list, edit page, then the fresh load after Save
            page.readback["title_box"] = "Something else"
    page.on_goto = fresh_load_differs
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "resume-readback" and "title differs" in exc.value.detail
    assert "FAIL title" in capsys.readouterr().out


def test_resume_refuses_a_thumbnail_the_upload_path_would_refuse(paths, tmp_path):
    big = tmp_path / "big.png"
    big.write_bytes(b"x" * (ys.THUMBNAIL_MAX_BYTES + 1))
    with pytest.raises(ys.SpecError):
        ys.validate_resume(_resume_spec(paths, thumbnail=big))


def test_validate_resume_needs_the_channel_to_be_configured(paths):
    with pytest.raises(ys.SpecError, match="SIB_YOUTUBE_CHANNEL"):
        ys.validate_resume(_resume_spec(paths, channel=None))


def test_the_fixed_click_list_is_what_the_driver_uses(paths):
    """Why: a stray click is the risk. The list is the contract the owner reads and the tests hold to."""
    assert {"create_button", "upload_menu_item", "final_button", "video_link"}.isdisjoint(RESUME_CLICKS)
    assert ys.RESUME_FIXED_CLICKS == frozenset(RESUME_CLICKS)


# ---- PR 15 round 1: strict draft state, exact channel, verify-before-click, unique buttons (F-1..F-9, F-13) ----

def test_no_dialog_is_clicked_before_the_channel_is_verified(paths):
    """Why (F-7): a wrong-channel page is refused before any announcement is clicked."""
    page = _draft_page(list_channel="UC" + "e" * 22)
    page.dialogs = [_modal()]
    with pytest.raises(StudioError):
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert page.dialog_clicks == [] and page.clicks == [] and page.fills == []


def test_resume_goes_through_the_same_signed_out_handling_as_upload(paths):
    """Why (F-13): a signed-out profile must give the standard NotSignedIn, not a generic timeout."""
    page = _draft_page()
    page.on_goto = lambda url: setattr(page, "url", "https://accounts.google.com/signin")
    with pytest.raises(ys.NotSignedIn):
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))


def test_resume_goes_through_the_same_channel_chooser_handling_as_upload(paths):
    page = _draft_page()
    page.present.add("channel_chooser")
    page.visible.add("channel_chooser")
    edit_load = page.on_goto

    def on_goto(url: str) -> None:
        if "/edit" not in url:  # a dashboard that asks which channel to use
            page.url = f"{ys.STUDIO_URL}/"
        else:
            edit_load(url)
    page.on_goto = on_goto
    with pytest.raises(ys.ChannelChoice):
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))


def test_a_second_save_button_stops_the_run_before_any_click(paths):
    """Why (F-6, F-9): Save must be exactly one element. A duplicate name is never guessed at."""
    page = _draft_page()
    page.counts["edit_save"] = 2
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "resume-save" and "edit_save" not in page.clicks


def test_the_visibility_editor_done_is_clicked_inside_the_editor_when_there_is_exactly_one(paths):
    page = _draft_page(after_save_body=EDIT_BODY.format(vis="Private"))
    page.on_click = lambda key: page.dialogs.append(
        FakeDialog("Visibility", "Private\nPublic", buttons=("Done",))) if key == "visibility_private" else None
    ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert ("Visibility", "Done") in page.dialog_clicks


def test_two_done_buttons_in_the_visibility_editor_stop_the_run(paths):
    page = _draft_page()
    page.on_click = lambda key: page.dialogs.append(
        FakeDialog("Visibility", "Private", buttons=("Done", "Done"))) if key == "visibility_private" else None
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert "Done" in exc.value.detail and page.dialog_clicks == []


@pytest.mark.parametrize("button", ["OK", "Save", "Okay", "Continue", "Yes"])
def test_only_the_exact_allowlisted_names_close_an_announcement(button):
    """Why (F-5): the allowlist is exact. Adding a word here would close dialogs nobody reviewed."""
    page = FakePage()
    page.dialogs = [FakeDialog("You're all set", "Try refreshing the page.", buttons=(button,))]
    with pytest.raises(ys.UnknownDialog):
        ys.dismiss_interstitials(page, lambda m: None)
    assert page.dialog_clicks == []


@pytest.mark.parametrize("text, matches", [("Save", True), ("save", True), ("Publish", False),
                                           ("Save and publish", False), ("Saved", False), ("Done", False)])
def test_the_edit_save_selector_matches_only_the_word_save(text, matches):
    """Why (F-5): loosening this to include Publish would make Save publish a video."""
    assert bool(re.search(SELECTORS["edit_save"][1], text, re.IGNORECASE)) is matches


def test_fullwidth_button_names_are_folded_before_the_allowlist_check():
    """Why (F-5): NFKC folding is what lets an announcement's label match the allowlist."""
    page = FakePage()
    page.dialogs = [FakeDialog("You're all set", "Try refreshing the page.", buttons=("\uff27\uff4f\uff54 \uff49\uff54",))]
    assert ys.dismiss_interstitials(page, lambda m: None) == 1


# ---- PR 15 round 2 (F-1, F-10, F-15, F-19, F-16, F-20, F-17, F-7, F-18, F-21, F-22, F-4, F-8). The draft proof is
# STRUCTURAL: the Content list's URL path, one row that links the id through an anchor, and a status cell reading
# exactly 'Draft'. Text on the page (titles, descriptions, status wording) is never the proof. --------------------

FORGED_BODY = "Visibility Private tips\nx\nVisibility\nEveryone"  # a title/description forging a status line


def test_forged_status_text_on_the_edit_page_does_not_make_a_row_a_draft(paths):
    """Why (F-1, F-10, F-15, F-19): titles and descriptions can say anything. A forged Visibility line is not a proof."""
    page = _draft_page(rows=[_draft_row(status="Public")], first_body=FORGED_BODY)
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft"
    assert page.fills == [] and page.clicks == [] and page.thumb_uploads == []


def test_a_draft_row_is_the_proof_whatever_the_edit_page_text_says(paths):
    """Why: the proof is the Content list. The edit page's text is not what decides the draft."""
    page = _draft_page(first_body=FORGED_BODY, after_save_body=EDIT_BODY.format(vis="Private"))
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID


def test_a_description_with_the_edit_path_as_plain_text_is_not_a_link(paths):
    """Why (F-15): an href written as text in a description is not an anchor, so it proves nothing."""
    # a row whose cells say the path in plain text, with no anchor: the text is not a link
    page = _draft_page(rows=[FakeRow(hrefs=[], cells=[f"Description: see /video/{RESUME_ID}/edit", "Draft"])])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and "no Content-list row" in exc.value.detail
    assert page.fills == [] and page.clicks == []


@pytest.mark.parametrize("status", ["Public", "Unlisted", "Scheduled", "Premiere", "Published", "Private",
                                    "Draft • Scheduled", "Draft • Public", "draft", "DRAFT", "Draft (unlisted)"],
                         ids=["public", "unlisted", "scheduled", "premiere", "published", "private-not-draft",
                              "draft-scheduled", "draft-public", "lowercase", "uppercase", "draft-unlisted"])
def test_a_row_whose_status_cell_is_not_exactly_draft_is_refused(paths, status):
    """Why (F-21, F-22): the status cell must read exactly 'Draft'. Anything else is refused, nothing is guessed."""
    page = _draft_page(rows=[_draft_row(status=status)])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and page.fills == [] and page.clicks == []


@pytest.mark.parametrize("other_cell", ["Unlisted", "Premiere", "25 views", "Scheduled", "Published on Dec 6"],
                         ids=["unlisted", "premiere", "views", "scheduled", "published-on"])
def test_a_published_word_in_another_cell_of_the_draft_row_refuses(paths, other_cell):
    page = _draft_page(rows=[FakeRow(hrefs=[f"/video/{RESUME_ID}/edit"],
                                     cells=["Episode 46 | Jenny White", "Draft", other_cell])])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and page.fills == []


def test_a_title_cell_with_a_public_word_does_not_refuse_a_real_draft(paths):
    """Why: the title is the first cell; a title may say Public. Only the other cells are checked for published words."""
    page = _draft_page(rows=[FakeRow(hrefs=[f"/video/{RESUME_ID}/edit"],
                                     cells=["Public speaking tips", "Draft", "", "0:09"])],
                       after_save_body=EDIT_BODY.format(vis="Private"))
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID


def test_a_published_row_with_the_same_id_refuses_the_resume(paths):
    page = _draft_page(rows=[_draft_row(status="Public")])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and page.fills == [] and page.clicks == []


def test_two_rows_with_the_same_id_refuse_the_resume(paths):
    page = _draft_page(rows=[_draft_row(), _draft_row()])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert "2 Content-list rows" in exc.value.detail and page.fills == [] and page.clicks == []


def test_a_row_for_another_video_id_is_not_this_draft(paths):
    """Why: the match is the exact id as the whole path; a longer or prefixed id is another video."""
    page = _draft_page(rows=[FakeRow(hrefs=[f"/video/{RESUME_ID}X/edit"], cells=["t", "Draft"]),
                             FakeRow(hrefs=[f"/video/x{RESUME_ID}/edit"], cells=["t", "Draft"])])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and "no Content-list row" in exc.value.detail


def test_a_missing_list_structure_refuses_the_resume(paths):
    page = _draft_page(rows=[])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and "did not load" in exc.value.detail and page.fills == []


@pytest.mark.parametrize("list_channel", ["UC" + "e" * 22, "UC" + "d" * 22 + "X", "x" + "UC" + "d" * 22, None],
                         ids=["other", "longer", "prefix", "no-channel-in-path"])
def test_a_list_url_not_on_the_exact_channel_is_refused_before_any_click(paths, list_channel):
    """Why (F-16, F-20, F-8, F-4): the channel is proven by the list's final URL path, exactly, or the run stops."""
    page = _draft_page(list_channel=list_channel)
    page.dialogs = [_modal()]
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and page.fills == [] and page.clicks == []
    assert page.dialog_clicks == []


def test_a_page_link_to_the_right_channel_does_not_prove_the_channel(paths):
    """Why (F-16, F-20): a link to the configured channel on a page of another channel proves nothing."""
    page = _draft_page(list_channel="UC" + "e" * 22)
    page.hrefs = [f"https://studio.youtube.com/channel/{RESUME_CHANNEL}"]
    with pytest.raises(StudioError):
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert page.fills == []


def test_the_edit_page_must_be_the_requested_video_not_a_redirect(paths):
    """Why (F-18): Studio could redirect the requested id to another draft. The edit URL path must be exactly the id's."""
    page = _draft_page(edit_path=f"/video/{'B' * 11}/edit")
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "open-draft" and page.fills == [] and page.clicks == []


def test_the_edit_url_may_carry_a_query_string(paths):
    page = _draft_page(edit_path=f"/video/{RESUME_ID}/edit?from=content", after_save_body=EDIT_BODY.format(vis="Private"))
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID


def test_only_a_strict_announcement_is_closed_before_the_proof_and_nothing_else_is_clicked(paths):
    """Why (F-17, F-7): before the proof, only a strict announcement may be closed. No edit control is touched."""
    page = _draft_page(rows=[_draft_row(status="Public")])
    page.dialogs = [_modal()]
    with pytest.raises(StudioError):
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert page.dialog_clicks == [("You're all set", "Got it")]
    assert page.clicks == [] and page.fills == [] and page.thumb_uploads == []


def test_a_non_strict_dialog_before_the_proof_stops_the_run_without_a_click(paths):
    page = _draft_page(rows=[])
    page.dialogs = [FakeDialog("Discard upload?", "Your video will not be saved.", buttons=("Close",))]
    with pytest.raises(StudioError):
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert page.dialog_clicks == [] and page.clicks == []


@pytest.mark.parametrize("which", ["audience", "visibility", "schedule"])
def test_each_radio_must_match_exactly_one_element(paths, which):
    """Why (F-21): audience, visibility and schedule radios are clicked only when exactly one matches."""
    key = {"audience": "not_made_for_kids", "visibility": "visibility_private", "schedule": "visibility_schedule"}[which]
    spec = _resume_spec(paths, publish_at=datetime(2031, 1, 2, 15, 30, tzinfo=ZoneInfo("America/New_York")),
                        visibility="public") if which == "schedule" else _resume_spec(paths)
    page = _draft_page(after_save_body=EDIT_BODY.format(vis="Private"))
    page.counts[key] = 2
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(spec, launch=_launch_with(page))
    assert exc.value.step.startswith("resume-") and key not in page.clicks


# ---- PR 15 round 3 (F-25, F-29, F-26, F-30, F-27, F-28, F-23, F-24, F-31, F-32) ------------------------------------

def _row(cells, hrefs=None):
    return FakeRow(hrefs=[f"/video/{RESUME_ID}/edit"] if hrefs is None else hrefs, cells=cells)


@pytest.mark.parametrize("cells", [
    ["Draft", "Private", "Dec 6, 2026"],  # a title that is exactly Draft, a real status of Private
    ["Draft", "Public", "Dec 6, 2026"],
    ["Draft", "Unlisted", ""],
    ["Draft", "Restricted", ""],  # a status word the list does not name is unknown: refused
    ["Episode 46", "Draft", "Episode 46 notes"],  # unknown extra text in another cell
    ["Episode 46", "Draft saved", ""],  # extra text in the status cell (F-32): not exactly Draft
    ["Episode 46", "Draft \u2022 Scheduled", ""],
    ["Episode 46", "Draft", "1,234 subscribers"],
], ids=["title-draft-private", "title-draft-public", "title-draft-unlisted", "title-draft-unknown-status",
        "unknown-extra-text", "status-draft-saved", "status-draft-bullet", "subscribers"])
def test_a_row_is_a_draft_only_when_exactly_one_non_title_cell_reads_draft_and_the_rest_are_neutral(paths, cells):
    """Why (F-25, F-29, F-32): the title cell never supplies the status, and a real status is never 'Draft plus more'."""
    page = _draft_page(rows=[_row(cells)])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and page.fills == [] and page.clicks == []


@pytest.mark.parametrize("cells", [
    ["Episode 46 | Jenny White", "Draft", "", "0:09"],  # a genuine draft: title, Draft, empty, duration
    ["Draft", "Draft", "", "1:00:09"],  # a title that is exactly Draft, with the real status Draft
    ["Episode 46", "Draft", "Dec 6, 2026", "0:00"],  # a date and a duration are neutral
    ["Episode 46", "Draft", "-", ""],
], ids=["genuine", "draft-title-draft-status", "date-and-duration", "dash-and-empty"])
def test_a_genuine_draft_row_is_accepted(paths, cells):
    page = _draft_page(rows=[_row(cells)], after_save_body=EDIT_BODY.format(vis="Private"))
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID


def test_a_row_with_a_second_video_anchor_is_refused_even_if_the_target_is_also_linked(paths):
    """Why (F-26): every /video/ anchor in the row must be the requested video."""
    page = _draft_page(rows=[_row(["Episode 46", "Draft", ""],
                                  hrefs=[f"/video/{RESUME_ID}/edit", "/video/BBBBBBBBBBB/edit"])])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and "other videos" in exc.value.detail and page.fills == []


def test_a_nested_or_sibling_other_video_anchor_is_refused_too(paths):
    page = _draft_page(rows=[_row(["Episode 46", "Draft", ""],
                                  hrefs=["/video/BBBBBBBBBBB/analytics", f"/video/{RESUME_ID}/edit"])])
    with pytest.raises(StudioError):
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert page.fills == []


@pytest.mark.parametrize("href", ["https://evil.example/video/" + RESUME_ID + "/edit",
                                  "https://studio.youtube.com.evil.example/video/" + RESUME_ID + "/edit",
                                  "http://studio.youtube.com/video/" + RESUME_ID + "/edit",
                                  "https://user@studio.youtube.com/video/" + RESUME_ID + "/edit"],
                         ids=["other-host", "lookalike-host", "http", "userinfo"])
def test_an_anchor_on_another_host_does_not_prove_the_video(paths, href):
    """Why (F-30): the host is compared too. Relative links and studio.youtube.com only."""
    page = _draft_page(rows=[_row(["Episode 46", "Draft", ""], hrefs=[href])])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and page.fills == []


@pytest.mark.parametrize("href", [f"/video/{RESUME_ID}/edit", f"https://studio.youtube.com/video/{RESUME_ID}/edit"],
                         ids=["relative", "studio-https"])
def test_relative_and_studio_hosts_are_accepted(paths, href):
    page = _draft_page(rows=[_row(["Episode 46", "Draft", ""], hrefs=[href])],
                       after_save_body=EDIT_BODY.format(vis="Private"))
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID


@pytest.mark.parametrize("vis", ["Public", "Unlisted", "Scheduled", "Premiere", "Published on Dec 6"],
                         ids=["public", "unlisted", "scheduled", "premiere", "published"])
def test_a_readable_non_draft_edit_page_refuses_before_any_change(paths, vis):
    """Why (F-27): a video that became public after the list proof must not be saved as a draft."""
    page = _draft_page(first_body=EDIT_BODY.format(vis=vis))
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "open-draft" and page.fills == [] and page.clicks == [] and page.thumb_uploads == []


def test_an_unreadable_visibility_control_warns_loudly_and_is_not_a_verdict(paths, capsys):
    """Why (F-27, F-22): the list is the proof. An unreadable control is a loud warning, and the run goes on."""
    page = _draft_page(first_body="Nothing here names the access setting",
                       after_save_body=EDIT_BODY.format(vis="Private"))
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID
    assert "WARNING" in capsys.readouterr().err


@pytest.mark.parametrize("key, what", [("thumbnail_button", "thumbnail"), ("title_box", "title"),
                                       ("description_box", "description")],
                         ids=["thumbnail", "title", "description"])
def test_a_field_or_control_with_two_matches_is_refused_before_any_click(paths, key, what):
    """Why (F-28, F-23): each target resolves to exactly one element, or the run stops naming the field."""
    page = _draft_page(after_save_body=EDIT_BODY.format(vis="Private"))
    page.counts[key] = 2
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert what in exc.value.detail and page.thumb_uploads == []
    assert key not in page.clicks


def test_a_duplicate_schedule_field_is_refused_before_saving(paths):
    page = _draft_page(after_save_body="Scheduled for Jan 2, 2031 at 3:30 PM")
    page.counts["schedule_date"] = 2
    spec = _resume_spec(paths, visibility="public",
                        publish_at=datetime(2031, 1, 2, 15, 30, tzinfo=ZoneInfo("America/New_York")))
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(spec, launch=_launch_with(page))
    assert "schedule date" in exc.value.detail and "edit_save" not in page.clicks


def test_rows_that_arrive_late_are_waited_for_and_then_proved(paths, monkeypatch):
    """Why (F-24, F-31): a slow list must not be judged before its rows are there."""
    page = _draft_page(rows=[])
    _record_sleeps(monkeypatch, ys._sleep,
                   on_sleep=lambda n: setattr(page, "rows", [_draft_row()]) if n == 3 else None)
    assert ys.resume_draft(_resume_spec(paths), launch=_launch_with(page)) == RESUME_ID


def test_a_list_that_never_loads_refuses_with_a_clear_message(paths, monkeypatch):
    page = _draft_page(rows=[])
    _record_sleeps(monkeypatch, ys._sleep)
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "prove-draft" and "did not load" in exc.value.detail and page.fills == []


@pytest.mark.parametrize("cells, message", [
    (["Episode 46", "Draft", "Private"], "published-like word"),
    (["Episode 46", "Draft", "1,234 subscribers"], "published-like word"),
    (["Episode 46", "Draft", "25 views"], "published-like word"),
    (["Episode 46", "Draft saved", ""], "exactly 'Draft'"),
], ids=["private-word", "subscribers-word", "views-word", "draft-saved"])
def test_the_named_reason_for_each_refusal_is_pinned(paths, cells, message):
    """Why (F-32): each refusal names its own rule, so a relaxed rule changes the message the owner reads."""
    page = _draft_page(rows=[_row(cells)])
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert message in exc.value.detail and page.fills == []


# ---------------------------------------------------------------------------
# Title and description language (Details step, under Show more). The tag comes from the metadata
# (youtube_settings(...).language); Studio's option label comes from one explicit map. Real labels are unverified.
# ---------------------------------------------------------------------------

LANGUAGE_CLICKS = ["show_more", "language_box", "language_option"]
PUBLISH_CONTROLS = {"final_button", "edit_save", "visibility_public", "visibility_unlisted", "visibility_private",
                    "visibility_schedule", "visibility_done"}


def _clicks_around_language(clicks: list[str]) -> list[str]:
    """The clicks from Show more through the chosen option, which must be consecutive."""
    start = clicks.index("show_more")
    return clicks[start:start + len(LANGUAGE_CLICKS)]


def test_the_language_tag_maps_to_studios_option_label_and_an_unknown_tag_is_refused_by_name():
    """Why: a wrong guess would label the video in the wrong language for every viewer's caption and search."""
    assert ys.studio_language_label("en-US") == "English (United States)"
    assert ys.studio_language_label("en-GB") == "English (United Kingdom)"
    with pytest.raises(ys.SpecError) as exc:
        ys.studio_language_label("xx-YY")
    assert "xx-YY" in str(exc.value)


def test_an_upload_picks_the_language_option_for_the_metadata_tag_and_reads_it_back(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, language="en-US"), launch=_launch_with(page))
    assert page.language_choices == ["English (United States)"]  # not "English", not the first en-* option
    assert _clicks_around_language(page.clicks) == LANGUAGE_CLICKS
    assert page.values["language_box"] == "English (United States)"


def test_the_other_english_tag_picks_the_other_option(paths):
    """Why: proves the choice follows the tag, not a hard-coded label."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, language="en-GB"), launch=_launch_with(page))
    assert page.language_choices == ["English (United Kingdom)"]


def test_the_language_is_set_on_the_details_step_before_next(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert page.clicks.index("language_option") < page.clicks.index("next_button")


def test_show_more_is_not_clicked_when_the_language_box_is_already_showing(paths):
    page = _signed_in_studio()
    page.visible.add("language_box")
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert "show_more" not in page.clicks and page.language_choices == ["English (United States)"]


def test_a_language_that_does_not_read_back_is_a_failure_naming_both_labels(paths):
    """Why: a dropdown that silently kept 'Spanish' would publish with the wrong language and nobody would see it."""
    page = _signed_in_studio()
    page.language_sticks = False
    page.values["language_box"] = "Spanish"
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "language"
    assert "English (United States)" in exc.value.detail and "Spanish" in exc.value.detail
    assert "next_button" not in page.clicks  # stopped on the details step, nothing later was done


def test_a_missing_option_is_a_failure_and_no_other_option_is_tried(paths):
    page = _signed_in_studio()
    page.language_options = ["English (United Kingdom)", "English"]
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "language" and "English (United States)" in exc.value.detail
    assert "language_option" not in page.clicks


def test_two_matching_options_are_refused_not_guessed(paths):
    page = _signed_in_studio()
    page.language_options = ["English (United States)", "English (United States)"]
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "language" and "language_option" not in page.clicks


def test_two_language_boxes_are_refused_before_any_click_on_them(paths):
    page = _signed_in_studio()
    page.counts["language_box"] = 2
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "language" and "language_box" not in page.clicks


def test_an_unknown_language_tag_fails_before_a_browser_is_opened(paths):
    """Why: the map is explicit; a tag it does not know must stop the run, with the tag named, before Studio is touched."""
    with pytest.raises(ys.SpecError) as exc:
        ys.upload_video(_spec(paths, language="xx-YY"), launch=_no_launch)
    assert "xx-YY" in str(exc.value)
    with pytest.raises(ys.SpecError) as exc:
        ys.resume_draft(_resume_spec(paths, language="xx-YY"), launch=_no_launch)
    assert "xx-YY" in str(exc.value)


def test_the_language_step_clicks_no_visibility_or_publish_control(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    around = _clicks_around_language(page.clicks)
    assert around == LANGUAGE_CLICKS and not (set(around) & PUBLISH_CONTROLS)


def test_resume_sets_the_language_and_touches_no_other_new_control(paths):
    page = _draft_page()
    ys.resume_draft(_resume_spec(paths, language="en-US"), launch=_launch_with(page))
    assert page.language_choices == ["English (United States)"]
    assert _clicks_around_language(page.clicks) == LANGUAGE_CLICKS
    assert page.clicks.index("language_option") < page.clicks.index("edit_save")
    assert set(page.clicks) <= RESUME_CLICKS


def test_resume_fails_loud_when_the_language_does_not_read_back(paths):
    page = _draft_page()
    page.language_sticks = False
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "resume-language" and "edit_save" not in page.clicks


def test_the_option_is_matched_by_its_whole_label_so_plain_english_is_not_every_english(paths):
    """Why: an unanchored match on 'English' would hit three options and the driver could not tell which it clicked."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, language="en"), launch=_launch_with(page))
    assert page.language_choices == ["English"]


# ---- PR 21 round 1: F-2, F-6, F-8 and the no-language skip (F-4/F-7) ---------------------------------------------

def test_the_driver_never_clicks_or_changes_the_video_language_box(paths):
    """Why (F-2): Video language is a different field. Only Title and description language may be set."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert "video_language_box" not in page.clicks
    assert not any(k == "video_language_box" for k, _ in page.fills)
    assert page.values["video_language_box"] == "English (United States)"


def test_a_language_box_selector_that_also_matches_video_language_is_refused(paths, monkeypatch):
    """Why (F-2): selector drift to r'language' would match both boxes; the driver must stop, not take the first."""
    monkeypatch.setitem(SELECTORS, "language_box", ("dropdown_trigger", r"language"))
    page = _signed_in_studio()
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "language" and "language_box" not in page.clicks and page.language_choices == []


@pytest.mark.parametrize("shown", ["English (United Kingdom)", "English (United States) beta", "Select",
                                   "Select\nEnglish (United States)", "English (United States)\nEnglish"])
def test_the_box_must_equal_the_label_not_merely_contain_it(paths, shown):
    """Why (F-6): a box that still says Select but holds the label in other text would be saved without the language."""
    page = _signed_in_studio()
    page.language_sticks = False
    page.values["language_box"] = shown
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "language"


def test_extra_whitespace_around_the_displayed_label_is_fine(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.language_sticks = False
    page.values["language_box"] = "  English   (United States)\n"
    ys.upload_video(_spec(paths), launch=_launch_with(page))


def test_resume_does_not_click_when_the_draft_already_shows_the_label(paths):
    """Why (F-8): an already-correct draft needs no edit; the value is still read back."""
    page = _draft_page()
    page.values["language_box"] = "English (United States)"
    ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert "language_option" not in page.clicks and "language_box" not in page.clicks
    assert "edit_save" in page.clicks


def test_resume_changes_the_language_when_the_draft_shows_another_one(paths):
    page = _draft_page()
    page.values["language_box"] = "English (United Kingdom)"
    ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert page.language_choices == ["English (United States)"]


def test_a_spec_without_a_language_skips_the_step_loudly_and_the_upload_goes_on(paths, capsys):
    """Why (F-4/F-7): when no language can be resolved the run must not guess one and must not stop."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    assert ys.upload_video(_spec(paths, language=None), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert page.language_choices == [] and not {"show_more", "language_box", "language_option"} & set(page.clicks)
    assert "language NOT set" in capsys.readouterr().err


def test_a_resume_without_a_language_skips_the_step_loudly(paths, capsys):
    page = _draft_page()
    ys.resume_draft(_resume_spec(paths, language=None), launch=_launch_with(page))
    assert page.language_choices == [] and "edit_save" in page.clicks
    assert "language NOT set" in capsys.readouterr().err


def test_validate_accepts_no_language_but_still_refuses_an_unknown_tag(paths):
    ys.validate(_spec(paths, language=None))
    ys.validate_resume(_resume_spec(paths, language=None))
    with pytest.raises(ys.SpecError):
        ys.validate(_spec(paths, language="xx-YY"))


# ---- live private test 2 (2026-12-22): Studio turns `@softwareinblue` in the description into a mention chip ----
# Snapshot 20261222T233657-description.png: the box shows "https://www.tiktok.com/ [chip @softwareinblue]" on one
# line and "Apple Podcasts: ..." on the next. The log's "read ... Apple Podcast" is the 40-character window of the
# error message, one character short only because the read text is one space longer than the typed text.

MENTION_TYPED = ("Line one.\n\nTikTok: https://www.tiktok.com/@softwareinblue\n"
                 "Apple Podcasts: https://podcasts.apple.com/us/podcast/x/id1561899125\n\nSpotify: https://open.spotify.com/show/x")
MENTION_READ = MENTION_TYPED.replace("tiktok.com/@softwareinblue", "tiktok.com/ @softwareinblue")


def test_the_observed_mention_mismatch_is_accepted_in_the_description(paths):
    """Why: the live run failed on a description Studio had stored correctly; only the chip's space differs."""
    assert MENTION_READ != MENTION_TYPED
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.readback["description_box"] = MENTION_READ
    spec = _spec(paths, description=MENTION_TYPED)
    assert ys.upload_video(spec, launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def test_the_exact_log_strings_compare_equal_once_the_window_is_not_the_issue():
    typed = "x https://www.tiktok.com/@softwareinblue\nApple Podcasts"  # the log squashed the line break to a space
    assert ys._same_text(typed, "x https://www.tiktok.com/ @softwareinblue\nApple Podcasts")
    assert ys._same_text(typed, "x https://www.tiktok.com/@softwareinblue \nApple Podcasts \n")


@pytest.mark.parametrize("read", [
    MENTION_READ[:-1],                                      # truncated by one character
    MENTION_READ[:MENTION_READ.index("Apple Podcasts") + 14],  # truncated mid-description
    MENTION_READ.replace("Apple Podcasts", "Apple Podcast"),  # the log's "one character short" is a real failure
    MENTION_READ.replace("Line one", "Line 1"),             # a changed word
    MENTION_READ.replace("Apple Podcasts: https://podcasts.apple.com/us/podcast/x/id1561899125\n", ""),  # missing line
    MENTION_READ.replace("@softwareinblue", "@softwareinblu"),  # a changed handle
    MENTION_READ.replace("tiktok.com", "tik tok.com"),      # a space away from any mention is still corruption
    MENTION_READ.replace("@softwareinblue", "@software inblue"),  # a split handle is not the benign chip space
    MENTION_READ.replace("@softwareinblue", ""),            # the mention dropped
], ids=["one-char-short", "truncated", "word-short", "changed-word", "missing-line", "changed-handle",
        "space-elsewhere", "split-handle", "mention-dropped"])
def test_real_corruption_still_fails_the_description_with_a_mention(paths, read):
    page = _signed_in_studio()
    page.readback["description_box"] = read
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths, description=MENTION_TYPED), launch=_launch_with(page))
    assert exc.value.step == "description" and "does not read back" in exc.value.detail


def test_the_saved_video_read_back_accepts_the_mention_space_but_not_a_missing_line(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", description=MENTION_READ)
    assert ys.upload_video(_spec(paths, description=MENTION_TYPED), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", description=MENTION_READ.replace("Line one.\n\n", ""))
    with pytest.raises(StudioError, match="description differs"):
        ys.upload_video(_spec(paths, description=MENTION_TYPED), launch=_launch_with(page))


def test_the_error_window_is_taken_from_the_compared_texts_so_the_first_difference_is_the_real_one():
    msg = ys._first_difference("a https://t.com/@h b c", "a https://t.com/ @h b d")
    assert "b c'" in msg and "b d'" in msg  # points at c vs d, not at the chip's space


# ---- the id is recorded as soon as the details page shows the share link ----------------------------------

def test_the_video_id_is_recorded_when_the_details_form_appears_so_a_description_failure_still_has_it(paths):
    page = _signed_in_studio()
    page.readback["description_box"] = MENTION_READ.replace("Line one", "Line 1")
    ids: list[str] = []
    with pytest.raises(StudioError):
        ys.upload_video(_spec(paths, description=MENTION_TYPED, on_video_id=ids.append), launch=_launch_with(page))
    assert ids == ["AAAAAAAAAAA"]


def test_a_missing_share_link_on_the_details_page_is_not_an_error_and_the_id_is_read_after_done(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.visible.discard("video_link")  # not shown yet on the details page
    page.on_click = lambda key: page.visible.add("video_link") if key == "final_button" else None
    ids: list[str] = []
    assert ys.upload_video(_spec(paths, on_video_id=ids.append), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert ids == ["AAAAAAAAAAA"]


def test_a_share_link_that_changes_between_the_details_page_and_done_fails_loud(paths):
    page = _signed_in_studio()
    page.on_click = (lambda key: page.attrs.__setitem__(("video_link", "href"), "https://youtu.be/BBBBBBBBBBB")
                     if key == "final_button" else None)
    with pytest.raises(StudioError, match="AAAAAAAAAAA.*BBBBBBBBBBB"):
        ys.upload_video(_spec(paths), launch=_launch_with(page))


def test_the_failure_warning_never_names_a_link_from_the_page_behind_the_dialog(paths):
    """Why: the live failure named V6l2cxZu6eQ, the full-episode link in the Content list behind the dialog (and in
    the typed description), not the new draft. Only the dialog's own Video link may be named."""
    page = _studio_at_upload(accept_on=(), on_file_set=lambda p, n: (p.dialogs.append(_live_wizard()),
        setattr(p, "body", "Content list\nsee https://youtu.be/V6l2cxZu6eQ\n" + LIVE_WIZARD_BODY.replace(LIVE_WIZARD_LINK, ""))) if n == 1 else None)
    page.visible.discard("video_link")
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert "V6l2cxZu6eQ" not in str(exc.value)
    assert WARNING.format(link="not visible") in str(exc.value)


# ---------------------------------------------------------------------------
# Thumbnail: live labels (2026-12-23). The edit page's thumbnail section offers `Upload file`, `Auto-generated
# thumbnail N Select from video` and `Get suggestions`; once a custom thumbnail is set it shows `Uploaded thumbnail`
# and `Options`. The upload dialog's Details step for a Short could not be read without choosing a file, so the
# thumbnail is set on the saved video's edit page.
# ---------------------------------------------------------------------------

def _names_matching(key: str, labels: list[str]) -> list[str]:
    kind, pattern = SELECTORS[key]
    return [x for x in labels if re.search(pattern, x, re.IGNORECASE)]


def test_the_thumbnail_control_is_exactly_upload_file_and_not_another_upload_control():
    """Why: the old `upload thumbnail` never matched a real page. `Upload file` is a common label, so the match is
    anchored: a longer name, or another control that merely contains the words, must not be clicked."""
    others = ["Upload thumbnail", "Upload files", "Upload file for subtitles", "Re-upload file", "Select files",
              "Auto-generated thumbnail 2 Select from video", "Get suggestions", "Uploaded thumbnail", "Options"]
    assert _names_matching("thumbnail_button", ["Upload file", *others]) == ["Upload file"]
    assert SELECTORS["thumbnail_button"][0] == "button"


def test_the_uploaded_marker_is_exactly_uploaded_thumbnail():
    """Why: the proof that a custom thumbnail was set is Studio's own label, not the always-present video image."""
    labels = ["Upload file", "Uploaded thumbnail", "Video thumbnail: Episode 1", "Uploaded thumbnails", "Options"]
    assert _names_matching("thumbnail_uploaded", labels) == ["Uploaded thumbnail"]
    assert SELECTORS["thumbnail_uploaded"][0] == "button"
    assert "thumbnail_image" not in SELECTORS  # the `img thumbnail` lookup matched the video's own frame


def test_the_thumbnail_is_set_on_the_saved_videos_edit_page_after_the_dialog_is_finished(paths):
    """Why: the dialog's Details step has no verified thumbnail control for a Short; the edit page has."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert page.thumb_uploads == [str(paths["thumb"])]
    assert page.clicks.count("thumbnail_button") == 1
    assert page.clicks.index("final_button") < page.clicks.index("thumbnail_button") < page.clicks.index("edit_save")
    assert page.gotos.index("https://studio.youtube.com/video/AAAAAAAAAAA/edit") >= 0


@pytest.mark.parametrize("n", [0, 2], ids=["no-match", "two-matches"])
def test_a_thumbnail_control_that_does_not_match_exactly_once_fails_loud_with_the_ledger_id(paths, n):
    """Why: a second `Upload file` could be another control; none means Studio changed. Either way the run stops, and
    the video that already exists keeps its id (it was recorded before this step)."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.counts["thumbnail_button"] = n
    ids: list[str] = []
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths, on_video_id=ids.append), launch=_launch_with(page))
    assert exc.value.step == "thumbnail" and f"matches {n} elements" in exc.value.detail
    assert page.thumb_uploads == [] and "thumbnail_button" not in page.clicks
    assert ids == ["AAAAAAAAAAA"]


def test_the_daily_custom_thumbnail_limit_is_a_loud_named_error(paths):
    """Why: Studio refuses more custom thumbnails per day; the owner must hear that, not 'no Uploaded thumbnail'."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")

    def on_set(pg):
        pg.body += "\nDaily custom thumbnail limit reached. Try again tomorrow."
    page.on_thumbnail_set = on_set
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "thumbnail" and "Daily custom thumbnail limit reached" in exc.value.detail
    assert "edit_save" not in page.clicks


def test_a_thumbnail_section_that_never_shows_uploaded_thumbnail_fails_loud_and_nothing_is_saved(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.on_thumbnail_set = lambda pg: None  # Studio took the file and showed nothing
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "thumbnail" and "still shows 'Upload file'" in exc.value.detail
    assert "edit_save" not in page.clicks


def test_resume_proves_the_new_image_is_shown_before_it_saves(paths):
    page = _draft_page()
    page.on_thumbnail_set = lambda pg: None
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "resume-thumbnail" and "still shows 'Upload file'" in exc.value.detail
    assert "edit_save" not in page.clicks


# ---- the order: file chosen -> preview -> Save -> saved -> fresh load shows 'Uploaded thumbnail' ----------------
# Live 2026-12-23 (9th test, UABMVybkfpo): after the file was chosen the page showed the new card with Undo changes and
# Save enabled and NO 'Uploaded thumbnail'; the driver waited for that label before Save and failed. That label only
# exists once the thumbnail is saved.

def test_the_label_uploaded_thumbnail_is_only_required_after_save_on_a_fresh_load(paths):
    """Why: waiting for the post-save label before clicking Save can never succeed (live 9th test)."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    assert "thumbnail_uploaded" not in page.present  # the page before and just after the file is chosen
    assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    edit = "https://studio.youtube.com/video/AAAAAAAAAAA/edit"
    assert page.clicks.index("thumbnail_button") < page.clicks.index("edit_save")
    assert page.gotos.count(edit) == 2  # the page to set the thumbnail on, then a fresh load for the read-back
    assert page.gotos[-1] == edit and page.thumb_src.endswith("v=6b180d60")


def test_a_thumbnail_that_is_never_previewed_is_not_saved_and_names_the_upload_control(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.on_thumbnail_set = lambda pg: None
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "thumbnail" and "still shows 'Upload file'" in exc.value.detail
    assert "edit_save" not in page.clicks


def test_a_preview_with_a_disabled_save_is_not_clicked(paths):
    """Why: Save disabled means Studio did not register a change; clicking it would prove nothing."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")

    def preview_only(pg):
        pg.present.discard("thumbnail_button")
        pg.enabled.discard("edit_save")
    page.on_thumbnail_set = preview_only
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "thumbnail" and "Save" in exc.value.detail and "edit_save" not in page.clicks


def test_a_save_that_never_finishes_fails_loud_before_the_fresh_load(paths):
    """Why: leaving the page while Save is still pending can drop the thumbnail (the browser closes on exit)."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.save_stays_enabled = True
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "thumbnail" and "Save" in exc.value.detail
    assert page.gotos.count("https://studio.youtube.com/video/AAAAAAAAAAA/edit") == 1  # no read-back was started


def test_a_saved_page_that_does_not_show_uploaded_thumbnail_fails_loud(paths):
    """Why: Save was clicked and finished but the fresh page has no custom thumbnail: it was not stored."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.save_commits = False
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "verify-in-studio" and "does not show 'Uploaded thumbnail'" in exc.value.detail


def _stale_page(before: str, after: str):
    """A video that already has a saved custom thumbnail (label present). Save changes nothing; a fresh load shows
    `after` as the header image src."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.present.add("thumbnail_uploaded")
    page.save_commits = False
    page.thumb_src = before
    inner = page.on_goto

    def on_goto(url: str) -> None:
        inner(url)
        if page.clicks.count("edit_save"):
            page.thumb_src = after
    page.on_goto = on_goto
    return page


VID = "https://i9.ytimg.com/vi/AAAAAAAAAAA/mqdefault.jpg"


@pytest.mark.parametrize("before,after,why", [
    (f"{VID}?v=aaa111&sqp=one", f"{VID}?v=aaa111&sqp=two", "stale page, only the signed sqp= differs"),
    (f"{VID}?v=aaa111&sqp=one", f"{VID}?v=aaa111&sqp=one", "identical src"),
    (f"{VID}?v=aaa111&sqp=one", "https://i3.ytimg.com/vi/AAAAAAAAAAA/mqdefault.jpg?v=aaa111&sqp=one", "only the host"),
    (f"{VID}?sqp=one", f"{VID}?sqp=two", "no v= before or after"),
], ids=["sqp", "same", "host", "no-v"])
def test_only_a_changed_v_value_counts_as_a_changed_thumbnail(paths, before, after, why):
    """Why: the src carries signed sqp=/rs= params that differ between loads; only `v=` is the image's version."""
    page = _stale_page(before, after)
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "verify-in-studio" and "did not change" in exc.value.detail, why


def test_a_new_v_value_over_an_old_one_or_over_none_passes(paths):
    for before, after in [(f"{VID}?v=aaa111&sqp=one", f"{VID}?v=bbb222&sqp=two"),
                          (f"{VID}?sqp=one", f"{VID}?v=bbb222&sqp=two")]:
        page = _stale_page(before, after)
        assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"


def test_another_video_id_in_the_header_image_does_not_pass(paths):
    page = _stale_page(f"{VID}?sqp=one", "https://i9.ytimg.com/vi/ZZZZZZZZZZZ/mqdefault.jpg?v=bbb222")
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "verify-in-studio" and "video id" in exc.value.detail


def test_a_header_image_that_cannot_be_read_before_choosing_the_file_stops_before_any_click(paths):
    """Why: no 'before' means the change check would silently become label-only (fail-open)."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    page.thumb_src = None
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert exc.value.step == "thumbnail" and "header image" in exc.value.detail
    assert "thumbnail_button" not in page.clicks and page.thumb_uploads == []


def test_the_read_back_waits_for_the_header_image_to_appear(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    reads = {"n": 0}
    real = FakePage.evaluate

    def evaluate(self, js):
        if "Video thumbnail" in js and "edit_save" in self.clicks:
            reads["n"] += 1
            if reads["n"] < 3:
                return None  # not rendered yet on the fresh load
        return real(self, js)
    FakePage.evaluate = evaluate
    try:
        assert ys.upload_video(_spec(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    finally:
        FakePage.evaluate = real
    assert reads["n"] >= 3


def test_resume_saves_the_thumbnail_and_reads_the_changed_image_back(paths):
    page = _draft_page()
    ys.resume_draft(_resume_spec(paths), launch=_launch_with(page))
    assert page.clicks.index("thumbnail_button") < page.clicks.index("edit_save")
    assert page.thumb_src.endswith("v=6b180d60") and page.gotos[-1].endswith(f"/video/{RESUME_ID}/edit")


# ---- thumbnail size and shape (Studio's own hover text for a Short: up to 2160x3840, 9:16, under 50 MB, JPG/PNG) ----

@pytest.mark.parametrize("w, h", [(1080, 1920), (2160, 3840), (720, 1280)], ids=["1080x1920", "max", "720x1280"])
def test_a_vertical_thumbnail_up_to_2160x3840_is_accepted(paths, w, h):
    f = paths["tmp"] / "v.png"
    f.write_bytes(png_bytes(w, h))
    ys.validate(_spec(paths, thumbnail=f))


@pytest.mark.parametrize("w, h, why", [(2161, 3841, "2160x3840"), (1080, 1900, "9:16"), (1080, 1080, "9:16 or 16:9"),
                                       (1200, 1600, "9:16")],
                         ids=["too-big", "not-9x16", "square", "3x4"])
def test_a_thumbnail_outside_studios_shape_is_refused_by_name(paths, w, h, why):
    f = paths["tmp"] / "bad.png"
    f.write_bytes(png_bytes(w, h))
    with pytest.raises(ys.SpecError, match=why):
        ys.validate(_spec(paths, thumbnail=f))


@pytest.mark.parametrize("w, h", [(1280, 720), (1920, 1080)], ids=["1280x720", "1920x1080"])
def test_a_16x9_thumbnail_is_accepted(paths, w, h):
    """Why: the repo's horizontal card is 1920x1080; Studio takes 16:9 and shows 1280x720 as the size to make."""
    f = paths["tmp"] / "h.png"
    f.write_bytes(png_bytes(w, h))
    ys.validate(_spec(paths, thumbnail=f))


def test_a_thumbnail_just_under_50_mb_is_accepted_and_one_over_is_not(paths):
    ok, bad = paths["tmp"] / "ok.png", paths["tmp"] / "bad.png"
    for f, size in ((ok, 50 * 1024 * 1024), (bad, 50 * 1024 * 1024 + 1)):
        with open(f, "wb") as fh:
            fh.write(png_bytes(1080, 1920))
            fh.truncate(size)
    ys.validate(_spec(paths, thumbnail=ok))
    with pytest.raises(ys.SpecError, match="50 MB"):
        ys.validate(_spec(paths, thumbnail=bad))


def test_an_image_whose_size_cannot_be_read_is_refused(paths):
    f = paths["tmp"] / "junk.png"
    f.write_bytes(b"not an image" * 10)
    with pytest.raises(ys.SpecError, match="pixel size"):
        ys.validate(_spec(paths, thumbnail=f))


@pytest.mark.parametrize("n", [16, 20, 23])
def test_a_png_header_cut_off_inside_its_size_field_is_refused_as_unreadable_not_a_struct_error(paths, n):
    """Why: a truncated download must give the plain 'pixel size' refusal, not a raw struct.error traceback."""
    f = paths["tmp"] / "cut.png"
    f.write_bytes(png_bytes(1080, 1920)[:n])
    with pytest.raises(ys.SpecError, match="pixel size"):
        ys.validate(_spec(paths, thumbnail=f))


@pytest.mark.parametrize("w, h", [(1, 1), (9, 16), (18, 32), (180, 320)], ids=["1x1", "9x16", "18x32", "180x320"])
def test_a_tiny_9x16_thumbnail_is_refused(paths, w, h):
    """Why: the 9:16 tolerance is 16 units, so a 1x1 image passed as 9:16; Studio takes no such thumbnail."""
    f = paths["tmp"] / "tiny.png"
    f.write_bytes(png_bytes(w, h))
    with pytest.raises(ys.SpecError, match="at least 360x640"):
        ys.validate(_spec(paths, thumbnail=f))


def test_the_smallest_9x16_thumbnail_is_accepted(paths):
    f = paths["tmp"] / "min.png"
    f.write_bytes(png_bytes(360, 640))
    ys.validate(_spec(paths, thumbnail=f))


def test_a_jpg_thumbnail_size_is_read_too(paths):
    f = paths["tmp"] / "t.jpg"
    f.write_bytes(jpg_bytes(3000, 3000))
    with pytest.raises(ys.SpecError, match="9:16 or 16:9"):
        ys.validate(_spec(paths, thumbnail=f))


# ---- the ledger keeps the video id from the dialog's Video link, whenever the link appears -------------------------

def test_a_video_link_that_appears_after_the_details_form_is_still_recorded_before_a_later_failure(paths):
    """Why (live 2026-12-23): the Video link was not on the page at the one early check, the dialog was gone when the
    run failed, and the ledger said 'video id not read' for a draft that existed. The id is looked for at every step."""
    page = _signed_in_studio()
    page.visible.discard("video_link")  # not rendered yet at the details form
    page.on_click = lambda key: page.visible.add("video_link") if key == "not_made_for_kids" else None
    page.enabled.discard("final_button")  # the run then stops waiting for the final button
    ids: list[str] = []
    with pytest.raises(StudioError):
        ys.upload_video(_spec(paths, on_video_id=ids.append), launch=_launch_with(page))
    assert ids == ["AAAAAAAAAAA"]


def test_a_link_that_is_never_readable_records_nothing_and_says_so(paths):
    page = _signed_in_studio()
    page.visible.discard("video_link")
    page.enabled.discard("final_button")
    ids: list[str] = []
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths, on_video_id=ids.append), launch=_launch_with(page))
    assert ids == [] and "video link not visible" in str(exc.value)


# ---- description layout: Studio may drop a blank line; it must not merge lines or change words -------------------

TYPED = "TikTok: https://www.tiktok.com/@softwareinblue\n\nApple Podcasts: https://podcasts.apple.com/x\n\nSpotify: s"


def test_a_dropped_blank_line_is_accepted_because_every_line_and_word_is_still_there():
    """Why (live 2026-12-23): Studio saved the line after an @ mention directly under it. Same words, same lines."""
    read = "TikTok: https://www.tiktok.com/@softwareinblue \nApple Podcasts: https://podcasts.apple.com/x\n\nSpotify: s"
    assert ys._same_text(TYPED, read)


def test_two_lines_merged_into_one_are_not_the_same_text():
    """Why: the squashed whole-text compare used to accept this; the line structure is part of the description."""
    read = "TikTok: https://www.tiktok.com/@softwareinblue Apple Podcasts: https://podcasts.apple.com/x\n\nSpotify: s"
    assert not ys._same_text(TYPED, read)


def test_a_changed_word_is_still_a_difference():
    assert not ys._same_text(TYPED, TYPED.replace("Apple", "Orange"))


# ---- live private test 3 (2026-12-23): fill() turns `@softwareinblue` into a mention chip that Studio saves as
# `@UC8qfPUKO_rPmtvuB4nV87rg` (a broken TikTok link). Typing the URL with key events keeps it plain (measured on the
# private draft SJYIe_C-H-E: fill -> chip -> UC8q; key typing -> `https://www.tiktok.com/@softwareinblue` saved). ----

TIKTOK_DESC = ("Line one.\n\nTikTok: https://www.tiktok.com/@softwareinblue\n"
               "Apple Podcasts: https://podcasts.apple.com/us/podcast/x/id1561899125\n\nSpotify: https://open.spotify.com/show/x")
TIKTOK_URL = "https://www.tiktok.com/@softwareinblue"


def test_the_description_is_typed_with_key_events_around_an_at_url_never_filled_with_it(paths):
    """Why: a fill() containing `@softwareinblue` makes Studio store a channel mention (@UC8q...), a broken link."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths, description=TIKTOK_DESC), launch=_launch_with(page))
    filled = [v for k, v in page.fills if k == "description_box"]
    assert filled and not any("@" in v for v in filled)
    assert page.keys[0] == ("type", TIKTOK_URL)
    assert page.keys[1][0] == "insert_text" and page.keys[1][1].startswith("\nApple Podcasts")
    assert page.values["description_box"] == TIKTOK_DESC


def test_two_at_tokens_are_both_typed_and_the_text_around_them_is_inserted(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    desc = "a @x b https://t.example/@y c"
    ys.upload_video(_spec(paths, description=desc), launch=_launch_with(page))
    assert [t for k, t in page.keys if k == "type"] == ["@x", "https://t.example/@y"]
    assert page.values["description_box"] == desc


def test_a_description_without_an_at_sign_is_still_one_fill_and_no_key_events(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert page.keys == []


def test_the_resume_path_types_the_at_url_too(paths):
    page = _draft_page()
    ys.resume_draft(_resume_spec(paths, description=TIKTOK_DESC), launch=_launch_with(page))
    assert page.keys[0] == ("type", TIKTOK_URL)
    assert not any("@" in v for k, v in page.fills if k == "description_box")


def test_a_channel_mention_in_place_of_the_handle_fails_loud_and_names_the_hand_fix(paths):
    """Why: Studio saved @UC8q... for the handle; the video exists, so the owner must fix it before its publish time."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public",
                     description=TIKTOK_DESC.replace("@softwareinblue", "@UC8qfPUKO_rPmtvuB4nV87rg"))
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths, description=TIKTOK_DESC), launch=_launch_with(page))
    d = exc.value.detail
    assert "AAAAAAAAAAA" in d
    assert "saved with a wrong description; fix by hand in Studio before its publish time" in d
    assert "description differs" in d


# ---------------------------------------------------------------------------
# Saved state: the dialog autosaves with a debounce, so typed text is only stored once 'Saving...' has finished
# (live 2026-12-23: draft i209R8XDBbA kept the file name as title and an empty description although the in-dialog
# read-back had passed; the browser was closed while the dialog still said 'Saving...').
# ---------------------------------------------------------------------------

def _saving_until(page: FakePage, monkeypatch, paths_sleep, *, start_key: str, slices: int) -> list[float]:
    """The dialog says 'Saving...' from the click on `start_key` until `slices` sleeps later."""
    state = {"from": None}
    sleeps = _record_sleeps(monkeypatch, paths_sleep,
                            on_sleep=lambda n: setattr(page, "body", "Saved as private")
                            if state["from"] is not None and n - state["from"] >= slices else None)

    def on_click(key: str) -> None:
        if key == start_key:
            page.body = "Saving..."
            state["from"] = len(sleeps)
    page.on_click = on_click
    return sleeps


def test_the_driver_waits_for_saving_to_finish_before_it_leaves_the_details_step(paths, monkeypatch):
    """Why: Next while the dialog still says 'Saving...' can drop the title and description typed a moment before."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    seen: list[str] = []
    orig = page.on_click

    def watch(key: str) -> None:
        if key == "next_button":
            seen.append(page.body)
    sleeps = _saving_until(page, monkeypatch, ys._sleep, start_key="not_made_for_kids", slices=3)
    inner = page.on_click
    page.on_click = lambda key: (inner(key), watch(key))
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert seen and all("Saving..." not in b for b in seen), seen
    assert len(sleeps) >= 3


def test_typed_text_gets_the_autosave_debounce_before_the_saving_check(paths, monkeypatch):
    """Why: right after typing the dialog does not say 'Saving...' yet; checking at once would pass too early."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public")
    sleeps = _record_sleeps(monkeypatch, ys._sleep)
    ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert ys.SAVE_DEBOUNCE_S >= 2 and ys.SAVE_DEBOUNCE_S in sleeps


def test_a_dialog_that_never_finishes_saving_is_a_failure_that_names_saving(paths):
    page = _signed_in_studio()
    page.body = "Saving..."
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    assert "Saving..." in exc.value.detail and exc.value.step in ("title", "description", "audience", "details-next")


def test_a_failure_waits_for_saving_to_finish_before_the_browser_is_closed(paths, monkeypatch):
    """Why: the live failure closed the browser mid-save, so the typed title and description never reached Studio."""
    page = _signed_in_studio()
    page.counts["show_more"] = 0  # the language step fails: no Show more control
    page.visible.discard("show_more")
    sleeps = _saving_until(page, monkeypatch, ys._sleep, start_key="not_made_for_kids", slices=2)
    closed_with: list[str] = []
    ctx = FakeContext(page)
    ctx.close = lambda: closed_with.append(page.body)  # type: ignore[method-assign]
    with pytest.raises(StudioError, match="Show advanced settings"):
        ys.upload_video(_spec(paths), launch=lambda profile, *, headless: ctx)
    assert closed_with == ["Saved as private"]


def test_a_title_that_did_not_persist_is_reported_as_typed_versus_stored(paths):
    """Why: the owner must see at once that Studio stored a different title than the driver typed."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", title="SIB E42 clip14V", description="")
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths), launch=_launch_with(page))
    d = exc.value.detail
    assert "did not persist" in d and "Studio stored title" in d and "SIB E42 clip14V" in d
    assert "Episode 46 | Jenny White" in d and "Studio stored description" in d


# ---------------------------------------------------------------------------
# Focus guard (deferred low of PR #60): the keyboard writes wherever focus is, so before each keyboard call the
# description box must be document.activeElement.
# ---------------------------------------------------------------------------

def test_no_key_is_sent_when_the_description_box_does_not_have_focus(paths):
    page = _signed_in_studio()
    page.focus_lost_after_keys = 0
    with pytest.raises(StudioError, match="description box does not have focus"):
        ys.upload_video(_spec(paths, description=TIKTOK_DESC), launch=_launch_with(page))
    assert page.keys == []


def test_focus_is_checked_before_every_keyboard_call_not_just_the_first(paths):
    page = _signed_in_studio()
    page.focus_lost_after_keys = 1  # the first token is typed; the focus is gone before the next call
    with pytest.raises(StudioError, match="description box does not have focus"):
        ys.upload_video(_spec(paths, description="a @x b https://t.example/@y c"), launch=_launch_with(page))
    assert len(page.keys) == 1


# ---- the edit page's stored-value check for the language ---------------------------------------------------------

def test_the_final_read_back_checks_the_stored_language_and_expands_the_advanced_section_for_it(paths):
    """Why: the language box has to be read on a fresh load of the edit page; a box that still says Select would
    publish a clip with no language and nobody would see it."""
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", language="English (United States)")
    ys.upload_video(_spec(paths, language="en-US"), launch=_launch_with(page))
    assert page.clicks.count("show_more") == 2  # once in the dialog, once on the fresh edit page


def test_a_language_that_did_not_persist_is_a_failure_naming_both_values(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", language="Select")
    with pytest.raises(StudioError) as exc:
        ys.upload_video(_spec(paths, language="en-US"), launch=_launch_with(page))
    d = exc.value.detail
    assert "language differs" in d and "English (United States)" in d and "Select" in d


def test_the_stored_language_is_checked_on_resume_too(paths):
    page = _draft_page()
    draft_goto = page.on_goto

    def on_goto(url: str) -> None:
        draft_goto(url)
        if url.endswith("/edit"):
            page.values["language_box"] = "English"  # Studio stored another label than the one chosen
            page.visible.discard("language_box")
    page.on_goto = on_goto
    with pytest.raises(StudioError) as exc:
        ys.resume_draft(_resume_spec(paths, language="en-US"), launch=_launch_with(page))
    assert exc.value.step == "resume-readback" and "language differs" in exc.value.detail


def test_no_language_means_no_stored_language_check(paths):
    page = _signed_in_studio()
    _edit_page_shows(page, visibility="Public", language="Select")
    ys.upload_video(_spec(paths, language=None), launch=_launch_with(page))
    assert page.clicks.count("show_more") == 0


def test_a_scheduled_upload_closes_the_video_scheduled_dialog_after_reading_the_video_id(paths):
    """Why: live 2026-12-23 the Video scheduled dialog (with the Video link) appears while the Visibility dialog stays
    in the DOM; the new-upload path must accept it, read the id from the link first, then close it with Close only."""
    page = _signed_in_studio()
    page.on_click = lambda key: page.dialogs.append(FakeDialog(  # the Visibility dialog stays behind (live)
        "Episode title", "Visibility\nChoose when to publish", buttons=("Back", "Schedule"))) if key == "schedule_button" else None
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    assert ys.upload_video(_winter(paths), launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert page.dialog_clicks == [("Video scheduled", "Close")]


def test_a_scheduled_upload_whose_video_scheduled_dialog_shows_another_time_fails_with_the_id_recorded(paths):
    """Why: a wrong time in the dialog must fail closed, and the ledger hook must already have the video id."""
    page = _signed_in_studio()
    page.after_schedule = FakeDialog("Video scheduled", "Your video will be set to public on January 2, 2031 at 4:30 PM",
                                     buttons=("Close", "Close"))
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    seen = []
    spec = dataclasses.replace(_winter(paths), on_video_id=seen.append)
    with pytest.raises(StudioError, match="Video scheduled"):
        ys.upload_video(spec, launch=_launch_with(page))
    assert seen == ["AAAAAAAAAAA"] and page.dialog_clicks == []


@pytest.mark.parametrize("text", [
    "Your video will be set to public on January 3, 2031 at 3:30 PM",    # day
    "Your video will be set to public on February 2, 2031 at 3:30 PM",   # month
    "Your video will be set to public on January 2, 2032 at 3:30 PM",    # year
    "Your video will be set to public on January 2, 2031 at 3:30 AM",    # AM/PM
])
def test_the_new_upload_path_fails_closed_on_a_wrong_day_month_year_or_am_pm(paths, text):
    page = _signed_in_studio()
    page.after_schedule = FakeDialog("Video scheduled", text, buttons=("Close", "Close"))
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    with pytest.raises(StudioError, match="Video scheduled"):
        ys.upload_video(_winter(paths), launch=_launch_with(page))
    assert page.dialog_clicks == []


def test_the_new_upload_reads_and_records_the_video_id_before_the_video_scheduled_dialog_is_closed(paths):
    """Why: when the Video link is only on the 'Video scheduled' dialog, closing it first loses the id. Modelled here:
    the link appears with that dialog and goes away when it is closed."""
    page = _signed_in_studio()
    _edit_page_shows(page, schedule="Jan 2, 2031 at 3:30 PM")
    page.present.discard("video_link")
    page.visible.discard("video_link")

    def on_click(key):
        if key == "schedule_button":
            page.present.add("video_link")
            page.visible.add("video_link")
    page.on_click = on_click
    events = []

    def on_close(dialog, name):
        events.append(("close", name))
        page.present.discard("video_link")
        page.visible.discard("video_link")
    page.on_dialog_click = on_close
    spec = dataclasses.replace(_winter(paths), on_video_id=lambda v: events.append(("id", v)))
    assert ys.upload_video(spec, launch=_launch_with(page)).video_id == "AAAAAAAAAAA"
    assert events == [("id", "AAAAAAAAAAA"), ("close", "Close")]


# ---------------------------------------------------------------------------
# Every SELECTORS entry must be a selector Playwright can parse (live bug: video_link's raw "/" ended the
# regex literal early, `link[name=/youtu\.be/|.../i]`, so read-video-id died after a successful upload).
# ---------------------------------------------------------------------------

def _unescaped_slashes(pattern: str) -> list[int]:
    out, i = [], 0
    while i < len(pattern):
        if pattern[i] == "\\":
            i += 2
            continue
        if pattern[i] == "/":
            out.append(i)
        i += 1
    return out


@pytest.mark.parametrize("key", sorted(SELECTORS))
def test_a_selector_pattern_has_no_raw_slash_that_would_end_playwrights_regex_literal(key):
    kind, pattern = SELECTORS[key]
    if kind == "css":
        return
    assert _unescaped_slashes(pattern) == [], f"{key}: write \\/ for a slash in {pattern!r}"


@pytest.mark.parametrize("key", sorted(k for k, v in SELECTORS.items() if v[0] not in ("css", "dropdown_trigger")))
def test_the_selector_playwright_builds_for_an_entry_has_one_closed_regex_literal(key):
    """Playwright's own serializer (no browser; the suite forbids starting one). A role selector reads
    `role[name=/body/flags]`; the body must contain no raw slash, or the literal ends early and the rest of the
    string is a parse error. Verified once by hand against headless chromium: the old video_link raised
    InvalidSelectorError 'unexpected symbol |'."""
    locator = pytest.importorskip("playwright._impl._locator")
    kind, pattern = SELECTORS[key]
    sel = locator.get_by_role_selector(kind, name=re.compile(pattern, re.IGNORECASE))
    m = re.fullmatch(r"internal:role=\w+\[name=/((?:\\.|[^/\\])*)/(\w*)\]", sel)
    assert m, f"{key}: not one closed regex literal: {sel}"


@pytest.mark.parametrize("text", [
    "https://youtu.be/AAAAAAAAAAA",
    "https://youtube.com/watch?v=AAAAAAAAAAA",
    "https://www.youtube.com/watch?v=AAAAAAAAAAA",
    "https://www.youtube.com/shorts/AAAAAAAAAAA",
    "https://www.youtube.com/video/AAAAAAAAAAA/edit",
    "https://www.youtube.com/watch?feature=shared&v=AAAAAAAAAAA",
])
def test_the_video_link_selector_and_id_extraction_accept_every_share_link_form(text):
    assert re.search(SELECTORS["video_link"][1], text, re.IGNORECASE)
    assert ys.video_id_from_link(text) == "AAAAAAAAAAA"


@pytest.mark.parametrize("text", [
    "https://studio.youtube.com/channel/UCabcdefghijklmnopqrstuv",
    "https://example.com/watch?v=AAAAAAAAAAA",
    "https://www.youtube.com/@somechannel",
    "Video link",
])
def test_the_video_link_selector_and_id_extraction_reject_unrelated_links(text):
    assert not re.search(SELECTORS["video_link"][1], text, re.IGNORECASE)
    assert ys.video_id_from_link(text) is None
