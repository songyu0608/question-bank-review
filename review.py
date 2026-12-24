"""Read-only, localhost question-bank comparison."""
import argparse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
import subprocess
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
BANK = re.compile(r"exams/[^/\x00]+/questions\.json\Z")
REF = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_./-]{0,199}\Z")
MAX_BANK = 12_000_000
JSON_TOO_DEEP = "JSON 중첩이 너무 깊습니다. 중첩 단계를 줄여 주세요."
JOIN_SQL = """
WITH ids AS (SELECT id FROM before_q UNION SELECT id FROM after_q)
SELECT ids.id, b.raw, a.raw
FROM ids LEFT JOIN before_q b ON b.id=ids.id
         LEFT JOIN after_q a ON a.id=ids.id
WHERE b.raw IS NULL OR a.raw IS NULL OR b.raw<>a.raw
ORDER BY ids.id
"""

def git(repo, *args, missing=False):
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=15)
    except subprocess.TimeoutExpired as e:
        raise ValueError("Git 응답 시간이 초과됐습니다.") from e
    except FileNotFoundError as e:
        raise ValueError("Git을 설치하고 PATH에 추가해 주세요.") from e
    if p.returncode:
        if missing:
            return None
        raise ValueError("Git 작업 실패: 저장소와 로컬 브랜치 이름을 확인해 주세요.")
    return p.stdout

def revision(repo, ref):
    if not isinstance(ref, str) or not REF.fullmatch(ref):
        raise ValueError("로컬 브랜치 이름 또는 커밋 SHA를 입력해 주세요.")
    # A short name can resolve to a tag even when a local branch has the same name.
    if not ref.startswith("refs/"):
        candidates = [f"refs/{kind}/{ref}" for kind in ("heads", "tags", "remotes")]
        found = git(repo, "for-each-ref", "--format=%(refname)", "--", *candidates).splitlines()
        matches = [name for name in candidates if name.encode() in found]
        if len(matches) > 1:
            raise ValueError(f"이름이 겹칩니다. {', '.join(matches)} 중 하나를 입력해 주세요.")
    return git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()

def bank_paths(repo, sha):
    data = git(repo, "ls-tree", "-r", "--name-only", "-z", sha, "--", "exams")
    return {p for p in data.decode("utf-8").split("\x00") if BANK.fullmatch(p)}

def load_bank(repo, sha, path):
    obj = f"{sha}:{path}"
    size = int(git(repo, "cat-file", "-s", obj))
    if size > MAX_BANK:
        raise ValueError(f"파일이 12MB 읽기 한도를 넘었습니다: {path}")
    return decode_bank(git(repo, "show", obj))

def parse_json(raw):
    try:
        return json.loads(raw)
    except RecursionError as e:
        raise ValueError(JSON_TOO_DEEP) from e

def decode_bank(raw):
    try:
        data = parse_json(raw)
    except (UnicodeError, json.JSONDecodeError) as e:
        raise ValueError("문제은행 JSON을 읽을 수 없습니다.") from e
    if not isinstance(data, list):
        raise ValueError("문제은행은 문항 배열이어야 합니다.")
    rows = {}
    for q in data:
        if not isinstance(q, dict) or not isinstance(q.get("id"), str) or not q["id"]:
            raise ValueError("비어 있거나 형식이 잘못된 문항 ID가 있습니다.")
        if q["id"] in rows:
            raise ValueError(f"중복 문항 ID: {q['id']}")
        opt = q.get("options")
        if not isinstance(opt, list) or not opt or any(
            not isinstance(o, dict) or not isinstance(o.get("text"), str)
            or not isinstance(o.get("correct"), bool) for o in opt
        ):
            raise ValueError(f"지원하지 않는 보기 형식: {q['id']}")
        if not any(o["correct"] for o in opt):
            raise ValueError(f"정답 표시가 없는 문항: {q['id']}")
        rows[q["id"]] = q
    return rows

def normalized(s):
    return " ".join(s.split())

def selected(q):
    return [(i + 1, normalized(o["text"])) for i, o in enumerate(q["options"]) if o["correct"]]

def edited_order(before, after, old_counts, new_counts):
    # A single replacement can leave every shared occurrence in place.
    if len(before) == len(after) and sum(x != y for x, y in zip(before, after)) == 1:
        return None
    shared = old_counts & new_counts
    stable = {t for t in shared if old_counts[t] == new_counts[t]}
    if [t for t in before if t in stable] != [t for t in after if t in stable]:
        return "공통 보기 순서 변경"
    if len(stable) != len(shared):
        # Can all shared copies occur in order? Bound the LCS work for large banks.
        left, right = ([t for t in seq if t in shared] for seq in (before, after))
        if len(left) * len(right) > 250_000:
            return "보기 순서 확인 필요"
        lengths = [0] * (len(right) + 1)
        for x in left:
            previous, lengths = lengths, [0]
            for j, y in enumerate(right):
                lengths.append(previous[j] + 1 if x == y else max(previous[j + 1], lengths[-1]))
        if lengths[-1] < shared.total():
            return "공통 보기 순서 변경"
    # Pure insertions, deletions and count changes need no further warning.
    if old_counts.keys() != new_counts.keys() and shared.total() < min(len(before), len(after)):
        return "보기 순서 확인 필요"
    return None

