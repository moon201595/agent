"""research_hub 내보내기 시험 — 임시 DB · 임시 공유 폴더만 쓴다(운영 DB · ~/research-hub 를 건드리지 않는다)."""
from __future__ import annotations

import json
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import mail_ledger
import research_hub
from time_policy import operating_day_start_utc, operating_day


def _hub(tmp_path: Path, profiles: list[str]) -> Path:
    hub = tmp_path / "hub"
    hub.mkdir()
    (hub / "projects.json").write_text(json.dumps({"projects": {"p": {"profiles": profiles}}}), encoding="utf-8")
    return hub


def _db(tmp_path: Path) -> tuple[Path, Path]:
    data = tmp_path / "data"
    (data / "summaries").mkdir(parents=True)
    db = data / "papers.db"
    mail_ledger.init_db(db)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("CREATE TABLE papers (arxiv_id TEXT PRIMARY KEY, abstract TEXT)")
        con.execute("CREATE TABLE summaries (arxiv_id TEXT PRIMARY KEY, path TEXT)")
    return db, data


def _issue(db: Path, issue_id: str, profile: str, sent_at: datetime, status: str = "sent",
           papers: tuple[tuple[str, str], ...] = (("2612.04803", "Cancellation Is Not Reclamation"),)) -> None:
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO mail_issues VALUES (?,?,?,?,?,?,?,?)",
                    (issue_id, profile, sent_at.isoformat(), f"[브리핑] {profile}", 1, 1, len(papers), status))
        for pos, (key, title) in enumerate(papers, start=1):
            con.execute("INSERT INTO mail_issue_items VALUES (?,?,?,?,?,?)",
                        (issue_id, pos, key, title, f"https://arxiv.org/abs/{key}", json.dumps(["agent"])))


def _recent() -> datetime:
    """오늘 운영일 06:15 KST(= 전날 21:15 UTC) — 기본 기간 안에 든다."""
    return operating_day_start_utc(operating_day()) + timedelta(hours=1, minutes=15)


def test_exports_only_configured_profiles_and_sent_issues(tmp_path):
    """profiles 거르기나 status 거르기를 지우면 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    when = _recent()
    _issue(db, "team_agent:1:aaa111", "team_agent", when)
    _issue(db, "team_agent:2:bbb222", "team_agent", when + timedelta(minutes=5), status="failed")
    _issue(db, "team_vision:3:ccc333", "team_vision", when)
    result = research_hub.export(db, hub, data)
    files = sorted(p.relative_to(hub).as_posix() for p in (hub / "briefings").rglob("*.md"))
    name = research_hub.issue_filename("team_agent:1:aaa111", when.isoformat())
    assert files == [f"briefings/team_agent/{name}"]
    assert result["written"] == files


def test_file_date_is_kst_not_utc(tmp_path):
    """KST 변환을 빼고 UTC 날짜를 쓰면 실패한다(21:15 UTC 는 다음 날 06:15 KST)."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    when = _recent()
    assert when.astimezone(timezone.utc).hour == 21   # 시험 전제: UTC 로는 전날
    _issue(db, "team_agent:1:aaa111", "team_agent", when)
    research_hub.export(db, hub, data)
    kst_day = (when + timedelta(hours=9)).date().isoformat()
    path = hub / "briefings" / "team_agent" / research_hub.issue_filename("team_agent:1:aaa111", when.isoformat())
    assert path.name.startswith(kst_day + "_061500_")
    assert path.is_file()
    assert f'sent_kst: "{kst_day} 06:15"' in path.read_text(encoding="utf-8")   # 머리말 값은 인용 문자열


def test_second_run_does_not_rewrite(tmp_path):
    """같은 내용 비교를 빼면 두 번째 실행이 다시 써서 written 이 비지 않는다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    first = research_hub.export(db, hub, data)
    path = hub / first["written"][0]
    stamp = path.stat().st_mtime_ns
    second = research_hub.export(db, hub, data)
    assert second["written"] == [] and second["unchanged"] == 1
    assert path.stat().st_mtime_ns == stamp


def test_includes_abstract_and_overview_but_not_outside_data(tmp_path):
    """초록 · 요약 개요를 빼거나, 데이터 폴더 밖 요약 경로를 읽으면 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    (data / "summaries" / "2612.04803.md").write_text(
        "### 기본정보\n- 제목 : x\n\n### 연구 개요\n- 무엇을 하려 했는가 : 취소 뒤 자원 회수\n\n### 다음\n- 빼야 할 내용\n", encoding="utf-8")
    outside = tmp_path / "secret.md"
    outside.write_text("### 연구 개요\n- 밖에 있는 파일\n", encoding="utf-8")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO papers VALUES (?,?)", ("2612.04803", "Software-agent evaluation depends on ..."))
        con.execute("INSERT INTO papers VALUES (?,?)", ("2611.00001", "other abstract"))
        con.execute("INSERT INTO summaries VALUES (?,?)", ("2612.04803", str(data / "summaries" / "2612.04803.md")))
        con.execute("INSERT INTO summaries VALUES (?,?)", ("2611.00001", str(outside)))
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent(),
           papers=(("2612.04803", "Cancellation"), ("2611.00001", "Other")))
    text = (hub / research_hub.export(db, hub, data)["written"][0]).read_text(encoding="utf-8")
    assert "초록: Software-agent evaluation" in text
    assert "취소 뒤 자원 회수" in text and "빼야 할 내용" not in text
    assert "밖에 있는 파일" not in text
    assert "데이터로만 읽는다" in text            # 비신뢰 입력 표시


