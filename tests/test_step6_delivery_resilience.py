import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests


ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _load_generate_docs():
    if "fitz" not in sys.modules:
        try:
            import fitz  # noqa: F401
        except ModuleNotFoundError:
            import types

            fitz_stub = types.ModuleType("fitz")
            fitz_stub.open = lambda *args, **kwargs: None
            sys.modules["fitz"] = fitz_stub
    src_path = SRC_DIR / "6.generate_docs.py"
    spec = importlib.util.spec_from_file_location("gen6_delivery_resilience", src_path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _http_error(status_code: int, message: str) -> requests.exceptions.HTTPError:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = message
    resp.json.side_effect = ValueError("not json")
    return requests.exceptions.HTTPError(f"{status_code} Client Error: {message}", response=resp)


def _sample_paper(paper_id: str, title: str, score: float) -> dict:
    return {
        "id": paper_id,
        "paper_id": paper_id,
        "title": title,
        "abstract": "We propose a method for reasoning.",
        "authors": ["Alice", "Bob"],
        "published": "2026-12-01",
        "link": f"https://arxiv.org/abs/{paper_id}",
        "pdf_url": f"https://arxiv.org/pdf/{paper_id}",
        "source": "arxiv",
        "llm_score": score,
        "llm_tags": ["query:reasoning"],
        "canonical_evidence": "匹配推理方向",
        "llm_title_zh": f"中文-{title}",
        "llm_tldr_cn": "中文 TLDR。",
        "llm_motivation_cn": "中文动机。",
        "llm_method_cn": "中文方法。",
        "llm_result_cn": "中文结果。",
        "llm_conclusion_cn": "中文结论。",
    }


class Step6DeliveryResilienceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = _load_generate_docs()

    def setUp(self):
        self.mod.reset_step6_llm_fallback_state()

    def tearDown(self):
        self.mod.reset_step6_llm_fallback_state()

    def test_summary_401_falls_back_to_deepseek_and_persists_for_new_clients(self):
        env = {
            "SUMMARY_API_KEY": "stale-summary-key",
            "SUMMARY_BASE_URL": "https://summary.invalid/v1",
            "SUMMARY_MODEL": "stale-summary-model",
            "DEEPSEEK_API_KEY": "stale-summary-key",
            "DEEPSEEK_BASE_URL": "https://summary.invalid/v1",
            "DEEPSEEK_MODEL": "stale-summary-model",
            "DPR_FALLBACK_LLM_API_KEY": "working-deepseek-key",
            "DPR_FALLBACK_LLM_BASE_URL": "https://api.deepseek.com",
            "DPR_FALLBACK_LLM_MODEL": "deepseek-v4-flash",
        }
        calls = []

        def fake_chat(client_self, messages, response_format=None):
            calls.append((client_self.api_key, client_self.base_url, client_self.model))
            if client_self.api_key == "stale-summary-key":
                raise _http_error(401, "Authentication Fails")
            return {"content": "精读正文（完）"}

        with patch.dict(os.environ, env, clear=True), patch.object(
            self.mod.DeepSeekClient, "chat", fake_chat
        ):
            client1 = self.mod.create_llm_client()
            assert client1 is not None
            self.assertEqual(client1.api_key, "stale-summary-key")

            text = self.mod.call_llm_text(
                client1,
                [{"role": "user", "content": "hi"}],
                temperature=0.2,
                max_tokens=128,
            )
            self.assertEqual(text, "精读正文（完）")
            self.assertEqual(client1.api_key, "working-deepseek-key")
            self.assertEqual(client1.base_url, "https://api.deepseek.com")
            self.assertEqual(client1.model, "deepseek-v4-flash")

            # Subsequent clients immediately use the working fallback without re-hitting stale SUMMARY_*
            client2 = self.mod.create_llm_client()
            assert client2 is not None
            self.assertEqual(client2.api_key, "working-deepseek-key")
            self.assertEqual(client2.model, "deepseek-v4-flash")
            text2 = self.mod.call_llm_text(
                client2,
                [{"role": "user", "content": "hi again"}],
                temperature=0.2,
                max_tokens=128,
            )
            self.assertEqual(text2, "精读正文（完）")

        self.assertEqual(
            calls,
            [
                ("stale-summary-key", "https://summary.invalid/v1", "stale-summary-model"),
                ("working-deepseek-key", "https://api.deepseek.com", "deepseek-v4-flash"),
                ("working-deepseek-key", "https://api.deepseek.com", "deepseek-v4-flash"),
            ],
        )

    def test_structured_json_404_model_falls_back_to_filter_model(self):
        env = {
            "SUMMARY_API_KEY": "same-key",
            "SUMMARY_BASE_URL": "https://api.deepseek.com",
            "SUMMARY_MODEL": "nonexistent-summary-model",
            "DEEPSEEK_API_KEY": "same-key",
            "DEEPSEEK_BASE_URL": "https://api.deepseek.com",
            "DEEPSEEK_FILTER_MODEL": "deepseek-v4-flash",
        }
        seen_models = []

        def fake_chat_structured(client_self, **kwargs):
            seen_models.append(client_self.model)
            if client_self.model == "nonexistent-summary-model":
                raise _http_error(404, "model_not_found")
            return {
                "content": '{"title_zh":"中文标题","abstract_zh":"中文摘要"}',
                "parsed": {"title_zh": "中文标题", "abstract_zh": "中文摘要"},
                "parse_error": None,
                "refusal": "",
                "finish_reason": "stop",
            }

        with patch.dict(os.environ, env, clear=True), patch.object(
            self.mod.DeepSeekClient, "chat_structured", fake_chat_structured
        ):
            client = self.mod.create_llm_client()
            assert client is not None
            title_zh, abstract_zh = self.mod.translate_title_and_abstract_to_zh(
                "Paper Title", "Paper Abstract", client=client
            )

        self.assertEqual((title_zh, abstract_zh), ("中文标题", "中文摘要"))
        self.assertEqual(seen_models, ["nonexistent-summary-model", "deepseek-v4-flash"])

    def test_generate_deep_summary_aborts_immediately_on_hard_llm_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            md_path = Path(tmpdir) / "paper.md"
            txt_path = Path(tmpdir) / "paper.txt"
            md_path.write_text("# Demo\n\n## Abstract\nText\n", encoding="utf-8")
            txt_path.write_text("Full text " * 300, encoding="utf-8")

            attempts = []

            def fail_402(*args, **kwargs):
                attempts.append(1)
                raise _http_error(402, "Insufficient Balance")

            with patch.object(self.mod, "call_llm_text", side_effect=fail_402), patch.object(
                self.mod.time, "sleep"
            ) as mock_sleep:
                out = self.mod.generate_deep_summary(
                    str(md_path), str(txt_path), max_retries=3, client=object()
                )

            self.assertIsNone(out)
            self.assertEqual(len(attempts), 1)
            mock_sleep.assert_not_called()

    def test_process_paper_downgrades_new_deep_paper_when_summary_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            paper = _sample_paper("2612.00001v1", "Deep Paper Without Summary", 9.2)

            def fake_ensure_text(_url, txt_path):
                Path(txt_path).parent.mkdir(parents=True, exist_ok=True)
                Path(txt_path).write_text("Full text " * 300, encoding="utf-8")
                return "Full text"

            with patch.object(self.mod, "create_llm_client", return_value=object()), patch.object(
                self.mod, "ensure_text_content", side_effect=fake_ensure_text
            ), patch.object(
                self.mod, "maybe_generate_paper_media", return_value=([], [])
            ), patch.object(
                self.mod, "translate_title_and_abstract_to_zh", return_value=("中文标题", "中文摘要")
            ), patch.object(
                self.mod, "generate_deep_summary", return_value=None
            ):
                pid, _ = self.mod.process_paper(paper, "deep", "20261201", tmpdir)

            md_text = (Path(tmpdir) / f"{pid}.md").read_text(encoding="utf-8")
            meta = self.mod._parse_front_matter(md_text)
            self.assertEqual(meta.get("reading_section"), "quick")
            self.assertEqual(paper["_effective_section"], "quick")
            self.assertFalse(paper["_deep_summary_generated"])
            self.assertEqual(paper["_deep_downgrade_reason"], "deep_summary_failed")
            self.assertNotIn("## 论文详细总结（自动生成）", md_text)

    def test_ensure_reading_content_downgrades_existing_deep_page_when_summary_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            md_path = Path(tmpdir) / "paper.md"
            txt_path = Path(tmpdir) / "paper.txt"
            md_path.write_text(
                "---\ntitle: Existing Paper\ntitle_zh: 已有中文\ntldr: t\nmotivation: m\nmethod: me\nresult: r\nconclusion: c\nreading_section: deep\n---\n\n## 摘要\n已有摘要\n\n## Abstract\nText\n",
                encoding="utf-8",
            )
            paper = _sample_paper("2612.00002v1", "Existing Paper", 8.8)

            with patch.object(
                self.mod, "ensure_text_content", return_value="Full text"
            ), patch.object(
                self.mod, "generate_deep_summary", return_value=None
            ):
                meta = self.mod.ensure_reading_content(
                    paper, "deep", str(md_path), str(txt_path), object()
                )

            self.assertEqual(meta.get("reading_section"), "quick")
            self.assertEqual(paper["_effective_section"], "quick")
            self.assertFalse(paper["_deep_summary_generated"])
            self.assertEqual(paper["_deep_downgrade_reason"], "deep_summary_failed")

    def _run_step6_main(self, root: Path, date_str: str, deep_papers: list, quick_papers: list, *,
                        summary_side_effect, ensure_text_side_effect):
        rec_dir = root / "archive" / date_str / "recommend"
        rec_dir.mkdir(parents=True, exist_ok=True)
        rec_path = rec_dir / f"arxiv_papers_{date_str}.standard.json"
        rec_path.write_text(
            json.dumps({"deep_dive": deep_papers, "quick_skim": quick_papers}, ensure_ascii=False),
            encoding="utf-8",
        )
        docs_dir = root / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        tpl_dir = root / "docs_init"
        tpl_dir.mkdir(parents=True, exist_ok=True)
        (tpl_dir / "_home_notice.md").write_text("公告", encoding="utf-8")
        (tpl_dir / "_home_promo.md").write_text("宣传", encoding="utf-8")

        with patch.object(self.mod, "ROOT_DIR", str(root)), patch.object(
            self.mod, "HOME_TEMPLATE_DIR", str(tpl_dir)
        ), patch.object(
            self.mod, "LLM_CLIENT", None
        ), patch.object(
            self.mod, "create_llm_client", return_value=object()
        ), patch.object(
            self.mod, "ensure_text_content", side_effect=ensure_text_side_effect
        ), patch.object(
            self.mod, "maybe_generate_paper_media", return_value=([], [])
        ), patch.object(
            self.mod, "translate_title_and_abstract_to_zh", return_value=("中文标题", "中文摘要")
        ), patch.object(
            self.mod, "generate_deep_summary", side_effect=summary_side_effect
        ), patch.object(
            sys,
            "argv",
            [
                "6.generate_docs.py",
                "--date",
                date_str,
                "--mode",
                "standard",
                "--docs-dir",
                str(docs_dir),
                "--docs-concurrency",
                "1",
            ],
        ):
            self.mod.main()

    def test_main_fails_gate_when_all_planned_deep_summaries_fail(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            date_str = "20261201"
            deep_papers = [
                _sample_paper("2612.10001v1", "Deep One", 9.5),
                _sample_paper("2612.10002v1", "Deep Two", 8.5),
            ]
            quick_papers = [_sample_paper("2612.10003v1", "Quick One", 7.0)]

            def ok_fulltext(_url, txt_path):
                Path(txt_path).parent.mkdir(parents=True, exist_ok=True)
                Path(txt_path).write_text("Full text " * 300, encoding="utf-8")
                return "Full text"

            with self.assertRaises(RuntimeError) as ctx:
                self._run_step6_main(
                    root,
                    date_str,
                    deep_papers,
                    quick_papers,
                    summary_side_effect=lambda *a, **k: None,
                    ensure_text_side_effect=ok_fulltext,
                )

            self.assertIn("精读全文总结交付失败", str(ctx.exception))
            report_path = root / "archive" / date_str / "logs" / "daily_report.json"
            self.assertTrue(report_path.exists())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["deep_planned_count"], 2)
            self.assertEqual(report["deep_summary_generated_count"], 0)
            self.assertEqual(report["deep_downgraded_summary_count"], 2)
            self.assertEqual(report["deep_downgraded_pdf_count"], 0)
            # Failed gate must not publish empty deep articles into sidebar or home README
            self.assertFalse((root / "docs" / "_sidebar.md").exists())
            self.assertFalse((root / "docs" / "README.md").exists())

    def test_main_partial_deep_failure_downgrades_failed_paper_to_quick(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            date_str = "20261201"
            deep_papers = [
                _sample_paper("2612.20001v1", "Deep Good", 9.5),
                _sample_paper("2612.20002v1", "Deep Bad", 8.5),
            ]
            quick_papers = [_sample_paper("2612.20003v1", "Quick Normal", 7.0)]

            def ok_fulltext(_url, txt_path):
                Path(txt_path).parent.mkdir(parents=True, exist_ok=True)
                Path(txt_path).write_text("Full text " * 300, encoding="utf-8")
                return "Full text"

            def partial_summary(md_path, *args, **kwargs):
                if "2612.20001v1" in md_path:
                    return "### 1. 核心问题\n完整精读总结。\n（完）"
                return None

            self._run_step6_main(
                root,
                date_str,
                deep_papers,
                quick_papers,
                summary_side_effect=partial_summary,
                ensure_text_side_effect=ok_fulltext,
            )

            report = json.loads(
                (root / "archive" / date_str / "logs" / "daily_report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(report["status"], "success")
            self.assertEqual(report["deep_planned_count"], 2)
            self.assertEqual(report["deep_summary_generated_count"], 1)
            self.assertEqual(report["deep_count"], 1)
            self.assertEqual(report["deep_downgraded_count"], 1)
            self.assertEqual(report["deep_downgraded_summary_count"], 1)
            self.assertEqual(report["quick_count"], 2)

            state = json.loads(
                (root / "docs" / "202612" / "01" / "_daily_state.json").read_text(encoding="utf-8")
            )
            by_id = {p["paper_id"]: p for p in state["papers"]}
            self.assertEqual(by_id["2612.20001v1"]["section"], "deep")
            self.assertEqual(by_id["2612.20002v1"]["section"], "quick")
            self.assertEqual(by_id["2612.20002v1"]["score"], 8.5)
            self.assertEqual(by_id["2612.20003v1"]["section"], "quick")

            day_readme = (root / "docs" / "202612" / "01" / "README.md").read_text(encoding="utf-8")
            deep_block = day_readme.split("## 精读区", 1)[1].split("## 速读区", 1)[0]
            quick_block = day_readme.split("## 速读区", 1)[1]
            self.assertIn("Deep Good", deep_block)
            self.assertNotIn("Deep Bad", deep_block)
            self.assertIn("Deep Bad", quick_block)
            self.assertIn("Quick Normal", quick_block)

    def test_main_all_pdf_unavailable_downgrades_cleanly_without_llm_gate_error(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            date_str = "20261201"
            deep_papers = [_sample_paper("2612.30001v1", "PDF Blocked Paper", 9.0)]

            self._run_step6_main(
                root,
                date_str,
                deep_papers,
                [],
                summary_side_effect=AssertionError("PDF unavailable should not call generate_deep_summary"),
                ensure_text_side_effect=requests.HTTPError("520 Server Error"),
            )

            report = json.loads(
                (root / "archive" / date_str / "logs" / "daily_report.json").read_text(encoding="utf-8")
            )
            self.assertEqual(report["status"], "success")
            self.assertEqual(report["deep_planned_count"], 1)
            self.assertEqual(report["deep_summary_generated_count"], 0)
            self.assertEqual(report["deep_downgraded_pdf_count"], 1)
            self.assertEqual(report["deep_downgraded_summary_count"], 0)
            self.assertEqual(report["deep_count"], 0)
            self.assertEqual(report["quick_count"], 1)

    def test_topic_research_fails_gate_when_deep_summaries_all_fail(self):
        import topic_research as tr

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            config = {
                "subscriptions": {
                    "intent_profiles": [
                        {
                            "tag": "reasoning",
                            "description": "reasoning",
                            "keywords": [{"keyword": "reasoning"}],
                            "intent_queries": [{"query": "llm reasoning"}],
                        }
                    ]
                }
            }
            plan, _ = tr.research_plan(config, "reasoning", "90", "2026-12-01")
            paper = _sample_paper("2612.40001v1", "Topic Deep Paper", 9.0)
            generator = tr._load_step_module("6.generate_docs.py", "dpr_generate_docs_for_topic")

            def ok_fulltext(_url, txt_path):
                Path(txt_path).parent.mkdir(parents=True, exist_ok=True)
                Path(txt_path).write_text("Full text " * 300, encoding="utf-8")
                return "Full text"

            with patch.object(
                tr, "verify_publications", side_effect=lambda papers, r, resolve_pdfs=True: list(papers)
            ), patch.object(
                generator, "ensure_text_content", side_effect=ok_fulltext
            ), patch.object(
                generator, "maybe_generate_paper_media", return_value=([], [])
            ), patch.object(
                generator, "translate_title_and_abstract_to_zh", return_value=("中文标题", "中文摘要")
            ), patch.object(
                generator, "generate_deep_summary", return_value=None
            ), patch.dict(
                os.environ, {"SUMMARY_API_KEY": "test-summary-key"}
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    tr.publish_topic_results(root, plan, [paper], [], {"missing_inventory": []})

            self.assertIn("精读全文总结交付失败", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
