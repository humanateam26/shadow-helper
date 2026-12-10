"""자료 가져오기 → 전처리 → 초안 → 생성 → 채택까지 한 컷을 끝까지 돌려 본다."""

from __future__ import annotations

import pytest

from shadow_helper import fakes
from shadow_helper.service import ServiceError

PROJECT = {"morphic_project_id": "019fcfcc-0000-7000-8000-00000000000a", "morphic_project_name": "작업자 A"}


async def prepare_cut(service, scene="S17", cut=3):
    """앵커 업스케일과 블록아웃까지 끝낸 v2v 컷."""
    detail = await service.fetch_materials(scene, cut)
    anchor = next(i for i in detail["inputs"] if i["kind"] == "anchor")
    previz = next(i for i in detail["inputs"] if i["kind"] == "previz")
    await service.start_prep(scene, cut, "upscale", anchor["id"])
    await service.start_prep(scene, cut, "blockout", previz["id"])
    await service.wait_idle()
    return service.cut(scene, cut)


async def test_scenes_and_cuts_come_from_master_keyframe(service):
    scenes = await service.scenes()
    assert [s["code"] for s in scenes["scenes"]] == ["S12", "S17", "S20"]
    assert scenes["master_keyframe"]["ok"] is True

    cuts = await service.cuts("S17")
    assert [c["label"] for c in cuts["cuts"]] == ["C01", "C02", "C03", "C04", "C05"]
    assert cuts["counts"] == {"idle": 5}
    assert cuts["cuts"][2]["title"] == "창가에서 돌아본다"


async def test_fetch_materials_downloads_anchor_video_and_sheets(service):
    detail = await service.fetch_materials("S17", 3)
    kinds = sorted(i["kind"] for i in detail["inputs"])
    assert kinds == ["anchor", "previz", "sheet", "sheet"]
    anchor = next(i for i in detail["inputs"] if i["kind"] == "anchor")
    assert anchor["meta"]["width"] == 1280 and anchor["meta"]["height"] == 548
    assert detail["title"] == "창가에서 돌아본다"
    assert detail["shots"][0]["shot_size"] == "미디엄 클로즈업"
    assert detail["shots"][0]["summary"]["target_summary"]
    # 원본 영상은 그대로 쓰지 않고 블록아웃으로 바꿔 쓰므로 기본은 레퍼런스에서 빠져 있다.
    assert next(i for i in detail["inputs"] if i["kind"] == "previz")["use"] is False
    assert detail["mode_resolved"] == "i2v"

    again = await service.fetch_materials("S17", 3)
    assert len(again["inputs"]) == 4, "같은 자료를 두 번 받지 않는다"


async def test_prep_replaces_the_source_in_the_reference_list(service):
    detail = await prepare_cut(service)
    by_kind = {i["kind"]: i for i in detail["inputs"]}
    assert by_kind["anchor_upscaled"]["status"] == "ready"
    assert by_kind["anchor_upscaled"]["meta"]["width"] == 2560
    assert by_kind["anchor"]["use"] is False and by_kind["anchor_upscaled"]["use"] is True
    assert by_kind["blockout"]["meta"]["duration"] == 4.0
    assert detail["mode_resolved"] == "v2v"
    # v2v 순서: 앵커 → 캐릭터 시트 → (영상) 블록아웃
    assert [(r["tag"], r["kind"]) for r in detail["refs"]] == [
        ("@image1", "anchor_upscaled"),
        ("@image2", "sheet"),
        ("@image3", "sheet"),
        ("@video1", "blockout"),
    ]


async def test_i2v_puts_sheets_before_anchors(service):
    detail = await service.fetch_materials("S17", 1)
    assert [(r["tag"], r["kind"]) for r in detail["refs"]] == [("@image1", "sheet"), ("@image2", "sheet"), ("@image3", "anchor")]


async def test_draft_versions_keep_the_request_and_the_diff(service):
    await prepare_cut(service)
    await service.start_draft("S17", 3)
    await service.wait_idle()
    await service.start_draft("S17", 3, instruction="손 동작을 박자에 맞춰 더 빠르게")
    await service.wait_idle()
    detail = service.cut("S17", 3)
    first, second = detail["drafts"]
    assert first["version"] == 1 and first["source"] == "cli" and first["skill"] == "seedance25-v2v"
    assert "rises slowly" in first["prompt_en"] and first["prompt_ko"]
    assert second["base_version"] == 1 and second["instruction"] == "손 동작을 박자에 맞춰 더 빠르게"
    assert {"op": "-", "text": "Her hand rises slowly to her chest."} in second["diff"]
    assert {"op": "+", "text": "Her hand snaps up to her chest."} in second["diff"]

    # 대화 중인 에이전트가 직접 쓴 초안도 같은 버전 기록에 쌓인다.
    detail = service.save_draft("S17", 3, prompt_en="@image1 is the first frame. New line.", source="agent", instruction="짧게", author="claude")
    assert detail["drafts"][-1]["version"] == 3 and detail["drafts"][-1]["base_version"] == 2


