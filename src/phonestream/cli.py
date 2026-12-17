import argparse
import json
from .config import load
from .doctor import doctor


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("doctor")
    p.add_argument("--json", action="store_true")
    p.add_argument("--fetch-server", action="store_true")
    p.add_argument("--device")
    args = parser.parse_args()
    result = doctor(load(), args.device, args.fetch_server)
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return int(result["status"] != "completed")
