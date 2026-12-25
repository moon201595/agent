# 일일 스캔 · 주간 관리 운행

`AGENTS.md` 가 2026-12-24 에 나눈 상세다(그전에는 매 세션 통째로 읽혔다). 금지·안전 규칙은 `AGENTS.md`·`CLAUDE.md` 에 있고 충돌하면 그쪽이 우선한다.
스케줄·cron·프로필 순서·주간 관리(`run_daily_scan.sh`·`run_profile_scan.py`·`agent_maintenance.py`·`work_calendar.py`)를 고치거나 아침 실행을 조사할 때 읽는다.

## 일일 스캔

- 일일 스캔(cron 진입점): `./run_daily_scan.sh` — **월~금 05:00 KST, 주말·한국 공휴일은 쉰다**(2026-09-20 사용자 결정).
  판정은 `work_calendar.day_kind()` 하나이고 셸은 그 한 낱말(`skip`·`weekly`·`run`)만 읽는다 — 셸에서 요일을 세면
  그 판정을 테스트가 실행해 볼 수 없다. **판정이 실패하면 돌린다**(`|| echo run`) — 달력을 못 읽어 메일이 안 가는 것보다
  한 번 더 가는 게 낫다. 건너뛴 날의 논문은 안 사라진다: arXiv 검색 창이 달력이 아니라 지난 실행을 이어받는다(최대 14일, S2 는 늘 최근 21일 — `research_profile.search_start`, S2 탐색 시드는 가장 오래 못 부른 것부터 `s2_delta.longest_waiting_first`, §298). 로그는 `logs/daily_scan.log`.
- **Windows 작업 스케줄러에도 같은 작업이 있다**(`paper-harness\daily-scan` 매일 05:00, XML 은 `%USERPROFILE%\paper-harness-tasks\`).
  PC 가 절전이면 WSL cron 은 그 시각을 건너뛴다(2026-09-15 실측) — Windows 작업은 깨어나는 즉시 실행(StartWhenAvailable)하고
  꺼진 WSL 도 켠다. `WakeToRun=true` 를 켰다(2026-09-18, XML 로 확인). 둘이 겹치면 flock·주차 표지가 한 번만 돌게 한다.
  같은 날 순차 재실행은 발송 장부가 막는다(05:00 KST 운영일·프로필별 성공 회차, 2026-10-06).
  지우기: `schtasks.exe /Delete /TN "paper-harness\daily-scan" /F`.
  **루트 폴더의 옛 `\paper-harness daily scan`(8/29, 콘솔 창을 띄움)이 같이 돌다가 창이 닫히며 10/30 스캔을 죽였다** — 사용자가 지웠다(2026-11-02 확인).
  같은 시각 작업이 둘이면 먼저 락을 잡은 쪽이 이긴다 — 새로 만들 때 `schtasks /Query /FO LIST | grep paper-harness` 로 하나뿐인지 본다.
  옛 `paper-harness\weekly-agent`(금 17:00)는 2026-09-19 에 **지웠다** — 주간 관리가 월요일 체인으로 옮겼는데 그게 살아 있으면
  금요일에도 따로 돌아 설계와 실제 운행이 갈린다. 전원 쪽은 `powercfg /QUERY SCHEME_CURRENT SUB_SLEEP RTCWAKE` 가 AC·DC 모두 1(Enable)이다(2026-09-19 실측).
- **cron 으로 뜬 실행은 열린 파일 soft 한도가 1024 다**(2026-11-02 실측, Windows 작업은 10240). SQLite 연결이 GC 전까지 안 닫혀 10/23·10/30 에 Errno 24 로
  메일 일부가 빠졌다. `run_daily_scan.sh` 가 맨 앞에서 `ulimit -n 10240` 으로 올린다(완화). 근본 수정은 같은 날 했다(연결을 닫는 규약, 아래 코드 스타일) —
  ulimit 줄은 방어로 남긴다(PROGRESS §272).
- **아침 프로필 순서는 고정이다** — 우리팀 → 에이전트 → 로봇 → 비전(`run_profile_scan.DAILY_ORDER`, 2026-11-06 사용자 결정. 우리팀은 2026-11-29 에
  기초 논문 리뷰로 바뀌어 일일 스캔에서 빠졌다 — 순서 목록에 남아 있어도 daily 프로필만 돈다). 그날 첫 arXiv 요청이 429 를
  맞기 쉬워 맨 앞 프로필만 arXiv 를 잃었다(그전 가나다순 맨 앞 team_agent). 첫 바퀴에서 arXiv 가 통째로 실패한 프로필은 S2·요약·발송 전에 멈추고
  다른 프로필 뒤에 한 번 더 돈다(`scan_search.ARXIV_DEFER`, PROGRESS §275) — 그날은 그 프로필 메일이 맨 뒤로 간다.

## 주간 관리

- **주간 관리가 실패하거나 못 돌면 바로 다음 근무일 아침에 한 번만 다시 한다**(`agent_maintenance --catch-up`, 2026-10-01 §202) —
  실패 행은 다시 잡히고 끝난 상태·applying 은 안 잡힌다. 그보다 늦으면 다음 주간 관리를 기다린다(사용자 결정).
- **주간 관리는 "월요일"이 아니라 그 주 첫 근무일**(`work_calendar.is_weekly_day`)이다 — 월요일이 공휴일인 주가
  실제로 있다(2026-10-05 개천절 대체 휴일). 고정이면 그 주 키워드 조정이 통째로 건너뛴다.
- **주간 관리는 기초 논문 리뷰 프로필을 뺀 모든 프로필에, 일일 스캔은 `schedule='daily'` 프로필에만 돈다.** `agent_maintenance.run_week`·
  따라잡기·외부 정찰은 `list_adaptive_profiles(db)`(`schedule='base_review'` 만 뺌), `scan_all_profiles` 는 `list_profiles(db, schedule="daily")` 다.
  `manual` 프로필을 만들면 **메일은 안 가는데 키워드는 매주 자동으로 바뀐다**(2026-09-20 확인). 지금 daily 는 에이전트·로봇·비전 셋이다(2026-11-29).
- 주간 작업에는 **따로 된 cron 이 없다**(2026-09-19). `db_retention`(백업 뒤 정리) → `agent_maintenance`(헤드리스 Claude 제안 →
  Codex 판정 → Python 검증·적용)는 `run_daily_scan.sh` 가 **월요일(KST)에 일일 스캔보다 먼저** 같은 flock 안에서 돌린다 —
  그래야 바꾼 키워드가 그날 아침 검색에 바로 쓰인다(금요일에 바꾸면 신규가 거의 없는 주말을 헛돈다). 실패해도 스캔은 이어진다(규칙 6).
  `./run_weekly_agent.sh` 는 손으로 돌릴 때만 쓴다(로그 `logs/weekly_agent.log`). 모델 없이 브리프만: `.venv/bin/python agent_maintenance.py --brief-only`.