async def test_generate_requires_project_confirmed_credits_then_records_the_take(service):
    await prepare_cut(service)
    await service.start_draft("S17", 3)
    await service.wait_idle()

    with pytest.raises(ServiceError, match="Morphic 프로젝트가 정해지지 않았습니다"):
        await service.start_generate("S17", 3, confirmed_credits=1)
    service.update_settings(PROJECT)

    # 720p 8초 = 280, 레퍼런스 영상 4초 = 84
    with pytest.raises(ServiceError) as wrong:
        await service.start_generate("S17", 3, confirmed_credits=1)
    assert wrong.value.extra["estimate"]["total"] == 364

    result = await service.start_generate("S17", 3, confirmed_credits=364)
    assert result["take"]["id"] == "T1" and result["take"]["status"] == "queued"
    await service.wait_idle()

    detail = service.cut("S17", 3)
    take = detail["takes"][0]
    assert take["status"] == "done" and take["credits_charged"] == 364
    assert take["project_id"] == PROJECT["morphic_project_id"]
    assert service.store.resolve("S17", 3, take["file"]).read_bytes() == fakes.clip()
    assert detail["summary"]["group"] == "review"
    # 올린 파일 이름으로 Morphic 안에서도 씬·컷을 찾을 수 있다.
    assert sorted(a["name"] for a in service.morphic.uploads) == [
        "S17_C03_anchor_upscaled_A",
        "S17_C03_blockout_A",
        "S17_C03_sheet_JIHO",
        "S17_C03_sheet_MINA",
    ]
    request = next(iter(service.morphic.generations.values()))["request"]
    assert len(request["image_asset_ids"]) == 3 and len(request["video_asset_ids"]) == 1
    assert request["max_credits"] >= 364

    # 두 번째 테이크는 이미 올린 파일을 다시 올리지 않는다.
    await service.start_generate("S17", 3, confirmed_credits=364)
    await service.wait_idle()
    assert len(service.morphic.uploads) == 4

    picked = service.pick("S17", 3, "T2")
    assert picked["summary"]["group"] == "picked"
    service.memo("S17", 3, "T1", "손 동작이 느림")
    log = service.log()
    assert [r["take"] for r in log["rows"]] == ["T2", "T1"]
    assert log["summary"] == {
        "count": 2,
        "by_mode": {"v2v": 2, "i2v": 0},
        "credits_charged": 728,
        "credits_final": 0,
        "credits_pending": 0,
        "picked": 1,
        "failed": 0,
        "credits_per_pick": 728,
    }
    assert service.header()["credits_today"] == 728


async def test_daily_limit_blocks_generation(service):
    await prepare_cut(service)
    await service.start_draft("S17", 3)
    await service.wait_idle()
    service.update_settings({**PROJECT, "daily_credit_limit": 500})
    await service.start_generate("S17", 3, confirmed_credits=364)
    await service.wait_idle()
    with pytest.raises(ServiceError, match="하루 한도 500"):
        await service.start_generate("S17", 3, confirmed_credits=364)


async def test_changed_references_after_the_draft_need_a_second_look(service):
    await prepare_cut(service)
    await service.start_draft("S17", 3)
    await service.wait_idle()
    service.update_settings(PROJECT)
    sheet = next(i for i in service.cut("S17", 3)["inputs"] if i["kind"] == "sheet")
    service.update_input("S17", 3, sheet["id"], use=False)
    with pytest.raises(ServiceError) as changed:
        await service.start_generate("S17", 3, confirmed_credits=364)
    assert changed.value.extra == {"refs_changed": True}


async def test_a_draft_for_another_shot_brings_back_its_own_shots(service):
    """샷마다 초안을 따로 만들고 오가며 생성한다. 다른 샷으로 옮겨 간 뒤 앞 샷의 초안을 고쳐 저장하거나 생성해도
    그 초안의 샷·레퍼런스 번호를 쓴다(S87, 2026-12-10: 409로 막혀 켜고 끄기를 손으로 되돌려야 했다)."""
    service.update_settings(PROJECT)
    await service.fetch_materials("S12", 1)
    service.edit_shots("S12", 1, use={"A": True, "B": False, "C": False})
    a = service.save_draft("S12", 1, prompt_en="shot A", source="manual")["drafts"][-1]
    service.edit_shots("S12", 1, use={"A": False, "B": True, "C": False})
    b = service.save_draft("S12", 1, prompt_en="shot B", source="manual")["drafts"][-1]
    assert a["refs"] != b["refs"]

    fixed = service.save_draft("S12", 1, prompt_en="shot A, fixed", base_version=a["version"], source="manual")["drafts"][-1]
    assert fixed["refs"] == a["refs"], "B가 켜진 채 A 초안을 고쳐도 A의 구성을 기록한다"
    again = service.save_draft("S12", 1, prompt_en="shot B, fixed", base_version=b["version"], source="manual")["drafts"][-1]
    assert again["refs"] == b["refs"], "같은 샷이면 지금 구성 그대로"

    total = service.estimate("S12", 1)["total"]
    started = await service.start_generate("S12", 1, confirmed_credits=total, draft_version=fixed["version"])
    await service.wait_idle()
    take = next(t for t in service.cut("S12", 1)["takes"] if t["id"] == started["take"]["id"])
    assert take["refs"] == a["refs"] and [c["label"] for c in take["covers"]] == ["A"]
    assert [s["label"] for s in service.cut("S12", 1)["shots"] if s.get("use") is not False] == ["A"], "켜고 끄기도 A로 돌아와 있다"


