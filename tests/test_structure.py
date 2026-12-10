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


async def test_a_shot_written_only_in_text_still_counts_as_covered(service):
    """앵커를 빼고 프롬프트 글로만 쓰는 샷도 테이크에 담긴다(같은 구도라 앵커 하나로 두 샷을 쓰는 경우)."""
    detail = await service.fetch_materials("S12", 1)
    anchor_b = next(i for i in detail["inputs"] if i["kind"].startswith("anchor") and i.get("shot") == "B")
    without_b = service.update_input("S12", 1, anchor_b["id"], use=False)
    assert len(anchors(without_b)) == 2 and without_b["next_covers"] == "C01"
    service.edit_shots("S12", 1, use={"A": False})
    take = await generate(service, "S12", 1)
    assert take["covers_text"] == "C01 B·C", "앵커가 빠진 B도 담은 샷에 들어간다"
    assert [f["name"] for f in service.export_scene("S12", include_unpicked=True)["files"]] == ["S12_C01BC.mp4"]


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
        assert picture.status_code == 200 and picture.headers["content-type"].startswith("image/")
        cache = Path(service.settings.get("work_dir")) / "cache" / "thumbs"
        assert len(list(cache.glob("S12_C02_A_*"))) == 1, "줄인 그림 하나만 남고 받은 원본은 지운다"
        assert client.get("/api/scenes/S12/cuts/2/thumb?shot=Z").status_code == 404

        client.post("/api/cuts/S12/2/materials")
        local = client.get("/api/scenes/S12/shots").json()["cuts"][1]["shots"][0]["thumb_url"]
        assert local.startswith("/files/S12/C02/inputs/"), "자료를 받은 컷은 이 PC의 앵커샷을 보여 준다"
        assert client.get("/api/cuts/S12/2").json()["shots"][0]["thumb_url"] == local


async def test_manual_shots_keep_their_name_when_master_keyframe_renumbers_them(service, monkeypatch):
    """수동으로 추가한 샷은 label이 없고 EX-n으로 보인다. EX-n은 위치로 매번 매기는 번호라 앞에 수동 샷이 끼면 밀린다.

    한 번 받은 샷은 처음 이름을 계속 쓴다(입력·테이크·채택이 그 이름으로 묶여 있다). 새로 낀 샷이 이미 쓰는 이름을
    받게 되면 variation id 끝부분을 이름으로 쓴다.
    """
    detail = await service.fetch_materials("S20", 1)
    assert [s["label"] for s in detail["shots"]] == ["A", "B", "EX-1"]
    old = next(s for s in detail["shots"] if s["label"] == "EX-1")
    assert old["display_code"] == "S20-C01-EX-1"
    anchor_of_old = [i["id"] for i in detail["inputs"] if i.get("shot") == "EX-1"]

    scene = fakes.SCENES["S20"]
    monkeypatch.setitem(fakes.SCENES, "S20", {**scene, "cuts": [(1, "무대 의상으로 갈아입는다", 9.0, ["A", "+M000001", "B", "+M5E7DAC"]), *scene["cuts"][1:]]})
    service._scene_cache.clear()  # 씬 보드는 master-keyframe 응답을 잠깐 캐시한다
    board = await service.cuts("S20")
    assert [s["label"] for s in board["cuts"][0]["shots"]] == ["A", "M000001", "B", "EX-1"]

    detail = await service.fetch_materials("S20", 1)
    shots = {s["label"]: s for s in detail["shots"]}
    assert set(shots) == {"A", "B", "EX-1", "M000001"}
    assert shots["EX-1"]["display_code"] == "S20-C01-EX-2", "master-keyframe에서 보이는 번호는 따라 바뀐다"
    assert shots["EX-1"]["variation_id"] == "S20-C01-M5E7DAC"
    assert [i["id"] for i in detail["inputs"] if i.get("shot") == "EX-1"] == anchor_of_old, "같은 샷의 자료를 다시 받지 않는다"

    listing = (await service.scene_shots("S20"))["cuts"][0]["shots"]
    assert [s["label"] for s in listing] == ["A", "M000001", "B", "EX-1"]
    assert (await service.shot_thumb("S20", 1, "M000001")).is_file()


