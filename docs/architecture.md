# 项目二 架构设计：员工信息管理系统

> 选题已由教师确认。MySQL 8.0 为权威写入库，MongoDB 为派生读模型，两者通过**事务性 Outbox + 独立 Worker** 单向最终一致同步。本轮不开发正式前端，仅提供可演示、可测试的 JSON API。

## 1. 总体架构

```
                        ┌──────────────────────────────────────────────┐
                        │              Flask JSON API                  │
                        │  命令侧(写)          │          查询侧(读)      │
                        └─────────┬────────────┴────────────┬───────────┘
                                  │ 写(事务)                  │ 只读
                                  ▼                          ▼
                        ┌──────────────────┐        ┌──────────────────┐
                        │   MySQL 权威库    │        │  MongoDB 派生库   │
                        │ staff_lab        │──Outbox│  staff_lab        │
                        │ employees        │ 事件表 │  employees(宽表)  │
                        │ salary_changes   │        │  dept_stats       │
                        │ departments      │        │  operation_logs   │
                        │ outbox_events    │        │  emp_no_counter   │
                        │ emp_seq          │        └──────────────────┘
                        └────────┬─────────┘             ▲
                                 │  拉取 PENDING 事件      │ 幂等 Upsert 投影
                                 ▼                         │
                        ┌──────────────────┐               │
                        │ Outbox Worker    │───────────────┘
                        │ (独立进程/线程)   │  按 event_id 升序、同聚合保序
                        └──────────────────┘
```

### 七条数据流向（对照指导书 2.2）

| # | 场景 | 数据流 | 读/写库 |
|---|------|--------|---------|
| 1 | 员工列表 | 客户端 → `/api/employees` → Mongo `employees` 分页/筛选/排序 | 读 Mongo |
| 2 | 员工详情 | `/api/employees/<no>` → Mongo 宽表；未命中回源 MySQL（只读不回写） | 读 Mongo，兜底读 MySQL |
| 3 | 新增员工 | POST → MySQL 事务：`employees` 插入 + `outbox_events` 写入；**不写 Mongo** | 写 MySQL |
| 4 | 调薪/调岗/改档 | PUT（带 `expected_version` 乐观锁）→ 事务：更新 `employees` + 写 `salary_changes` + 写事件 | 写 MySQL |
| 5 | 删除/恢复 | DELETE/restore → 事务：更新 `employees.deleted` 软删除标记 + 写事件 | 写 MySQL |
| 6 | 部门统计 | `/api/departments/stats` 读物化 `dept_stats`（秒开）；`/realtime` 走聚合对比 | 读 Mongo |
| 7 | 双库对账 | 对比 MySQL `employees` 与 Mongo `employees` → 缺档/薪资/状态/冗余差异 | 读两库，只报告不修复 |

## 2. MySQL 权威库设计

字符集 `utf8mb4`，引擎 `InnoDB`，隔离业务库 `staff_lab`，应用账号 `staff_app` 仅授权该库（不触碰既有 `staff_env_acceptance`）。

### 2.1 四张业务表 + 一张序列表

| 表 | 关键字段 | 约束 / 索引 |
|----|----------|-------------|
| `departments` | `dept_id`(PK), `name`, `manager` | `name` 唯一 |
| `employees` | `emp_no`(PK), `name`, `dept_id`(FK→departments), `salary` DECIMAL(10,2), `hire_date` DATE, `status` ENUM(active/resigned), `deleted` TINYINT, `profile` JSON, `version` INT, `created_at`, `updated_at` | 复合索引 `(dept_id, status)`；`version` 用于乐观锁 |
| `salary_changes` | `change_id`(PK 自增), `emp_no`(FK), `old_salary`, `new_salary`, `changed_at`, `operator` | 复合索引 `(emp_no, changed_at)` |
| `outbox_events` | `event_id`(PK 自增), `aggregate_id`(工号), `event_type`, `payload` JSON, `status` ENUM(PENDING/DONE/FAILED), `retry_count`, `last_error`, `created_at`, `available_at` | 复合索引 `(status, event_id)`、`(aggregate_id)` |
| `emp_seq` | `id`(PK=1), `last_no` BIGINT | 单行，权威工号来源 |

> 字段只增不减：在指导书要求的基础上增加 `deleted`（软删除）、`profile`（弹性档案权威源，JSON）、`version`（乐观锁）、`created_at/updated_at`。

### 2.2 工号生成（A4）

- **生产来源**：`emp_seq` 单行 + `UPDATE emp_seq SET last_no=LAST_INSERT_ID(last_no+1)` → `SELECT LAST_INSERT_ID()`，连接级原子，10 线程并发不重号（实测 200/200 唯一）。
- **对比实验**：Mongo `emp_no_counter` 集合 `findOneAndUpdate $inc` 同样并发安全，但**不作生产来源**，仅用于方案对比（见 `scripts/compare_empno.py`）。

## 3. MongoDB 派生库设计

数据库 `staff_lab`，四个集合，`_id` 即业务键以简化幂等 upsert。

