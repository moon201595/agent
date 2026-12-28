"""hub_proposals 시험 — 임시 공유 폴더 · 임시 데이터 폴더와 가짜 모델만 쓴다(~/research-hub · 운영 과업 목록 · 실제 CLI 를 건드리지 않는다)."""
from __future__ import annotations

import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import hub_proposals as hp

NOW = datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc)      # 2026-W50 월요일 12:00 KST

STATE = """---
project: p
---
## 막힌 문제 · 열린 쟁점
- 비밀스러운 내부 쟁점 문장
## 찾고 싶은 자료
- 실행 중 실패 감지(OOD runtime monitor)(구현)
- 행동 트리 기반 실행 감독(입문)
- 낮게 볼 것: 다중 에이전트 협업
## 최근 쓴 논문
- 아직 없음
"""

TASKS = {
    "team_agent": [{"task_id": "AG-06", "title": "PDDL 계획기", "needs": "계획기 호출", "queries": ["pyperplan", "fast downward"], "priority": "high"},
                   {"task_id": "AG-07", "title": "실행 감독", "needs": "행동 트리", "queries": ["py_trees"], "priority": "high"}],
    "team_robot": [{"task_id": "RB-12", "title": "표식 검출", "needs": "카메라", "queries": ["apriltag"], "priority": "normal"}],
}


def _setup(tmp_path: Path, git: bool = True) -> tuple[Path, Path]:
    hub = tmp_path / "hub"
    (hub / "projects" / "p").mkdir(parents=True)
    (hub / "projects.json").write_text(json.dumps({"projects": {"p": {"profiles": ["team_agent", "team_robot"]}}}), encoding="utf-8")
    (hub / "projects" / "p" / "state.md").write_text(STATE, encoding="utf-8")
    data = tmp_path / "data"
    (data / "research_assets").mkdir(parents=True)
    (data / "research_assets" / "tasks.json").write_text(json.dumps(TASKS, ensure_ascii=False, indent=1), encoding="utf-8")
    if git:
        run = lambda *a: subprocess.run(["git", "-C", str(hub), *a], capture_output=True, text=True, check=True)
        run("init", "-q")
        run("config", "user.email", "t@example.invalid")
        run("config", "user.name", "t")
    return hub, data


class FakeRunner:
    def __init__(self, out: dict | Exception) -> None:
        self.out = out
        self.payloads: list[str] = []

    def propose(self, payload_json: str, timeout: int = 300) -> dict:
        self.payloads.append(payload_json)
        if isinstance(self.out, Exception):
            raise self.out
        return self.out


def _item(**kw) -> dict:
    base = {"want": 0, "profile_id": "team_robot", "title": "실행 중 실패 감지 모니터", "needs": "분포 밖 감지 구현과 평가 스크립트.",
            "queries": ["runtime monitor robot", "ood detection policy"], "hf": True, "why": "기존 과업은 표식 검출만 다룬다."}
    base.update(kw)
    return base


def test_parse_wants_reads_only_its_section():
    """절 판정을 지워 다른 절 글머리까지 읽거나 '낮게 볼 것'을 찾을 것에 섞으면 실패한다."""
    wants, avoid = hp.parse_wants(STATE)
    assert wants == ["실행 중 실패 감지(OOD runtime monitor)(구현)", "행동 트리 기반 실행 감독(입문)"]
    assert avoid == ["다중 에이전트 협업"]


def test_payload_carries_wants_but_not_other_state_sections(tmp_path):
    """모델 입력에 state.md 를 통째로 넣도록 바꾸면 실패한다(검색어로 내부 쟁점이 샐 자리)."""
    hub, data = _setup(tmp_path)
    runner = FakeRunner({"proposals": []})
    hp.propose(hub, data, runner, NOW)
    payload = json.loads(runner.payloads[0])
    assert payload["wants"][0].startswith("실행 중 실패 감지")
    assert "비밀스러운" not in runner.payloads[0]
    assert set(payload["profiles"]) == {"team_agent", "team_robot"}


def test_validate_assigns_ids_and_forces_normal_priority():
    """번호를 붙이지 않거나 우선순위를 보통 밖으로 두면 실패한다."""
    wants = ["a 자료", "b 자료"]
    acc, rej = hp.validate({"proposals": [_item(), _item(profile_id="team_agent", title="에이전트 쪽 감독 후보", queries=["skill monitor"])]},
                           wants, ["team_agent", "team_robot"], TASKS)
    assert rej == []
    assert [a["task_id"] for a in acc] == ["RB-13", "AG-08"]
    assert all(a["priority"] == "normal" for a in acc)


