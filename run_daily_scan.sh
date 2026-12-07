#!/bin/bash
# run_daily_scan.sh — cron이 매일 부르는 진입점.
#
# run_profile_scan.py --all 을 실행해 등록된 프로필 전체를 스캔하고
# 다이제스트를 DB에 저장한다(research_profile.save_digest — review_app.py
# "리서치 프로필" 탭이 그 값을 그대로 읽어 보여준다).
#
# --send 로 프로필마다 그 프로필의 수신자에게 다이제스트를 보낸다(M8,
# 2026-08-28). 논문이 0편인 날도 보낸다 — 매일 오는 메일 자체가 "파이프라인이
# 살아 있다"는 증거라서, 외부 dead-man's switch 를 안 붙인 지금 그 역할을
# 대신한다. 메일이 안 온 날은 "새 논문이 없었다"가 아니라 "무언가 고장났다"로
# 읽어야 한다(docs/TRIAL_CHECKLIST.md 의 (a) 항목이 이 전제 위에 서 있다).
#
# 로그는 logs/daily_scan.log 에 계속 이어붙인다 — crontab 자체 로그(보통
# 안 보이게 묻힘)와 별개로, 사람이 tail -f 로 바로 확인할 수 있게. 프로필
# 하나가 실패해도 scan_all_profiles()가 나머지를 계속 처리하므로(2026-08-24,
# run_profile_scan.py 참고) 이 스크립트가 중간에 죽을 일은 거의 없다.
#
# 중복 실행 방지(M8, 2026-08-28): Gemini 가 막힌 날은 프로필 하나가 몇 시간씩
# 걸릴 수 있어서(§8 미해결 14번) 다음 주기와 겹칠 수 있다. 겹치면 같은 논문에
# LLM 을 두 번 태우고 무료 한도를 낭비하며, ⑦ 재현이 같은 arxiv_id 로 동시에
# 도는 상황도 생긴다. **중복 실행이 아니라 스킵이 안전하다** — 어차피 다음
# 날 새 주기가 온다.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
mkdir -p logs

# cron 의 PATH 는 `/usr/bin:/bin` 뿐이라 사용자 도구(gh 등)를 못 찾는다 — 2026-09-16 실측에서 ⑦ 저장소 검색이 하루치 내내
# "No such file or directory: 'gh'" 로 실패했다(메일은 정상 발송). 사용자 bin 을 앞에 붙인다.
export PATH="$HOME/.local/bin:$PATH"
# 파이썬 출력을 바로 로그에 쓴다(2026-10-16). 파일로 돌리면 블록 버퍼라, 실행이 중간에 죽으면(그날 WSL 이 09:56 에 꺼졌다)
# 마지막 몇십 초가 버퍼째 사라져 어디서 멈췄는지 알 수 없었다.
export PYTHONUNBUFFERED=1
# 열린 파일 한도를 Windows 작업으로 띄운 실행과 같은 10240 으로 올린다(2026-11-02). cron 데몬의 soft 한도는 1024 다(/proc/<cron>/limits 실측) —
# 10/23 05:00(cron)·10/30 10:30(점검이 cron 아래서 띄운 재실행) 두 번 "Errno 24 Too many open files" 로 로봇·비전 팀원 일부가 메일을 못 받았다.
# 원인은 `with sqlite3.connect() as con` 이 연결을 닫지 않아 GC 전까지 기술자가 쌓이는 것이다(Codex 조사 task-mvyjmkwy: _deliver 한 번에 +535,
# 기본 GC·한도 1024 에서 1,021번째 연결이 실패). 연결을 닫는 근본 수정 전까지의 완화다. 올리지 못해도(hard 한도) 그대로 돈다.
ulimit -n 10240 2>/dev/null || true

LOCKFILE="logs/daily_scan.lock"

