"""对账器单元测试：解析、因果重建、naive 倒置、未知/歧义处理。"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from recon.analyze import build_report  # noqa: E402
from recon.model import parse_text_line  # noqa: E402


def _load_generator():
    spec = importlib.util.spec_from_file_location("make_example", ROOT / "examples" / "make_example.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class ParseTests(unittest.TestCase):
    def test_text_line_parses_all_fields(self):
        line = ("2026-12-08T10:00:01.000 gw REQ=R1 ATTEMPT=1 EVENT=SEND "
                "TO=order MSG=M1 STATUS=ok NOTE=hello-world")
        rec = parse_text_line(line, "gw.log", "/tmp/gw.log", 7)
        self.assertIsNotNone(rec)
        self.assertEqual(rec.source, "gw.log")
        self.assertEqual(rec.lineno, 7)
        self.assertEqual(rec.svc, "gw")
        self.assertEqual(rec.req, "R1")
        self.assertEqual(rec.attempt, 1)
        self.assertEqual(rec.event, "SEND")
        self.assertEqual(rec.to, "order")
        self.assertEqual(rec.msg, "M1")
        self.assertEqual(rec.status, "ok")
        self.assertIsNotNone(rec.ts)
        self.assertIn("hello-world", rec.raw)

    def test_timestamp_ordering_within_same_clock(self):
        early = parse_text_line("2026-12-08T10:00:00.000 pay REQ=R EVENT=RECV MSG=A", "p.log", "", 1)
        late = parse_text_line("2026-12-08T09:59:55.200 pay REQ=R EVENT=RECV MSG=B", "p.log", "", 2)
        # 同一台 pay 的时钟：09:59:55 早于 10:00:00
        self.assertLess(late.ts, early.ts)


class ExampleScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.gen = _load_generator()
        cls.truth = cls.gen.generate_example(Path(cls.tmp.name) / "scenario")
        cls.logs = Path(cls.tmp.name) / "scenario" / "logs"

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _report(self, req=None):
        return build_report([str(self.logs)], req_filter=req)

    def test_full_report_groups_two_requests(self):
        report = self._report()
        ids = {r["req"] for r in report["requests"]}
        self.assertEqual(ids, {"REQ-7781", "REQ-NOISE-9"})
        self.assertEqual(report["parsed_records"], 31)

    def test_main_chain_matches_true_order_with_gap(self):
        report = self._report("REQ-7781")
        q = report["requests"][0]
        seq = []
        for n in q["timeline"]:
            if n["kind"] == "record":
                seq.append(Path(n["source"]).name + f":{n['lineno']}")
            else:
                seq.append(f"<GAP:{n['msg']}>")
        expected_records = [
            Path(e["loc"]).name for e in self.truth["events"]
            if e["req"] == "REQ-7781" and e["written_to_logs"]
        ]
        self.assertEqual([s for s in seq if not s.startswith("<GAP")], expected_records)
        self.assertEqual(seq.index("pay.log:1") + 1, seq.index("<GAP:R-7781-12>"))
        self.assertLess(seq.index("<GAP:R-7781-12>"), seq.index("order.log:3"))
        self.assertEqual(q["gap_count"], 1)
        self.assertIsNone(q["cycle"])
        self.assertEqual(q["ambiguous_groups"], [])

    def test_naive_sorting_inverts_four_pairs(self):
        q = self._report("REQ-7781")["requests"][0]
        msgs = {i["msg"] for i in q["naive"]["inversions"]}
        self.assertEqual(
            msgs, {"M-7781-12", "R-7781-11", "M-7781-22", "R-7781-21"}
        )
        self.assertEqual(Path(q["naive"]["order"][0]["source"]).name, "pay.log")
        self.assertEqual(q["naive"]["order"][0]["lineno"], 1)

    def test_fault_finding_evidence(self):
        q = self._report("REQ-7781")["requests"][0]
        codes = {f["code"]: f for f in q["findings"]}
        self.assertIn("fault-origin-beyond-missing-segment", codes)
        fault = codes["fault-origin-beyond-missing-segment"]
        self.assertIn("BANK_TIMEOUT", fault["detail"])
        self.assertTrue(any(e.endswith("order.log:3") for e in fault["evidence"]))
        self.assertEqual(codes["retry-recovered"]["severity"], "ok")


class AmbiguityAndGapTests(unittest.TestCase):
    def _load_records_from_text(self, tmp: Path, name: str, content: str):
        path = tmp / name
        path.write_text(content, encoding="utf-8")
        report = build_report([str(path)])
        return report

    def test_unrelated_records_are_ambiguous_not_forced(self):
        """同一请求、两个服务各只有一条无消息关联的记录：先后不可推断。"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            a = p / "a.log"
            b = p / "b.log"
            a.write_text("2026-12-08T10:00:10.000 svcA REQ=R1 ATTEMPT=1 EVENT=OUTCOME STATUS=ok\n",
                         encoding="utf-8")
            # svcB 的本机时钟慢很多，naive 会把它排到最前
            b.write_text("2026-12-08T09:59:00.000 svcB REQ=R1 ATTEMPT=1 EVENT=OUTCOME STATUS=ok\n",
                         encoding="utf-8")
            report = build_report([str(a), str(b)], req_filter="R1")
            q = report["requests"][0]
            self.assertEqual(q["record_count"], 2)
            self.assertEqual(len(q["ambiguous_groups"]), 1)
            group_locs = {n["loc"] for n in q["ambiguous_groups"][0]}
            self.assertEqual(len(group_locs), 2)
            # 两者同层，timeline 中都在 level 1
            self.assertTrue(all(n["level"] == 1 for n in q["timeline"]))
            # naive 排序确实被慢时钟带偏（b 在前），但重建不据此定序
            self.assertTrue(q["naive"]["order"][0]["loc"].endswith("b.log:1"))

    def test_unmatched_recv_creates_unknown_gap(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.log"
            # 只有一条 order 收到 pay 错误响应的记录；pay 的 SEND 整段缺失
            p.write_text(
                "2026-12-08T10:00:02.000 order REQ=R2 ATTEMPT=1 EVENT=RECV "
                "FROM=pay MSG=R2 STATUS=error ERR=BANK_TIMEOUT\n",
                encoding="utf-8",
            )
            report = build_report([str(p)], req_filter="R2")
            q = report["requests"][0]
            gaps = [n for n in q["timeline"] if n["kind"] == "unknown_gap"]
            self.assertEqual(len(gaps), 1)
            self.assertEqual(gaps[0]["gap_kind"], "missing-send")
            self.assertEqual(gaps[0]["inferred_svc"], "pay")
            self.assertEqual(gaps[0]["msg"], "R2")
            codes = {f["code"] for f in q["findings"]}
            self.assertIn("missing-log-segment", codes)
            self.assertIn("fault-origin-beyond-missing-segment", codes)

    def test_attempt_numbers_keep_retry_together(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "g.log"
            p.write_text(
                "2026-12-08T10:00:01.000 gw REQ=R3 ATTEMPT=1 EVENT=SEND TO=order MSG=M1\n"
                "2026-12-08T10:00:09.000 gw REQ=R3 ATTEMPT=2 EVENT=SEND TO=order MSG=M2\n",
                encoding="utf-8",
            )
            report = build_report([str(p)], req_filter="R3")
            q = report["requests"][0]
            attempt_edges = [e for e in q["edges"] if e["kind"] == "attempt-order"]
            self.assertEqual(len(attempt_edges), 1)
            # 重建顺序保持 attempt 1 在 attempt 2 前（同机时钟本身也支持）
            locs = [Path(n["loc"]).name for n in q["timeline"] if n["kind"] == "record"]
            self.assertEqual(locs, ["g.log:1", "g.log:2"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
