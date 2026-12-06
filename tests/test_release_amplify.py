from __future__ import annotations

from datetime import timedelta

from scripts.podcast_lib.release.amplify import decide_trigger
from tests.release_fakes import T0

READY = T0                       # Anchor feed first contained the episode
PUSHED = T0 + timedelta(seconds=30)


def _job(job_id, status, started, commit="abc"):
    return {"jobId": job_id, "status": status, "startTime": started.isoformat(), "commitId": commit}


def _decide(jobs, now, pushed=PUSHED, head="abc"):
    return decide_trigger(jobs, head_sha=head, pushed_at=pushed, anchor_ready_at=READY, now=now)


def test_adopts_the_auto_build_of_our_commit():
    d = _decide([_job("101", "RUNNING", PUSHED + timedelta(seconds=5))], PUSHED + timedelta(seconds=20))
    assert (d.action, d.job_id) == ("adopt", "101")


def test_never_adopts_a_build_that_started_before_anchor_had_the_episode():
    """Such a build fetched a feed without the episode; the Podtrac file would be stale."""
    old = _job("100", "SUCCEED", READY - timedelta(minutes=5))
    d = _decide([old], PUSHED + timedelta(minutes=10))
    assert d.action == "start"


def test_waits_briefly_for_the_auto_build_instead_of_double_building():
    d = _decide([], PUSHED + timedelta(seconds=60))
    assert d.action == "wait"


def test_starts_a_build_when_no_auto_build_showed_up():
    """Covers auto-build off, or a push that only touched ignored paths."""
    d = _decide([], PUSHED + timedelta(seconds=121))
    assert d.action == "start"


def test_starts_immediately_when_nothing_was_pushed():
    d = _decide([], T0 + timedelta(seconds=1), pushed=None)
    assert d.action == "start"


def test_failed_or_cancelled_jobs_are_not_adopted():
    jobs = [_job("101", "FAILED", PUSHED + timedelta(seconds=5)),
            _job("102", "CANCELLED", PUSHED + timedelta(seconds=6))]
    assert _decide(jobs, PUSHED + timedelta(seconds=200)).action == "start"


def test_adopts_a_manual_release_job_started_after_the_push():
    """A RELEASE job has no commit id of ours but builds branch HEAD."""
    d = _decide([_job("103", "PENDING", PUSHED + timedelta(seconds=90), commit="HEAD")],
                PUSHED + timedelta(seconds=100))
    assert (d.action, d.job_id) == ("adopt", "103")


def test_job_of_another_commit_from_before_our_push_is_not_adopted():
    other = _job("99", "RUNNING", PUSHED - timedelta(seconds=10), commit="zzz")
    assert _decide([other], PUSHED + timedelta(seconds=200)).action == "start"


def test_a_build_the_user_gave_up_on_is_never_adopted_again():
    d = decide_trigger([_job("100", "RUNNING", PUSHED + timedelta(seconds=5))], head_sha="abc", pushed_at=PUSHED,
                       anchor_ready_at=READY, now=PUSHED + timedelta(minutes=10), excluded={"100"})
    assert d.action == "start"


def test_start_times_in_every_shape_the_cli_may_return_are_comparable():
    for started in ((PUSHED + timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
                    (PUSHED + timedelta(seconds=5)).isoformat().replace("+00:00", ""),       # naive = UTC
                    (PUSHED + timedelta(seconds=5)).timestamp(),
                    int((PUSHED + timedelta(seconds=5)).timestamp() * 1000)):
        job = {"jobId": "7", "status": "RUNNING", "commitId": "abc", "startTime": started}
        assert _decide([job], PUSHED + timedelta(seconds=20)).action == "adopt", started


def test_aws_profile_comes_from_the_environment_with_the_documented_default(monkeypatch):
    from scripts.podcast_lib.release import amplify
    monkeypatch.delenv("SIB_AMPLIFY_PROFILE", raising=False)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    assert amplify.profile() == amplify.DEFAULT_PROFILE
    monkeypatch.setenv("AWS_PROFILE", "work")
    assert amplify.profile() == "work"
    monkeypatch.setenv("SIB_AMPLIFY_PROFILE", "sib")
    assert amplify.profile() == "sib"
