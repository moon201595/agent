# 키워드 전면 점검 (2026-12-22, 제안 단계 · 운영 미적용)

## 1. 진단

- 순위 쏠림
  - 11/22 이후 로봇 메일 105편 중 105편이 `vision-language-action` 적중, 에이전트 메일 105편 중 78편이 `agent harness` 적중
  - 최상위 가중치 한 단어가 본문 5자리를 모두 차지하는 구조(순위 1순위가 가중치 계층)
- 제조 키워드 부재
  - 에이전트 핵심 키워드 54개에 제조 · 설비 · 가전 낱말 없음(도메인 목록에만 있고 도메인은 동점 처리용)
  - 9/23 이후 후보에 들어온 에이전트 + manufacturing 73편, 발송 0편
  - 로봇도 같은 양상: 실패 복구 29편 중 2편, TAMP 14편 중 0편, PDDL 9편 중 0편 발송
- 수집 공백
  - arXiv 최근 90일 표본(키워드별 최신 40편, 동반어 있는 것만, 마지막 스캔 뒤 논문 제외) 대비 수집률
  - 제조 70/136, 에이전트 신뢰성 179/247, 스마트홈 29/45, 로봇 403/539
  - 표본에 무관한 논문도 섞여 있어 재현율이 아니라 공백의 크기를 가늠하는 값

## 2. 최종안

| 구분 | 에이전트(54 → 58개) | 로봇(47 → 52개) |
|---|---|---|
| 1순위 1.4 | smart manufacturing, flexible manufacturing, manufacturing operation, manufacturing decision, manufacturing event log, agentic manufacturing, manufacturing agent, shop floor, industrial agent, industrial automation, smart factory, programmable logic controller, predictive maintenance, fault diagnosis, production scheduling, industrial control system, industrial maintenance, prognostics and health management, CNC machining | failure detection, failure recovery, failure prediction, runtime monitoring, runtime monitor, task and motion planning, PDDL |
| 2순위 1.2 | agent harness(유지), runtime enforcement, runtime verification, agent reliability | vision-language-action(1.84에서 하향), world action model, robot-use agents, robot task planning, real-to-sim-to-real, skill composition, replanning, dexterous grasping, robotic assembly, industrial robot |
| 1.0 | smart home, home appliance, agent memory(1.2에서 하향) | robotic grasping |
| 하향 | coding agent 0.85 → 0.6 | |
| 제외 | agentic RL, agentic reinforcement learning, agent-to-agent, agent interoperability, context folding, tool retrieval, tool-integrated reasoning, Agent Distillation, latent communication, GUI agent, GUI grounding, web agent, computer use agent, function calling, World Action Model, deep research agent, agentic manipulation, LLM-as-a-judge, world models, agent planning | AGV, autonomous mobile robot, neuromorphic, spatial intelligence, spatial reasoning, robot navigation, residual reinforcement learning, human-in-the-loop reinforcement learning |

- arXiv 질의 수는 두 프로필 모두 3개 그대로(질의당 20단어 상한)
- 제외 28개 중 18개는 9/16 사용자 요청 · 승인으로 넣은 단어(에이전트 12, 로봇 6), 10개는 주간 에이전트가 넣은 단어
  - 최초 프로필의 단어는 제외하지 않음, 18개는 사용자 승인이 있어야 제외
- S2 시드 교체 후보
  - 에이전트 `agentic AI` → `LLM agent manufacturing`: 상위 20편 중 관련 16편, 그중 이미 모은 것 3편
  - 로봇 `precision insertion` → `robot failure recovery`: 상위 20편 중 조작 관련 11편, 그중 이미 모은 것 5편
  - 관련 여부는 Claude 가 제목 · 초록으로 판단, 2026년 전체 대상이라 하루 신규 편수는 미실측

## 3. 적용할 때 같이 고칠 것

- 반응 기준선
  - VLA 는 예전 반응 신호(+0.34)가 남아 가중치만 1.2 로 적으면 하루 0.1씩 1.54 까지 복귀
  - 그 상태로 재생하면 로봇 50편 중 50편이 다시 VLA, `feedback_weight_base` 를 0.86 으로 같이 낮춰야 1.2 유지
  - `agent harness` 는 +0.079 라 1.279, 같은 1.2 구간이라 영향 없음
- 동반어 조건
  - 제조 단어는 LLM · agentic · AI agent · MCP 등이 같이 있을 때만, 로봇 감독 단어는 로봇 · 조작 · VLA 등이 같이 있을 때만 적중 처리
  - `profile_scoring._POLYSEMY_GUARDS` 코드 변경 → 시험 추가, `RANK_POLICY_VERSION` 상향 필요
  - 조건을 `agent` 까지 넓히면 강화학습 multi-agent 논문이 섞임(에이전트 직결 42/50, 스마트팩토리 통신 스케줄링 등)

## 4. 재생 결과(최근 스캔 10회의 실제 후보, 하루 5편)

