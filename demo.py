"""Build a fictional two-branch repository in a fresh temporary directory."""
import json
import subprocess
import tempfile
from pathlib import Path

BANK = "exams/demo-qa/questions.json"

def run(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.STDOUT).decode()

def q(id, options, correct, stem="자작 예제 문항"):
    return {"id":id, "stem":stem, "options":[
        {"text": text, "correct": i in correct, "why":"예제 해설"} for i,text in enumerate(options)
    ]}

def make_demo(repo):
    run(repo,"init","-b","main")
    run(repo,"config","user.name","Demo")
    run(repo,"config","user.email","demo@example.test")
    file=repo/BANK
    file.parent.mkdir(parents=True)
    def save(data):
        file.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
        run(repo,"add",BANK)
        run(repo,"commit","-m","synthetic snapshot")
    save([q("demo-moved",["빨강","파랑"],[0]),q("demo-content",["원","삼각형"],[0]),
          q("demo-removed",["봄","여름"],[0]),q("demo-stem",["가","나"],[0])])
    run(repo,"switch","-c","demo-review")
    save([q("demo-moved",["파랑","빨강"],[1]),q("demo-content",["원","삼각형"],[1]),
          q("demo-added",["낮","밤"],[0]),q("demo-stem",["가","나"],[0],"질문 문구만 수정")])
    run(repo,"switch","main")

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="question-bank-demo-") as tmp:
        repo=Path(tmp)
        make_demo(repo)
        print("비교 브랜치: demo-review (기준 main)",flush=True)
        from review import handler, ThreadingHTTPServer
        with ThreadingHTTPServer(("127.0.0.1",8765),handler(repo)) as server:
            print("http://127.0.0.1:8765/",flush=True)
            try: server.serve_forever()
            except KeyboardInterrupt: pass
