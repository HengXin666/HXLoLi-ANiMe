#!/usr/bin/env python3
"""bili_watch.py 的单测, 运行: python3 scripts/bili-watch/test_bili_watch.py"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import tempfile
import unittest

os.environ.setdefault("GITHUB_REPOSITORY", "HengXin666/HXLoLi-ANiMe")
os.environ["LABEL_MERGE_WAIT"] = "0"
import bili_watch as bw  # noqa: E402

BODY = """B 站观看确认, 勾选的集打 state:待合入 后写入 bgm.tv

- [x] <!-- bili-watch sid=100 ep=1001 --> 某番 第1话 · 观看 23:40 / 正片 23:40 (100%) · BV1xx P1 某UP
- [X] <!-- bili-watch sid=100 ep=1002 --> 某番 第2话 · 观看 20:00 / 正片 23:40 (85%) · BV1xx P2 某UP
- [ ] <!-- bili-watch sid=100 ep=1003 --> 某番 第3话 · 观看 12:00 / 正片 23:40 (51%) · BV1xx P3 某UP
- [x] <!-- bili-watch sid=200 ep=2001 --> 另一番 第1话 · 观看 24:00 / 正片 24:00 (100%) · BV2yy P1 另一UP
- [x] <!-- bili-watch sid=abc ep=1 --> 坏行 sid 不是数字
- [x] <!-- bili-watch ep=3001 --> 坏行 缺 sid
- [x] 普通勾选框没有注释
- [x] <!-- bili-watch sid=100 ep=1003 --> 重复行以第一次为准
"""


def http_error(code: int) -> RuntimeError:
    return RuntimeError(f"bgm GET /x -> {code}: not found")


class FakeBgm:
    """按 sid 记 bgm 上的收藏与看过的集, 写接口会改状态"""

    def __init__(self, collected=None, fail_on=None):
        self.collected = {sid: set(eps) for sid, eps in (collected or {}).items()}
        self.writes = []
        self.fail_on = fail_on

    def __call__(self, method, path, body=None):
        parts = path.split("?")[0].split("/")
        sid = int(parts[5])
        if method == "GET":
            if sid not in self.collected:
                raise http_error(404)
            if path.split("?")[0].endswith("/episodes"):
                data = [{"episode": {"id": ep}, "type": 2} for ep in sorted(self.collected[sid])]
                return {"data": data, "total": len(data)}
            return {"subject_id": sid}
        self.writes.append((method, path.split("?")[0], body))
        if self.fail_on == method:
            raise RuntimeError(f"bgm {method} {path} -> 400: bad request")
        if method == "POST":
            self.collected.setdefault(sid, set())
        else:
            self.collected[sid].update(body["episode_id"])
        return {}


class FakeGitHub:
    """够 confirm 用的 GitHub REST 子集, 记录所有写操作"""

    def __init__(self, body, permission="admin"):
        self.body = body
        self.permission = permission
        self.files = {}
        self.writes = []
        self.head = "sha0"

    def __call__(self, method, path, body=None, headers=None):
        if method != "GET":
            self.writes.append((method, path, body))
        if method == "GET" and path.endswith("/issues/7"):
            return {"number": 7, "body": self.body, "state": "open"}
        if "/collaborators/" in path:
            return {"permission": self.permission}
        if "/contents/" in path:
            name = path.split("/contents/")[1].split("?")[0]
            if method == "PUT":
                self.files[name] = base64.b64decode(body["content"]).decode()
                self.head = f"sha{len(self.files)}"
                return {"commit": {"sha": self.head}}
            if name not in self.files:
                raise RuntimeError(f"GitHub API GET {path} -> 404: Not Found")
            return {"content": base64.b64encode(self.files[name].encode()).decode(), "sha": "blob"}
        if "/git/ref/heads/" in path:
            return {"object": {"sha": self.head}}
        if method == "GET" and "/pulls?" in path:
            return []
        if method == "POST" and path.endswith("/pulls"):
            return {"number": 50}
        if method == "GET" and path.endswith("/pulls/50"):
            return {"head": {"sha": self.head}}
        return {}

    def merged_archive(self):
        return json.loads(self.files["data/bili-watch/7.json"])


class ParseBody(unittest.TestCase):
    def test_reads_checked_unchecked_and_skips_malformed(self):
        got = [(e.sid, e.ep, e.checked) for e in bw.parse_body(BODY)]
        self.assertEqual(got, [(100, 1001, True), (100, 1002, True), (100, 1003, False), (200, 2001, True)])

    def test_keeps_display_text(self):
        self.assertTrue(bw.parse_body(BODY)[0].text.startswith("某番 第1话"))

    def test_empty_body(self):
        self.assertEqual(bw.parse_body(""), [])


class Plan(unittest.TestCase):
    def test_uncollected_subject_is_collected_then_marked(self):
        calls = bw.plan(bw.parse_body(BODY), {})
        self.assertEqual(
            [(c.method, c.path, c.body) for c in calls],
            [
                ("POST", "/v0/users/-/collections/100", {"type": 3}),
                ("PATCH", "/v0/users/-/collections/100/episodes", {"episode_id": [1001, 1002], "type": 2}),
                ("POST", "/v0/users/-/collections/200", {"type": 3}),
                ("PATCH", "/v0/users/-/collections/200/episodes", {"episode_id": [2001], "type": 2}),
            ],
        )

    def test_only_missing_episodes_on_collected_subject(self):
        state = {100: bw.SubjectState(True, frozenset({1001})), 200: bw.SubjectState(True, frozenset({2001}))}
        calls = bw.plan(bw.parse_body(BODY), state)
        self.assertEqual([(c.method, c.body) for c in calls], [("PATCH", {"episode_id": [1002], "type": 2})])

    def test_rerun_after_success_writes_nothing(self):
        fake = FakeBgm()
        entries = bw.parse_body(BODY)
        for c in bw.plan(entries, bw.read_state({100, 200}, lambda p: fake("GET", p))):
            fake(c.method, c.path, c.body)
        again = bw.plan(entries, bw.read_state({100, 200}, lambda p: fake("GET", p)))
        self.assertEqual(again, [])
        self.assertEqual(fake.collected, {100: {1001, 1002}, 200: {2001}})

    def test_read_state_raises_on_non_404(self):
        def get(path):
            raise http_error(500)

        with self.assertRaises(RuntimeError):
            bw.read_state({100}, get)


class Archive(unittest.TestCase):
    def test_unchecked_lines_are_rejected(self):
        self.assertEqual(
            bw.archive(7, bw.parse_body(BODY)),
            {
                "issue": 7,
                "confirmed": [{"sid": 100, "ep": 1001}, {"sid": 100, "ep": 1002}, {"sid": 200, "ep": 2001}],
                "rejected": [{"sid": 100, "ep": 1003}],
            },
        )


class Confirm(unittest.TestCase):
    def run_confirm(self, gh, bgm, *extra):
        os.environ["BILI_WATCH_SENDER"] = "HengXin666"
        saved = (bw.flow.api, bw.bgm_sync.bgm, bw.bgm_sync.BGM_TOKEN)
        bw.flow.api, bw.bgm_sync.bgm, bw.bgm_sync.BGM_TOKEN = gh, bgm, "t"
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                bw.main(["confirm", "--issue", "7", *extra])
            code = 0
        except SystemExit as e:
            code = e.code
        finally:
            bw.flow.api, bw.bgm_sync.bgm, bw.bgm_sync.BGM_TOKEN = saved
        return code, out.getvalue()

    def test_success_writes_bgm_archives_and_closes(self):
        gh, bgm = FakeGitHub(BODY), FakeBgm()
        self.assertEqual(self.run_confirm(gh, bgm)[0], 0)
        self.assertEqual(bgm.collected, {100: {1001, 1002}, 200: {2001}})
        self.assertEqual(gh.merged_archive()["rejected"], [{"sid": 100, "ep": 1003}])
        self.assertIn(
            ("PATCH", "/repos/HengXin666/HXLoLi-ANiMe/issues/7", {"state": "closed", "state_reason": "completed"}),
            gh.writes,
        )

    def test_relabel_after_success_writes_nothing_new(self):
        gh, bgm = FakeGitHub(BODY), FakeBgm()
        self.run_confirm(gh, bgm)
        bgm_writes, archive_puts = (
            len(bgm.writes),
            len([w for w in gh.writes if w[0] == "PUT" and "/contents/" in w[1]]),
        )
        self.assertEqual(self.run_confirm(gh, bgm)[0], 0)
        self.assertEqual(len(bgm.writes), bgm_writes)
        self.assertEqual(len([w for w in gh.writes if w[0] == "PUT" and "/contents/" in w[1]]), archive_puts)

    def test_bgm_error_comments_unlabels_and_keeps_open(self):
        gh, bgm = FakeGitHub(BODY), FakeBgm(fail_on="PATCH")
        self.assertEqual(self.run_confirm(gh, bgm)[0], 1)
        self.assertEqual(gh.files, {})
        self.assertTrue(
            any(m == "DELETE" and p.endswith("/labels/state%3A%E5%BE%85%E5%90%88%E5%85%A5") for m, p, _ in gh.writes)
        )
        self.assertTrue(any(m == "POST" and p.endswith("/issues/7/comments") for m, p, _ in gh.writes))
        self.assertFalse(any(b and b.get("state") == "closed" for _, _, b in gh.writes))

    def test_labeler_without_write_permission_is_ignored(self):
        gh, bgm = FakeGitHub(BODY, permission="triage"), FakeBgm()
        self.assertEqual(self.run_confirm(gh, bgm)[0], 0)
        self.assertEqual((bgm.writes, gh.writes), ([], []))

    def test_dry_run_prints_calls_and_writes_nothing(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(BODY)
        gh, bgm = FakeGitHub(BODY), FakeBgm(collected={200: {2001}})
        code, out = self.run_confirm(gh, bgm, "--dry-run", "--body-file", f.name)
        os.unlink(f.name)
        self.assertEqual(code, 0)
        self.assertIn('PATCH /v0/users/-/collections/100/episodes {"episode_id": [1001, 1002], "type": 2}', out)
        self.assertNotIn("collections/200", out)
        self.assertEqual((bgm.writes, gh.writes), ([], []))


if __name__ == "__main__":
    unittest.main()
