"""FTA versioning rule.

First public release is 1.0.0. Each later release bumps the last component by
one (0.0.1), rolling .9 over: 1.0.9 -> 1.1.0 and 1.9.9 -> 2.0.0.
"""
from __future__ import annotations


def parse_version(version: str) -> tuple:
    parts = str(version or "").strip().lstrip("vV").split(".")
    if not parts or len(parts) > 3:
        raise ValueError("bad version: %r" % version)
    nums = []
    for p in parts:
        if not p.isdigit() or int(p) > 9:
            raise ValueError("bad version: %r" % version)
        nums.append(int(p))
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def format_version(parts) -> str:
    major, minor, patch = (list(parts) + [0, 0, 0])[:3]
    return "%d.%d.%d" % (int(major), int(minor), int(patch))


def next_version(version: str) -> str:
    major, minor, patch = parse_version(version)
    patch += 1
    if patch > 9:
        patch = 0
        minor += 1
        if minor > 9:
            minor = 0
            major += 1
    return format_version((major, minor, patch))
