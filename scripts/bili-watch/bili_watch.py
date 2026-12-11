#!/usr/bin/env python3
"""B 站观看确认 Issue: 打 state:待合入 后把勾选的集写成 bgm.tv 看过, 留档 data/bili-watch/<issue>.json 并关闭

子命令:
  confirm --issue N [--dry-run] [--body-file F]   解析确认 Issue, 写 bgm, 留档, 关闭
  expire                                          关闭 30 天未确认的确认 Issue, 不写 bgm

Issue 由 HX-Workflows 的采集端开, 格式见 HengXin666/HX-Workflows#18; 机器只认行内 HTML 注释
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent.parent / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


flow = _load("label_flow", "label-flow.py")
bgm_sync = _load("label_sync_bgm", "label-sync-bgm.py")

REPO = flow.REPO
FLOW_LABEL = "flow:bili-watch"
STATE_CONFIRM = flow.STATE_CONFIRM
STATE_EXPIRED = flow.STATE_EXPIRED
ARCHIVE_DIR = "data/bili-watch"
EXPIRE_DAYS = int(os.environ.get("BILI_WATCH_EXPIRE_DAYS", "30"))
WRITE_PERMISSIONS = frozenset({"admin", "maintain", "write"})
COLLECTION_DOING = 3
EPISODE_WATCHED = 2

LINE = re.compile(
    r"^\s*[-*] \[(?P<mark>[ xX])\]\s*<!--\s*bili-watch\s+sid=(?P<sid>\d+)\s+ep=(?P<ep>\d+)\s*-->(?P<text>.*)$",
    re.M,
)


class Entry(NamedTuple):
    sid: int
    ep: int
    checked: bool
    text: str


class Call(NamedTuple):
    method: str
    path: str
    body: dict


class SubjectState(NamedTuple):
    collected: bool
    watched: frozenset


def parse_body(body: str) -> List[Entry]:
    """取出每个候选行; 不合格式的行忽略, 同一 (sid, ep) 只认第一次出现"""
    seen: Set[Tuple[int, int]] = set()
    out: List[Entry] = []
    for m in LINE.finditer(body or ""):
        key = (int(m["sid"]), int(m["ep"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(Entry(key[0], key[1], m["mark"] != " ", m["text"].strip()))
    return out


def plan(entries: List[Entry], state: Dict[int, SubjectState]) -> List[Call]:
    """只写当前 bgm 状态与目标之间的差: 未收藏先收藏为在看, 再把未看过的勾选集标为看过"""
    by_sid: Dict[int, List[int]] = {}
    for e in entries:
        if e.checked:
            by_sid.setdefault(e.sid, []).append(e.ep)
    calls: List[Call] = []
    for sid, eps in by_sid.items():
        cur = state.get(sid, SubjectState(False, frozenset()))
        todo = [ep for ep in eps if ep not in cur.watched]
        if not todo:
            continue
        if not cur.collected:
            calls.append(Call("POST", f"/v0/users/-/collections/{sid}", {"type": COLLECTION_DOING}))
        calls.append(
            Call("PATCH", f"/v0/users/-/collections/{sid}/episodes", {"episode_id": todo, "type": EPISODE_WATCHED})
        )
    return calls


def archive(issue: int, entries: List[Entry]) -> dict:
    return {
        "issue": issue,
        "confirmed": [{"sid": e.sid, "ep": e.ep} for e in entries if e.checked],
        "rejected": [{"sid": e.sid, "ep": e.ep} for e in entries if not e.checked],
    }


def archive_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def read_state(sids: Set[int], get: Callable[[str], dict]) -> Dict[int, SubjectState]:
    """读每部番的收藏与已看过的集; 收藏接口 404 视为未收藏"""
    state: Dict[int, SubjectState] = {}
    for sid in sids:
        try:
            get(f"/v0/users/-/collections/{sid}")
        except RuntimeError as e:
            if flow.http_code(e) != 404:
                raise
            state[sid] = SubjectState(False, frozenset())
            continue
        watched: Set[int] = set()
        offset = 0
        while True:
            page = get(f"/v0/users/-/collections/{sid}/episodes?offset={offset}&limit=100")
            rows = page.get("data") or []
            watched.update(r["episode"]["id"] for r in rows if r.get("type") == EPISODE_WATCHED)
            offset += len(rows)
            if not rows or offset >= int(page.get("total") or 0):
                break
        state[sid] = SubjectState(True, frozenset(watched))
    return state


def bgm_get(path: str) -> dict:
    return bgm_sync.bgm("GET", path)


def has_write(user: str) -> bool:
    perm = flow.api("GET", f"/repos/{REPO}/collaborators/{user}/permission")
    return perm.get("permission") in WRITE_PERMISSIONS


def comment(issue: int, text: str) -> None:
    flow.api("POST", f"/repos/{REPO}/issues/{issue}/comments", {"body": text})


def publish_archive(issue: int, text: str) -> str:
    """经 bot PR squash 合入留档; main 上已是同样内容则跳过; 返回结果说明"""
    path = f"{ARCHIVE_DIR}/{issue}.json"
    cur, _ = flow.get_file(flow.BASE_BRANCH, path)
    if cur == json.loads(text):
        return "unchanged"
    branch = f"bili-watch/{issue}"
    flow.ensure_branch(branch)
    sha = flow.put_file(branch, path, text, f"[LoLi-Bot] bili-watch: 留档 #{issue}") or flow.branch_sha(branch)
    owner = REPO.split("/")[0]
    prs = flow.api("GET", f"/repos/{REPO}/pulls?state=open&head={owner}:{branch}")
    if prs:
        pr = prs[0]
    else:
        pr = flow.api(
            "POST",
            f"/repos/{REPO}/pulls",
            {
                "title": f"[LoLi-Bot] bili-watch: B 站观看确认留档 (#{issue})",
                "head": branch,
                "base": flow.BASE_BRANCH,
                "body": f"B 站观看确认 #{issue} 的留档, 自动合入",
            },
        )
    if not flow.wait_head(pr["number"], sha):
        sha = flow.branch_sha(branch)
    flow.api("PUT", f"/repos/{REPO}/pulls/{pr['number']}/merge", {"merge_method": "squash", "sha": sha})
    try:
        flow.api("DELETE", f"/repos/{REPO}/git/refs/heads/{branch}")
    except RuntimeError:
        pass
    return f"merged #{pr['number']}"


def summary(entries: List[Entry], calls: List[Call]) -> str:
    written = {ep for c in calls if c.method == "PATCH" for ep in c.body["episode_id"]}
    lines = ["已同步到 bgm.tv:"]
    for e in entries:
        if not e.checked:
            mark = "未勾选, 记为没看"
        elif e.ep in written:
            mark = "标为看过"
        else:
            mark = "bgm 上本来就是看过"
        lines.append(f"- {e.text or f'subject {e.sid} ep {e.ep}'}: {mark}")
    return "\n".join(lines)


# Agent Notes: 确认 Issue 打 state:待合入 后按 bgm 当前状态只写差异, 留档经 bot PR 合入后关闭
# .agents/notes/implemented/feature/2026-12-12-bili-watch-confirm.md
def cmd_confirm(args: argparse.Namespace) -> None:
    if args.body_file:
        body = Path(args.body_file).read_text(encoding="utf-8")
    else:
        issue = flow.api("GET", f"/repos/{REPO}/issues/{args.issue}")
        body = issue.get("body") or ""
        if not args.dry_run:
            sender = os.environ.get("BILI_WATCH_SENDER", "")
            if not sender or not has_write(sender):
                print(f"{sender or '<unknown>'} 没有写权限, 不处理")
                flow.report({"issue": args.issue, "action": "ignored-permission"})
                return
    entries = parse_body(body)
    sids = {e.sid for e in entries if e.checked}
    try:
        if args.dry_run and not bgm_sync.BGM_TOKEN:
            print("# 没有 BGM_TOKEN, 按全部未收藏推算", file=sys.stderr)
            state: Dict[int, SubjectState] = {}
        else:
            state = read_state(sids, bgm_get)
        calls = plan(entries, state)
        text = archive_text(archive(args.issue, entries))
        if args.dry_run:
            for c in calls:
                print(f"{c.method} {c.path} {json.dumps(c.body)}")
            print(f"# 留档 {ARCHIVE_DIR}/{args.issue}.json\n{text}", end="")
            return
        for c in calls:
            bgm_sync.bgm(c.method, c.path, c.body)
        merged = publish_archive(args.issue, text)
    except Exception as e:  # noqa: BLE001 - every failure goes back to the issue
        print(f"bili-watch #{args.issue} 失败: {e}", file=sys.stderr)
        if not args.dry_run:
            comment(
                args.issue,
                f"同步失败, 没有留档, Issue 保持开启; 处理好后重新打 `{STATE_CONFIRM}` 即可重试\n\n```\n{e}\n```",
            )
            flow.remove_label(args.issue, STATE_CONFIRM)
            flow.report({"issue": args.issue, "action": "failed", "error": str(e)})
        sys.exit(1)
    comment(args.issue, summary(entries, calls))
    flow.api("PATCH", f"/repos/{REPO}/issues/{args.issue}", {"state": "closed", "state_reason": "completed"})
    flow.report({"issue": args.issue, "action": "confirmed", "calls": [c._asdict() for c in calls], "archive": merged})
    print(f"bili-watch #{args.issue}: {len(calls)} 次 bgm 写入, 留档 {merged}")


def cmd_expire(_args: argparse.Namespace) -> None:
    now = datetime.now(timezone.utc)
    done = []
    for issue in flow.paged(f"/repos/{REPO}/issues?state=open&labels={FLOW_LABEL}"):
        if issue.get("pull_request"):
            continue
        created = datetime.fromisoformat(issue["created_at"].replace("Z", "+00:00"))
        if now - created < timedelta(days=EXPIRE_DAYS):
            continue
        num = issue["number"]
        comment(num, f"{EXPIRE_DAYS} 天没有确认, 先关掉啦, 没有写入 bgm.tv; 这些集下次采集会重新列出")
        flow.api("PATCH", f"/repos/{REPO}/issues/{num}", {"state": "closed", "state_reason": "not_planned"})
        flow.label_for([STATE_EXPIRED])
        flow.api("POST", f"/repos/{REPO}/issues/{num}/labels", {"labels": [STATE_EXPIRED]})
        done.append(num)
    flow.report({"expired": done})
    print(f"bili-watch expire: {len(done)} issue closed")


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("confirm")
    c.add_argument("--issue", required=True, type=int)
    c.add_argument("--dry-run", action="store_true", help="只打印要调用的 bgm 接口与留档, 不写任何东西")
    c.add_argument("--body-file", help="从文件读 Issue 正文, 不读 GitHub")
    sub.add_parser("expire")
    args = ap.parse_args(argv)
    {"confirm": cmd_confirm, "expire": cmd_expire}[args.cmd](args)


if __name__ == "__main__":
    main()
