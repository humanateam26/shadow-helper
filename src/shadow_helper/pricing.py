"""생성 전 예상 크레딧.

Morphic의 모델 목록에서 2026-11-24에 읽은 Seedance 2.5 단가다. 실제 청구는 Morphic이 정하고,
생성 요청에는 작업자가 확인한 금액을 그대로 상한(max_credits)으로 보내 그보다 비싸면 과금 없이 거절되게 한다.
"""

from __future__ import annotations

import math
import re

MODEL = "Seedance 2.5"
# 빠른 480p 미리보기. 같은 영상을 14일 안에 1080p로 완성할 수 있다(Morphic finalize_video_draft).
# 480p 단가는 일반 Seedance 2.5의 480p와 같다(2026-11-24 Morphic 목록).
MODEL_DRAFT = "Seedance 2.5 Draft"
DRAFT_RESOLUTION = "480p"
DRAFT_FINAL_DAYS = 14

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


def credit_cap(confirmed_total: int) -> int:
    """Morphic에 보내는 상한(max_credits): 작업자가 확인한 금액과 같다(2026-11-24 작업자 결정, 전에는 115%+1).
    실제 가격이 1크레딧이라도 넘으면 Morphic이 과금 없이 거절하고 가격을 알려 준다. 앱은 그 가격을 기억해
    다시 확인받는다(quoted_price, service._remember_quote)."""
    return int(confirmed_total)


# 드래프트를 1080p로 완성하는 값은 Morphic 모델 목록에 없다(시작할 때 청구액을 알려 준다). 처음에는 1080p로 새로
# 생성하는 단가를 상한으로 보여 주고 그 값을 max_credits로 보내 넘으면 거절되게 한다. 한 번 완성하면 실제 청구액에서
# 초당 값을 배워(설정 final_credits_per_second) 그때부터는 그 값으로 예상한다.
FINAL_CAP_PER_SECOND = OUTPUT_PER_SECOND["1080p"]


def finalize_estimate(seconds: int, learned_per_second: float = 0.0) -> dict:
    seconds = int(seconds)
    if learned_per_second and learned_per_second > 0:
        total = math.ceil(round(learned_per_second * seconds, 2))  # 올림. 배운 단가의 반올림 오차(1279.000005)로 1이 더 붙지 않게
        return {"total": total, "exact": True, "per_second": learned_per_second, "max_credits": credit_cap(total), "seconds": seconds}
    total = FINAL_CAP_PER_SECOND * seconds
    return {"total": total, "exact": False, "per_second": FINAL_CAP_PER_SECOND, "max_credits": total, "seconds": seconds}


_QUOTE = re.compile(r"priced at\s+([\d,.]+)\s+credits", re.IGNORECASE)


def quoted_price(message: str) -> float | None:
    """Morphic이 상한(max_credits)보다 비싸 거절할 때 알려 준 실제 가격.
    예: "Refused before charging: priced at 1279 credits, above the 1275 credits max_credits leaves for it."
    """
    match = _QUOTE.search(message or "")
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


def quote_key(model: str, resolution: str, seconds: int, ref_video_seconds: list[float] | None = None) -> str:
    """Morphic이 알려 준 실제 가격을 기억하는 조건. 레퍼런스 영상은 과금 단위(올림한 초)로 적는다."""
    videos = ",".join(str(max(REF_VIDEO_MIN_SECONDS, int(-(-float(v) // 1)))) for v in ref_video_seconds or [])
    return f"{model}|{resolution}|{int(seconds)}|{videos}"

