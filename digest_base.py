"""⑨ 배달 — 옛 메일 양식의 공용 조각: 읽기 쉬운 문구, 요약 글 다듬기, 색·칩·제목 상자. 네트워크·LLM·DB 미사용.

2026-12-31 `digest.py`(3,549줄)를 역할별로 나눌 때 갈라 나왔다. 함수 본문은 그대로다. `digest` 가 이 이름들을 다시 내보내므로
부르는 쪽은 지금처럼 `digest.X` 로 쓴다. 이 파일은 다른 `digest_*` 를 import 하지 않는다 — 순환을 막는 바닥이다.
"""

from __future__ import annotations

import re

import link_policy
import mail_document
import textutil


# 2026-10-22: 저장된 옛 메일도 같은 표시 함수를 쓴다. 원본·판정·링크는 바꾸지 않는다.
REPRO_STAGES = {
    "clone": "코드 내려받기", "build": "설치", "no_target": "설치·실행 대상 확인",
    "install_only": "설치 후 실행 대상 확인", "run": "실행",
}
REPRO_REASONS = {
    "unsupported_host": "자동으로 코드를 내려받을 수 없는 사이트",
    "clone_timeout": "코드 내려받기 제한 시간 초과",
    "repo_not_found": "저장소를 찾을 수 없거나 접근할 수 없음",
    "clone_failed": "코드를 내려받지 못함",
    "repo_too_large": "저장소가 커서 건너뜀(2026-09-21 이전 기준)",
    "no_install_target": "설치할 대상 파일과 실행할 프로그램을 찾지 못함",
    "build_failed": "설치 단계에서 실패",
    "install_only_no_run_target": "설치는 완료했으나 실행할 프로그램을 찾지 못함",
    "run_timeout": "실행 제한 시간 초과",
    "run_network_suspected": "실행 중 오류가 났으며 네트워크 차단 영향이 의심됨",
    "run_nonzero_exit": "프로그램이 정상 종료되지 않음",
}
_RELATION_HELP = {"이어짐": "같은 문제에 대한 연구가 이어짐", "확장": "다루는 범위가 넓어짐",
                  "갈라짐": "같은 문제에 다른 접근이 나옴"}
_SIDE_GUIDE = "핵심 논문과 위 연구 흐름에 포함되지 않은 다른 관련 논문입니다."


# 카드의 "우리 연구에 쓸 수 있는가"(2026-10-23, `research_value`). 키 → 평문 머리. 순서가 곧 카드 안 순서다 — 평문·실시간 HTML·저장 HTML 이
# 이 표 하나를 본다. 셋 다 모델 해석이다 — 코드 공개 사실은 카드의 기존 코드 칸이 말한다(10/23 미리보기: 따로 싣자 같은 말이 두 번 나왔다).
RESEARCH_VALUE_FIELDS = (("idea", "핵심 아이디어: "), ("use", "활용 가능성: "), ("seminar", "세미나에서 볼 점: "))
RESEARCH_VALUE_PREFIXES = tuple(prefix for _key, prefix in RESEARCH_VALUE_FIELDS)


def reader_guide(count: int, buttons: bool = False, values: bool = False) -> list[str]:
    """2026-10-22 처음 받는 동료들이 "무슨 말인지 모르겠다" — 구성과 표시의 뜻을 맨 위에 짧게 둔다.
    별점은 2026-09-15 사용자 결정으로 메일에서 뺐으므로 언급하지 않는다. 버튼 문장은 버튼이 실린 메일에만 쓴다."""
    lines = ["이 메일 읽는 법",
             "① 연구 동향: 최근 3주 동안의 브리핑을 바탕으로 주제가 어떻게 바뀌어 왔는지 설명합니다.",
             "② 오늘의 연구 흐름: 오늘 찾은 논문들을 같은 문제끼리 묶어 무엇이 나왔는지 설명합니다.",
             f"③ 오늘의 핵심 논문 {count}편: 관련도가 가장 높은 논문의 요약입니다. ‘상세 분석’을 펼치면 방법·실험·결과가 나옵니다.",
             "흐름마다 아래에 근거가 된 논문 목록이 있습니다. (해석)이 붙은 문장은 에이전트의 해석입니다."]
    if values:
        lines.append("카드의 ‘핵심 아이디어·활용 가능성·세미나에서 볼 점’은 에이전트의 해석이고, 활용 가능성의 ‘제안’은 논문 내용이 아닙니다.")
    if buttons:
        lines.append("논문마다 ‘더 보고 싶음 · 유용함 · 관심 밖’을 누르면 다음 날부터 논문 선정에 반영됩니다.")
    return lines


