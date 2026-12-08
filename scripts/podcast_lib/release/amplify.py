"""Amplify: decide whether a build must be started, and talk to the aws CLI.

The GitHub workflow/webhook path is not used (no secret, no webhook exists).
The app builds on push today (auto-build on); `decide_trigger` is correct
either way.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Collection, Optional

from .context import Context
from .redact import redact
from .timeutil import parse_when

APP_ID = os.environ.get("SIB_AMPLIFY_APP_ID", "d3qen0eq8otyu2")
REGION = os.environ.get("SIB_AMPLIFY_REGION", "us-east-2")
# Documented default; override with SIB_AMPLIFY_PROFILE, else AWS_PROFILE (read at call time).
DEFAULT_PROFILE = "ctindel_personal"
BRANCH = os.environ.get("SIB_AMPLIFY_BRANCH", "main")
AUTO_BUILD_GRACE_S = 120
_DEAD = ("FAILED", "CANCELLED", "CANCELLING")


_AUTH = re.compile(r"ExpiredToken|UnrecognizedClient|InvalidClientTokenId|AccessDenied|AuthFailure|"
                   r"credentials|ProfileNotFound|SSO|not authorized|SignatureDoesNotMatch", re.I)


def profile() -> str:
    return os.environ.get("SIB_AMPLIFY_PROFILE") or os.environ.get("AWS_PROFILE") or DEFAULT_PROFILE


class AmplifyError(Exception):
    """`transient` = worth retrying a few times (network, throttling); auth/binary problems are not."""

    def __init__(self, message: str, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


@dataclass(frozen=True)
class Trigger:
    action: str  # adopt | wait | start
    job_id: Optional[str] = None
    started_at: Optional[str] = None


def decide_trigger(
    jobs: list[dict[str, Any]],
    *,
    head_sha: str,
    pushed_at: Optional[datetime],
    anchor_ready_at: datetime,
    now: datetime,
    excluded: Collection[str] = (),
) -> Trigger:
    """Adopt a build that includes our commit and started after the Anchor feed
    had the episode; otherwise wait briefly for the auto-build; otherwise start one."""
    for j in jobs:
        if str(j["jobId"]) in excluded or not j.get("startTime"):  # a build we gave up on
            continue
        started = parse_when(j["startTime"])
        ours = j.get("commitId") == head_sha or (pushed_at is not None and started >= pushed_at)
        if ours and started >= anchor_ready_at and j["status"] not in _DEAD:
            return Trigger("adopt", str(j["jobId"]), j["startTime"])
    if pushed_at is not None and (now - pushed_at).total_seconds() < AUTO_BUILD_GRACE_S:
        return Trigger("wait")
    return Trigger("start")


def _aws(ctx: Context, *args: str) -> dict[str, Any]:
    argv = ["aws", "amplify", *args, "--app-id", APP_ID, "--branch-name", BRANCH,
            "--region", REGION, "--profile", profile(), "--output", "json"]
    res = ctx.run(argv)
    if res.rc != 0:
        err = redact(res.stderr.strip()[:300])
        transient = res.rc != 127 and not _AUTH.search(res.stderr)
        raise AmplifyError(f"`aws amplify {args[0]}` failed rc={res.rc}: {err}", transient)
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError as e:
        raise AmplifyError(f"`aws amplify {args[0]}` returned unreadable output: {e}") from None


def list_jobs(ctx: Context) -> list[dict[str, Any]]:
    return _aws(ctx, "list-jobs", "--max-items", "10")["jobSummaries"]


def start_job(ctx: Context) -> dict[str, Any]:
    return _aws(ctx, "start-job", "--job-type", "RELEASE")["jobSummary"]


def get_job(ctx: Context, job_id: str) -> dict[str, Any]:
    return _aws(ctx, "get-job", "--job-id", job_id)["job"]["summary"]


def console_url(job_id: str) -> str:
    return f"https://{REGION}.console.aws.amazon.com/amplify/apps/{APP_ID}/branches/{BRANCH}/deployments/{job_id}"
