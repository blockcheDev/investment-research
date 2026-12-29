"""虚构项目、手记、委托与市场材料。每项测试独享一个临时目录。"""

from datetime import datetime, timedelta, timezone
import json
from tempfile import TemporaryDirectory
import unittest

from backend import execution, market, study, watch
from journal import portfolio, research
from journal.store import Invalid, Journal


START = datetime(2025, 1, 6, 6, 0, 0, 1234, tzinfo=timezone.utc)
DAY = timedelta(days=1)
RULE = {"title": "等验收", "statement": "有验收日期再调整", "counter": "合同撤回", "test": "核对日期"}


class StudyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.journal = Journal(directory.name)
        self.db = self.journal.connect()
        self.addCleanup(self.db.close)
        self.db.execute("BEGIN IMMEDIATE")
        market.setup(self.db)
        study.setup(self.db)
        self.now = START
        self.asset = self.instrument("FICTION")
        self.topic = self.research("topic", title="虚构岛交付", judgment="原先估计一月交付")
        self.ref = {"topic_id": self.topic["id"], "version": 1}
        self.link = dict(self.ref, asset_id=self.asset, linked=True)
        self.call("link", **self.link)
        self.proposal = self.research("propose", **RULE)
        self.plan = dict(rule_id=self.proposal["id"], version=1, horizon_days=2,
                         criterion="两天内收到签字", benchmark="只核对交付通知")
        self.trial = self.call("trial", **self.plan)["id"]

    def call(self, action, **data):
        result = study.handle(self.db, action, data, self.now)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        return result

    def research(self, action, **data):
        return research.handle(self.db, action, data, self.now)

    def instrument(self, code, kind="stock", **extra):
        row = dict(name="虚构标的", market="SH", code=code, currency="CNY", kind=kind,
                   valid_from="2024-01-01", **extra)
        return portfolio.handle(self.db, "asset", row, self.now)["id"]

    def evidence(self, body="缺少签字", **extra):
        return self.call("evidence", **{**self.ref, "available_at": START.isoformat(), "stance": "counter",
                                        "source": "合成公告", "body": body, **extra})

    def view(self, who="person", prediction="met", **extra):
        fields = dict(self.ref, viewpoint=who, judgment="预计签字", invalidation="撤回", trial_id=self.trial,
                      prediction=prediction)
        return self.call("view", **{**fields, **extra})["id"]

    def choice(self, **extra):
        fields = dict(stage="hold", words="原决定不动", asset_ids=[self.asset], alternatives="暂缓",
                      refs=[dict(kind="topic", **self.topic)], suggestion="整理建议", check_date="2025-02-02")
        return self.journal.change_in(self.db, "choice", {**fields, **extra}, now=self.now)["id"]

    def sample(self, views=None, **extra):
        views = views or [self.view(), self.view("model", "missed"), self.view("research")]
        return self.call("sample", trial_id=self.trial, entry_id=self.choice(**extra), views=views)

    def assess(self, sample, awareness="unknown", **extra):
        key = sample["id"]
        self.call("rethink", sample_id=key, awareness=awareness, rethink="重看时仍等签字")
        fields = dict(sample_id=key, execution="确认未动", conclusion="签字与交付有别", result="met",
                      adherence="followed", basis="合成验收单")
        return self.call("assess", **{**fields, **extra})

    def test_many_to_many_link_history_validity_and_stale_topic(self):
        index = self.instrument("SYNTH", "index", valid_to="2025-01-06")
        other = self.research("topic", title="合同", judgment="需查合同")
        self.call("link", **{**self.link, "asset_id": index})
        self.call("link", **{**self.link, "topic_id": other["id"]})
        self.assertEqual(len(self.call("map")["links"]), 3)
        self.assertEqual(len(self.call("map", asset_id=self.asset)["links"]), 2)
        self.assertEqual(len(self.call("map", topic_id=self.topic["id"])["links"]), 2)
        with self.assertRaises(Invalid):
            self.call("link", **self.link)
        self.now += DAY
        self.call("link", **{**self.link, "asset_id": index, "linked": False})
        with self.assertRaises(Invalid):
            self.call("link", **{**self.link, "asset_id": index})
        self.research("topic", **self.topic, title="新标题", judgment="待核")
        with self.assertRaises(Invalid):
            self.evidence()
        self.assertEqual(self.call("map", asset_id=index)["links"], [])
        self.assertEqual(len(self.call("map", as_of=START.isoformat())["links"]), 3)
        timeline = self.call("timeline", topic_id=self.topic["id"])
        self.assertEqual(len(timeline["versions"]), 2)
        self.assertEqual([x["linked"] for x in timeline["links"]], [True, True, False])

    def test_evidence_revisions_are_append_only_and_bound_to_separate_views(self):
        first = self.evidence(as_of="2025-01-06T12:00:00+08:00")
        views = [self.view(who) for who in study.SOURCES]
        self.now += DAY
        changed = self.evidence("已经签字", stance="support", supersedes=first["id"])
        with self.assertRaises(Invalid):
            self.evidence(supersedes=first["id"])
        old = self.call("brief", asset_id=self.asset, as_of=START.isoformat())
        current = self.call("brief", asset_id=self.asset)
        self.assertEqual(old["topics"][0]["evidence"], [first])
        self.assertEqual(current["topics"][0]["evidence"], [changed])
        self.assertNotIn("judgment", json.dumps(current))
        log = self.call("timeline", topic_id=self.ref["topic_id"])
        self.assertEqual(log["evidence"], [first, changed])
        self.assertEqual([v["id"] for v in log["views"]], views)
        self.assertTrue(all(v["evidence_ids"] == [first["id"]] for v in log["views"]))
        self.assertEqual(first["as_of"], "2025-01-06T04:00:00+00:00")

    def test_brief_ignores_account_history_and_late_market_and_topic_updates(self):
        execution.setup(self.db)
        quote = dict(kind="quote", price="7.2", source="合成行情", asset_id=self.asset,
                     as_of=(START - DAY).isoformat(), available_at=(START - DAY).isoformat())
        market.ingest(self.db, [quote], self.now)
        before = self.call("brief", asset_id=self.asset)
        account = portfolio.handle(self.db, "account", dict(kind="paper", currency="CNY", name="合成账"))["id"]
        initial = dict(account_id=account, version=0, as_of=(START - 3 * DAY).isoformat(),
                       source="合成余额", cash="50000", positions=[dict(asset_id=self.asset, quantity=100, available=100)])
        preview = portfolio.handle(self.db, "preview", initial, self.now)
        portfolio.handle(self.db, "confirm", dict(initial, token=preview["token"], confirm="确认"), self.now)
        for side, price, at in (("buy", "135.68", START - 2 * DAY), ("sell", "249.83", START - DAY)):
            base = dict(order_id=side, source="合成回报", at=at.isoformat(), quantity=100, account_id=account)
            execution.handle(self.db, "order", dict(base, asset_id=self.asset, side=side, limit_price=price), self.now)
            result = execution.handle(self.db, "fill", dict(base, event_id=side, price=price, fee="1"), self.now)
            self.assertEqual(result["order"]["filled"], 100)
        self.choice(words="成本买价与卖价均已变化")
        self.assertEqual(before, self.call("brief", asset_id=self.asset))
        self.now += DAY
        self.evidence("补录的老资料")
        self.research("topic", **self.topic, title="后来的消息", judgment="修改")
        market.ingest(self.db, [dict(quote, price="8.7", available_at=START.isoformat())], self.now)
        self.assertEqual(before, self.call("brief", asset_id=self.asset, as_of=START.isoformat()))
        self.assertEqual(before["market"]["quote"]["price"], "7.2")
        self.assertIsNone(before["market"]["valuation"])
        self.assertEqual(self.call("brief", asset_id=self.asset)["market"]["quote"]["price"], "8.7")

    def test_same_timestamp_market_revisions_and_unrelated_deleted_choice(self):
        quote = dict(kind="quote", price="3", source="合成行情", asset_id=self.asset,
                     as_of=(START - DAY).isoformat(), available_at=(START - DAY).isoformat())
        market.ingest(self.db, [quote], self.now)
        unused = self.choice()
        view = self.view()
        self.journal.change_in(self.db, "delete", dict(id=unused, version=1, confirm="删除"), now=self.now)
        first = self.choice()
        market.ingest(self.db, [dict(quote, price="99", available_at=START.isoformat())], self.now)
        sample = self.call("sample", trial_id=self.trial, entry_id=first, views=[view])
        self.assertEqual(self.call("brief", asset_id=self.asset)["market"]["quote"]["price"], "99")
        actual = self.call("review", sample_id=sample["id"])["materials"]["market"][self.asset]
        self.assertEqual(actual["quote"]["price"], "3")

    def test_legacy_choices_without_a_recorded_boundary_cannot_enter_a_trial(self):
        with TemporaryDirectory() as path:
            store = Journal(path)
            db = store.connect()
            try:
                db.execute("BEGIN IMMEDIATE")
                topic = research.handle(db, "topic", dict(title="旧主题", judgment="待办"), START)
                choice = store.change_in(db, "choice", dict(stage="hold", words="等候", assets=["假设"],
                                         refs=[dict(kind="topic", **topic)]), now=START)
                study.setup(db)
                rule = research.handle(db, "propose", RULE, START)
                trial = study.handle(db, "trial", dict(self.plan, rule_id=rule["id"]), START)
                view = study.handle(db, "view", dict(topic_id=topic["id"], version=1, trial_id=trial["id"],
                                    viewpoint="person", prediction="met", judgment="补写", invalidation="延期"), START)
                with self.assertRaises(Invalid):
                    study.handle(db, "sample", dict(trial_id=trial["id"], entry_id=choice["id"],
                                                    views=[view["id"]]), START)
            finally:
                db.close()

    def test_trial_does_not_activate_and_new_version_stops_enrollment_only(self):
        self.assertEqual(self.research("state")["rules"], [])
        first = self.sample()
        with self.assertRaises(Invalid):
            self.call("trial", **self.plan)
        with self.assertRaises(Invalid):
            self.journal.change_in(self.db, "delete", dict(id=first["entry_id"], version=1, confirm="删除"))
        self.now += DAY
        self.research("activate", **self.proposal, confirm="启用")
        self.assertFalse(self.call("trials")["trials"][0]["open"])
        with self.assertRaises(Invalid):
            self.view()
        with self.assertRaises(Invalid):
            self.call("trial", **dict(self.plan, version=2))
        self.now += DAY
        self.assess(first)
        materials = self.call("review", sample_id=first["id"])["materials"]
        self.assertEqual(materials["trial"]["version"], 1)
        self.assertEqual(materials["proposal"]["action"], "propose")
        self.assertEqual(materials["proposal"]["statement"], RULE["statement"])
        second = self.research("propose", id=self.proposal["id"], version=2, **RULE)
        self.call("trial", **dict(self.plan, version=second["version"], origin_sample_id=first["id"]))
        self.assertEqual(len(self.call("trials")["trials"]), 2)
        self.assertEqual(self.research("state")["rules"][0]["version"], 2)

    def test_predictions_are_complete_predecision_unique_and_locked(self):
        old = self.view()
        current = self.view(prediction="missed")
        other = self.view("model")
        entry = self.choice()
        late = self.view("research")  # 与决定的时钟完全相同，实际写入顺序较晚。
        data = dict(trial_id=self.trial, entry_id=entry)
        for ids in ([old, other], [current], [current, other, late], [late], [], [current, current]):
            with self.subTest(ids=ids), self.assertRaises(Invalid):
                self.call("sample", **data, views=ids)
        self.call("sample", **data, views=[current, other])
        with self.assertRaises(Invalid):
            self.call("sample", **data, views=[current, other])
        with self.assertRaises(Invalid):
            self.sample([current, other, late])
        self.assertEqual(self.call("performance", trial_id=self.trial)["registered"], 1)

    def test_rejects_thought_backfill_missing_reference_expired_and_revised_entries(self):
        view = self.view()
        pending = self.choice()
        self.journal.change_in(self.db, "correction", dict(id=pending, version=1, note="补充",
                               stage="hold", assets=["虚构"]), now=self.now)
        for entry in (pending, self.choice(stage="thought"), self.choice(refs=[]),
                      self.choice(occurred_at=(START - DAY).isoformat(), refs=[])):
            with self.assertRaises(Invalid):
                self.call("sample", trial_id=self.trial, entry_id=entry, views=[view])
        entry = self.choice()
        self.now += 2 * DAY
        with self.assertRaises(Invalid):
            self.call("sample", trial_id=self.trial, entry_id=entry, views=[view])

    def test_blind_rethink_execution_and_review_share_original_event_stream(self):
        execution.setup(self.db)
        watch.setup(self.db)
        first = self.evidence()
        sample = self.sample(stage="order")
        key = sample["id"]
        self.assertEqual(sample["due_at"], (START + 2 * DAY).isoformat())
        blind = self.call("review", sample_id=key)
        self.assertEqual(blind["phase"], "blind")
        self.assertEqual(blind["materials"]["evidence"], [first])
        for hidden in ("原决定不动", "整理建议", "stage", "prediction", "execution", "result"):
            self.assertNotIn(hidden, json.dumps(blind, ensure_ascii=False))
        with self.assertRaises(Invalid):
            self.assess(sample)
        self.evidence("同刻补录")
        self.now += DAY
        self.research("topic", **self.topic, title="后来变更", judgment="新的判断")
        self.journal.change_in(self.db, "correction", dict(id=sample["entry_id"], version=1,
                               stage="order", assets=["虚构"], note="更新", check_date="2025-03-01"), now=self.now)
        account = portfolio.handle(self.db, "account", dict(kind="paper", currency="CNY", name="合成账户"))["id"]
        execution.handle(self.db, "order", dict(order_id="订单甲", at=self.now.isoformat(), source="虚构回报",
                         account_id=account, asset_id=self.asset, decision_id=sample["entry_id"],
                         side="buy", quantity=100), self.now)
        self.now += DAY
        self.assertEqual(blind, self.call("review", sample_id=key))
        self.assertEqual(watch.handle(self.db, "due", {}, self.now)["items"][0]["id"], key)
        with self.assertRaises(Invalid):
            self.call("assess", sample_id=key, result="met", conclusion="完成")
        self.call("rethink", sample_id=key, awareness="unknown", rethink="等待")
        step = self.call("review", sample_id=key)
        self.assertEqual(step["phase"], "execution")
        self.assertEqual(step["choice"]["words"], "原决定不动")
        self.assertEqual(step["execution"]["orders"][0]["order_id"], "订单甲")
        self.assertEqual(len(step["corrections"]), 1)
        with self.assertRaises(Invalid):
            self.call("rethink", sample_id=key, awareness="known", rethink="更改")
        self.call("assess", sample_id=key, result="unknown", conclusion="尚无回报")
        done = self.call("review", sample_id=key)
        self.assertEqual(done["phase"], "complete")
        self.assertEqual(done["review"], Journal._entries(self.db)[0]["events"][-1])
        self.assertEqual(done["review"]["check_date"], "2025-03-01")
        self.assertEqual(watch.handle(self.db, "due", {}, self.now)["items"], [])
        with self.assertRaises(Invalid):
            self.call("assess", sample_id=key, result="met", conclusion="覆盖")

    def test_distinct_windows_against_same_target_only_no_rates_or_pooling(self):
        first = self.sample()
        self.now += DAY
        second = self.sample()
        self.now += 3 * DAY
        self.assess(first)
        self.assess(second)
        for override in ({}, {"awareness": "known"}, {"adherence": "deviated"}, {"basis": ""}):
            candidate = self.sample()
            self.now += 3 * DAY
            self.assess(candidate, **override)
        incomplete = self.sample([self.view(), self.view("model", "uncertain")])
        self.now += 3 * DAY
        self.assess(incomplete, result="missed")
        self.sample()
        self.now += 3 * DAY
        report = self.call("performance", trial_id=self.trial)
        self.assertEqual((report["registered"], report["completed"], report["overdue"]), (8, 7, 1))
        self.assertEqual(report["exclusions"], {"overlap": 2, "aware_or_unsure": 1, "execution": 1,
                                                "outcome": 1, "pending": 1})
        self.assertEqual((report["eligible"], report["paired"]), (2, 1))
        self.assertEqual(report["sources"]["person"]["agree"], 1)
        self.assertEqual(report["sources"]["person"]["disagree"], 1)
        self.assertEqual(report["sources"]["model"]["uncertain"], 1)
        self.assertEqual(report["sources"]["model"]["paired_disagree"], 1)
        self.assertEqual(report["sources"]["research"]["absent"], 1)
        self.assertNotIn("rate", json.dumps(report))
        self.assertNotIn("rank", json.dumps(report))

    def test_different_evidence_and_partially_linked_sets_are_qualitative(self):
        first = self.view()
        self.evidence("有新信息")
        mixed = self.sample([first, self.view("research")])
        self.now += 3 * DAY
        self.assess(mixed)
        another = self.instrument("UNRELATED")
        partial = self.sample(asset_ids=[self.asset, another])
        self.now += 3 * DAY
        self.assess(partial)
        report = self.call("performance", trial_id=self.trial)
        self.assertEqual(report["completed"], 2)
        self.assertEqual(report["eligible"], 0)
        self.assertEqual(report["exclusions"], {"unlinked": 1, "evidence_changed": 1})

    def test_validation_rejects_client_timestamps_and_invalid_types_without_writes(self):
        before = self.db.total_changes
        for patch in ({"version": True}, {"source": ""}, {"body": "\ud800"}, {"body": "\x00"},
                      {"recorded_at": START.isoformat()}, {"available_at": "2025-01-06"}, {"available_at": []},
                      {"available_at": (START + DAY).isoformat()}, {"as_of": (START + DAY).isoformat()},
                      {"supersedes": None}, {"stance": "unknown"}):
            with self.subTest(patch=patch), self.assertRaises(Invalid):
                self.evidence(**patch)
        for action, data in (("view", {**self.ref, "actor": "person"}), ("trial", dict(self.plan, horizon_days=True)),
                             ("brief", {"asset_id": self.asset, "cost": 42}), ("review", {"sample_id": []}),
                             ("link", dict(self.link, linked=0)), ("trials", []), ("activate", {})):
            with self.assertRaises(Invalid):
                study.handle(self.db, action, data, self.now)
        self.assertEqual(before, self.db.total_changes)

    def test_transaction_owned_by_caller_read_actions_work_in_query_only_mode(self):
        study.setup(self.db)
        self.assertTrue(self.db.in_transaction)
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        self.sample()
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.db.execute("PRAGMA query_only=ON")
        self.db.execute("BEGIN")
        self.assertEqual(self.call("performance", trial_id=self.trial)["registered"], 0)
        self.assertEqual(self.call("trials")["trials"][0]["samples"], [])
        self.assertEqual(self.call("timeline", topic_id=self.topic["id"])["views"], [])
        self.assertEqual(Journal._entries(self.db), [])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertIsNone(self.db.row_factory)


if __name__ == "__main__":
    unittest.main()