@pytest.mark.parametrize("bad, reason", [
    (_item(want=5), "찾고 싶은 자료 번호 없음"),
    (_item(profile_id="team_vision"), "과제 프로필 아님"),
    (_item(queries=["로봇 실패 감지"]), "검색어 모양(영문 낱말만)"),
    (_item(queries=["APRILTAG"]), "검색어 중복"),
    (_item(queries=["a b", "A  B"]), "검색어 중복"),
    (_item(title="표식 검출"), "같은 제목 과업 있음"),
    (_item(needs="짧음"), "글자 수·줄바꿈"),
    (_item(title="줄\n바꿈 제목"), "글자 수·줄바꿈"),
    (_item(queries=[]), "검색어 개수"),
])
def test_validate_rejects_with_reason(bad, reason):
    """해당 검사를 지우면 그 줄이 통과해 실패한다."""
    acc, rej = hp.validate({"proposals": [bad]}, ["a 자료"], ["team_agent", "team_robot"], TASKS)
    assert acc == []
    assert rej[0]["reason"] == reason


def test_validate_caps_count():
    """개수 상한을 지우면 네 번째가 붙어 실패한다."""
    items = [_item(title=f"후보 과업 {i}번", queries=[f"query{i}"]) for i in range(4)]
    acc, rej = hp.validate({"proposals": items}, ["a 자료"], ["team_robot"], TASKS)
    assert len(acc) == 3 and rej[-1]["reason"] == "개수 초과"


def test_propose_writes_and_commits_without_touching_tasks(tmp_path):
    """제안이 과업 목록을 직접 고치거나, 제안 파일을 커밋하지 않으면 실패한다."""
    hub, data = _setup(tmp_path)
    before = (data / "research_assets" / "tasks.json").read_bytes()
    res = hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    assert res["projects"]["p"] == "후보 1 · 버림 0"
    assert res["commit"] == "커밋함"
    doc = json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))
    assert doc["proposals"][0]["task_id"] == "RB-13"
    assert (hub / "proposals" / "2026-W50_p.md").is_file()
    assert (data / "research_assets" / "tasks.json").read_bytes() == before
    log = subprocess.run(["git", "-C", str(hub), "show", "--name-only", "--format=", "HEAD"], capture_output=True, text=True).stdout.split()
    assert sorted(log) == ["proposals/2026-W50_p.json", "proposals/2026-W50_p.md"]


def test_propose_once_a_week_and_only_when_state_changes(tmp_path):
    """주차 표지나 상태 해시 비교를 지우면 모델을 다시 불러 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": []}), NOW)
    again = FakeRunner({"proposals": []})
    assert hp.propose(hub, data, again, NOW + timedelta(days=1))["projects"]["p"] == "이번 주 제안 있음"
    assert hp.propose(hub, data, again, NOW + timedelta(days=7))["projects"]["p"] == "상태 그대로"
    assert again.payloads == []
    state = hub / "projects" / "p" / "state.md"
    state.write_text(STATE.replace("(입문)", "(입문)\n- 새로 찾을 자료(최신)"), encoding="utf-8")
    hp.propose(hub, data, again, NOW + timedelta(days=7))
    assert len(again.payloads) == 1


def test_model_failure_leaves_no_file(tmp_path):
    """실패해도 빈 제안을 남기면 그 주가 끝난 것으로 처리돼 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    res = hp.propose(hub, data, FakeRunner(hp.ProposalError("claude_timeout")), NOW)
    assert res["projects"]["p"].startswith("모델 실패")
    assert not (hub / "proposals").exists()


