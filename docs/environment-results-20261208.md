# 阶段一实测记录（2026-12-08）

暂定项目二，等待教师最终确认。未进行正式业务开发，未创建本项目正式 Git 提交或远程仓库。

| 项目 | 结果 | 证据 |
|---|---|---|
| 原始资料/项目隔离 | PASS：首轮原有 53 个常规文件 SHA-256 全部一致；续做阶段只写项目目录和授权安装位置，未操作原资料 | evidence/tests/20261208-original-sha256.txt |
| Python / 依赖 | PASS（沿用）：Python 3.12.16 arm64，Flask 2.3.3、Jinja2 3.1.6、PyMySQL 1.2.4、PyMongo 4.20.2；不重复安装 | evidence/tests/20261208-python-stack.txt |
| Flask + Jinja2 | PASS（沿用）：test_client 返回 200，模板转义通过，无 HTTP 监听 | evidence/tests/20261208-python-stack.txt |
| MongoDB 单库 | PASS（沿用）：8.0.34 standalone；插入/查询/更新/删除及清理通过 | evidence/tests/20261208-mongodb.txt |
| Git CLI | PASS：Apple Git 2.50.1；首轮临时仓库实测 add/commit/log、无远程，本轮从 TRAE 终端确认可调用 | evidence/git/20261208-local-git.txt、evidence/tests/20261208-trae-dual-db-final.txt |
| oe-control | PASS：向来宾发送正常关机请求，状态 stopped；未强制关机，未删除虚拟机数据，不再排查来宾 MySQL | evidence/tests/20261208-utm-shutdown.txt |
| MySQL 安装与范围 | PASS：官方 Homebrew mysql@8.0 8.0.46_6（服务端 8.0.46，arm64），只监听 127.0.0.1:3306；关闭 X Plugin；无注册的登录服务 | evidence/tests/20261208-mysql-install.txt、20261208-mysql-runtime.txt |
| MySQL 连接、存储和事务 | PASS：独立账号，经 TCP 连接、确认测试表 InnoDB/utf8mb4，独立连接读到已提交记录且未读到回滚记录；中文及 emoji 往返成功 | evidence/tests/20261208-trae-dual-db-final.txt |
| TRAE 安装与工作区 | PASS：中国官网 ARM64 3.4.30，发行构建 2.3.113839，Apple Notarized Developer ID；启动并打开 staff-nosql-lab | evidence/trae/20261208-install-signature.txt、20261208-dual-db-terminal.jpg |
| TRAE 内 Flask + 双库 | PASS：原 .venv 中 Flask test_client HTTP 200；PyMySQL 读 MySQL，再由 PyMongo 写入和回读；本次 MySQL 测试表及随机 MongoDB 临时库均已清理 | evidence/tests/20261208-trae-dual-db-final.txt、evidence/trae/20261208-dual-db-terminal.jpg |

初次后台进程未持续监听；本轮从 TRAE 内置终端手动启动成功并留存真实结果。证据以 final 实测为准，不覆盖首次失败记录。凭据仅存本地忽略目录，不复制到截图、文档、仓库或提交包。TRAE 本地 IDE 和终端不需要登录；正式阶段如需 AI 调试留痕，由学生本人登录，后续再产生真实的 Git 面板与提交证据。
