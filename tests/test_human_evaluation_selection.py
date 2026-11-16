from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from schema import FinalEvaluation, TableConfig, TableDefinition
from workflow1.evaluations import HumanEvaluationRepository
from workflow1.workflow import (HumanEvaluationChoice, choose_latest_human_evaluations,
                                collect_human_evaluations)

SHANGHAI = timezone(timedelta(hours=8))

EARLY = datetime(2026, 11, 9, 0, 0, 40, tzinfo=SHANGHAI)
LATE = datetime(2026, 11, 9, 19, 12, 24, tzinfo=SHANGHAI)


def evaluation(positive: str, improvement: str = "改进") -> FinalEvaluation:
    return FinalEvaluation(person_id="全烨泽", log_id="1545", evaluator_id="王治贤",
                           positive=positive, improvement=improvement, source="HUMAN")


def choice(record_id: str, when: datetime | None, positive: str) -> HumanEvaluationChoice:
    return HumanEvaluationChoice(record_id=record_id, submitted_at=when,
                                 evaluation=evaluation(positive))


class ChooseLatestHumanEvaluationsTests(unittest.TestCase):
    def test_same_content_is_merged_without_conflict(self):
        winners, superseded = choose_latest_human_evaluations([
            ("1545:王治贤", choice("PJ-0419", EARLY, "确认无误")),
            ("1545:王治贤", choice("PJ-0421", LATE, "确认无误")),
        ])
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners["1545:王治贤"].record_id, "PJ-0419")
        self.assertEqual(superseded, {})

    def test_later_submission_wins(self):
        """本次事故的真实形态：00:00 那条带人工评语，19:12 那条全部确认 AI。"""
        winners, superseded = choose_latest_human_evaluations([
            ("1545:王治贤", choice("PJ-0419", EARLY, "都交了")),
            ("1545:王治贤", choice("PJ-0421", LATE, "AI 肯定")),
        ])
        self.assertEqual(winners["1545:王治贤"].record_id, "PJ-0421")
        self.assertEqual(winners["1545:王治贤"].evaluation.positive, "AI 肯定")
        self.assertEqual([item.record_id for item in superseded["1545:王治贤"]],
                         ["PJ-0419"])

    def test_later_submission_wins_even_when_read_first(self):
        winners, superseded = choose_latest_human_evaluations([
            ("1545:王治贤", choice("PJ-0421", LATE, "AI 肯定")),
            ("1545:王治贤", choice("PJ-0419", EARLY, "都交了")),
        ])
        self.assertEqual(winners["1545:王治贤"].record_id, "PJ-0421")
        self.assertEqual([item.record_id for item in superseded["1545:王治贤"]],
                         ["PJ-0419"])

    def test_same_timestamp_falls_back_to_record_id(self):
        winners, superseded = choose_latest_human_evaluations([
            ("k", choice("rec-a", LATE, "甲")),
            ("k", choice("rec-b", LATE, "乙")),
        ])
        self.assertEqual(winners["k"].record_id, "rec-b")
        self.assertEqual([item.record_id for item in superseded["k"]], ["rec-a"])

    def test_row_without_timestamp_never_beats_timed_row(self):
        winners, superseded = choose_latest_human_evaluations([
            ("k", choice("no-time", None, "甲")),
            ("k", choice("timed", EARLY, "乙")),
        ])
        self.assertEqual(winners["k"].record_id, "timed")
        self.assertEqual([item.record_id for item in superseded["k"]], ["no-time"])

    def test_both_without_timestamp_keeps_first(self):
        winners, superseded = choose_latest_human_evaluations([
            ("k", choice("first", None, "甲")),
            ("k", choice("second", None, "乙")),
        ])
        self.assertEqual(winners["k"].record_id, "first")
        self.assertEqual([item.record_id for item in superseded["k"]], ["second"])

    def test_multiple_units_are_resolved_independently(self):
        winners, superseded = choose_latest_human_evaluations([
            ("k1", choice("a1", EARLY, "甲")),
            ("k2", choice("b1", EARLY, "乙")),
            ("k1", choice("a2", LATE, "丙")),
        ])
        self.assertEqual(set(winners), {"k1", "k2"})
        self.assertEqual(winners["k1"].record_id, "a2")
        self.assertEqual(winners["k2"].record_id, "b1")
        self.assertEqual(set(superseded), {"k1"})

    def test_three_rows_keeps_latest_and_lists_all_superseded(self):
        middle = datetime(2026, 11, 9, 9, 0, tzinfo=SHANGHAI)
        winners, superseded = choose_latest_human_evaluations([
            ("k", choice("oldest", EARLY, "甲")),
            ("k", choice("middle", middle, "乙")),
            ("k", choice("newest", LATE, "丙")),
        ])
        self.assertEqual(winners["k"].record_id, "newest")
        self.assertEqual([item.record_id for item in superseded["k"]],
                         ["oldest", "middle"])


class CollectHumanEvaluationsTests(unittest.TestCase):
    def test_bad_record_is_skipped_and_recorded(self):
        good = evaluation("AI肯定")

        class Repository:
            def for_date(self, snapshot):
                return [{"record_id": "bad"}, {"record_id": "good"}]

            def parse(self, snapshot, record):
                if record["record_id"] == "bad":
                    raise ValueError("确认选项无效")
                return "1545:王治贤", good

            def submitted_at(self, record):
                return EARLY

        with self.assertLogs("workflow1.workflow", level="WARNING"):
            candidates, issues = collect_human_evaluations(
                Repository(), SimpleNamespace(target_date=date(2026, 11, 8)))

        self.assertEqual([key for key, _ in candidates], ["1545:王治贤"])
        self.assertEqual(candidates[0][1].record_id, "good")
        self.assertIn("human:bad:parse-failed", issues)
        self.assertIn("确认选项无效", issues["human:bad:parse-failed"])

    def test_data_source_failure_still_propagates(self):
        class Repository:
            def for_date(self, snapshot):
                raise RuntimeError("飞书读取失败")

        with self.assertRaises(RuntimeError):
            collect_human_evaluations(
                Repository(), SimpleNamespace(target_date=date(2026, 11, 8)))


class SubmittedAtTests(unittest.TestCase):
    def setUp(self):
        self.config = TableConfig(tables={
            "human_evaluations": TableDefinition(
                table_id="tbl-minister", fields={"evaluated_at": "评价时间"}),
            "human_evaluations_backbone": TableDefinition(
                table_id="tbl-backbone", fields={"evaluated_at": "评价时间"}),
        })
        self.repo = HumanEvaluationRepository(bitable=None, config=self.config)

    def test_reads_evaluated_at(self):
        record = {"record_id": "rec-1", "_table_id": "tbl-backbone",
                  "fields": {"评价时间": 1794222744179}}
        submitted = self.repo.submitted_at(record)
        self.assertIsNotNone(submitted)
        self.assertEqual(submitted.astimezone(SHANGHAI).replace(microsecond=0), LATE)

    def test_returns_none_when_mapping_missing(self):
        config = TableConfig(tables={
            "human_evaluations": TableDefinition(table_id="tbl-minister", fields={}),
        })
        repo = HumanEvaluationRepository(bitable=None, config=config)
        record = {"record_id": "rec-1", "fields": {"评价时间": 1794222744179}}
        self.assertIsNone(repo.submitted_at(record))


if __name__ == "__main__":
    unittest.main()
