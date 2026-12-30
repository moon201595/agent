# 모듈별 설계 메모

`AGENTS.md` 가 2026-12-24 에 나눈 상세다(그전에는 매 세션 통째로 읽혔다). 금지·안전 규칙은 `AGENTS.md`·`CLAUDE.md` 에 있고 충돌하면 그쪽이 우선한다.
아래 이름의 모듈을 고치기 전에 그 항목을 읽는다. 코드만 보고 유추하기 어려운 것만 적는다.

## 검색 · 요약 · 검증 · 재현

- `server.py` — MCP 도구 12종. ④ 요약, ⑥ 사람 판단, ⑦ 재현은 이 서버의 일이 아니다.
- `summarize_engine.py` — ④ 요약 엔진(Gemini 우선/Groq 대체). 긴 논문은 청크로 나눠 전문을 읽는다.
- `sentence_grounding.py` — ④⑤ 공유. 원문에 `[S번호]` 태그를 붙이고, ⑤ 가 같은 함수로 다시 나눠 대조한다.
- `verify.py` — ⑤ 수치 검증기. 문자열 대조만 하고 LLM 을 쓰지 않는다. `[S번호]` 가 있으면 그 문장(±1) 안에서만 찾는다.
- `docker_runner.py` — ⑦ 격리 실행. `reproduce(arxiv_id)` 가 이 저장소의 유일한 자율 재시도 루프다(최대 3회).
- **S2 검색 시드(`kind='s2_seed'`)를 비워도 S2 가 꺼지지 않는다** — `s2_delta.keywords_for_s2` 가 가중치 1.0 이상 core 로 대신 고른다(구형
  프로필 하위 호환). 시드가 있으면 core 가중치는 순위만 바꾸고 S2 질의어를 바꾸지 않는다(2026-09-09 분리). 2026-12-25(§305)부터 시드는 키워드 밖을 보는
  **탐색 검색**에만 쓰이고(하루 하나씩 돌아가며), 주 검색은 core 전부의 묶음이다.
- `term_hygiene.py` — ②주간·⑨동향 공용 용어 위생. 낱말·구절·우산어 목록과 `reject_reason` 이 여기 하나뿐이다.
- **⑦ 재현 시작점**: ④⑤ 저장 → ⑦ 재현은 `docker_runner.launch_background()` 로 시작하고, 호출 지점은
  `batch_summarize._process_paper`(새벽 스캔) **하나**다(옛 검색 화면의 `review_core._summarize_target` 은 2026-09-16 에 파일째 지웠다 —
  화면이 쓰던 `_relative_time`·`run_async` 만 `ui_helpers.py` 로). 시작점이 흩어지면 같은 논문 재현이 겹친다 — 새 호출 지점을 만들 때는 이 목록을 갱신한다.
- 검증(`verify.py`)·재현 결과는 문자열 대조·Docker exit code·DB 기록으로 남는다. LLM 은 그 결과를 해석할 수 있지만
  결과 값 자체를 만들지 않는다(CLAUDE.md 규칙 7).

## 피드백 · 주간 관리 · 정찰

- `feedback_links.py`(반응 버튼 서명·수집) → `feedback_weights.py`(매일 스캔 직전 가중치 조정, Python 만) → `agent_maintenance.py`(주 1회 키워드·검색어·
  제외어 조정). 셋 다 `create_profile` revision 으로 쓰고 origin 이 `feedback`·`agent` 로 갈린다. 에이전트 변경의 검증 규칙(좋아요 근거·관심 밖 반응 제외어 2편 또는 정밀도 Q 3편과 보호 검사·정밀도 제외어 주당 2개·
  Q 2편에 따른 가중치 하향·사용자 키워드 삭제 금지)은 프롬프트가 아니라 `agent_maintenance.validate` 가 강제한다 — 두 모델이 동의해도 통과 못 한다.
- `external_scout.py` — 주 1회 **검색 바깥** 정찰(GPT 웹검색) → S2 공식 제목·초록으로 신원 확인 → 발견 직전 스캔 기준 놓침 단계 → Claude 검증 →
  주간 브리프 `E` 근거. 정찰의 평가·순위는 버린다. 외부 근거만으로 키워드를 더하려면 **놓친 외부 논문 2편 이상·가중치 0.7 이하·관심 밖 반응과
  충돌 없음**(`agent_maintenance.validate`). 최종 정책은 기존 Codex 판정 단계다. `term_discovery` 는 검색 **안쪽** 사각지대 몫이다.

