-- =====================================================================
-- 项目二 员工信息管理系统 - MySQL 权威库 schema
-- 数据库：staff_lab  字符集：utf8mb4  引擎：InnoDB
-- 四张业务表：departments / employees / salary_changes / outbox_events
-- 外加一张工号序列表 emp_seq（权威工号来源，非派生库计数器）
-- 幂等：可重复执行，不破坏既有数据
-- =====================================================================

CREATE TABLE IF NOT EXISTS departments (
    dept_id   VARCHAR(16)  NOT NULL COMMENT '部门标识',
    name      VARCHAR(64)  NOT NULL COMMENT '部门名称',
    manager   VARCHAR(64)  DEFAULT NULL COMMENT '负责人',
    PRIMARY KEY (dept_id),
    UNIQUE KEY uk_dept_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='部门表';

CREATE TABLE IF NOT EXISTS employees (
    emp_no     VARCHAR(16)   NOT NULL COMMENT '工号（业务主键，权威库生成）',
    name       VARCHAR(64)   NOT NULL COMMENT '姓名',
    dept_id    VARCHAR(16)   NOT NULL COMMENT '部门',
    salary     DECIMAL(10,2) NOT NULL COMMENT '当前薪资',
    hire_date  DATE          NOT NULL COMMENT '入职时间',
    status     ENUM('active','resigned') NOT NULL DEFAULT 'active' COMMENT '在职状态',
    deleted    TINYINT(1)    NOT NULL DEFAULT 0 COMMENT '软删除标记：0正常 1已删除',
    profile    JSON          DEFAULT NULL COMMENT '弹性档案（技能/项目/证书），权威源',
    version    INT           NOT NULL DEFAULT 1 COMMENT '乐观锁版本号',
    created_at DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (emp_no),
    KEY idx_dept_status (dept_id, status),
    CONSTRAINT fk_emp_dept FOREIGN KEY (dept_id) REFERENCES departments (dept_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='员工主档表';

CREATE TABLE IF NOT EXISTS salary_changes (
    change_id   BIGINT        NOT NULL AUTO_INCREMENT COMMENT '流水号',
    emp_no      VARCHAR(16)   NOT NULL COMMENT '工号',
    old_salary  DECIMAL(10,2) NOT NULL COMMENT '变更前薪资',
    new_salary  DECIMAL(10,2) NOT NULL COMMENT '变更后薪资',
    changed_at  DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '变更时间',
    operator    VARCHAR(64)   NOT NULL COMMENT '操作人',
    PRIMARY KEY (change_id),
    KEY idx_emp_time (emp_no, changed_at),
    CONSTRAINT fk_sal_emp FOREIGN KEY (emp_no) REFERENCES employees (emp_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='薪资流水表';

CREATE TABLE IF NOT EXISTS outbox_events (
    event_id     BIGINT       NOT NULL AUTO_INCREMENT COMMENT '事件号（全局递增，决定投递顺序）',
    aggregate_id VARCHAR(64)  NOT NULL COMMENT '聚合标识（工号）',
    event_type   VARCHAR(32)  NOT NULL COMMENT '事件类型：employee.upsert / employee.delete 等',
    payload      JSON         NOT NULL COMMENT '事件负载（员工快照 + 操作信息）',
    status       ENUM('PENDING','DONE','FAILED') NOT NULL DEFAULT 'PENDING' COMMENT '投递状态',
    retry_count  INT          NOT NULL DEFAULT 0 COMMENT '重试次数',
    last_error   TEXT         DEFAULT NULL COMMENT '最近一次错误',
    created_at   DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '创建时间 UTC',
    available_at DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) COMMENT '可投递时间 UTC',
    completed_at DATETIME(6) DEFAULT NULL COMMENT '完成投影 UTC',
    PRIMARY KEY (event_id),
    KEY idx_status_event (status, event_id),
    KEY idx_aggregate_event (aggregate_id, event_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='事务性发件箱（Outbox）事件表';

-- 权威工号序列：单行，原子自增（LAST_INSERT_ID 技巧），并发安全
CREATE TABLE IF NOT EXISTS emp_seq (
    id      TINYINT NOT NULL DEFAULT 1,
    last_no BIGINT  NOT NULL DEFAULT 0,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='工号序列（权威来源）';

INSERT IGNORE INTO emp_seq (id, last_no) VALUES (1, 0);
