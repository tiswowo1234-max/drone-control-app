"""사건 사진 AI(LLM) 판별 (docs/api.md 14.5, 2026-11-30 켬).

조원 `drone-localization-main/incident_detection/LLM_detects`(config.py, schema.py, detector.py, prompts/*.j2)를
서버로 옮긴 것이다. 출처·고친 곳은 `server/drone_server/SOURCE_LLM.md`.
- OpenAI Responses API + Structured Outputs: 답이 `Detection` JSON 형식에 꼭 맞아야 한다(조원 방식 그대로).
- 프롬프트 문장은 조원 템플릿과 같다. jinja2 의존을 없애려고 파이썬으로 같은 결과를 만든다.
- API 키: 환경 변수 `OPENAI_API_KEY` → `server/.env` → 저장소 맨 위 `.env`의 `OPENAI_API_KEY=...` 순서 (git에 올리지 않는다).
- 사진 위아래: 검은 테두리로는 알 수 없어 LLM이 판단한다(2026-11-30 사용자 결정) — 시스템 프롬프트에 한 단락 추가.
- 비용: 호출마다 `server/logs/llm_spend.csv`에 적고, 합계가 `[incident] llm_stop_at_usd`에 닿으면 더 부르지 않는다.
- `detect_backend = "fake"`: API 없이 정해진 가짜 결과 (시험·시연용, 비용 0).
"""
from __future__ import annotations

import asyncio
import base64
import csv
import logging
import os
import time
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from .settings import IncidentCfg

log = logging.getLogger("drone_server.detector")

SERVER_DIR = Path(__file__).resolve().parents[1]
ENV_FILE = SERVER_DIR / ".env"
ENV_FILES = (ENV_FILE, SERVER_DIR.parent / ".env")   # server/.env, 저장소 맨 위 .env
SPEND_LOG = SERVER_DIR / "logs" / "llm_spend.csv"

# 조원 config.py PRICES (USD / 1M tokens, 2026-11-16 확인값). 모델을 바꾸면 여기에 가격을 넣어야 비용이 기록된다
PRICES = {
    "gpt-6-luna": {"input": 0.10, "cached": 0.01, "cache_write_30m": 0.125, "output": 0.50},
    "gpt-6.1-terra": {"input": 1.00, "cached": 0.05, "cache_write_30m": 1.25, "cache_write_12h": 2.50,
                      "output": 5.00},
    "gpt-5-mini": {"input": 0.25, "cached": 0.025, "output": 2.00},
    "gpt-5.4-mini": {"input": 0.75, "cached": 0.075, "output": 4.50},
}
SPEND_FIELDS = ["timestamp", "incident_id", "model", "input_tokens", "cached_tokens", "cache_write_tokens",
                "output_tokens", "reasoning_tokens", "cost_usd"]

# 조원 config.py 기본값 (프롬프트에 들어가는 예시 범주·긴급도 정의)
CATEGORY_EXAMPLES = ("fire", "medical_emergency", "unauthorized_access", "illegal_parking",
                     "vandalism", "theft", "flooding", "fight")
URGENCY_DEFINITIONS = {
    "none": "Normal scene. No action needed.",
    "low": "Minor issue. Log it and check when convenient.",
    "medium": "Needs an officer soon, but no immediate danger.",
    "high": "Immediate danger to people or property. Dispatch now.",
}