## 배달 (메일 · 동향 · 참고 자료 · 리뷰)

- `digest.py` · `trend_report.py` · `email_delivery.py` — ⑨ 배달.
  `digest` 는 2026-12-31 에 넷으로 나눴다(§316): `digest`(논문 카드·상태 라벨·한 통 조립) → `digest_weekly`(주간 브리프·참고 자료·꼬리말) → `digest_narrative`(동향 서술·연구 동향 상자)
  → `digest_base`(공용 글·색·칩). import 는 이 방향으로만 한다. 바깥은 계속 `digest.X` 로 쓴다. 테스트가 `digest` 에 monkeypatch 하는 이름과 그것을 부르는 함수는 `digest.py` 에 둔다 —
  다른 파일로 옮기면 patch 가 조용히 안 먹는다(`test_digest_split.py` 가 감시).
- `mail_ledger.py`(발송 회차·논문 기록) · `ops_dashboard.py`(운영 화면 자료 — 화면 `review_app` 은 그리기만) ·
  `code_ladder.py`(⑦ 코드 단계: 공식→저자 연관→제3자→유사 구현→없음, 유사 구현은 표시만) · `sota_claims.py`(논문 자체 SOTA 주장 문장만, 미검증 표시) →
  `research_frontier.py`(성능 동향 — `arxiv_tables` 표 셀 → `performance_results`(이름·값 규칙은 `test_extraction_labels.py` 가 지킨다. 거르는 규칙을 더할 때는 남겨야 할 짝도 같이 시험하고 표 전체가 아니라 열·행 단위로 거른다, §304·§306 `test_table_review_fixes.py`) → 관측 DB `frontier_store` → 프로필·날짜마다 최대 5편 `external_evidence` 외부 비교(`research_frontier.MAX_EXTERNAL_PER_DAY`),
  우열 계산 금지·"관측 범위"만) · `adoption_signals.py`(인용·공식 GitHub·HF — 성능과 섞지 않는 관측값, 판정어 없음).
- `research_assets.py`(화·목 "참고 자료" 절 — 저장소 `<data>/research_assets/` 의 config·items·sent.jsonl, 운영자만/팀 전체 `audience`. 장부의 `sent` 가 보낸 때의 내용이다 — 공유 폴더는 지금 목록이 아니라 이것을 싣는다, §306) ·
  `research_assets_collect.py`(주 1회 과업별 GitHub·HF 검색 → 공식 사실 → Claude 선정 → Python 근거 대조 → Codex 사실 대조, `run_daily_scan.sh` 가 **발송 뒤** 부른다.
  그 주가 끝났어도 안 보낸 ready 가 `max_items` 보다 적은 프로필은 매 근무일 보충한다 — 2026-11-19). 화·목 밖 1회 발송은 config `extra_days`.
  링크·라이선스·버전은 Python 이 API 값으로만 쓴다 — 모델 출력 스키마에 그 칸이 없다. 과업 목록(`tasks.json`)은 검색 키워드와 섞지 않는다(PROGRESS §271).
- `base_review.py`(격주 에이전트 기초 논문 리뷰, 2026-11-29 — 옛 '우리팀' 프로필 `team_ai_advance` 가 `schedule='base_review'` 로 받는다) ·
  `venue_grades.py`(게재처 → 정보과학회 2024 S·A, 원문 `reference/kiise_2024_venues.json`). 에이전트 메일 논문의 S2 참고문헌으로 공통 인용을 세고,
  Claude(구독 CLI)가 1쪽 정리를 쓰면 Python 이 초록과 대조한다. 정리의 "본문에서 확인할 것" 찾을 곳은 그 논문 arXiv HTML 목차의 절 제목만 쓴다
  (`fetch_sections` — 절 제목만 모델에 넣고 본문은 안 넣는다, 리다이렉트는 홉마다 arXiv 호스트 검사, conftest 가 `_http_text` 를 막는다, 2026-12-01). 연구실 과제 설명·주제·발송일·JCR Q1 학술지 목록(`jcr_q1`, 근거·확인일 필수)은
  `<data>/base_review/config.json`(커밋 밖, 저장소가 공개).
  `run_daily_scan.sh` 가 참고 자료 수집 뒤 `--due` 로 부른다 — 회차가 아니면 참고문헌만 조금 받는다. 운영 화면 주기 선택은 `SCHEDULES` 전체를 안다
  (두 값만 두면 이 프로필을 여는 순간 manual 로 덮어쓴다).
