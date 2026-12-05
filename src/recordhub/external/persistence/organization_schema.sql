-- RecordHub 组织架构（MySQL 8.x / utf8mb4）
-- 事实源：本地数据库。飞书组织表仅作人工备份，不再被运行时读取。
-- 编号：D01 部门 / P001 人员 / M001 任职 / A001 骨干带教关系

CREATE TABLE IF NOT EXISTS org_department (
  department_id VARCHAR(16)  NOT NULL COMMENT 'D01',
  name          VARCHAR(128) NOT NULL,
  minister_id   VARCHAR(16)  NULL     COMMENT '部长（与该部门 role=部长 的任职一致）',
  active        TINYINT(1)   NOT NULL DEFAULT 1,
  updated_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (department_id),
  KEY idx_org_department_minister (minister_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='部门';

CREATE TABLE IF NOT EXISTS org_person (
  person_id          VARCHAR(16) NOT NULL COMMENT 'P001',
  name               VARCHAR(64) NOT NULL,
  org_office         VARCHAR(32) NULL     COMMENT '组织级职务：团队负责人 / 管理员',
  -- 只有团队负责人参与唯一约束（MySQL 唯一索引允许多个 NULL），管理员可以多人
  leader_key         VARCHAR(32) GENERATED ALWAYS AS (
                       IF(org_office = '团队负责人', org_office, NULL)
                     ) VIRTUAL,
  mobile             VARCHAR(32) NULL,
  open_id            VARCHAR(64) NULL     COMMENT '旧飞书 OpenID（历史数据，运行时不再读写）',
  home_department_id VARCHAR(16) NULL     COMMENT '主部门',
  wecom_account      VARCHAR(32) NOT NULL DEFAULT 'default' COMMENT '归属企业微信主体',
  wecom_userid       VARCHAR(64) NULL     COMMENT '企业微信 userid',
  active             TINYINT(1)  NOT NULL DEFAULT 1,
  updated_at         DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (person_id),
  UNIQUE KEY uk_org_person_leader (leader_key),
  UNIQUE KEY uk_org_person_wecom (wecom_account, wecom_userid),
  KEY idx_org_person_name (name),
  KEY idx_org_person_open_id (open_id), -- 旧索引：仅服务历史数据核查
  CONSTRAINT fk_org_person_home_department
    FOREIGN KEY (home_department_id) REFERENCES org_department (department_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人员';

CREATE TABLE IF NOT EXISTS org_membership (
  membership_id VARCHAR(16) NOT NULL COMMENT 'M001',
  person_id     VARCHAR(16) NOT NULL,
  department_id VARCHAR(16) NOT NULL,
  role          VARCHAR(32) NOT NULL COMMENT '该部门内的角色：基层学生/骨干学生/部长',
  updated_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (membership_id),
  UNIQUE KEY uk_org_membership (person_id, department_id),
  KEY idx_org_membership_department (department_id),
  CONSTRAINT fk_org_membership_person
    FOREIGN KEY (person_id) REFERENCES org_person (person_id) ON DELETE CASCADE,
  CONSTRAINT fk_org_membership_department
    FOREIGN KEY (department_id) REFERENCES org_department (department_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='任职（跨部门在此表体现为多行）';

CREATE TABLE IF NOT EXISTS org_backbone_assignment (
  assignment_id VARCHAR(16) NOT NULL COMMENT 'A001',
  department_id VARCHAR(16) NOT NULL,
  backbone_id   VARCHAR(16) NOT NULL COMMENT '审日志的骨干',
  student_id    VARCHAR(16) NOT NULL COMMENT '被审的同学',
  updated_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (assignment_id),
  -- 一个同学在一个部门只归一个骨干审
  UNIQUE KEY uk_org_backbone_assignment (department_id, student_id),
  KEY idx_org_backbone_assignment_backbone (department_id, backbone_id),
  CONSTRAINT fk_org_backbone_assignment_department
    FOREIGN KEY (department_id) REFERENCES org_department (department_id),
  CONSTRAINT fk_org_backbone_assignment_backbone
    FOREIGN KEY (backbone_id) REFERENCES org_person (person_id) ON DELETE CASCADE,
  CONSTRAINT fk_org_backbone_assignment_student
    FOREIGN KEY (student_id) REFERENCES org_person (person_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='骨干表：骨干审哪些同学的日志';

-- 部门骨干名单（部长审哪些骨干）：由任职表派生，不重复存事实
CREATE OR REPLACE VIEW v_department_backbone AS
SELECT department_id, person_id
FROM org_membership
WHERE role = '骨干学生';

-- 同一人同一天同部门多次提交更新同一份正式日志。
CREATE TABLE IF NOT EXISTS worklog_submission (
  submission_id VARCHAR(36) NOT NULL,
  person_id     VARCHAR(16) NOT NULL,
  department_id VARCHAR(16) NOT NULL,
  submitted_at  DATETIME    NOT NULL,
  target_date   DATE        NOT NULL,
  progress      TEXT        NOT NULL,
  difficulties  TEXT        NOT NULL,
  reflection    TEXT        NOT NULL,
  other_text    TEXT        NOT NULL,
  created_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (submission_id),
  UNIQUE KEY uk_worklog_submission (person_id, target_date, department_id),
  KEY idx_worklog_submission_date (target_date),
  CONSTRAINT fk_worklog_submission_person FOREIGN KEY (person_id) REFERENCES org_person (person_id),
  CONSTRAINT fk_worklog_submission_department FOREIGN KEY (department_id) REFERENCES org_department (department_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='正式工作日志';

-- 预约簿：调度任务的持久化账本，重启后按 due_at 续跑。
CREATE TABLE IF NOT EXISTS appointments (
  `key`      VARCHAR(191) NOT NULL,
  action     VARCHAR(64)  NOT NULL,
  payload    TEXT         NOT NULL,
  due_at     VARCHAR(40)  NOT NULL,
  expires_at VARCHAR(40)  NULL,
  lane       VARCHAR(32)  NOT NULL,
  status     VARCHAR(16)  NOT NULL,
  attempts   INT          NOT NULL DEFAULT 0,
  last_error TEXT         NULL,
  updated_at VARCHAR(40)  NOT NULL,
  PRIMARY KEY (`key`),
  KEY idx_appointments_due (status, due_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='调度预约';

-- 管理员告警：事故聚合、AI 分析队列、投递发件箱。
CREATE TABLE IF NOT EXISTS incidents (
  id             VARCHAR(64)  NOT NULL,
  fingerprint    VARCHAR(191) NULL,
  scope          TEXT         NOT NULL,
  count          INT          NOT NULL,
  reported_count INT          NOT NULL DEFAULT 0,
  urgent         TINYINT(1)   NOT NULL DEFAULT 0,
  last_report    DOUBLE       NOT NULL,
  updated        DOUBLE       NOT NULL,
  resolved       TINYINT(1)   NOT NULL DEFAULT 0,
  event          LONGTEXT     NULL,
  raw            LONGTEXT     NULL,
  evidence       LONGTEXT     NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_incidents_fingerprint (fingerprint),
  KEY idx_incidents_scope (scope(191))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='事故聚合';

CREATE TABLE IF NOT EXISTS analyses (
  id          VARCHAR(64) NOT NULL,
  incident_id VARCHAR(64) NOT NULL,
  created     DOUBLE      NOT NULL,
  queued_at   DOUBLE      NOT NULL DEFAULT 0,
  status      VARCHAR(16) NOT NULL,
  attempted   TINYINT(1)  NOT NULL DEFAULT 0,
  lease       DOUBLE      NOT NULL DEFAULT 0,
  owner       VARCHAR(64) NULL,
  event       LONGTEXT    NULL,
  raw         LONGTEXT    NULL,
  evidence    LONGTEXT    NULL,
  urgent      TINYINT(1)  NOT NULL,
  count       INT         NOT NULL,
  PRIMARY KEY (id),
  KEY idx_analyses_claim (status, lease)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='AI 分析队列';

CREATE TABLE IF NOT EXISTS outbox (
  id             VARCHAR(64) NOT NULL,
  incident_id    VARCHAR(64) NOT NULL,
  created        DOUBLE      NOT NULL,
  status         VARCHAR(16) NOT NULL,
  parts          LONGTEXT    NOT NULL,
  next_part      INT         NOT NULL DEFAULT 0,
  lease          DOUBLE      NOT NULL DEFAULT 0,
  owner          VARCHAR(64) NULL,
  retry_at       DOUBLE      NOT NULL DEFAULT 0,
  uncertain_since DOUBLE     NULL,
  error          TEXT        NULL,
  PRIMARY KEY (id),
  KEY idx_outbox_due (status, retry_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='告警投递发件箱';
