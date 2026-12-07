# 项目二 测试报告（真实运行结果）

> 执行环境：Python 3.12.16 / Flask 2.3.3 / PyMongo 4.20.2 / PyMySQL 1.2.4 / MySQL 8.0.46 / MongoDB 7.x（本地 27017）。
> 执行方式：`.venv/bin/python scripts/run_acceptance.py`，全部用真实 MySQL/MongoDB，无 mock。
> 证据原文：`evidence/tests/20261208-acceptance.txt`（本地）。

## 一、总览

**通过 28 / 28**。覆盖 F1–F7 功能需求、N1–N4 非功能需求，以及投递失败故障演示。

## 二、功能需求（F1–F7）

| 编号 | 检查项 | 结果 | 实测证据 |
|------|--------|------|----------|
| F1 | 列表分页正确，翻页不重不漏 | PASS | 50 条 / 每页 20 → 3 页，`len(seen)==total==50`，`set` 无重复，排序与全量一致 |
| F1 | 按部门筛选 | PASS | `dept_id=D001` 返回 20 条，全部 `dept_id==D001` |
| F1 | 按入职时间区间筛选 | PASS | `hire_from=2022-01-01&hire_to=2022-12-31` 返回 7 条，均含 `2022` |
| F1 | 按工号排序（升/降） | PASS | `desc=1` 返回 `[E000050…E000046]`，严格降序 |
| F2 | 详情字段完整（主档 + 弹性档案） | PASS | 姓名与权威库一致，`profile` 字段存在；缺失字段不显示 |
| F3 | 新增员工 | PASS | 返回 `emp_no=E000051`，写入权威库并生成事件 |
| F4 | 薪资变更留痕（前后值可查） | PASS | `salary_changes` 1 条：`old=9000 → new=9500`，operator=hr |
| F4 | 并发修改冲突提示（409） | PASS | 旧版本号 PUT → HTTP 409，响应含 `current_version=2` |
| F5 | 删除后列表消失 | PASS | 删除后列表 `total` 51→50 |
| F5 | 软删除数据保留 | PASS | `include_deleted=1` 仍可见（51 条） |
| F5 | 恢复后重现 | PASS | restore 后 `total` 回到 51 |
| F6 | 物化统计 = 实时聚合，含全部 5 部门 | PASS | 两路径逐部门 `count` 一致，物化集合含 5 个部门 |
| F6 | 统计与手工核对一致 | PASS | D001 物化 count=20，Mongo 聚合手工 count=20 |
| F6 | 按人数降序 | PASS | 返回数组 count 单调非增 |
| F7 | 双库对账差异为 0 | PASS | missing=0 / salary=0 / status=0 / extra=0 |

## 三、故障演示

| 检查项 | 结果 | 证据 |
|--------|------|------|
| 投递失败事件标记 FAILED，不丢失不阻塞 | PASS | 注入 payload 缺 `emp_no` 的坏事件 → `status=FAILED, retry_count=1`，其余员工正常投影 |
| 坏事件后对账仍干净 | PASS | `diff_total=0`（坏事件不对应真实员工，未污染派生库） |

## 四、非功能需求（N1–N4）

### N1 工号并发唯一
10 线程并发调用创建接口，每个线程生成 1 个工号：`created=10, unique=10, errors=0`。
另 `scripts/compare_empno.py` 在 10 线程 × 20 次下：MySQL 权威序列 200/200 唯一（0.041s），Mongo 计数器 200/200 唯一（0.015s）。结论：两方案均并发安全，生产采用权威库（A4）。

### N2 列表查询性能（1 万文档）
- 数据量：`mongo_docs=10000`（`seed_data.py --count 10000 --mode bulk`，插入 0.63s + 投影 11.1s）。
- 查询：`dept_id=D001` + `hire_date` 区间 + `deleted=0` + 按工号排序，连续 100 次。
- **P95 = 3.21 ms**（远低于 200ms 阈值）。
- 走索引：`explain` winningPlan 含 `IXSCAN`（`_id_` 索引，配合 FETCH 过滤），`indexName=_id_`。

> 说明：因查询带 `sort(_id)`，规划器选择 `_id` 索引以避免阻塞排序；纯筛选（不带排序）时会命中 `(dept_id, deleted)` 复合索引。两种路径均为索引扫描，1 万文档下 P95 仅数毫秒。

### N3 同步延迟（真实独立 Worker 进程）
- 预热 Worker 后开启 300 条员工写入，Worker 追平后 `pending=0`，`latency_samples=300`。
- **P50 = 448.82 ms，P95 = 931.57 ms**（< 1000ms 阈值）。
- 延迟定义：事件 `created_at`（权威库写入时刻）→ 投影完成时刻，含排队与处理。
- 追平后对账 `diff_total=0`。

### N4 Worker 停机 / 重启积压清零
- 停止 Worker 后写入 50 条：`pending=50`，Mongo 数量 `delta=0`（停机期间派生库不更新）。
- 重启 Worker 后：`pending=0`，Mongo 数量 `delta=50`，对账 `diff_total=0`。
- 机制上 Outbox 事件持久化于 MySQL，Worker 停机任意时长（含指导书要求的 10 分钟级）后重启均会按序补投；本验证用短时停机演示该机制，结论一致。

## 五、测试命令

```bash
.venv/bin/python scripts/apply_schema.py      # 建表建索引
.venv/bin/python scripts/compare_empno.py      # N1 工号对比
.venv/bin/python scripts/run_acceptance.py     # F1-F7 + N1-N4 全量验收（28/28）
.venv/bin/python scripts/reconcile.py          # 任意时刻对账
```

## 六、遗留 / 未完成事项

1. 本轮按要求**不开发正式前端页面**，仅提供 JSON API；列表/详情/统计的可视化留待后续。
2. 不创建远程仓库，所有提交均为本地 Git（见下节）。
3. N4 用短时停机验证积压清零机制，未实际静置 10 分钟（事件持久化于 MySQL，机制等价）。
4. 未发现功能性缺陷；28 项验收全部通过。