- `hot_papers.py`(이번 주 인기 논문, 2026-12-29 §309). Hugging Face Papers 최근 7일을 Python 이 직접 받아 로봇·에이전트 메일의 연구 동향 바로 아래에 하루 2편(§312), 주간 관리일에 누락 점검 표를 싣는다.
  **메일 안에서 옮겨 가는 링크(`href="#…"`)를 만들지 않는다** — Dooray 에서 누르면 Dooray 첫 화면으로 나간다. `test_no_links_that_jump_inside_the_mail` 이 감시한다.
  검색이 놓치고 지금 키워드에도 안 걸리는 논문은 주간 관리의 E 근거(`source_type=hf_papers`)가 된다. upvote 를 순위·가중치에 넣지 않는다. 게재 기록은 `<data>/mail_brief/hot/`.
- `mail_weekly.py`(새 메일 양식의 주간 브리프·참고 자료·검색 기준 구역, 2026-12-29 §307). 값은 `digest` 와 같은 dict 를 읽고 모양과 명사형 문구만 정한다.
  평문과 옛 양식(비전·형식 수정본)의 문구는 `saved_digest` 가 글자 그대로 되읽으므로 여기 맞춰 바꾸지 않는다. 정찰 단계·상태를 늘리면 `STAGE`·`STATUS` 에도 넣는다.
- `mail_brief.py`(새 메일 양식, 2026-12-23 §299 — `<data>/mail_brief/config.json` 의 `profiles` 에만, 없으면 옛 양식. 로봇·에이전트가 켜져 있다) · `brief_cards.py`(표·평가·요점, 숫자는 Python 이 원문 칸에서) ·
  `brief_figures.py`(그림은 파일이 아니라 **페이지 화면 캡처** — 파일은 뒤집혀 있을 수 있다) · `brief_trends.py`(지난 메일 글을 이어받아 달라진 문장만). 시험 발송은 `scripts/send_brief_test.py`(한 사람, 장부 안 바꿈).
  단위는 `brief_cards.percent`·`points` 가 정한다 — 표 제목의 (%) 를 모든 열에 붙이지 않는다. 그림은 cid 로 붙이고 링크 감사는 그 메일의 cid 만 통과시킨다.
  학술지 논문은 저장된 본문 글로, 본문이 없거나 카드 생성에 실패한 논문은 `_bare` 로 그린다(§310). **새 메일 안에 `digest._paper_entry_html` 을 끼우지 않는다** — 한 통에 두 모양이 섞였다.
- `pdf_figures.py`(③ 학술지 논문의 그림, 2026-12-29 §311). 받아 둔 PDF 에서 그림 설명 위의 자리를 찾아 그 부분만 그린다. PDFium 은 네이티브 코드라 **반드시 `_command` 의 bwrap 샌드박스 안에서** 돈다 —
  저장소 프로세스에서 `pypdfium2` 를 직접 import 하지 않는다. 그림만 가르지 못하면 **그 쪽 전체를 줄여 싣는다**(2026-12-29 사용자 결정 — 링크로 돌리지 않고, 잘린 그림도 싣지 않는다). 링크는 PDF 가 없거나 설명을 못 찾거나 실행이 실패한 때뿐이다. 자리 규칙을 바꾸면 저장된 학술지 PDF 전체로 다시 잘라 눈으로 본다.
- **⑨ 동향 서술은 모델이 글이 아니라 구조(JSON)를 낸다**(story-v2, 2026-10-01). `trend_report.parse_story → repair_story → render_story` 가
  흐름(같은 문제를 다루는 논문 2편 이상, body 가 근거로 부른 논문만, 흐름마다 메일 카드 논문)·주변 신호를 검증하고 소제목·제목 목록을 Python 이 쓴다.
  고정 절("눈에 띄는 것·갈래·…")을 채우라는 프롬프트로 되돌리지 않는다 — 절마다 논문을 다시 골라 이야기가 끊겼다(§200).
  **일일 메일 = 연구 흐름 + 핵심 논문(카드), 주간 관리일 메일 = 그 아래 "이번 주 브리프"**(7일 창·자리 밖 용어·외부 정찰·검색 기준 변화, §201).
  주변 신호는 카드가 아닌 논문만 — 무엇이 핵심인지는 순위 계약이 정한다. 일일 서술에 7일 증감을 다시 넣지 않는다.
