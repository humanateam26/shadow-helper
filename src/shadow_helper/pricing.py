"""생성 전 예상 크레딧.

Morphic의 모델 목록에서 2026-11-24에 읽은 Seedance 2.5 단가다. 실제 청구는 Morphic이 정하고,
생성 요청에는 이 예상값에 여유를 둔 상한(max_credits)을 함께 보내 그보다 비싸면 거절되게 한다.
"""

from __future__ import annotations

MODEL = "Seedance 2.5"

# 출력 영상 1초당 크레딧
OUTPUT_PER_SECOND = {"480p": 16, "720p": 35, "1080p": 85}
# 레퍼런스 영상 1초당 크레딧. 영상 하나당 최소 4초를 과금한다.
REF_VIDEO_PER_SECOND = {"480p": 10, "720p": 21, "1080p": 51}
REF_VIDEO_MIN_SECONDS = 4

MIN_SECONDS = 4
MAX_SECONDS = 30


def estimate(resolution: str, seconds: int, ref_video_seconds: list[float] | None = None) -> dict:
    if resolution not in OUTPUT_PER_SECOND:
        raise ValueError(f"지원하지 않는 해상도입니다: {resolution}")
    if not MIN_SECONDS <= int(seconds) <= MAX_SECONDS:
        raise ValueError(f"길이는 {MIN_SECONDS}~{MAX_SECONDS}초의 정수여야 합니다.")
    output = OUTPUT_PER_SECOND[resolution] * int(seconds)
    reference = 0
    for length in ref_video_seconds or []:
        billed = max(REF_VIDEO_MIN_SECONDS, int(-(-float(length) // 1)))  # 올림
        reference += REF_VIDEO_PER_SECOND[resolution] * billed
    return {"total": output + reference, "output": output, "reference_video": reference}


def credit_cap(estimated_total: int) -> int:
    """예상보다 조금 더 나와도 통과하되, 크게 벗어나면 거절되도록 하는 상한."""
    return int(estimated_total * 1.15) + 1