def test_broken_tasks_file_stops_proposals(tmp_path):
    """과업 목록이 깨졌는데도 제안하면 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    (data / "research_assets" / "tasks.json").write_text("{", encoding="utf-8")
    runner = FakeRunner({"proposals": [_item()]})
    assert hp.propose(hub, data, runner, NOW)["skipped"] == "과업 목록 없음·깨짐"
    assert runner.payloads == []


def test_apply_adds_only_chosen_with_backup(tmp_path):
    """고르지 않은 후보까지 넣거나, 원본을 안 남기거나, 같은 후보를 두 번 넣으면 실패한다."""
    hub, data = _setup(tmp_path)
    items = [_item(), _item(title="두 번째 후보 과업", queries=["second query"])]
    hp.propose(hub, data, FakeRunner({"proposals": items}), NOW)
    tasks = data / "research_assets" / "tasks.json"
    original = tasks.read_text(encoding="utf-8")
    out = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert out["added"] == ["RB-13"]
    assert (data / "research_assets" / out["backup"]).read_text(encoding="utf-8") == original
    rows = json.loads(tasks.read_text(encoding="utf-8"))["team_robot"]
    assert [r["task_id"] for r in rows] == ["RB-12", "RB-13"]
    assert rows[-1]["priority"] == "normal"
    assert json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))["applied"]["RB-13"]["as"] == "RB-13"
    assert "적용됨(RB-13)" in (hub / "proposals" / "2026-W50_p.md").read_text(encoding="utf-8")
    again = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert again["added"] == [] and again["skipped"][0].startswith("RB-13: 이미 적용")
    import research_assets_collect as rac
    assert any(t.task_id == "RB-13" for t in rac.load_tasks(data / "research_assets"))


def test_apply_renumbers_taken_id_and_skips_new_query_clash(tmp_path):
    """적용 직전 재검사를 지우면 번호가 겹치거나 검색어가 겹친 과업이 들어가 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    items = [_item(), _item(title="두 번째 후보 과업", queries=["second query"])]
    hp.propose(hub, data, FakeRunner({"proposals": items}), NOW)
    tasks = data / "research_assets" / "tasks.json"
    raw = json.loads(tasks.read_text(encoding="utf-8"))
    raw["team_robot"].append({"task_id": "RB-13", "title": "사람이 그사이 넣은 과업", "needs": "x", "queries": ["second query"]})
    tasks.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    out = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13", "RB-14"], NOW)
    assert out["added"] == ["RB-13→RB-15"]
    assert out["skipped"] == ["RB-14: 검색어 중복"]


@pytest.mark.parametrize("name", ["../2026-W50_p.json", "proposals/../2026-W50_p.json", "x/2026-W50_p.json", "proposals/2026-W50_p.md"])
def test_apply_refuses_other_paths(tmp_path, name):
    """인자 모양 검사를 지우고 이름만 떼어 쓰면 읽을 수 있는 제안 파일이 있어 적용돼 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    with pytest.raises(hp.ProposalError):
        hp.apply(hub, data, name, ["RB-13"], NOW)
    assert "RB-13" not in (data / "research_assets" / "tasks.json").read_text(encoding="utf-8")


def test_rendered_proposal_neutralises_model_markdown(tmp_path):
    """렌더에서 글자 무력화를 빼면 모델이 쓴 링크가 살아 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item(why="[여기](https://evil.example) 클릭")]}), NOW)
    text = (hub / "proposals" / "2026-W50_p.md").read_text(encoding="utf-8")
    assert "](https" not in text.replace("\\](", "")


def test_usage_report_counts(tmp_path):
    """종류별 · 프로필별 셈이나 못 읽은 줄 셈을 지우면 실패한다."""
    hub, _ = _setup(tmp_path, git=False)
    (hub / "briefings" / "team_robot").mkdir(parents=True)
    for i in range(4):
        (hub / "briefings" / "team_robot" / f"2026-12-0{i + 1}_060000_0000000{i}.md").write_text("x", encoding="utf-8")
    uses = [{"date": "2026-12-07", "paper_key": "2612.1", "briefing": "team_robot/2026-12-01_060000_00000000.md", "kind": "참고", "where": "§16"},
            {"date": "2026-12-07", "paper_key": "2612.2", "briefing": "team_robot/2026-12-01_060000_00000000.md", "kind": "적용", "where": "a|b"},
            {"date": "2026-12-07", "paper_key": "2612.3", "briefing": "team_robot/2026-12-02_060000_00000001.md", "kind": "참고"}]
    (hub / "projects" / "p" / "uses.jsonl").write_text("\n".join(json.dumps(u, ensure_ascii=False) for u in uses) + "\n{깨진 줄\n",
                                                        encoding="utf-8")
    text = hp.usage_report(hub)
    assert "- 기록 3건 — 참고 2 · 적용 1 · 기각 0 · 못 읽은 줄 1" in text
    assert "- 쓰인 브리핑 회차: team\\_robot 2/4" in text or "- 쓰인 브리핑 회차: team_robot 2/4" in text
    assert "a\\|b" in text


def test_report_commits_only_when_changed(tmp_path):
    """바뀌지 않았는데 새 커밋을 만들거나 바뀌었는데 안 하면 실패한다."""
    hub, _ = _setup(tmp_path)
    assert hp.write_report(hub)["commit"] == "커밋함"
    assert hp.write_report(hub)["commit"] == "커밋할 것 없음"


