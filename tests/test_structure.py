"""작업자가 짜는 샷 구성: master-keyframe의 컷·샷은 출발점일 뿐이다."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shadow_helper import fakes, prompts, structure
from shadow_helper.service import ServiceError

PROJECT = {"morphic_project_id": "019fcfcc-0000-7000-8000-00000000000a", "morphic_project_name": "작업자 A"}


async def generate(service, scene: str, cut: int) -> dict:
    """지금 샷 구성 그대로 한 번 생성하고 끝난 테이크를 돌려준다."""
    service.update_settings(PROJECT)
    service.save_draft(scene, cut, prompt_en="@image1 is the first frame.", source="manual")
    total = service.estimate(scene, cut)["total"]
    started = await service.start_generate(scene, cut, confirmed_credits=total, force_refs=True)
    await service.wait_idle()
    return next(t for t in service.cut(scene, cut)["takes"] if t["id"] == started["take"]["id"])


def anchors(detail: dict) -> list[str]:
    return [r["title"] for r in detail["refs"] if r["kind"].startswith("anchor")]


async def test_a_cut_starts_with_the_shots_of_master_keyframe(service):
    detail = await service.fetch_materials("S12", 1)
    assert [(s["label"], s["own"], s["use"]) for s in detail["shots"]] == [("A", True, True), ("B", True, True), ("C", True, True)]
    assert len(anchors(detail)) == 3 and detail["next_covers"] == "C01"


async def test_shots_of_one_cut_can_be_made_and_picked_separately(service):
    await service.fetch_materials("S12", 1)
    only_a = service.edit_shots("S12", 1, use={"B": False, "C": False})
    assert len(anchors(only_a)) == 1 and only_a["next_covers"] == "C01 A"
    first = await generate(service, "S12", 1)
    assert first["covers_text"] == "C01 A"

    service.edit_shots("S12", 1, use={"A": False, "B": True, "C": True})
    second = await generate(service, "S12", 1)
    assert second["covers_text"] == "C01 B·C"

    service.pick("S12", 1, first["id"])
    both = service.pick("S12", 1, second["id"])
    assert both["picked"] == ["T1", "T2"], "담은 샷이 겹치지 않으면 함께 채택된다"

    # 샷 A를 다시 만들어 채택하면 샷 A의 채택본만 바뀐다.
    service.edit_shots("S12", 1, use={"A": True, "B": False, "C": False})
    third = await generate(service, "S12", 1)
    swapped = service.pick("S12", 1, third["id"])
    assert swapped["picked"] == ["T2", "T3"] and swapped["pick_replaced"] == ["T1"]

    exported = service.export_scene("S12")
    assert [(f["name"], f["take"]) for f in exported["files"]] == [("S12_C01A.mp4", "T3"), ("S12_C01BC.mp4", "T2")]


async def test_last_shot_of_one_cut_and_first_shot_of_the_next_become_one_take(service):
    await service.fetch_materials("S17", 1)
    detail = await service.import_shot("S17", 1, from_cut=2, from_shot="A")
    assert [(s["label"], s["from"]) for s in detail["shots"]] == [("A", None), ("C02-A", "C02 샷 A")]
    assert len(anchors(detail)) == 2 and "C02 샷 A" in anchors(detail)[1]
    # 프롬프트를 쓰는 쪽에도 두 컷의 콘티가 순서대로 간다.
    request = service.brief("S17", 1)["request"]
    assert "여러 컷의 샷을 한 영상으로 잇는다: C01 샷 A → C02 샷 A" in request
    assert "- 샷 C02-A [원래 C02의 샷 A]" in request

    take = await generate(service, "S17", 1)
    assert take["covers_text"] == "C01 A + C02 A"
    service.pick("S17", 1, take["id"])

    cuts = {c["label"]: c for c in (await service.cuts("S17"))["cuts"]}
    assert cuts["C01"]["status"] == "채택"
    assert cuts["C02"]["status"] == "채택" and cuts["C02"]["shots"] == [{"label": "A", "by": ["C01·T1"]}], "C02의 샷은 C01의 테이크에 담겨 채택됐다"
    assert cuts["C05"]["status"] == "미착수"
    assert [f["name"] for f in service.export_scene("S17")["files"]] == ["S17_C01A-C02A.mp4"]
    reel = service.reel("S17")
    assert [(c["label"], c["name"], c["take"]) for c in reel["cuts"]] == [("C01", "C01 A + C02 A", "T1")], "C02는 C01의 테이크에 담겼으므로 따로 칸을 두지 않는다"

    # C02에 채택하지 않은 자기 테이크가 있어도, 그 샷은 이미 C01의 채택본에 담겼으므로 두 번 나오지 않는다.
    await generate(service, "S17", 2)
    assert [c["name"] for c in service.reel("S17")["cuts"]] == ["C01 A + C02 A"]
    assert [f["name"] for f in service.export_scene("S17", include_unpicked=True)["files"]] == ["S17_C01A-C02A.mp4"]

    with pytest.raises(ServiceError, match="이미 이 컷에"):
        await service.import_shot("S17", 1, from_cut=2, from_shot="A")


async def test_partly_picked_cut_shows_which_shots_are_left(service):
    await service.fetch_materials("S17", 5)
    service.edit_shots("S17", 5, use={"B": False})
    take = await generate(service, "S17", 5)
    service.pick("S17", 5, take["id"])
    cut = next(c for c in (await service.cuts("S17"))["cuts"] if c["label"] == "C05")
    assert cut["group"] == "partial" and cut["status"] == "일부 채택 1/2"
    assert cut["shots"] == [{"label": "A", "by": ["C05·T1"]}, {"label": "B", "by": []}]


async def test_a_better_anchor_from_another_cut_can_stand_in(service):
    await service.fetch_materials("S17", 3)
    before = service.cut("S17", 3)
    detail = await service.import_shot("S17", 3, from_cut=1, from_shot="A", replace="A")
    assert [s["label"] for s in detail["shots"]] == ["A"], "샷 구성은 그대로다"
    used = [i for i in detail["inputs"] if i["kind"] == "anchor" and i["use"]]
    assert len(used) == 1 and used[0]["title"] == "앵커샷 원본 A ← C01 샷 A" and used[0]["source"] == "C01 샷 A에서 가져옴"
    assert next(i for i in detail["inputs"] if i["id"] == before["inputs"][0]["id"])["use"] is False
    assert detail["next_covers"] == "C03", "빌려 쓴 앵커샷으로 만들어도 이 컷의 샷이다"
    file = service.store.resolve("S17", 3, used[0]["file"])
    assert file.is_file() and file.parent == service.store.cut_dir("S17", 3) / "inputs"


async def test_order_removal_and_own_shots_are_up_to_the_worker(service):
    await service.fetch_materials("S12", 1)
    detail = service.edit_shots("S12", 1, order=["C", "A", "B"])
    assert [s["label"] for s in detail["shots"]] == ["C", "A", "B"]
    assert [t.split()[1] for t in anchors(detail)] == ["C", "A", "B"], "레퍼런스 번호도 이 순서를 따른다"
    with pytest.raises(ServiceError, match="빠짐없이"):
        service.edit_shots("S12", 1, order=["A", "B"])

    detail = service.edit_shots("S12", 1, remove="B")
    assert [s["label"] for s in detail["shots"]] == ["C", "A"] and all(i.get("shot") != "B" for i in detail["inputs"])
    again = await service.fetch_materials("S12", 1)
    assert [s["label"] for s in again["shots"]] == ["C", "A"], "자료를 다시 가져와도 작업자가 짠 구성을 되돌리지 않는다"

    detail = service.edit_shots("S12", 1, add="인서트", note="손 클로즈업, 콘티에 없음")
    assert detail["shots"][-1]["manual"] is True
    detail = service.add_file("S12", 1, kind="anchor", filename="insert.png", content=fakes.make_png(640, 274, (90, 95, 138)), shot="인서트")
    assert anchors(detail)[-1].endswith("insert.png")
    assert "작업자 메모: 손 클로즈업, 콘티에 없음" in service.brief("S12", 1)["request"]


async def test_same_shot_picked_in_two_places_is_pointed_out(service):
    await service.fetch_materials("S17", 1)
    await service.import_shot("S17", 1, from_cut=2, from_shot="A")
    service.pick("S17", 1, (await generate(service, "S17", 1))["id"])
    service.pick("S17", 2, (await generate(service, "S17", 2))["id"])
    assert service.reel("S17")["conflicts"] == ["C02 샷 A: C01·T1, C02·T1에 모두 들어 있습니다"]


def test_records_written_before_this_change_still_open(service):
    folder = service.store.cut_dir("S17", 3)
    (folder / "takes").mkdir(parents=True)
    (folder / "takes" / "T1.mp4").write_bytes(fakes.clip())
    old = {
        "scene": "S17", "cut": 3, "label": "C03", "title": "창가에서 돌아본다",
        "materials": {"shots": [{"label": "A", "variation_id": "v1", "shot_size": "미디엄 클로즈업"}], "characters": []},
        "inputs": [{"id": "in1", "kind": "anchor", "file": "inputs/anchor_in1.png", "shot": "A", "shot_order": 0, "status": "ready", "use": True}],
        "drafts": [], "takes": [{"id": "T1", "status": "done", "file": "takes/T1.mp4", "prompt_en": "", "seconds": 4}], "picked": "T1",
    }
    (folder / "cut.json").write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    detail = service.cut("S17", 3)
    assert detail["picked"] == ["T1"] and detail["takes"][0]["picked"] is True
    assert [(s["label"], s["own"]) for s in detail["shots"]] == [("A", True)]
    assert detail["takes"][0]["covers_text"] == "C03", "샷 기록이 없는 옛 테이크는 컷 전체를 담은 것으로 본다"
    assert [f["name"] for f in service.export_scene("S17")["files"]] == ["S17_C03.mp4"]


def test_export_names_sort_in_story_order():
    unit1 = {"cut": 1, "label": "C01", "shots": [{"label": x, "origin": {"cut": 1, "label": x}} for x in "ABC"]}
    unit2 = {"cut": 2, "label": "C02", "shots": [{"label": x, "origin": {"cut": 2, "label": x}} for x in "ABC"]}
    cover = lambda *pairs: {"covers": [{"shot": label, "cut": cut, "label": label} for cut, label in pairs]}  # noqa: E731
    names = [
        structure.export_stem(unit1, cover((1, "A"), (1, "B"))),
        structure.export_stem(unit1, cover((1, "C"), (2, "A"))),
        structure.export_stem(unit2, cover((2, "B"), (2, "C"))),
        structure.export_stem(unit2, cover((2, "A"), (2, "B"), (2, "C"))),
    ]
    assert names == ["C01AB", "C01C-C02A", "C02BC", "C02"]
    assert names[:3] == sorted(names[:3])
    assert prompts.excluded_shots({"shots": [{"label": "A", "use": False}, {"label": "B"}]}) == {"A"}


def test_shots_of_other_cuts_are_shown_as_pictures_before_their_materials_are_fetched(service):
    """다른 컷의 샷은 그림을 보고 고른다. 아직 자료를 받지 않은 컷은 master-keyframe에서 그림만 받아 온다."""
    from fastapi.testclient import TestClient

    from shadow_helper.api import create_app

    with TestClient(create_app(service)) as client:
        listing = client.get("/api/scenes/S12/shots").json()
        assert [(c["label"], [s["label"] for s in c["shots"]]) for c in listing["cuts"]] == [("C01", ["A", "B", "C"]), ("C02", ["A"])]
        thumb = listing["cuts"][1]["shots"][0]["thumb_url"]
        assert thumb == "/api/scenes/S12/cuts/2/thumb?shot=A"
        picture = client.get(thumb)
        assert picture.status_code == 200 and picture.headers["content-type"] == "image/png"
        cache = Path(service.settings.get("work_dir")) / "cache" / "thumbs"
        assert len(list(cache.glob("S12_C02_A_*.png"))) == 1
        assert client.get("/api/scenes/S12/cuts/2/thumb?shot=Z").status_code == 404

        client.post("/api/cuts/S12/2/materials")
        local = client.get("/api/scenes/S12/shots").json()["cuts"][1]["shots"][0]["thumb_url"]
        assert local.startswith("/files/S12/C02/inputs/"), "자료를 받은 컷은 이 PC의 앵커샷을 보여 준다"
        assert client.get("/api/cuts/S12/2").json()["shots"][0]["thumb_url"] == local
