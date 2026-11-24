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
    assert (estimate["exact"], estimate["total"]) == (True, 40 * 6) and estimate["max_credits"] == pricing.credit_cap(240)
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