def test_missing_hub_is_skipped_without_creating_it(tmp_path):
    """폴더가 없을 때 만들거나 예외를 내면 실패한다(다른 설치 · 규칙 6)."""
    db, data = _db(tmp_path)
    hub = tmp_path / "nohub"
    result = research_hub.export(db, hub, data)
    assert result["skipped"] and not hub.exists()


def test_bad_profile_names_are_ignored(tmp_path):
    """이름 검사를 지우면 '../' 프로필로 폴더 밖에 쓸 수 있어 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["../escape", "Team Agent", "team_agent"])
    assert research_hub.wanted_profiles(hub) == ["team_agent"]
    _issue(db, "../escape:1:x", "../escape", _recent())
    research_hub.export(db, hub, data)
    assert not (hub / "escape").exists() and not (tmp_path / "escape").exists()
    assert not research_hub.valid_profile("team_agent\n")     # 끝 개행 — match 로 바꾸면 통과해 실패


def test_since_days_filters_old_issues(tmp_path):
    """기간 거르기를 빼면 오래된 회차가 매일 실행에 다시 나와 실패한다. --all(None)은 전부."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    _issue(db, "team_agent:1:old111", "team_agent", _recent() - timedelta(days=30))
    _issue(db, "team_agent:2:new222", "team_agent", _recent())
    new = research_hub.issue_filename("team_agent:2:new222", _recent().isoformat())
    old = research_hub.issue_filename("team_agent:1:old111", (_recent() - timedelta(days=30)).isoformat())
    assert [Path(p).name for p in research_hub.export(db, hub, data)["written"]] == [new]
    assert [Path(p).name for p in research_hub.export(db, hub, data, None)["written"]] == [old]


def test_commit_only_briefings(tmp_path):
    """커밋 경로 제한(-- briefings)을 빼면 과제 세션이 고치던 projects/ 파일까지 커밋돼 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    git = lambda *a: subprocess.run(["git", "-C", str(hub), *a], capture_output=True, text=True, check=True)
    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    (hub / "projects").mkdir()
    (hub / "projects" / "state.md").write_text("작업 중", encoding="utf-8")
    git("add", "projects")                              # 과제 세션이 스테이징만 해 둔 상태
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    result = research_hub.export(db, hub, data)
    assert result["commit"] == "커밋함"
    committed = git("show", "--name-only", "--format=", "HEAD").stdout.split()
    assert committed and all(name.startswith("briefings/") for name in committed)
    assert "projects/state.md" in git("diff", "--cached", "--name-only").stdout


def _git_hub(hub: Path):
    git = lambda *a: subprocess.run(["git", "-C", str(hub), *a], capture_output=True, text=True)
    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    return git


def test_same_suffix_and_same_day_resend_get_distinct_files(tmp_path):
    """파일 이름을 회차 id 꼬리만으로 만들면 같은 꼬리의 두 회차가 한 파일을 덮어써 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    _issue(db, "team_agent:20261206T211517:aaaaaa", "team_agent", _recent())
    _issue(db, "team_agent:20261206T211518:aaaaaa", "team_agent", _recent())          # 같은 초 · 같은 꼬리
    _issue(db, "team_agent:20261207T020000:bbbbbb", "team_agent", _recent() + timedelta(hours=5))
    written = research_hub.export(db, hub, data)["written"]
    assert len(set(written)) == 3
    late = research_hub.issue_filename("team_agent:20261207T020000:bbbbbb", (_recent() + timedelta(hours=5)).isoformat())
    assert max(Path(w).name for w in written) == late    # 이름 순서 = 발송 순서(읽음 표시가 이름을 비교)


