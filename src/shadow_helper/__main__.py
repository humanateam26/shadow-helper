"""앱 실행: `shadow-helper` 또는 `python -m shadow_helper`."""

from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser

from . import ports


def build_service(port: int, demo: bool):
    from . import paths
    from .service import Service
    from .settings import Settings

    if not demo:
        return Service(Settings(), port=port)

    # 데모: 실제 설정과 기록을 건드리지 않도록 따로 둔 폴더를 쓰고, 세 서비스는 가짜로 대신한다.
    from . import fakes

    home = paths.home_dir() / "demo"
    os.environ["SHADOW_HELPER_HOME"] = str(home)
    settings = Settings(home / "settings.json")
    settings.update(
        {
            "mk_url": "http://master-keyframe.demo",
            "d3d_url": "http://depth-your-3d.demo",
            "work_dir": str(home / "work"),
            "scenario_dir": "",  # 팀 공유 드라이브의 실제 시나리오를 읽지 않는다
        }
    )
    return Service(
        settings,
        port=port,
        mk_transport=fakes.mk_transport(),
        d3d_transport=fakes.d3d_transport(),
        morphic_client=fakes.FakeMorphic(polls=4, delay_s=2.0),
        cli_runner=fakes.demo_cli_runner,
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="shadow-helper", description="SHADOW Helper 로컬 앱")
    parser.add_argument(
        "--port", type=int, default=None, help=f"포트. 주지 않으면 {ports.RANGE[0]}~{ports.RANGE[-1]} 중 비어 있는 것을 쓴다"
    )
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않는다")
    parser.add_argument("--demo", action="store_true", help="서비스 없이 예시 데이터로 실행한다 (크레딧을 쓰지 않는다)")
    args = parser.parse_args()

    fixed = args.port or (int(os.environ["SHADOW_HELPER_PORT"]) if os.environ.get("SHADOW_HELPER_PORT") else None)
    label = "SHADOW Helper" + (" (데모)" if args.demo else "")
    if fixed:
        port = fixed
        if port not in ports.RANGE:
            print(f"알림: {port}번 포트에서는 Morphic 로그인이 되지 않습니다(등록된 포트 {ports.RANGE[0]}~{ports.RANGE[-1]}).")
    else:
        # 이미 켜져 있으면 둘째로 켜지 않는다(Morphic 생성 확인을 둘이 같이 하게 된다). 그 화면만 열어 준다.
        running = ports.find_running(demo=args.demo)
        if running:
            url = f"http://127.0.0.1:{running}/"
            print(f"{label}이(가) 이미 켜져 있습니다: {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return
        port = ports.pick()
        if port is None:
            print(f"{ports.RANGE[0]}~{ports.RANGE[-1]}번 포트를 모두 다른 프로그램이 쓰고 있어 켜지 못했습니다. 그중 하나를 끄고 다시 실행해 주세요.")
            sys.exit(1)
        if port != ports.DEFAULT:
            print(f"알림: {ports.DEFAULT}번 포트를 다른 프로그램이 쓰고 있어 {port}번으로 켭니다.")

    import uvicorn

    from .api import create_app

    service = build_service(port, args.demo)
    # CLI 버전 확인은 몇 초 걸린다. 화면이 기다리지 않게 미리 돌려 둔다.
    threading.Thread(target=service.detect_clis, daemon=True).start()
    app = create_app(service)
    url = f"http://127.0.0.1:{port}/"
    print(f"{label}: {url}")
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    # 데모는 build_service가 설정 폴더를 따로 두므로 기록도 그쪽에 남는다(MCP 어댑터가 데모에 붙지 않는다).
    ports.write(port)
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        ports.clear(port)


if __name__ == "__main__":
    main()
