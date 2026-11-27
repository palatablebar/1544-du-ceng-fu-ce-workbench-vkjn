# BATH CONTROL运行手册

更换班次或复算派单时使用。先确认 `/health` 返回 `ok`，再检查以下入口和凭证中的 `run_id`。

| 文档或路由 | 用途 |
|---|---|
| `sample_data/hanger_tickets_sample.json` | 同时提供拟合、校准、回放和当班的样例 |
| `GET /api/platebath/overview` | 默认额度和样例处置 |
| `POST /api/platebath/run` | 用 `capacity` 和 `strategy` 调整派单，也可同时提供 `records` 与 `as_of` |
| `GET /api/platebath/stages/<环节>` | 样例的分环节核对，可传相同额度、策略 |

导入 JSON 对象时 `records` 为 1–2500 条单据，`as_of` 为整数工日；默认第 96 日。额度接受 1–60，策略接受 `balanced` 或 `focus`。入站异常保留于第一环节。整批缺少成熟窗口时响应 422 并给出原因。

```sh
docker compose exec -T app python -m platebath.entry evaluate --input sample_data/hanger_tickets_sample.json --capacity 9
```

在网页筛选单号、作业区或原因，点击结果中的单号查看完整字段与处置证据。下载 JSON 可检视结果、对照原始资料摘要和模型特征版本。

## 盲抽校准跨班签出

网页入口为 `/blind`，接口与命令如下。台账默认写 `data/blind_ledger.json`（已忽略，不进仓库），可用环境变量 `PLATEBATH_BLIND_LEDGER` 或请求字段 `ledger_path` 改到持久卷。

| 路由或命令 | 用途 |
|---|---|
| `POST /api/platebath/blind/shift` | 锁定盲抽、处理加测挤位与实绩，签出分区处置 |
| `GET /api/platebath/blind/shift` | 查各班签出、分区处置依据与晚到挂账 |
| `GET /api/platebath/blind/zones/<作业区>` | 查单区历次原签校准记录 |
| `python -m platebath.entry blind-run` | 终端签出，`--shift-id` 必填，支持 `--extras/--started/--readbacks` JSON 文件 |
| `python -m platebath.entry blind-ledger` | 终端查看台账 |

`POST` 字段：`shift_id`（必填）、`capacity`（0–60）、`lock_day`、`extras`（`[{key,cohort,cost}]`）、`started_keys`（单号数组）、`readbacks`（`[[key,outcome,result_day]]`），可带 `records` 与 `as_of`，否则用样例。盲抽在实绩前锁定，`readbacks` 不影响抽谁；同一 `shift_id` 重跑返回原签、不重复占位。

```sh
docker compose exec -T app python -m platebath.entry blind-run \
  --shift-id SH-20261127-A --capacity 10 --lock-day 96 \
  --readbacks readbacks.json --started started.json --extras extras.json
```

被挤掉或缺实绩的区下一班转人工判读，其余区照常派单；晚到实绩只挂账，下一次校准自动补入。
