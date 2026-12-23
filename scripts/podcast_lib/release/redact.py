"""Scrub secrets from text before it is stored (state, history, events) or printed.

Scrubbing is by shape, not by blanket keyword: `POSTIZ_TOKEN=abc`, `"token": "abc"`, `--password abc` (secret-guard: allow, doc examples)
and `Authorization: Bearer abc` are redacted; plain prose such as `token: expired` or
`basic understanding` is not. Input is cut to MAX_LEN characters first and every unbounded
repetition is bounded, so a hostile or huge note cannot make the patterns run for long.
"""
from __future__ import annotations

import re
from typing import Any

MAX_LEN = 4096
_KW = (r"(?:TOKEN|SECRET|PASSWORD|PASSWD|API[ _-]?KEY|ACCESS[_-]?KEY|PRIVATE[_-]?KEY|2FA|AUTHORIZATION|"
       r"CREDENTIAL|COOKIE|SESSION|SIGNATURE)")
_NAME = r"[A-Za-z0-9_.-]{0,64}"
_VALUE = r"""("[^"\n]{0,512}"|'[^'\n]{0,512}'|\S{1,512})"""
# a value that looks like a secret even after `:` (not `=`): 6+ non-space chars with a digit
_SECRETY = r"(?=[^\s\"']{0,512}\d)[^\s\"']{6,512}"
_Q = r"""["']"""

_RULES = (
    # SPOTIFY_*=value, anything after it
    (re.compile(r"\b(SPOTIFY_\w{0,64}\s{0,8}[=:]\s{0,8})" + _VALUE), r"\1<redacted>"),
    # NAME_WITH_KEYWORD=value (assignment form: always a secret, quotes with spaces included)
    (re.compile(r"(?i)\b(" + _NAME + _KW + _NAME + r"\s{0,8}=\s{0,8})" + _VALUE), r"\1<redacted>"),
    # --token value / --api-key value (flag with a space; `--token=value` is the rule above)
    (re.compile(r"(?i)(--" + _NAME + _KW + _NAME + r"\s{1,8})(?!-)" + _VALUE), r"\1<redacted>"),
    # quoted key, either quote style, JSON or a Python dict: "token": "x", 'api_key': 'x' (secret-guard: allow, doc examples)
    (re.compile(r"(?i)(" + _Q + _NAME + _KW + _NAME + _Q + r"\s{0,8}:\s{0,8})(" + _Q + r")[^\"'\n]{0,512}\2"),
     r"\1\2<redacted>\2"),
    # keyword: value, only when the value is shaped like a secret
    (re.compile(r"(?i)\b(" + _NAME + _KW + _NAME + r"\s{0,8}:\s{0,8})(" + _SECRETY + ")"), r"\1<redacted>"),
    # a long hex/base64 run right after a credential word ("api key 0123...", "token is 0123...")
    (re.compile(r"(?i)\b(" + _NAME + _KW + _NAME + r"\s{1,8}(?:is\s{1,4}|was\s{1,4})?)([A-Za-z0-9+/_=-]{32,512})"),
     r"\1<redacted>"),
    # headers: Authorization: Bearer x / Basic x / any value; Cookie / Set-Cookie; X-*-Key/Token/Auth/Signature
    (re.compile(r"(?i)\b(authorization\s{0,8}[:=]\s{0,8}(?:bearer\s{1,8}|basic\s{1,8}|token\s{1,8})?)[^\s,;]{1,512}"),
     r"\1<redacted>"),
    (re.compile(r"(?i)\b((?:set-)?cookie\s{0,8}:\s{0,8})[^\n]{1,512}"), r"\1<redacted>"),
    (re.compile(r"(?i)\b(x-[a-z0-9-]{0,40}(?:key|token|auth|signature|secret)[a-z0-9-]{0,20}\s{0,8}:\s{0,8})[^\s]{1,512}"),
     r"\1<redacted>"),
    # a bare "Bearer <token>" / "Basic <base64>": needs a digit or a base64/URL character, so prose
    # such as "basic understanding" stays
    (re.compile(r"(?i)\b(bearer|basic)\s{1,8}(?=[A-Za-z0-9._~+/=-]{0,128}(?:[\d._~+/=-]|(?<=[A-Za-z0-9])(?-i:[A-Z])))[A-Za-z0-9._~+/=-]{8,128}"),
     r"\1 <redacted>"),
    # user:pass@host and token-only userinfo (https://github_pat_xxx@host)
    (re.compile(r"://[^/@\s:]{1,128}:[^/@\s]{0,256}@"), "://<redacted>@"),
    (re.compile(r"://[A-Za-z0-9_.~-]{20,128}@"), "://<redacted>@"),
    # NAME_PAT=value (env style, upper case: ASANA_PAT=...); a bare lower-case "pat" in prose is left alone
    (re.compile(r"(\b[A-Z0-9_]{0,64}_PAT\s{0,8}[=:]\s{0,8})" + _VALUE), r"\1<redacted>"),
    # an Asana personal access token: <workspace-or-user id>/<digits>:<secret>
    (re.compile(r"\b\d{1,20}/\d{10,25}:[A-Za-z0-9]{16,256}\b"), "<redacted>"),
    # well-known token shapes
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,255}|github_pat_[A-Za-z0-9_]{20,255}|sk-[A-Za-z0-9_-]{20,255}"
                r"|xox[abprs]-[A-Za-z0-9-]{10,255}|(?:AKIA|ASIA)[0-9A-Z]{16}"
                r"|eyJ[A-Za-z0-9_-]{10,512}\.[A-Za-z0-9_-]{10,512}\.[A-Za-z0-9_-]{5,512})"), "<redacted>"),
    # an email address (an account name must not be stored or printed in clear)
    (re.compile(r"(?<!//)\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,8}\b"), "<redacted>"),
)
_SECRET_KEY = re.compile(r"(?i)2fa|secret|token|password|api[_-]?key|cookie|session|signature")


def redact(text: str) -> str:
    if len(text) > MAX_LEN:
        text = text[:MAX_LEN] + " ...[truncated]"
    for rx, repl in _RULES:
        text = rx.sub(repl, text)
    return text


def redact_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """Copy of `facts` that is safe to print: values of secret-looking keys are masked."""
    return {k: ("<redacted>" if _SECRET_KEY.search(k) and not isinstance(v, bool) else v)
            for k, v in facts.items()}
