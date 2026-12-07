"""A fake Spotify for Creators wizard page for the cloak uploader tests (no browser, no network).

Selectors are looked up by exact string, so the driver's selector constants are the contract: the ones the
live exploration saw (#uploadAreaInput, #title-input, #season-number, #episode-number, #show-art-upload,
#publish-date-schedule, the podcastEpisodeIsExplicit checkbox, textarea[name=description]) come from the real
DOM; the Next / Save as draft / Schedule buttons and the date and time inputs are modeled guesses.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from scripts.podcast_lib import spotify_cloak_upload as up

SHOW = up.SHOW_ID
EP_ID = "1a2b3c4d5e6f7g8h9i0j1k"
DRAFT_ID = "25LoMVTGSoy8eWxHSrtSo2"


class FakeClock:
    def __init__(self, start: datetime):
        self.t = start
        self.sleeps = 0

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.t += timedelta(seconds=seconds)


class El:
    def __init__(self, text="", *, kind="button", enabled=True, visible=True, checked=False, value="", on_click=None,
                 attrs=None):
        self.text, self.kind, self.enabled, self.visible = text, kind, enabled, visible
        self.checked, self.value, self.on_click, self.attrs = checked, value, on_click, attrs or {}
        self.files = None
        self.selected = False


class Keyboard:
    def __init__(self, page):
        self.page = page

    def press(self, key):
        el = self.page.focus
        if el is not None and key == "Backspace":
            el.value = "" if el.selected else el.value[:-1]
            el.selected = False

    def type(self, text, delay=0):
        el = self.page.focus
        if el is not None:
            el.value += text[:-1] if (self.page.mangle_title and el is self.page.title) else text


class Loc:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    def _els(self):
        els = self.page.elements()
        if self.sel in els:
            found = els[self.sel]
        elif self.sel.endswith(":visible"):
            found = els.get(self.sel[: -len(":visible")], [])
        else:
            found = []
        return [e for e in found if e.visible] if self.sel.endswith(":visible") else found

    def _one(self):
        els = self._els()
        assert len(els) == 1, f"fake: {self.sel!r} matched {len(els)}"
        return els[0]

    def count(self):
        return len(self._els())

    def all_inner_texts(self):
        return [e.text for e in self._els()]

    def is_visible(self):
        return bool(self._els()) and self._els()[0].visible

    def is_enabled(self):
        return self._one().enabled

    def is_checked(self):
        return self._one().checked

    def inner_text(self, timeout=None):
        return self._one().text

    def get_attribute(self, name):
        return self._one().attrs.get(name)

    def input_value(self):
        return self._one().value

    def click(self):
        el = self._one()
        self.page.clicks.append((self.sel, el.text))
        self.page.focus = el
        if el.on_click:
            el.on_click()

    def fill(self, value):
        el = self._one()
        self.page.fills.append((self.sel, value))
        el.value = value

    def hover(self):
        self._one()

    def set_input_files(self, path):
        el = self._one()
        self.page.uploads.append((self.sel, str(path)))
        el.files = str(path)
        if self.sel == up.FILE_INPUT and self.page.screen != "details":
            self.page.screen = "uploading"
        if el is self.page.thumb_in:
            self.page.polls_at_thumb = self.page.upload_continues
            if self.page.thumb_takes:
                self.page.thumb_stored, self.page.thumb_selected = str(path), True

    def evaluate(self, js, *a):
        self._one().selected = "select()" in js


class FakeSpotify:
    """Screens: episodes -> wizard (upload) -> uploading -> details [-> review] -> done."""

    def __init__(self, *, logged_in=True, schedule_on="details", date_inputs="split", upload_polls=2,
                 upload_error=None, browser_tz="America/Los_Angeles", explicit=False, cover_input=True,
                 crop_dialog=True, two_new_links=False, final_label="Schedule", draft_button=True,
                 mangle_title=False, auto_advance=True, post_click="done", unseen_next=False, desc_ok=True,
                 delete_button=True, clock=None, drift=None, list_href=True, alert_text=None,
                 raise_after_click=False, transient_links=0, draft_on="details", art_changes=True, untitled_draft=False,
                 resume_row_text="Untitled\nDraft", resume_has_title=False, thumb_list=True, thumb_stored=False, thumb_dialog=True, thumb_takes=True, thumb_extra_delete=False, thumb_lost_on_schedule=False, thumb_lists_on_schedule=1, review_summary=False, upload_continues=0, draft_autosave=False, resume_state="upload", attached_title="", continues_text="Uploading ({pct}%) About 5 seconds remaining", row_status=None, dup_rows=False, body_extra=""):
        self.logged_in, self.schedule_on, self.date_inputs = logged_in, schedule_on, date_inputs
        self.upload_error, self.browser_tz, self.cover_input = upload_error, browser_tz, cover_input
        self.crop_dialog, self.two_new_links, self.final_label = crop_dialog, two_new_links, final_label
        self.draft_button, self.mangle_title, self.auto_advance = draft_button, mangle_title, auto_advance
        self.post_click, self.unseen_next, self.desc_ok = post_click, unseen_next, desc_ok
        self.delete_button, self.clock, self.drift = delete_button, clock, drift
        self.list_href, self.alert_text, self.raise_after_click = list_href, alert_text, raise_after_click
        self.row_status, self.dup_rows, self.body_extra = row_status, dup_rows, body_extra
        self.transient_links, self.element_calls = transient_links, 0
        self.art_changes, self.untitled_draft, self.resume_row_text = art_changes, untitled_draft, resume_row_text
        self.resume_has_title, self.review_summary, self.upload_continues = resume_has_title, review_summary, upload_continues
        self.continues_text = continues_text
        self.resume_state, self.attached_title = resume_state, attached_title
        self.draft_autosave = draft_autosave
        self.art_src = "blob:old-art"
        self.thumb_list, self.thumb_dialog, self.thumb_takes = thumb_list, thumb_dialog, thumb_takes
        self.thumb_extra_delete, self.thumb_lost_on_schedule = thumb_extra_delete, thumb_lost_on_schedule
        self.thumb_lists_on_schedule = thumb_lists_on_schedule
        self.thumb_stored = "old" if thumb_stored else None  # the image in the first slot
        self.thumb_selected = False
        self.thumb_dialog_open = False
        self.thumb_in = El(kind="file")
        self.polls_at_thumb = None
        self.title_text = "Episode 46 | Jenny White | Strategic Account Director at Televerde"
        self.polls_at_final = None
        self.final_clicked = None
        self.draft_on = draft_on
        self.url = "about:blank"
        self.screen = "blank"
        self.focus = None
        self.clicks, self.fills, self.uploads, self.gotos = [], [], [], []
        self.polls_left = upload_polls
        self.crop_open = False
        self.schedule_mode = False
        self.submitted = None
        self.keyboard = Keyboard(self)
        self.title = El(kind="text")
        self.epnum, self.season = El(kind="number"), El(kind="number", value="1")
        self.desc = El(kind="textarea")
        self.explicit_cb = El(kind="checkbox", checked=explicit)
        self.date, self.time, self.dtl = El(kind="date"), El(kind="time"), El(kind="datetime-local")
        self.cover = El(kind="file")
        self.upload_in = El(kind="file")

    # -- page API used by the driver ------------------------------------------------
    def goto(self, url):
        self.gotos.append(url)
        self.url = url
        self.screen = "episodes" if self.logged_in else "login"
        if url.endswith(f"/episode/{DRAFT_ID}/wizard"):
            self.screen = "resume_wizard"
            if self.resume_state == "attached":  # live: media from an earlier run is attached, wizard opens at Details
                self.screen = "details"
                self.title.value = self.attached_title
        if not self.logged_in:
            self.url = "https://accounts.spotify.com/login"

    def evaluate(self, js, *a):
        if "Intl" in js:
            return self.browser_tz
        if "Episode art" in js:
            return self.art_src
        if "DRAFT_ROW" in js:
            return self.resume_row_text if (self.untitled_draft and a and a[0] == DRAFT_ID) else None
        return f"/pod/show/{SHOW}/episode/{EP_ID}/details" if self.list_href and self._rows() else None

    def _rows(self):
        if self.screen != "episodes" or not self.submitted or self.post_click != "episodes":
            return []
        status = self.row_status or ("Scheduled" if self.submitted == "scheduled" else "Draft")
        row = (self.title.value, status)
        return [row, row] if self.dup_rows else [row]

    def locator(self, sel):
        return Loc(self, sel)

    def expect_file_chooser(self):
        page = self

        class Chooser:
            def set_files(self_, path):
                page.uploads.append(("filechooser", str(path)))
                page.crop_open = page.crop_dialog
                if page.art_changes:
                    page.art_src = "blob:new-art"

        class Ctx:
            value = Chooser()

            def __enter__(self_):
                return self_

            def __exit__(self_, *a):
                return False
        return Ctx()

    def inner_text(self, sel):
        assert sel == "body"
        if self.raise_after_click and self.final_clicked:
            raise RuntimeError("Target page, context or browser has been closed")
        if self.screen == "episodes":
            extra = [("Untitled", "Draft")] if self.untitled_draft else []
            if getattr(self, "existing_title_row", False):
                extra.append((self.title_text, "Published"))
            rows = "".join(f"{t}\n\t\n{st}\n\t\n12/8/26\n" for t, st in extra + self._rows())
            return f"Episodes\nTitle\nStatus\nDate\n{rows}{self.body_extra}"
        if self.screen == "uploading":
            if self.upload_error:
                return self.upload_error
            self.polls_left -= 1
            if self.polls_left <= 0 and self.auto_advance:
                self.screen = "details"
                self.url = f"https://creators.spotify.com/pod/show/{SHOW}/episode/wizard"
            return f"Uploading your episode {max(0, 100 - self.polls_left)}% {self.body_extra}"
        if self.screen == "details" and self.upload_continues > 0:
            self.upload_continues -= 1
            return f"Details {self.continues_text.format(pct=100 - self.upload_continues)} {self.body_extra}"
        summary = f" {self.title.value} {self.desc.value} " if self.screen == "review" and self.review_summary else ""
        if self.screen == "review" and self.draft_autosave:
            summary = f" Review and publish {self.title.value} {self.desc.value} "
        return f"screen {self.screen}{summary} {self.post_text if self.screen == 'done' else ''} {self.body_extra}"

    @property
    def post_text(self):
        return f"Your episode is {self.submitted}" if self.submitted else ""

    def set_description(self, page, html):
        assert page is self
        self.desc.value = html if self.desc_ok else html + "?"

    def content(self):
        return f"<html>{self.screen}</html>"

    def screenshot(self, path=None, **kw):
        if path:
            open(path, "wb").write(b"png")

    # -- screens ----------------------------------------------------------------------
    def _go(self, screen):
        def f():
            self.screen = screen
        return f

    def _next(self):
        def f():
            self.screen = "review"
            if self.draft_autosave:  # live: Next saves the draft; the Review step has only Back and Publish
                self.submitted = "saved as a draft"
        return f

    def _thumb_block(self):
        """Live 2026-12-07: #thumbnail-list holds either the stored image (with the only Delete button) or an Upload
        tile with its own input#uploadAreaInput; Delete opens a Cancel/Delete dialog."""
        if not self.thumb_list:
            return {}
        lst = "#thumbnail-list "
        lists = self.thumb_lists_on_schedule if self.schedule_mode else 1
        els = {"#thumbnail-list": [El(kind="div") for _ in range(lists)],
               lst + "button[aria-label^=Thumbnail]": [El(), El()]}
        if self.thumb_stored:
            def ask():
                self.thumb_dialog_open = self.thumb_dialog
            trash = El("", attrs={"aria-label": "Delete"}, on_click=ask)
            els[lst + "img[alt='Uploaded thumbnail']"] = [El(kind="img")]
            els[lst + "button[aria-label=Delete]"] = [trash, trash] if self.thumb_extra_delete else [trash]
            if self.thumb_selected:
                els[lst + "[aria-checked=true] img[alt='Uploaded thumbnail']"] = [El(kind="img")]
        else:
            els[lst + "input#uploadAreaInput"] = [self.thumb_in]
        if self.thumb_dialog_open:
            def delete():
                self.thumb_stored, self.thumb_selected, self.thumb_dialog_open = None, False, False
            els[up.THUMB_CONFIRM] = [El("Delete", on_click=delete)]
        return els

    def _toggle_schedule(self):
        if self.thumb_lost_on_schedule:
            self.thumb_selected = False
        self.schedule_mode = True
        if self.drift == "title":  # the page rewrites a field after the driver verified it
            self.title.value += "x"
        if self.drift == "desc":
            self.desc.value += "x"

    def _toggle_explicit(self):
        self.explicit_cb.checked = not self.explicit_cb.checked

    def _final(self, what):
        def f():
            self.polls_at_final = self.upload_continues
            self.submitted = what
            self.final_clicked = what
            if self.post_click == "redirect":  # auth redirect: nothing was created
                self.submitted = None
                self.screen = "login"
                self.url = "https://accounts.spotify.com/login"
            elif self.post_click == "done":
                self.screen = "done"
                self.url = f"https://creators.spotify.com/pod/show/{SHOW}/episode/{EP_ID}/details"
            elif self.post_click == "episodes":
                self.screen = "episodes"
                self.url = f"https://creators.spotify.com/pod/show/{SHOW}/episodes"
            else:  # nothing visible happened
                self.submitted = None
        return f

    def _schedule_block(self):
        els = {up.SCHED_RADIO: [El(kind="radio", checked=self.schedule_mode)],
               up.SCHED_LABEL: [El("Schedule", kind="label", on_click=self._toggle_schedule)]}
        if self.schedule_mode:
            if self.date_inputs == "split":
                els[up.DATE_INPUT], els[up.TIME_INPUT] = [self.date], [self.time]
            elif self.date_inputs == "datetime":
                els[up.DATETIME_INPUT] = [self.dtl]
            else:  # a custom picker the driver does not know
                els['input[type="text"][name="publishDate"]'] = [El(kind="text")]
        return els

    def elements(self):
        s = self.screen
        if s == "episodes":
            def link(visible=True):
                return El("New episode", kind="a", on_click=self._go("wizard"), visible=visible)
            self.element_calls += 1
            twice = self.two_new_links or self.element_calls <= self.transient_links  # live: a render glitch
            main_links = [link(False), link(), link()] if twice else [link(False), link()]
            # live: the sidebar "Create" button is a second visible link to the same wizard href, outside <main>
            els = {up.NEW_EPISODE_ANY: main_links,
                   'a[href$="/episode/wizard"]': main_links + [link()]}
        elif s == "wizard":
            els = {up.FILE_INPUT: [self.upload_in]}
        elif s == "resume_wizard":
            els = {up.FILE_INPUT: [self.upload_in]}
            if self.resume_has_title:
                self.title.value = "Old title"
                els[up.TITLE] = [self.title]
        elif s == "uploading":
            els = {up.ALERT: [El(self.alert_text, kind="alert")]} if self.alert_text else {}
            els |= {up.NEXT: [El("Next", on_click=self._go("details"))]} if self.unseen_next else {}
        elif s == "details":
            if self.resume_state != "attached":
                self.title.value = self.title.value or "episode46_final"
            els = {up.TITLE: [self.title], up.SEASON: [self.season], up.EPNUM: [self.epnum],
                   up.DESC_TEXTAREA: [self.desc], up.EXPLICIT: [self.explicit_cb],
                   up.EXPLICIT_LABEL: [El("No", kind="label", on_click=self._toggle_explicit)]}
            if self.resume_state == "attached":  # live: "Upload new file" reuses the upload input id on Details
                els[up.FILE_INPUT] = [self.upload_in]
            if self.cover_input:
                els[up.COVER_CHANGE] = [El("Change")]
            if self.crop_open:
                els[up.CROP_FINISH] = [El("Save", on_click=lambda: setattr(self, "crop_open", False))]
            if self.schedule_on == "details":
                els.update(self._schedule_block())
                if self.schedule_mode:
                    els[up.FINAL_SCHEDULE] = [El(self.final_label, on_click=self._final("scheduled"))]
                else:
                    els[up.NEXT] = [El("Next", on_click=self._next())]
            else:
                els[up.NEXT] = [El("Next", on_click=self._next())]
            if self.draft_button and self.draft_on == "details":
                els[up.SAVE_DRAFT] = [El("Save as draft", on_click=self._final("saved as a draft"))]
            if self.delete_button:
                els['button[aria-label="Delete"]'] = [El("Delete")]
            els.update(self._thumb_block())
        elif s == "review":
            els = {}
            if self.schedule_on == "review":
                els.update(self._schedule_block())
            if self.draft_autosave:
                els['button:text-is("Publish")'] = [El("Publish")]
                els['button:text-is("Back")'] = [El("Back")]
                return els
            els[up.FINAL_SCHEDULE] = [El(self.final_label, on_click=self._final("scheduled"))]
            if self.draft_button:
                els[up.SAVE_DRAFT] = [El("Save as draft", on_click=self._final("saved as a draft"))]
        else:
            els = {}
        return els
