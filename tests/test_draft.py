"""Seedance 2.5 Draft: 480p 미리보기로 빠르게 만들고, 마음에 들면 14일 안에 같은 영상을 1080p로 완성한다.

완성 단가는 Morphic 모델 목록에 없다. 처음엔 1080p 새 생성 단가(초당 85)를 상한으로 확인받고 max_credits로 보내며,
한 번 완성하면 실제 청구액으로 초당 단가를 배워 그다음부터 그 값으로 예상한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from shadow_helper import pricing
from shadow_helper.service import ServiceError

PROJECT = {"morphic_project_id": "019fcfcc-0000-7000-8000-00000000000a", "morphic_project_name": "작업자 A"}


async def make_draft_take(service, cut: int = 1) -> dict:
    service.update_settings(PROJECT)
    await service.fetch_materials("S12", cut)
    service.save_draft("S12", cut, prompt_en="@image1 is the first frame.", source="manual", seconds=6)
    estimate = service.estimate("S12", cut, "1080p", 6, draft=True)
    assert (estimate["resolution"], estimate["model"], estimate["total"]) == ("480p", "Seedance 2.5 Draft", 16 * 6), "드래프트는 480p 고정, 일반 480p와 같은 값"
    started = await service.start_generate("S12", cut, confirmed_credits=estimate["total"], seconds=6, draft_mode=True, force_refs=True)
    await service.wait_idle()
    return next(t for t in service.cut("S12", cut)["takes"] if t["id"] == started["take"]["id"])


async def test_a_draft_take_can_be_finished_at_1080p(service):
    take = await make_draft_take(service)
    request = next(iter(service.morphic.generations.values()))["request"]
    assert request["model"] == "Seedance 2.5 Draft" and request["resolution"] == "480p"
    assert take["draft"] is True and take["status"] == "done" and take["can_finalize"] is True
    assert take["final_days_left"] == 14

    first = service.finalize_estimate("S12", 1, take["id"])
    assert (first["exact"], first["total"], first["max_credits"]) == (False, 85 * 6, 85 * 6), "단가를 모르면 1080p 새 생성 단가를 상한으로"
    with pytest.raises(ServiceError) as wrong:
        await service.start_finalize("S12", 1, take["id"], confirmed_credits=100)
    assert wrong.value.status == 409 and "상한" in str(wrong.value)

    await service.start_finalize("S12", 1, take["id"], confirmed_credits=first["total"])
    await service.wait_idle()
    done = next(t for t in service.cut("S12", 1)["takes"] if t["id"] == take["id"])
    assert done["final"]["status"] == "done" and done["final"]["credits_charged"] == 40 * 6
    assert done["file"].endswith("_1080p.mp4") and done["draft_file"] == take["file"] and done["resolution"] == "1080p"
    assert done["can_finalize"] is False
    import json

    assert "_1080p.mp4" in json.dumps(service.reel("S12"), ensure_ascii=False), "이어보기도 1080p 영상을 쓴다"
    with pytest.raises(ServiceError):
        await service.start_finalize("S12", 1, take["id"], confirmed_credits=first["total"])

    # 실제 청구액(초당 40)을 배워 다음 완성부터는 그 값으로 예상한다
    assert service.settings.get("final_credits_per_second") == 40
    second = await make_draft_take(service, 2)
    estimate = service.finalize_estimate("S12", 2, second["id"])
    assert (estimate["exact"], estimate["total"]) == (True, 40 * 6) and estimate["max_credits"] == 240, "상한은 확인한 금액 그대로"
    assert service._spent_today() == 16 * 6 * 2 + 40 * 6, "드래프트 두 번 + 완성 한 번"


async def test_only_unexpired_draft_takes_can_be_finished(service):
    take = await make_draft_take(service)
    past = (datetime.now().astimezone() - timedelta(days=1)).isoformat(timespec="seconds")
    service._patch_take("S12", 1, take["id"], {"final_expires_at": past})
    assert next(t for t in service.cut("S12", 1)["takes"] if t["id"] == take["id"])["can_finalize"] is False
    with pytest.raises(ServiceError) as expired:
        service.finalize_estimate("S12", 1, take["id"])
    assert "기한" in str(expired.value)

    service.save_draft("S12", 1, prompt_en="@image1 is the first frame.", source="manual", seconds=6)
    total = service.estimate("S12", 1, "480p", 6)["total"]
    normal = await service.start_generate("S12", 1, confirmed_credits=total, resolution="480p", seconds=6, force_refs=True)
    await service.wait_idle()
    assert next(t for t in service.cut("S12", 1)["takes"] if t["id"] == normal["take"]["id"])["model"] == "Seedance 2.5"
    with pytest.raises(ServiceError) as not_draft:
        service.finalize_estimate("S12", 1, normal["take"]["id"])
    assert "드래프트로 만든 테이크가 아닙니다" in str(not_draft.value)


async def test_a_finish_in_progress_resumes_after_restart(make_service):
    service = make_service()
    take = await make_draft_take(service)
    estimate = service.finalize_estimate("S12", 1, take["id"])
    started = await service.morphic.finalize_draft(asset_id=take["asset_id"], project_id=take["project_id"], max_credits=estimate["max_credits"])
    final = {"status": "running", "stage": "Morphic 1080p 완성 중", "created_at": take["created_at"], "generation_id": started["generation_id"],
             "idempotency_key": "k", "credits_estimated": estimate["total"], "credits_exact": False, "max_credits": estimate["max_credits"],
             "credits_charged": None, "file": None, "error": None, "finished_at": None}
    service._patch_take("S12", 1, take["id"], {"final": final})

    restarted = make_service(morphic_client=service.morphic)
    assert await restarted.resume_pending() == 1
    await restarted.wait_idle()
    done = next(t for t in restarted.cut("S12", 1)["takes"] if t["id"] == take["id"])
    assert done["final"]["status"] == "done" and done["file"].endswith("_1080p.mp4")



async def test_a_refusal_over_the_cap_teaches_the_real_price(service):
    """실제 완성 가격이 처음 상한(1080p 새 생성 단가)보다 조금 비쌌다(2026-11-24: 15초 1,279 > 1,275). Morphic은 과금 없이
    거절하며 가격을 알려 준다. 그 가격으로 단가를 배워, 다시 누르면 실제 가격으로 확인받고 완성된다."""
    from shadow_helper import pricing

    assert pricing.quoted_price("Refused before charging: priced at 1279 credits, above the 1275 credits max_credits leaves for it.") == 1279
    assert pricing.finalize_estimate(15, round(1279 / 15, 6))["total"] == 1279, "배운 단가의 반올림 오차로 1이 더 붙지 않는다"

    take = await make_draft_take(service)
    service.morphic.final_quote = 512  # 6초에 1080p 새 생성 단가(510)보다 조금 비싸다
    first = service.finalize_estimate("S12", 1, take["id"])
    assert (first["exact"], first["total"]) == (False, 510)
    await service.start_finalize("S12", 1, take["id"], confirmed_credits=510)
    await service.wait_idle()
    failed = next(t for t in service.cut("S12", 1)["takes"] if t["id"] == take["id"])["final"]
    assert failed["status"] == "failed" and failed["credits_charged"] == 0
    assert "실제 가격 512 크레딧" in failed["error"] and "Refused" not in failed["error"], "한국어로 안내한다"

    again = service.finalize_estimate("S12", 1, take["id"])
    assert (again["exact"], again["total"]) == (True, 512)
    await service.start_finalize("S12", 1, take["id"], confirmed_credits=512)
    await service.wait_idle()
    assert next(t for t in service.cut("S12", 1)["takes"] if t["id"] == take["id"])["final"]["status"] == "done"


async def test_the_cap_is_the_confirmed_amount_and_a_refusal_teaches_the_price(service):
    """상한(max_credits)은 작업자가 확인한 금액과 같다. 실제 가격이 더 높으면 Morphic이 과금 없이 거절하고 가격을
    알려 준다. 같은 조건의 다음 예상은 그 가격이 되고, 다시 확인받으면 생성된다."""
    service.update_settings(PROJECT)
    await service.fetch_materials("S12", 1)
    service.save_draft("S12", 1, prompt_en="@image1 is the first frame.", source="manual", seconds=6)
    first = service.estimate("S12", 1, "480p", 6)
    assert (first["total"], first["quoted"]) == (96, False)

    service.morphic.generate_quote = 100
    started = await service.start_generate("S12", 1, confirmed_credits=96, resolution="480p", seconds=6, force_refs=True)
    await service.wait_idle()
    take = next(t for t in service.cut("S12", 1)["takes"] if t["id"] == started["take"]["id"])
    assert take["status"] == "failed" and take["credits_charged"] == 0
    assert "실제 가격 100 크레딧" in take["error"] and "Refused" not in take["error"]

    again = service.estimate("S12", 1, "480p", 6)
    assert (again["total"], again["quoted"]) == (100, True)
    assert service.estimate("S12", 1, "480p", 7)["quoted"] is False, "다른 조건(길이)에는 쓰지 않는다"
    started = await service.start_generate("S12", 1, confirmed_credits=100, resolution="480p", seconds=6, force_refs=True)
    await service.wait_idle()
    assert next(t for t in service.cut("S12", 1)["takes"] if t["id"] == started["take"]["id"])["status"] == "done"
    request = list(service.morphic.generations.values())[-1]["request"]
    assert request["max_credits"] == 100, "상한은 확인한 금액 그대로 보낸다"



async def test_history_counts_the_1080p_finish_too(service):
    """전체 기록의 사용 크레딧에 드래프트 1080p 완성이 빠져 화면 위 "오늘"과 달랐다(2026-11-24, 5,027 차이)."""
    take = await make_draft_take(service)
    total = service.finalize_estimate("S12", 1, take["id"])["total"]
    await service.start_finalize("S12", 1, take["id"], confirmed_credits=total)
    await service.wait_idle()
    log = service.log()
    row = next(r for r in log["rows"] if r["take"] == take["id"])
    assert (row["credits_charged"], row["final_credits"], row["credits_total"]) == (96, 240, 336)
    assert log["summary"]["credits_charged"] == 336 and log["summary"]["credits_final"] == 240
    assert log["summary"]["credits_charged"] == service._spent_today(), "전체 기록과 화면 위 오늘 사용량이 같다"
    assert service.cut("S12", 1)["summary"]["credits"] == 336


async def test_the_cut_card_says_finishing_not_writing_while_finalizing(service):
    """드래프트를 1080p로 완성하는 동안 씬 보드 카드가 "프롬프트 작성 중"으로 보였다(2026-11-24)."""
    take = await make_draft_take(service)
    service._patch_take("S12", 1, take["id"], {"final": {"status": "running", "credits_estimated": 510}})
    service._activities["fin"] = {"id": "fin", "kind": "generate", "scene": "S12", "cut": "C01", "status": "running"}
    summary = (await service.cuts("S12"))["cuts"][0]
    assert (summary["group"], summary["status"], summary["steps"]["generate"]) == ("running", "1080p 완성 중", "running")

    service._patch_take("S12", 1, take["id"], {"final": None})
    service._activities["fin"]["status"] = "done"
    service._activities["draft"] = {"id": "draft", "kind": "draft", "scene": "S12", "cut": "C01", "status": "running"}
    assert (await service.cuts("S12"))["cuts"][0]["status"] == "프롬프트 작성 중"
