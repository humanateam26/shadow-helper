"""프리미어 프로에서 '파일 > 가져오기'로 여는 시퀀스 XML (Final Cut Pro 7 XML, xmeml v4).

클립을 주어진 순서대로 빈틈없이 이어 놓은 시퀀스 하나를 만든다. 전환은 넣지 않는다.
한 테이크에서 일부 샷만 쓰면 그 클립은 원본 파일의 시작·끝 지점(in/out)으로 잘라 놓는다. 파일은 통째로 두므로 편집자가 다시 늘릴 수 있다.
영상 위치(pathurl)는 둘 중 하나로 적는다.
- path_url: 이 PC의 전체 경로. 이 PC에서 열 때 바로 연결된다.
- relative_url: XML 파일 기준 경로(clips/S17_C01.mp4). 편집자용 zip에 넣는 XML에 쓴다.
  다빈치 리졸브 21은 이 경로를 읽지 못하고 폴더를 물었고, clips 폴더를 한 번 지정하니 모두 연결됐다(2026-12-09).
  프리미어는 아직 확인하지 않았다. 못 읽으면 '미디어 연결' 창에서 파일 하나만 지정하면 나머지가 함께 연결된다.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

DEFAULT_FPS = 24.0


def path_url(path: Path) -> str:
    """file://localhost/D:/... 꼴의 전체 경로. 프리미어가 내보내는 XML과 같은 모양이다."""
    return "file://localhost/" + quote(Path(path).resolve().as_posix().lstrip("/"), safe="/:")


def relative_url(relative: str) -> str:
    """XML 파일이 있는 폴더 기준 경로. 폴더 구분은 /로 적는다."""
    return quote(PurePosixPath(relative.replace("\\", "/")).as_posix(), safe="/")


def _text(parent: ET.Element, tag: str, value: Any) -> ET.Element:
    element = ET.SubElement(parent, tag)
    element.text = str(value)
    return element


def _rate(parent: ET.Element, fps: float) -> None:
    rate = ET.SubElement(parent, "rate")
    base = round(fps)
    _text(rate, "timebase", base)
    # 23.976처럼 정수가 아닌 fps는 NTSC 표기(24 + ntsc)로 적는다.
    _text(rate, "ntsc", "TRUE" if abs(fps - base) > 0.01 else "FALSE")


def _video_format(parent: ET.Element, fps: float, width: int, height: int) -> None:
    chars = ET.SubElement(parent, "samplecharacteristics")
    _rate(chars, fps)
    _text(chars, "width", width)
    _text(chars, "height", height)
    _text(chars, "anamorphic", "FALSE")
    _text(chars, "pixelaspectratio", "square")


def _audio_format(parent: ET.Element) -> None:
    chars = ET.SubElement(parent, "samplecharacteristics")
    _text(chars, "depth", 16)
    _text(chars, "samplerate", 48000)


def _file(parent: ET.Element, file_id: str, clip: dict[str, Any], frames: int, fps: float) -> None:
    file = ET.SubElement(parent, "file", id=file_id)
    _text(file, "name", clip["file_name"])
    _text(file, "pathurl", clip["url"])
    _rate(file, fps)
    _text(file, "duration", frames)
    media = ET.SubElement(file, "media")
    _video_format(ET.SubElement(media, "video"), fps, int(clip.get("width") or 1920), int(clip.get("height") or 816))
    if clip.get("audio"):
        audio = ET.SubElement(media, "audio")
        _audio_format(audio)
        _text(audio, "channelcount", 2)


def _clipitem(track: ET.Element, item_id: str, clip: dict[str, Any], start: int, frames: int, fps: float, source_in: int = 0, source_frames: int | None = None) -> ET.Element:
    item = ET.SubElement(track, "clipitem", id=item_id)
    _text(item, "name", clip["name"])
    _text(item, "enabled", "TRUE")
    _text(item, "duration", source_frames or frames)  # 원본 파일 전체 길이
    _rate(item, fps)
    _text(item, "start", start)
    _text(item, "end", start + frames)
    _text(item, "in", source_in)
    _text(item, "out", source_in + frames)
    return item


