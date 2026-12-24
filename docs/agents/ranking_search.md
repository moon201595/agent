# 순위 · 키워드 매처 · 검색의 함정

`AGENTS.md` 가 2026-12-24 에 나눈 상세다(그전에는 매 세션 통째로 읽혔다). 금지·안전 규칙은 `AGENTS.md`·`CLAUDE.md` 에 있고 충돌하면 그쪽이 우선한다.
`profile_scoring`·`research_profile`·`scan_search`·`s2_delta`·`term_hygiene`·`term_discovery`·`selection` 을 고치기 전에 읽는다. 전부 실제로 틀렸던 것이다.

## 순위 계약

- **순위는 가중합이 아니라 튜플이다**(2026-09-11, v2 2026-09-16). `profile_scoring.rank_key` 가
  `(계층, 3일 날짜 띠, -개념 폭, -날짜, -도메인, 키)` 로 정하고 `priority` 는 설명 필드다. 띠의 기준은 그 스캔의 가장 최신 후보이고(절대 달력 아님),
  폭은 문자열이 아니라 **개념**(robot/robotic·LLM/LLM-based 변형은 하나)으로 센다 — `rank-tuple-v2+match-v4+band0.1+dateband3+anchor3`(2026-12-23 기준). 선정 경로에 합산
  재정렬(MMR·자리 상한·문지기)을 다시 붙이면 계약이 깨진다 — `test_rank_contract.py` 가 감시한다.
- **본문 확보 여부는 관련성이 아니다**(2026-09-11 개정). 그전에는 "초록만 있는 논문이 본문 있는
  논문의 자리를 먹지 않게" 링크 유무로 내용 자리를 갈랐다(`_eligible_for_content`, 2026-09-06 실측:
  저널 OA 링크 20편 중 6편만 실제로 열렸다). 그런데 그 문지기가 **상위 관련 논문을 하위 논문 뒤로**
  보내 "관련성 계층 우선" 계약을 깼다. 초록 정리 경로(§8-41)가 생겨 원래 걱정(자리만 먹고 처리 실패)이
  사라졌으므로 문지기를 뺐다(docs/ASTRA_PLAN_2026-09-10.md §5.5, PROGRESS §8-86). 지금도 유효한 절반은
  이것이다 — **본문 확보 실패를 링크 존재로 판단하면 안 된다. 받아본 결과를 믿는다.**

## 키워드 매처 · 용어 후보

- **키워드 매처는 낱말 사이에 공백·하이픈류·언더스코어·슬래시·괄호만 허용한다**(match-v2, 2026-09-12).
  그전엔 통째 escape 라 "large language model (LLM) agents"·"vision--language models"·"MVTec-AD" 를
  놓쳤다 — 1.0 계층 키워드가 가장 흔한 표기를 못 잡고 있었다. 넓히고 싶어도 `\W+`·`.*` 로 가지
  않는다(사이에 다른 낱말이 끼면 다른 뜻이다). 지금 정책 버전은 `research_profile.RANK_POLICY_VERSION`.
  마지막 낱말 복수는 -s/-es 에 더해 자음 뒤 -y 의 -ies 도 같은 말로 본다(match-v3, 2026-11-02 — 그전엔 "robot policies" 를 못 잡아 주간 관리가
  근거 있는 상향을 거절했다, PROGRESS §273). 매처 뜻을 바꾸면 `RANK_POLICY_VERSION` 을 올린다 — 건강 점검은 새 버전이 14회·14일 찰 때까지 판정을 쉰다.
  같은 말의 약어는 `profile_scoring.NOTATIONS` 가 맡는다(match-v4, 2026-12-23, §298 — VLA 논문 12% 가 초록에 약어만 써서 계층을 잃었다). 검색 질의도 같은 표로 약어를 보낸다.
- **묶음 키워드 `맥락 + 낱말`**(match-v4, §298) — `VLA + pruning` 은 두 말이 다 있어야 걸린다. **순위에만 쓰고 검색·S2 시드·arXiv 지문에는 안 들어간다**(`scan_search.searchable`).
  묶음의 앞이 `robot policy` 이면 VLA·world action model·visuomotor policy 계열 전체로 읽는다(혼자 쓰면 글자 그대로). 주간 관리는 묶음의 가중치만 조정하고 새로 만들지 못한다.
- **용어 후보 필터는 정확 토큰 일치가 아니다**(2026-09-13, §8-108·109). 후보 생성은 `term_hygiene.ngrams`(문장 경계·
  `reject_reason`·우산어) 하나이고 두 소비자(`trend_report.emerging_terms` · `term_discovery.discover`)가 같이 쓴다(2026-09-14 통일; `rule_advisor` 는 2026-09-16 삭제). 판정용 정규화
  (하이픈 분리·단수화)와 표시 문자열을 가르고, **낱말 목록(any-token)과 담화 구절, 우산어(all-token)를 합치지
  않는다** — `state` 를 낱말 목록에 넣으면 `state estimation` 이 죽고(실제로 죽어 있었다), 우산어를 any 로 바꾸면
  `world model` 이 죽는다. 새 금지어는 재생 픽스처에서 실제로 올라온 것만 넣는다(whack-a-mole 금지).

## arXiv 질의

- **arXiv 는 OR 항이 많은 질의를 못 받는다**(2026-09-16 실측). 키워드 47개 질의 하나는 36초 뒤 503, 24개씩 둘은 10·15초에 200. `scan_search` 가
  `ARXIV_TERMS_PER_QUERY`(20)개씩 갈라 던지고 합친다 — 프로필 키워드를 늘릴 때 이 상한을 없애거나 `_arxiv_query_from_core_topics` 하나로 되돌리지 않는다.
