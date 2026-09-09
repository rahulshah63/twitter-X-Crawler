#!/usr/bin/env python3
"""Browser identity, in one place.

Every launch site had its own args and **none of them set a user agent**, so
headless Chromium announced itself in the plainest possible way:

    Mozilla/5.0 (X11; Linux x86_64) ... HeadlessChrome/151.0.7922.34 ...

Measured on the capture host. That is almost certainly what the timeline
driver's own note means by "X serves reduced content to obvious headless
browsers" — so this is not only a ban-risk question, it plausibly costs capture
volume.

The UA is **derived from the installed build**, never pinned. A hardcoded
`Chrome/120` sent from a Chrome 151 binary is a worse tell than HeadlessChrome,
because the version no longer matches the TLS and HTTP/2 fingerprints the
browser actually emits — and it would rot silently on the next playwright
upgrade.
"""

from __future__ import annotations

import json
import os
import re
import subprocess

# --disable-blink-features=AutomationControlled is what keeps
# navigator.webdriver false (verified: False on the host). --no-sandbox is
# required for root-ish containers and harmless elsewhere.
LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-blink-features=AutomationControlled",
]

# us-east-1 is N. Virginia, so this is what the exit IP geolocates to. A server
# reporting UTC while its address says Virginia is a small inconsistency, and
# consistency is the whole game — matching the IP is strictly better than
# matching the machine's clock.
LOCALE = "en-US"
TIMEZONE = "America/New_York"

_VERSION_CACHE: dict[str, str] = {}


def installed_version(playwright) -> str | None:
    """The chromium build actually on disk, e.g. '151.0.7922.34'.

    Read from the binary rather than from a launched browser so it is available
    before `launch_persistent_context`, which takes user_agent at launch time
    and gives no chance to ask afterwards.
    """
    exe = playwright.chromium.executable_path
    if exe in _VERSION_CACHE:
        return _VERSION_CACHE[exe]
    try:
        out = subprocess.run([exe, "--version"], capture_output=True,
                             text=True, timeout=15).stdout
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", out)
    except (OSError, subprocess.SubprocessError):
        return None
    if not m:
        return None
    _VERSION_CACHE[exe] = m.group(1)
    return _VERSION_CACHE[exe]


def chrome_ua(version: str | None) -> str | None:
    """A real Chrome UA for `version`, or None if the version is unknown.

    Returning None on failure is deliberate: a wrong UA is worse than the
    honest headless one, so the caller falls back rather than guessing.
    """
    if not version:
        return None
    return ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{version} Safari/537.36")


def context_args(playwright, **extra) -> dict:
    """Context kwargs shared by every path: identity plus locale and timezone.

    `extra` wins, so a caller can still set its own viewport.
    """
    args: dict = {"locale": LOCALE, "timezone_id": TIMEZONE}
    ua = chrome_ua(installed_version(playwright))
    if ua:
        args["user_agent"] = ua
    args.update(extra)

    # PER-SESSION IDENTITY. Without this every session in the pool presented a
    # byte-identical browser — same locale, same America/New_York, same UA, same
    # viewport — from three different continents. That is worse than sharing an
    # IP: a shared address has innocent explanations, an identical fingerprint
    # on three continents does not, and a Singapore IP claiming a New York
    # timezone is itself a standard anti-fraud signal. cycle.py exports this per
    # shard, the same way it exports ALPHA_PROXY.
    raw = os.environ.get("ALPHA_BROWSER_ID")
    if raw:
        try:
            ident = json.loads(raw)
        except json.JSONDecodeError:
            return args
        for k in ("locale", "timezone_id", "user_agent"):
            if ident.get(k):
                args[k] = ident[k]
        vp = ident.get("viewport")
        if isinstance(vp, dict) and vp.get("width") and vp.get("height"):
            args["viewport"] = {"width": int(vp["width"]), "height": int(vp["height"])}
    return args