| 集合 | 文档结构 | 索引 |
|------|----------|------|
| `employees`（宽表） | `_id`=工号, name, dept_id, dept_name, salary, hire_date, status, deleted, profile, version, last_event_id, projected_at | `_id` 唯一；`(dept_id, deleted)` 复合；`name`；`hire_date`；`(status, deleted)` |
| `dept_stats`（物化） | `_id`=dept_id, dept_name, count, avg/max/min_salary, refreshed_at | `count` 降序 |
| `operation_logs`（审计） | `_id`=event_id, action, emp_no, operator, before, after, created_at | TTL：`created_at` 30 天过期 |
| `emp_no_counter`（实验） | `_id`='emp_no', current_max | 默认 `_id` |

### 3.1 为什么宽表冗余 `dept_name`

列表/详情需要部门名称，宽表预连接避免每次查询关联权威库；部门变更极少，由投影时从权威库取最新名称写入。

## 4. Outbox 同步机制（核心）

### 4.1 写入（A1 事务边界）
任何员工写操作在**一个 MySQL 事务**内完成：① 更新 `employees`（含 `version+1`）→ ② 薪资变更时写 `salary_changes` → ③ 写一条 `outbox_events`（PENDING）。业务成功则事件必达；任一步失败整体回滚，不产生孤儿事件。请求内**绝不直接写 Mongo**。

### 4.2 投影（独立 Worker，A2 单向）
`scripts/run_worker.py` 独立进程循环调用 `projection.process_once()`：
- 拉取 `status='PENDING' AND available_at<=NOW()` 按 `event_id ASC` 排序的一批；
- 逐条 `replace_one({_id: emp_no}, doc, upsert=True)` 写宽表，`replace_one({_id: event_id})` 写操作日志；
- 重算受影响部门的物化统计；
- 成功 → 标 `DONE`。

### 4.3 幂等
- 宽表 `_id`=工号，重复投递 `replace_one` 结果不变；
- 操作日志 `_id`=事件号，重复投递不新增；
- 文档记录 `last_event_id`，已应用事件重试时直接跳过。

### 4.4 有序
- 事件按 `event_id` 全局递增，单 Worker 按序消费，天然保证同一员工事件顺序；
- `last_event_id` 守卫：若旧事件在新事件之后重试，因 `event_id <= last_event_id` 被跳过，**不会回滚已应用的新状态**（实测验证）；
- 同聚合内某事件失败会阻塞该聚合后续事件（加入 `blocked` 集合），保证不丢变更；跨聚合互不影响。

### 4.5 防丢 / 重试 / 失败
- 事件与业务同事务 → 业务成功事件必达；
- 只有投影成功才标 `DONE`，失败则 `retry_count+1`、`available_at` 指数退避（2s·2^n）；
- 超过 `OUTBOX_MAX_RETRY`（默认 5）标 `FAILED`，记录 `last_error`，**不自动修复**，交由对账/人工；
- 实测：构造坏事件（payload 缺 emp_no）→ 标 FAILED，不阻塞其他员工，对账仍干净。

## 5. 双库对账机制（F7）

`src/services/reconcile.py` 对比权威库与派生库 `employees`，输出四类差异，**只报告不自动修复**：

- 缺档 `missing`：MySQL 有、Mongo 无；
- 薪资差异 `salary_diff`：同一工号薪资不等；
- 状态差异 `status_diff`：`status` 或 `deleted` 标记不一致；
- 冗余 `extra`：Mongo 有、MySQL 无。

`scripts/reconcile.py` 为 CLI，差异为 0 退出码 0。验收全程多次对账均为 0。

## 6. 并发与一致性

| 机制 | 实现 | 效果 |
|------|------|------|
| 写并发防覆盖 | `employees.version` 乐观锁：`UPDATE ... WHERE emp_no=? AND version=?`，rowcount=0 → 409 | 并发修改不相互覆盖，返回 `current_version` 供重试 |
| 工号并发 | 权威序列 `LAST_INSERT_ID` 原子自增 | 10 线程 10 个不重复工号 |
| 跨库一致 | Outbox 单向最终一致 + 对账兜底 | Worker 停机 10 分钟级积压，重启后清零，对账归 0 |

## 7. 目录与运行

```
src/
  app.py                 # Flask 应用工厂 + 路由
  config.py              # 配置（本地凭据，不入库）
  db_mysql.py / db_mongo.py
  errors.py
  services/
    employee_service.py  # 命令侧：增改删恢复 + 乐观锁 + 薪资留痕 + 同事务写 Outbox
    projection.py        # Worker：幂等有序投影 + 部门统计
    query_service.py     # 查询侧：只读 Mongo
    reconcile.py         # 双库对账
sql/
  01_schema_mysql.sql    # 4 表 + 序列
  02_indexes_mongo.js    # 4 集合索引
  03_seed_departments.sql
scripts/
  apply_schema.py        # 建表建索引（凭据进程内读取）
  run_worker.py          # 独立 Worker
  reconcile.py           # 对账 CLI
  seed_data.py           # 生成 N 条演示数据（经 Outbox 投影）
  compare_empno.py       # 工号生成方案对比实验
  run_acceptance.py      # 综合验收（F1-F7 + N1-N4）
```

运行顺序：
```bash
.venv/bin/python scripts/apply_schema.py     # 建表建索引
.venv/bin/python scripts/run_worker.py &     # 启动同步 Worker
.venv/bin/python -m src.app                  # 启动 API (127.0.0.1:5000)
.venv/bin/python scripts/run_acceptance.py   # 跑验收
```