def reader_guide_html(count: int, buttons: bool = False, values: bool = False) -> str:
    return ('<div style="background-color:#F3F6F8;color:#394B5A;border:1px solid #DFE5E9;'
            'border-radius:8px;padding:12px 16px;margin:14px 0;font-size:13px;line-height:1.7;">'
            + '<br>'.join(_esc(line) for line in reader_guide(count, buttons, values)) + '</div>')


def readable_label(text: str) -> str:
    """Python 이 만든 라벨만 바꾼다. 모르는 상태 코드는 지우지 않고 괄호로 남긴다."""
    def repro(m: re.Match) -> str:
        stage, reason = m[1], m[2]
        stage = REPRO_STAGES.get(stage, f"단계 미확인({stage})" if re.fullmatch(r"[a-z_]+", stage) else stage)
        reason = REPRO_REASONS.get(reason, f"사유 미확인({reason})" if re.fullmatch(r"[a-z_]+", reason) else reason)
        return f"코드 동작을 확인하지 못함 — {stage}: {reason}"
    text = re.sub(r"코드 재현 실패 — ([^·\]\n]+?) · ([^\]\n]+)", repro, text)
    text = text.replace("코드 저장소를 찾지 못해 재현하지 못함", "코드 저장소를 찾지 못해 동작을 확인하지 못함")
    # 관심 키워드 문장은 지운다 — 카드 아래 키워드 칩과 겹친다(2026-11-19 사용자: "고른 이유는 타당한 이유가 있을 때만").
    text = re.sub(r"(읽을 포인트 — )`[^`]+` 관심축과 직접 연관\.\s*", r"\1", text)
    text = text.replace("읽을 포인트 — ", "고른 이유: ")
    if text.strip() in ("고른 이유:", "읽을 포인트 —"):
        return ""          # 키워드 문장만 있던 옛 줄 — 비운 머리말만 남기지 않는다
    text = re.sub(r"⚠ 원문 (\d+)%만 반영", r"⚠ 요약할 때 원문 중 \1%만 사용", text)
    if text.startswith("코드:"):
        text = text.replace("이 논문의 저장소는 없음", "이 논문의 코드 저장소를 찾지 못함")
        text = re.sub(r"같은 과제\('([^']*)'\)의 참고 구현", r"같은 주제('\1')로 찾은 다른 공개 코드:", text)
        text = text.replace("이 논문을 재현한 것이 아니다", "이 논문과 별개이며, 이 논문을 재현한 코드가 아님")
        text = re.sub(r"★([\d,]+)", r"GitHub 관심 표시 \1개", text)
    return text


def readable_heading(text: str) -> str:
    text = text.replace("전체 후보", "검토 후보(중복·기발송 제외)")
    text = re.sub(r"원문 분석 (\d+)", r"원문을 읽고 요약한 논문 \1편", text)
    text = text.replace("이번 창의 키워드별 적중 편수", "이번 검색에서 관심 키워드에 해당한 논문 수")
    text = text.replace("이번 실행에서 걸러진 것", "이번 검색에서 선정하지 않은 이유")
    text = text.replace("조건 불일치", "제목·초록에서 관심 키워드가 확인되지 않음(문맥 검사 포함)")
    text = text.replace("위에서 이름으로 부른 논문", "연구 흐름에서 언급한 다른 논문과 원문 링크")
    return text


def readable_history(line: str) -> str:
    m = re.fullmatch(r"(\s*)(?:↳ )?지난 관측 (\d{4}-\d{2}-\d{2})(?: · (.*?))? · (이어짐|확장|갈라짐)( · 오늘 1편의 후속 관측)? — (.*)", line)
    if not m:
        return line
    name = f"의 '{m[3]}' 흐름" if m[3] else "의 연구 흐름"
    single = " · 오늘 논문 1편으로 살펴본 후속 연구" if m[5] else ""
    return f"{m[1]}↳ {m[2]} 메일{name}과 비교 — {m[4]}({_RELATION_HELP[m[4]]}){single}: {m[6]}"