| 안 | 에이전트 직결 | 로봇 직결 | 비고 |
|---|---|---|---|
| 넓은 단어(manufacturing 등) | 45/50 | 47/47 | 한 주제 독점이 다른 독점으로 교체 |
| 모두 같은 계층 | 12/50 | 3/50 | 바꾼 효과 거의 없음 |
| 최종안 | 30/50 | 28/50 | harness 21편, VLA 24편 공존 |

- 직결은 새로 넣거나 올린 키워드에 적중한 논문이라는 뜻이고 좋은 논문이라는 판정이 아님
- 앞쪽 날짜에 몰림: 마지막 5회만 보면 에이전트 9/25, 로봇 10/25
- 새 단어로 더 찾아올 논문은 재생에 없음(실제 편수 미실측)

## 5. 근거와 한계

- 기능 근거: 두 과제의 공개 가능한 주제, 강의 노트, 외부 조사(제조 에이전트 · 가전 · Physical AI)
- 자료: `data/keyword_audit_2026-12-22/`(커밋 밖) — `probe.py` arXiv 편수, `gap.py` 수집 공백, `final2.py` 목록, `sim5.py` 재생, `sim_final2.txt` 결과
- 비전 프로필은 이번 점검 대상 아님
- Codex 검토 없음

## 6. 에이전트 목록 수정안 (같은 날, "제조 특화가 지나치다"는 사용자 지적 반영 — 2절의 에이전트 열보다 우선)

- 맨 위 1.4 (19 → 8개)
  - industrial agent, industrial automation, predictive maintenance, fault diagnosis, industrial maintenance, smart manufacturing, agentic manufacturing, manufacturing agent
  - 공장 전용 · 지나치게 좁은 11개(PLC, CNC, shop floor, production scheduling 등)는 넣지 않음
- 다음 1.2
  - 에이전트 동향: agent harness, agent reliability, agent evaluation, agent memory, agent skill, agent orchestration, agent safety, context engineering, runtime enforcement, runtime verification
  - 가전: smart home, home appliance
- 분야별 사용(arXiv 90일, 키워드별 최신 40편까지, 초록 낱말로 분류 · 중복 집계)
  - fault diagnosis 40편: 제조 1, 전력 3, 차량 · 항공 4, 화학 3, 가전 · 건물 1, 분류 안 됨 28
  - predictive maintenance 22편: 제조 8, 차량 · 항공 4, 전력 2, 가전 · 건물 0
  - smart manufacturing 7/7, smart factory 5/5 가 제조
- 재생(스캔 10회, 50편)
  - **정정(같은 날)**: 아래 산업 19편은 재생을 시작할 때 밀려 있던 산업 논문이 한꺼번에 나온 값. 11/03 ~ 12/22 발송 33회로 다시 재면 165편 중 32편(7절 최종 목록은 30편), 하루 1편 정도

| 배치 | 산업 | harness | 그 밖의 동향 | 가전 |
|---|---|---|---|---|
| 2절 안(19개 맨 위) | 27 | 21 | 2 | - |
| 8개 맨 위 + 나머지 그대로 | 19 | 28 | 3 | - |
| 산업 8 · 동향 9 를 같은 맨 위 | 3 | 2 | 45 | - |
| **수정안** | 19 | 13 | 17 | 1 |

- 산업 논문의 하루 편수 5, 5, 4, 0, 0, 3, 0, 0, 2, 0 — 고르게 나뉘지 않음(순위에 자리 배분이 없음)
- 스크립트 `mix.py` · `mix2.py` · `field.py`(커밋 밖)

## 7. 백테스트 뒤 최종 목록 (같은 날, 2절 · 6절보다 우선)

결과 전체는 `docs/EVAL_keywords_2026-12-22.md`.

- 에이전트 54 → 50개
  - 6절에서 바꾼 것: agent benchmark 1.2, agent skill 1.0, 컴퓨터 조작 단어 3개(computer use agent, GUI agent, web agent) 제외 취소
  - 산업 단어의 동반어에서 "foundation model" 삭제(시계열 기반 모델 논문이 들어옴)
- 로봇 47 → 56개
  - 2절에서 바꾼 것: policy failure · execution failure · error recovery · failure diagnosis 를 1.4 로 추가(로봇 낱말 동반 조건)
  - robot-use agents 는 1.2 유지. 1.4 로 올리면 최근 3주 55편 중 32편을 차지
  - PDDL 은 로봇 낱말이나 LLM 이 같이 있을 때만
- 제외 25개 가운데 15개는 9/16 사용자 승인 단어, 10개는 주간 에이전트가 넣은 단어
- 3절의 함께 고칠 것(VLA 반응 기준선 0.86, 동반어 조건 코드와 시험, `RANK_POLICY_VERSION`)은 그대로 필요
- 키워드로 안 되는 것
  - 밖에서 많이 읽힌 논문은 따로 발송 1회당 2편 칸을 두는 안(EVAL 7절)
