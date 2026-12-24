"""⑨ 기술 용어 표기 고정(ko_terms) — 2026-11-18 사용자: memory 를 '기억'으로, grasp·gripper 를 '잡기'·'집게'로 옮긴다."""
from __future__ import annotations

import ast
import asyncio
import json
import smtplib
import sqlite3
from contextlib import closing
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest

import ko_terms

# 사용자가 정한 표기(2026-11-18) — TERMS 에서 지워도 이 표가 남아 실패한다(Codex 검토: TERMS 만 돌면 삭제를 못 잡는다).
PINNED = {"memory": "메모리", "context": "컨텍스트", "world model": "월드 모델", "foundation model": "파운데이션 모델",
          "prompt": "프롬프트", "fine-tuning": "파인튜닝", "grasp / grasping": "파지", "gripper": "그리퍼",
          # 2026-12-23 사용자: 용어를 번역하지 말 것(벌점·학생 심사 모델·정책)
          "policy": "policy", "penalty": "패널티", "student (model)": "student", "teacher (model)": "teacher", "judge (model)": "judge",
          "reward hacking": "reward hacking", "ablation": "ablation", "action expert": "action expert", "sparse reward": "sparse reward",
          "end-effector": "end-effector", "distillation": "distillation", "freeze / frozen": "freeze", "latent": "latent",
          "perturbation": "perturbation", "query": "쿼리"}


