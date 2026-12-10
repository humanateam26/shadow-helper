"""오디오 레퍼런스: 작업자가 대사·음악·효과음 파일을 붙이면 @audio 번호로 생성에 함께 간다."""

from __future__ import annotations

import io
import wave

import pytest
from fastapi.testclient import TestClient

from shadow_helper import media
from shadow_helper.api import create_app
from shadow_helper.service import ServiceError

PROJECT = {"morphic_project_id": "019fcfcc-0000-7000-8000-00000000000a", "morphic_project_name": "작업자 A"}


def wav(seconds: float = 3.0) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * int(8000 * seconds))
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def lengths(monkeypatch):
    """ffprobe 대신 wav 내용으로 길이를 잰다(이 PC에 ffprobe가 없어도 같게)."""

    def probe(path):
        try:
            with wave.open(str(path), "rb") as source:
                return {"duration": round(source.getnframes() / source.getframerate(), 3)}
        except (wave.Error, EOFError):
            return {}

    monkeypatch.setattr(media, "_ffprobe", probe)


def add_audio(service, seconds: float, name: str = "대사.wav", cut: int = 1, **extra):
    return service.add_file("S17", cut, kind="audio", filename=name, content=wav(seconds), **extra)


async def test_audio_is_registered_and_numbered_after_images(service):
    await service.fetch_materials("S17", 1)
    service.add_file("S17", 1, kind="audio", filename="음악.mp3", content=wav(5.0), shot="A")
    detail = add_audio(service, 3.0)
    audio = [i for i in detail["inputs"] if i["kind"] == "audio"]
    assert [a["meta"]["duration"] for a in audio] == [5.0, 3.0]
    assert all(a["use"] and a["label"] == "오디오 레퍼런스" for a in audio)
    assert audio[0]["file"].endswith(".mp3") and audio[1]["file"].endswith(".wav")
    # i2v: 시트 → 앵커 이미지 뒤에 오디오가 @audio1부터 붙는다.
    assert [(r["tag"], r["kind"], r["media"]) for r in detail["refs"]][-2:] == [("@audio1", "audio", "audio"), ("@audio2", "audio", "audio")]
    assert [r["tag"] for r in detail["refs"] if r["media"] == "image"] == ["@image1", "@image2", "@image3"]


async def test_wrong_format_or_length_is_refused_at_registration(service):
    await service.fetch_materials("S17", 1)
    with pytest.raises(ServiceError, match="wav, mp3"):
        service.add_file("S17", 1, kind="audio", filename="대사.m4a", content=b"x")
    with pytest.raises(ServiceError, match="2~30초"):
        add_audio(service, 31.0)
    with pytest.raises(ServiceError, match="2~30초"):
        add_audio(service, 1.0)
    # 거절한 파일은 기록도 파일도 남기지 않는다.
    assert not [i for i in service.cut("S17", 1)["inputs"] if i["kind"] == "audio"]
    assert not list((service.store.cut_dir("S17", 1) / "inputs").glob("audio_*"))


async def test_generate_sends_audio_references_and_the_request_names_them(service):
    await service.fetch_materials("S17", 1)
    add_audio(service, 3.0, name="한나_대사.wav")
    brief = service.brief("S17", 1)
    assert "@audio1 = 오디오 레퍼런스 · 한나_대사.wav · 3.0초" in brief["request"]
    assert "대사 립싱크" in brief["request"]

    service.save_draft("S17", 1, prompt_en="@image3 first frame. She speaks the line in @audio1.", source="manual")
    service.update_settings(PROJECT)
    total = service.estimate("S17", 1, "720p", 5)["total"]
    await service.start_generate("S17", 1, confirmed_credits=total, seconds=5)
    await service.wait_idle()

    take = service.cut("S17", 1)["takes"][0]
    assert take["status"] == "done"
    assert [r["tag"] for r in take["refs"]][-1] == "@audio1"
    request = next(iter(service.morphic.generations.values()))["request"]
    assert len(request["audio_asset_ids"]) == 1 and len(request["image_asset_ids"]) == 3
    assert "S17_C01_audio" in [a["name"] for a in service.morphic.uploads]


async def test_audio_over_the_morphic_limits_stops_before_spending_credits(service):
    await service.fetch_materials("S17", 1)
    add_audio(service, 20.0, name="a1.wav")
    add_audio(service, 20.0, name="a2.wav")
    service.save_draft("S17", 1, prompt_en="@audio1 @audio2", source="manual")
    service.update_settings(PROJECT)
    total = service.estimate("S17", 1, "720p", 5)["total"]
    with pytest.raises(ServiceError, match="합쳐서 30초") as caught:
        await service.start_generate("S17", 1, confirmed_credits=total, seconds=5)
    assert caught.value.status == 409
    assert not service.morphic.generations and not service.cut("S17", 1)["takes"]


async def test_audio_upload_over_the_local_api(service):
    await service.fetch_materials("S17", 1)
    client = TestClient(create_app(service))
    response = client.post("/api/cuts/S17/1/files", data={"kind": "audio"}, files={"file": ("효과음.wav", wav(3.0), "audio/wav")})
    assert response.status_code == 200, response.text
    audio = next(i for i in response.json()["inputs"] if i["kind"] == "audio")
    served = client.get(audio["url"])
    assert served.status_code == 200 and served.content == wav(3.0)
