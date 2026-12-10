import hashlib, subprocess, sys, pathlib
repo = pathlib.Path("/Users/ctindel/src/softwareinblue.com-wt-spotup")
D="scripts/podcast_lib/spotify_cloak_upload.py"
L="scripts/podcast_lib/spotify_profile_lock.py"
S="scripts/podcast_lib/release/steps.py"
M = [
 ("F-1 leaving the wizard is success", D, 'if states != [want]:', 'if False:'),
 ("F-1 duplicate rows accepted", D, 'if states != [want]:', 'if want not in states:'),
 ("F-14 post-click exception propagates", D, '        except Exception as e:\n            self.stop(f"{UNPROVEN}; {type(e)', '        except Exception as e:\n            raise  # (f"{UNPROVEN}; {type(e)'),
 ("F-2 DST gap accepted", D, 'if first.astimezone(timezone.utc).astimezone(EASTERN).replace(tzinfo=None) != wall:', 'if False:'),
 ("F-2 DST fold accepted", D, 'if first.utcoffset() != second.utcoffset():\n                raise ValueError(f"{s} is ambiguous', 'if False:\n                raise ValueError(f"{s} is ambiguous'),
 ("F-2 fold in the form zone accepted", D, 'if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():', 'if False:'),
 ("F-19 own parser instead of engine", D, 'dt = parse_publish_time(value)', 'dt = datetime.fromisoformat(str(value).strip()).replace(tzinfo=EASTERN)'),
 ("F-3 predictable /tmp default", D, 'return Path.home() / ".config" / "sib-spotify" / "stops"', 'return Path("/tmp/spotify_upload_stops")'),
 ("F-3 stop dir not 0700", D, 'd = private_dir(self.stop_dir)', 'd = self.stop_dir; d.mkdir(parents=True, exist_ok=True)'),
 ("F-3 symlinked dir followed", D, 'if self.stop_dir.is_symlink():', 'if False:'),
 ("F-3 no scrub", D, 'return "\\n".join(EMAIL.sub("<email>", redact(line)) for line in text.splitlines())', 'return text'),
 ("F-5 no description length check", D, 'if (problem := description_problem(spec.description_html)):', 'if False:'),
 ("F-6 no lock in main", D, 'with profile_lock(LOCK_PATH), open_page(True) as page:\n            result', 'with open_page(True) as page:\n            result'),
 ("F-4 readback skipped after Next", D, 'elif self.advanced:\n                self.stop(f"readback refused: the {what}', 'elif False:\n                self.stop(f"readback refused: the {what}'),
 ("F-15 bare error word stops", D, 'r"upload failed|couldn.t upload', 'r"error|upload failed|couldn.t upload'),
 ("F-12 gate after browser launch", D, '            check_schedule_gate(publish_at, now())\n', '            pass\n'),
 ("F-20 generic handler narrowed", D, '    except Exception as e:  # a Playwright timeout', '    except KeyError as e:  # a Playwright timeout'),
 ("F-17 no blocked mapping", S, 'blocked_rc=_spotify_blocked_rc(ctx))', 'blocked_rc=None)'),
 ("F-17 exit code mismatch", L, 'EXIT_NOT_LOGGED_IN = 75', 'EXIT_NOT_LOGGED_IN = 74'),
 ("F-6 lock not exclusive", L, 'fcntl.LOCK_EX | fcntl.LOCK_NB', 'fcntl.LOCK_SH | fcntl.LOCK_NB'),
]
tests = ["tests/test_spotify_cloak_upload.py", "tests/test_release_steps.py"]
killed = 0
for name, rel, a, b in M:
    f = repo/rel
    orig = f.read_bytes(); h = hashlib.sha256(orig).hexdigest()
    try:
        src = orig.decode()
        assert src.count(a) == 1, f"pattern for {name!r} matches {src.count(a)}"
        f.write_text(src.replace(a, b))
        r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", *tests], cwd=repo, capture_output=True, text=True)
        ok = r.returncode != 0
        killed += ok
        print(("KILLED  " if ok else "SURVIVED"), name)
    finally:
        f.write_bytes(orig)
    assert hashlib.sha256(f.read_bytes()).hexdigest() == h, "restore hash mismatch " + rel
print(f"{killed}/{len(M)} killed; every restore hash verified")