def test_headless_runner_isolation_flags(monkeypatch):
    """도구 끄기 · 설정 파일 안 읽기 · 세션 안 남기기 플래그를 빼면 실패한다."""
    seen: dict = {}

    def fake(argv, stdin_text, timeout, cwd):
        seen["argv"] = argv
        return 0, json.dumps({"structured_output": {"proposals": []}}), ""
    monkeypatch.setattr(hp, "_cli", fake)
    monkeypatch.setattr(hp.shutil, "which", lambda *a, **k: "/usr/bin/claude")
    assert hp.HeadlessRunner().propose("{}") == {"proposals": []}
    argv = seen["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--no-session-persistence" in argv and "--strict-mcp-config" in argv


def test_symlinked_folders_refused(tmp_path):
    """경로 조각마다 심링크를 보지 않으면 폴더 밖 제안 · 과제 상태 · 과업 목록을 읽고 써서 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    outside = tmp_path / "outside"
    (hub / "proposals").rename(outside)
    (hub / "proposals").symlink_to(outside)
    with pytest.raises(hp.ProposalError):
        hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert "RB-13" not in (data / "research_assets" / "tasks.json").read_text(encoding="utf-8")

    hub2, data2 = _setup(tmp_path / "b", git=False)
    real = tmp_path / "b" / "real_p"
    (hub2 / "projects" / "p").rename(real)
    (hub2 / "projects" / "p").symlink_to(real)
    runner = FakeRunner({"proposals": []})
    assert "심링크" in hp.propose(hub2, data2, runner, NOW)["projects"]["p"]
    assert runner.payloads == []

    hub3, data3 = _setup(tmp_path / "c", git=False)
    real_ra = tmp_path / "c" / "real_ra"
    (data3 / "research_assets").rename(real_ra)
    (data3 / "research_assets").symlink_to(real_ra)
    with pytest.raises(hp.ProposalError):
        hp.propose(hub3, data3, FakeRunner({"proposals": []}), NOW)


def test_private_names_rejected(tmp_path):
    """비공개 낱말 검사를 지우면 과제 저장소 이름 · 사람이 적은 비공개 낱말이 검색어로 통과해 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    (hub / "projects.json").write_text(json.dumps({"projects": {"p": {"profiles": ["team_robot"], "repo": "/x/robot-task-agent"}}}),
                                       encoding="utf-8")
    (hub / "private_terms.json").write_text(json.dumps(["secretbot"]), encoding="utf-8")
    raw = {"proposals": [_item(queries=["robot-task-agent planner"]), _item(title="다른 후보 과업", queries=["SecretBot arm"]),
                         _item(title="세 번째 후보 과업", queries=["clean query"])]}
    hp.propose(hub, data, FakeRunner(raw), NOW)
    doc = json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))
    assert [r["reason"] for r in doc["rejected"]] == ["비공개 이름", "비공개 이름"]
    assert [a["queries"] for a in doc["proposals"]] == [["clean query"]]


def test_apply_revalidates_tampered_proposal(tmp_path):
    """적용 때 제안 검사를 다시 하지 않으면 손으로 고친 한국어 검색어가 들어가고, 번호 중복 검사를 지우면 뒤 행이 앞 행을 덮어 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    path = hub / "proposals" / "2026-W50_p.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["proposals"][0]["queries"] = ["비공개 표기"]
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    out = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert out["added"] == [] and out["skipped"] == ["RB-13: 검색어 모양(영문 낱말만)"]
    doc["proposals"] = [dict(doc["proposals"][0], queries=["ok one"]), dict(doc["proposals"][0], queries=["ok two"])]
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(hp.ProposalError):
        hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)


def test_backups_never_overwrite(tmp_path):
    """백업 이름을 시각만으로 정하면 같은 초 두 번째 적용이 첫 백업을 덮어 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    items = [_item(), _item(title="두 번째 후보 과업", queries=["second query"])]
    hp.propose(hub, data, FakeRunner({"proposals": items}), NOW)
    first = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)["backup"]
    second = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-14"], NOW)["backup"]
    assert first != second
    assert "RB-13" not in (data / "research_assets" / first).read_text(encoding="utf-8")
    assert "RB-13" in (data / "research_assets" / second).read_text(encoding="utf-8")


def test_apply_recovers_mark_after_interrupted_apply(tmp_path):
    """같은 행이 목록에 있을 때 다시 붙이거나 그냥 건너뛰면(표시 복구 없이) 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    tasks = data / "research_assets" / "tasks.json"
    raw = json.loads(tasks.read_text(encoding="utf-8"))
    doc = json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))
    item = doc["proposals"][0]
    raw["team_robot"].append({"task_id": "RB-13", "title": item["title"], "needs": item["needs"], "queries": item["queries"], "priority": "high",
                              "hf": True})
    tasks.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    out = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert out["added"] == [] and out["recovered"] == ["RB-13→RB-13"] and out["backup"] == ""
    assert json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))["applied"]["RB-13"]["as"] == "RB-13"
    assert len(json.loads(tasks.read_text(encoding="utf-8"))["team_robot"]) == 2


def test_edited_task_queries_trigger_new_proposal(tmp_path):
    """해시를 과업 번호만으로 계산하면 같은 번호의 검색어 수정을 놓쳐 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": []}), NOW)
    tasks = data / "research_assets" / "tasks.json"
    raw = json.loads(tasks.read_text(encoding="utf-8"))
    raw["team_robot"][0]["queries"] = ["other marker"]
    tasks.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    runner = FakeRunner({"proposals": []})
    hp.propose(hub, data, runner, NOW + timedelta(days=7))
    assert len(runner.payloads) == 1


