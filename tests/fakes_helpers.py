"""여러 테스트가 같이 쓰는 가짜 CLI."""

from __future__ import annotations

from shadow_helper import clis, fakes


class RecordingCli:
    """부를 때마다 받은 것을 남기고, 대화 ID를 돌려주는 가짜 CLI."""

    def __init__(self, *, fail_resume: bool = False, added: int = 50_000, window: int = 0):
        self.calls: list[dict] = []
        self.fail_resume = fail_resume
        self.added = added  # 초안 하나마다 대화가 커지는 양
        self.window = window  # 모델의 대화 한도. 0이면 모름
        self.count = 0
        self.sizes: dict[str, int] = {}

    def __call__(self, cli: str, prompt: str, **options) -> clis.RunResult:
        self.calls.append({"cli": cli, "prompt": prompt, **options})
        if options.get("session") and self.fail_resume:
            raise clis.CliError("No conversation found with session ID")
        self.count += 1
        session = options.get("session") or f"session-{self.count}"
        self.sizes[session] = self.sizes.get(session, 0) + self.added
        text = fakes.DEMO_OUTPUT.format(seconds=8, lead="@image1 is the first frame.", hand="Her hand rises.", hand_ko="천천히")
        return clis.RunResult(
            text=text, elapsed_s=0.0, command=[cli], session=session, context_tokens=self.sizes[session], context_window=self.window
        )
