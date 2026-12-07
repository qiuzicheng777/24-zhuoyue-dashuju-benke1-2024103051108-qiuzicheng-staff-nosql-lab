# 员工信息管理系统（项目二，教师已确认选题）

MySQL 8.0（权威写入）→ 事务性 Outbox → 独立 Worker → MongoDB（派生读模型）。
最终一致、幂等同步、乐观锁并发、双库对账。本轮**不开发正式前端**，提供可演示、可测试的 JSON API。

## 快速开始

```bash
# 1. 建表建索引（凭据从 local-data/ 进程内读取，不进仓库）
.venv/bin/python scripts/apply_schema.py

# 2. 启动 Outbox 同步 Worker（独立进程）
.venv/bin/python scripts/run_worker.py

# 3. 另开终端启动 API
.venv/bin/python -m src.app            # http://127.0.0.1:5000

# 4. 跑全量验收
.venv/bin/python scripts/run_acceptance.py
```

## 主要接口（JSON）

| 方法 | 路径 | 说明 | 读写 |
|------|------|------|------|
| GET | `/api/employees` | 列表（page/size/dept_id/hire_from/hire_to/sort/desc/include_deleted） | 读 Mongo |
| GET | `/api/employees/<emp_no>` | 详情（未命中回源 MySQL） | 读 Mongo |
| POST | `/api/employees` | 新增 | 写 MySQL + Outbox |
| PUT | `/api/employees/<emp_no>` | 修改（body 含 `expected_version` 乐观锁） | 写 MySQL + Outbox |
| DELETE | `/api/employees/<emp_no>` | 软删除 | 写 MySQL + Outbox |
| POST | `/api/employees/<emp_no>/restore` | 恢复 | 写 MySQL + Outbox |
| GET | `/api/employees/<emp_no>/salary-changes` | 薪资流水 | 读 MySQL |
| GET | `/api/departments` | 部门列表 | 读 MySQL |
| GET | `/api/departments/stats` | 部门统计（物化，秒开） | 读 Mongo |
| GET | `/api/departments/stats/realtime` | 部门统计（实时聚合，对比用） | 读 Mongo |
| GET | `/api/outbox/status` | Outbox 投递状态 | 读 MySQL |

## 目录

- `src/`：业务源码（`app.py` 路由、`services/` 命令/投影/查询/对账）
- `sql/`：MySQL 建表脚本（4 表 + 序列）、MongoDB 集合索引脚本
- `scripts/`：建表、Worker、对账、种子数据、工号对比、综合验收
- `docs/`：[架构设计](docs/architecture.md)、[测试报告](docs/test-report.md)、环境验收记录
- `evidence/`：真实运行证据（仅本地，不进仓库）

## 设计要点

- **A1 事务边界**：员工写 + 薪资流水 + Outbox 事件在同一 MySQL 事务内提交，请求内不双写。
- **A2 单向同步**：只允许 MySQL → MongoDB，Worker 幂等投影。
- **A3 派生库只读**：查询侧不写 Mongo；详情未命中只读回源，不回写。
- **A4 工号权威生成**：`emp_seq` + `LAST_INSERT_ID` 原子自增（10 线程并发不重号）；Mongo 计数器仅作对比实验。
- **A5 双写一致**：Outbox 事件与业务同事务，业务成功事件必达。
- **F4 并发防覆盖**：`version` 乐观锁，冲突返回 409 + `current_version`。
- **F7 对账**：缺档 / 薪资差异 / 状态差异 / 冗余，只报告不自动修复。

验收结果：28/28 通过（见 [测试报告](docs/test-report.md)）。