def readable_narrative(text: str) -> str:
    """연구 흐름 화면용: 근거 표지를 빼고 이어짐 줄을 문장으로 푼다.

    본문의 "P5" 같은 낱말은 바꾸지 않는다 — 내부 번호인지 실제 모델·논문 이름(P5 추천 모델 등)인지 가를 수 없어서, 치환하면
    다른 논문 이름과 링크로 바뀐다(Codex 검토 2026-10-22 재현). 지시문이 본문에서는 약칭으로 부르게 한다."""
    item = re.compile(r"(\s*[-•] .+?)\s+\[P\d+:(?:[ART]|S\d+)\]\s*$")
    out = []
    skipping = False
    for line in text.splitlines():
        # "우리 연구에서 볼 것" 절은 2026-10-22 사용자 결정으로 뺐다 — 그 전에 저장된 글을 다시 그릴 때도 숨긴다(다음 소제목까지).
        heading = _HEADING_ORNAMENT_RE.sub("", _plain(line)).strip()
        if heading == "우리 연구에서 볼 것":
            skipping = True
            continue
        if skipping and _plain(line).lstrip().startswith("■"):
            skipping = False
        if skipping:
            continue
        line = readable_history(line)
        # 목록 줄은 그 줄의 논문 자신을 가리키는 표지라, 바꾸면 제목이 두 번 나온다 — 지운다.
        line = item.sub(r"\1", line)
        # 문장 끝 근거 표지는 화면에서 뺀다(2026-10-22 사용자: "근거 번호를 쓰지 말까" — 흐름마다 논문 목록이 이미 붙어 있다).
        # 모델은 계속 근거 ID 를 달고 Python 이 그것으로 검사한다 — 저장 본문·감사 기록에는 남는다.
        line = re.sub(r"[ \t]*\[P\d+:(?:[ART]|S\d+)\](?:[ \t]*\[P\d+:(?:[ART]|S\d+)\])*", "", line)
        line = re.sub(r"[ \t]+([.,])", r"\1", line)
        out.append(line)
    return "\n".join(out)


def readable_card_lines(lines: list[str]) -> list[str]:
    """카드 줄의 라벨만 바꾼다. 원문 문장 번호([S…])는 근거 추적용이라 그대로 둔다."""
    return [line[:len(line) - len(line.lstrip())] + readable_label(line.strip()) for line in lines]


def readable_mail_text(body: str) -> str:
    """파싱 계약을 보존하도록 절을 나눈 뒤 표시만 바꾼다."""
    lines = body.splitlines()
    if not lines:
        return body
    card_head = next((i for i, line in enumerate(lines) if line.startswith("■ 오늘의 핵심 논문 ")), len(lines))
    story_start = next((i for i, line in enumerate(lines) if line == "■ 오늘의 연구 흐름"), card_head)
    lines[story_start:card_head] = readable_narrative("\n".join(lines[story_start:card_head])).splitlines()
    out, card, in_cards = [], [], False
    for line in lines:
        if line.startswith("■ "):
            if card:
                out += [card[0]] + readable_card_lines(card[1:])
                card = []
            in_cards = line.startswith("■ 오늘의 핵심 논문 ")
            out.append(readable_heading(line))
        elif in_cards and re.match(r"\d+\. ", line):
            if card:
                out += [card[0]] + readable_card_lines(card[1:])
            card = [line]
        elif card:
            card.append(line)
        else:
            out.append(readable_heading(line) if line.strip().startswith("▸ 위에서 이름으로 부른 논문") else line)
            if line.strip() == "■ 주변 신호" and _SIDE_GUIDE not in body:
                out.append("   " + _SIDE_GUIDE)
    if card:
        out += [card[0]] + readable_card_lines(card[1:])
    count = re.search(r"■ 오늘의 핵심 논문 (\d+)편", body)
    if count and "■ 이 메일 읽는 법" not in body and lines[0].startswith("연구 동향 브리핑"):     # 메일 전체일 때만
        guide = reader_guide(int(count[1]), values=any(line.strip().startswith(RESEARCH_VALUE_PREFIXES) for line in lines))
        out[1:1] = ["", "■ " + guide[0], *("   " + g for g in guide[1:]), ""]
    return "\n".join(out) + ("\n" if body.endswith("\n") else "")


def _readable_card_html(parts: list[str]) -> list[str]:
    """링크 속성과 제목은 보존하고 카드의 표시 텍스트만 바꾼다."""
    from html import unescape
    out = []
    for part in parts:
        chunks = re.split(r"(<[^>]+>)", part)
        out.append(''.join(chunk if i % 2 else (_esc(readable_label(unescape(chunk))) if chunk.strip() else chunk)
                           for i, chunk in enumerate(chunks)))
    return out


