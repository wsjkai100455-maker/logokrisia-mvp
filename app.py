"""
Logokrisia MVP (Beta)
내부 구성 (이용자 화면에는 표시하지 않음)
- 정책·검열·받아쓰기: Google Gemini API
- 상용 음원 인식: AudD / 음원 지문: AcoustID·MusicBrainz
- 국내 저작권 등록부: 한국저작권위원회 (공공데이터포털, odcloud)
"""

import os
import json
import time
import tempfile
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import requests
import pandas as pd
import streamlit as st

# ─────────────────────────────────────────────
# 0. 기본 설정
# ─────────────────────────────────────────────
st.set_page_config(page_title="Logokrisia · 공개 전 리스크 진단", page_icon="🛡️", layout="wide")

ENGINE_NAME = "Logokrisia AI v0.1"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
MAX_DURATION_SEC = 30 * 60
MUSIC_CLIP_SEC = 15
GEMINI_BASE = "https://generativelanguage.googleapis.com"

LEVEL = {1: "🟡 광고 제한 가능", 2: "🟠 연령 제한·삭제 가능", 3: "🔴 삭제·계정 제재 가능"}

POLICY_LINKS = {
    "YouTube 커뮤니티 가이드": "https://www.youtube.com/howyoutubeworks/policies/community-guidelines/",
    "YouTube 광고주 친화적 콘텐츠 가이드": "https://support.google.com/youtube/answer/6162278",
    "Instagram 커뮤니티 가이드라인": "https://help.instagram.com/477434105621119",
    "TikTok 커뮤니티 가이드라인": "https://www.tiktok.com/community-guidelines",
}

CATS = {
    "sexual": ("성적 콘텐츠·노출", "과도한 노출 및 성적인 콘텐츠 / 광고주 가이드: 성적인 콘텐츠",
               "나체 및 성적 활동", "민감하고 성숙한 주제"),
    "child_safety": ("아동 안전", "아동 안전", "아동 성적 착취·학대", "청소년 안전과 복지"),
    "harassment": ("괴롭힘·모욕·명예훼손 소지", "괴롭힘 및 사이버 폭력", "괴롭힘 및 따돌림", "안전과 예의: 괴롭힘"),
    "hate": ("혐오 표현", "증오성 발언", "혐오 발언", "안전과 예의: 혐오 행위"),
    "violence": ("폭력·잔인한 장면", "폭력적이거나 노골적인 콘텐츠 / 광고주 가이드: 폭력",
                 "폭력적이고 노골적인 콘텐츠", "민감하고 성숙한 주제: 충격적 콘텐츠"),
    "self_harm": ("자해·자살", "자살, 자해 및 섭식 장애", "자살 및 자해", "정신 및 행동 건강"),
    "dangerous": ("위험한 행위·챌린지", "유해하거나 위험한 콘텐츠", "위험한 행위", "위험한 활동과 챌린지"),
    "regulated": ("약물·술·담배·무기·도박", "판매 규제 상품 / 광고주 가이드: 약물·담배·총기",
                  "규제 상품", "규제 상품 및 상업 활동"),
    "profanity": ("욕설·비속어", "광고주 가이드: 부적절한 언어", "추천 노출 제한 가능", "안전과 예의"),
    "misinformation": ("허위정보(의료·선거 등)", "잘못된 정보", "허위 정보", "무결성과 진정성: 잘못된 정보"),
    "third_party_content": ("타인 저작물·로고·캐릭터 노출", "저작권 / 상표", "지적재산권", "지적재산권"),
    "privacy": ("개인정보 노출", "개인정보 보호", "개인정보 침해", "개인정보 보호"),
    "ad_disclosure": ("광고 표시 누락(뒷광고)", "유료 PPL 및 보증 / 공정위 추천·보증 심사지침",
                      "브랜디드 콘텐츠", "브랜디드 콘텐츠"),
}


def get_secret(name, default=None):
    try:
        value = st.secrets[name]
        return value if str(value).strip() != "" else default
    except Exception:
        return os.environ.get(name, default)


SHOW_STATUS = str(get_secret("SHOW_STATUS", "")).lower() == "true"   # 관리자용 연결 상태 표시
SHOW_DEBUG = str(get_secret("SHOW_DEBUG", "")).lower() == "true"     # 관리자용 상세 오류 표시