def test_malformed_model_output_leaves_no_file(tmp_path):
    """구조가 틀린 출력을 '형식' 거절로 기록하면 그 주가 끝난 것이 돼 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    res = hp.propose(hub, data, FakeRunner({}), NOW)
    assert res["projects"]["p"] == "모델 실패(형식)"
    assert not (hub / "proposals" / "2026-W50_p.json").exists()


def test_budget_defers_project(tmp_path):
    """남은 시간 검사를 지우면 시간이 없는데도 모델을 불러 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    runner = FakeRunner({"proposals": []})
    assert hp.propose(hub, data, runner, NOW, budget_s=10)["projects"]["p"] == "시간 부족(다음 실행)"
    assert runner.payloads == []


def test_commit_retried_after_git_failure(tmp_path):
    """새로 쓴 것이 있을 때만 커밋하면 지난 실행의 커밋 실패가 영영 남아 실패한다."""
    hub, data = _setup(tmp_path)
    hook = hub / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    assert hp.propose(hub, data, FakeRunner({"proposals": []}), NOW)["commit"].startswith("git commit 실패")
    hook.unlink()
    res = hp.propose(hub, data, FakeRunner({"proposals": []}), NOW + timedelta(days=1))
    assert res["projects"]["p"] == "이번 주 제안 있음" and res["commit"] == "커밋함"


def test_report_ignores_missing_and_symlinked_briefings(tmp_path):
    """분자에 폴더에 없는 회차를, 분모에 심링크 파일을 세면 실패한다."""
    hub, _ = _setup(tmp_path, git=False)
    d = hub / "briefings" / "team_robot"
    d.mkdir(parents=True)
    (d / "2026-12-01_060000_00000000.md").write_text("x", encoding="utf-8")
    (d / "2026-12-02_060000_00000001.md").symlink_to(d / "2026-12-01_060000_00000000.md")
    uses = [{"paper_key": "a", "kind": "참고", "briefing": "team_robot/2026-12-01_060000_00000000.md"},
            {"paper_key": "b", "kind": "참고", "briefing": "team_robot/2026-12-09_060000_00000009.md"},
            {"paper_key": "c", "kind": "참고", "briefing": "team_robot/2026-12-02_060000_00000001.md"}]
    (hub / "projects" / "p" / "uses.jsonl").write_text("\n".join(json.dumps(u) for u in uses), encoding="utf-8")
    text = hp.usage_report(hub)
    assert "team_robot 1/1" in text.replace("\\_", "_")
    assert "폴더에 없는 브리핑을 가리킨 기록 2건" in text


def test_plain_urls_defanged_in_render(tmp_path):
    """주소 무력화를 빼면 평문 주소가 자동 링크로 살아 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item(why="See https://example.org/ and www.example.org")]}), NOW)
    text = (hub / "proposals" / "2026-W50_p.md").read_text(encoding="utf-8")
    assert "https://" not in text and "www.example" not in text


@pytest.mark.parametrize("raw", [{"proposals": [None]}, {"proposals": [_item(want=True)]}, {"proposals": [{k: v for k, v in _item().items() if k != "why"}]},
                                 {"proposals": [_item(queries=[1])]}])
def test_malformed_items_are_model_failure(tmp_path, raw):
    """뼈대 검사를 지우면 고장 난 출력이 '버림'으로 기록돼 그 주가 끝나 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    assert hp.propose(hub, data, FakeRunner(raw), NOW)["projects"]["p"] == "모델 실패(형식)"
    assert not (hub / "proposals" / "2026-W50_p.json").exists()