# ---------------------------------------------------------------- 요약정리 발췌
#
# 여기서도 LLM을 부르지 않는다. ④가 이미 만들어 ⑤ 검증까지 통과한 요약
# 파일(data/summaries/<arxiv_id>.md)을 **읽기만** 한다 — 다이제스트가
# 무엇을 보여주든 그 근거는 이미 검증된 저장물이어야 한다는 원칙(CLAUDE.md 7)
# 이 그대로 유지된다. 메일에서 새로 생성되는 문장은 하나도 없다.
#
# 왜 필요했나: 2026-08-31 이전 다이제스트는 제목 + 초록 발췌만 보냈다.
# 논문마다 검증된 요약이 DB에 멀쩡히 있는데도 메일에는 안 실려서, 받는
# 사람이 결국 arXiv를 다시 열어야 했다.

# 2026-09-02: 메일이 요약의 25%만 싣고 있었다. 절 단위로 재보니 4,000자
# 요약에서 1,212자만 쓰였고, **수치가 들어 있는 본문 `결과` 절(875자)을
# 통째로 건너뛰고** 결론의 압축본만 실었다. `방법 상세`·`실험 설정`도
# 안 실렸다. 받는 사람이 결국 arXiv 를 열어야 하는 상태였다.
#
# 상한은 Gmail 클리핑(약 102KB)에서 역산한다 — 논문당 약 3,000자면 8편에
# 24,000자, UTF-8 한글로 약 72KB 에 마크업을 더해도 들어간다. 회귀 테스트가
# 실제 요약 8편으로 이 상한을 잠근다.
_ONE_LINER_CHARS = 300
_OVERVIEW_BULLETS, _OVERVIEW_CHARS = 3, 350
_METHOD_BULLETS, _METHOD_CHARS = 5, 300   # 입력·출력을 두 줄로 나눠(2026-11-19) 다섯 항목 — 넷이면 재현 자원(GPU·학습 시간)이 잘린다(Codex 검토)
_SETUP_BULLETS, _SETUP_CHARS = 4, 300
_RESULT_BULLETS, _RESULT_CHARS = 3, 500
_LIMIT_CHARS = 350

# 논문 한 편이 메일에서 차지하는 본문 길이(2026-09-05 개편).
# 목록은 훑는 것이라 한 줄이면 된다 — 종합은 맨 아래 동향 절이 맡는다.
_GIST_CHARS = 200


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


# 절 제목 줄. `##`~`####` 를 다 받고 앞뒤 장식·굵게는 벗긴다.
#
# **2026-09-08 정정.** 예전에는 `line.startswith("### ")` 하나였다. 그래서
# `### **결과**` 는 제목이 "**결과**" 로 잡혀 조회에 안 걸렸고, `## 결과` 는
# 절 자체를 인식 못 해 요약이 통째로 비었다. **일부 절만 실패하면 나머지는
# 그대로 표시되므로 누락 안내조차 없다** — 화면이 LLM 출력 형태에 조용히
# 의존하던 가장 큰 덩어리였다(외부 검토가 재현).
_HEADING_LINE_RE = re.compile(r"^\s{0,3}(#{2,6})\s+(.+?)\s*$")
_HEADING_DEPTH_RE = re.compile(r"^\s{0,3}(#{2,6})\s+\S", re.MULTILINE)

# 절 이름의 별칭. 프롬프트가 시킨 이름을 모델이 조금씩 바꿔 쓴다.
_SECTION_ALIASES = {
    "핵심 결과": "결과", "주요 결과": "결과", "실험 결과": "결과",
    "한계": "논문의 한계점", "한계점": "논문의 한계점",
    "개요": "연구 개요", "방법": "방법 상세", "실험 셋업": "실험 설정",
}


def _canonical_section(title: str) -> str:
    """제목에서 장식을 벗기고 별칭을 표준 이름으로."""
    name = _MD_BOLD_RE.sub(r"\1", title).strip().strip("*_`").strip()
    name = re.sub(r"^[0-9]+[.)]\s*", "", name).strip()
    return _SECTION_ALIASES.get(name, name)


