"""⑨ `digest` 네 파일의 경계 감시(2026-12-31 분할) — import 방향과 monkeypatch 자리. 네트워크 미사용."""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).parent
ORDER = ["digest_base", "digest_narrative", "digest_weekly", "digest"]      # 앞의 것은 뒤의 것을 import 하지 않는다


def _tree(name: str) -> ast.Module:
    return ast.parse((ROOT / f"{name}.py").read_text(encoding="utf-8"))


def test_imports_go_one_way():
    """이 테스트가 잡는 것: 아래 파일이 위 파일을 import 하는 것(순환). 함수 안 import 도 본다."""
    for i, name in enumerate(ORDER):
        used = {n.module for n in ast.walk(_tree(name)) if isinstance(n, ast.ImportFrom)}
        used |= {a.name for n in ast.walk(_tree(name)) if isinstance(n, ast.Import) for a in n.names}
        assert not used & set(ORDER[i:]), name


def test_patched_names_and_their_callers_stay_in_digest():
    """이 테스트가 잡는 것: 테스트가 `digest` 에 덮어쓰는 이름이나 그것을 부르는 함수를 다른 파일로 옮기는 것.

    함수는 자기 파일의 전역에서 이름을 찾는다. 옮긴 뒤에는 `monkeypatch.setattr(digest, …)` 가 오류 없이 지나가고 진짜 함수가 불린다."""
    # 덮어쓰는 꼴이 여럿이다 — `setattr(digest, "이름")`, 이름 목록을 도는 반복문, `scan_deliver.digest` 경유, "digest.이름" 문자열.
    # 꼴마다 식을 두면 빠지므로(Codex 검토 2026-12-31) 테스트가 따옴표 안에 적은 함수 이름을 모두 덮어쓰는 것으로 본다.
    quoted = set()
    for path in ROOT.glob("test_*.py"):
        if path.name != Path(__file__).name:
            quoted |= set(re.findall(r"""["'](?:\w+\.)*(\w+)["']""", path.read_text(encoding="utf-8")))
    functions = {name: {n.name for n in _tree(name).body if isinstance(n, ast.FunctionDef)} for name in ORDER}
    own, patched = functions["digest"], quoted & set().union(*functions.values())
    assert {"summary_sections", "repro_label"} <= patched            # 찾는 식이 깨지면 아래가 빈 채로 통과한다
    assert patched <= own
    for name in ORDER[:-1]:
        read = {n.id for n in ast.walk(_tree(name)) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        assert not patched & read, name