def test_recovery_needs_exact_row(tmp_path):
    """복구를 제목 · 검색어만으로 맞추면 다른 과업(찾을 자료가 다름)을 적용됨으로 표시해 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    tasks = data / "research_assets" / "tasks.json"
    raw = json.loads(tasks.read_text(encoding="utf-8"))
    item = json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))["proposals"][0]
    raw["team_robot"].append({"task_id": "RB-44", "title": item["title"], "needs": "전혀 다른 찾을 자료 설명.", "queries": item["queries"], "hf": True})
    tasks.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    out = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert out["recovered"] == [] and out["added"] == [] and out["skipped"] == ["RB-13: 같은 제목 과업 있음"]


def test_apply_skips_profile_removed_from_project(tmp_path):
    """적용 때 과제의 지금 프로필을 복구보다 먼저 안 보면 빠진 프로필의 같은 행을 '복구'로 표시해 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    item = json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))["proposals"][0]
    tasks = data / "research_assets" / "tasks.json"
    raw = json.loads(tasks.read_text(encoding="utf-8"))
    raw["team_robot"].append({"task_id": "RB-13", "title": item["title"], "needs": item["needs"], "queries": item["queries"], "hf": True})
    tasks.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    (hub / "projects.json").write_text(json.dumps({"projects": {"p": {"profiles": ["team_agent"]}}}), encoding="utf-8")
    out = hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert out["added"] == [] and out["recovered"] == [] and out["skipped"] == ["RB-13: 과제 프로필 아님"]


def test_broken_unchosen_candidate_stops_before_tasks_change(tmp_path):
    """문서 전체 검사를 지우면 고르지 않은 후보가 깨진 문서로 과업 목록부터 바꾸고 판 그리기에서 멈춰 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item(), _item(title="두 번째 후보 과업", queries=["second query"])]}), NOW)
    path = hub / "proposals" / "2026-W50_p.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    del doc["proposals"][1]["why"]
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    before = (data / "research_assets" / "tasks.json").read_bytes()
    with pytest.raises(hp.ProposalError):
        hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    assert (data / "research_assets" / "tasks.json").read_bytes() == before


def test_doc_must_match_file_name(tmp_path):
    """주차 · 과제와 파일 이름 대조를 지우면 다른 과제 문서를 이 이름으로 적용해 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    (hub / "proposals" / "2026-W50_p.json").rename(hub / "proposals" / "2026-W51_p.json")
    with pytest.raises(hp.ProposalError):
        hp.apply(hub, data, "proposals/2026-W51_p.json", ["RB-13"], NOW)


def test_broken_private_terms_stop(tmp_path):
    """깨진 비공개 낱말 목록을 빈 목록으로 보면 필터가 꺼진 채 제안 · 적용해 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    (hub / "private_terms.json").write_text("[깨짐", encoding="utf-8")
    with pytest.raises(hp.ProposalError):
        hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    with pytest.raises(hp.ProposalError):
        hp.propose(hub, data, FakeRunner({"proposals": []}), NOW + timedelta(days=7))
    assert "## p" in hp.usage_report(hub)      # 집계는 과제 이름만 쓰므로 멈추지 않는다


class SideEffectRunner(FakeRunner):
    def __init__(self, out, effect):
        super().__init__(out)
        self.effect = effect

    def propose(self, payload_json, timeout=300):
        self.effect()
        return super().propose(payload_json, timeout)


def test_input_changed_during_model_call_defers(tmp_path):
    """잠금 안 입력 재확인을 지우면 옛 입력의 후보로 그 주를 닫아 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    state = hub / "projects" / "p" / "state.md"
    runner = SideEffectRunner({"proposals": [_item()]}, lambda: state.write_text(STATE.replace("(입문)", "(입문)\n- 새 자료(최신)"), encoding="utf-8"))
    assert hp.propose(hub, data, runner, NOW)["projects"]["p"] == "입력이 바뀜(다음 실행)"
    assert not (hub / "proposals" / "2026-W50_p.json").exists()


def test_private_terms_added_during_call_are_applied(tmp_path):
    """잠금 안에서 지금 비공개 낱말로 다시 검사하지 않으면 호출 중 추가된 낱말이 빠져 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    runner = SideEffectRunner({"proposals": [_item(queries=["secretbot arm"])]},
                              lambda: (hub / "private_terms.json").write_text(json.dumps(["secretbot"]), encoding="utf-8"))
    hp.propose(hub, data, runner, NOW)
    doc = json.loads((hub / "proposals" / "2026-W50_p.json").read_text(encoding="utf-8"))
    assert doc["proposals"] == [] and doc["rejected"][0]["reason"] == "비공개 이름"


def test_failed_project_does_not_starve_others(tmp_path, monkeypatch):
    """마지막 호출 시각으로 순서를 정하지 않으면 매번 실패하는 과제가 먼저 돌아 뒤 과제가 영영 못 돌아 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    (hub / "projects" / "q").mkdir()
    (hub / "projects" / "q" / "state.md").write_text(STATE, encoding="utf-8")
    (hub / "projects.json").write_text(json.dumps({"projects": {"p": {"profiles": ["team_robot"]}, "q": {"profiles": ["team_robot"]}}}),
                                       encoding="utf-8")
    clock = [0.0]
    monkeypatch.setattr(hp.time, "monotonic", lambda: clock[0])
    calls: list[str] = []

    class Slow:
        def propose(self, payload_json, timeout=300):
            calls.append(json.loads(payload_json)["project"])
            clock[0] += 250
            raise hp.ProposalError("claude_timeout")
    for day in range(2):
        clock[0] = 0.0
        hp.propose(hub, data, Slow(), NOW + timedelta(days=day), budget_s=300)
    assert calls == ["p", "q"]