{
    # flock 은 파일 디스크립터에 락을 건다. 스크립트가 어떻게 끝나든(정상 종료,
    # kill, 크래시) 프로세스가 사라지면 커널이 fd 를 닫으며 락도 자동으로
    # 풀린다 — 락 파일을 지우는 정리 코드가 따로 필요 없고, 죽은 프로세스가
    # 락을 영구히 물고 있는 사고도 안 난다.
    exec 9>"$LOCKFILE"
    if ! flock -n 9; then
        echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) 스킵 — 이전 실행이 아직 진행 중 ==="
        exit 0
    fi

    # 주말·공휴일에는 쉰다(2026-09-20 사용자 결정). arXiv 주말 신규가 거의 없고(8/29~31 실측: cs.CV 0편)
    # 읽지 않는 메일이 그날을 대표할 이유가 없다. **건너뛴 날의 논문은 사라지지 않는다** — 검색 창은
    # 달력이 아니라 지난 실행에서 이어받는 델타라(`research_profile.next_since`) 다음 근무일 스캔이 그 사이를 덮는다.
    #
    # **판정이 실패하면 돌린다.** 달력을 못 읽어서 메일이 안 가는 것보다 한 번 더 가는 게 낫다(규칙 6).
    # 그래서 `|| echo run` 으로 받는다 — 파이썬이 죽어도 "run" 이 된다.
    # 판정이 실패하면 **옛 규칙**으로 물러난다(2026-09-20 Codex 재검토): 그냥 `run` 으로 떨어뜨리면
    # 달력이 죽은 월요일에 주간 관리가 통째로 생략된다 — 메일은 나가지만 키워드는 한 주 안 바뀐다.
    # 폴백에서만 셸이 요일을 센다. 정상 경로는 `work_calendar` 하나이고 테스트가 그걸 실행한다.
    DAY_KIND="$(.venv/bin/python -m work_calendar 2>/dev/null || \
        { [ "$(TZ=Asia/Seoul date +%u)" = "1" ] && echo weekly || echo run; })"
    if [ "$DAY_KIND" = "skip" ]; then
        WHY="$(.venv/bin/python -c 'import work_calendar as w; print(w.skip_reason() or "")' 2>/dev/null || true)"
        echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) 건너뜀 — ${WHY:-쉬는 날} ==="
        exit 0
    fi

    echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) 시작 (pid $$) ==="
    # --max-pages 를 기본 10(=후보 500편 상한)에서 30 으로 올린다. 상한에
    # 닿으면 run_status 가 'partial' 로 남고, next_since 가 'done' 일 때만
    # 커서를 전진시키므로 **창이 영원히 안 넘어간다**. 2026-08-31 핵심
    # 키워드를 12→26 개로 넓히면서 후보 수가 상한을 넘길 여지가 생겨
    # 여유를 뒀다(후보가 적으면 페이지를 다 안 받으므로 비용은 그대로다).
    # **그 주 첫 근무일**이면 주간 관리(키워드 조정)를 먼저 돌리고 바로 이어서 일일 스캔을 한다
    # (2026-09-19 사용자 결정). 그전에는 금요일 17:00 에 따로 돌았다 — 그러면 금요일에 바꾼
    # 키워드가 주말(arXiv 신규가 거의 없는 이틀)을 헛돌고 월요일에야 효과를 본다. 같은 락 안에서
    # 순서대로 도니 두 작업이 겹칠 일도 없다. 실패해도 일일 스캔은 그대로 진행한다(규칙 6).
    #
    # "월요일"로 못 박지 않는 이유(2026-09-20): 월요일이 공휴일인 주가 실제로 있다(2026-10-05 개천절
    # 대체 휴일). 고정이면 그 주는 키워드 조정이 통째로 건너뛴다 — 그 주 첫 근무일이 그 자리를 받는다.
    if [ "$DAY_KIND" = "weekly" ]; then
        echo "--- 그 주 첫 근무일: 주간 관리 먼저"
        .venv/bin/python db_retention.py --apply > logs/retention_last.json || echo "  [주간] DB 정리 실패(무시)"
        .venv/bin/python agent_maintenance.py || echo "  [주간] 에이전트 실패(무시)"
        echo "$(TZ=Asia/Seoul date +%G-W%V)" > logs/weekly_agent.stamp
    else
        # **따라잡기**(2026-10-01 사용자 결정): 그 주 주간 관리가 실패했거나 그날 아예 못 돌았으면(PC 꺼짐 등) **바로 다음
        # 근무일 아침에 한 번** 미완료 프로필만 다시 한다 — 9/28 실패가 그 주 키워드 조정을 통째로 비웠다. 그 밖의 날·할 일이
        # 없는 날은 모델을 안 부르고 바로 끝난다(판정은 `agent_maintenance.catch_up_targets`). 실패해도 일일 스캔은 그대로 간다(규칙 6).
        .venv/bin/python agent_maintenance.py --catch-up || echo "  [주간 따라잡기] 실패(무시)"
    fi

    .venv/bin/python run_profile_scan.py --all --send --max-pages 30
    status=$?
    echo "=== $(date -u +%Y-%m-%dT%H:%M:%SZ) 종료 (exit $status) ==="

    # 보낸 회차를 공유 연구 지식 폴더(~/research-hub, 커밋 밖 · 비공개)로 내보낸다(2026-12-07, research_hub.py). 과제 개발 세션이 열 때 밀린 회차를 읽는다.
    # 폴더가 없으면 건너뛰고, 실패해도 체인은 이어진다(규칙 6). 네트워크 · 모델 없음 — 몇 초.
    timeout --kill-after=10 120 .venv/bin/python research_hub.py || echo "  [공유 폴더] 내보내기 실패(무시)"
    # 같은 폴더의 과제 상태로 참고 자료 과업 후보를 주 1회 만들고(사람이 고른 것만 적용), 과제의 논문 사용 기록을 모은다(2026-12-07, hub_proposals.py).
    # 메일에는 안 싣는다. 실패해도 체인은 이어진다(규칙 6). Python 이 540초 안에 스스로 끝낸다(CLI 자식 정리) — 셸 600초는 마지막 안전판.
    timeout --kill-after=10 600 .venv/bin/python hub_proposals.py run || echo "  [공유 폴더] 과업 후보·집계 실패(무시)"

    # 화·목 "참고 자료" 수집(2026-11-02 사용자 지시 — 수동 시범이 아무도 안 돌려 10/29 를 통째로 놓쳤다). 메일을 늦추지 않게 **발송 뒤**,
    # 같은 락 안에서 돈다(재실행과 겹치지 않게). 매 근무일 부르지만 그 주가 이미 끝났으면 수집기가 네트워크·모델 없이 바로 끝난다 —
    # 주 첫 근무일에 실패하면 다음 근무일이 자동으로 다시 한다. 그 주가 끝났어도 재고가 메일 한 번 치(max_items)보다 적은 프로필은
    # 그날 보충한다(2026-11-19 — 주 1회 공급이 화·목 수요보다 적어 에이전트 메일의 절이 빠졌다). 스캔 종료코드·종료 줄은 바꾸지 않는다(점검·보고가 그 줄을 읽는다).
    timeout --kill-after=30 2700 .venv/bin/python research_assets_collect.py || echo "  [참고 자료] 수집 실패·시간 초과(무시)"

    # 격주 에이전트 기초 논문 리뷰(2026-11-29 사용자 결정, base_review.py). 발송 회차가 아니면 참고문헌만 조금 더 받고 끝난다.
    # 첫 발송일(설정 schedule.first_date)을 정하기 전에는 아무것도 보내지 않는다. 실패해도 체인은 이어진다(규칙 6).
    timeout --kill-after=30 3000 .venv/bin/python base_review.py --due || echo "  [기초 논문] 실패·시간 초과(무시)"
} >> logs/daily_scan.log 2>&1

