#!/usr/bin/env python3
"""管理 Upstash 上的 Promo Code（建立／列出／兌換紀錄）。

用法：
  python ai/tools/promo_admin.py create WELCOME5 --credits 5
  python ai/tools/promo_admin.py create LIMITED100 --credits 100 --max-uses 10 --days 30
  python ai/tools/promo_admin.py list
  python ai/tools/promo_admin.py redemptions
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

AI_DIR = Path(__file__).resolve().parent.parent
if str(AI_DIR) not in sys.path:
    sys.path.insert(0, str(AI_DIR))

from liuyao_ai import promo  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Promo Code 管理工具")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="建立或更新優惠碼")
    create.add_argument("code")
    create.add_argument("--credits", type=int, required=True)
    create.add_argument("--max-uses", type=int, default=0, help="0 = 不限")
    create.add_argument("--days", type=int, default=0, help="0 = 不過期")
    create.add_argument("--inactive", action="store_true")
    create.add_argument("--admin-only", action="store_true", help="只允許管理員兌換")

    sub.add_parser("seed", help="建立內建 ADMINZHIJI50 / FOLLOW5")
    sub.add_parser("list", help="列出優惠碼")
    sub.add_parser("redemptions", help="最近兌換紀錄")

    get = sub.add_parser("get", help="查看單一優惠碼")
    get.add_argument("code")

    args = parser.parse_args()
    if not promo.available():
        print("請先設定 UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN（或在本機使用 SQLite fallback）")
        return 1

    if args.command == "create":
        expires_at = int(time.time()) + args.days * 86400 if args.days > 0 else 0
        item = promo.upsert_code(
            args.code,
            credits=args.credits,
            max_uses=args.max_uses,
            active=not args.inactive,
            expires_at=expires_at,
            admin_only=args.admin_only,
        )
        print(item)
        return 0

    if args.command == "seed":
        for item in promo.seed_defaults():
            print(item)
        return 0

    if args.command == "list":
        for item in promo.list_codes():
            print(item)
        return 0

    if args.command == "redemptions":
        for item in promo.recent_redemptions(50):
            print(item)
        return 0

    if args.command == "get":
        print(promo.get_code(args.code))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