async def test_failed_generation_is_recorded_without_charge(make_service):
    service = make_service(morphic_client=fakes.FakeMorphic(polls=1, fail=True))
    await prepare_cut(service)
    await service.start_draft("S17", 3)
    await service.wait_idle()
    service.update_settings(PROJECT)
    await service.start_generate("S17", 3, confirmed_credits=364)
    await service.wait_idle()
    detail = service.cut("S17", 3)
    assert detail["takes"][0]["status"] == "failed"
    assert detail["takes"][0]["error"] == "모델이 요청을 처리하지 못했습니다."
    assert detail["takes"][0]["credits_charged"] == 0
    assert detail["summary"]["group"] == "fail"
    with pytest.raises(ServiceError, match="완료된 테이크만"):
        service.pick("S17", 3, "T1")


async def test_agent_cannot_switch_the_morphic_project_alone(service):
    service.update_settings(PROJECT)
    result = service.update_settings({"morphic_project_id": "other", "morphic_project_name": "작업자 B"}, from_agent=True)
    assert result["morphic_project_name"] == "작업자 A"
    assert result["pending_project"]["name"] == "작업자 B"
    confirmed = service.settings.confirm_pending_project(True)
    assert confirmed["morphic_project_name"] == "작업자 B" and confirmed["pending_project"] is None


async def test_unfinished_work_is_picked_up_after_restart(make_service):
    service = make_service()
    await prepare_cut(service)
    await service.start_draft("S17", 3)
    await service.wait_idle()
    service.update_settings(PROJECT)

    def interrupt(data):
        data["takes"].append(
            {"id": "T1", "created_at": "2026-11-24T10:00:00+09:00", "status": "queued", "generation_id": None, "prompt_en": "x", "credits_estimated": 364}
        )

    service.store.mutate("S17", 3, interrupt)
    restarted = make_service()
    await restarted.resume_pending()
    take = restarted.cut("S17", 3)["takes"][0]
    assert take["status"] == "failed" and "과금되지 않았습니다" in take["error"]


async def test_refetch_turns_off_superseded_anchors_and_never_reuses_input_numbers(make_service):
    """master-keyframe에서 앵커샷이 새 판으로 바뀐 뒤 다시 가져오면 옛 판은 꺼지고, 지운 입력의 번호(파일 이름)는 다시 쓰지 않는다."""
    import httpx

    base = fakes.mk_transport()
    replaced = {"on": False}
    new_id = 999_999_001

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if replaced["on"] and path == f"/api/v1/artifacts/{new_id}/content":
            return httpx.Response(200, content=fakes.make_png(1280, 548, fakes.TONES[0], 0.7), headers={"content-type": "image/png"})
        response = base.handle_request(request)
        if replaced["on"] and path == "/api/v1/variations/S17-C03-A/artifacts":
            response.read()
            body = response.json()
            body["current_qc_artifact_id"] = new_id
            return httpx.Response(200, json=body)
        return response

    service = make_service(mk_transport=httpx.MockTransport(handler))
    first = await service.fetch_materials("S17", 3)
    old_anchor = next(i for i in first["inputs"] if i["kind"] == "anchor")
    assert old_anchor["url"].split("?")[1].startswith("v="), "파일 주소에 버전 표시가 붙어 브라우저가 옛 그림을 쓰지 않는다"

    # 작업자가 맨 끝 번호의 시트를 지운 뒤 master-keyframe 쪽 앵커샷이 새 판으로 바뀌었다.
    sheet = max((i for i in first["inputs"] if i["kind"] == "sheet"), key=lambda i: int(i["id"][2:]))
    service.update_input("S17", 3, sheet["id"], remove=True)
    replaced["on"] = True
    again = await service.fetch_materials("S17", 3)

    anchors = [i for i in again["inputs"] if i["kind"] == "anchor"]
    old, new = anchors[0], anchors[1]
    assert old["id"] == old_anchor["id"] and old["use"] is False and old["superseded"] is True
    assert new["use"] is True and new["source_ref"] == f"mk:artifact:{new_id}"
    kept = {i["id"] for i in first["inputs"]} - {sheet["id"]}
    added = [i for i in again["inputs"] if i["id"] not in kept]
    highest = max(int(i["id"][2:]) for i in first["inputs"])
    assert added and all(int(i["id"][2:]) > highest for i in added), "지운 입력의 번호를 다시 쓰지 않는다"
    assert len({i["file"] for i in again["inputs"]}) == len(again["inputs"])

    # 작업자가 옛 판을 다시 켜면, 다음에 또 가져와도 끄지 않는다.
    service.update_input("S17", 3, old["id"], use=True)
    third = await service.fetch_materials("S17", 3)
    assert next(i for i in third["inputs"] if i["id"] == old["id"])["use"] is True