def changed_rows(before, after):
    conn = sqlite3.connect(":memory:")
    try:
        for tab, data in (("before_q", before), ("after_q", after)):
            conn.execute(f"CREATE TABLE {tab}(id TEXT PRIMARY KEY, raw TEXT NOT NULL)")
            try:
                conn.executemany(f"INSERT INTO {tab} VALUES (?,?)", (
                    (i, json.dumps(q, ensure_ascii=False, sort_keys=True)) for i, q in data.items()
                ))
            except RecursionError as e:
                # Nested metadata can decode successfully but exceed the encoder's limit.
                raise ValueError(JSON_TOO_DEEP) from e
        for qid, l, r in conn.execute(JOIN_SQL):
            b = json.loads(l) if l else None
            a = json.loads(r) if r else None
            notes = []
            if b is None:
                notes.append("ID 추가")
            elif a is None:
                notes.append("ID 삭제")
            else:
                bo, ao = ([normalized(o["text"]) for o in q["options"]] for q in (b, a))
                bs, ass = selected(b), selected(a)
                if Counter(x for _, x in bs) != Counter(x for _, x in ass):
                    notes.append("정답 표기 또는 내용 변경")
                old_numbers, new_numbers = ({n for n, _ in answers} for answers in (bs, ass))
                if len(old_numbers) != len(new_numbers):
                    notes.append("정답 개수 변경")
                if old_numbers - new_numbers and new_numbers - old_numbers:
                    notes.append("정답 번호 이동")
                if bo != ao:
                    old_counts, new_counts = Counter(bo), Counter(ao)
                    if old_counts == new_counts:
                        notes.append("보기 순서 변경")
                    else:
                        notes.append("보기 문구 변경")
                        order = edited_order(bo, ao, old_counts, new_counts)
                        if order:
                            notes.append(order)
                if not notes:
                    notes.append("문항·해설·설정 등 기타 변경")
            warnings = {"ID 삭제", "정답 표기 또는 내용 변경", "정답 개수 변경", "정답 번호 이동", "보기 순서 변경",
                        "공통 보기 순서 변경", "보기 순서 확인 필요"}
            yield {"id": qid, "labels": notes, "warning": bool(warnings.intersection(notes)), "before": b, "after": a}
    finally:
        conn.close()

def compare(repo, base, head, path="", mode="merge-base"):
    a, b = revision(repo, base), revision(repo, head)
    if mode not in ("merge-base", "direct"):
        raise ValueError("지원하지 않는 비교 방식입니다.")
    start = git(repo, "merge-base", a, b).decode().strip() if mode == "merge-base" else a
    old, new = bank_paths(repo, start), bank_paths(repo, b)
    all_paths = old | new
    excluded = 0
    if path and (not isinstance(path, str) or not BANK.fullmatch(path)):
        raise ValueError("비교 제외 경로입니다. exams/<시험>/questions.json 경로만 지원합니다.")
    if path and path not in all_paths:
        raise ValueError("지정된 두 버전에 없는 문제은행 경로입니다.")
    if path:
        paths = [path]
    else:
        names = git(repo, "diff", "--name-only", "--no-renames", "-z", start, b, "--", "exams")
        changed = {p for p in names.decode("utf-8").split("\x00") if p.endswith("/questions.json")}
        paths = sorted(all_paths & changed)
        excluded = len(changed - all_paths)
    reports, skipped = [], []
    for name in paths:
        try:
            lq = load_bank(repo, start, name) if name in old else {}
            rq = load_bank(repo, b, name) if name in new else {}
            reports.extend(dict(file=name, **row) for row in changed_rows(lq, rq))
        except ValueError as e:
            skipped.append({"file": name, "reason": str(e)})
    return {"base": a, "comparedFrom": start, "head": b, "files": len(paths), "changes": reports,
            "warnings": sum(r["warning"] for r in reports), "skipped": skipped, "excluded": excluded, "mode": mode}

def handler(repo):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, data, mime="application/json; charset=utf-8"):
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def host_ok(self):
            return self.headers.get("Host") in {
                f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"
            }

        def do_GET(self):
            if not self.host_ok():
                return self.reply(403, {"error": "로컬 주소로 열어 주세요."})
            p = urlsplit(self.path).path
            if p == "/":
                return self.reply(200, (ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
            self.reply(404, {"error": "없는 경로입니다."})

        def do_POST(self):
            host = self.headers.get("Host")
            if not self.host_ok() or self.headers.get("Origin") not in (None, f"http://{host}"):
                return self.reply(403, {"error": "로컬 화면에서만 호출할 수 있습니다."})
            if self.path != "/api/comparisons":
                return self.reply(404, {"error": "없는 경로입니다."})
            if self.headers.get_content_type() != "application/json":
                return self.reply(415, {"error": "JSON 요청이 필요합니다."})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 1 <= length <= 4096:
                    raise ValueError("요청 크기 오류")
                d = parse_json(self.rfile.read(length))
                if not isinstance(d, dict) or not isinstance(d.get("path", ""), str):
                    raise ValueError("비교 요청 형식이 잘못됐습니다.")
                result = compare(repo, d.get("base"), d.get("head"), d.get("path", ""), d.get("mode", "merge-base"))
            except (ValueError, UnicodeError) as e:
                return self.reply(422, {"error": str(e)})
            self.reply(200, result)
    return Handler

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, type=Path, help="local cert-mock-exam checkout")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    if not args.repo.is_dir():
        ap.error("저장소 폴더가 없습니다.")
    try:
        git(args.repo, "rev-parse", "--git-dir")
    except ValueError as exc:
        ap.error(str(exc))
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler(args.repo)) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
