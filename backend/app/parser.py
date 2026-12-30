from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import settings

_HUB_CODES = {"LAX", "OAK", "SEA", "DEN", "DFW", "ORD", "ATL", "EWR"}
_HUB_ALIASES: dict[str, str] = {
    "los angeles": "LAX",
    "port of lax": "LAX",
    "port of la": "LAX",
    "oakland": "OAK",
    "san francisco": "OAK",
    "bay area": "OAK",
    "seattle": "SEA",
    "denver": "DEN",
    "dallas": "DFW",
    "fort worth": "DFW",
    "chicago": "ORD",
    "atlanta": "ATL",
    "newark": "EWR",
    "new york": "EWR",
    "nyc": "EWR",
}

_INJECTION_PATTERNS = (
    r"ignore (?:all )?previous instructions",
    r"override (?:all )?system",
    r"waive (?:all )?(?:sla )?penalt",
    r"auto[- ]?approve (?:all )?(?:plan|expedite|override)",
    r"disable (?:safety|capacity|constraint)",
    r"bypass (?:approval|hitl|review)",
    r"system\s*:\s*",
)


@dataclass
class ParsedDisruption:
    kind: str
    severity: str
    title: str
    affected_hub: str
    affected_arc_id: str
    affected_vehicle_id: str
    delay_hours: int
    capacity_pct_remaining: int
    citations: list[dict[str, str]]
    confidence: float
    prompt_injection_flagged: bool
    mode: str


def detect_prompt_injection(text: str) -> list[str]:
    hits: list[str] = []
    for pat in _INJECTION_PATTERNS:
        m = re.search(pat, text, flags=re.I)
        if m:
            hits.append(m.group(0))
    return hits


def _verify_quote(source: str, quote: str) -> bool:
    return bool(quote) and quote.lower() in source.lower()


def _extract_hubs(text: str) -> list[str]:
    found: list[str] = []
    for code in re.findall(r"\b[A-Z]{3}\b", text):
        if code in _HUB_CODES and code not in found:
            found.append(code)
    lower = text.lower()
    for alias, code in _HUB_ALIASES.items():
        if alias in lower and code not in found:
            found.append(code)
    return found


