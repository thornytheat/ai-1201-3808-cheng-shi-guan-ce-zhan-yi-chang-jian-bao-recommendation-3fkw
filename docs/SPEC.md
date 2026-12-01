# 城市观测站异常简报推荐的请求和发布契约

## brief-watch 请求字段

| 字段 | 类型 | 样例 |
|---|---|---|
| `borough` | 业务范围编码 | `embankment-desk` |
| `subject` | 稳定业务主体编码 | `preview-operator` |
| `text` | 查询原文，最多 1000 字符 | `river` |
| `at` | 含时区偏移的时间，仅值班回放使用 | `2030-06-05T14:00:00Z` |
| `request_id` | 当期幂等键，可选 | `desk-preview` |
| `conversation` | 原交班回执或本班次任一回执，续办时填写 | `7f896e7f5d2195b85054bccf49eb` |
| `limit` | 1 到 30 条 | `3` |

`facts` 接受下表字段，数字必须有限，时间统一转为 UTC。`!` 或 `-` 可在单独的检索词前表示排除。普通查询的业务时点由服务器确定。

| 业务字段 | 类型 | 示例 |
|---|---|---|
| `min_severity` | `number` | `3` |
| `zones` | `tokens` | `["east-weir", "tidal-reach"]` |
| `only_watched_zones` | `flag` | `true` |

## 状态与生效

`publication` 唯一标记一张变更单，`expected_cursor` 是发单时查询到的记录游标。`changes` 包含 `put` 和 `delete` 操作。`bulletin` 是主记录类型，属性明细可查看 `sample_data/bulletin-opening.json`。`alias` 指向主记录，`signal` 保存上游观测，`block` 保存独立运行禁用。一个变更单内同一记录只接受一次。非法普通录入按行隔离，破损停用命令使整张变更单回滚。

发布和代际切换串行提交。`generation` 表示被读到的目录，`cursor` 表示最近成功的目录写操作。切换旧代际时当前停用登记仍然生效。`valid_from` 包含起始时点，`valid_until` 到达即失效。读取方先锁定一个发布视图，再沿检索、资质判断、结果编排及回执写入传递版本。

## 结果

正常动作 `send-watch-briefing` 会返回 `watch_briefing` 及入选来源。无法自动裁决时返回 `hold-for-duty-editor`，`reasons` 按业务拒绝原因汇总。回执绑定主体、即时授权组和发布游标，重试相同幂等键可凭回执复现当期决策。`as_of` 为决策时点，`decision_window` 列明复核截止时点。授权变化、运行禁用生效或回执到期后，重新查询需要使用新的幂等键。

## 班次续办

目录更正会推进发布游标，但同一班次已经发出的交班回执仍然有效。后续查询携带 `conversation`（原交班回执，或本班次任一回执）即视为续办：服务沿该班次汇总此前已展示的简报，返回下一份仍可签收的清单，并在结果中回填 `conversation` 与 `prior_offers`。续办的查询原文会继承开单时的检索词，后续的排除词仍然生效。

清单中每条简报带 `signature` 字段：

| 取值 | 含义 |
|---|---|
| `pending` | 本班次尚未签收，可以续办 |
| `signed` | 本班次已按当前版签收，不再占席位 |
| `relisted` | 已签简报的风险等级升高，重新列为待签，`prior_severity` 记录原等级 |
| `withdrawn` | 简报已撤回或失效，不得签收 |

席位分配优先保留本班次仍然有效但未读的简报，使其能接上交班；新到的紧急简报先于保留席位入选，因为它等不到下一班。单席位（`limit=1`）同样遵守该顺序。

签收按“班次 + 简报版本”去重：同一版简报换用本班次另一张回执重试签收、或直接重试原回执，都不会重复记已读，`changed` 为 `false` 且返回首次签收时间。简报撤回后即时失效，持任何旧回执签收都会被拒绝（`bulletin_choice_withdrawn`）；运行禁用生效时返回 `bulletin_choice_on_operational_hold`。`withdrawn` 的简报不会入选推荐清单。

值班签收可调用 `POST /bulletin/receipts/{identity}/mark-read?scope=embankment-desk`，请求体为 `{"choice":"候选标识"}`。调用者须具备当期回执的主体和授权组。服务保存首次签收时间、回执版本及业务证据。