def _split_sections(markdown: str) -> dict[str, str]:
    """제목 단위로 쪼갠다. 표제 형식이 달라져도 내용이 사라지지 않게,
    굵게·번호·별칭을 정규화해 담는다.

    **절의 깊이는 문서가 정한다**(2026-09-08 정정). `##`~`####` 를 전부 절로
    보면 절 **안의 하위 제목**까지 최상위로 올라가 부모 절이 비어 버린다 —
    실측: `pdf-f9518e4d9d` 는 `### 결과` 아래에 `#### ...` 네 개를 두는데,
    그렇게 쪼개니 `결과` 의 내용이 0개가 됐다. 그래서 **문서에 나오는 가장
    얕은 제목 깊이**를 절로 삼고 그보다 깊은 제목은 본문으로 둔다. 모델이
    전체를 `##` 로 낮춰 써도, `###` 안에 `####` 를 써도 둘 다 맞게 나뉜다.

    같은 표준 이름이 두 번 나오면 **먼저 나온 것을 남긴다** — 뒤에 오는
    "파싱 품질 노트" 같은 부록이 본문을 덮어쓰지 않게.
    """
    levels = [len(m.group(1)) for m in _HEADING_DEPTH_RE.finditer(markdown)]
    if not levels:
        return {}
    top = min(levels)

    sections: dict[str, str] = {}
    current, buf = None, []

    def flush():
        if current and current not in sections:
            sections[current] = "\n".join(buf).strip()

    for line in markdown.splitlines():
        m = _HEADING_LINE_RE.match(line)
        if m and len(m.group(1)) == top:
            flush()
            current, buf = _canonical_section(m.group(2)), []
        elif current:
            buf.append(line)
    flush()
    return sections


# 불릿 기호. `-` 만 받다가 `*`·`•`·`·`·번호 목록에서 내용이 통째로 빠졌다.
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*•·–—]|[0-9]+[.)])\s+(.*)$")


def _bullets(body: str, after: str | None = None) -> list[str]:
    lines = body.splitlines()
    if after is not None:
        for i, line in enumerate(lines):
            if after in line:
                lines = lines[i + 1:]
                break
        else:
            return []
    out = []
    for line in lines:
        m = _BULLET_LINE_RE.match(line)
        if m:
            out.append(_MD_BOLD_RE.sub(r"\1", m.group(1)).strip())
        elif out and not line.strip():
            break
    if out:
        return out
    # **불릿이 하나도 없으면 산문을 쓴다**(2026-09-08). 실측: `pdf-f9518e4d9d`
    # 의 `결과` 절은 `####` 하위 제목 아래 문단으로만 쓰여 있어 불릿이 0개였고,
    # 그 논문의 결과는 메일에도 동향에도 **한 번도 실린 적이 없다.** 형식이
    # 다르다고 내용을 버리지 않는다 — 하위 제목 줄은 본문이 아니므로 뺀다.
    for line in lines:
        text = line.strip()
        if not text or _HEADING_LINE_RE.match(line):
            continue
        out.append(_MD_BOLD_RE.sub(r"\1", text))
    return out


_BULLET_RE = re.compile(r"^\s*[-*•]\s+")


def _paragraphs(body: str) -> list[str]:
    """`결과` 절을 항목 단위로 자른다. 빈 줄로도 자르고 **불릿으로도 자른다**.

    처음엔 빈 줄로만 잘랐다 — "결과 절은 불릿이 아니라 산문 문단"이라는
    전제였다. **그 전제가 항상 참이 아니다**(2026-09-04 실측, 2608.28070):
    같은 템플릿인데 모델이 불릿 세 줄로 쓸 때가 있고, 그러면 빈 줄이 없어
    셋이 한 문단으로 뭉친 뒤 렌더러가 앞에 불릿을 하나 더 붙여 메일에
    `- - CF-YOLO는 … - 컴포넌트 소거 … - 외부 검증용 …` 이 찍혔다.

    모델이 어느 형식으로 쓸지에 의존하지 않게 **둘 다 받는다** — `_plain` 을
    넣은 것과 같은 이유다(형식이 모델의 지시 준수에 의존하면 안 된다).
    """
    out, buf = [], []

    def flush():
        if buf:
            out.append(" ".join(buf))
            buf.clear()

    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            flush()
        elif _BULLET_RE.match(line):
            flush()                              # 불릿은 언제나 새 항목이다
            buf.append(_BULLET_RE.sub("", stripped))
        else:
            buf.append(stripped)                 # 이어지는 줄은 같은 항목
    flush()
    return [p for p in out if p]


