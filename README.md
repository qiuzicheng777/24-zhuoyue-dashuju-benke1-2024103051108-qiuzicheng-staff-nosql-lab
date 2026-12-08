# 员工信息管理系统 · 项目二

教师已确认选题。MySQL 8.0 是写入权威库；独立 Worker 从事务性 Outbox 投影到 MongoDB。Flask 提供正式企业级人力资源管理后台页面（本地静态资源，零外部 CDN）及本地 JSON API。

- [架构与指导书七条路径](docs/architecture.md)
- [后端隔离验收报告及需求矩阵](docs/test-report.md)
- [前端与真实浏览器验收记录](docs/frontend-acceptance.md)
- [最终验收与 Gemini 资料索引](docs/final-handoff.md)
- [环境验收](docs/environment-results-20261208.md)

## 从空环境启动

隔离演示及回归脚本默认用于 Apple Silicon macOS：需要 Homebrew 的 MySQL 8.0 和 MongoDB 可执行文件，默认路径为 `/opt/homebrew/opt/mysql@8.0/bin/mysqld` 和 `/opt/homebrew/bin/mongod`。Node.js 仅用于前端状态单测，不是 Web 运行依赖。

1. 在 TRAE 打开本目录；从内置终端使用 Python 3.12 的 `.venv`，已有环境不重复安装。空环境才执行 `python3.12 -m venv .venv` 和 `.venv/bin/python -m pip install -r requirements.txt`。
2. 使用 MySQL 8.0（InnoDB、`utf8mb4`）及本机 MongoDB。本轮实测 MongoDB 8.0；单文档更新管道和报表 `$unionWith` 需要 MongoDB ≥4.4，无需 MongoDB 副本集。仅在本机使用，不监听公网。
3. 由本机 DBA 在**明确批准的数据库**执行 `sql/00_bootstrap_mysql.sql`，为初始化账户授予该库的 DDL 权限，为运行账户授予该库需要的查询、插入、更新权限，不授予全局权限。MongoDB 初始化角色可建索引及写入部门目录；应用端只需相应库范围内的权限，不要关闭已有认证。
4. 从 `.env.example` 复制本地配置并手动填值；应用读取**已导出的环境变量**，不会自动读取 `.env`。也兼容本地忽略的 `local-data/staff-app.json`，不把任何真实凭据传入命令历史或 Git。确认 MySQL / MongoDB 库名与 `--target` 完全一致。以下为默认示例；对独立环境替换为其库名：

```zsh
.venv/bin/python scripts/apply_schema.py --target staff_lab
.venv/bin/python scripts/run_worker.py
# 另开 TRAE 内置终端；本机 5000 被系统进程占用，默认使用 5051
.venv/bin/python -m src.app
# 浏览器访问 http://127.0.0.1:5051
```

### 独立联调演示环境（推荐，不触碰原业务库）

如需在不影响原有 `staff_lab` 的前提下直接体验完整双库管理后台，可运行一键隔离联调脚本（自动拉起临时 MySQL socket + 临时 MongoDB + Worker + Flask，并经由权威库预置 25 条演示员工）：

```zsh
.venv/bin/python scripts/run_demo_env.py --port 5051
# 看到 DEMO_ENV_READY 后浏览器访问 http://127.0.0.1:5051，Ctrl+C 退出即自动清理临时实例
```

`apply_schema.py` 对当前结构可重复执行、不会清库或重置序列。应用启动只监听 `127.0.0.1`。部门主数据由初始化同步到 MongoDB，本轮不提供部门在线维护入口。API 使用服务端 `local-demo` 作为**本地演示标识**，不是人员级认证；禁止用此运行模式处理真实员工数据。

### 已有业务库升级

