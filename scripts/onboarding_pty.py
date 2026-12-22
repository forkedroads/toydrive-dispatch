#!/usr/bin/env python3
"""Drive the interactive setup wizard through a PTY with scripted answers.

Used by scripts/onboarding_e2e.sh --interactive to prove a brand-new user can
complete the questionnaire with no API keys. Stdlib only (system Python 3.9+).

Usage:
    python3 scripts/onboarding_pty.py --cwd DIR --log FILE -- COMMAND [ARGS...]
"""

from __future__ import annotations

import argparse
import os
import pty
import re
import select
import sys
import time

ANSI_RE = re.compile(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")


def strip_ansi(data: bytes) -> str:
    return ANSI_RE.sub(b"", data).decode("utf-8", errors="replace")


# (name, regex, answer). "coords_choice" has two alternatives handled below.
STEPS = [
    ("install_uv", r"Install uv now.*?\?", ""),
    ("name", r"Your name.*?:", ""),
    ("metro", r"Metro area.*?:", "Austin"),
    ("state_invalid", r"State \(2-letter code.*?:", "ZZ"),
    ("state_valid", r"Enter a 2-letter US state code", "TX"),
    ("home", r"Home area.*?:", ""),
    ("tz_invalid", r"Timezone.*?:", "Mars/Olympus"),
    ("tz_valid", r"Unknown timezone", ""),
    ("personality_invalid", r"Personality preset.*?:", "9"),
    ("personality_valid", r"Choose one of:", ""),
    ("preset", r"Use preset name.*?:", ""),
    ("region_name", r"Region name.*?:", ""),
    ("city", r"Center city.*?:", ""),
    ("coords_choice", r"(Use this location\?.*?:)|(Enter latitude/longitude manually\?.*?:)", None),
    ("lat", r"Latitude.*?:", "30.2672"),
    ("lng", r"Longitude.*?:", "-97.7431"),
    ("radius", r"Search radius.*?:", ""),
    ("more_regions", r"Add another region\?.*?:", ""),
    ("cities", r"Eventbrite cities.*?:", ""),
    ("local_page", r"Add a local nonprofit page\?.*?:", "n"),
    ("models", r"Model setup.*?:", ""),
    ("integrations", r"Configure optional integrations now\?.*?:", ""),
    ("deploy", r"Deployment target.*?:", ""),
    ("write", r"Write these files.*?:", ""),
    ("init_db", r"Create the local database.*?:", ""),
]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("missing command after --")

    pid, fd = pty.fork()
    if pid == 0:  # child
        os.chdir(args.cwd)
        os.execvp(command[0], command)

    raw = b""
    plain = ""
    search_pos = 0
    step_index = 0
    skip: set[str] = set()
    sent_log: list[str] = []
    last_output = time.time()
    started = time.time()
    deadline = started + args.timeout

    def drain(wait: float) -> bool:
        """Read available output; return True if child exited."""
        nonlocal raw, plain, last_output
        r, _, _ = select.select([fd], [], [], wait)
        if not r:
            return False
        try:
            chunk = os.read(fd, 8192)
        except OSError:
            return True
        if not chunk:
            return True
        raw += chunk
        plain = strip_ansi(raw)
        last_output = time.time()
        return False

    exited = False
    while time.time() < deadline and not exited:
        exited = drain(0.1)
        if exited:
            break
        # Advance through as many prompts as are currently visible.
        while step_index < len(STEPS):
            name, pattern, answer = STEPS[step_index]
            if name in skip:
                step_index += 1
                continue
            match = re.search(pattern, plain[search_pos:], re.IGNORECASE | re.DOTALL)
            if not match:
                break
            search_pos += match.end()
            if name == "coords_choice":
                if match.group(1):  # geocoded match confirmed
                    send = ""
                    skip.update({"lat", "lng"})
                else:  # manual coordinates fallback
                    send = "y"
            else:
                send = answer or ""
            os.write(fd, (send + "\n").encode("utf-8"))
            sent_log.append(f"{name}: {send!r}")
            step_index += 1
        # Once all scripted prompts are answered, keep draining until the child exits.

    # Collect any remaining output after exit.
    for _ in range(50):
        if drain(0.05):
            break
    try:
        _, status = os.waitpid(pid, 0)
        code = os.waitstatus_to_exitcode(status)
    except ChildProcessError:
        code = 0

    with open(args.log, "wb") as handle:
        handle.write(raw)
    sys.stdout.write(plain)
    sys.stdout.write("\n--- scripted answers ---\n")
    sys.stdout.write("\n".join(sent_log) + "\n")
    sys.stdout.write(f"--- exit code: {code}; remaining steps: {len(STEPS) - step_index} ---\n")
    if time.time() >= deadline:
        sys.stderr.write("onboarding_pty: timed out waiting for wizard prompts\n")
        return 124
    return code


if __name__ == "__main__":
    sys.exit(main())