# ---------------------------------------------------------------- 조원 schema.py
class Urgency(str, Enum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ImageQuality(str, Enum):
    GOOD = "good"
    DEGRADED = "degraded"
    UNUSABLE = "unusable"


# LLM이 Structured Outputs로 채운다. 필드 순서대로 쓰므로 관찰(observations)이 판단보다 먼저 온다.
# (docstring을 달면 schema에 들어가므로 주석으로 둔다 — 조원 코드와 같음)
class Detection(BaseModel):
    model_config = ConfigDict(extra="forbid")  # strict 모드는 additionalProperties: false가 필요

    observations: str
    image_quality: ImageQuality
    is_abnormal: bool
    category: str
    urgency: Urgency
    needs_human_review: bool
    description: str


DETECTION_FORMAT = {"type": "json_schema", "name": "detection",
                    "schema": Detection.model_json_schema(), "strict": True}


# ---------------------------------------------------------------- 조원 prompts/*.j2
# (2026-12-05 사용자 결정) 위험 편향: 실물 시연에서 어둡고 작은 위험 사진을 '이상 없음'으로 판단 → 조금이라도 위험하면 위험으로.
# 애매하면 사람이 한 번 더 확인하게(needs_human_review) 하고, 그래도 추정하는 상황을 description에 쓰게 한다 (3문장).
RISK_BIAS = """If there is even a slight possibility of danger, set is_abnormal to true.
If the situation is ambiguous (for example the image is dark, blurry or unclear), set needs_human_review to true so that an officer checks it again.
In that case, still write in description the most likely situation you estimate and why it is uncertain.
"""


def system_prompt(language: str, risk_bias: bool = False) -> str:
    """조원 `prompts/system.j2`를 같은 값으로 렌더링한 것 (+ 위아래 판단 단락, risk_bias면 위험 편향 단락)."""
    urg = "\n".join(f"  - {k}: {v}" for k, v in URGENCY_DEFINITIONS.items())
    bias = ("\n" + RISK_BIAS) if risk_bias else ""
    return f"""You are an incident triage assistant for the KAIST campus police.
You will receive one photo captured by a campus patrol drone. Decide whether it shows an abnormal situation that campus police should know about.

Drone photos are often taken at an angle or from above, and may be blurry, low resolution, or affected by glare or motion. People and objects may appear small.

An abnormal situation is a threat to safety, security, or order on campus: risk to people, to property, or to normal campus operations. Ordinary everyday campus activity is normal.
Judge only from what is visible in the photo. Do not assume events outside the frame.

The photo is a print lying flat on the floor, cropped from the drone's downward camera. Its correct orientation is unknown: it may appear upside down (rotated 180 degrees). First decide which way is up from the content (people, text, buildings, sky, ground), and describe the scene in that orientation.
Missing a real incident is worse than a false alarm. If you cannot rule out an abnormal situation, set needs_human_review to true.

Fill the fields as follows:
- observations: Describe what is actually visible in the photo. Write this before making any judgment.
- image_quality: "good" if details are clear, "degraded" if blur, distance, angle, or glare hides some details, "unusable" if the scene cannot be judged at all.
- is_abnormal: Your best judgment, even when uncertain: true if the photo shows an abnormal situation, otherwise false.
- category: A short snake_case label that you choose for the situation. Use "normal" when is_abnormal is false. Examples (not a complete list): {", ".join(CATEGORY_EXAMPLES)}.
- urgency: One of the following levels.
{urg}
  Use "none" if and only if is_abnormal is false.
- needs_human_review: true if an officer should look at the photo before acting on your judgment, for example because the image quality is poor or the situation is ambiguous. Always true when image_quality is "unusable".
- description: Two or three sentences for the responding officer: what is happening, where in the frame, what action is recommended, and what makes the judgment uncertain, if anything.

Write "observations" and "description" in {language}. Always keep "category" and "urgency" in English.
{bias}"""


def user_prompt(image_id: str, captured_at: str | None, location: str | None) -> str:
    """조원 `prompts/user.j2`와 같은 형식 (위치는 조원 TODO였던 부분을 채움)."""
    lines = [f"Image ID: {image_id}"]
    if captured_at:
        lines.append(f"Captured at: {captured_at}")
    if location:
        lines.append(f"Location: {location}")
        lines.append("")
    lines.append("Assess the attached photo.")
    return "\n".join(lines)


def incident_location(inc: dict) -> str | None:
    """사건 → 프롬프트용 위치 설명 (지도 좌표·위경도)."""
    parts = []
    if inc.get("place"):
        parts.append(str(inc["place"]))
    pos = inc.get("pos")
    if pos:
        parts.append(f"campus map ({pos['x_cm']:.0f}, {pos['y_cm']:.0f}) cm")
    geo = inc.get("geo")
    if geo:
        parts.append(f"({geo['lat']:.6f}, {geo['lon']:.6f})")
    return ", ".join(parts) or None


# ---------------------------------------------------------------- 판별기
class DetectError(Exception):
    """판별 실패. message는 앱에 그대로 보여 줄 한국어."""


def read_api_key(env_file: Path | tuple[Path, ...] = ENV_FILES) -> str | None:
    """환경 변수 → env 파일들(앞의 것 우선) 순서로 OPENAI_API_KEY를 찾는다. 값은 로그에 쓰지 않는다."""
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if key:
        return key
    for f in ((env_file,) if isinstance(env_file, Path) else env_file):
        try:
            text = f.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[len("export "):].strip()
            if line.startswith("OPENAI_API_KEY") and "=" in line:
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
                if v:
                    return v
    return None


def total_spent(spend_log: Path) -> float:
    if not spend_log.exists():
        return 0.0
    with open(spend_log, newline="", encoding="utf-8") as f:
        return sum(float(row.get("cost_usd") or 0) for row in csv.DictReader(f))


class FakeDetector:
    """API 없이 정해진 결과 (시험·시연용). 실제로 사진을 보지 않는다 → 앱에 '가짜 판별'로 보이게 model = fake."""
    name = "fake"

    def __init__(self, cfg: IncidentCfg, delay_s: float = 1.0):
        self.cfg = cfg
        self.delay_s = delay_s

    async def detect(self, photo: bytes, inc: dict) -> dict:
        await asyncio.sleep(self.delay_s)
        return {
            "observations": "가짜 판별기입니다. 사진을 실제로 보지 않았습니다.",
            "image_quality": "good",
            "is_abnormal": True,
            "category": "fire",
            "urgency": "high",
            "needs_human_review": True,
            "description": "시험용 가짜 결과입니다(detect_backend = \"fake\"). 실제 판별은 openai로 바꾸세요.",
            "model": "fake",
        }


class OpenAIDetector:
    """조원 detector.Detector와 같은 호출 (Responses API, Structured Outputs, 비용 기록·상한)."""
    name = "openai"

    def __init__(self, cfg: IncidentCfg, spend_log: Path = SPEND_LOG, env_file: Path | tuple[Path, ...] = ENV_FILES):
        self.cfg = cfg
        self.spend_log = spend_log
        self.env_file = env_file
        self._client = None
        self._sys = system_prompt(cfg.llm_language, cfg.llm_risk_bias)

    def _get_client(self):
        if self._client is None:
            key = read_api_key(self.env_file)
            if not key:
                raise DetectError("OpenAI API 키가 없습니다 (저장소 맨 위 또는 server 폴더의 .env 에 OPENAI_API_KEY=... 를 넣고 서버를 다시 켜세요)")
            try:
                from openai import OpenAI
            except ImportError:
                raise DetectError("openai 패키지가 없습니다 (server 폴더에서 pip install -r requirements.txt)") from None
            self._client = OpenAI(api_key=key, timeout=self.cfg.llm_timeout_s, max_retries=self.cfg.llm_max_retries)
        return self._client

    async def detect(self, photo: bytes, inc: dict) -> dict:
        return await asyncio.to_thread(self._detect_sync, photo, inc)

    def _detect_sync(self, photo: bytes, inc: dict) -> dict:
        c = self.cfg
        if c.llm_model not in PRICES:
            raise DetectError(f"모델 {c.llm_model!r}의 가격이 없습니다 (server/drone_server/detector.py PRICES에 추가)")
        spent = total_spent(self.spend_log)
        if spent >= c.llm_stop_at_usd:
            raise DetectError(f"LLM 비용 상한 도달: 기록된 사용액 ${spent:.2f} ≥ ${c.llm_stop_at_usd:.2f} ([incident] llm_stop_at_usd)")
        client = self._get_client()
        ts = inc.get("ts")
        captured = datetime.fromtimestamp(ts).isoformat(timespec="seconds") if isinstance(ts, (int, float)) else None
        text = user_prompt(str(inc.get("id", "photo")), captured, incident_location(inc))
        data_url = "data:image/jpeg;base64," + base64.b64encode(photo).decode()
        t0 = time.monotonic()
        try:
            resp = client.responses.create(
                model=c.llm_model,
                instructions=self._sys,
                input=[{"role": "user", "content": [
                    {"type": "input_text", "text": text},
                    {"type": "input_image", "image_url": data_url, "detail": c.llm_image_detail},
                ]}],
                text={"format": DETECTION_FORMAT},
                reasoning={"effort": c.llm_reasoning_effort},
                max_output_tokens=c.llm_max_output_tokens,
            )
        except DetectError:
            raise
        except Exception as e:  # noqa: BLE001 — openai 예외 종류가 많다: 이름과 내용만 알린다(키는 메시지에 없음)
            raise DetectError(f"LLM 호출 실패: {type(e).__name__}: {str(e)[:200]}") from None
        # 검사 전에 비용부터 기록 (실패한 응답도 비용이 나간다 — 조원 방식)
        with_cost = self._log_spend(str(inc.get("id", "")), resp.usage)
        log.info("LLM 판별 %s: %.1f초, $%.5f", inc.get("id"), time.monotonic() - t0, with_cost)
        if getattr(resp, "status", "completed") != "completed":
            raise DetectError(f"LLM 응답이 끝나지 않았습니다 ({resp.status})")
        try:
            d = Detection.model_validate_json(resp.output_text)
        except ValidationError as e:
            raise DetectError(f"LLM 답 형식이 틀렸습니다: {str(e)[:150]}") from None
        out = d.model_dump(mode="json")
        out["model"] = c.llm_model
        return out

    def _log_spend(self, inc_id: str, u: Any) -> float:
        p = PRICES[self.cfg.llm_model]
        try:
            details = u.input_tokens_details
            cached = getattr(details, "cached_tokens", 0) or 0
            writes = getattr(details, "cache_write_tokens", 0) or 0
            writes_12h = getattr(getattr(details, "cache_write_tokens_details", None), "ttl_12h_tokens", 0) or 0
            rate_30m = p.get("cache_write_30m", p["input"])
            cost = ((u.input_tokens - cached - writes) * p["input"] + cached * p["cached"]
                    + (writes - writes_12h) * rate_30m + writes_12h * p.get("cache_write_12h", rate_30m)
                    + u.output_tokens * p["output"]) / 1e6
            reasoning = getattr(getattr(u, "output_tokens_details", None), "reasoning_tokens", 0) or 0
            row = {"input_tokens": u.input_tokens, "cached_tokens": cached, "cache_write_tokens": writes,
                   "output_tokens": u.output_tokens, "reasoning_tokens": reasoning, "cost_usd": round(cost, 8)}
        except Exception:  # noqa: BLE001 — 사용량 형식이 바뀌어도 판별은 계속
            log.warning("LLM 사용량을 읽지 못해 비용을 0으로 기록합니다")
            row = {k: 0 for k in SPEND_FIELDS[3:]}
            cost = 0.0
        self.spend_log.parent.mkdir(parents=True, exist_ok=True)
        new = not self.spend_log.exists()
        with open(self.spend_log, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=SPEND_FIELDS)
            if new:
                w.writeheader()
            w.writerow({"timestamp": datetime.now().isoformat(timespec="seconds"), "incident_id": inc_id,
                        "model": self.cfg.llm_model, **row})
        return cost


def make_detector(cfg: IncidentCfg):
    """[incident] detect가 꺼져 있으면 None."""
    if not cfg.detect:
        return None
    if cfg.detect_backend == "fake":
        return FakeDetector(cfg)
    return OpenAIDetector(cfg)


def detection_summary(d: dict) -> tuple[str, str]:
    """DETECT_DONE event (level, message)."""
    urg_ko = {"none": "없음", "low": "낮음", "medium": "보통", "high": "높음"}.get(d.get("urgency"), d.get("urgency"))
    desc = str(d.get("description") or "")
    if len(desc) > 80:
        desc = desc[:79] + "…"
    if d.get("is_abnormal"):
        return "warn", f"사건 판별: {d.get('category')} (긴급도 {urg_ko}) — {desc}"
    review = " · 사람 확인 필요" if d.get("needs_human_review") else ""
    return "info", f"사건 판별: 이상 없음{review} — {desc}"