# 실행 직후에 스스로 보고서를 남긴다 — 보고가 "그때 누가 붙어 있었는가"에
# 의존하면 안 된다. logs/morning_report.txt 는 몇 시간 뒤에 열어봐도 그대로다.
# 로그 블록 **밖**에서 부른다: 위 블록이 닫히면서 종료 표시까지 다 기록된
# 뒤라야 보고서가 그 실행을 완결된 것으로 읽는다.
#
# 보고서 생성 실패가 스캔의 성패를 덮으면 안 되므로 `|| true` 는 유지한다 —
# 아래에서 스캔의 종료코드로 끝낸다.
.venv/bin/python scripts/morning_report.py > /dev/null 2>&1 || true

# **스캔의 종료코드로 끝낸다**(2026-09-07, ⑨). 그전에는 status 를 로그에만
# 찍고 마지막 줄이 `|| true` 라 **항상 0 으로 끝났다** — cron 은 실패한 날과
# 성공한 날을 구분할 방법이 없었고, 바깥에서 붙일 수 있는 감시(메일 알림,
# healthchecks.io 같은 무료 dead-man's switch)도 이 신호가 없으면 못 붙는다.
#
# 락 스킵 경로는 위에서 `exit 0` 으로 이미 끝난다 — 겹쳐서 건너뛴 것은
# 고장이 아니므로 성공으로 보고하는 게 맞다.
exit "${status:-1}"