async def test_a_costume_range_that_starts_mid_cut_brings_both_sheets(service):
    """S20 미나는 1컷 샷 B부터 무대 의상이다. 샷 A용 평상복과 B·EX-1용 무대 의상 시트를 둘 다 받고 이름에 샷을 적는다.

    i2v는 앵커샷과 등장 캐릭터 시트를 함께 넣는 것이 기본이다. 샷 관찰로 그 컷에 나오는 캐릭터를 알면
    그 시트를 켜고, 나오지 않는 캐릭터의 시트는 받아만 두고 꺼 둔다(의상 범위가 그 컷을 덮어도).
    """
    detail = await service.fetch_materials("S20", 1)
    assert [s["characters"] for s in detail["shots"]] == [["MINA"], ["MINA"], ["MINA"]]
    sheets = {i["title"]: i["use"] for i in detail["inputs"] if i["kind"] == "sheet"}
    assert sheets == {"캐릭터 시트 미나 · 샷 A": True, "캐릭터 시트 미나 · 샷 B, EX-1": True, "캐릭터 시트 소라": False}
    detail = await service.fetch_materials("S20", 2)
    assert {i["title"]: i["use"] for i in detail["inputs"] if i["kind"] == "sheet"} == {"캐릭터 시트 미나": False, "캐릭터 시트 소라": True}


async def test_length_and_characters_follow_the_shots_being_made(service):
    """실서버 컷은 컷 길이가 비어 있고 샷마다 길이가 있다. 처음 잡는 길이는 이번에 생성할 샷 길이의 합이다.

    씬의 캐릭터는 엑스트라까지 많으니, 시트를 켠 캐릭터만 별칭과 함께 요청문에 적는다.
    """
    await service.fetch_materials("S12", 1)
    assert service.brief("S12", 1)["seconds"] == 6
    service.edit_shots("S12", 1, use={"C": False})
    assert service.brief("S12", 1)["seconds"] == 4

    request = service.brief("S12", 1)["request"]
    assert "- 매니저 (MANAGER)" in request and "- 소라 (SORA)" in request
    sheet = next(i for i in service.cut("S12", 1)["inputs"] if i["kind"] == "sheet" and i.get("character_id") == "SORA")
    service.update_input("S12", 1, sheet["id"], use=False)
    request = service.brief("S12", 1)["request"]
    section = request.split("## 등장 캐릭터")[1].split("## 에셋")[0]
    assert "- 매니저 (MANAGER)" in section and "소라" not in section


async def test_request_lists_the_shots_left_out_with_their_conti_and_picks(service):
    """샷 하나만 켜고 생성하면 다른 샷의 대사를 끌어왔다(S87 C02 샷 A에 B·C의 채택된 대사, 2026-12-09).
    끈 샷도 연출 포인트와 채택 여부를 참고로 적고, 그 샷 몫의 대사·동작은 넣지 말라고 한다."""
    await service.fetch_materials("S12", 1)
    assert "## 같은 컷의 다른 샷" not in service.brief("S12", 1)["request"], "모든 샷을 켜면 적지 않는다"

    service.edit_shots("S12", 1, use={"A": False, "C": False})
    service.store.mutate("S12", 1, lambda d: (
        d["takes"].append({"id": "T1", "status": "done", "covers": [{"shot": "C", "cut": 1, "label": "C"}]}),
        d["picked"].append("T1"),
    ))
    request = service.brief("S12", 1)["request"]
    section = request.split("## 같은 컷의 다른 샷")[1].split("## ")[0]
    assert "- 샷 A · 이번 샷보다 앞 · 아직 채택 없음" in section
    assert "- 샷 C · 이번 샷보다 뒤 · 채택됨(C01·T1)" in section
    assert "이번 프롬프트에 넣지 않는다" in section
    conti = request.split("## 콘티")[1].split("## 같은 컷의 다른 샷")[0]
    assert "- 샷 B" in conti and "- 샷 A" not in conti and "- 샷 C" not in conti