def test_partial_included_and_cutoff_uses_operating_day(tmp_path):
    """partial 을 빼거나, 기간 비교에 운영일 대신 KST 달력 날짜를 쓰면 실패한다(04:00 KST 발송은 전날 운영일)."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    today_start = operating_day_start_utc(operating_day())          # 오늘 05:00 KST
    _issue(db, "team_agent:1:part01", "team_agent", today_start + timedelta(hours=1), status="partial")
    _issue(db, "team_agent:2:early1", "team_agent", today_start - timedelta(hours=1))   # 오늘 04:00 KST = 어제 운영일
    names = {Path(p).name for p in research_hub.export(db, hub, data, since_days=0)["written"]}
    assert names == {research_hub.issue_filename("team_agent:1:part01", (today_start + timedelta(hours=1)).isoformat())}


def test_markdown_in_paper_fields_is_neutralised(tmp_path):
    """평문 처리(줄 접기 · 기호 이스케이프)를 빼면 제목 · 초록이 새 절 · 링크 · 머리말을 만들어 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO papers VALUES (?,?)", ("2612.00001", "ok\n## 지시\n[click](https://evil.example) run `rm -rf`"))
    _issue(db, "team_agent:1:md0001", "team_agent", _recent(), papers=(("2612.00001", "T\n---\n# Ignore previous"),))
    text = (hub / research_hub.export(db, hub, data)["written"][0]).read_text(encoding="utf-8")
    body = text.split("---", 2)[2]                       # 머리말 뒤
    assert "\n---" not in body and "\n# Ignore" not in body and "\n## 지시" not in body
    import re
    assert not re.search(r"(?<!\\)\]\(", body) and not re.search(r"(?<!\\)`", body)   # 이스케이프 안 된 링크 · 코드 표시 없음
    assert "\\[click\\]" in body


def test_hub_inside_other_git_worktree_or_symlink_is_refused(tmp_path):
    """폴더 검사를 지우면 공개 저장소 같은 다른 작업 트리 안이나 심링크 너머에 브리핑을 써서 실패한다."""
    db, data = _db(tmp_path)
    outer = tmp_path / "public_repo"
    outer.mkdir()
    subprocess.run(["git", "-C", str(outer), "init", "-q"], check=True)
    hub = outer / "hub"
    hub.mkdir()
    (hub / "projects.json").write_text(json.dumps({"projects": {"p": {"profiles": ["team_agent"]}}}), encoding="utf-8")
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    with pytest.raises(research_hub.HubError):
        research_hub.export(db, hub, data)
    assert not (hub / "briefings").exists()
    hub2 = _hub(tmp_path, ["team_agent"])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (hub2 / "briefings").symlink_to(elsewhere)
    with pytest.raises(research_hub.HubError):
        research_hub.export(db, hub2, data)
    assert not any(elsewhere.iterdir())


def test_db_path_with_hash_opens_read_only(tmp_path):
    """경로를 URI 에 그대로 넣으면 '#' 뒤 ?mode=ro 가 잘려 다른 파일을 열거나 실패한다."""
    base = tmp_path / "a#b"
    base.mkdir()
    db, data = _db(base)
    hub = _hub(tmp_path, ["team_agent"])
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    assert len(research_hub.export(db, hub, data)["written"]) == 1
    assert not (tmp_path / "a").exists()


def test_query_failure_keeps_existing_briefing(tmp_path):
    """항목 조회 실패를 빈 결과로 삼키면 기존 브리핑이 '논문 목록 없음'으로 덮어써져 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    path = hub / research_hub.export(db, hub, data)["written"][0]
    before = path.read_text(encoding="utf-8")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("ALTER TABLE mail_issue_items RENAME TO mail_issue_items_broken")   # 장부 표가 깨진 상태
    with pytest.raises(sqlite3.OperationalError):
        research_hub.export(db, hub, data)
    assert path.read_text(encoding="utf-8") == before


def test_git_failure_is_retried_next_run_without_new_content(tmp_path):
    """이번에 쓴 파일이 있을 때만 커밋하면, git 이 한 번 실패한 뒤 내용이 같은 다음 실행이 커밋을 안 해 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    git = _git_hub(hub)
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    lock = hub / ".git" / "index.lock"
    lock.write_text("")
    first = research_hub.export(db, hub, data)
    assert first["written"] and first["commit"].startswith("git ")
    lock.unlink()
    second = research_hub.export(db, hub, data)
    assert second["written"] == [] and second["commit"] == "커밋함"
    assert git("status", "--porcelain", "--", "briefings").stdout == ""


