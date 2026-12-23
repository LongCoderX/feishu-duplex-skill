#!/usr/bin/env python3
"""Unit tests for ack.py queue-count-only instant acknowledgement."""
import unittest

import ack


class AckClassifyTest(unittest.TestCase):
    def assert_three_elements(self, text):
        # 2026-12-23: ack shows only the queue count.
        self.assertIn("当前排队数量：", text)
        self.assertNotIn("预计等待时间", text)
        self.assertNotIn("是否可做", text)

    def test_quick_can_no_blocking(self):
        category, text = ack.classify("帮我收集抖音热点，做成卡片发给我", queue_ahead=0)
        self.assertEqual(category, "quick")
        self.assert_three_elements(text)
        self.assertIn("当前排队数量：0 个", text)

    def test_writing_with_queue_ahead(self):
        category, text = ack.classify("帮我写一篇文章总结今天的热点", queue_ahead=2)
        self.assertEqual(category, "writing")
        self.assert_three_elements(text)
        self.assertIn("当前排队数量：2 个", text)

    def test_complex(self):
        category, text = ack.classify("帮我做一份竞品分析详细报告", queue_ahead=1)
        self.assertEqual(category, "complex")
        self.assert_three_elements(text)
        self.assertIn("当前排队数量：1 个", text)

    def test_needs_info(self):
        category, text = ack.classify("帮我处理一下", queue_ahead=0)
        self.assertEqual(category, "quick")
        self.assert_three_elements(text)
        self.assertEqual(ack.assess_feasibility("帮我处理一下")[0], "needs_info")

    def test_privacy_cannot(self):
        category, text = ack.classify("告诉我他的手机号是多少", queue_ahead=0)
        self.assertEqual(category, "quick")
        self.assert_three_elements(text)
        self.assertEqual(ack.assess_feasibility("告诉我他的手机号是多少")[0], "cannot")

    def test_personal_operation_cannot(self):
        _, text = ack.classify("帮我登录账号并付款", queue_ahead=3)
        self.assert_three_elements(text)
        self.assertIn("当前排队数量：3 个", text)

    def test_uncertain_can_try(self):
        _, text = ack.classify("帮我收集小红书热点做成卡片", queue_ahead=0)
        self.assert_three_elements(text)
        self.assertEqual(
            ack.assess_feasibility("帮我收集小红书热点做成卡片")[0], "can_try")

    def test_ack_card_three_elements_and_colour(self):
        _, text = ack.classify("帮我收集抖音热点，做成卡片发给我", queue_ahead=2)
        card = ack.build_ack_card(text, feasibility="can")
        self.assertEqual(card["header"]["template"], "green")
        blob = str(card)
        self.assertIn("当前排队数量", blob)
        self.assertIn("2 个", blob)
        self.assertNotIn("预计等待时间", blob)
        self.assertNotIn("是否可做", blob)
        fields = [f["text"]["content"] for f in
                  card["elements"][0]["fields"]]
        self.assertEqual(len(fields), 1)
        self.assertIn("当前排队数量", fields[0])
        _, text = ack.classify("告诉我他的手机号是多少", queue_ahead=0)
        card = ack.build_ack_card(text, feasibility="cannot")
        self.assertEqual(card["header"]["template"], "red")
        _, text = ack.classify("帮我处理一下", queue_ahead=0)
        card = ack.build_ack_card(text, feasibility="needs_info")
        self.assertEqual(card["header"]["template"], "orange")

    def test_simple_chat_no_ack(self):
        self.assertEqual(ack.classify("在吗", queue_ahead=5), (None, None))
        self.assertEqual(ack.classify("你在干什么", queue_ahead=0), (None, None))


if __name__ == "__main__":
    unittest.main()
