# 阶段一：环境验收计划
仅验收基础设施；不实现员工、薪资、Outbox 或报表业务，不使用真实数据。

| 验收项 | 通过标准 | 证据 |
|---|---|---|
| Python / 依赖 | .venv 使用 3.12、与全局环境隔离；pip check 无冲突；4 项包可导入 | evidence/tests：解释器、依赖版本及检查输出 |
| Flask / Jinja2 | Flask 临时 test_client 返回 200，Jinja2 输出预期内容、转义有效，不开监听端口 | evidence/tests：断言结果 |
| MongoDB | 仅 127.0.0.1 已有服务；ping 后仅在本次 UUID 命名库插入、查询、更新、删除和清理；不得碰既有库 | evidence/tests：各步骤及清理结果，不保存真实数据 |
| MySQL 8.0 | 先查真实服务版本；用权限受限账号在明确批准的隔离测试库检查 InnoDB、utf8mb4、事务回滚及虚构记录读写；不改已有库、账号权限或配置 | evidence/tests：版本、事务与清理结果 |
| 双库协同 | 从 Trae 项目终端运行同一 Python 3.12 进程，用 PyMySQL 与 PyMongo 验证两个隔离目标，Flask test_client 验证结果处理；不使用业务代码 | evidence/tests：时间、解释器、目标别名、断言和退出状态 |
| Git | 先可在临时目录用匿名演示身份验证；Trae 可用后在本项目做首次真实本地提交；在用户确认前无远程地址或推送 | evidence/git：本地提交摘要；evidence/trae：面板 |
| Trae | 确认官方 Apple Silicon 包，获准安装后打开本项目，截图版本、编辑器、终端、虚拟环境和源代码管理面板 | evidence/trae：实际操作截图 |
| AI 调试 | 只在真实报错时记录问题、分析、修改和复测；没有就记无，不补造 | evidence/ai：脱敏记录 |

证据建议命名：YYYYMMDD-HHMM-验收项-结果。保存前遮挡邮箱、学号、姓名、口令、令牌、完整连接串及无关文件路径。录入 PASS 必须有实际通过的操作，待授权或未运行均标为未通过验收。

## 实测后的复跑
从 TRAE 内置终端运行 `.venv/bin/python -B scripts/check_dual_db.py`。脚本固定本机地址与隔离测试库，使用本地忽略目录中的最小权限账号，不要把 `local-data/` 放入提交压缩包。每次验收仅操作本轮测试表和本轮随机命名 MongoDB 库。最终证据链接见同目录的实测记录。

MySQL 登录后不会自动启动。如重启或主动关停，先检查 3306 未被其他服务占用，再按下面方式手动启动；不重新初始化数据目录，不执行 `brew services start`。如需停机，只对同一运行目录的 MySQL 进程请求正常关闭。

```zsh
r=$(mktemp -d /private/tmp/staff-mysql80.XXXXXX)
printf '%s\n' "$r" > local-data/mysql-runtime
/opt/homebrew/opt/mysql@8.0/bin/mysqld --no-defaults \
  --datadir=/opt/homebrew/var/mysql --socket="$r/mysql.sock" --pid-file="$r/mysqld.pid" \
  --bind-address=127.0.0.1 --port=3306 --mysqlx=OFF --skip-name-resolve \
  --default-storage-engine=InnoDB --character-set-server=utf8mb4 --log-error="$r/mysql.log"
```
