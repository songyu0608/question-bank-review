import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from review import compare,decode_bank,handler,ThreadingHTTPServer
from demo import make_demo,run,BANK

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
