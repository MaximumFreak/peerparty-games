#!/usr/bin/env python3
"""Parse a GitHub Issue Form compatibility report into data/reports/<appid>.json."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = ROOT / "data" / "reports"

STATUS_MAP = {
    "works": "verified",
    "verified": "verified",
    "works with tweaks": "tweaks",
    "tweaks": "tweaks",
    "broken": "incompatible",
    "incompatible": "incompatible",
    "anti-cheat": "incompatible",
}


def parse_issue_form(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    current: str | None = None
    buf: list[str] = []
    for line in body.splitlines():
        m = re.match(r"^###\s+(.+?)\s*$", line)
        if m:
            if current is not None:
                sections[current.lower()] = "\n".join(buf).strip()
            current = m.group(1)
            buf = []
        else:
            buf.append(line)
    if current is not None:
        sections[current.lower()] = "\n".join(buf).strip()
    return sections


def parse_checked(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        m = re.match(r"^\s*-\s*\[[xX]\]\s+(.+?)\s*$", line)
        if m:
            out.append(m.group(1).strip())
    return out


def main() -> None:
    body = os.environ.get("ISSUE_BODY", "")
    author = os.environ.get("ISSUE_AUTHOR", "community")
    issue_num = os.environ.get("ISSUE_NUMBER", "")
    if not body:
        print("ISSUE_BODY is empty", file=sys.stderr)
        sys.exit(1)

    sec = parse_issue_form(body)
    raw_appid = sec.get("steam appid", "")
    m_id = re.search(r"\b(\d{2,8})\b", raw_appid)
    if not m_id:
        print(f"No valid Steam AppID found in: {raw_appid!r}", file=sys.stderr)
        sys.exit(1)
    appid = int(m_id.group(1))

    raw_status = sec.get("compatibility status", "").lower()
    status = next((v for k, v in STATUS_MAP.items() if k in raw_status), None)
    if not status:
        print(f"Unrecognized status: {raw_status!r}", file=sys.stderr)
        sys.exit(1)

    modes = parse_checked(sec.get("tested modes", ""))
    raw_exe = sec.get("executable name (optional)", "")
    exe_stems = []
    if raw_exe and raw_exe.lower() != "_no response_":
        for part in re.split(r"[,\s]+", raw_exe):
            s = part.strip().lower().removesuffix(".exe")
            if s and re.match(r"^[a-z0-9._-]+$", s):
                exe_stems.append(s)

    raw_players = sec.get("max players tested (optional)", "")
    m_pl = re.search(r"\b(\d{1,3})\b", raw_players)
    max_players = int(m_pl.group(1)) if m_pl and 2 <= int(m_pl.group(1)) <= 256 else None

    notes = sec.get("notes / tweaks (optional)", "")
    if notes.lower() == "_no response_":
        notes = ""
    notes = notes[:500]

    pp_ver = sec.get("peerparty version", "")
    if pp_ver.lower() == "_no response_":
        pp_ver = ""

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"{appid}.json"
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    merged_modes = list(dict.fromkeys((existing.get("modes") or []) + modes))
    merged_exes = list(dict.fromkeys((existing.get("exe_stems") or []) + exe_stems))

    report = {
        "appid": appid,
        "title": sec.get("game title", existing.get("title", "")).strip(),
        "status": status,
        "modes": merged_modes,
        "max_players": max_players or existing.get("max_players"),
        "exe_stems": merged_exes,
        "notes": notes or existing.get("notes", ""),
        "peerparty_version": pp_ver or existing.get("peerparty_version", ""),
        "report_count": int(existing.get("report_count", 0)) + 1,
        "last_reported_by": author,
        "last_issue": int(issue_num) if issue_num.isdigit() else existing.get("last_issue"),
        "updated_at": dt.datetime.now(tz=dt.timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote report for AppID {appid} ({status}) -> {path}")


if __name__ == "__main__":
    main()
