"""用 git 历史修复 user_status.last_update: 让它回到"最近一次观看进度变化"的时间.

为什么: last_update 是站上「最近在看」(博客首页 / GitHub 主页卡片) 和番剧库默认排序的依据, 语义是
观看状态或已看集数最近一次变化的时间. 2026-11-06 的标注同步 (label-sync-bgm 往 bgm 批量写 tags) 让 bgm 收藏的
updated_at 整体跳到同一晚, 当时的爬虫照抄 updated_at, 200 部里 182 部的 last_update 成了同一个时间.
爬虫 2026-11-15 起只在进度变化时推进 last_update, 但已经被冲掉的值 bgm 那边回不来.
本仓库的 git 历史里每天都有一份 ANiMeRecord.json 快照, 能找回每部番进度最后一次变化时的 updated_at.

算法: 按时间顺序遍历改过 data/ANiMeRecord.json 的提交, 对每部番记录 (watch_status, watched_eps):
  - 第一次出现: 取这份快照里的 last_update (当时爬虫写的是 bgm updated_at, 即加入收藏 / 最后一次改动的时间)
  - 与上一份快照相比状态或集数变了: 取这份快照里的 last_update (爬虫在进度变化时写入的 updated_at)
  - 没变: 沿用之前的值, 忽略只改了标签 / 评论引起的跳动
最后把结果写回当前 ANiMeRecord.json 的 last_update, 并重新生成 record/<id>.json 与 ANiMeIndex.json.

用法 (在 scripts/crawler 下):
  uv run repair_last_update.py            # 只打印会改哪些, 不写
  uv run repair_last_update.py --write    # 写回并重新拆分

一次性修复脚本, 跑过一次之后再跑结果相同 (幂等).
"""
import argparse
import json
import os
import subprocess
import sys
from typing import Dict, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
RECORD_REL = "data/ANiMeRecord.json"

State = Tuple[Optional[int], int]


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", REPO, *args])


def _state(r: dict) -> State:
    u = r.get("user_status") or {}
    st = u.get("watch_status")
    if isinstance(st, dict):
        st = st.get("value")
    return (int(st) if st is not None else None, int(u.get("watched_eps") or 0))


# Agent Notes: 用 git 历史里的每日快照找回每部番进度最后一次变化的时间, 修复被标注同步冲掉的 last_update
# .agents/notes/implemented/bug-fix/2026-11-29-anime-last-update-repair.md
def recover() -> Dict[int, str]:
    commits = _git("log", "--reverse", "--format=%H", "--", RECORD_REL).decode().split()
    prev: Dict[int, State] = {}
    progress_at: Dict[int, str] = {}
    for i, sha in enumerate(commits):
        try:
            records = json.loads(_git("show", f"{sha}:{RECORD_REL}"))
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        for r in records:
            try:
                sid = int(r["anime_data"]["id"])
            except (KeyError, TypeError, ValueError):
                continue
            cur = _state(r)
            ts = (r.get("user_status") or {}).get("last_update") or ""
            if sid not in prev or prev[sid] != cur or sid not in progress_at:
                if ts:
                    progress_at[sid] = ts
            prev[sid] = cur
        print(f"\r扫描快照 {i + 1}/{len(commits)}", end="", file=sys.stderr)
    print(file=sys.stderr)
    return progress_at


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true", help="写回 ANiMeRecord.json 并重新拆分")
    args = ap.parse_args()

    path = os.path.join(REPO, RECORD_REL)
    with open(path, "r", encoding="utf-8") as f:
        records = json.load(f)

    found = recover()
    changed = 0
    for r in records:
        sid = int(r["anime_data"]["id"])
        u = r["user_status"]
        new = found.get(sid)
        if new and new != u.get("last_update"):
            if changed < 40:
                print(f"{u.get('last_update', '')[:16]} -> {new[:16]}  {r['anime_data'].get('name_cn') or r['anime_data'].get('name')}")
            u["last_update"] = new
            changed += 1
    print(f"共 {len(records)} 部, 需要修正 {changed} 部")

    if args.write and changed:
        sys.path.insert(0, HERE)
        from split import write_split  # noqa: E402

        # 与 Api.save_to_json 同一格式 (indent=4, 不转义中文)
        with open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(records, ensure_ascii=False, indent=4))
        print("已写回", RECORD_REL, write_split())
    return 0


if __name__ == "__main__":
    sys.exit(main())