def sequence_xml(name: str, clips: list[dict[str, Any]]) -> str:
    """clips를 순서대로 이은 시퀀스의 XML 문자열.

    clips: [{name, file_name, url, duration, width, height, fps, audio, marker: (이름, 설명) | None, in, file_duration}]
    duration은 시퀀스에 놓을 길이(초). in(초)을 주면 원본 파일의 그 지점부터 쓰고, file_duration은 원본 파일 전체 길이다.
    같은 파일(url)을 여러 조각으로 쓰면 파일 정의는 처음 한 번만 적고 나머지는 참조한다.
    marker는 클립 첫 프레임의 클립 마커와, 그 클립이 시작하는 자리의 시퀀스 마커로 함께 적는다.
    시퀀스 fps는 첫 클립을, 크기는 가장 큰 클립을 따른다(480p 드래프트가 섞여도 1080p 시퀀스가 되게).
    """
    if not clips:
        raise ValueError("시퀀스에 넣을 클립이 없습니다.")
    fps = float(next((c["fps"] for c in clips if c.get("fps")), DEFAULT_FPS))
    biggest = max(clips, key=lambda c: int(c.get("width") or 0) * int(c.get("height") or 0))
    width, height = int(biggest.get("width") or 1920), int(biggest.get("height") or 816)
    with_audio = any(c.get("audio") for c in clips)

    root = ET.Element("xmeml", version="4")
    sequence = ET.SubElement(root, "sequence", id="sequence-1")
    _text(sequence, "name", name)
    total = _text(sequence, "duration", 0)
    _rate(sequence, fps)
    timecode = ET.SubElement(sequence, "timecode")
    _rate(timecode, fps)
    _text(timecode, "string", "00:00:00:00")
    _text(timecode, "frame", 0)
    _text(timecode, "displayformat", "NDF")
    media = ET.SubElement(sequence, "media")
    video = ET.SubElement(media, "video")
    _video_format(ET.SubElement(video, "format"), fps, width, height)
    video_track = ET.SubElement(video, "track")
    audio_tracks: list[ET.Element] = []
    if with_audio:
        audio = ET.SubElement(media, "audio")
        _text(audio, "numOutputChannels", 2)
        _audio_format(ET.SubElement(audio, "format"))
        # 스테레오 파일은 왼쪽·오른쪽을 오디오 트랙 두 개에 나눠 놓는다(프리미어가 내보내는 모양).
        audio_tracks = [ET.SubElement(audio, "track"), ET.SubElement(audio, "track")]

    start = 0
    file_ids: dict[str, str] = {}
    for index, clip in enumerate(clips, 1):
        frames = max(1, round(float(clip.get("duration") or 0) * fps))
        source_in = round(float(clip.get("in") or 0) * fps)
        source_frames = max(frames + source_in, round(float(clip.get("file_duration") or 0) * fps))
        group = [(f"clipitem-{index}", "video", 1)]
        video_item = _clipitem(video_track, group[0][0], clip, start, frames, fps, source_in, source_frames)
        if clip["url"] in file_ids:
            file_id = file_ids[clip["url"]]
            ET.SubElement(video_item, "file", id=file_id)
        else:
            file_id = file_ids[clip["url"]] = f"file-{index}"
            _file(video_item, file_id, clip, source_frames, fps)
        items = [video_item]
        if clip.get("audio"):
            for channel, track in enumerate(audio_tracks, 1):
                item_id = f"clipitem-{index}-a{channel}"
                item = _clipitem(track, item_id, clip, start, frames, fps, source_in, source_frames)
                ET.SubElement(item, "file", id=file_id)  # 파일 정의는 영상 쪽에 한 번만 두고 참조한다.
                source = ET.SubElement(item, "sourcetrack")
                _text(source, "mediatype", "audio")
                _text(source, "trackindex", channel)
                group.append((item_id, "audio", channel))
                items.append(item)
        if clip.get("marker"):
            # 같은 내용을 두 곳에 적는다. 클립 마커는 클립을 옮겨도 따라가고(프리미어),
            # 시퀀스 마커는 클립 마커를 가져오지 않는 프로그램에서도 보인다(다빈치 리졸브 21, 2026-12-09).
            title, comment = clip["marker"]
            for parent, position in ((video_item, source_in), (sequence, start)):
                marker = ET.SubElement(parent, "marker")
                _text(marker, "name", title)
                _text(marker, "comment", comment)
                _text(marker, "in", position)
                _text(marker, "out", -1)
        if len(group) > 1:
            # 영상과 소리를 묶어 두어 프리미어에서 함께 움직이게 한다.
            for item in items:
                for ref, kind, track_index in group:
                    link = ET.SubElement(item, "link")
                    _text(link, "linkclipref", ref)
                    _text(link, "mediatype", kind)
                    _text(link, "trackindex", track_index)
                    _text(link, "clipindex", index)
                    if kind == "audio":
                        _text(link, "groupindex", 1)
        start += frames
    total.text = str(start)

    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="unicode") + "\n"
