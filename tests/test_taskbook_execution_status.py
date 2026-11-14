import unittest

from shiftboss.taskbook import SCAFFOLD_DELIVERY, execution_status


class ExecutionStatusTests(unittest.TestCase):
    def test_appended_report_ignores_untouched_empty_template(self):
        for status, expected in [("执行状态：完成", "完成"),
                                 ("执行状态：停下", "停下"),
                                 ("Status: done", "完成")]:
            with self.subTest(status=status):
                self.assertEqual(execution_status(SCAFFOLD_DELIVERY + status + "\n"), expected)

    def test_empty_template_preserves_existing_progress_status(self):
        self.assertEqual(execution_status(SCAFFOLD_DELIVERY), "进展")

    def test_combined_contract_and_appended_delivery(self):
        contract = "# 合同\n- 状态：完成\n\n"
        self.assertEqual(execution_status(contract + SCAFFOLD_DELIVERY + "执行状态：完成\n"), "完成")
        self.assertEqual(execution_status(contract + SCAFFOLD_DELIVERY), "进展")

    def test_edited_template_is_not_discarded(self):
        edited = SCAFFOLD_DELIVERY.replace("## 做成了什么", "## 做成了什么\n已交付第一段源码")
        self.assertEqual(execution_status(edited + "执行状态：完成\n"), "进展")

    def test_real_reports_keep_first_status_semantics(self):
        self.assertEqual(execution_status("执行状态：进展\n正文\n执行状态：完成\n"), "进展")

    def test_missing_or_invalid_actual_status_is_not_template_progress(self):
        for report in ["只有正文\n", "执行状态：错误状态\n"]:
            with self.subTest(report=report):
                self.assertIsNone(execution_status(SCAFFOLD_DELIVERY + report))

    def test_absent_input(self):
        self.assertIsNone(execution_status(None))


if __name__ == "__main__":
    unittest.main()
