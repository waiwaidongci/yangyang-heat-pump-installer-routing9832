# 热泵安装转介线索操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `publish-installer` | revision, changed |
| 2 | `publish-installer` | revision |
| 3 | `publish-lead` | revision, status |
| 4 | `route-referral` | item_ids, exclusions |
| 5 | `check-postcode-coverage` | prefix_length |
| 6 | `hold-survey` | error |
| 7 | `hold-survey` | state, request_revision, item_revision |
| 8 | `publish-installer` | error |
| 9 | `confirm-referral` | state, item_id |
| 10 | `report-survey` | changed, item_revision |
| 11 | `installer-performance` | samples, codes |
| 12 | `decision-drift` | request_changed, stale_items, expired |
| 13 | `set-installer-status` | status, revision |
| 14 | `route-referral` | item_ids, exclusions |
| 15 | `route-referral` | error |