# ─────────────────────────────────────────────
# 1. 접속 비밀번호
# ─────────────────────────────────────────────
def password_gate():
    pw = get_secret("APP_PASSWORD")
    if not pw or st.session_state.get("auth_ok"):
        return True
    st.title("🛡️ Logokrisia")
    entered = st.text_input("접속 비밀번호를 입력하세요", type="password")
    if entered:
        if entered == pw:
            st.session_state["auth_ok"] = True
            st.rerun()
        else:
            st.error("비밀번호가 맞지 않습니다.")
    return False


if not password_gate():
    st.stop()


# ─────────────────────────────────────────────
# 2. 공통 도구
# ─────────────────────────────────────────────
def run(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[-500:] or "외부 프로그램 실행 실패")
    return result.stdout


def probe_duration(path):
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
               "-of", "default=noprint_wrappers=1:nokey=1", str(path)])
    return float(out.strip())


def has_audio(path):
    try:
        out = run(["ffprobe", "-v", "error", "-select_streams", "a",
                   "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)])
        return "audio" in out
    except Exception:
        return False


def compress_for_ai(src, dst, is_video):
    if is_video:
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", "scale=-2:360", "-r", "2",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "32",
             "-c:a", "aac", "-b:a", "64k", "-ac", "1", str(dst)])
    else:
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn",
             "-ac", "1", "-b:a", "64k", str(dst)])


def cut_clip(src, start, length, dst):
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(start), "-t", str(length),
         "-i", str(src), "-vn", "-ac", "2", "-ar", "44100", "-b:a", "128k", str(dst)])


def fmt_time(sec):
    if sec is None:
        return "-"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def post_with_retry(url, tries=3, **kwargs):
    kwargs.setdefault("timeout", 180)
    resp = None
    for i in range(tries):
        try:
            resp = requests.post(url, **kwargs)
        except requests.RequestException as e:
            if i == tries - 1:
                raise RuntimeError(f"네트워크 오류: {e}")
            time.sleep(2 * (i + 1))
            continue
        if resp.status_code in (429, 500, 502, 503) and i < tries - 1:
            time.sleep(5 * (i + 1))
            continue
        return resp
    return resp


def warn(rep, user_msg, detail=None):
    """이용자에게는 쉬운 안내만, 상세 원문은 관리자 모드에서만"""
    if user_msg not in rep["warnings"]:
        rep["warnings"].append(user_msg)
    if detail:
        rep["debug"].append(f"{user_msg} → {detail}")


# ─────────────────────────────────────────────
# 3. AI 정책 분석 엔진
# ─────────────────────────────────────────────
def gemini_upload(path, mime, key):
    size = path.stat().st_size
    r = requests.post(
        f"{GEMINI_BASE}/upload/v1beta/files",
        headers={"x-goog-api-key": key, "X-Goog-Upload-Protocol": "resumable",
                 "X-Goog-Upload-Command": "start",
                 "X-Goog-Upload-Header-Content-Length": str(size),
                 "X-Goog-Upload-Header-Content-Type": mime,
                 "Content-Type": "application/json"},
        json={"file": {"display_name": path.name}}, timeout=60)
    if not r.ok:
        raise RuntimeError(f"upload start {r.status_code}: {r.text[:300]}")
    upload_url = r.headers.get("x-goog-upload-url")
    with open(path, "rb") as f:
        r2 = requests.post(upload_url,
                           headers={"Content-Length": str(size), "X-Goog-Upload-Offset": "0",
                                    "X-Goog-Upload-Command": "upload, finalize"},
                           data=f, timeout=600)
    if not r2.ok:
        raise RuntimeError(f"upload {r2.status_code}: {r2.text[:300]}")
    info = r2.json()["file"]
    for _ in range(100):
        state = info.get("state")
        if state == "ACTIVE":
            return info
        if state == "FAILED":
            raise RuntimeError("file processing failed")
        time.sleep(3)
        info = requests.get(f"{GEMINI_BASE}/v1beta/{info['name']}",
                            headers={"x-goog-api-key": key}, timeout=30).json()
    raise RuntimeError("file processing timeout")


def gemini_delete(name, key):
    try:
        requests.delete(f"{GEMINI_BASE}/v1beta/{name}", headers={"x-goog-api-key": key}, timeout=30)
    except Exception:
        pass


BAD_MODEL_WORDS = ("tts", "image", "live", "embedding", "audio", "native", "robotics", "computer", "learnlm")