def test_main_run_continues_after_report_failure(tmp_path, monkeypatch):
    """집계 오류를 제안 단계까지 퍼뜨리면 제안 호출이 0회가 돼 실패한다."""
    import storage
    hub, data = _setup(tmp_path, git=False)
    outside = tmp_path / "rep"
    outside.mkdir()
    (hub / "reports").symlink_to(outside)
    runner = FakeRunner({"proposals": []})
    monkeypatch.setattr(hp.rh, "hub_dir", lambda: hub)
    monkeypatch.setattr(storage, "DATA_DIR", data)
    monkeypatch.setattr(hp, "HeadlessRunner", lambda: runner)
    assert hp.main(["run"]) == 1
    assert len(runner.payloads) == 1


def test_symlinked_history_ignored(tmp_path):
    """이력 파일의 심링크를 따라가면 남의 해시로 '상태 그대로'가 돼 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": []}), NOW)
    real = tmp_path / "old.json"
    (hub / "proposals" / "2026-W50_p.json").rename(real)
    (hub / "proposals" / "2026-W50_p.json").symlink_to(real)
    runner = FakeRunner({"proposals": []})
    hp.propose(hub, data, runner, NOW + timedelta(days=7))
    assert len(runner.payloads) == 1


def test_tasks_changed_between_read_and_write_not_overwritten(tmp_path, monkeypatch):
    """교체 직전 대조를 지우면 그사이 사람이 저장한 목록을 옛 판으로 덮어 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item()]}), NOW)
    tasks = data / "research_assets" / "tasks.json"
    real_backup = hp._backup

    def backup_then_edit(path, snapshot, now):
        out = real_backup(path, snapshot, now)
        tasks.write_text(tasks.read_text(encoding="utf-8").replace("표식 검출", "사람이 고친 제목"), encoding="utf-8")
        return out
    monkeypatch.setattr(hp, "_backup", backup_then_edit)
    with pytest.raises(hp.ProposalError):
        hp.apply(hub, data, "proposals/2026-W50_p.json", ["RB-13"], NOW)
    text = tasks.read_text(encoding="utf-8")
    assert "사람이 고친 제목" in text and "RB-13" not in text


def test_bare_domains_defanged(tmp_path):
    """도메인 점 무력화를 빼면 화면이 `example.org` 를 링크로 만들어 실패한다."""
    hub, data = _setup(tmp_path, git=False)
    hp.propose(hub, data, FakeRunner({"proposals": [_item(why="참고 example.org 와 //cdn.example.net/x")]}), NOW)
    text = (hub / "proposals" / "2026-W50_p.md").read_text(encoding="utf-8")
    assert re.search(r"[A-Za-z0-9]\.[A-Za-z]{2,}\b", text.split("## 버린 후보")[0].split("- 기존 과업과 다른 점:")[1]) is None


# ── 보낸 참고 자료 내보내기 · 저장소 사용 기록(2026-12-07) ─────────────────────

def _asset(item_id: str, profile: str, task: str, name: str = "도구") -> dict:
    return {"item_id": item_id, "profile_id": profile, "task_id": task, "topic": "주제", "name": name, "what": "무엇을 하는 저장소.",
            "helps": "어디에 도움.", "status": "ready", "source": "collector", "added_at": "2026-12-01T00:00:00+00:00",
            "checked_at": "2026-12-01", "review": {"reviewed_at": "2026-12-01T01:00:00+00:00"}, "facts": [], "refs": [{"label": "코드", "note": "", "url": f"https://github.com/{item_id[3:]}"}]}


