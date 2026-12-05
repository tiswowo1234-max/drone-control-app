"""(2026-12-05 사용자 결정) LLM 위험 편향 프롬프트: [incident] llm_risk_bias.

12-05 실물 시연: 어둡고 작은(47px) 위험 사진을 '이상 없음'으로 판단 → 조금이라도 위험 가능성이 있으면 위험으로."""
import asyncio

from drone_server import detector as det
from drone_server.settings import IncidentCfg, load_settings

from test_inspect import JPEG, make_openai


def test_bias_paragraph_only_when_enabled():
    plain = det.system_prompt("Korean")
    biased = det.system_prompt("Korean", risk_bias=True)
    assert det.RISK_BIAS.strip() not in plain
    assert biased.startswith(plain.rstrip("\n"))               # 조원 프롬프트는 그대로, 끝에 단락만 붙음
    for phrase in ("even a slight possibility of danger", "needs_human_review to true", "officer checks it again",
                   "most likely situation you estimate"):
        assert phrase in biased


def test_openai_detector_sends_biased_instructions(tmp_path):
    d, resp = make_openai(tmp_path, llm_risk_bias=True)
    asyncio.run(d.detect(JPEG, {"id": "inc-1"}))
    assert "even a slight possibility" in resp.calls[0]["instructions"]
    d2, resp2 = make_openai(tmp_path / "b", llm_risk_bias=False)
    asyncio.run(d2.detect(JPEG, {"id": "inc-2"}))
    assert "even a slight possibility" not in resp2.calls[0]["instructions"]


def test_settings_toml_risk_bias_on():
    s = load_settings()
    assert s.incident.llm_risk_bias is True
    assert IncidentCfg().llm_risk_bias is False                 # 기본(설정 없음)은 조원 원래 기준
