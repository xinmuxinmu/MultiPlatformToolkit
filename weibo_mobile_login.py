"""HTTP-only mobile QR login. Scan the PNG with the Weibo app yourself."""
import argparse
import base64
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from modules.signin.mobile_login import MobileQrLogin


def main(argv=None):
    parser = argparse.ArgumentParser(description="获取微博官方二维码，核验并保存当前账号的手机版 Cookie")
    parser.add_argument("--qr-output", type=Path, default=Path(__file__).resolve().parent /
                        "data" / "diagnostics" / "weibo_mobile_login_qr.png",
                        help="二维码 PNG 的输出路径；用微博 App 扫码，不会打开浏览器或窗口")
    args = parser.parse_args(argv)
    manager = MobileQrLogin()
    last = None
    wrote_qr = False
    try:
        manager.start()
        while True:
            state = manager.snapshot()
            if state["qr"] and not wrote_qr:
                args.qr_output.parent.mkdir(parents=True, exist_ok=True)
                args.qr_output.write_bytes(base64.b64decode(state["qr"].split(",", 1)[1], validate=True))
                wrote_qr = True
                print(f"二维码已写入：{args.qr_output.resolve()}", flush=True)
            if state["stage"] != last:
                print(state["msg"], flush=True)
                last = state["stage"]
            if state["stage"] == "success":
                return 0
            if state["stage"] in {"error", "cancelled"}:
                return 2
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("已取消扫码登录", flush=True)
        return 130
    finally:
        manager.cancel()
        if wrote_qr:
            args.qr_output.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