本轮未切换或迁移原 `staff_lab`。旧库启用修复版之前，先停写入和旧 Worker、备份两库，**在复制库中**审核未完成/旧 `DONE` 事件及历史审计，确认旧本地时间的时区，再演练升级。已批准后才用 `apply_schema.py --target <同名库> --upgrade-existing` 更新 SQL 字段及索引。其作用不是修复旧业务数据：已有 Mongo 浮点薪资、旧水位、旧时区、漏日志和统计都需在复制库单独回放验证；不在原库使用清理或批量标 DONE。旧事件缺 `completed_at` 不纳入新 N3 样本。

### 页面与接口速查

| 路径 | 方法与语义 |
|---|---|
| `/` | GET 正式人力资源管理后台页面（员工管理、部门统计、同步与对账监控） |
| `/api/info` | GET 项目与接口清单摘要 JSON |
| `/api/employees` | GET 分页（默认 20）、部门、入职日期组合筛选、工号升降序；POST 新增 |
| `/api/employees/<工号>` | GET 主档/档案（未命中只读回源）；PUT 传正整数 `expected_version`；DELETE 软删除 |
| `/api/employees/<工号>/restore` | POST 恢复软删除记录；离职需另改状态 |
| `/api/employees/<工号>/salary-changes` | GET 只读薪资流水；金额返回两位小数的字符串 |
| `/api/departments/stats`、`/api/departments/stats/realtime` | GET MongoDB 物化与单次实时聚合；均不依赖 MySQL 在线 |
| `/api/outbox/status` | GET PENDING/DONE/FAILED 计数 |
| `/api/reconcile` | GET 只读双库对账状态（CLEAN/SYNCING/DIRTY/FAILED_EVENTS）、差异统计与水位 |
| `/api/operation-logs` | GET 只读 MongoDB 投影审计日志（支持 `emp_no` 与 `limit` 筛选） |

## 验收与恢复

```zsh
.venv/bin/python scripts/run_acceptance.py core
.venv/bin/python scripts/run_acceptance.py n4
.venv/bin/python tests/test_web_endpoints.py  # 前端页面与新增只读接口独立回归
.venv/bin/python scripts/reconcile.py         # 只读；退出码 0=清洁、2=同步中、1=失败或差异
```

### 阶段验收矩阵（截至当前）

| 范围 | 后端/架构验收 | 前端/浏览器验收 |
|---|---|---|
| A1–A6（单向最终一致、事务性 Outbox、权威发号） | PASS | 只读页面流程已有浏览器记录；事务和保序依据后端验收 |
| F1–F7（列表分页、弹性档案、增改调岗调薪、409 冲突、离职/软删/恢复、统计、对账） | PASS | PASS（独立联调环境真实浏览器 9 项全通） |
| N1–N4（并发发号、万级索引查询、异步延迟、600 秒停机恢复） | PASS | 核心证据沿用原后端；不等于真实浏览器性能测试 |

核心、N4 和 Web 接口回归均使用**独立临时实例**：MySQL 仅用 Unix socket，MongoDB 仅用临时回环端口；随机库名、双库标记且不会使用业务账户。N4 至少需要 600 秒。运行期间不必关现有数据库或 Worker。造数、计数器及重建脚本在普通业务配置下直接拒绝，不要绕过。遇到 `OUTBOX_FAILED`，先确认事件和故障原因、停 Worker，再用 `scripts/replay_failed.py --target <库名> --event-id <事件号> --confirm-replay <相同事件号>` 单条重新入队，然后启动 Worker；不手工修改批次状态。

## 交付

已完成：后端核心与隔离验收、正式前端页面、真实浏览器联调验收及脱敏运行截图（本地保存在 `evidence/browser/`）。  
待补：GitHub 仓库链接、源码压缩包、个人电子报告、足够的真实智能体开发过程截图和按教师最新口径统一打包（名称 `学号+姓名`）。源码仓库及压缩包不得包含 `.env`、`local-data/`、`.venv/`、未脱敏证据或真实员工数据。公开前确认 Git 元数据中的个人信息，不在本项目自动创建、公开或推送仓库。
