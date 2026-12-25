"""Cutaway art is re-render source material: a clip timeline whose Loaders point at a temp or scratchpad folder
renders black once that folder is cleaned (Ep 46: 146 PNGs lost). These tests pin the rule that every Loader path
resolves to a file under Episode<N>/editor/source/cutaways/, is listed in the manifest with the right hash, and has a
NAS (and optionally Drive) copy."""
from __future__ import annotations

import hashlib
import json
import os

import pytest

from scripts.podcast_lib import cutaway_check as cc


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _make(root, ep, rel, data=b"png"):
    p = root / f"Episode{ep}" / "editor" / "source" / "cutaways" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def _manifest(root, ep, rows):
    d = root / f"Episode{ep}" / "editor" / "source" / "cutaways"
    lines = [",".join(cc.MANIFEST_COLUMNS)]
    for clip, file, data in rows:
        lines.append(f"{clip},{file},1.0,3.0,{_sha(data)},{len(data)},generated,prompt")
    (d / cc.MANIFEST_NAME).write_text("\n".join(lines) + "\n")


def _sync_manifest(arc, nas, name=None):
    src = arc / "Episode46/editor/source/cutaways" / cc.MANIFEST_NAME
    dst = nas / "Episode46/editor/source/cutaways" / (name or cc.MANIFEST_NAME)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src.read_bytes())


@pytest.fixture
def world(tmp_path):
    arc, nas = tmp_path / "arc", tmp_path / "nas"
    p = _make(arc, 46, "c1/cut_C1_01.png")
    _make(nas, 46, "c1/cut_C1_01.png")
    _manifest(arc, 46, [(1, "c1/cut_C1_01.png", b"png")])
    _sync_manifest(arc, nas)
    return arc, nas, p


def test_clean_archive_passes(world):
    arc, nas, p = world
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


@pytest.mark.parametrize("bad", [
    "/private/tmp/claude-501/x/scratchpad/viral/c1/cut/cut_C1_img.png",
    "/tmp/cut.png",
    "/var/folders/ab/T/cut.png",
    "/Users/me/scratchpad/cut.png",
])
def test_temp_or_scratchpad_path_fails_even_if_the_file_exists(world, bad):
    arc, nas, _ = world
    problems = cc.check(46, [bad], arc, nas_root=nas)
    assert any("temp or scratchpad" in x for x in problems)


def test_path_outside_the_archive_cutaways_dir_fails(world, tmp_path):
    arc, nas, _ = world
    other = tmp_path / "elsewhere" / "cut.png"
    other.parent.mkdir()
    other.write_bytes(b"png")
    assert any("not under" in x for x in cc.check(46, [str(other)], arc, nas_root=nas))


