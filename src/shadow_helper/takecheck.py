"""테이크 기계 검사와 검수용 이미지. ffmpeg만 쓴다(크레딧·외부 서비스 없음).

검수 기준은 콘티가 아니라 "이 테이크에 실제로 보낸 앵커"다. 작업자는 A+B를 A 앵커 하나로 이어 만들기도 하므로
(B 앵커가 구도는 같고 색이 미묘하게 달라 프레임이 튀는 경우 등), 보낸 앵커의 샷 수로 기대하는 하드컷 수를 정하고,
구간마다 첫 프레임을 그 구간에 보낸 앵커와 비교한다. 하드컷이 있으면 안 되는 자리의 갑작스런 변화는 '튐 의심'으로 알린다.

결과는 판정이 아니라 사람과 에이전트가 볼 재료다. 2D 애니메이션은 일부러 멈추거나(고정 숏) 장면이 바뀌기도(의도한 컷) 하므로
불합격(fail)은 영상을 읽을 수 없거나 많이 짧을 때뿐이고, 나머지는 확인 필요(warn)로 둔다.
"""

from __future__ import annotations

import re
import shutil
import statistics
import subprocess
from pathlib import Path
from typing import Any

# 기준값은 2026-12-09 이 PC의 실제 테이크(Seedance 2.5, 2D)로 맞췄다. 맞춘 방법은 tests/test_takecheck.py 머리말 참고.
CUT_SCORE = 0.30  # 프레임 사이 장면 점수가 이 이상이면 하드컷
CUT_MERGE = 0.4  # 이 간격(초) 안에 이어진 하드컷은 한 번으로 본다(전환이 여러 프레임에 걸친 경우)
# 나뉜 컷: 전환이 이웃한 두 프레임에 반씩 나뉘면 어느 프레임도 CUT_SCORE에 못 미친다(S87 C01 T2: 0.13+0.15).
# 두 프레임이 모두 SPLIT_PIECE 이상, 합이 SPLIT_SUM 이상이고, 전환 앞뒤 프레임의 구도 상관이 SPLIT_SIMILAR 아래면 하드컷으로 본다.
SPLIT_PIECE = 0.10
SPLIT_SUM = 0.25
SPLIT_SIMILAR = 0.30
FLASH_RUN = 3  # 하드컷급 변화가 이만큼 연달아 나오면 컷이 아니라 번쩍임·깜빡임 구간으로 본다
DRAWN = 0.004  # 이보다 작은 변화는 '그림이 그대로인 프레임'(2D는 2~3프레임마다 그림이 바뀐다)
POP_SCORE = 0.15  # 하드컷보다 약하지만 이 이상이고
POP_RATIO = 4.0  # 앞뒤 1초의 그림 바뀜(중앙값)보다 이만큼 크고, 바로 앞뒤 그림 바뀜은 그 절반 아래면 '튐 의심'
POP_GROUP = 0.5  # 이 간격(초) 안의 튐 의심은 하나로 묶는다
MAX_POP_IMAGES = 3  # 튐 의심 이미지는 기본으로 이만큼만 준다
SIMILAR_MIN = 0.5  # 앵커와 구간 첫 프레임의 구도 유사도(작은 흑백 그림의 상관계수)가 이보다 낮으면 확인 필요
FREEZE_SHARE = 0.6  # 멈춘 구간이 영상의 이 비율을 넘으면 확인 필요(고정 숏이면 정상일 수 있음)
SHORT_BY = 0.5  # 요청 길이보다 이만큼(초) 넘게 짧으면 불합격
FRAME_WIDTH = 1568  # 에이전트에게 주는 프레임 폭. 이보다 크게 줘도 받는 쪽에서 줄인다.
PAIR_WIDTH = 1280  # 앵커-프레임을 위아래로 붙일 때 한 장의 폭

# 검사 방법이나 기준을 바꾸면 올린다. 저장된 결과의 버전이 다르면 검수 때 다시 검사한다.
VERSION = 3  # 2: 나뉜 컷, 3: 멈춤을 '움직임 거의 없음'으로, 짧은 것도 참고로

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class CheckError(RuntimeError):
    pass


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise CheckError("ffmpeg가 없어 테이크를 검사하지 못했습니다.")
    return exe


