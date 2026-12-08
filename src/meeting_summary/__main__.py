"""실행: python -m meeting_summary [--host 0.0.0.0] [--port 8000]"""

from __future__ import annotations

import argparse
import logging


def main() -> None:
    ap = argparse.ArgumentParser(description="AI 회의록 서버")
    ap.add_argument("--host", default="127.0.0.1", help="휴대폰(Tailscale)에서 접속하려면 0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    import uvicorn

    from .server import create_app

    uvicorn.run(create_app(), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
