import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from review import changed_rows, compare, decode_bank, handler, ThreadingHTTPServer
from demo import BANK, make_demo, q, run

class Tests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo=Path(temp.name)
        make_demo(self.repo)

    def test_flags_and_no_worktree_mutation(self):
        old=run(self.repo,"status","--porcelain=v1","-b")
        d=compare(self.repo,"main","demo-review")
        self.assertEqual(d["files"],1)
        self.assertEqual((len(d["changes"]),d["warnings"]), (5,3))
        self.assertEqual(run(self.repo,"status","--porcelain=v1","-b"),old)
        rows={i["id"]:i for i in d["changes"]}
        self.assertEqual(rows["demo-moved"]["labels"],["정답 번호 이동","보기 순서 변경"])
        self.assertIn("정답 표기 또는 내용 변경",rows["demo-content"]["labels"])
        self.assertTrue(rows["demo-removed"]["warning"])
        self.assertFalse(rows["demo-added"]["warning"])
        self.assertEqual(rows["demo-stem"]["labels"],["문항·해설·설정 등 기타 변경"])

    def test_merge_base_vs_tip(self):
        file=self.repo/BANK
        bank=json.loads(file.read_text(encoding="utf-8"))
        bank[0]["stem"]="only on main"
        file.write_text(json.dumps(bank,ensure_ascii=False),encoding="utf-8")
        run(self.repo,"add",BANK)
        run(self.repo,"commit","-m","base tip moved")
        self.assertNotEqual(compare(self.repo,"main","demo-review")["comparedFrom"],compare(self.repo,"main","demo-review",mode="direct")["comparedFrom"])

    def test_unicode_bank_auto_and_explicit_path(self):
        path = "exams/한글 시험/questions.json"
        file = self.repo / path
        file.parent.mkdir()

        def save(correct):
            file.write_text(json.dumps([q("one", ["A", "B"], [correct])]), encoding="utf-8")
            run(self.repo, "add", path)
            run(self.repo, "commit", "-m", "synthetic answer")

        save(0)
        run(self.repo, "switch", "-c", "answer-edit")
        save(1)
        for requested in ("", path):
            with self.subTest(path=requested):
                result = compare(self.repo, "main", "answer-edit", requested)
                self.assertEqual((result["files"], result["warnings"]), (1, 1))
                self.assertEqual(result["changes"][0]["file"], path)
                self.assertIn("정답 번호 이동", result["changes"][0]["labels"])

    def test_ambiguous_name_requires_explicit_ref(self):
        run(self.repo, "tag", "demo-review", "main")
        run(self.repo, "config", "core.warnAmbiguousRefs", "false")
        for ref, warnings in (("refs/heads/demo-review", 3), ("refs/tags/demo-review", 0)):
            result = compare(self.repo, "main", ref, BANK)
            self.assertEqual(result["head"], run(self.repo, "rev-parse", ref).strip())
            self.assertEqual(result["warnings"], warnings)
        with self.assertRaisesRegex(ValueError, "refs/heads/demo-review"):
            compare(self.repo, "main", "demo-review")

    def test_shared_order_when_duplicate_count_changes(self):
        before = {"one": q("one", "ABCDE", [0])}
        for texts, reordered in (("ACBDD", True), ("ABCDD", False)):
            with self.subTest(texts=texts):
                after = {"one": q("one", texts, [0])}
                row, = changed_rows(before, after)
                self.assertIn("보기 문구 변경", row["labels"])
                self.assertEqual("공통 보기 순서 변경" in row["labels"], reordered)
                self.assertEqual(row["warning"], reordered)

    def test_reject_unknown_ref_and_path(self):
        with self.assertRaises(ValueError): compare(self.repo,"main","--help")
        with self.assertRaises(ValueError): compare(self.repo,"main","demo-review","../README.md")

    def test_duplicate_id_not_silently_overwritten(self):
        with self.assertRaisesRegex(ValueError,"중복 문항"):
            decode_bank(b'[{"id":"x","options":[{"text":"x","correct":true}]},{"id":"x"}]')

    def test_same_refs_empty(self):
        self.assertEqual(compare(self.repo,"main","main")["changes"],[])

    def test_http_comparison_and_origin(self):
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.repo)) as s:
            worker=threading.Thread(target=s.serve_forever,daemon=True)
            worker.start()
            try:
                url=f"http://127.0.0.1:{s.server_port}"
                with urlopen(url,timeout=5) as p:
                    self.assertIn("문제은행 변경 검수",p.read().decode())
                req=Request(url+"/api/comparisons",data=b'{"base":"main","head":"demo-review"}',
                            headers={"Content-Type":"application/json"})
                with urlopen(req,timeout=5) as p: self.assertEqual(json.load(p)["warnings"],3)
                req.add_header("Origin","https://external.example")
                with self.assertRaises(HTTPError) as e: urlopen(req,timeout=5)
                self.assertEqual(e.exception.code,403)
            finally:
                s.shutdown()
                worker.join()
