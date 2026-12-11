# Agent Note: B 站观看确认 Issue 写入 bgm.tv

Status: implemented

Decision-ID: bili-watch-confirm

## Code

- `scripts/bili-watch/bili_watch.py`

## Problem

用户要把 B 站播放记录同步成 bgm.tv 的看过, 但 B 站视频和 bgm 单集的匹配可能模糊, 用户要求先开 Issue 确认真的看过才写入, 且只靠打 label 确认, 不评论. 采集在 HX-Workflows, 用户不想在那里再配 Bgm 凭证, 写入只能放在已有 `BGM_TOKEN` 的本仓库. 契约见 HengXin666/HX-Workflows#18

## Decision

`scripts/bili-watch/bili_watch.py confirm` 在确认 Issue (label `flow:bili-watch`) 被有写权限的人打上 `state:待合入` 时运行: 只认行内 `<!-- bili-watch sid= ep= -->` 注释, 不合格式的行忽略, 同一集只认第一次出现. 先读 bgm 当前收藏与已看过的集, 只写差异: 未收藏先 `POST` 收藏为在看, 再 `PATCH` 未看过的勾选集为看过, 因此重新打 label 不会重复写入. 勾选为 confirmed, 未勾选为 rejected, 留档 `data/bili-watch/<issue>.json` 经 bot PR squash 合入, main 上内容相同就跳过, 然后评论结果并关闭. 任何失败都评论报错, 摘掉 `state:待合入`, 不留档, Issue 保持开启. `expire` 子命令由 `anime-label-expire.yaml` 每天调用, 关闭建立满 30 天的确认 Issue, 不写 bgm. `--dry-run` 只打印将调用的 bgm 接口和留档内容

工作流放在独立的 `anime-bili-watch.yaml`, data 流提交前剔除 `data/bili-watch/` 并在检查里拦截. GitHub 与 bgm 请求按文件路径导入 `scripts/label-flow.py` 与 `scripts/label-sync-bgm.py` 的助手; 代码放在单独的 `scripts/bili-watch/` 目录, 与标注流的决策分开

## Alternatives considered

- 什么都不做 / 复用现有标注流: 标注流已有 label 触发, bot PR 合入与 bgm 凭证, 最强理由是少一个入口. 否决: 标注流按 PR 与 `data/labels/<sid>.json` 建模, 处理 PR 不处理 Issue, 且它的完成会经 workflow_run 触发 label-cdn-bump; 塞进去要改 1241 行的 `label-flow.py`, 让两种流互相影响
- 在 HX-Workflows 采集端直接写 bgm: 最强理由是一个仓库闭环. 否决: 用户明确不想给 HX-Workflows 配 Bgm 凭证
- 评论 `/done` 确认: 与标注流一致. 否决: 用户要求只改 label 不评论
- 不读 bgm 状态, 每次都 PATCH: 代码更少且 PATCH 本身幂等. 否决: 未收藏时要先 POST, 已在看或看过的条目再 POST 会改掉用户的收藏状态, 读一次状态才能只写差异

## Consequences

确认后 bgm 立即变为看过, 下次定时爬取把进度带到博客. 留档是采集端去重的依据, 被 rejected 的集不会再提. 打 label 的人需要写权限, triage 打 label 会被忽略. 过期按 Issue 建立时间算, 采集端持续往同一 Issue 追加行时, 满 30 天仍会整体关闭, 未确认的集下次重新列出
