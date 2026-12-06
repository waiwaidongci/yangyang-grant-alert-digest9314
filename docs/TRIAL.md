# 试发清单：现有排序 vs 截止日优先

运营方用一次“试发比较”决定普通清单采用哪种新公告排序。比较对象是同一批
**合格新公告**（与 `preview_digest` 的新条目完全同一套资格与去重口径）：

| 榜 | 规范名 | 排序键 |
| --- | --- | --- |
| 现有排序 | `existing` | `(-points, deadline, grant)`，即生产环境 `ranking.sort_key` |
| 截止日优先 | `deadline` | `(deadline, grant)`，越早截止越靠前 |

## 抽签与轮流选榜

1. `start_trial` 读取订阅档案与 `as_of`，冻结两榜的有序公告编号（同时保存
   完整条目快照 `board_items`）。
2. 抽签决定先手 `first`：
   - 显式传入 `first` / `first_player` / `first_board`（也接受
     `deadline_first`、`现有排序`、`截止日优先` 等别名）时用指定值，
     `draw.method="explicit"`；
   - 传入 `seed`（整数或字符串）时用 `random.Random(seed)` 确定性抽签，
     `draw.method="seeded"`；
   - 否则用系统熵生成种子并记录，`draw.method="random"`，结果可凭种子复算。
3. 两榜轮流从**自己榜首**挑选尚未被任一榜选中的公告，直到全部合格新公告
   选完。返回的 `items` / `order` / `picks` / `draft_order` 就是本次抽签
   先手对应的完整试发顺序，每个条目带 `board` / `picked_by`。

> 同一 `trial_id` 重复调用 `start_trial` 返回首次冻结的文档（`replayed=true`），
> 不会因后来的公告变化或不同的抽签参数改写。

## 收藏计票与均摊

`record_favorite`（别名 `add_favorite` / `favorite_grant` / `collect_grant` /
`cast_vote` / `supplement_vote` 等）每收到一条收藏记录就计一票；可用
`favorite_id` 做幂等去重，也可用 `grants` 批量提交。收藏的公告必须属于该
试发冻结的两榜，否则返回业务错误。

计票不依赖实际抽到的先手：对**两种先手情况各完整演练一次**抽签选榜，对每张
被收藏公告，把一票拆成两个半票，分别记给该先手情形下挑中它的榜（均摊）：

- 同一公告在两种先手情形下都由同一榜挑中 → 该榜得整票；
- 挑中它的榜随先手翻转 → 两榜各得 `0.5`。

`trial_tally` / `trial_result` 返回：

- `votes`：两榜的均摊票数（0.5 的倍数），`vote_halves` 为整数半票；
- `winner`：半票多者；**完全相等时 `winner="existing"`**（平票用现有排序），
  `tie=true`、`tie_breaks_to="existing"`；
- `attribution`：每张公告在两种先手下的挑中榜与分摊权重；
- `actual_votes` / `actual_winner`：按本次实际抽签路径直接归因的对照结果
  （仅作对照，发单以均摊赢家为准）；
- `late_favorite_count`：时间晚于试发 `as_of` 的收藏数。

迟到的收藏记录照样写入并按**试发时冻结的两榜**计票；之后公告改期、换区或
出新版都不改变该试发的归因。`list_favorites` 可逐条回看投票记录与归因。

## 普通清单发单与并发

`preview_digest` 与 `deliver_digest` 在原有更正/撤回优先、周期限额、幂等回执
逻辑不变的前提下，自动解析该订阅当前生效的试发：

1. 请求显式带 `trial_id`（或 `trial` / `comparison_id` 等）时用指定试发；
2. 否则优先取当前 cadence 槽位（日/周）内最近的试发；
3. 再否则取该订阅最近一次试发。

存在试发时，新条目按 `winner` 对应榜的排序键重排后再套用 `max_items` 截断；
更正与撤回仍排在最前。响应新增 `ordering`、`winner`、`trial_id`、`comparison`、
`vote_tally` 等字段。没有试发或平票时，排序与旧行为完全一致。

**补票与发单并发**：每个动作在同一个 SQLite `BEGIN IMMEDIATE` 写事务内完成
“读计票 → 生成清单 → 写回执/审计”。收藏事务先提交，发单就读到新票并采用新
赢家；发单事务先提交，清单就按当时计票落盘，后到的补票不追溯。即“以先办成
的为准”。

**翻盘**：计票变化后，任何尚未发出的 `preview_digest` 重新读取最新计票，
预览顺序立即反映新赢家；随后首次 `deliver_digest` 也按新赢家生成并冻结进
回执。已经送达的清单用同一 `digest` 重试时走回执重放（`replayed=true`），
返回落盘时的原始顺序，不因翻盘或后续补票改换。

## 动作一览（规范名，其余为兼容别名）

| 动作 | 作用 |
| --- | --- |
| `start_trial` | 建试发、抽签、生成完整试发清单与初始计票 |
| `record_favorite` | 记录收藏（一票），返回更新后的计票与赢家 |
| `trial_tally` | 读取试发文档与均摊计票 |
| `list_trials` | 列出试发（可按 `subscriber` 过滤） |
| `list_favorites` | 列出试发的全部收藏记录及归因 |
| `preview_digest` / `deliver_digest` | 普通清单预览/发单，按计票赢家排序 |

完整可回放示例见 `fixtures/trial-demo.json`，测试见
`tests/test_grant_trial.py`。