def _run(args: list[str], timeout: float = 300) -> subprocess.CompletedProcess:
    return subprocess.run([_ffmpeg(), "-hide_banner", "-nostats", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=_NO_WINDOW)


# 측정 ---------------------------------------------------------------------------
def frame_scores(video: Path) -> list[tuple[float, float]]:
    """프레임마다 (시각, 앞 프레임과의 장면 점수 0~1)."""
    done = _run(["-i", str(video), "-vf", "select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=-", "-an", "-f", "null", "-"])
    scores: list[tuple[float, float]] = []
    time = None
    for line in done.stdout.splitlines():
        found = re.search(r"pts_time:([\d.]+)", line)
        if found:
            time = float(found.group(1))
            continue
        found = re.search(r"lavfi\.scene_score=([\d.]+)", line)
        if found and time is not None:
            scores.append((time, float(found.group(1))))
            time = None
    return scores


def find_cuts(scores: list[tuple[float, float]]) -> tuple[list[float], list[tuple[float, float]]]:
    """(하드컷 시각, 번쩍임 구간). 붙어 있는 하드컷은 하나로 묶고, 여러 번 연달아 나오면 번쩍임·깜빡임으로 따로 둔다."""
    groups: list[list[float]] = []
    for time, score in scores:
        if score < CUT_SCORE:
            continue
        if groups and time - groups[-1][-1] <= CUT_MERGE:
            groups[-1].append(time)
        else:
            groups.append([time])
    cuts = [round(g[0], 3) for g in groups if len(g) < FLASH_RUN]
    flashes = [(round(g[0], 2), round(g[-1], 2)) for g in groups if len(g) >= FLASH_RUN]
    return cuts, flashes


def find_split_cuts(video: Path, scores: list[tuple[float, float]], known: list[float]) -> list[float]:
    """이웃한 두 프레임에 반씩 나뉜 하드컷의 시각(새 샷이 다 들어온 프레임).

    2D 동작은 2~3프레임마다 그림이 바뀌어 이웃한 두 프레임이 연달아 크게 바뀌는 일이 드물고,
    그래도 바뀌는 빠른 동작은 전환 앞뒤 구도가 그대로다. 2026-12-09 실제 테이크 300개: 후보 9곳 중 진짜 컷은 상관 -0.17,
    나머지(빠른 동작)는 0.44 이상.
    """
    if len(scores) < 3:
        return []
    step = statistics.median(b[0] - a[0] for a, b in zip(scores, scores[1:]))
    found: list[float] = []
    for index in range(1, len(scores) - 1):
        (t1, s1), (t2, s2) = scores[index], scores[index + 1]
        if t2 - t1 > step * 1.5 or not (SPLIT_PIECE <= s1 < CUT_SCORE and SPLIT_PIECE <= s2 < CUT_SCORE) or s1 + s2 < SPLIT_SUM:
            continue
        if any(abs(t2 - t) <= CUT_MERGE for t in [*known, *found]):
            continue
        before, after = _thumb(video, scores[index - 1][0]), _thumb(video, t2)
        if before and after and _correlation(before, after) < SPLIT_SIMILAR:
            found.append(round(t2, 3))
    return found


def find_pops(scores: list[tuple[float, float]]) -> list[dict[str, float]]:
    """하드컷은 아니지만 혼자 튀는 그림 바뀜.

    2D 애니메이션은 2~3프레임마다 그림이 바뀌어 그 사이 프레임의 변화는 0에 가깝다. 그래서 그림이 바뀐 프레임만 골라
    그 앞뒤 그림 바뀜과 비교한다. 빠른 동작은 앞뒤도 같이 커서 걸리지 않는다.
    """
    drawn = [(t, s) for t, s in scores if s >= DRAWN]
    if len(drawn) < 3:
        return []
    pops = []
    for index, (time, score) in enumerate(drawn):
        if score >= CUT_SCORE or score < POP_SCORE:
            continue
        around = [s for t, s in drawn if abs(t - time) <= 1.0 and t != time and s < CUT_SCORE]
        if len(around) < 2:
            continue
        before = drawn[index - 1][1] if index > 0 else 0.0
        after = drawn[index + 1][1] if index + 1 < len(drawn) else 0.0
        if score >= POP_RATIO * max(statistics.median(around), 0.01) and before < score / 2 and after < score / 2:
            pops.append({"at": round(time, 3), "score": round(score, 3)})
    return pops


def _ranges(stderr: str, start_key: str, end_key: str, length: float) -> list[tuple[float, float]]:
    starts = [float(x) for x in re.findall(rf"{start_key}[:=]\s*([\d.]+)", stderr)]
    ends = [float(x) for x in re.findall(rf"{end_key}[:=]\s*([\d.]+)", stderr)]
    ends += [length] * (len(starts) - len(ends))  # 끝까지 이어지면 끝 시각이 찍히지 않는다
    return [(round(a, 2), round(b, 2)) for a, b in zip(starts, ends)]


def black_ranges(video: Path, length: float) -> list[tuple[float, float]]:
    return _ranges(_run(["-i", str(video), "-vf", "blackdetect=d=0.25:pix_th=0.10", "-an", "-f", "null", "-"]).stderr, "black_start", "black_end", length)


def freeze_ranges(video: Path, length: float) -> list[tuple[float, float]]:
    stderr = _run(["-i", str(video), "-vf", "freezedetect=n=0.003:d=0.8", "-an", "-f", "null", "-"]).stderr
    return _ranges(stderr, r"lavfi\.freezedetect\.freeze_start", r"lavfi\.freezedetect\.freeze_end", length)


def decode_errors(video: Path) -> int:
    return len([line for line in _run(["-v", "error", "-i", str(video), "-f", "null", "-"]).stderr.splitlines() if line.strip()])


def _thumb(path: Path, at: float | None) -> list[int] | None:
    """48x20 흑백으로 줄인 화소값. 세부·색은 버리고 밝고 어두운 덩어리의 배치만 남긴다."""
    args = [_ffmpeg(), "-v", "error", *(["-ss", f"{max(at, 0):.3f}"] if at is not None else []), "-i", str(path)]
    args += ["-frames:v", "1", "-vf", "scale=48:20:flags=area,format=gray", "-f", "rawvideo", "-"]
    try:
        data = subprocess.run(args, capture_output=True, timeout=60, creationflags=_NO_WINDOW).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return list(data) if len(data) == 48 * 20 else None


def similarity(image: Path, video: Path, at: float) -> float | None:
    """앵커 그림과 영상 at초 프레임의 구도 유사도(-1~1, 작은 흑백 그림의 상관계수).

    2026-12-09 이 PC의 i2v 테이크 50개: 자기 앵커와는 중앙값 0.90(하위 10% 0.68), 다른 컷 앵커와는 상위 10%가 0.25.
    """
    a, b = _thumb(image, None), _thumb(video, at)
    if not a or not b:
        return None
    value = _correlation(a, b)
    return round(value, 3) if value is not None else None


def _correlation(a: list[int], b: list[int]) -> float | None:
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    da, db = [x - ma for x in a], [x - mb for x in b]
    norm = (sum(x * x for x in da) * sum(x * x for x in db)) ** 0.5
    return sum(x * y for x, y in zip(da, db)) / norm if norm else None


# 이미지 -------------------------------------------------------------------------
def _write(args: list[str], dest: Path) -> Path | None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    done = _run([*args, "-frames:v", "1", "-q:v", "3", "-y", str(dest)], timeout=60)
    return dest if done.returncode == 0 and dest.is_file() and dest.stat().st_size else None


def grab(video: Path, at: float, dest: Path, width: int = FRAME_WIDTH) -> Path | None:
    """at초의 프레임. width보다 크면 줄이고 작으면 그대로 둔다."""
    return _write(["-ss", f"{max(at, 0):.3f}", "-i", str(video), "-vf", f"scale='min({width},iw)':-2"], dest)


def pair(top: tuple[Path, float | None], bottom: tuple[Path, float | None], dest: Path, width: int = PAIR_WIDTH) -> Path | None:
    """두 장면을 같은 폭으로 위아래에 붙인다. (파일, None)은 그림, (파일, 초)는 영상의 그 시각."""
    args: list[str] = []
    for path, at in (top, bottom):
        if at is not None:
            args += ["-ss", f"{max(at, 0):.3f}"]
        args += ["-i", str(path)]
    graph = f"[0:v]scale={width}:-2,setsar=1[a];[1:v]scale={width}:-2,setsar=1[b];[a][b]vstack=inputs=2"
    return _write([*args, "-filter_complex", graph], dest)


def zoom(video: Path, at: float, region: tuple[float, float, float, float], dest: Path, width: int = PAIR_WIDTH) -> Path | None:
    """at초 프레임의 일부(x, y, w, h: 화면 비율 0~1)를 잘라 width 폭으로 키운다. 단순 확대라 없는 디테일을 만들지 않는다."""
    x, y, w, h = (min(max(float(v), 0.0), 1.0) for v in region)
    w, h = max(w, 0.02), max(h, 0.02)
    graph = f"crop=iw*{w:.4f}:ih*{h:.4f}:iw*{min(x, 1 - w):.4f}:ih*{min(y, 1 - h):.4f},scale={width}:-2:flags=lanczos"
    return _write(["-ss", f"{max(at, 0):.3f}", "-i", str(video), "-vf", graph], dest)


MAX_STRIP = 24  # 연속 프레임 한 장에 넣는 최대 프레임 수


def strip_times(start: float, end: float, fps: float) -> list[float]:
    """start~end 사이를 fps 간격으로 고른 시각. MAX_STRIP을 넘으면 간격을 넓힌다."""
    start, end = max(float(start), 0.0), max(float(end), 0.0)
    if end <= start:
        return [round(start, 2)]
    step = 1 / max(float(fps), 0.1)
    count = int((end - start) / step + 1e-6) + 1
    if count > MAX_STRIP:
        step = (end - start) / (MAX_STRIP - 1)
        count = MAX_STRIP
    return [round(start + i * step, 2) for i in range(count)]


def strip(video: Path, start: float, end: float, fps: float, region: tuple[float, float, float, float] | None, dest: Path, width: int = FRAME_WIDTH) -> tuple[Path | None, list[float], int]:
    """start~end초를 fps로 뽑아 (region이 있으면 그 부분만 잘라) 한 장에 격자로 붙인다. 왼쪽 위부터 시간 순.

    동작이 이어지는지(멈춤·떨림·물방울 자국처럼 프레임 한두 장으론 모르는 것)를 보는 용도다. 반환: (파일, 시각들, 열 수)
    """
    times = strip_times(start, end, fps)
    cols = min(len(times), 6)
    rows = -(-len(times) // cols)
    rate = (len(times) - 1) / (times[-1] - times[0]) if len(times) > 1 and times[-1] > times[0] else 1
    crop = ""
    if region:
        x, y, w, h = (min(max(float(v), 0.0), 1.0) for v in region)
        w, h = max(w, 0.02), max(h, 0.02)
        crop = f"crop=iw*{w:.4f}:ih*{h:.4f}:iw*{min(x, 1 - w):.4f}:ih*{min(y, 1 - h):.4f},"
    graph = f"fps={rate:.4f},trim=end_frame={len(times)},{crop}scale={max(width // cols, 64)}:-2:flags=lanczos,tile={cols}x{rows}"
    span = times[-1] - times[0] + 0.5
    made = _write(["-ss", f"{times[0]:.3f}", "-t", f"{span:.3f}", "-i", str(video), "-vf", graph], dest)
    return made, times, cols


# 테이크 검사 --------------------------------------------------------------------
def plan_segments(covers: list[str], anchors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """보낸 앵커(샷 순서)마다 한 구간. 앵커 없이 담긴 샷은 앞 구간(맨 앞이면 첫 구간)에 이어 붙은 것으로 본다.

    covers: 테이크가 담은 샷 라벨(순서대로). anchors: [{shot, file}] 보낸 앵커(샷 순서).
    """
    by_shot = {a["shot"]: a for a in anchors if a.get("shot")}
    segments: list[dict[str, Any]] = []
    waiting: list[str] = []
    for label in covers:
        if label in by_shot:
            segments.append({"anchor_shot": label, "anchor": by_shot[label]["file"], "shots": waiting + [label]})
            waiting = []
        elif segments:
            segments[-1]["shots"].append(label)
        else:
            waiting.append(label)
    if waiting:
        # 앵커가 하나도 없거나, 담은 샷 목록에 없는 샷의 앵커만 보낸 경우
        segments.append({"anchor_shot": None, "anchor": None, "shots": waiting})
    leftover = [a for a in anchors if a.get("shot") not in covers]
    for a in leftover:
        segments.append({"anchor_shot": a.get("shot"), "anchor": a["file"], "shots": [a.get("shot") or "?"]})
    return segments


def _own_shots(covers: list[str], chosen: list[tuple[dict[str, Any] | None, float | None]], index: int) -> list[str]:
    seg = chosen[index][0]
    if seg["anchor_shot"] not in covers:
        return list(seg["shots"])
    # 첫 구간이면 앵커 앞의 샷(앵커 없이 담은 맨 앞 샷)도 이 구간에 든다.
    low = 0 if index == 0 else covers.index(seg["anchor_shot"])
    after = next(((j, s) for j, (s, _) in enumerate(chosen[index + 1 :], start=index + 1) if s), None)
    high = covers.index(after[1]["anchor_shot"]) if after and after[1]["anchor_shot"] in covers else len(covers)
    gap = after[0] - index - 1 if after else len(chosen) - index - 1
    return covers[low : low + 1] if gap else covers[low:high]


def _between(covers: list[str], chosen: list[tuple[dict[str, Any] | None, float | None]], index: int) -> list[str]:
    """index번째 구간(앵커와 짝짓지 못함) 앞뒤로 짝지은 구간의 앵커 샷 사이에 담긴 샷들."""
    before = next((seg["anchor_shot"] for seg, _ in reversed(chosen[:index]) if seg), None)
    after = next((seg["anchor_shot"] for seg, _ in chosen[index + 1 :] if seg), None)
    low = covers.index(before) + 1 if before in covers else 0
    high = covers.index(after) if after in covers else len(covers)
    return covers[low:high]


def check(video: Path, *, covers: list[str], anchors: list[dict[str, Any]], seconds: float | None, length: float | None, out_dir: Path) -> dict[str, Any]:
    """테이크 한 편을 검사하고 검수용 이미지를 out_dir에 만든다.

    반환: {verdict: pass|warn|fail, issues, notes, cuts, expected_cuts: [최소, 최대] | None, flashes, pops, freezes, blacks,
          segments: [{start, end, anchor_shot, shots, similarity, guessed}], images: [{file, caption, extra}]}
    extra 이미지(구간 끝 프레임, 4번째부터의 튐 의심)는 더 볼 때만 준다.
    """
    issues: list[str] = []
    fails: list[str] = []
    if not length:
        return {"verdict": "fail", "issues": ["영상을 읽을 수 없습니다."], "notes": [], "cuts": [], "expected_cuts": None, "flashes": [], "pops": [], "freezes": [], "blacks": [], "segments": [], "images": []}
    errors = decode_errors(video)
    if errors:
        fails.append(f"디코드 오류 {errors}건")
    if seconds and length + SHORT_BY < float(seconds):
        fails.append(f"길이 부족: {length:.1f}초 (요청 {float(seconds):g}초)")

    scores = frame_scores(video)
    cuts, flashes = find_cuts(scores)
    flash_times = [t for pair_ in flashes for t in pair_]
    cuts = sorted(cuts + find_split_cuts(video, scores, [*cuts, *flash_times]))
    plan = plan_segments(covers, anchors)
    notes: list[str] = []
    # 기대 하드컷 수는 범위다. 앵커 없이 담은 샷은 앞 샷에 이어질 수도(작업자가 일부러 이어 만든 경우),
    # 프롬프트대로 따로 나뉠 수도 있다(2026-12-09 실제 테이크에서 둘 다 흔함).
    anchored_plan = [s for s in plan if s["anchor"]]
    anchored = len(anchored_plan)
    expected = (max(anchored - 1, 0), max(len(covers), anchored) - 1) if anchored else None
    cut_text = ", ".join(f"{t:.1f}초" for t in cuts) or "없음"
    if expected is not None and not expected[0] <= len(cuts) <= expected[1]:
        want = f"{expected[0]}개" if expected[0] == expected[1] else f"{expected[0]}~{expected[1]}개"
        issues.append(f"하드컷 {len(cuts)}개 ({cut_text}). 보낸 앵커 {anchored}개·담은 샷 {len(covers)}개라면 {want}")
    elif anchored and len(cuts) != anchored - 1:
        notes.append(f"앵커 없이 담은 샷이 하드컷으로 나뉨: 하드컷 {len(cuts)}개 ({cut_text}), 보낸 앵커 {anchored}개. 프롬프트가 나누라고 했으면 정상")
    for start, end in flashes:
        issues.append(f"{start:.1f}~{end:.1f}초 화면이 연달아 크게 바뀜 (번쩍임·깜빡임?)")

    # 튐 의심: 컷·번쩍임 바로 옆은 전환의 일부라 빼고, 0.5초 안에 붙은 것은 하나로 묶는다.
    # 셋 이상 몰려 있으면 빠른 동작일 가능성이 커서 참고로만 적는다.
    near = [*cuts, *(t for pair_ in flashes for t in pair_)]
    groups: list[list[dict[str, float]]] = []
    for pop in find_pops(scores):
        if any(abs(pop["at"] - t) <= 0.3 for t in near):
            continue
        if groups and pop["at"] - groups[-1][-1]["at"] <= POP_GROUP:
            groups[-1].append(pop)
        else:
            groups.append([pop])
    pops = []
    for group in groups:
        top = max(group, key=lambda p: p["score"])
        if len(group) >= 3:
            notes.append(f"{group[0]['at']:.1f}~{group[-1]['at']:.1f}초 큰 변화가 몰려 있음 (빠른 동작이면 정상)")
        else:
            pops.append(top)
            issues.append(f"{top['at']:.1f}초 약한 컷이나 프레임 튐 의심 (변화 {top['score']:.2f})")

    blacks = black_ranges(video, length)
    if blacks:
        issues.append("검은 화면 " + ", ".join(f"{a:.1f}~{b:.1f}초" for a, b in blacks))
    freezes = freeze_ranges(video, length)
    frozen = sum(b - a for a, b in freezes)
    # 화면 전체 기준이라 와이드샷의 작은 인물이 고개만 돌리는 구간도 잡힌다(S87 C08 T6·T7: 0.6~3.2초).
    # 완전히 멈췄다는 뜻이 아니라 '움직임이 거의 없음'으로 알린다. 확대(zoom)나 연속 프레임(strip)으로 확인한다.
    still = ", ".join(f"{a:.1f}~{b:.1f}초" for a, b in freezes)
    if frozen > length * FREEZE_SHARE:
        issues.append(f"움직임이 거의 없는 구간 합계 {frozen:.1f}초 / {length:.1f}초: {still} (고정 숏이거나 작은 인물만 움직이면 정상일 수 있음)")
    elif freezes:
        notes.append(f"움직임이 거의 없는 구간: {still} (작은 인물의 작은 움직임은 잡히지 않음 · 완전 정지인지는 연속 프레임으로 확인)")

    # 구간과 앵커 짝짓기: 하드컷 수가 보낸 앵커와 맞으면 순서대로, 아니면 구간마다 가장 닮은 앵커를 순서를 지키며 고른다.
    bounds = [0.0, *cuts, length]
    spans = list(zip(bounds, bounds[1:]))
    firsts = [start + (0.05 if index else 0.0) for index, (start, _) in enumerate(spans)]
    usable = [s for s in anchored_plan if Path(s["anchor"]).is_file()]
    if usable and len(spans) == len(usable):
        chosen = [(seg, similarity(Path(seg["anchor"]), video, at)) for seg, at in zip(usable, firsts)]
        guessed = False
    else:
        chosen, low, guessed = [], 0, bool(usable)
        for at in firsts:
            best = None
            for index in range(low, len(usable)):
                score = similarity(Path(usable[index]["anchor"]), video, at)
                if score is not None and (best is None or score > best[1]):
                    best = (index, score)
            if best is not None and best[1] >= SIMILAR_MIN:
                chosen.append((usable[best[0]], best[1]))
                low = best[0] + 1
            else:
                chosen.append((None, best[1] if best else None))

    if guessed:
        # 짝지은 구간이 담은 샷을 다시 정한다: 앵커 샷부터 다음 구간 앞까지. 사이에 짝 없는 구간이 있으면 그 샷들은 그 구간 몫이다.
        chosen = [({**seg, "shots": _own_shots(covers, chosen, index)} if seg else None, score) for index, (seg, score) in enumerate(chosen)]
    segments: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    for index, ((start, end), first, (seg, score)) in enumerate(zip(spans, firsts, chosen)):
        name = f"구간 {index + 1} ({start:.1f}~{end:.1f}초)"
        info: dict[str, Any] = {"start": round(start, 2), "end": round(end, 2), "anchor_shot": None, "shots": [], "similarity": score, "guessed": guessed}
        if seg:
            info.update({"anchor_shot": seg["anchor_shot"], "shots": seg["shots"]})
            name += " · 샷 " + "+".join(seg["shots"])
            if len(seg["shots"]) > 1:
                name += f" ({seg['anchor_shot']} 앵커로 이어서)"
            if guessed:
                name += " (가장 닮은 앵커로 추정)"
            if score is not None and score < SIMILAR_MIN:
                issues.append(f"{name}: 첫 프레임 구도가 앵커와 다름 (유사도 {score:.2f})")
            made = pair((Path(seg["anchor"]), None), (video, first), out_dir / f"seg{index + 1}_anchor.jpg")
            if made:
                images.append({"file": str(made), "caption": f"{name}: 위 = 보낸 앵커 {seg['anchor_shot']}, 아래 = 구간 첫 프레임 ({first:.2f}초)", "extra": False})
        else:
            # 앞뒤로 짝지은 구간 사이에 담긴 샷이 이 구간일 것이다. 그중 앵커 없이 담은 샷이 있으면 그 샷으로 보고 참고로만 적는다.
            between = _between(covers, chosen, index)
            loose = [label for label in between if label not in {s["anchor_shot"] for s in usable}]
            info["shots"] = between
            if loose:
                name += f" · 샷 {'+'.join(loose)}로 추정 (앵커 없이 담은 샷)"
                notes.append(f"{name}: 앵커 없이 만든 구간으로 보임")
            elif usable:
                issues.append(f"{name}: 보낸 앵커 중 닮은 것이 없음" + (f" (가장 높은 유사도 {score:.2f})" if score is not None else "") + (f". 순서로는 샷 {'+'.join(between)}" if between else ""))
            made = grab(video, first, out_dir / f"seg{index + 1}_first.jpg")
            if made:
                images.append({"file": str(made), "caption": f"{name}: 첫 프레임 ({first:.2f}초)", "extra": False})
        # 기본으로 주는 것은 앵커 비교와 중간 프레임. 끝 프레임은 더 볼 때(extra)만.
        for tag, at, extra in (("mid", (start + end) / 2, False), ("end", max(start, end - 0.1), True)):
            made = grab(video, at, out_dir / f"seg{index + 1}_{tag}.jpg")
            if made:
                images.append({"file": str(made), "caption": f"{name}: {'중간' if tag == 'mid' else '끝'} ({at:.2f}초)", "extra": extra})
        segments.append(info)
    for number, pop in enumerate(pops, 1):
        made = pair((video, max(pop["at"] - 1 / 24, 0)), (video, pop["at"]), out_dir / f"pop{number}.jpg")
        if made:
            images.append({"file": str(made), "caption": f"튐 의심 {pop['at']:.2f}초: 위 = 직전 프레임, 아래 = 그 프레임", "extra": number > MAX_POP_IMAGES})

    verdict = "fail" if fails else ("warn" if issues else "pass")
    return {
        "verdict": verdict,
        "issues": fails + issues,
        "notes": notes,
        "length": round(length, 2),
        "cuts": cuts,
        "expected_cuts": list(expected) if expected else None,
        "flashes": flashes,
        "pops": pops,
        "freezes": freezes,
        "blacks": blacks,
        "segments": segments,
        "images": images,
    }
