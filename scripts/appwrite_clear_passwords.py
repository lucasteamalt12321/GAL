"""Clear Appwrite Auth passwords for all GAL users.

Used after the Supabase → Appwrite cutover so nobody can sign in with the old
shared password: every account gets an empty password and must set a new one
through ``/auth/reset-password``. The page refuses once a password is set, so
this script is safe to rerun (already-empty accounts are skipped).

Usage:
    python -m scripts.appwrite_clear_passwords
    python -m scripts.appwrite_clear_passwords --apply
"""

from __future__ import annotations

import argparse
import sys

from app.services import auth_appwrite

try:
    from appwrite.exception import AppwriteException
except Exception as exc:  # pragma: no cover
    raise SystemExit(f"Appwrite SDK is required: {exc}") from exc


def clear_passwords(*, apply: bool) -> dict[str, int]:
    users = auth_appwrite.list_users(per_page=1000)["users"]
    stats = {"total": len(users), "cleared": 0, "skipped": 0, "errors": 0}
    for user in users:
        uid = str(user.get("id") or "")
        if not uid:
            stats["errors"] += 1
            continue
        try:
            if not auth_appwrite.has_password(uid):
                stats["skipped"] += 1
                continue
            if apply:
                auth_appwrite.update_user_by_id(uid, {"password": ""})
            stats["cleared"] += 1
            print(f"  [{'cleared' if apply else 'would clear'}] {uid}")
        except auth_appwrite.AppwriteAuthError as exc:
            stats["errors"] += 1
            print(f"  [error] {uid}: {str(exc)[:160]}", file=sys.stderr)
    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Clear Appwrite Auth passwords for all GAL users"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually clear passwords (default is a dry run)",
    )
    args = parser.parse_args(argv)
    try:
        stats = clear_passwords(apply=args.apply)
    except AppwriteException as exc:
        print(f"Appwrite error: {str(exc)[:300]}", file=sys.stderr)
        return 1
    mode = "applied" if args.apply else "dry-run"
    print(
        f"{mode}: total={stats['total']} cleared={stats['cleared']} "
        f"skipped={stats['skipped']} errors={stats['errors']}"
    )
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