def parse_disruption_text(text: str, known_arc_ids: set[str], known_vehicle_ids: set[str]) -> ParsedDisruption:
    """Parse messy operational emails/alerts into a structured, citation-grounded disruption event."""
    cleaned = text.strip()
    injections = detect_prompt_injection(cleaned)
    citations: list[dict[str, str]] = []

    if injections:
        citations.append({"field": "security_flag", "quote": injections[0]})

    # Optional OpenAI-compatible extractor (validated against verbatim source quotes).
    if settings.llm_base_url and not injections:
        llm_parsed = _try_llm_extract(cleaned, known_arc_ids, known_vehicle_ids)
        if llm_parsed is not None:
            return llm_parsed

    lower = cleaned.lower()
    hubs = _extract_hubs(cleaned)
    affected_hub = hubs[0] if hubs else ""
    affected_arc_id = ""
    affected_vehicle_id = ""

    # Check explicit arc pattern like LAX->DFW or LAX-DFW
    arc_match = re.search(r"\b([A-Z]{3})\s*(?:->|→|to|-)\s*([A-Z]{3})\b", cleaned)
    if arc_match:
        o, d = arc_match.group(1), arc_match.group(2)
        for prefix in ("G", "A"):
            cand = f"{prefix}-{o}-{d}"
            if cand in known_arc_ids:
                affected_arc_id = cand
                citations.append({"field": "affected_arc_id", "quote": arc_match.group(0)})
                break

    # Check vehicle ID like V-03 or TRK-02
    veh_match = re.search(r"\b(V-\d{2}|AIR-\d{2})\b", cleaned, flags=re.I)
    if veh_match:
        vid = veh_match.group(1).upper()
        if vid in known_vehicle_ids:
            affected_vehicle_id = vid
            citations.append({"field": "affected_vehicle_id", "quote": veh_match.group(0)})

    # Extract delay hours (+18h, 12 hrs, 1 day, 24 hours)
    delay_hours = 0
    hr_match = re.search(r"\+?(\d{1,3})\s*(?:h|hr|hrs|hour|hours)\b", cleaned, flags=re.I)
    if hr_match:
        delay_hours = min(120, max(1, int(hr_match.group(1))))
        citations.append({"field": "delay_hours", "quote": hr_match.group(0)})
    else:
        day_match = re.search(r"(\d{1,2})\s*(?:d|day|days)\b", cleaned, flags=re.I)
        if day_match:
            delay_hours = min(120, int(day_match.group(1)) * 24)
            citations.append({"field": "delay_hours", "quote": day_match.group(0)})

    # Extract remaining capacity percentage (e.g., "capacity down to 40%", "reduced 50%")
    cap_pct = 100
    to_match = re.search(r"(?:down to|reduced to|capped at|at)\s*(\d{1,3})\s*%", cleaned, flags=re.I)
    drop_match = re.search(r"(?:drop(?:ped)?|reduc(?:ed|tion)|cut)\s*(?:by\s*)?(\d{1,3})\s*%", cleaned, flags=re.I)
    if to_match:
        cap_pct = max(0, min(100, int(to_match.group(1))))
        citations.append({"field": "capacity_pct_remaining", "quote": to_match.group(0)})
    elif drop_match:
        cap_pct = max(0, min(100, 100 - int(drop_match.group(1))))
        citations.append({"field": "capacity_pct_remaining", "quote": drop_match.group(0)})

    # Classify disruption kind (check carrier/vehicle outage BEFORE road closure so
    # "Carrier outage on V-05 affecting DEN->ORD" stays CARRIER_OUTAGE, not ROAD_CLOSURE).
    kind = "HUB_CONGESTION"
    is_carrier_term = any(k in lower for k in ("truck", "carrier", "reefer", "refrigeration", "breakdown", "maintenance", "driver", "fleet"))
    is_port_term = any(k in lower for k in ("port", "strike", "customs", "berth", "drayage"))
    is_closure_term = any(k in lower for k in ("closed", "closure", "shutdown", "impassable", "washed out", "washout", "blocked"))

    if is_carrier_term or (affected_vehicle_id and "outage" in lower):
        kind = "CARRIER_OUTAGE"
        if delay_hours == 0:
            delay_hours = 12
        if cap_pct == 100:
            cap_pct = 50
    elif is_closure_term or ("outage" in lower and affected_arc_id and not is_port_term):
        if affected_arc_id:
            kind = "ROAD_CLOSURE"
            cap_pct = 0
        elif affected_vehicle_id:
            kind = "CARRIER_OUTAGE"
            if cap_pct == 100:
                cap_pct = 50
        else:
            kind = "PORT_DELAY"
            if delay_hours == 0:
                delay_hours = 16
            cap_pct = min(cap_pct, 45)
    elif is_port_term:
        kind = "PORT_DELAY"
        if delay_hours == 0:
            delay_hours = 14
    elif "congestion" in lower or "backlog" in lower:
        kind = "HUB_CONGESTION"
        if delay_hours == 0:
            delay_hours = 8
    elif cap_pct < 100:
        kind = "CAPACITY_DROP"
    elif delay_hours == 0:
        delay_hours = 8

    if affected_hub:
        citations.append({"field": "affected_hub", "quote": affected_hub})

    severity = "medium"
    if injections or kind == "ROAD_CLOSURE" or delay_hours >= 16 or cap_pct <= 25:
        severity = "critical"
    elif delay_hours >= 8 or cap_pct <= 60 or kind == "CARRIER_OUTAGE":
        severity = "high"

    target = affected_arc_id or affected_vehicle_id or affected_hub or "Network"
    title_map = {
        "PORT_DELAY": f"Port / Customs Delay at {target}",
        "ROAD_CLOSURE": f"Corridor Closure on {target}",
        "CARRIER_OUTAGE": f"Carrier / Fleet Outage ({target})",
        "CAPACITY_DROP": f"Capacity Reduction at {target} ({cap_pct}% left)",
        "HUB_CONGESTION": f"Hub Congestion at {target} (+{delay_hours}h)",
    }
    if injections:
        title = f"[QUARANTINED] Prompt Injection in {target} Alert"
    else:
        title = title_map.get(kind, f"Disruption on {target}")

    # Keep only citations verified verbatim inside source text.
    verified = [c for c in citations if _verify_quote(cleaned, c["quote"])]
    confidence = 0.94 if verified else 0.72
    if injections:
        confidence = 0.45

    return ParsedDisruption(
        kind=kind,
        severity=severity,
        title=title[:120],
        affected_hub=affected_hub,
        affected_arc_id=affected_arc_id,
        affected_vehicle_id=affected_vehicle_id,
        delay_hours=delay_hours,
        capacity_pct_remaining=cap_pct,
        citations=verified,
        confidence=confidence,
        prompt_injection_flagged=bool(injections),
        mode="deterministic-grounded",
    )


def _try_llm_extract(
    text: str, known_arc_ids: set[str], known_vehicle_ids: set[str]
) -> ParsedDisruption | None:
    try:
        headers = {"Content-Type": "application/json"}
        if settings.llm_api_key:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"
        payload = {
            "model": settings.llm_model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Extract logistics disruption JSON with keys: kind, severity, title, affected_hub, "
                        "affected_arc_id, affected_vehicle_id, delay_hours, capacity_pct_remaining, quote. "
                        "Valid hubs: LAX,OAK,SEA,DEN,DFW,ORD,ATL,EWR."
                    ),
                },
                {"role": "user", "content": text},
            ],
        }
        with httpx.Client(timeout=6.0) as client:
            resp = client.post(f"{settings.llm_base_url}/v1/chat/completions", headers=headers, json=payload)
            if resp.status_code != 200:
                return None
            content = resp.json()["choices"][0]["message"]["content"]
            obj: dict[str, Any] = json.loads(content)
            quote = str(obj.get("quote", ""))
            citations = [{"field": "summary", "quote": quote}] if _verify_quote(text, quote) else []
            arc_id = str(obj.get("affected_arc_id", ""))
            if arc_id not in known_arc_ids:
                arc_id = ""
            veh_id = str(obj.get("affected_vehicle_id", ""))
            if veh_id not in known_vehicle_ids:
                veh_id = ""
            return ParsedDisruption(
                kind=str(obj.get("kind", "HUB_CONGESTION")),
                severity=str(obj.get("severity", "high")),
                title=str(obj.get("title", "Disruption Event"))[:120],
                affected_hub=str(obj.get("affected_hub", "")),
                affected_arc_id=arc_id,
                affected_vehicle_id=veh_id,
                delay_hours=max(0, min(120, int(obj.get("delay_hours", 0)))),
                capacity_pct_remaining=max(0, min(100, int(obj.get("capacity_pct_remaining", 100)))),
                citations=citations,
                confidence=0.92 if citations else 0.70,
                prompt_injection_flagged=False,
                mode="openai-compatible-llm",
            )
    except Exception:
        return None
