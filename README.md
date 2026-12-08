# 员工信息管理系统 · 项目二

教师已确认选题。MySQL 8.0 是写入权威库；独立 Worker 从事务性 Outbox 投影到 MongoDB。Flask 提供本地 JSON API，**正式前端不在当前仓库快照中**。先完成后端验收，再做页面和最终交付。

- [架构与指导书七条路径](docs/architecture.md)
- [隔离验收报告及需求矩阵](docs/test-report.md)
- [环境验收](docs/environment-results-20261208.md)

## 从空环境启动

1. 在 TRAE 打开本目录；从内置终端使用 Python 3.12 的 `.venv`，已有环境不重复安装。空环境才执行 `python3.12 -m venv .venv` 和 `.venv/bin/python -m pip install -r requirements.txt`。
2. 使用 MySQL 8.0（InnoDB、`utf8mb4`）及本机 MongoDB。本轮实测 MongoDB 8.0；单文档更新管道和报表 `$unionWith` 需要 MongoDB ≥4.4，无需 MongoDB 副本集。仅在本机使用，不监听公网。
3. 由本机 DBA 在**明确批准的数据库**执行 `sql/00_bootstrap_mysql.sql`，为初始化账户授予该库的 DDL 权限，为运行账户授予该库需要的查询、插入、更新权限，不授予全局权限。MongoDB 初始化角色可建索引及写入部门目录；应用端只需相应库范围内的权限，不要关闭已有认证。
4. 从 `.env.example` 复制本地配置并手动填值；应用读取**已导出的环境变量**，不会自动读取 `.env`。也兼容本地忽略的 `local-data/staff-app.json`，不把任何真实凭据传入命令历史或 Git。确认 MySQL / MongoDB 库名与 `--target` 完全一致。以下为默认示例；对独立环境替换为其库名：

```zsh
.venv/bin/python scripts/apply_schema.py --target staff_lab
.venv/bin/python scripts/run_worker.py
# 另开 TRAE 内置终端；本机 5000 被系统进程占用，默认使用 5051
.venv/bin/python -m src.app
```

`apply_schema.py` 对当前结构可重复执行、不会清库或重置序列。应用启动只监听 `127.0.0.1`。部门主数据由初始化同步到 MongoDB，本轮不提供部门在线维护入口。API 使用服务端 `local-demo` 作为**本地演示标识**，不是人员级认证；禁止用此运行模式处理真实员工数据。

### 已有业务库升级

本轮未切换或迁移原 `staff_lab`。旧库启用修复版之前，先停写入和旧 Worker、备份两库，**在复制库中**审核未完成/旧 `DONE` 事件及历史审计，确认旧本地时间的时区，再演练升级。已批准后才用 `apply_schema.py --target <同名库> --upgrade-existing` 更新 SQL 字段及索引。其作用不是修复旧业务数据：已有 Mongo 浮点薪资、旧水位、旧时区、漏日志和统计都需在复制库单独回放验证；不在原库使用清理或批量标 DONE。旧事件缺 `completed_at` 不纳入新 N3 样本。

### 接口速查

| 路径 | 方法与语义 |
|---|---|
| `/api/employees` | GET 分页（默认 20）、部门、入职日期组合筛选、工号升降序；POST 新增 |
| `/api/employees/<工号>` | GET 主档/档案（未命中只读回源）；PUT 传正整数 `expected_version`；DELETE 软删除 |
| `/api/employees/<工号>/restore` | POST 恢复软删除记录；离职需另改状态 |
| `/api/employees/<工号>/salary-changes` | GET 只读薪资流水；金额返回两位小数的字符串 |
| `/api/departments/stats`、`/api/departments/stats/realtime` | GET MongoDB 物化与单次实时聚合；均不依赖 MySQL 在线 |
| `/api/outbox/status` | GET PENDING/DONE/FAILED 计数 |

## 验收与恢复

```zsh
.venv/bin/python scripts/run_acceptance.py core
.venv/bin/python scripts/run_acceptance.py n4
.venv/bin/python scripts/reconcile.py       # 只读；退出码 0=清洁、2=同步中、1=失败或差异
```

两个验收命令自动启动**独立临时实例**：MySQL 仅用 Unix socket，MongoDB 仅用临时回环端口；随机库名、双库标记且不会使用业务账户。N4 至少需要 600 秒。运行期间不必关现有数据库或 Worker。造数、计数器及重建脚本在普通业务配置下直接拒绝，不要绕过。遇到 `OUTBOX_FAILED`，先确认事件和故障原因、停 Worker，再用 `scripts/replay_failed.py --target <库名> --event-id <事件号> --confirm-replay <相同事件号>` 单条重新入队，然后启动 Worker；不手工修改批次状态。

## 交付

待补：正式页面、GitHub 链接、源码压缩包、个人电子报告和真实 Trae/智能体过程截图。按教师最新口径统一打包，名称 `学号+姓名`；源码仓库及压缩包不得包含 `.env`、`local-data/`、`.venv/`、未脱敏证据或真实员工数据。公开前确认 Git 元数据中的个人信息，不在本项目自动创建、公开或推送仓库。
