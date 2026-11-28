# Agent Note: 用 git 快照修复 last_update, 恢复「最近在看」的时间语义

Status: implemented

Decision-ID: anime-last-update-repair

## Code

- `scripts/crawler/repair_last_update.py`

## Problem

`user_status.last_update` 是「最近在看」(博客首页 HomeAnime, GitHub 主页 anime 卡片) 和番剧库默认排序的依据, 语义是观看状态或已看集数最近一次变化的时间. 2026-11-06 标注同步让 bgm 的 `updated_at` 整体跳到同一晚, 当时的爬虫照抄, 200 部里 182 部 last_update 相同. 爬虫 11-15 起只在进度变化时推进 (见 anime-subject-refresh), 但已冲掉的值留在数据里: 首页只能按"同步先后"排, GitHub 卡片只好退回按放送日期排, 刚看完的老番也排不上来.

## Decision

仓库每天都提交一份 ANiMeRecord.json, 历史里有每部番进度变化当天的 `updated_at`. `repair_last_update.py` 按时间顺序扫所有改过该文件的提交, 每部番在第一次出现或 (watch_status, watched_eps) 变化的那份快照里取 last_update, 其余快照忽略, 结果写回并重新拆分. 2026-11-29 跑过一次, 修正 182 部. 之后由爬虫按进度变化维护, 不需要再跑; 再跑结果不变.

## Alternatives considered

- 什么都不做, 等每部番下次看一集自然纠正: 最强理由是零改动. 否决: 看完的老番不会再有进度变化, 永远停在 11-06, 「最近在看」里刚看完的老番出不来.
- 复用现有的放送日期排序 (GitHub 卡片当前做法): 最强理由是不受同步影响. 否决: 放送日期说明不了"最近看了什么", 补老番完全看不见.
- 新增 progress_at 字段: 最强理由是语义更清楚. 否决: last_update 在爬虫里已经是这个语义, 新字段要改 dataclass, 前端类型和所有读取方, 收益只是一个名字.

## Consequences

- 「最近在看」可以直接按 last_update 排序, 且覆盖在看 / 看过 / 搁置, 看完的老番会出现.
- 首次出现在历史里的番 (2025-12-15 初次导入) 取导入时的值, 比真实时间晚, 但都早于之后的任何进度变化, 不影响排序.