def paper_link(paper: dict) -> str:
    """논문으로 가는 링크. arXiv 논문이면 abs 페이지, 아니면 DOI.

    2026-09-03 실측: S2 로 들어온 저널 논문에 arxiv_id 가 없어 메일에
    `https://arxiv.org/abs/None` 이 찍혔다 — 클릭하면 404 다. 소스가 둘이
    됐으면 링크도 둘이어야 한다.
    """
    arxiv_id = paper.get("arxiv_id")
    if arxiv_id and not str(arxiv_id).startswith("pdf-"):
        return f"https://arxiv.org/abs/{arxiv_id}"
    doi = paper.get("doi")
    if doi:
        return f"https://doi.org/{doi}"
    # 출처가 준 임의 URL 은 허용 목록(link_policy)을 통과할 때만 싣는다(2026-09-16 보안) — 못 통과하면 링크 없이 나간다.
    import link_policy
    return link_policy.safe_link(paper.get("open_access_pdf") or "") or ""


# ── "그 밖에 걸린 논문" 절을 뺐다 (2026-09-07, 사용자 지시: "있어서 뭐해 저거")
#
# 관련도 순위 밖 논문 8편을 제목·키워드·링크만 한 줄씩 붙이던 절이었다.
# 뺀 근거는 그 목록이 실제로 무엇이었는지다 — 09-06 발송분 8편 전부가
# ★ 한 개(=동향어만 맞힌 논문)였고, 제목 말고는 아무 정보가 없었다.
# 메일 길이의 상당 부분을 먹으면서 "이 분야가 어디로 가는가"에는 기여하지
# 않았다.
#
# **동향을 놓치는 게 아니다.** 그 논문들은 그대로 살아 있다:
#   · 키워드별 적중 편수 집계 — 후보 전체를 세므로 편수는 그대로 나온다
#   · 오늘의 동향 정리 — trend_report.narrative 가 이 목록까지 받아서 쓰고,
#     실제로 09-06 서술이 각주에 있던 ZETA·HINT·RoboTok 을 이름으로 언급했다
# 즉 제목 나열이 사라졌을 뿐 그 논문들이 메일에서 사라진 게 아니다.
# `title_only_papers` 는 계속 만들어져 서술 입력으로 쓰인다 — 렌더링만 뺐다.


_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")

# 평문 메일에서 읽히게 만드는 최소한의 LaTeX 정리(2026-09-04 실측).
# 2608.28070 요약에 이렇게 찍혔다:
#   "입력은 산업용 부품의 표면 이미( $I_i \in \mathbb{R}^{H \times W \times C}$ )이며"
# 메일에는 MathJax 가 없으니 이건 그냥 읽을 수 없는 글자다. 요약 자체는
# 정확하고 근거 태그까지 붙어 있는데 형식 때문에 못 읽히면 손해다.
#
# **수식을 지우지 않는다** — 정보를 버리는 것이기 때문이다. 흔한 명령만
# 사람이 읽는 기호로 바꾸고 나머지는 백슬래시와 중괄호만 벗긴다.
_TEX_SYMBOLS = {
    "in": "∈", "times": "×", "leq": "≤", "geq": "≥", "neq": "≠", "le": "≤", "ge": "≥",
    "alpha": "α", "beta": "β", "gamma": "γ", "lambda": "λ", "delta": "δ", "pi": "π",
    "sigma": "σ", "mu": "μ", "theta": "θ", "epsilon": "ε", "tau": "τ", "phi": "φ",
    "cdot": "·", "approx": "≈", "sum": "Σ", "rightarrow": "→", "leftarrow": "←",
    "to": "→", "infty": "∞", "pm": "±", "sim": "~", "ll": "≪", "gg": "≫",
    "subset": "⊂", "cup": "∪", "cap": "∩", "forall": "∀", "exists": "∃",
    "partial": "∂", "nabla": "∇", "prod": "∏", "int": "∫", "sqrt": "√",
}
_TEX_MATH_RE = re.compile(r"\$+([^$]+?)\$+")
# 껍데기만 벗기는 명령(뒤의 중괄호 내용은 남긴다).
_TEX_WRAPPER_RE = re.compile(
    r"\\(?:mathbb|mathcal|mathrm|mathbf|mathit|text|textbf|textit|left|right|operatorname)\b\s*")