def gemini_model_candidates(key, preferred):
    base = [m for m in (preferred, "gemini-flash-latest", "gemini-flash-lite-latest") if m]
    try:
        r = requests.get(f"{GEMINI_BASE}/v1beta/models", headers={"x-goog-api-key": key},
                         params={"pageSize": 1000}, timeout=30)
        names = [m["name"].split("/")[-1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        if names:
            flash = sorted([n for n in names if "flash" in n
                            and not any(b in n for b in BAD_MODEL_WORDS)], reverse=True)
            base = [m for m in base if m in names] + flash
    except Exception:
        pass
    out = []
    for m in base:
        if m not in out:
            out.append(m)
    return out[:4]


def build_prompt(is_video, strict):
    cats = "\n".join(f"- {k}: {v[0]}" for k, v in CATS.items())
    media = "영상(화면+소리)" if is_video else "음원(소리만)"
    level = {
        "보수적": "애매하더라도 위험 가능성이 조금이라도 있으면 기록하세요.",
        "보통": "실제로 제재나 광고 제한을 받을 가능성이 있는 경우만 기록하세요.",
    }[strict]
    return f"""당신은 YouTube·Instagram·TikTok 정책과 한국 콘텐츠 심의·광고 표시 실무를 잘 아는 사전 검수 보조자입니다.
첨부된 {media}을(를) 처음부터 끝까지 확인하고, 공개 전에 창작자가 알아야 할 위험을 찾으세요.
법적 판단이 아니라 창작자의 의사결정을 돕는 것이 목적입니다. {level}
화면에 보이는 타인의 로고·캐릭터·TV/영화 화면·다른 사람의 사진 등은 third_party_content로 기록하세요.
답변에 AI 모델명이나 회사명을 언급하지 마세요.

반드시 아래 JSON 형식으로만, 한국어로 답하세요.
{{
  "summary": "전체 의견 3~4문장",
  "transcript": [{{"time": "MM:SS", "text": "들리는 말이나 가사 (최대 150줄)"}}],
  "issues": [{{
    "time": "MM:SS~MM:SS",
    "source": "음성 | 화면 | 화면 속 글자 | 음악",
    "category": "아래 분류 키 중 하나",
    "severity": 1,
    "evidence": "무엇이 왜 문제인지 구체적으로",
    "suggestion": "창작 의도를 살리는 수정 대안"
  }}],
  "music_segments": [{{"start_sec": 0, "end_sec": 0, "description": "배경음악이나 삽입곡 설명"}}],
  "monetization_notes": ["광고 수익 관점에서 주의할 점"],
  "checklist": ["공개 전에 확인할 일 (5개 이내)"]
}}
severity: 1=광고 제한 가능, 2=연령 제한·삭제 가능, 3=삭제·계정 제재 가능
category 분류 키:
{cats}
문제가 없으면 issues는 빈 배열로 두세요. 음원이면 화면 관련 항목은 만들지 마세요."""


def parse_json(text):
    s, e = text.find("{"), text.rfind("}")
    if s == -1 or e == -1:
        raise RuntimeError("no JSON in response")
    return json.loads(text[s:e + 1])


def gemini_analyze(key, file_info, prompt, preferred):
    body = {
        "contents": [{"parts": [
            {"file_data": {"mime_type": file_info["mimeType"], "file_uri": file_info["uri"]}},
            {"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2,
                             "maxOutputTokens": 16000, "mediaResolution": "MEDIA_RESOLUTION_LOW"},
        "safetySettings": [{"category": c, "threshold": "BLOCK_NONE"} for c in
                           ("HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
                            "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")],
    }
    errors = []
    for model in gemini_model_candidates(key, preferred):
        r = post_with_retry(f"{GEMINI_BASE}/v1beta/models/{model}:generateContent",
                            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                            json=body, timeout=600)
        if not r.ok:
            errors.append(f"{model}: {r.status_code} {r.text[:150]}")
            continue
        j = r.json()
        block = (j.get("promptFeedback") or {}).get("blockReason")
        cand = (j.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []))
        if block or (not text and cand.get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII")):
            return {"blocked": block or cand.get("finishReason"), "model": model}
        if not text:
            errors.append(f"{model}: empty ({cand.get('finishReason')})")
            continue
        try:
            data = parse_json(text)
        except Exception as e:
            errors.append(f"{model}: {e}")
            continue
        data["model"] = model
        return data
    raise RuntimeError(" / ".join(errors[-3:]) or "no available model")


def issue_row(it):
    cat = it.get("category", "")
    info = CATS.get(cat, (cat or "기타", "-", "-", "-"))
    try:
        sev = min(max(int(it.get("severity", 1)), 1), 3)
    except Exception:
        sev = 1
    return {"위치": it.get("time", "-"), "출처": it.get("source", "-"), "유형": info[0],
            "위험도": LEVEL[sev], "근거": it.get("evidence", ""), "수정 제안": it.get("suggestion", ""),
            "YouTube": info[1], "Instagram": info[2], "TikTok": info[3], "_sev": sev}


# ─────────────────────────────────────────────
# 4. 저작권 진단
# ─────────────────────────────────────────────
def plan_music_starts(duration, segs, n):
    starts = []
    for s in segs or []:
        try:
            a = float(s.get("start_sec", 0))
            b = float(s.get("end_sec", a + MUSIC_CLIP_SEC))
        except Exception:
            continue
        if a >= duration:
            continue
        mid = max(0.0, min(duration - MUSIC_CLIP_SEC, (a + b) / 2 - MUSIC_CLIP_SEC / 2))
        starts.append(round(mid, 1))
    starts = sorted(set(starts))
    if starts:
        return starts[:n], "AI가 감지한 음악 구간 집중 검사"
    if duration <= MUSIC_CLIP_SEC:
        return [0.0], "전체 검사"
    k = max(1, min(n, int(duration // MUSIC_CLIP_SEC)))
    step = (duration - MUSIC_CLIP_SEC) / max(k - 1, 1)
    return [round(i * step, 1) for i in range(k)], "균등 간격 검사"


def audd_scan(src, starts, token, workdir):
    found, errors = {}, []
    for i, s in enumerate(starts):
        clip = workdir / f"music_{i}.mp3"
        try:
            cut_clip(src, s, MUSIC_CLIP_SEC, clip)
        except Exception:
            continue
        r = post_with_retry("https://api.audd.io/",
                            data={"api_token": token, "return": "spotify,apple_music"},
                            files={"file": (clip.name, clip.read_bytes(), "audio/mpeg")})
        try:
            j = r.json()
        except Exception:
            errors.append(f"HTTP {r.status_code}")
            continue
        if j.get("status") != "success":
            err = j.get("error", {})
            errors.append(f"{err.get('error_code', '')}: {err.get('error_message', j)}")
            if str(err.get("error_code")) in ("900", "901", "902"):
                break
            continue
        res = j.get("result")
        if res:
            key = (res.get("artist", ""), res.get("title", ""))
            span = f"{fmt_time(s)}~{fmt_time(s + MUSIC_CLIP_SEC)}"
            if key in found:
                found[key]["감지 구간"] += f", {span}"
            else:
                found[key] = {"감지 구간": span, "곡명": res.get("title", ""),
                              "아티스트": res.get("artist", ""), "앨범": res.get("album", ""),
                              "발매일": res.get("release_date", ""),
                              "레이블(권리 추정)": res.get("label", ""), "링크": res.get("song_link", "")}
    return list(found.values()), errors


def acoustid_lookup(src, key):
    fp = json.loads(run(["fpcalc", "-json", str(src)]))
    r = post_with_retry("https://api.acoustid.org/v2/lookup",
                        data={"client": key, "duration": int(fp["duration"]),
                              "fingerprint": fp["fingerprint"], "meta": "recordings releasegroups"})
    j = r.json()
    if j.get("status") != "ok":
        raise RuntimeError(j.get("error", {}).get("message", str(j)))
    rows = []
    for res in j.get("results", []):
        for rec in (res.get("recordings") or [])[:3]:
            rows.append({"일치도(%)": round(res.get("score", 0) * 100, 1),
                         "곡명": rec.get("title", "(제목 정보 없음)"),
                         "아티스트": ", ".join(a.get("name", "") for a in rec.get("artists", [])),
                         "음원 정보": f"https://musicbrainz.org/recording/{rec.get('id')}"})
    return rows


def find_items(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "item":
                return v if isinstance(v, list) else [v]
            got = find_items(v)
            if got is not None:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = find_items(v)
            if got is not None:
                return got
    return None


def kcc_search(keyword, key, endpoint, title_param):
    """한국저작권위원회 저작권 등록부에서 제목(제호)으로 검색"""
    if "odcloud" in endpoint:
        params = {"serviceKey": key, "page": 1, "perPage": 10,
                  "returnType": "JSON", title_param: keyword}
    else:
        params = {"serviceKey": key, "pageNo": 1, "numOfRows": 10, title_param: keyword}
    r = requests.get(endpoint, params=params, timeout=30)
    text = r.text.strip()
    if text.startswith("{"):
        j = r.json()
        items = j.get("data")
        if items is None:
            items = find_items(j)
        if items is None:
            raise RuntimeError(j.get("msg") or j.get("message") or f"HTTP {r.status_code}: {text[:150]}")
        names = {"REG_ID": "등록번호", "CONT_TITLE": "제호(제목)",
                 "AUTHOR_NAME": "저작자", "REG_DATE": "등록일자"}
        return [{names.get(k, k): v for k, v in it.items() if not isinstance(v, (dict, list))}
                for it in items if isinstance(it, dict)]
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise RuntimeError(f"응답을 읽을 수 없습니다: {text[:150]}")
    rows = [{c.tag: (c.text or "").strip() for c in item} for item in root.iter("item")]
    if not rows:
        msg = root.findtext(".//returnAuthMsg") or ""
        if msg and "NORMAL" not in msg.upper():
            raise RuntimeError(msg)
    return rows


# ─────────────────────────────────────────────
# 5. 전체 진단 실행
# ─────────────────────────────────────────────
def analyze(uploaded, work_title, extra_names, cfg):
    rep = {"file": uploaded.name, "warnings": [], "debug": [], "music": [], "music_desc": [],
           "music_mode": "", "acoustid": [], "kcc": [], "issues": [], "transcript": [],
           "summary": "", "monetization": [], "checklist": [], "model": "",
           "duration": 0, "is_video": False}
    keys = {
        "gemini": get_secret("GEMINI_API_KEY"),
        "gemini_model": get_secret("GEMINI_MODEL"),
        "audd": get_secret("AUDD_API_TOKEN"),
        "acoustid": get_secret("ACOUSTID_API_KEY"),
        "datagokr": get_secret("DATA_GO_KR_KEY"),
        "kcc_endpoint": get_secret("KCC_ENDPOINT"),
        "kcc_param": get_secret("KCC_TITLE_PARAM"),
    }

    work = Path(tempfile.mkdtemp())
    ext = Path(uploaded.name).suffix.lower()
    src = work / f"input{ext}"
    src.write_bytes(uploaded.getbuffer())
    is_video = ext in VIDEO_EXT
    rep["is_video"] = is_video

    with st.status("진단을 진행하고 있습니다…", expanded=True) as status:
        status.write("① 파일 정보 확인 중")
        try:
            duration = probe_duration(src)
        except Exception:
            status.update(label="파일을 읽지 못했습니다", state="error")
            st.error("파일을 열 수 없습니다. 손상되었거나 지원하지 않는 형식일 수 있습니다.")
            return None
        if duration > MAX_DURATION_SEC:
            status.update(label="파일이 너무 깁니다", state="error")
            st.error("현재 30분 이하 파일만 진단할 수 있습니다. 영상을 나눠서 올려 주세요.")
            return None
        rep["duration"] = duration
        audio_ok = has_audio(src)
        if not audio_ok:
            warn(rep, "소리가 없는 파일이라 음악·음성 진단을 건너뛰었습니다.")

        # ② AI 정책 분석
        gem_music = []
        if keys["gemini"]:
            status.write("② AI 엔진이 화면·음성을 분석해 정책 위험을 찾는 중 (1~3분)")
            info = None
            try:
                ai_file = work / ("ai.mp4" if is_video else "ai.mp3")
                compress_for_ai(src, ai_file, is_video)
                info = gemini_upload(ai_file, "video/mp4" if is_video else "audio/mpeg", keys["gemini"])
                data = gemini_analyze(keys["gemini"], info, build_prompt(is_video, cfg["strict"]),
                                      keys["gemini_model"])
                rep["model"] = data.get("model", "")
                if data.get("blocked"):
                    rep["issues"].append({
                        "위치": "전체", "출처": "파일 전체", "유형": "매우 노골적·유해한 내용 가능성",
                        "위험도": LEVEL[3],
                        "근거": "AI 안전 필터가 분석 자체를 거부할 만큼 민감한 내용이 감지되었습니다.",
                        "수정 제안": "노골적인 장면·표현이 있는지 직접 확인하세요.",
                        "YouTube": "커뮤니티 가이드 전반", "Instagram": "커뮤니티 가이드라인 전반",
                        "TikTok": "커뮤니티 가이드라인 전반", "_sev": 3})
                    rep["debug"].append(f"blocked: {data['blocked']}")
                else:
                    rep["summary"] = data.get("summary", "")
                    rep["transcript"] = data.get("transcript") or []
                    rep["monetization"] = data.get("monetization_notes") or []
                    rep["checklist"] = data.get("checklist") or []
                    gem_music = data.get("music_segments") or []
                    rep["music_desc"] = gem_music
                    rep["issues"] += [issue_row(it) for it in (data.get("issues") or []) if isinstance(it, dict)]
            except Exception as e:
                warn(rep, "AI 정책 분석을 완료하지 못했습니다. 잠시 후 다시 시도해 주세요. "
                          "(오늘 분석 가능 횟수를 모두 사용했을 수 있습니다.)", str(e))
            finally:
                if info:
                    gemini_delete(info["name"], keys["gemini"])
        else:
            warn(rep, "AI 정책 분석 엔진이 연결되지 않아 이 항목을 건너뛰었습니다.")

        # ③ 상용 음원 인식
        if audio_ok and keys["audd"] and cfg["music_segments"] > 0:
            status.write("③ 상용 음원 인식 DB와 대조 중")
            starts, mode = plan_music_starts(duration, gem_music, cfg["music_segments"])
            rep["music_mode"] = f"{mode} · {len(starts)}개 구간"
            try:
                rep["music"], errs = audd_scan(src, starts, keys["audd"], work)
                if errs:
                    warn(rep, "상용 음원 인식 중 일부 구간을 확인하지 못했습니다.", "; ".join(errs[:3]))
            except Exception as e:
                warn(rep, "상용 음원 인식을 완료하지 못했습니다.", str(e))

        # ④ 글로벌 음원 지문 대조
        if audio_ok and keys["acoustid"]:
            status.write("④ 글로벌 음원 지문 DB와 대조 중")
            try:
                rep["acoustid"] = acoustid_lookup(src, keys["acoustid"])
            except Exception as e:
                warn(rep, "글로벌 음원 지문 대조를 완료하지 못했습니다.", str(e))

        # ⑤ 국내 저작권 등록부
        if keys["datagokr"] and keys["kcc_endpoint"] and keys["kcc_param"]:
            status.write("⑤ 국내 저작권 등록부 조회 중")
            words = [work_title] + [w.strip() for w in extra_names.split(",")]
            words += [m["곡명"] for m in rep["music"]][:5]
            words += [a["곡명"] for a in rep["acoustid"] if a["일치도(%)"] >= 80][:2]
            seen = []
            for w in words:
                if w and w not in seen:
                    seen.append(w)
            for w in seen[:8]:
                try:
                    for row in kcc_search(w, keys["datagokr"], keys["kcc_endpoint"], keys["kcc_param"]):
                        rep["kcc"].append({"검색어": w, **row})
                except Exception as e:
                    warn(rep, "국내 저작권 등록부 조회를 완료하지 못했습니다.", f"'{w}': {e}")
                    break
        else:
            warn(rep, "국내 저작권 등록부가 연결되지 않아 이 항목을 건너뛰었습니다.")

        status.update(label="진단 완료", state="complete", expanded=False)
    return rep


# ─────────────────────────────────────────────
# 6. 결과 화면
# ─────────────────────────────────────────────
def overall_grade(rep):
    sev = max([i["_sev"] for i in rep["issues"]], default=0)
    strong = any(a["일치도(%)"] >= 80 for a in rep["acoustid"])
    if sev >= 3 or rep["music"] or strong:
        return "🔴 높음"
    if sev >= 1 or rep["kcc"]:
        return "🟡 주의"
    return "🟢 낮음"


def build_markdown(rep):
    md = ["# Logokrisia 사전 진단 리포트", f"- 파일: {rep['file']}",
          f"- 길이: {fmt_time(rep['duration'])}", f"- 분석 엔진: {ENGINE_NAME}",
          f"- 종합 위험도: {overall_grade(rep)}", "",
          "> 본 리포트는 법적 판단이 아닌 창작자 의사결정 보조 자료입니다.", ""]
    if rep["summary"]:
        md += ["## 종합 의견", rep["summary"], ""]
    md += ["## 상용 음원 인식"]
    md += [f"- {m['감지 구간']} | {m['아티스트']} - {m['곡명']} ({m['레이블(권리 추정)']})"
           for m in rep["music"]] or ["- 감지된 상용 음악 없음"]
    md += ["", "## 글로벌 음원 지문 대조"]
    md += [f"- {a['일치도(%)']}% | {a['아티스트']} - {a['곡명']}" for a in rep["acoustid"]] or ["- 일치 결과 없음"]
    md += ["", f"## 국내 저작권 등록부 검색: {len(rep['kcc'])}건", "", "## 플랫폼 정책 위험"]
    md += [f"- {i['위치']} [{i['출처']}] {i['유형']} {i['위험도']} — {i['근거']} → 제안: {i['수정 제안']}"
           for i in rep["issues"]] or ["- 탐지된 위험 없음"]
    if rep["monetization"]:
        md += ["", "## 광고 수익 관점"] + [f"- {x}" for x in rep["monetization"]]
    if rep["checklist"]:
        md += ["", "## 공개 전 체크리스트"] + [f"- [ ] {x}" for x in rep["checklist"]]
    md += ["", "---", "국내 저작권 등록정보 출처: 한국저작권위원회 (공공누리 제1유형)"]
    return "\n".join(md)


def render(rep):
    st.subheader(f"📋 진단 결과 — {rep['file']}")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("종합 위험도", overall_grade(rep))
    c2.metric("감지된 상용 음악", f"{len(rep['music'])}곡")
    c3.metric("정책 위험 항목", f"{len(rep['issues'])}건")
    c4.metric("분석 엔진", ENGINE_NAME)
    for w in rep["warnings"]:
        st.warning(w)
    if SHOW_DEBUG and (rep["debug"] or rep["model"]):
        with st.expander("🔧 관리자용 상세 정보"):
            st.write(f"내부 모델: {rep['model'] or '-'}")
            for d in rep["debug"]:
                st.code(d)

    t1, t2, t3, t4, t5 = st.tabs(["🎵 저작권", "🚦 플랫폼 정책", "💡 수정 가이드", "📝 음성 전사", "📄 리포트 받기"])

    with t1:
        st.markdown("#### 상용 음원 인식")
        if rep["music_mode"]:
            st.caption(rep["music_mode"])
        if rep["music"]:
            st.dataframe(pd.DataFrame(rep["music"]), width="stretch", hide_index=True,
                         column_config={"링크": st.column_config.LinkColumn("링크")})
            st.caption("감지된 곡은 YouTube 저작권 클레임 가능성이 높습니다. 사용 허락을 받았는지 확인하거나 무료 음원으로 교체하세요.")
        else:
            st.info("감지된 상용 음악이 없습니다.")
        if rep["music_desc"]:
            st.markdown("##### AI가 감지한 음악 구간")
            st.dataframe(pd.DataFrame([{"구간": f"{fmt_time(m.get('start_sec'))}~{fmt_time(m.get('end_sec'))}",
                                        "설명": m.get("description", "")} for m in rep["music_desc"]
                                       if isinstance(m, dict)]),
                         width="stretch", hide_index=True)

        third = [i for i in rep["issues"] if i["유형"] == CATS["third_party_content"][0]]
        if third:
            st.markdown("##### 화면 속 타인 저작물·로고·캐릭터")
            st.dataframe(pd.DataFrame(third).drop(columns=["_sev"]), width="stretch", hide_index=True)

        st.markdown("#### 글로벌 음원 지문 대조")
        if rep["acoustid"]:
            st.dataframe(pd.DataFrame(rep["acoustid"]), width="stretch", hide_index=True,
                         column_config={"음원 정보": st.column_config.LinkColumn("음원 정보")})
        else:
            st.info("일치하는 음원이 없습니다. (영상 속 짧은 배경음악은 위 상용 음원 인식 결과를 참고하세요.)")

        st.markdown("#### 국내 저작권 등록부")
        if rep["kcc"]:
            st.dataframe(pd.DataFrame(rep["kcc"]), width="stretch", hide_index=True)
            st.caption("같거나 비슷한 제목의 등록 저작물이 있다는 뜻입니다. 실제 동일 저작물인지는 확인이 필요합니다.")
        else:
            st.info("검색 결과가 없습니다.")

    with t2:
        if rep["issues"]:
            st.dataframe(pd.DataFrame(rep["issues"]).drop(columns=["_sev"]),
                         width="stretch", hide_index=True)
        else:
            st.success("탐지된 정책 위험이 없습니다.")
        st.markdown("#### 정책 원문 확인")
        for name, url in POLICY_LINKS.items():
            st.markdown(f"- [{name}]({url})")

    with t3:
        if rep["summary"]:
            st.markdown("#### 종합 의견")
            st.write(rep["summary"])
        if rep["issues"]:
            st.markdown("#### 구간별 수정 제안")
            for i in rep["issues"]:
                st.markdown(f"- **{i['위치']} · {i['유형']}** — {i['수정 제안'] or '-'}")
        if rep["monetization"]:
            st.markdown("#### 광고 수익 관점 주의점")
            for x in rep["monetization"]:
                st.markdown(f"- {x}")
        if rep["checklist"]:
            st.markdown("#### 공개 전 체크리스트")
            for n, x in enumerate(rep["checklist"]):
                st.checkbox(str(x), key=f"chk_{n}")
        st.caption("정책은 자주 바뀌므로 최종 공개 전 각 플랫폼 정책 원문을 확인하세요.")

    with t4:
        if rep["transcript"]:
            st.dataframe(pd.DataFrame([{"시간": t.get("time", ""), "내용": t.get("text", "")}
                                       for t in rep["transcript"] if isinstance(t, dict)]),
                         width="stretch", hide_index=True)
        else:
            st.info("받아쓴 음성이 없습니다.")

    with t5:
        st.download_button("📥 리포트 다운로드 (.md)", build_markdown(rep).encode("utf-8"),
                           file_name=f"logokrisia_report_{Path(rep['file']).stem}.md",
                           mime="text/markdown")


# ─────────────────────────────────────────────
# 7. 메인 화면
# ─────────────────────────────────────────────
with st.sidebar:
    st.header("⚙️ 진단 설정")
    strict = st.radio("판정 기준", ["보수적", "보통"], index=0,
                      help="보수적: 애매한 것도 표시 / 보통: 실제 제재 가능성이 있는 것만 표시")
    music_segments = st.slider("음원 인식 검사 구간 수", 0, 10, 4,
                               help="영상 1개당 상용 음원을 확인할 구간 수입니다.")
    if SHOW_STATUS:
        st.divider()
        st.subheader("🔌 엔진 연결 상태 (관리자)")
        for label, ok in [
            ("검열·정책·받아쓰기 AI", get_secret("GEMINI_API_KEY")),
            ("상용 음원 인식 DB", get_secret("AUDD_API_TOKEN")),
            ("글로벌 음원 지문 DB", get_secret("ACOUSTID_API_KEY")),
            ("국내 저작권 등록부", get_secret("DATA_GO_KR_KEY") and get_secret("KCC_ENDPOINT")
             and get_secret("KCC_TITLE_PARAM")),
        ]:
            st.write(("✅ " if ok else "⚪ ") + label)

st.title("🛡️ Logokrisia")
st.caption(f"창작물을 공개하기 전에 저작권·플랫폼 정책 위험을 미리 확인하는 AI 사전 진단 · {ENGINE_NAME} Beta")
st.info("이 결과는 법적 판결이 아닌 **창작자 의사결정 보조 리포트**입니다. 최종 판단은 권리자 확인과 각 플랫폼 정책 원문을 기준으로 해 주세요.")

uploaded = st.file_uploader("영상 또는 음원 파일을 올려 주세요 (최대 200MB · 30분)",
                            type=sorted(e[1:] for e in VIDEO_EXT | AUDIO_EXT))
col1, col2 = st.columns(2)
work_title = col1.text_input("작품 제목 (선택)")
extra_names = col2.text_input("사용한 곡·소재 이름 (선택, 쉼표로 구분)")
consent = st.checkbox("진단을 위해 파일이 외부 처리 서비스로 전송되는 것에 동의합니다. (아래 안내 참고)")
with st.expander("외부 처리 안내"):
    st.markdown(
        "- **AI 분석 처리:** Google LLC (미국) — 화면·음성 분석. 현재 베타 무료 등급으로 운영되어 "
        "전송된 내용이 해당 사업자의 서비스 개선에 활용될 수 있습니다. 분석 직후 삭제를 요청합니다.\n"
        "- **음원 인식:** AudD (미국), AcoustID (에스토니아) — 음원 일부 또는 음향 지문 전송\n"
        "- **저작권 등록부 조회:** 한국저작권위원회 — 작품 제목·곡명만 전송\n"
        "- 미공개 고객 작품 등 민감한 파일은 업로드하지 마세요.")

if st.button("🔍 진단 시작", type="primary", disabled=not (uploaded and consent)):
    result = analyze(uploaded, work_title, extra_names, {"strict": strict, "music_segments": music_segments})
    if result:
        st.session_state["report"] = result

if "report" in st.session_state:
    render(st.session_state["report"])

st.divider()
st.caption("국내 저작권 등록정보 출처: 한국저작권위원회 (공공누리 제1유형) · © Logokrisia")