def test_other_episodes_cutaways_dir_is_not_accepted(world):
    arc, nas, _ = world
    p = _make(arc, 47, "c1/a.png")
    assert any("not under" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_missing_file_fails(world):
    arc, nas, p = world
    p.unlink()
    assert any("missing" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_missing_nas_copy_fails(world):
    arc, nas, p = world
    (nas / "Episode46/editor/source/cutaways/c1/cut_C1_01.png").unlink()
    assert any("NAS" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_nas_copy_with_different_hash_fails(world):
    arc, nas, p = world
    (nas / "Episode46/editor/source/cutaways/c1/cut_C1_01.png").write_bytes(b"other")
    assert any("NAS" in x and "differs" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_drive_copy_checked_only_when_a_drive_root_is_given(world, tmp_path):
    arc, nas, p = world
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []
    problems = cc.check(46, [str(p)], arc, nas_root=nas, drive_root=tmp_path / "drive")
    assert any("Drive" in x for x in problems)


def test_file_not_in_manifest_fails(world):
    arc, nas, _ = world
    q = _make(arc, 46, "c1/extra.png")
    _make(nas, 46, "c1/extra.png")
    assert any("manifest" in x for x in cc.check(46, [str(q)], arc, nas_root=nas))


def test_manifest_hash_mismatch_fails(world):
    arc, nas, p = world
    p.write_bytes(b"changed")
    assert any("sha256" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_missing_manifest_fails(world):
    arc, nas, p = world
    (arc / "Episode46/editor/source/cutaways" / cc.MANIFEST_NAME).unlink()
    assert any("manifest" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_empty_loader_list_is_not_a_pass(world):
    arc, nas, _ = world
    assert cc.check(46, [], arc, nas_root=nas)


def test_cli_exit_codes_and_loader_json_shapes(world, tmp_path, capsys):
    arc, nas, p = world
    f = tmp_path / "loaders.json"
    f.write_text(json.dumps([{"timeline": "SIB_E46_clip1V", "path": str(p)}]))
    args = ["--episode", "46", "--loaders", str(f), "--archive-root", str(arc), "--nas-root", str(nas)]
    assert cc.main(args) == 0
    f.write_text(json.dumps([{"timeline": "SIB_E46_clip1V", "path": "/tmp/x.png"}]))
    assert cc.main(args) == 1
    assert "SIB_E46_clip1V" in capsys.readouterr().out


# ---- path handling: pins the resolve()-based prefix check and the read-only claim in cutaway_check.py ----

CUT = "Episode46/editor/source/cutaways"


def test_symlink_inside_cutaways_pointing_outside_fails(world, tmp_path):
    arc, nas, _ = world
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"png")
    link = arc / CUT / "c1" / "evil.png"
    link.symlink_to(outside)
    assert any("not under" in x for x in cc.check(46, [str(link)], arc, nas_root=nas))


def test_dotdot_escape_fails(world, tmp_path):
    arc, nas, _ = world
    outside = arc / "Episode46" / "editor" / "source" / "other.png"
    outside.write_bytes(b"png")
    sneaky = str(arc / CUT / "c1" / ".." / ".." / "other.png")
    assert any("not under" in x for x in cc.check(46, [sneaky], arc, nas_root=nas))


def test_dotdot_that_stays_inside_passes(world):
    arc, nas, _ = world
    inside = str(arc / CUT / "c1" / ".." / "c1" / "cut_C1_01.png")
    assert cc.check(46, [inside], arc, nas_root=nas) == []


def test_symlinked_cutaways_dir_is_bad_input(world, tmp_path):
    arc, nas, _ = world
    real = tmp_path / "real_cutaways"
    (arc / CUT).rename(real)
    (arc / CUT).symlink_to(real)
    with pytest.raises(cc.BadInput, match="symlink"):
        cc.check(46, [str(arc / CUT / "c1" / "cut_C1_01.png")], arc, nas_root=nas)


def _snapshot(root):
    out = {}
    for dp, dn, fn in os.walk(root):
        for n in dn + fn:
            p = os.path.join(dp, n)
            st = os.lstat(p)
            body = open(p, "rb").read() if os.path.isfile(p) and not os.path.islink(p) else os.readlink(p) if os.path.islink(p) else None
            out[os.path.relpath(p, root)] = (st.st_mtime_ns, st.st_size, body)
    return out


def test_check_never_changes_the_archive_nas_or_drive(world, tmp_path):
    arc, nas, p = world
    drive = tmp_path / "drive"
    _make(drive, 46, "c1/cut_C1_01.png")
    _sync_manifest(arc, drive)
    extra = _make(arc, 46, "c1/extra.png")  # unlisted, so a failure path runs too
    before = [_snapshot(r) for r in (arc, nas, drive)]
    assert cc.check(46, [str(p)], arc, nas_root=nas, drive_root=drive) == []
    assert cc.check(46, [str(extra), "/tmp/x.png"], arc, nas_root=nas, drive_root=drive)
    assert [_snapshot(r) for r in (arc, nas, drive)] == before


# ---- bad input fails closed with exit 2 (documented in the module docstring) ----

def _cli(tmp_path, world, content):
    arc, nas, _ = world
    f = tmp_path / "l.json"
    f.write_text(content if isinstance(content, str) else json.dumps(content))
    return cc.main(["--episode", "46", "--loaders", str(f), "--archive-root", str(arc), "--nas-root", str(nas)])


@pytest.mark.parametrize("content", [
    "null", '{"path": "/x"}', '"just a string"', "42",
    '[{"timeline": "t"}]', "[null]", "[42]", '[{"path": 5}]', '[{"path": ""}]',
    '["' + "a" * 5000 + '"]',
    '["/x\u0000y"]',
    "not json",
])
def test_malformed_loaders_exit_2_with_a_fail_line_and_no_traceback(world, tmp_path, capsys, content):
    assert _cli(tmp_path, world, content) == 2
    assert "FAIL" in capsys.readouterr().out


def test_missing_loaders_file_exits_2(world, tmp_path, capsys):
    arc, nas, _ = world
    assert cc.main(["--episode", "46", "--loaders", str(tmp_path / "nope.json"), "--archive-root", str(arc)]) == 2


def test_symlinked_cutaways_dir_exits_2_from_the_cli(world, tmp_path, capsys):
    arc, nas, p = world
    real = tmp_path / "real_cutaways"
    (arc / CUT).rename(real)
    (arc / CUT).symlink_to(real)
    assert _cli(tmp_path, world, [str(p)]) == 2
    assert "FAIL" in capsys.readouterr().out


# ---- manifest size, clip folder, hash case ----

def _custom_manifest(arc, file, clip, sha, size):
    d = arc / CUT
    (d / cc.MANIFEST_NAME).write_text(
        ",".join(cc.MANIFEST_COLUMNS) + f"\n{clip},{file},1,3,{sha},{size},generated,p\n")


def test_manifest_size_mismatch_fails(world):
    arc, nas, p = world
    _custom_manifest(arc, "c1/cut_C1_01.png", 1, _sha(b"png"), 999)
    assert any("size" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_manifest_size_not_a_number_fails(world):
    arc, nas, p = world
    _custom_manifest(arc, "c1/cut_C1_01.png", 1, _sha(b"png"), "big")
    assert any("size" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_manifest_clip_must_match_the_c_folder(world):
    arc, nas, p = world
    _custom_manifest(arc, "c1/cut_C1_01.png", 2, _sha(b"png"), 3)
    assert any("clip" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_uppercase_sha256_in_the_manifest_is_accepted(world):
    arc, nas, p = world
    _custom_manifest(arc, "c1/cut_C1_01.png", 1, _sha(b"png").upper(), 3)
    _sync_manifest(arc, nas)
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


# ---- the manifest itself is hashed on the NAS and Drive: rsync --ignore-existing never refreshes it, so a newer
# manifest is added under a dated name next to the old one ----

def _nas_manifest(nas, name=cc.MANIFEST_NAME):
    return nas / CUT / name


def test_missing_nas_manifest_fails(world):
    arc, nas, p = world
    _nas_manifest(nas).unlink()
    assert any("manifest" in x and "NAS" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_stale_nas_manifest_fails(world):
    arc, nas, p = world
    _nas_manifest(nas).write_text("old\n")
    assert any("manifest" in x and "NAS" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_dated_nas_manifest_matching_the_archive_passes_beside_a_stale_one(world):
    arc, nas, p = world
    _nas_manifest(nas).write_text("old\n")
    _sync_manifest(arc, nas, "cutaways-manifest.20261225.csv")
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


def test_other_dated_name_pattern_is_not_a_manifest_copy(world):
    arc, nas, p = world
    _nas_manifest(nas).write_text("old\n")
    _sync_manifest(arc, nas, "cutaways-manifest-copy.csv")
    assert any("manifest" in x and "NAS" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


def test_drive_manifest_is_hashed_too(world, tmp_path):
    arc, nas, p = world
    drive = tmp_path / "drive"
    _make(drive, 46, "c1/cut_C1_01.png")
    assert any("manifest" in x and "Drive" in x for x in cc.check(46, [str(p)], arc, nas_root=nas, drive_root=drive))
    _sync_manifest(arc, drive, "cutaways-manifest.20261225.csv")
    assert cc.check(46, [str(p)], arc, nas_root=nas, drive_root=drive) == []


# ---- never a traceback: odd manifests and unreadable files end in a FAIL line and exit 1 or 2 ----

CUT = "Episode46/editor/source/cutaways"


def _raw_manifest(arc, data: bytes):
    (arc / CUT / cc.MANIFEST_NAME).write_bytes(data)


def _fails(world, capsys=None):
    arc, nas, p = world
    return cc.check(46, [str(p)], arc, nas_root=nas)


def test_short_manifest_row_is_a_failure_not_a_traceback(world):
    arc, nas, p = world
    _raw_manifest(arc, (",".join(cc.MANIFEST_COLUMNS) + "\n1,c1/cut_C1_01.png\n").encode())
    assert any("manifest" in x.lower() or "size" in x for x in _fails(world))


def test_non_utf8_manifest_is_a_failure_not_a_traceback(world):
    arc, nas, p = world
    _raw_manifest(arc, b"clip,file\n\xff\xfe\x80\n")
    assert any("manifest" in x for x in _fails(world))


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_unreadable_loader_file_is_a_failure_not_a_traceback(world):
    arc, nas, p = world
    p.chmod(0)
    try:
        assert any("unreadable" in x for x in _fails(world))
    finally:
        p.chmod(0o644)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_unreadable_manifest_is_a_failure_not_a_traceback(world):
    arc, nas, p = world
    m = arc / CUT / cc.MANIFEST_NAME
    m.chmod(0)
    try:
        assert any("manifest" in x for x in _fails(world))
    finally:
        m.chmod(0o644)


def test_bom_and_crlf_manifest_still_passes(world):
    arc, nas, p = world
    m = arc / CUT / cc.MANIFEST_NAME
    m.write_bytes(b"\xef\xbb\xbf" + m.read_bytes().replace(b"\n", b"\r\n"))
    _sync_manifest(arc, nas)
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


_HDR = ",".join(cc.MANIFEST_COLUMNS)
_FUZZ = [
    b"", b"\n", _HDR.encode(), (_HDR + "\n").encode(),
    (_HDR + "\n1\n").encode(), (_HDR + "\n1,c1/cut_C1_01.png\n").encode(),
    (_HDR + "\n1,c1/cut_C1_01.png,1,3,abc,3,g,p,extra,extra\n").encode(),
    (_HDR + "\n,,,,,,,\n").encode(),
    b"\xef\xbb\xbf" + (_HDR + "\r\n1,c1/cut_C1_01.png,1,3,x,3,g,p\r\n").encode(),
    (_HDR + "\n1,c1/cut_C1_01.png,1,3,x,3,g," + "a" * 300000 + "\n").encode(),
    (_HDR + '\n1,"c1/cut_C1_01.png,1,3\n').encode(),
    b"\x00\x00\x00", b"\xff\xfe", (_HDR + "\n1,c1/cut_C1_01.png,1,3,x,\x00,g,p\n").encode(),
]


@pytest.mark.parametrize("data", _FUZZ, ids=range(len(_FUZZ)))
def test_fuzzed_manifests_never_raise_and_exit_in_0_1_2(world, tmp_path, capsys, data):
    arc, nas, p = world
    _raw_manifest(arc, data)
    assert _cli(tmp_path, world, [str(p)]) in (0, 1, 2)
    assert "Traceback" not in capsys.readouterr().out


# ---- symlinked manifests are refused ----

def test_symlinked_archive_manifest_is_bad_input(world, tmp_path):
    arc, nas, p = world
    m = arc / CUT / cc.MANIFEST_NAME
    real = tmp_path / "real.csv"
    real.write_bytes(m.read_bytes())
    m.unlink()
    m.symlink_to(real)
    with pytest.raises(cc.BadInput, match="symlink"):
        cc.check(46, [str(p)], arc, nas_root=nas)


def test_symlinked_nas_manifest_copy_is_not_accepted(world, tmp_path):
    arc, nas, p = world
    m = _nas_manifest(nas)
    real = tmp_path / "real.csv"
    real.write_bytes(m.read_bytes())
    m.unlink()
    m.symlink_to(real)
    assert any("manifest" in x and "NAS" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))


# ---- a manifest changed twice in one day gets a dated name with a suffix ----

@pytest.mark.parametrize("name", ["cutaways-manifest.20261225-1430.csv", "cutaways-manifest.20261225-2.csv"])
def test_dated_copy_with_time_or_counter_suffix_is_accepted(world, name):
    arc, nas, p = world
    _nas_manifest(nas).write_text("old\n")
    _sync_manifest(arc, nas, name)
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


# ---- main() never raises: deep JSON nesting and lone surrogates (round 4) ----

class _AsciiOut:
    """A stdout that, like a C-locale terminal, cannot encode a lone surrogate."""
    def __init__(self):
        self.text = ""

    def write(self, s):
        s.encode("utf-8")
        self.text += s
        return len(s)

    def flush(self):
        pass


@pytest.mark.parametrize("content", [
    "[" * 100000,
    "[" * 100000 + "]" * 100000,
    '["\\ud800/x"]',
    '[{"timeline": "\\udc00", "path": "/tmp/\\ud800/x"}]',
    '["' + "\\ud800" * 3 + '"]',
])
def test_deep_nesting_and_lone_surrogates_reach_main_and_exit_in_1_or_2(world, tmp_path, monkeypatch, content):
    out = _AsciiOut()
    monkeypatch.setattr("sys.stdout", out)
    assert _cli(tmp_path, world, content) in (1, 2)
    assert "FAIL" in out.text


def test_the_safety_net_is_what_catches_unforeseen_errors(world, tmp_path, monkeypatch, capsys):
    """If check() ever raises something unforeseen, main still ends with exit 2 and a FAIL line; remove the net and this fails."""
    def boom(*a, **k):
        raise RecursionError("deep")
    monkeypatch.setattr(cc, "check", boom)
    assert _cli(tmp_path, world, []) == 2
    assert "FAIL bad input" in capsys.readouterr().out


# ---- the archive manifest is the NEWEST copy: add-only means a changed manifest is saved under a dated name next to
# the old one (Ep 46: old-schema cutaways-manifest.csv plus a corrected cutaways-manifest.20261225-0253.csv) ----

_OLD_SCHEMA = b"file,sha256\nc1/cut_C1_01.png,abc\n"


def test_newest_dated_archive_manifest_wins_over_an_old_schema_plain_one(world):
    arc, nas, p = world
    d = arc / CUT
    good = (d / cc.MANIFEST_NAME).read_bytes()
    (d / cc.MANIFEST_NAME).write_bytes(_OLD_SCHEMA)
    (d / "cutaways-manifest.20261225-0253.csv").write_bytes(good)
    (nas / CUT / "cutaways-manifest.20261225-0253.csv").write_bytes(good)
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


def test_plain_name_alone_is_still_the_archive_manifest(world):
    arc, nas, p = world
    assert [f.name for f in (arc / CUT).glob("cutaways-manifest*")] == [cc.MANIFEST_NAME]
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


def test_bad_newest_archive_manifest_fails_naming_it_even_if_an_older_one_is_good(world):
    arc, nas, p = world
    (arc / CUT / "cutaways-manifest.20261225.csv").write_bytes(_OLD_SCHEMA)
    problems = cc.check(46, [str(p)], arc, nas_root=nas)
    assert any("cutaways-manifest.20261225.csv" in x and "lacks columns" in x for x in problems)


# oldest first; the last name is the newest.
_ORDERS = [
    ["cutaways-manifest.csv", "cutaways-manifest.20261225.csv"],
    ["cutaways-manifest.20261224-2359.csv", "cutaways-manifest.20261225.csv"],
    ["cutaways-manifest.20261225.csv", "cutaways-manifest.20261225-2.csv"],
    ["cutaways-manifest.20261225-2.csv", "cutaways-manifest.20261225-10.csv"],  # numeric, not lexical
    ["cutaways-manifest.20261225-2.csv", "cutaways-manifest.20261225-0253.csv"],
    ["cutaways-manifest.20261225-0253.csv", "cutaways-manifest.20261225-1430.csv"],
    ["cutaways-manifest.20261225-0900.csv", "cutaways-manifest.20261226.csv"],
]


@pytest.mark.parametrize("order", _ORDERS)
def test_dated_ordering_newest_good_older_bad_passes(world, order):
    arc, nas, p = world
    d = arc / CUT
    good = (d / cc.MANIFEST_NAME).read_bytes()
    (d / cc.MANIFEST_NAME).unlink()
    for name in order[:-1]:
        (d / name).write_bytes(_OLD_SCHEMA)
    (d / order[-1]).write_bytes(good)
    (nas / CUT / order[-1]).write_bytes(good)
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


@pytest.mark.parametrize("order", _ORDERS)
def test_dated_ordering_newest_bad_older_good_fails_naming_the_newest(world, order):
    arc, nas, p = world
    d = arc / CUT
    good = (d / cc.MANIFEST_NAME).read_bytes()
    (d / cc.MANIFEST_NAME).unlink()
    for name in order[:-1]:
        (d / name).write_bytes(good)
    (d / order[-1]).write_bytes(_OLD_SCHEMA)
    problems = cc.check(46, [str(p)], arc, nas_root=nas)
    assert any(order[-1] in x and "lacks columns" in x for x in problems)


def test_nas_must_match_the_newest_archive_manifest_not_the_plain_one(world):
    arc, nas, p = world
    d = arc / CUT
    newer = (d / cc.MANIFEST_NAME).read_bytes() + b"\n"  # same rows, different bytes -> different sha256
    (d / "cutaways-manifest.20261225.csv").write_bytes(newer)
    # the NAS still holds only the plain-name copy of the OLD manifest: stale against the newest
    assert any("manifest" in x and "NAS" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))
    (nas / CUT / "cutaways-manifest.20261225.csv").write_bytes(newer)
    assert cc.check(46, [str(p)], arc, nas_root=nas) == []


def test_nas_and_drive_copy_of_the_newest_under_plain_or_dated_name_passes(world, tmp_path):
    arc, nas, p = world
    d = arc / CUT
    newer = (d / cc.MANIFEST_NAME).read_bytes() + b"\n"
    (d / "cutaways-manifest.20261225-0253.csv").write_bytes(newer)
    drive = tmp_path / "drive"
    _make(drive, 46, "c1/cut_C1_01.png")
    (nas / CUT / cc.MANIFEST_NAME).write_bytes(newer)
    (drive / CUT / "cutaways-manifest.20261225.csv").write_bytes(newer)
    assert cc.check(46, [str(p)], arc, nas_root=nas, drive_root=drive) == []


def test_symlinked_newest_archive_manifest_is_bad_input(world, tmp_path):
    arc, nas, p = world
    real = tmp_path / "real.csv"
    real.write_bytes((arc / CUT / cc.MANIFEST_NAME).read_bytes())
    (arc / CUT / "cutaways-manifest.20261225.csv").symlink_to(real)
    with pytest.raises(cc.BadInput, match="symlink"):
        cc.check(46, [str(p)], arc, nas_root=nas)


def test_loader_rows_are_checked_against_the_newest_manifest(world):
    arc, nas, p = world
    d = arc / CUT
    # the newest lists the PNG with a wrong hash: the old plain manifest must not rescue it
    new = d / "cutaways-manifest.20261225.csv"
    new.write_text(",".join(cc.MANIFEST_COLUMNS) + f"\n1,c1/cut_C1_01.png,1,3,{'0' * 64},3,generated,p\n")
    (nas / CUT / new.name).write_bytes(new.read_bytes())
    assert any("sha256 differs" in x for x in cc.check(46, [str(p)], arc, nas_root=nas))