def _assets_setup(tmp_path: Path) -> tuple[Path, Path]:
    hub, data = _setup(tmp_path)
    ra = data / "research_assets"
    items = [_asset("gh:a/sent-robot", "team_robot", "RB-12", "이름 [x](javascript:alert)"),
             _asset("gh:a/sent-agent", "team_agent", "AG-07"),
             _asset("gh:a/never-sent", "team_robot", "RB-12"),
             _asset("hf-dataset:org/set", "team_robot", "RB-12")]
    (ra / "items.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
    sent = [{"profile_id": "team_robot", "item_id": "gh:a/sent-robot", "audience": "all", "day": "2026-12-01"},
            {"profile_id": "team_robot", "item_id": "gh:a/sent-robot", "audience": "all", "day": "2026-12-03"},
            {"profile_id": "team_agent", "item_id": "gh:a/sent-agent", "audience": "all", "day": "2026-12-02"},
            {"profile_id": "team_robot", "item_id": "hf-dataset:org/set", "audience": "all", "day": "2026-12-04"},
            {"profile_id": "team_agent", "item_id": "../../x", "audience": "all", "day": "2026-12-02"}]
    sent = [{**r, "sent_at": r["day"] + "T03:00:00+00:00"} for r in sent]       # 실제 장부의 모든 줄에 있는 발송 시각
    (ra / "sent.jsonl").write_bytes(("\n".join(json.dumps(r) for r in sent) + "\n{깨진 줄\n").encode("utf-8") + b"\xff\xfe\n")
    return hub, data


def test_assets_export_only_sent_items_grouped_by_task(tmp_path):
    """장부 대신 자료 목록 전체를 싣거나(안 보낸 자료가 나감), 과업으로 묶지 않거나, 처음 보낸 날을 늦은 날로 잡거나,
    이름을 평문으로 바꾸지 않으면 실패한다."""
    hub, data = _assets_setup(tmp_path)
    assert hp.write_assets(hub, data) == ["team_agent", "team_robot"]
    robot = (hub / "assets" / "team_robot.md").read_text(encoding="utf-8")
    assert "### gh:a/sent-robot" in robot and "never-sent" not in robot and "sent-agent" not in robot
    assert "### hf-dataset:org/set" in robot                # 수집기가 쓰는 HF 데이터셋 id 모양
    assert "## RB\\-12 · 표식 검출" in robot or "## RB-12 · 표식 검출" in robot
    assert "처음 보낸 날: 2026\\-12\\-01" in robot or "처음 보낸 날: 2026-12-01" in robot
    assert "[x](javascript" not in robot and "\\[x\\]" in robot
    assert "../../x" not in (hub / "assets" / "team_agent.md").read_text(encoding="utf-8")
    assert hp.write_assets(hub, data) == []                  # 바뀐 것이 없으면 다시 안 쓴다


def test_report_counts_asset_uses_by_ledger_task(tmp_path):
    """저장소 기록을 논문 셈에 섞거나, 과업 칸을 기록의 task(잘못 적은 번호)로 세거나, 모양이 틀린 asset 을 받으면 실패한다."""
    hub, data = _assets_setup(tmp_path)
    uses = [{"date": "2026-12-08", "asset": "gh:a/sent-robot", "task": "RB-99", "kind": "적용", "where": "§17"},
            {"date": "2026-12-08", "paper_key": "2612.1", "kind": "참고"},
            {"date": "2026-12-08", "asset": "../../etc/passwd", "kind": "참고"}]
    (hub / "projects" / "p" / "uses.jsonl").write_text("\n".join(json.dumps(u) for u in uses) + "\n", encoding="utf-8")
    text = hp.usage_report(hub, data)
    assert "- 기록 1건 — 참고 1 · 적용 0 · 기각 0 · 못 읽은 줄 1" in text
    assert "- 참고 자료 저장소 기록 1건 — 참고 0 · 적용 1 · 기각 0" in text
    row = next(line for line in text.splitlines() if "| 표식 검출 |" in line)
    assert row.endswith("| 2 | 1 |")
    agent = next(line for line in text.splitlines() if "| 실행 감독 |" in line)
    assert agent.endswith("| 1 | 0 |")


def test_report_commits_assets_with_report(tmp_path):
    """assets/ 를 커밋 대상 모양에서 빼면 첫 실행 뒤에도 미커밋으로 남아 실패한다."""
    hub, data = _assets_setup(tmp_path)
    assert hp.write_report(hub, data)["commit"] == "커밋함"
    left = subprocess.run(["git", "-C", str(hub), "status", "--porcelain", "--untracked-files=all", "--", "assets", "reports"],
                          capture_output=True, text=True).stdout
    assert left == ""
    assert hp.write_report(hub, data)["commit"] == "커밋할 것 없음"


def test_symlinked_sent_ledger_ignored(tmp_path):
    """장부 심링크를 따라가면 폴더 밖 파일의 자료가 실려 실패한다."""
    hub, data = _assets_setup(tmp_path)
    real = tmp_path / "other.jsonl"
    (data / "research_assets" / "sent.jsonl").rename(real)
    (data / "research_assets" / "sent.jsonl").symlink_to(real)
    assert hp.sent_assets(data) == {}
