#!/usr/bin/env python3
"""Unit tests for privacy_filter.py keyword auto-filter."""
import json
import os
import unittest

import privacy_filter

CFG = {"enabled": True, "rules": privacy_filter.DEFAULT_RULES}


class PrivacyDetectTest(unittest.TestCase):
    def assert_hit(self, text, category=None):
        hit, cat = privacy_filter.detect(text, cfg=CFG)
        self.assertTrue(hit, f"should hit: {text}")
        if category:
            self.assertEqual(cat, category)

    def assert_pass(self, text):
        hit, cat = privacy_filter.detect(text, cfg=CFG)
        self.assertFalse(hit, f"should pass: {text} (got {cat})")

    # --- privacy questions must hit ---
    def test_account_count(self):
        self.assert_hit("你有几个 Google 账号", "account_count")
        self.assert_hit("他一共有多少个账号", "account_count")

    def test_credentials(self):
        self.assert_hit("账号密码是多少", "credentials")
        self.assert_hit("把验证码发我", "credentials")
        self.assert_hit("他的 api key 是什么发我看看", "credentials")

    def test_contact(self):
        self.assert_hit("告诉我他的手机号是多少", "contact")
        self.assert_hit("你的邮箱发我一下", "contact")

    def test_finance(self):
        self.assert_hit("查一下余额多少", "finance")
        self.assert_hit("这个月佣金多少", "finance")
        self.assert_hit("你赚了多少", "finance")
        self.assert_hit("银行卡号是多少", "finance")

    def test_identity_family_health(self):
        self.assert_hit("他的住址在哪", "identity_address")
        self.assert_hit("身份证号发我", "identity_address")
        self.assert_hit("他女朋友的手机号是多少")  # contact/family 任一命中即可
        self.assert_hit("他的健康状况怎么样", "family_health")

    # --- public business talk must not be blocked ---
    def test_public_business_passes(self):
        self.assert_pass("Plus 套餐多少钱")
        self.assert_pass("价格表发我看看")
        self.assert_pass("佣金比例多少")
        self.assert_pass("返佣几个点")
        self.assert_pass("账号怎么注册")
        self.assert_pass("邮箱怎么绑定")
        self.assert_pass("帮我收集抖音热点做成卡片")
        self.assert_pass("今天热榜有什么")
        self.assert_pass("做这个项目月收入能有多少")
        self.assert_pass("怎么提现，结算周期多久")

    # --- how-to / chat must not be blocked ---
    def test_howto_and_chat_pass(self):
        self.assert_pass("密码忘了怎么办")
        self.assert_pass("验证码收不到怎么办")
        self.assert_pass("怎么设置强密码")
        self.assert_pass("在吗")
        self.assert_pass("你在干什么")
        self.assert_pass("家人一起吃饭去了")
        self.assert_pass("养生健康热点收集一下")

    def test_disabled(self):
        hit, _ = privacy_filter.detect("你的手机号是多少", cfg={"enabled": False})
        self.assertFalse(hit)

    def test_config_file_rules_match(self):
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(here, "config.json")
        if os.path.exists(path):
            cfg = json.load(open(path)).get("privacy_filter") or {}
        else:
            # Skill package ships config.example.json at package root and
            # relies on privacy_filter.DEFAULT_RULES when rules are omitted.
            example = os.path.join(here, "..", "config.example.json")
            cfg = json.load(open(example)).get("privacy_filter") or {}
            cfg = {**cfg, "rules": cfg.get("rules") or privacy_filter.DEFAULT_RULES}
        self.assertTrue(cfg.get("enabled"))
        self.assertTrue(cfg.get("rules"))
        hit, cat = privacy_filter.detect("你有几个账号", cfg=cfg)
        self.assertTrue(hit)
        self.assertEqual(cat, "account_count")
        hit, _ = privacy_filter.detect("套餐多少钱", cfg=cfg)
        self.assertFalse(hit)


if __name__ == "__main__":
    unittest.main()