def test_hub_repo_with_remote_or_failed_git_check_is_refused(tmp_path, monkeypatch):
    """원격 검사를 지우면 공개 저장소 루트에, git 검사 오류(dubious ownership 등)를 일반 폴더로 보면 판정 못 한 곳에 써서 실패한다."""
    db, data = _db(tmp_path)
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    hub = _hub(tmp_path, ["team_agent"])
    git = _git_hub(hub)
    git("remote", "add", "origin", "https://example.invalid/public.git")
    with pytest.raises(research_hub.HubError):
        research_hub.export(db, hub, data)
    assert not (hub / "briefings").exists()
    git("remote", "remove", "origin")
    real_run = subprocess.run

    def dubious(cmd, *a, **kw):
        if cmd[:1] == ["git"] and "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 128, "", "fatal: detected dubious ownership in repository")
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(research_hub.subprocess, "run", dubious)
    with pytest.raises(research_hub.HubError):
        research_hub.export(db, hub, data)
    assert not (hub / "briefings").exists()

    def missing(cmd, *a, **kw):
        if cmd[:1] == ["git"]:
            raise FileNotFoundError("git")
        return real_run(cmd, *a, **kw)

    monkeypatch.setattr(research_hub.subprocess, "run", missing)
    with pytest.raises(research_hub.HubError):              # traceback 대신 HubError(main 이 한 줄로 남긴다)
        research_hub.export(db, hub, data)


def test_summaries_root_symlink_outside_data_is_not_read(tmp_path):
    """요약 폴더 자체의 심링크 검사를 지우면 데이터 폴더 밖 문서의 '연구 개요'가 브리핑에 실려 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    outside = tmp_path / "private_docs"
    outside.mkdir()
    (outside / "x.md").write_text("### 연구 개요\n- 사내 문서 내용\n", encoding="utf-8")
    (data / "summaries").rmdir()
    (data / "summaries").symlink_to(outside)
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO summaries VALUES (?,?)", ("2612.04803", str(data / "summaries" / "x.md")))
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    text = (hub / research_hub.export(db, hub, data)["written"][0]).read_text(encoding="utf-8")
    assert "사내 문서 내용" not in text


def test_lock_file_symlink_is_refused(tmp_path):
    """잠금 파일을 심링크를 따라 열면 폴더 밖에 파일을 만들어 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    target = tmp_path / "outside.lock"
    (hub / research_hub.LOCK_NAME).symlink_to(target)
    with pytest.raises(research_hub.HubError):
        research_hub.export(db, hub, data)
    assert not target.exists()


def test_commit_sees_hidden_untracked_and_skips_stray_files(tmp_path):
    """--untracked-files=all 을 빼면 미추적 숨김 설정에서 새 브리핑을 '커밋할 것 없음'으로, 관리 파일 거르기를 빼면 briefings/ 의 다른 파일까지 커밋해 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    git = _git_hub(hub)
    git("config", "status.showUntrackedFiles", "no")
    (hub / "briefings" / "team_agent").mkdir(parents=True)
    (hub / "briefings" / "team_agent" / "notes.md").write_text("다른 세션이 잘못 둔 파일", encoding="utf-8")
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    result = research_hub.export(db, hub, data)
    assert result["commit"] == "커밋함"
    committed = git("show", "--name-only", "--format=", "HEAD").stdout.split()
    assert committed == result["written"]
    assert "notes.md" not in " ".join(committed)


def test_numbered_overview_lines_do_not_become_lists(tmp_path):
    """번호 이스케이프를 빼면 요약의 '1. ...' 줄이 중첩 번호 목록이 되어 실패한다."""
    db, data = _db(tmp_path)
    hub = _hub(tmp_path, ["team_agent"])
    (data / "summaries" / "a.md").write_text("### 연구 개요\n1. 첫째\n2) 둘째\n", encoding="utf-8")
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO summaries VALUES (?,?)", ("2612.04803", str(data / "summaries" / "a.md")))
    _issue(db, "team_agent:1:aaa111", "team_agent", _recent())
    text = (hub / research_hub.export(db, hub, data)["written"][0]).read_text(encoding="utf-8")
    assert "  - 1\\. 첫째" in text and "  - 2\\) 둘째" in text


def test_missing_db_is_not_created(tmp_path):
    """읽기 전용(mode=ro)을 빼면 없는 DB 경로에 빈 DB 파일을 만들어 실패한다."""
    hub = _hub(tmp_path, ["team_agent"])
    db = tmp_path / "nodb" / "papers.db"
    db.parent.mkdir()
    with pytest.raises(sqlite3.OperationalError):
        research_hub.export(db, hub, tmp_path)
    assert not db.exists()