def test_request_drops_the_word_limit(service):
    """Codex가 스킬의 900단어 상한을 지키느라 연기를 줄였다(2026-11-24). 상한을 없애고(2026-11-25) 대신 반복을 막는다."""
    request = service.brief("S12", 1)["request"]
    section = request.split("## 분량")[1].split("## 출력")[0]
    assert "단어 수 상한은 없다" in section and "스킬의 분량 규칙(싱글컷·멀티컷 단어 수)은 따르지 않는다" in section
    assert "1,600" not in section and "1,000단어" not in section
    assert "반복하지 않는다" in section
    assert request.index("## 분량") < request.index("## 출력")


def test_request_asks_for_a_detailed_timeline(service):
    """작업자는 연기만큼 타임라인도 자세하길 원한다(2026-11-25). 스킬의 '동작은 대략적으로'를 넘어 시점을 촘촘히 적게 한다.
    다만 분량을 채우려고 동작을 지어내지 않게, 목표 길이와 '3초 넘게 비지 않게'는 뺐다(2026-12-09)."""
    request = service.brief("S12", 1)["request"]
    section = request.split("## 분량")[1].split("## 출력")[0]
    assert "타임라인도 연기만큼 자세히 쓴다" in section and "빈 시간을 메우려고 새 동작을 넣지 않는다" in section
    assert "150~220단어" not in section and "3초 넘게 시점이 비는 곳이 없게" not in section
    assert "Timeline의 카메라·초점 설명" not in section  # 넘칠 때 Timeline을 먼저 줄이라는 옛 지시가 남지 않았다
    # 이어 가는 대화의 요청문에도 들어간다
    assert "타임라인도 연기만큼 자세히 쓴다" in prompts.resume_request(request)


async def test_props_and_backgrounds_come_in_switched_off(service):
    """master-keyframe에 등록된 소품·배경은 모두 받되 처음엔 꺼 둔다. 범위와 다르게 쓰일 수 있어서 켜는 것은 작업자가 정한다.
    master-keyframe 범위가 이 컷을 덮으면 이름에 참고로만 적고, 켠 것은 이름과 설명이 요청문에 들어간다."""
    detail = await service.fetch_materials("S20", 1)
    extras = {i["title"]: i["use"] for i in detail["inputs"] if i["kind"] in ("prop", "background")}
    assert extras == {"소품 레퍼런스 보석함 · master-keyframe: 샷 B 적용": False, "배경 레퍼런스 대기실": False}
    detail = await service.fetch_materials("S20", 2)
    assert {i["title"]: i["use"] for i in detail["inputs"] if i["kind"] == "background"} == {"배경 레퍼런스 대기실 · master-keyframe: 이 컷 적용": False}

    detail = service.cut("S20", 1)
    prop = next(i for i in detail["inputs"] if i["kind"] == "prop")
    off = service.brief("S20", 1)["request"]
    assert "소품 레퍼런스 보석함" not in off and "ivory jewelry case" not in off, "꺼 둔 소품은 에셋으로 올리지 않는다"
    # 다만 master-keyframe가 켠 샷(B)에 쓰라고 한 것이면 꺼져 있다고 알린다(S87 C06 C+C07 A: 소품이 빠진 채 생성됨).
    assert "## 꺼 둔 소품·배경 레퍼런스" in off and "- 보석함 (샷 B)" in off
    assert service.estimate("S20", 1)["notices"] == ["master-keyframe가 이번 샷에 쓰라고 한 레퍼런스가 꺼져 있습니다: 보석함(샷 B). 화면에 나오면 켜 주세요."]
    service.edit_shots("S20", 1, use={"B": False})
    assert "꺼 둔 소품" not in service.brief("S20", 1)["request"] and service.estimate("S20", 1)["notices"] == [], "B를 빼면 알리지 않는다"
    service.edit_shots("S20", 1, use={"B": True})
    detail = service.update_input("S20", 1, prop["id"], use=True)
    kinds = [next(i["kind"] for i in detail["inputs"] if i["id"] == r["input_id"]) for r in detail["refs"]]
    assert kinds.index("prop") < kinds.index("anchor") and kinds.index("sheet") < kinds.index("prop"), "i2v: 시트 → 배경 → 소품 → 앵커"
    request = service.brief("S20", 1)["request"]
    assert "소품 레퍼런스 보석함" in request and "설명: A small ivory jewelry case with a gold clasp." in request
    assert "꺼 둔 소품" not in request and service.estimate("S20", 1)["notices"] == []


