CREATE TABLE IF NOT EXISTS worklog_ai_evaluation (
  submission_id VARCHAR(36) NOT NULL PRIMARY KEY,
  positive TEXT NOT NULL,
  improvement TEXT NOT NULL,
  generated_at DATETIME(6) NOT NULL,
  FOREIGN KEY (submission_id) REFERENCES worklog_submission (submission_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS worklog_review_task (
  submission_id VARCHAR(36) NOT NULL,
  reviewer_id VARCHAR(16) NOT NULL,
  PRIMARY KEY (submission_id, reviewer_id),
  FOREIGN KEY (submission_id) REFERENCES worklog_submission (submission_id),
  FOREIGN KEY (reviewer_id) REFERENCES org_person (person_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS worklog_review_submission (
  submission_id VARCHAR(36) NOT NULL,
  reviewer_id VARCHAR(16) NOT NULL,
  positive_edit TEXT NULL,
  improvement_edit TEXT NULL,
  submitted_at DATETIME(6) NOT NULL,
  PRIMARY KEY (submission_id, reviewer_id),
  FOREIGN KEY (submission_id, reviewer_id) REFERENCES worklog_review_task (submission_id, reviewer_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS analysis_cycle (
  cycle_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind VARCHAR(16) NOT NULL,
  period_start DATE NOT NULL,
  period_end DATE NOT NULL,
  scheduled_date DATE NOT NULL,
  review_deadline_at DATETIME(6) NOT NULL,
  UNIQUE KEY uk_analysis_cycle_period (kind, period_start, period_end),
  UNIQUE KEY uk_analysis_cycle_schedule (kind, scheduled_date),
  CHECK (kind IN ('stage', 'monthly')),
  CHECK (period_end >= period_start)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS department_analysis (
  analysis_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  cycle_id BIGINT NOT NULL,
  department_id VARCHAR(16) NOT NULL,
  reviewer_id VARCHAR(16) NOT NULL,
  review_submitted_at DATETIME(6) NULL,
  UNIQUE KEY uk_department_analysis (cycle_id, department_id),
  KEY idx_department_analysis_reviewer (reviewer_id, cycle_id),
  FOREIGN KEY (cycle_id) REFERENCES analysis_cycle (cycle_id),
  FOREIGN KEY (department_id) REFERENCES org_department (department_id),
  FOREIGN KEY (reviewer_id) REFERENCES org_person (person_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS department_stage_progress (
  analysis_id BIGINT NOT NULL PRIMARY KEY,
  draft_text TEXT NOT NULL,
  edited_text TEXT NULL,
  FOREIGN KEY (analysis_id) REFERENCES department_analysis (analysis_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS department_monthly_personnel (
  analysis_id BIGINT NOT NULL PRIMARY KEY,
  draft_text TEXT NOT NULL,
  edited_text TEXT NULL,
  FOREIGN KEY (analysis_id) REFERENCES department_analysis (analysis_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS department_monthly_ideas (
  analysis_id BIGINT NOT NULL PRIMARY KEY,
  draft_text TEXT NOT NULL,
  edited_text TEXT NULL,
  FOREIGN KEY (analysis_id) REFERENCES department_analysis (analysis_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS department_monthly_meeting_focus (
  analysis_id BIGINT NOT NULL PRIMARY KEY,
  draft_text TEXT NOT NULL,
  edited_text TEXT NULL,
  FOREIGN KEY (analysis_id) REFERENCES department_analysis (analysis_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS worklog_submission_stats (
  stat_date     DATE        NOT NULL COMMENT '统计的日志日期',
  department_id VARCHAR(16) NOT NULL,
  expected      INT         NOT NULL DEFAULT 0 COMMENT '应交人数（在职且在该部门任基层/骨干）',
  submitted     INT         NOT NULL DEFAULT 0 COMMENT '实交人数',
  missing_ids   TEXT        NULL     COMMENT '未交 person_id，逗号分隔',
  snapshot_kind VARCHAR(16) NOT NULL COMMENT 't2200 / t2300 / final',
  captured_at   DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (stat_date, department_id, snapshot_kind),
  CONSTRAINT fk_worklog_stats_department FOREIGN KEY (department_id) REFERENCES org_department (department_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='日志提交统计快照';
