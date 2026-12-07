"""Kiểm thử CI cho 4 đường lách RLS (câu C4 của lab Day 21).

Chạy: `python ci/rls_guard.py`             -> exit 1 nếu có vi phạm (dùng làm cổng CI cho môi trường thật)
      `python ci/rls_guard.py --selftest`  -> chạy trên DB của lab: bộ dò phải bắt ĐÚNG 3 đối tượng cố tình
                                              không an toàn do `lab.py leak` dựng sẵn, và các kiểm thử hành vi
                                              của đường an toàn phải đạt. Exit 0 nếu đúng như vậy.

Cần container `d21lab-pg` đang chạy và bảng `tx_branch` đã được `python lab.py leak` (hoặc `branch`) nạp.
Chỉ đọc catalog và chạy SELECT trong transaction; không sửa dữ liệu.
"""
from __future__ import annotations

import os
import sys

import psycopg

DSN = os.environ.get("D21_PG_DSN", "postgresql://postgres:lab@localhost:55433/lab")
TABLE = "tx_branch"
APP_ROLE = "analyst"
# Danh sách audit: role được phép BYPASSRLS/superuser. Môi trường thật phải điền danh sách đã duyệt.
BYPASS_ALLOWLIST = {"postgres"}
DEFINER_ALLOWLIST: set[str] = set()
# Các đối tượng lab cố tình dựng không an toàn, để kiểm bộ dò (chỉ dùng với --selftest)
KNOWN_UNSAFE = {
    ("view", f"{TABLE}_owner_v"),
    ("function", f"{TABLE}_nn_definer"),
    ("role", "etl_job"),
}


def connect() -> psycopg.Connection:
    # PGHOSTADDR=127.0.0.1 nếu `localhost` treo trên Docker Desktop (IPv6)
    return psycopg.connect(DSN, autocommit=True, connect_timeout=15)


# ---------------------------------------------------------------- bộ dò tĩnh (đọc catalog)
def find_views_without_invoker(conn) -> set[tuple[str, str]]:
    """Đường 2: view trên bảng có RLS mà thiếu security_invoker=true (chạy bằng quyền owner nên bỏ qua RLS)."""
    rls_tables = [r[0] for r in conn.execute(
        "SELECT relname FROM pg_class WHERE relkind='r' AND relrowsecurity AND relnamespace='public'::regnamespace")]
    bad = set()
    for name, opts, definition in conn.execute(
            "SELECT c.relname, coalesce(c.reloptions::text,''), pg_get_viewdef(c.oid) FROM pg_class c "
            "WHERE c.relkind='v' AND c.relnamespace='public'::regnamespace"):
        if any(t in definition for t in rls_tables) and "security_invoker=true" not in opts.replace(" ", ""):
            bad.add(("view", name))
    return bad


def find_definer_functions(conn) -> set[tuple[str, str]]:
    """Đường 3: hàm SECURITY DEFINER ngoài allow-list (chạy bằng quyền owner)."""
    return {("function", r[0]) for r in conn.execute(
        "SELECT proname FROM pg_proc WHERE prosecdef AND pronamespace='public'::regnamespace")
        if r[0] not in DEFINER_ALLOWLIST}


def find_bypass_roles(conn) -> set[tuple[str, str]]:
    """Đường 4: role BYPASSRLS hoặc superuser ngoài danh sách audit."""
    return {("role", r[0]) for r in conn.execute("SELECT rolname FROM pg_roles WHERE rolbypassrls OR rolsuper")
            if r[0] not in BYPASS_ALLOWLIST}


def app_role_is_safe(conn) -> bool:
    row = conn.execute("SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname=%s", (APP_ROLE,)).fetchone()
    return row is not None and not row[0] and not row[1]


def tables_without_force_rls(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT relname FROM pg_class WHERE relkind='r' AND relrowsecurity AND NOT relforcerowsecurity "
        "AND relnamespace='public'::regnamespace")]


# ---------------------------------------------------------------- kiểm thử hành vi (chạy bằng role ứng dụng)
def _first_two_branches(conn) -> tuple[int, int]:
    rows = conn.execute(f"SELECT DISTINCT branch_id FROM {TABLE} ORDER BY branch_id LIMIT 2").fetchall()
    return rows[0][0], rows[1][0]


def test_pool_no_residue(conn) -> bool:
    """Đường 1: request A đặt chi nhánh bằng SET LOCAL; connection trả về pool rồi request B (quên đặt) mượn lại
    phải thấy 0 dòng và không còn ngữ cảnh sót lại."""
    a, _ = _first_two_branches(conn)
    with conn.transaction():
        conn.execute(f"SET LOCAL ROLE {APP_ROLE}")
        conn.execute("SELECT set_config('app.branch_id', %s, true)", (str(a),))
        seen_a = conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0]
    residue = conn.execute("SELECT nullif(current_setting('app.branch_id', true), '')").fetchone()[0]
    with conn.transaction():                       # request B: cùng connection, không đặt ngữ cảnh
        conn.execute(f"SET LOCAL ROLE {APP_ROLE}")
        seen_b = conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0]
    return seen_a > 0 and residue is None and seen_b == 0


def test_safe_paths_no_foreign_rows(conn) -> bool:
    """Các đối tượng an toàn (view invoker, hàm invoker, bảng) không trả dòng chi nhánh khác."""
    a, _ = _first_two_branches(conn)
    q = conn.execute(f"SELECT emb::text FROM {TABLE} WHERE branch_id=%s LIMIT 1", (a,)).fetchone()[0]
    ok = True
    with conn.transaction():
        conn.execute(f"SET LOCAL ROLE {APP_ROLE}")
        conn.execute("SELECT set_config('app.branch_id', %s, true)", (str(a),))
        for sql, args in ((f"SELECT count(*) FILTER (WHERE branch_id<>%s) FROM {TABLE}", (a,)),
                          (f"SELECT count(*) FILTER (WHERE branch_id<>%s) FROM {TABLE}_invoker_v", (a,)),
                          (f"SELECT count(*) FILTER (WHERE branch_id<>%s) FROM {TABLE}_nn_invoker(%s::vector, 10)",
                           (a, q))):
            ok &= conn.execute(sql, args).fetchone()[0] == 0
    return ok


def main(selftest: bool) -> int:
    conn = connect()
    found = find_views_without_invoker(conn) | find_definer_functions(conn) | find_bypass_roles(conn)
    checks = {
        "app role là NOBYPASSRLS, không superuser": app_role_is_safe(conn),
        "mọi bảng có RLS đều FORCE ROW LEVEL SECURITY": not tables_without_force_rls(conn),
        "pool: không sót ngữ cảnh, request quên đặt thấy 0 dòng": test_pool_no_residue(conn),
        "đường an toàn không trả dòng chi nhánh khác": test_safe_paths_no_foreign_rows(conn),
    }
    for name, ok in checks.items():
        print(("  ✓ " if ok else "  ✗ ") + name)
    for kind, name in sorted(found):
        print(f"  ! vi phạm: {kind} {name}")
    if selftest:
        detector_ok = found == KNOWN_UNSAFE
        print(("  ✓ " if detector_ok else "  ✗ ") + f"bộ dò bắt đúng {len(KNOWN_UNSAFE)} đối tượng cố tình không an toàn"
              + ("" if detector_ok else f" (thừa: {sorted(found - KNOWN_UNSAFE)}, thiếu: {sorted(KNOWN_UNSAFE - found)})"))
        return 0 if detector_ok and all(checks.values()) else 1
    return 0 if not found and all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main("--selftest" in sys.argv))