async def test_conti_seconds_are_only_a_starting_point(make_service):
    """콘티의 초는 맞지 않을 때가 많다. 작업자가 길이를 적지 않으면 CLI가 대사·행동에 맞게 정하고(설정 줄의 '길이:'),
    그 값이 초안 길이가 된다. 적으면 그 길이로 고정한다. 수정 요청은 앞 초안의 길이에서 출발한다."""
    from fakes_helpers import RecordingCli

    service = make_service(cli_runner=RecordingCli())  # 가짜 CLI는 설정 줄에 "길이: 8s"를 쓴다
    await service.fetch_materials("S12", 1)
    brief = service.brief("S12", 1)
    assert brief["seconds"] == 6 and brief["seconds_fixed"] is False
    request = brief["request"]
    assert "생성 길이는 내용에 맞게 정한다 (출발값 6초)" in request and "## 길이와 샷 나누기" in request
    assert "(콘티 2.0초)" in request and "샷 경계를 넘어 이어질 수 있다" in request
    assert "생성 길이 10초 (작업자가 정함)" in service.brief("S12", 1, seconds=10)["request"]

    await service.start_draft("S12", 1)
    await service.wait_idle()
    latest = service.cut("S12", 1)["drafts"][-1]
    assert (latest["seconds"], latest["seconds_by"], latest["seconds_start"]) == (8, "cli", 6)
    assert service.brief("S12", 1, instruction="대사를 하나 더")["request"].count("출발값 8초") == 2, "수정은 앞 초안 길이에서 출발"

    await service.start_draft("S12", 1, seconds=10)
    await service.wait_idle()
    latest = service.cut("S12", 1)["drafts"][-1]
    assert (latest["seconds"], latest["seconds_by"]) == (10, "worker")


async def test_request_shows_the_shots_just_before_and_after_across_cuts(service):
    """앞·뒤 샷의 앵커와 테이크 끝·첫 프레임을 이 컷 폴더로 복사해 보여 준다. 업로드하는 레퍼런스는 아니다(S87, 2026-12-10)."""
    import shutil as _shutil

    for cut in (1, 2, 3):
        await service.fetch_materials("S17", cut)
    take = await generate(service, "S17", 1)
    service.pick("S17", 1, take["id"])

    request = service.brief("S17", 2)["request"]
    section = request.split("## 바로 앞·뒤 샷")[1].split("\n## ")[0]
    assert "- 앞: C01 샷 A (채택 T1)" in section and "- 뒤: C03 샷 A (테이크 없음)" in section
    cut_dir = service.store.cut_dir("S17", 2)
    assert f"앵커: {cut_dir / 'context'}" in section, "다른 컷 앵커는 이 컷 폴더로 복사한다(CLI는 이 폴더만 읽는다)"
    assert (cut_dir / "context" / "prev_C01A_anchor.png").is_file() and (cut_dir / "context" / "next_C03A_anchor.png").is_file()
    if _shutil.which("ffmpeg"):
        assert "T1의 마지막 프레임" in section and (cut_dir / "context" / "prev_C01A_T1_last.jpg").is_file()
    assert "@image" not in section.split("- 이 그림들은")[0], "참고 그림에는 업로드 번호를 매기지 않는다"


async def test_neighbors_within_a_cut_skip_the_shots_being_generated(service):
    await service.fetch_materials("S12", 1)
    await service.fetch_materials("S12", 2)
    service.edit_shots("S12", 1, use={"A": False, "B": True, "C": False})
    section = service.brief("S12", 1)["request"].split("## 바로 앞·뒤 샷")[1]
    assert "- 앞: C01 샷 A (테이크 없음)" in section and "- 뒤: C01 샷 C (테이크 없음)" in section
    service.edit_shots("S12", 1, use={"A": True, "B": True, "C": True})
    request = service.brief("S12", 1)["request"]
    assert "- 뒤: C02 샷 A" in request and "- 앞:" not in request, "씬의 첫 샷이면 앞 샷이 없다"