# \frac{a}{b} → a/b. 분수 구조를 살린다.
_TEX_FRAC_RE = re.compile(r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
# 남은 명령 이름. **\w 경계로 잡는다** — 부분 문자열 치환을 하면 안 된다.
_TEX_CMD_RE = re.compile(r"\\([A-Za-z]+)")
_TEX_BRACE_RE = re.compile(r"[{}]")


def _detex(fragment: str) -> str:
    r"""`$...$` 안쪽을 평문으로. 지우지 않고 읽히게만 만든다.

    **2026-09-08 정정.** 예전에는 `\in` → `∈` 같은 **부분 문자열 치환**을 했다.
    그래서 `\infty` 가 `∈fty` 가 되고 `\leftarrow` 가 `arrow` 가 됐다
    (`\left` 를 껍데기로 보고 지운 뒤 남은 `arrow`). `\frac{1}{2}` 는 중괄호만
    지워 `frac12` 였다. 강조가 빠지는 정도가 아니라 **무한대·방향·분수 구조가
    손상된 것**이라 읽는 사람이 뜻을 잘못 가져간다. 외부 검토가 재현했다.

    이제 명령을 **이름 단위로만** 바꾼다. 긴 이름이 짧은 이름에 먹히지 않는다.
    """
    out = _TEX_FRAC_RE.sub(r"(\1)/(\2)", fragment)
    out = _TEX_WRAPPER_RE.sub("", out)
    out = _TEX_CMD_RE.sub(lambda m: _TEX_SYMBOLS.get(m.group(1), m.group(1)), out)
    out = _TEX_BRACE_RE.sub("", out)
    return re.sub(r"\s+", " ", out).strip()


def _reader(line: str) -> str:
    """메일 요약 줄 — 마크다운을 걷고 문장 근거 번호·확인 등급을 지운다(2026-11-19 사용자: "읽는 데 방해된다")."""
    return mail_document.reader_text(_plain(line))


def _plain(line: str) -> str:
    """평문 메일에 마크다운이 새지 않게 한다.

    2026-09-04 실측: 같은 프롬프트인데 gemini-flash-latest 는 `**무엇을 하려
    했는가**` 로, gemini-flash-lite-latest 는 굵게 없이 답했다. 모델을 회전
    시키니(§8-38-1) 한 메일 안에서 두 형식이 섞여 나온다. 프롬프트로
    "굵게 쓰지 마라"를 거는 것보다 받는 쪽에서 지우는 게 확실하다 —
    모델이 지시를 지키는지에 형식이 의존하면 안 된다.
    """
    out = _MD_BOLD_RE.sub(r"\1", line)
    out = _TEX_MATH_RE.sub(lambda m: _detex(m.group(1)), out)
    return re.sub(r"\s+", " ", out).strip()


def _h1(text: str, note: str = "") -> str:
    """메일의 **절 제목**. 한 통 안에서 크기·굵기가 같아야 계층이 보인다(2026-09-20 사용자 지적 —
    절마다 제각각이라 어디가 새 절인지 안 보였다). `오늘의 동향 정리` 만 18px 로 한 단계 위다(머리 절)."""
    text, note = readable_heading(text), readable_heading(note)
    tail = (f'<span style="color:{_MUTED};font-size:12px;font-weight:400;margin-left:6px;">{_esc(note)}</span>'
            if note else "")
    # 2026-09-30 시안: 절마다 위에 가는 줄을 긋고 제목을 18px 로 — 메일이 길어도 절 경계가 한눈에 보인다.
    return (f'<p style="background-color:{mail_document.CANVAS_BG};color:{_INK};font-size:18px;font-weight:700;'
            f'border-top:1px solid {_LINE};padding-top:18px;margin:30px 0 10px;">{_esc(text)}{tail}</p>')


def _h2(text: str) -> str:
    """절 **안**의 소제목(상승·하락·가중치 변화·신규·이유·검색 영향…).

    굵게, 그리고 회색이 아니라 `_INK` 다 — 회색 평체로 두면 바로 아래 목록에 묻혀서
    제목인지 항목인지 구별이 안 된다."""
    # 시안의 h3 — 청록 13px 굵게. 회색 평체가 아니라서 아래 목록과 여전히 구별된다.
    return (f'<div style="background-color:{_PAPER_BG};color:{_ACCENT};font-size:13px;font-weight:700;'
            f'margin:16px 0 6px;">{_esc(text)}</div>')


# 주간 브리프의 흰 영역에는 안쪽 여백이 없어서 제목·칩·본문이 흰 바탕의 왼쪽 경계에 붙어 있었다
# (2026-10-06 사용자 지적, 받은 메일 캡처). 위쪽 논문 카드는 `mail_layout.box` 가 `12px 14px` 를 주는데
# 이 절들만 맨 div 라 그랬다. **바깥 회색 폭·본문 폭은 건드리지 않는다** — 흰 블록 안쪽만 띄운다.
_BLOCK_PAD = "12px 14px"


def _block(content: str) -> str:
    """주간 브리프 한 절의 흰 바탕을 한 겹으로 묶고 안쪽 여백을 준다.

    안에 든 조각들도 저마다 흰 바탕을 들고 있어(다크모드 대비, 위 `_h2`·`_chip`) 겹쳐도 색이 달라지지
    않는다. 빈 내용이면 빈 흰 상자를 남기지 않는다 — 제목만 뜬 빈 절과 같은 병이다(`_has_auto_change`).
    """
    if not content:
        return ""
    return f'<div style="background-color:{_PAPER_BG};padding:{_BLOCK_PAD};">{content}</div>'


def _guide_html(text: str, margin: str = "2px 0 6px") -> str:
    return f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12.5px;line-height:1.55;margin:{margin};">{_esc(text)}</div>'


def _text_div(inner: str, *, size: str = "13px", color: str = "", margin: str = "0") -> str:
    return (f'<div style="background-color:{_PAPER_BG};color:{color or _INK};font-size:{size};line-height:1.55;margin:{margin};">'
            f'{inner}</div>')


# ---------------------------------------------------------------- HTML 다이제스트 (M3)
#
# 텍스트판(generate_digest)은 그대로 둔다 — multipart/alternative 의 plain
# part 로 계속 쓴다. HTML 을 못 읽거나 차단하는 환경에서도 내용이 그대로
# 읽혀야 하기 때문이다.
#
# 메일 클라이언트마다 지원 태그가 다르다. 기존 details/summary는 유지한다(2026-10-02 사용자 실사용 확인).
# 토글을 무시하는 클라이언트에서도 제목·주의·분석을 읽을 수 있게 한다.
# 기본 경계·색·여백은 인라인으로, 두 칸은 표로 그린다. Gmail은 미디어 쿼리도 지원하지만
# 이를 지우는 클라이언트에서는 inline-table의 자연 줄바꿈을 쓴다(mail_layout).
# 외부 이미지·웹폰트·JS는 넣지 않는다. 102KB 상한은 기존 회귀 테스트로 확인한다.
# https://developers.google.com/workspace/gmail/design/css
# https://www.campaignmonitor.com/dev-resources/guides/mobile/

_NAVY = "#12266B"          # 상승 화살표·키워드 칩 — 시안도 이 색을 그대로 쓴다
_ACCENT = "#086C75"        # 청록 — 번호·링크·눈썹 글·소제목
_ACCENT_DARK = "#0B5F68"   # 논문 제목 링크
_INK = "#162536"
_MUTED = "#526675"
_LINE = "#DFE5E9"
_PAPER_BG = "#FFFFFF"
_CARD_BG = "#FFFFFF"       # 회색 바탕 위 논문 카드는 흰색이다(2026-10-02 사용자 시안).
_CARD_LINE = "#E2E8EC"
_BOX_BG = "#F6F8F9"        # 칩·상자 바탕
_FLAG_BG = "#FDF6EC"
_FLAG_INK = "#8A4B00"

# 칩 다섯 가지 — (테두리, 글자, 바탕). 시안의 .chip / .ok / .warn / .bad / .kw 를 옮겼다.
_CHIP = {
    "plain": ("#CFD8DE", "#394B5A", _BOX_BG),
    "ok":    ("#9FCFC7", "#07605C", "#EEF8F6"),
    "warn":  ("#E3C29A", _FLAG_INK, _FLAG_BG),
    "bad":   ("#E7B3B3", "#9B1C1C", "#FDF1F1"),
    "kw":    ("#C9D6EE", _NAVY, "#F1F5FC"),
}

_HTML_EXCERPT_CHARS = 400  # 텍스트판(220)보다 넉넉하되 102KB 상한을 지키는 선


_esc = textutil.esc          # 2026-09-17: 세 사본 → textutil.esc 하나. 이 파일 안의 35곳 호출 이름은 그대로 둔다


def _chip(label: str, kind: str = "plain") -> str:
    """둥근 칩 하나. 배경·글자색을 **함께** 준다(위 5 — 다크모드에서 한쪽만 뒤집히지 않게)."""
    line, ink, bg = _CHIP.get(kind, _CHIP["plain"])
    return (f'<span style="display:inline-block;background-color:{bg};color:{ink};'
            f'border:1px solid {line};border-radius:999px;font-size:11.5px;font-weight:400;'
            f'padding:2px 9px;margin:3px 5px 3px 0;">{_esc(label)}</span>')
_HEADING_ORNAMENT_RE = re.compile(r"^[■□▪●•\-*#\s]+|[:：\s]+$")