@pytest.mark.parametrize("src,want", [
    # 조사까지 맞춘다 — 받침 있는 '기억' 뒤 조사를 받침 없는 '메모리' 꼴로
    ("기억 시스템", "메모리 시스템"), ("기억을 줄여도", "메모리를 줄여도"), ("기억이 어디서", "메모리가 어디서"),
    ("기억과 판단", "메모리와 판단"), ("기억으로 남긴다", "메모리로 남긴다"), ("기억이다.", "메모리다."), ("기억은", "메모리는"),
    ("기억이었다", "메모리였다"), ("기억이라는", "메모리라는"), ("기억에서도", "메모리에서도"), ("장기 기억", "장기 메모리"),
    ("기억입니다. 기억인가? 기억인 경우. 기억임을 확인했다. 기억일 때.", "메모리입니다. 메모리인가? 메모리인 경우. 메모리임을 확인했다. 메모리일 때."),
    ("기억이지만 맥락이므로", "메모리지만 컨텍스트므로"), ("운전 맥락을", "운전 컨텍스트를"), ("맥락이", "컨텍스트가"),
    ("세계 모델은", "월드 모델은"), ("세계모델로", "월드 모델로"),
    ("행동 모델을 미세 조정하여", "행동 모델을 파인튜닝하여"), ("LLM 을 미세조정(fine-tuning)으로", "LLM 을 파인튜닝(fine-tuning)으로"),
    ("LLM 에 주는 지시문과 도구 호출", "LLM 에 주는 프롬프트와 도구 호출"),
    ("물체 잡기·밀기", "물체 파지·밀기"), ("뻗기·잡기·놓기", "뻗기·파지·놓기"), ("로봇의 잡기 위치나", "로봇의 파지 위치나"),
    ("휴대용 집게로 시연을", "휴대용 그리퍼로 시연을"), ("로봇 집게·손", "로봇 그리퍼·손"),
    # 2026-12-23: 번역하지 않는 용어 — 조사는 바뀐 말에 맞춘다
    ("벌점은 오탐에 무너진다", "패널티는 오탐에 무너진다"), ("소형 학생 심사 모델로 바꿔", "소형 student judge로 바꿔"),
    ("교사 모델이", "teacher 모델이"), ("동결 정책에", "동결 policy에"), ("로봇 정책을 학습", "로봇 policy를 학습"), ("정책으로", "policy로"), ("벌점(보상을 깎는 것)을 준다", "패널티(보상을 깎는 것)를 준다"),
    ("보상 해킹을 막는다", "reward hacking을 막는다"), ("절제 실험은", "ablation은"), ("절제 실험에서", "ablation에서"),
    # Codex 검토 재현: 띄어 쓴 괄호·서술격 어미·규정 문맥
    ("기존 정책 (VLA)을 평가했다.", "기존 policy (VLA)를 평가했다."), ("로봇 정책 (동작을 고르는 모델)을 학습했다.", "로봇 policy를 학습했다."),
    ("로봇 정책(동작을 고르는 모델)이라면 가능하다.", "로봇 policy라면 가능하다."), ("개인정보 처리 정책을 위반했다.", "개인정보 처리 정책을 위반했다."),
    ("사내 정책을 준수한다.", "사내 정책을 준수한다."),
    ("정부 정책을", "정부 정책을"), ("보안 정책이", "보안 정책이"), ("정책적", "정책적"), ("학생이 푼 문제", "학생이 푼 문제"), ("학생 모델링", "학생 모델링"),
    # 바꾸면 안 되는 것 — 동사·합성어·식별자·다른 뜻(실측 문맥, Codex 검토 재현)
    ("기억해야 할", "기억해야 할"), ("기억하는", "기억하는"), ("기억력", "기억력"), ("기억나는", "기억나는"), ("기억된", "기억된"),
    ("기준을 잡기 어렵다", "기준을 잡기 어렵다"), ("바로잡기 위해", "바로잡기 위해"), ("균형 잡기 동작을 학습한다", "균형 잡기 동작을 학습한다"),
    ("LLM 기반 모델", "LLM 기반 모델"), ("집게나물의 생장", "집게나물의 생장"), ("맥락의존적 추론", "맥락의존적 추론"),
    ("memory_기억", "memory_기억"), ("기억2", "기억2"),
    ("안전 지시문을 읽고 주방 집게로 음식을 옮긴다.", "안전 지시문을 읽고 주방 집게로 음식을 옮긴다."),
    ("그림의 위치를 미세 조정했다.", "그림의 위치를 미세 조정했다."),
])
def test_fix(src, want):
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 조사·서술격 변환(을→를·이→가·이지만→지만·입니다)이 틀리거나, 동사(기억하다)·합성어(기억력·집게나물·
    맥락의존적)·식별자(memory_기억)·다른 뜻의 '잡기'·'X 기반 모델'·일상어(안전 지시문·주방 집게·위치 미세 조정)를 바꾸거나, 용어를 목록에서 빼면 실패한다."""
    assert ko_terms.fix(src) == want


def test_fix_keeps_tags_and_urls():
    """태그 속성(따옴표 속 '>' 포함)·URL(대문자 스킴·//·www.) 속 한글을 바꿔 링크를 깨면 실패한다."""
    assert ko_terms.fix('<a title="1 > 0 기억" href="https://x/기억">기억을</a>') == '<a title="1 > 0 기억" href="https://x/기억">메모리를</a>'
    for url in ("HTTPS://example.org/기억", "//example.org/맥락", "www.example.org/지시문", "WWW.EXAMPLE.ORG/기억"):
        assert ko_terms.fix(f"LLM 자료 {url} 의 기억을") == f"LLM 자료 {url} 의 메모리를"
    assert ko_terms.fix("") == "" and ko_terms.fix(None) is None


def test_prompt_rule_has_the_pinned_terms():
    """사용자가 정한 용어가 목록·규칙에서 빠지거나 다른 표기로 바뀌면 실패한다."""
    assert {t.en: t.ko for t in ko_terms.TERMS} == PINNED
    for en, ko in PINNED.items():
        assert f"{en} → {ko}" in ko_terms.PROMPT_RULE
    for trap in ("기억", "맥락", "세계 모델", "기반 모델", "지시문", "미세 조정", "잡기", "집게"):
        assert f"'{trap}' 아님" in ko_terms.PROMPT_RULE


def test_every_korean_prompt_carries_the_rule(monkeypatch):
    """한국어를 만드는 프롬프트 하나라도 규칙을 안 실으면 실패한다 — 한 곳만 고치면 다른 곳에서 다시 터진다(사용자 지적)."""
    import external_evidence
    import plain_ko
    import quote_ko
    import summarize_engine as se
    import title_ko
    rule = ko_terms.PROMPT_RULE
    assert rule in plain_ko._prompt([{"title": "T", "abstract": "A"}])
    assert rule in title_ko._prompt(["T"]) and rule in quote_ko._prompt(["Q 1.0"])
    assert se.select_template("x").startswith(rule) and se.select_template("x", force="survey").startswith(rule)
    target = {"paper_id": "p", "title": "T", "method": "m", "benchmark": "b", "metric": "acc", "value": 1.0}
    assert external_evidence._prompt([target]).startswith(rule)

    seen = []

    async def fake_post(_client, prompt):
        seen.append(prompt)
        return "요약"

    async def passthrough(call, _label):
        return await call()

    monkeypatch.setattr(se, "_post_gemini", fake_post)
    monkeypatch.setattr(se, "_post_groq", fake_post)
    monkeypatch.setattr(se, "_call_with_rate_limit_retry", passthrough)
    asyncio.run(se.summarize_abstract(None, "T", "A"))
    import narrative_engine
    asyncio.run(narrative_engine.generate(None, "본문", order=("gemini",)))
    for addendum in (se.call_gemini_addendum, se.call_groq_addendum):
        try:
            asyncio.run(addendum(None, "[S0001] 발췌"))
        except Exception:  # noqa: BLE001 — 응답 파싱은 여기 관심이 아니다. 보낸 프롬프트만 본다
            pass
    assert len(seen) == 4 and all(p.startswith(rule) for p in seen)


@pytest.mark.parametrize("path,needle", [
    ("research_assets_collect.py", 'ko_terms.PROMPT_RULE + "\\n" + _prompt("research_assets_select_v1.md")'),
    ("agent_maintenance.py", '_ko_rule() + _prompt("agent_propose_v1.md")'),
    ("agent_maintenance.py", '_ko_rule() + _prompt("agent_judge_v1.md")'),
    ("external_scout.py", "ko_terms.PROMPT_RULE + template.format("),
])
def test_cli_prompts_carry_the_rule_in_code_not_comments(path, needle):
    """CLI 로 넘기는 프롬프트에서 규칙이 빠지면 실패한다. 주석이 아니라 코드(AST)에서 찾는다 — 주석에만 남기고 인자에서 빼면 잡는다(Codex 검토)."""
    code = ast.unparse(ast.parse(Path(path).read_text(encoding="utf-8")))
    assert needle.replace('"', "'") in code


def test_send_function_fixes_both_parts_for_new_and_resent_mail(monkeypatch):
    """발송 함수의 교정이 빠지거나 평문·HTML 중 한쪽만 고치면 실패한다. 새 메일(_deliver)과 저장 메일 재발송(mail_reformat)이 모두 이 함수를 지난다."""
    import email_delivery
    import summarize_engine as engine
    monkeypatch.setattr(engine, "ENV", {"SMTP_USER": "me@gmail.com", "SMTP_PASSWORD": "app-password"})
    sent = []

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def starttls(self, context=None): pass
        def login(self, user, password): pass
        def send_message(self, msg): sent.append(msg)

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    email_delivery.send_digest_email("에이전트 기억을 줄인다", "제목", ["a@x.example"], "<p>로봇 휴대용 집게로 시연</p>")
    msg = BytesParser(policy=policy.default).parsebytes(sent[0].as_bytes())
    text = msg.get_body(("plain",)).get_content()
    html = msg.get_body(("html",)).get_content()
    assert "메모리를" in text and "기억" not in text
    assert "그리퍼로" in html and "집게" not in html
    import inspect
    import mail_reformat
    assert "email_delivery.send_digest_email(" in inspect.getsource(mail_reformat)   # 재발송이 발송 함수를 우회하면 교정도 빠진다


def test_saved_narrative_fixes_body_and_story(tmp_path):
    """서술 저장에서 본문이나 구조 자료(audit.story) 교정이 빠지면 실패한다 — 다음 날 trend_history 가 구조 자료를 먼저 읽어
    '기억'을 모델에 다시 넣는다(Codex 검토 재현). 근거 ID·영어는 그대로여야 한다."""
    import narrative_store
    db = tmp_path / "n.db"
    audit = {"story": {"version": "story-v3", "threads": [{"title": "기억과 맥락", "body": "기억을 줄인다 [P1:A]", "papers": ["P1"]}]}}
    narrative_store.save(db, "p", narrative_store.KINDS[0], "에이전트 기억과 세계 모델", audit=audit)
    with closing(sqlite3.connect(db)) as con:
        (body, raw), = con.execute("SELECT body, audit_json FROM profile_narratives").fetchall()
    assert body == "에이전트 메모리와 월드 모델"
    thread = json.loads(raw)["story"]["threads"][0]
    assert thread == {"title": "메모리와 컨텍스트", "body": "메모리를 줄인다 [P1:A]", "papers": ["P1"]}


def test_cli_prompt_arguments_never_start_with_a_dash(monkeypatch):
    """프롬프트를 CLI 인자로 넘기는 곳에서 인자가 '-' 로 시작하면 실패한다 — claude·codex 가 옵션으로 읽어 "unknown option" 으로 거부했다
    (2026-11-19 실측: 규칙 앞머리 "- 기술 용어 표기" 때문에 참고 자료 선정 4건이 전부 claude_exit, 주간 관리 제안·판정도 같은 길)."""
    import shutil
    import agent_maintenance as am
    import research_assets_collect as rac
    assert not ko_terms.PROMPT_RULE.lstrip().startswith("-")
    seen: list[list[str]] = []

    def capture(argv, stdin_text, timeout, cwd):
        seen.append(list(argv))
        raise am.StepError("captured")

    monkeypatch.setattr(shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    monkeypatch.setattr(am, "_run", capture)
    monkeypatch.setattr(rac, "_cli", capture)
    for call in (lambda: am.HeadlessRunner().propose("{}"), lambda: am.HeadlessRunner().judge("{}"),
                 lambda: rac.HeadlessRunner().select("{}"), lambda: rac.HeadlessRunner().review("{}")):
        with pytest.raises(Exception):
            call()
    assert len(seen) == 4
    for argv in seen:
        # 프롬프트 자리를 직접 본다 — claude 는 -p 바로 뒤, codex exec 는 마지막 인자(Codex 검토: 긴 스키마 인자만 보면 -p 값을 바꿔도 통과했다).
        prompt = argv[argv.index("-p") + 1] if argv[1:2] == ["-p"] else argv[-1]
        assert len(prompt) > 80 and not prompt.lstrip().startswith("-"), argv[:3]


# 2026-12-03 사용자: 기초 용어(에이전트·메모리·런타임)에 괄호 풀이를 붙이지 말 것. 아래가 실패하면 — 맨 낱말의 풀이가 남거나(_drop_gloss 를
# _fix_plain 에서 빼면), 근거 표지·영어 괄호까지 지우거나([]·한글 조건을 없애면), 프롬프트 규칙 줄에서 목록이 빠진 것이다.
@pytest.mark.parametrize("src, want", [
    ("에이전트(목표를 받아 여러 단계의 작업을 수행하는 시스템)가 긴 작업을 이어 간다.", "에이전트가 긴 작업을 이어 간다."),
    ("필요한 정보는 메모리(과거 정보를 저장해 다시 쓰는 장치)에 남긴다.", "필요한 정보는 메모리에 남긴다."),
    ("오늘 논문은 런타임 (실행 중인 시점)에 검사한다.", "오늘 논문은 런타임에 검사한다."),
    ("이 하네스(모델에 도구를 연결하고 실행을 관리하는 프로그램)는", "이 하네스는"),
    ("KARD라는 로봇 조작 하네스(모델에 도구를 연결하는 프로그램)다.", "KARD라는 로봇 조작 하네스다."),   # 12/3 실제 서술
    ("다시 쓸 수 있도록 메모리(이전 경험을 저장해 다시 쓰는 구조)에", "다시 쓸 수 있도록 메모리에"),          # 11/29 실제 서술
    ("<p>에이전트(목표를 받아 일하는 시스템)는</p>", "<p>에이전트는</p>"),
    # 2026-12-09 사용자 추가: 추론 시간·컨텍스트·캐시
    ("추론 시간(모델이 답을 만드는 단계)에 연산을 더 쓴다.", "추론 시간에 연산을 더 쓴다."),
    ("에이전트(목표를 이루기 위해 도구를 쓰며 작업하는 인공지능)는", "에이전트는"), ("캐시(되풀이하지 않도록 저장해 둔 중간 결과)를", "캐시를"),
    ("추론시간(답을 낼 때)의 탐색", "추론시간의 탐색"),
    ("긴 컨텍스트(모델이 한 번에 보는 입력 범위)를 다룬다.", "긴 컨텍스트를 다룬다."),
    ("KV 캐시(앞 토큰의 계산 결과를 저장한 것)를 줄인다.", "KV 캐시를 줄인다."),
    ("로봇 정책(관측을 받아 동작을 내는 모델)을 학습한다.", "로봇 policy를 학습한다."),
    ("시각 언어 행동 모델(카메라 영상과 지시를 받아 동작을 내는 모델)이", "시각 언어 행동 모델이"),
    ("시각-언어-행동 모델(영상·말을 받아 동작을 내는 모델)", "시각-언어-행동 모델"),
])
def test_basic_terms_lose_their_gloss(src, want):
    assert ko_terms.fix(src) == want


@pytest.mark.parametrize("src", [
    "메모리(KV cache)를 줄인다.",
    "추론 시간(test-time) 연산",                       # 영어만 든 괄호는 원어 병기라 둔다
    "로봇 policy(VLA)를 호출 가능한 스킬로 감싸기",          # 약어 병기도 둔다(실제 메일 문구)
    # 결과·조건이 든 괄호를 풀이로 알고 지우면 논문 내용이 바뀐다(Codex 검토 2026-12-23)
    "로봇 policy(성공률 80%)와 로봇 policy(성공률 50%)를 비교했다.",
    "로봇 policy(실물 평가 제외)를 비교했다.",
    "로봇 policy\n(실제 로봇에서는 검증하지 않았다.)\n결과",
    "로봇 policy(실제 로봇)를 평가했다.",
    "에이전트 [P1:A](근거)",
    "VLA(카메라 영상과 지시를 받아 동작을 내는 모델)를 쓴다.",
])
def test_gloss_kept_for_other_terms_and_tags(src):
    assert ko_terms.fix(src) == src


def test_prompt_rule_names_the_no_gloss_terms():
    for word in ("에이전트", "메모리", "런타임", "하네스", "추론 시간", "컨텍스트", "캐시", "로봇 policy", "시각 언어 행동 모델"):
        assert word in ko_terms.NO_GLOSS
    assert "기초 용어 에이전트·메모리·런타임·하네스·추론 시간·추론시간·컨텍스트·캐시·로봇 policy·시각 언어 행동 모델" in ko_terms.PROMPT_RULE
    assert "에는 괄호 풀이를 붙이지 않는다" in ko_terms.PROMPT_RULE


@pytest.mark.parametrize("src", ["에이전트 정책(도구 선택 정책)을 학습한다.", "학생 심사 모델(작은 심사 모델)로 벌점을 준다.", "기억(장기 기억)을 줄인다."])
def test_fix_twice_is_the_same(src):
    """서술 저장과 발송이 같은 글을 한 번씩 고친다 — 두 번째에 결과가 달라지면 실패한다."""
    once = ko_terms.fix(src)
    assert ko_terms.fix(once) == once and "정책" not in once and "심사 모델" not in once
