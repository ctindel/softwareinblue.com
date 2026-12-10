import hashlib, subprocess, sys, pathlib
repo = pathlib.Path("/Users/ctindel/src/softwareinblue.com-wt-spotup")
f = repo/"scripts/podcast_lib/spotify_cloak_upload.py"
orig = f.read_bytes(); h = hashlib.sha256(orig).hexdigest()
M = [
 ("naive publish_at as UTC", 'dt = dt.replace(tzinfo=EASTERN)', 'dt = dt.replace(tzinfo=timezone.utc)'),
 ("gate allows past", 'if publish_at <= now:', 'if False:'),
 ("gate lead 1 min", 'MIN_LEAD = timedelta(minutes=10)', 'MIN_LEAD = timedelta(minutes=1)'),
 ("gate off at final click", 'check_schedule_gate(spec.publish_at, self.now())  # computed now', 'pass  # computed now'),
 ("forbidden regex drops publish", 'r"delet|remov|discard|publish"', 'r"delet|remov|discard"'),
 ("final label check removed", 'if label not in allowed:', 'if False:'),
 ("explicit not forced off", 'if box.is_checked():', 'if False:'),
 ("schedule typed in eastern not browser tz", 'local = when.astimezone(ZoneInfo(tz_name))', 'local = when.astimezone(EASTERN)'),
 ("description readback skipped", 'if got != spec.description_html:\n            self.stop("description did not stick', 'if False:\n            self.stop("description did not stick'),
 ("title readback skipped", 'if got != value:\n            self.stop(f"{what} did not stick', 'if False:\n            self.stop(f"{what} did not stick'),
 ("progress every poll", 'now - self.last_progress >= PROGRESS_EVERY', 'True'),
 ("no 90 min timeout", 'if self.now() >= self.deadline:', 'if False:'),
 ("draft mode schedules too", 'if spec.publish_at is not None and self.sched is None and self.count(SCHED_RADIO) == 1:', 'if self.sched is None and self.count(SCHED_RADIO) == 1:'),
 ("unique-match relaxed", 'if n != 1:\n            self.stop(f"expected exactly one', 'if n < 1:\n            self.stop(f"expected exactly one'),
 ("login check ignored", 'and self.count(NEW_EPISODE) >= 1', 'or True'),
 ("season always typed", 'if spec.season is not None:', 'if True:'),
 ("no stop page save", 'txt.write_text(f"url: {self.page.url}\\n\\n{self.page.inner_text(\'body\')}\\n")', 'pass'),
 ("final readback title skipped", 'if self.count(TITLE) == 1 and self.page.locator(TITLE).input_value() != spec.title:', 'if False:'),
 ("final readback desc skipped", 'if self.count(DESC_TEXTAREA) == 1 and self.page.locator(DESC_TEXTAREA).input_value() != spec.description_html:', 'if False:'),
 ("click schedule without schedule control", 'if spec.publish_at is not None and self.sched is None:\n                    self.stop("found', 'if False:\n                    self.stop("found'),
 ("unconfirmed treated as success", 'else:\n            self.stop("the final button was clicked', 'else:\n            pass  # self.stop("the final button was clicked'),
]
killed = 0
try:
    for name, a, b in M:
        src = orig.decode()
        assert src.count(a) == 1, f"pattern for {name!r} matches {src.count(a)}"
        f.write_text(src.replace(a, b))
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "tests/test_spotify_cloak_upload.py"], cwd=repo, capture_output=True, text=True)
        ok = r.returncode != 0
        killed += ok
        print(("KILLED  " if ok else "SURVIVED"), name)
finally:
    f.write_bytes(orig)
assert hashlib.sha256(f.read_bytes()).hexdigest() == h, "restore hash mismatch"
print(f"{killed}/{len(M)} killed; restore hash verified {h[:12]}")
